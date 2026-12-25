"""Bằng chứng Copilot, phiếu duyệt append-only, đóng phản hồi, GC và đối soát tệp (Ticket 01)."""

from __future__ import annotations

import asyncio
import hashlib
import os
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from tests.support import run_with_pool
from traffic_law_chatbot.db.copilot_cases import close_feedback, get_feedback_resolution
from traffic_law_chatbot.db.copilot_evidence import (
    ApprovalCaseMismatch,
    ApprovalNotFound,
    EvidenceNotInCase,
    EvidenceStorageError,
    add_evidence,
    list_approval_evidence_ids,
    list_approvals,
    list_evidences,
    purge_expired_cases,
    reconcile_orphan_files,
    record_approval,
    sha256_lock_key,
    snapshot_filename,
    write_snapshot_atomically,
)


def _account(database_url: str) -> int:
    email = f"copilot-evidence-{uuid.uuid4().hex}@example.com"
    with psycopg.connect(database_url) as conn:
        row = conn.execute(
            "INSERT INTO accounts (email, password_hash) VALUES (%s, 'x') RETURNING id",
            (email,),
        ).fetchone()
    assert row is not None
    return int(row[0])


def _case(
    database_url: str,
    *,
    key: int = 1,
    status: str = "open",
    closed_at: datetime | None = None,
) -> int:
    with psycopg.connect(database_url) as conn:
        row = conn.execute(
            """
            INSERT INTO copilot_cases (
                source_kind, feedback_kind, feedback_id, target_doc_id,
                target_scope_level, check_as_of_date, status, closed_at
            )
            VALUES ('feedback', 'citation', %s, '168/2024/NĐ-CP', 'document', %s, %s, %s)
            RETURNING id
            """,
            (key, date(2026, 12, 6), status, closed_at),
        ).fetchone()
    assert row is not None
    return int(row[0])


def _run(database_url: str, case_id: int, *, state: dict[str, Any] | None = None) -> int:
    with psycopg.connect(database_url) as conn:
        row = conn.execute(
            """
            INSERT INTO copilot_runs (case_id, engine_mode, status, state_json)
            VALUES (%s, 'workflow', 'draft_ready', %s)
            RETURNING id
            """,
            (case_id, Jsonb(state or {"step": 1})),
        ).fetchone()
    assert row is not None
    return int(row[0])


def _seed_run_artifacts(database_url: str, run_id: int, *, step_seq: int = 0, event_seq: int = 0) -> None:
    with psycopg.connect(database_url) as conn:
        conn.execute(
            """
            INSERT INTO copilot_run_steps (run_id, step_seq, node_name, status)
            VALUES (%s, %s, 'synthesize', 'completed')
            """,
            (run_id, step_seq),
        )
        conn.execute(
            """
            INSERT INTO copilot_run_events (run_id, event_seq, event_type, payload_json)
            VALUES (%s, %s, 'step_completed', '{}'::jsonb)
            """,
            (run_id, event_seq),
        )


def _seed_excerpt(database_url: str, case_id: int, account_id: int) -> None:
    with psycopg.connect(database_url) as conn:
        conn.execute(
            """
            INSERT INTO copilot_approved_excerpts (
                case_id, source_field, redacted_text, approved_by_account_id
            )
            VALUES (%s, 'note', 'trích đoạn đã che', %s)
            """,
            (case_id, account_id),
        )


def _seed_evidence_row(
    database_url: str,
    case_id: int,
    *,
    sha256: str | None = None,
    storage_relpath: str | None = None,
    pinned: bool = False,
    evidence_kind: str = "full_text",
    source_origin: str = "admin_manual",
    facts: list[dict[str, Any]] | None = None,
    byte_length: int | None = None,
) -> int:
    with psycopg.connect(database_url) as conn:
        row = conn.execute(
            """
            INSERT INTO copilot_evidences (
                case_id, source_origin, evidence_kind, facts_json, sha256,
                byte_length, storage_relpath, pinned_for_approval
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                case_id,
                source_origin,
                evidence_kind,
                Jsonb(facts or []),
                sha256,
                byte_length,
                storage_relpath,
                pinned,
            ),
        ).fetchone()
    assert row is not None
    return int(row[0])


def _seed_trace_dependencies(database_url: str) -> tuple[int, int, int]:
    with psycopg.connect(database_url) as conn:
        trace_id = int(
            conn.execute(
                "INSERT INTO traces (question, status) VALUES ('câu hỏi', 'answer') RETURNING id"
            ).fetchone()[0]
        )
        feedback_id = int(
            conn.execute(
                "INSERT INTO feedback (trace_id, rating, note) VALUES (%s, 1, 'ghi chú') RETURNING id",
                (trace_id,),
            ).fetchone()[0]
        )
        citation_id = int(
            conn.execute(
                "INSERT INTO citation_reports (trace_id, chunk_id, reason) VALUES (%s, 'c:1', 'het_hieu_luc') "
                "RETURNING id",
                (trace_id,),
            ).fetchone()[0]
        )
    return trace_id, feedback_id, citation_id


def _snapshot_table(database_url: str, table: str) -> list[tuple[Any, ...]]:
    with psycopg.connect(database_url) as conn:
        return list(conn.execute(f"SELECT * FROM {table} ORDER BY id").fetchall())


def _age_file(path: Path, mtime: datetime) -> None:
    timestamp = mtime.timestamp()
    os.utime(path, (timestamp, timestamp))


async def _wait_for_lock_wait(database_url: str, timeout: float = 10.0) -> None:
    observer = await psycopg.AsyncConnection.connect(database_url, autocommit=True)
    try:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while loop.time() < deadline:
            cursor = await observer.execute(
                """
                SELECT count(*) FROM pg_stat_activity
                WHERE datname = current_database()
                  AND wait_event_type = 'Lock'
                  AND pid <> pg_backend_pid()
                """
            )
            row = await cursor.fetchone()
            if row and int(row[0]) > 0:
                return
            await asyncio.sleep(0.02)
    finally:
        await observer.close()
    pytest.fail("không quan sát được transaction/tác vụ đang chờ khóa PostgreSQL")


def test_add_evidence_writes_snapshot_atomically_and_round_trips_multiple_facts(
    test_database_url: str, tmp_path: Path
) -> None:
    case_id = _case(test_database_url, key=1)
    content = b"noi dung ban chup phap ly"
    digest = hashlib.sha256(content).hexdigest()
    accessed_at = datetime(2026, 12, 6, 3, 15, tzinfo=UTC)
    facts = [
        {
            "target_doc_id": "168/2024/NĐ-CP",
            "target_scope_level": "clause",
            "target_provision_ref": "Điều 6 Khoản 2",
            "locator": "dòng 12",
            "effect": "amended",
            "effective_on": "2026-07-01",
            "history_through": "2026-12-01",
            "origin": "admin",
        },
        {
            "target_doc_id": "36/2024/QH15",
            "target_scope_level": "document",
            "locator": "trang thuộc tính",
            "effect": "unchanged",
            "history_through": "2026-12-01",
            "origin": "extractor",
        },
    ]

    async def scenario(pool: AsyncConnectionPool) -> Any:
        first = await add_evidence(
            pool,
            case_id=case_id,
            source_origin="admin_manual",
            evidence_kind="effectivity_history",
            facts=facts,
            url="https://vanban.chinhphu.vn/van-ban/168-2024",
            final_url="https://vanban.chinhphu.vn/van-ban/168-2024.pdf",
            accessed_at=accessed_at,
            http_status=200,
            content_type="application/pdf",
            content=content,
            extension="pdf",
            excerpt_text="đoạn trích",
            evidence_dir=tmp_path,
        )
        second = await add_evidence(
            pool,
            case_id=case_id,
            source_origin="fetcher",
            evidence_kind="full_text",
            content=content,
            extension="pdf",
            evidence_dir=tmp_path,
            facts=[],
        )
        records = await list_evidences(pool, case_id)

        assert first.sha256 == digest
        assert first.byte_length == len(content)
        assert first.storage_relpath == f"{digest}.pdf"
        assert first.accessed_at == accessed_at
        assert first.source_origin == "admin_manual"
        assert first.evidence_kind == "effectivity_history"
        assert first.facts_json == facts
        assert first.pinned_for_approval is False
        assert second.id > first.id
        assert second.sha256 == digest
        assert second.storage_relpath == first.storage_relpath
        assert [record.id for record in records] == [first.id, second.id]
        assert records[0].facts_json == facts
        assert records[1].facts_json == []
        return first, second, records

    first, _second, _records = run_with_pool(test_database_url, scenario)
    assert (tmp_path / f"{digest}.pdf").read_bytes() == content
    assert sorted(path.name for path in tmp_path.iterdir()) == [f"{digest}.pdf"]
    with psycopg.connect(test_database_url) as conn:
        raw = conn.execute(
            "SELECT facts_json FROM copilot_evidences WHERE id = %s",
            (first.id,),
        ).fetchone()
    assert raw is not None
    assert raw[0] == facts


def test_add_evidence_rejects_invalid_inputs_and_unsafe_snapshot_targets(
    test_database_url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case_id = _case(test_database_url, key=1)
    with psycopg.connect(test_database_url) as conn:
        before = conn.execute("SELECT count(*) FROM copilot_evidences").fetchone()[0]
    assert before == 0

    async def scenario(pool: AsyncConnectionPool) -> None:
        with pytest.raises(ValueError, match="evidence_kind"):
            await add_evidence(
                pool,
                case_id=case_id,
                source_origin="admin_manual",
                evidence_kind="llm_opinion",
                evidence_dir=tmp_path,
            )
        with pytest.raises(ValueError, match="source_origin"):
            await add_evidence(
                pool,
                case_id=case_id,
                source_origin="llm_guess",
                evidence_kind="full_text",
                evidence_dir=tmp_path,
            )
        with pytest.raises(ValueError, match="facts_json phải là mảng"):
            await add_evidence(
                pool,
                case_id=case_id,
                source_origin="admin_manual",
                evidence_kind="full_text",
                facts={"effect": "unchanged"},  # type: ignore[arg-type]
                evidence_dir=tmp_path,
            )
        with pytest.raises(ValueError, match="đối tượng JSON"):
            await add_evidence(
                pool,
                case_id=case_id,
                source_origin="admin_manual",
                evidence_kind="full_text",
                facts=["not-an-object"],  # type: ignore[list-item]
                evidence_dir=tmp_path,
            )
        with pytest.raises(ValueError, match="sha256 không khớp"):
            await add_evidence(
                pool,
                case_id=case_id,
                source_origin="fetcher",
                evidence_kind="full_text",
                content=b"abc",
                sha256="0" * 64,
                extension="txt",
                evidence_dir=tmp_path,
            )
        with pytest.raises(ValueError, match="storage_relpath"):
            await add_evidence(
                pool,
                case_id=case_id,
                source_origin="admin_manual",
                evidence_kind="full_text",
                storage_relpath="../outside.pdf",
                evidence_dir=tmp_path,
            )
        with pytest.raises(EvidenceStorageError, match="COPILOT_EVIDENCE_DIR"):
            monkeypatch.delenv("COPILOT_EVIDENCE_DIR", raising=False)
            await add_evidence(
                pool,
                case_id=case_id,
                source_origin="admin_manual",
                evidence_kind="full_text",
                content=b"khong co thu muc",
                extension="txt",
            )

    run_with_pool(test_database_url, scenario)
    assert not tmp_path.exists() or not list(tmp_path.iterdir())
    with psycopg.connect(test_database_url) as conn:
        assert conn.execute("SELECT count(*) FROM copilot_evidences").fetchone()[0] == 0

    # Đích đã là symlink thì writer từ chối, không ghi đè mục tiêu ngoài thư mục.
    target = tmp_path / "target.txt"
    target.write_text("giữ nguyên")
    digest = hashlib.sha256(b"noi dung").hexdigest()
    link = tmp_path / snapshot_filename(digest, "txt")
    link.symlink_to(target)
    with pytest.raises(EvidenceStorageError):
        write_snapshot_atomically(tmp_path, digest, b"noi dung", "txt")
    assert target.read_text() == "giữ nguyên"
    assert link.is_symlink()


def test_manual_approval_links_conflict_sources_pins_evidence_and_sets_case_approved(
    test_database_url: str,
) -> None:
    account_id = _account(test_database_url)
    case_id = _case(test_database_url, key=1)
    conflict_id = _seed_evidence_row(test_database_url, case_id, evidence_kind="metadata_property")
    resolve_id = _seed_evidence_row(test_database_url, case_id, evidence_kind="effectivity_history")
    extra_id = _seed_evidence_row(test_database_url, case_id, evidence_kind="amending_act")
    final_decision = {
        "verdict": "verified_changed",
        "facts": [{"target_doc_id": "168/2024/NĐ-CP", "effect": "amended"}],
        "conflict_resolutions": [
            {
                "conflicting_evidence_ids": [conflict_id],
                "resolving_evidence_ids": [resolve_id],
                "reason": "lược đồ hiệu lực sau cùng xác nhận sửa đổi",
            }
        ],
    }
    approved_at = datetime(2026, 12, 6, 4, 0, tzinfo=UTC)

    async def scenario(pool: AsyncConnectionPool) -> Any:
        approval = await record_approval(
            pool,
            case_id=case_id,
            approved_by_account_id=account_id,
            decision="verified_changed",
            final_decision=final_decision,
            evidence_ids=[extra_id],
            approved_at=approved_at,
        )
        linked = await list_approval_evidence_ids(pool, approval.id)
        approvals = await list_approvals(pool, case_id)
        evidences = await list_evidences(pool, case_id)
        return approval, linked, approvals, evidences

    approval, linked, approvals, evidences = run_with_pool(test_database_url, scenario)
    assert approval.approval_mode == "manual"
    assert approval.run_id is None
    assert approval.agent_draft_snapshot is None
    assert approval.approved_at == approved_at
    assert approval.final_decision_json == final_decision
    assert linked == sorted([conflict_id, resolve_id, extra_id])
    assert [item.id for item in approvals] == [approval.id]
    assert {item.id: item.pinned_for_approval for item in evidences} == {
        conflict_id: True,
        resolve_id: True,
        extra_id: True,
    }
    with psycopg.connect(test_database_url) as conn:
        assert conn.execute("SELECT status FROM copilot_cases WHERE id = %s", (case_id,)).fetchone()[0] == "approved"
        assert conn.execute("SELECT count(*) FROM copilot_runs WHERE case_id = %s", (case_id,)).fetchone()[0] == 0


def test_ai_assisted_approval_and_append_only_correction_preserve_original(
    test_database_url: str,
) -> None:
    account_id = _account(test_database_url)
    case_id = _case(test_database_url, key=1)
    run_id = _run(test_database_url, case_id)
    with psycopg.connect(test_database_url) as conn:
        conn.execute("UPDATE copilot_runs SET draft_json=%s WHERE id=%s",
                     (Jsonb({"verdict": "verified_no_change", "claims": []}), run_id))
    first_evidence = _seed_evidence_row(test_database_url, case_id, evidence_kind="effectivity_history")
    correction_evidence = _seed_evidence_row(test_database_url, case_id, evidence_kind="official_gazette")

    async def scenario(pool: AsyncConnectionPool) -> Any:
        original = await record_approval(
            pool,
            case_id=case_id,
            approved_by_account_id=account_id,
            approval_mode="ai_assisted",
            run_id=run_id,
            agent_draft_snapshot={"verdict": "forged"},
            decision="verified_no_change",
            final_decision={"verdict": "verified_no_change"},
            evidence_ids=[first_evidence],
        )
        correction = await record_approval(
            pool,
            case_id=case_id,
            approved_by_account_id=account_id,
            approval_mode="manual",
            decision="verified_changed",
            final_decision={"verdict": "verified_changed"},
            evidence_ids=[correction_evidence],
            supersedes_approval_id=original.id,
        )
        return (
            original,
            correction,
            await list_approvals(pool, case_id),
            await list_approval_evidence_ids(pool, original.id),
            await list_approval_evidence_ids(pool, correction.id),
        )

    original, correction, approvals, original_links, correction_links = run_with_pool(test_database_url, scenario)
    assert original.approval_mode == "ai_assisted"
    assert original.run_id == run_id
    assert original.agent_draft_snapshot == {"verdict": "verified_no_change", "claims": []}
    assert correction.supersedes_approval_id == original.id
    assert [item.id for item in approvals] == [original.id, correction.id]
    assert original_links == [first_evidence]
    assert correction_links == [correction_evidence]
    # Bản gốc còn nguyên và bằng chứng cũ vẫn được ghim/liên kết sau đính chính.
    with psycopg.connect(test_database_url) as conn:
        row = conn.execute(
            "SELECT decision, final_decision_json FROM copilot_approvals WHERE id = %s", (original.id,)
        ).fetchone()
        assert row == ("verified_no_change", {"verdict": "verified_no_change"})
        assert conn.execute("SELECT status FROM copilot_cases WHERE id = %s", (case_id,)).fetchone()[0] == "approved"


def test_record_approval_rejects_invalid_modes_foreign_evidence_and_bad_resolutions(
    test_database_url: str,
) -> None:
    account_id = _account(test_database_url)
    case_id = _case(test_database_url, key=1)
    other_case_id = _case(test_database_url, key=2)
    run_id = _run(test_database_url, case_id)
    own_evidence = _seed_evidence_row(test_database_url, case_id)
    foreign_evidence = _seed_evidence_row(test_database_url, other_case_id)
    other_approval = None

    async def scenario(pool: AsyncConnectionPool) -> None:
        nonlocal other_approval
        other_approval = await record_approval(
            pool,
            case_id=other_case_id,
            approved_by_account_id=account_id,
            decision="verified_changed",
            final_decision={"verdict": "verified_changed"},
        )
        with pytest.raises(ValueError, match="run_id"):
            await add_evidence(pool, case_id=other_case_id, run_id=run_id, source_origin="fetcher",
                               evidence_kind="full_text")
        with pytest.raises(ValueError, match="run_id"):
            await record_approval(pool, case_id=other_case_id, approved_by_account_id=account_id,
                                  decision="verified_changed", final_decision={}, approval_mode="ai_assisted",
                                  run_id=run_id, agent_draft_snapshot={})
        with pytest.raises(ValueError, match="run_id"):
            await record_approval(
                pool,
                case_id=case_id,
                approved_by_account_id=account_id,
                approval_mode="manual",
                run_id=run_id,
                decision="verified_changed",
                final_decision={},
            )
        with pytest.raises(ValueError, match="agent_draft_snapshot"):
            await record_approval(
                pool,
                case_id=case_id,
                approved_by_account_id=account_id,
                approval_mode="ai_assisted",
                run_id=run_id,
                decision="verified_changed",
                final_decision={},
            )
        with pytest.raises(ValueError, match="agent_draft_snapshot"):
            await record_approval(
                pool,
                case_id=case_id,
                approved_by_account_id=account_id,
                approval_mode="manual",
                agent_draft_snapshot={"verdict": "verified_changed"},
                decision="verified_changed",
                final_decision={},
            )
        with pytest.raises(ValueError, match="decision"):
            await record_approval(
                pool,
                case_id=case_id,
                approved_by_account_id=account_id,
                decision="   ",
                final_decision={},
            )
        with pytest.raises(EvidenceNotInCase) as foreign_error:
            await record_approval(
                pool,
                case_id=case_id,
                approved_by_account_id=account_id,
                decision="verified_changed",
                final_decision={"verdict": "verified_changed"},
                evidence_ids=[own_evidence, foreign_evidence],
            )
        assert foreign_error.value.evidence_ids == (foreign_evidence,)
        with pytest.raises(EvidenceNotInCase):
            await record_approval(
                pool,
                case_id=case_id,
                approved_by_account_id=account_id,
                decision="verified_changed",
                final_decision={
                    "verdict": "verified_changed",
                    "conflict_resolutions": [
                        {
                            "conflicting_evidence_ids": [foreign_evidence],
                            "resolving_evidence_ids": [own_evidence],
                            "reason": "trái hồ sơ",
                        }
                    ],
                },
            )
        with pytest.raises(ValueError, match="conflict_resolutions"):
            await record_approval(
                pool,
                case_id=case_id,
                approved_by_account_id=account_id,
                decision="verified_changed",
                final_decision={"conflict_resolutions": "not-a-list"},
            )
        with pytest.raises(ValueError, match="mảng"):
            await record_approval(
                pool,
                case_id=case_id,
                approved_by_account_id=account_id,
                decision="verified_changed",
                final_decision={"conflict_resolutions": [{"conflicting_evidence_ids": "1"}]},
            )
        with pytest.raises(ApprovalNotFound):
            await record_approval(
                pool,
                case_id=case_id,
                approved_by_account_id=account_id,
                decision="verified_changed",
                final_decision={},
                supersedes_approval_id=999999,
            )
        assert other_approval is not None
        with pytest.raises(ApprovalCaseMismatch):
            await record_approval(
                pool,
                case_id=case_id,
                approved_by_account_id=account_id,
                decision="verified_changed",
                final_decision={},
                supersedes_approval_id=other_approval.id,
            )

    run_with_pool(test_database_url, scenario)
    with psycopg.connect(test_database_url) as conn:
        assert conn.execute("SELECT count(*) FROM copilot_approvals WHERE case_id = %s", (case_id,)).fetchone()[0] == 0
        assert (
            conn.execute(
                "SELECT pinned_for_approval FROM copilot_evidences WHERE id = %s", (own_evidence,)
            ).fetchone()[0]
            is False
        )
        assert (
            conn.execute("SELECT status FROM copilot_cases WHERE id = %s", (case_id,)).fetchone()[0] == "open"
        )


def test_close_feedback_is_isolated_from_source_tables_and_idempotent(test_database_url: str) -> None:
    account_id = _account(test_database_url)
    case_id = _case(test_database_url, key=1)
    _, feedback_id, citation_id = _seed_trace_dependencies(test_database_url)
    before = {
        table: _snapshot_table(test_database_url, table)
        for table in ("feedback", "citation_reports", "traces")
    }
    resolved_at = datetime(2026, 12, 6, 5, 0, tzinfo=UTC)

    async def scenario(pool: AsyncConnectionPool) -> Any:
        first, _ = await close_feedback(
            pool,
            feedback_kind="rating",
            feedback_id=feedback_id,
            resolved_by_account_id=account_id,
            resolution_note="đã xử lý",
            linked_case_id=case_id,
            resolved_at=resolved_at,
        )
        repeat, _ = await close_feedback(
            pool,
            feedback_kind="rating",
            feedback_id=feedback_id,
            resolved_by_account_id=account_id,
            resolution_note="ghi đè không được phép",
        )
        citation, _ = await close_feedback(
            pool,
            feedback_kind="citation",
            feedback_id=citation_id,
            resolved_by_account_id=account_id,
            resolution_note="đã đính chính",
        )
        read_back = await get_feedback_resolution(pool, feedback_kind="rating", feedback_id=feedback_id)
        with pytest.raises(ValueError, match="feedback_kind"):
            await close_feedback(
                pool,
                feedback_kind="unknown",
                feedback_id=1,
                resolved_by_account_id=account_id,
            )
        return first, repeat, citation, read_back

    first, repeat, citation, read_back = run_with_pool(test_database_url, scenario)
    assert first.feedback_kind == "rating"
    assert first.feedback_id == feedback_id
    assert first.resolved_at == resolved_at
    assert first.resolution_note == "đã xử lý"
    assert first.linked_case_id == case_id
    assert repeat == first
    assert read_back == first
    assert citation.feedback_kind == "citation"
    assert citation.feedback_id == citation_id
    assert citation.resolution_note == "đã đính chính"
    after = {
        table: _snapshot_table(test_database_url, table)
        for table in ("feedback", "citation_reports", "traces")
    }
    assert after == before
    with psycopg.connect(test_database_url) as conn:
        assert conn.execute("SELECT count(*) FROM copilot_feedback_resolutions").fetchone()[0] == 2


def test_purge_expired_cases_retains_open_recent_pinned_and_shared_files(
    test_database_url: str, tmp_path: Path
) -> None:
    now = datetime.now(UTC)
    account_id = _account(test_database_url)
    old_case = _case(test_database_url, key=1, status="open")
    recent_case = _case(test_database_url, key=2, status="closed", closed_at=now - timedelta(days=30))
    open_case = _case(test_database_url, key=3, status="open")
    shared_sha = hashlib.sha256(b"shared-file").hexdigest()
    orphan_sha = hashlib.sha256(b"old-only-file").hexdigest()
    second_sha = hashlib.sha256(b"second-old").hexdigest()
    pinned_sha = hashlib.sha256(b"pinned-file").hexdigest()
    open_sha = hashlib.sha256(b"open-file").hexdigest()
    recent_sha = hashlib.sha256(b"recent-file").hexdigest()
    for sha, content in (
        (shared_sha, b"shared-file"),
        (orphan_sha, b"old-only-file"),
        (second_sha, b"second-old"),
        (pinned_sha, b"pinned-file"),
        (open_sha, b"open-file"),
        (recent_sha, b"recent-file"),
    ):
        write_snapshot_atomically(tmp_path, sha, content, "txt")
    old_run = _run(test_database_url, old_case, state={"step": "xong"})
    _seed_run_artifacts(test_database_url, old_run)
    _seed_excerpt(test_database_url, old_case, account_id)
    old_unpinned_shared = _seed_evidence_row(
        test_database_url,
        old_case,
        sha256=shared_sha,
        storage_relpath=f"{shared_sha}.txt",
    )
    old_unpinned_orphan = _seed_evidence_row(
        test_database_url,
        old_case,
        sha256=orphan_sha,
        storage_relpath=f"{orphan_sha}.txt",
    )
    _seed_evidence_row(test_database_url, old_case, sha256=second_sha, storage_relpath=f"{second_sha}.txt")
    _seed_evidence_row(test_database_url, old_case)
    old_pinned = _seed_evidence_row(
        test_database_url,
        old_case,
        sha256=pinned_sha,
        storage_relpath=f"{pinned_sha}.txt",
    )
    approval = None
    new_shared_evidence = _seed_evidence_row(
        test_database_url,
        open_case,
        sha256=shared_sha,
        storage_relpath=f"{shared_sha}.txt",
    )
    open_evidence = _seed_evidence_row(
        test_database_url,
        open_case,
        sha256=open_sha,
        storage_relpath=f"{open_sha}.txt",
    )
    open_run = _run(test_database_url, open_case, state={"step": "đang chạy"})
    _seed_run_artifacts(test_database_url, open_run)
    _seed_excerpt(test_database_url, open_case, account_id)
    recent_evidence = _seed_evidence_row(
        test_database_url,
        recent_case,
        sha256=recent_sha,
        storage_relpath=f"{recent_sha}.txt",
    )
    recent_run = _run(test_database_url, recent_case, state={"step": "gần đây"})
    _seed_run_artifacts(test_database_url, recent_run)
    _seed_excerpt(test_database_url, recent_case, account_id)

    async def scenario(pool: AsyncConnectionPool) -> Any:
        nonlocal approval
        approval = await record_approval(
            pool,
            case_id=old_case,
            approved_by_account_id=account_id,
            decision="verified_no_change",
            final_decision={"verdict": "verified_no_change"},
            evidence_ids=[old_pinned],
        )
        # Dù cờ ghim bị hạ thủ công, liên kết copilot_approval_evidences vẫn bảo vệ bằng chứng.
        with psycopg.connect(test_database_url) as conn:
            conn.execute("UPDATE copilot_evidences SET pinned_for_approval = false WHERE id = %s", (old_pinned,))
            conn.execute(
                "UPDATE copilot_cases SET status = 'closed', closed_at = %s WHERE id = %s",
                (now - timedelta(days=91), old_case),
            )
        first = await purge_expired_cases(pool, evidence_dir=tmp_path, now=now)
        second = await purge_expired_cases(pool, evidence_dir=tmp_path, now=now)
        return first, second

    first, second = run_with_pool(test_database_url, scenario)
    assert first.expired_case_ids == (old_case,)
    assert first.errors == ()
    assert first.deleted_evidences == 4
    assert set(first.deleted_files) == {f"{second_sha}.txt", f"{orphan_sha}.txt"}
    assert not (tmp_path / f"{second_sha}.txt").exists()
    assert second.deleted_evidences == 0
    assert second.deleted_files == ()
    assert second.errors == ()
    assert not (tmp_path / f"{orphan_sha}.txt").exists()
    for sha in (shared_sha, pinned_sha, open_sha, recent_sha):
        assert (tmp_path / f"{sha}.txt").exists()
    with psycopg.connect(test_database_url) as conn:
        remaining_old = {
            int(row[0])
            for row in conn.execute("SELECT id FROM copilot_evidences WHERE case_id = %s", (old_case,)).fetchall()
        }
        assert remaining_old == {old_pinned}
        assert conn.execute("SELECT count(*) FROM copilot_run_steps WHERE run_id = %s", (old_run,)).fetchone()[0] == 0
        assert conn.execute("SELECT count(*) FROM copilot_run_events WHERE run_id = %s", (old_run,)).fetchone()[0] == 0
        assert conn.execute("SELECT state_json FROM copilot_runs WHERE id = %s", (old_run,)).fetchone()[0] == {}
        assert (
            conn.execute("SELECT count(*) FROM copilot_approved_excerpts WHERE case_id = %s", (old_case,)).fetchone()[0]
            == 0
        )
        # Hồ sơ đang mở và hồ sơ đóng gần đây giữ nguyên toàn bộ.
        assert conn.execute("SELECT count(*) FROM copilot_run_steps WHERE run_id = %s", (open_run,)).fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM copilot_run_events WHERE run_id = %s", (open_run,)).fetchone()[0] == 1
        assert conn.execute("SELECT state_json FROM copilot_runs WHERE id = %s", (open_run,)).fetchone()[0] == {
            "step": "đang chạy"
        }
        assert (
            conn.execute(
                "SELECT count(*) FROM copilot_approved_excerpts WHERE case_id = %s", (open_case,)
            ).fetchone()[0]
            == 1
        )
        assert (
            conn.execute("SELECT count(*) FROM copilot_run_steps WHERE run_id = %s", (recent_run,)).fetchone()[0] == 1
        )
        assert (
            conn.execute(
                "SELECT count(*) FROM copilot_approved_excerpts WHERE case_id = %s", (recent_case,)
            ).fetchone()[0]
            == 1
        )
        assert {
            int(row[0])
            for row in conn.execute("SELECT id FROM copilot_evidences WHERE case_id = %s", (open_case,)).fetchall()
        } == {new_shared_evidence, open_evidence}
        assert {
            int(row[0])
            for row in conn.execute("SELECT id FROM copilot_evidences WHERE case_id = %s", (recent_case,)).fetchall()
        } == {recent_evidence}
        assert approval is not None
        assert (
            conn.execute(
                "SELECT count(*) FROM copilot_approvals WHERE id = %s", (approval.id,)
            ).fetchone()[0]
            == 1
        )
        assert conn.execute(
            "SELECT count(*) FROM copilot_approval_evidences WHERE approval_id = %s", (approval.id,)
        ).fetchone()[0] == 1
        assert (
            conn.execute(
                "SELECT count(*) FROM copilot_evidences WHERE id IN (%s, %s)",
                (old_unpinned_shared, old_unpinned_orphan),
            ).fetchone()[0]
            == 0
        )


def test_purge_rolls_back_without_unlinking_when_transaction_is_cancelled(
    test_database_url: str, tmp_path: Path
) -> None:
    now = datetime.now(UTC)
    case_id = _case(test_database_url, key=1, status="closed", closed_at=now - timedelta(days=100))
    sha = hashlib.sha256(b"rollback-file").hexdigest()
    write_snapshot_atomically(tmp_path, sha, b"rollback-file", "txt")
    evidence_id = _seed_evidence_row(
        test_database_url,
        case_id,
        sha256=sha,
        storage_relpath=f"{sha}.txt",
    )
    lock_conn = psycopg.connect(test_database_url)
    try:
        # Giữ transaction đang mở với khóa dòng để GC phải chờ rồi bị hủy giữa chừng.
        lock_conn.execute("SELECT id FROM copilot_evidences WHERE id = %s FOR UPDATE", (evidence_id,))

        async def scenario(pool: AsyncConnectionPool) -> None:
            task = asyncio.create_task(purge_expired_cases(pool, evidence_dir=tmp_path, now=now))
            await _wait_for_lock_wait(test_database_url)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task

        run_with_pool(test_database_url, scenario)
    finally:
        lock_conn.rollback()
        lock_conn.close()

    assert (tmp_path / f"{sha}.txt").exists()
    with psycopg.connect(test_database_url) as conn:
        assert conn.execute("SELECT count(*) FROM copilot_evidences WHERE id = %s", (evidence_id,)).fetchone()[0] == 1
        assert (
            conn.execute(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted"
            ).fetchone()[0]
            == 0
        )


def test_concurrent_add_evidence_and_purge_keep_new_evidence_file(
    test_database_url: str, tmp_path: Path
) -> None:
    now = datetime.now(UTC)
    old_case = _case(test_database_url, key=1, status="closed", closed_at=now - timedelta(days=95))
    new_case = _case(test_database_url, key=2, status="open")
    content = b"concurrent snapshot"
    sha = hashlib.sha256(content).hexdigest()
    write_snapshot_atomically(tmp_path, sha, content, "txt")
    old_evidence = _seed_evidence_row(
        test_database_url,
        old_case,
        sha256=sha,
        storage_relpath=f"{sha}.txt",
    )

    async def scenario(pool: AsyncConnectionPool) -> Any:
        added, report = await asyncio.gather(
            add_evidence(
                pool,
                case_id=new_case,
                source_origin="fetcher",
                evidence_kind="full_text",
                content=content,
                extension="txt",
                evidence_dir=tmp_path,
            ),
            purge_expired_cases(pool, evidence_dir=tmp_path, now=now),
        )
        return added, report

    added, report = run_with_pool(test_database_url, scenario)
    assert added.sha256 == sha
    assert report.errors == ()
    assert (tmp_path / f"{sha}.txt").read_bytes() == content
    with psycopg.connect(test_database_url) as conn:
        assert conn.execute("SELECT count(*) FROM copilot_evidences WHERE case_id = %s", (new_case,)).fetchone()[0] == 1
        assert conn.execute("SELECT count(*) FROM copilot_evidences WHERE id = %s", (old_evidence,)).fetchone()[0] == 0
        assert (
            conn.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted").fetchone()[0] == 0
        )


def test_purge_rechecks_database_reference_after_acquiring_session_lock(
    test_database_url: str, tmp_path: Path
) -> None:
    now = datetime.now(UTC)
    old_case = _case(test_database_url, key=1, status="closed", closed_at=now - timedelta(days=95))
    new_case = _case(test_database_url, key=2, status="open")
    content = b"referenced while gc waits"
    sha = hashlib.sha256(content).hexdigest()
    write_snapshot_atomically(tmp_path, sha, content, "txt")
    old_evidence = _seed_evidence_row(
        test_database_url,
        old_case,
        sha256=sha,
        storage_relpath=f"{sha}.txt",
    )
    lock_conn = psycopg.connect(test_database_url)
    try:
        lock_conn.execute("SELECT pg_advisory_lock(%s)", (sha256_lock_key(sha),))
        lock_conn.commit()

        async def scenario(pool: AsyncConnectionPool) -> Any:
            task = asyncio.create_task(purge_expired_cases(pool, evidence_dir=tmp_path, now=now))
            await _wait_for_lock_wait(test_database_url)
            async with pool.connection() as conn:
                await conn.execute(
                    """
                    INSERT INTO copilot_evidences (
                        case_id, source_origin, evidence_kind, facts_json, sha256, storage_relpath
                    )
                    VALUES (%s, 'fetcher', 'full_text', '[]'::jsonb, %s, %s)
                    """,
                    (new_case, sha, f"{sha}.txt"),
                )
                await conn.commit()
            lock_conn.execute("SELECT pg_advisory_unlock_all()")
            lock_conn.commit()
            return await task

        report = run_with_pool(test_database_url, scenario)
    finally:
        lock_conn.close()

    assert report.expired_case_ids == (old_case,)
    assert report.errors == ()
    assert (tmp_path / f"{sha}.txt").read_bytes() == content
    with psycopg.connect(test_database_url) as conn:
        assert conn.execute("SELECT count(*) FROM copilot_evidences WHERE id = %s", (old_evidence,)).fetchone()[0] == 0
        assert (
            conn.execute("SELECT count(*) FROM copilot_evidences WHERE case_id = %s", (new_case,)).fetchone()[0] == 1
        )
        assert (
            conn.execute("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted").fetchone()[0] == 0
        )


def test_reconcile_removes_rollback_and_committed_orphans_but_keeps_fresh_symlink_and_referenced(
    test_database_url: str, tmp_path: Path
) -> None:
    now = datetime.now(UTC)
    aged = now - timedelta(hours=25)
    fresh = now - timedelta(hours=1)
    case_id = _case(test_database_url, key=1)
    rollback_sha = hashlib.sha256(b"writer-rollback").hexdigest()
    committed_sha = hashlib.sha256(b"gc-committed-before-unlink").hexdigest()
    referenced_sha = hashlib.sha256(b"still-referenced").hexdigest()
    fresh_sha = hashlib.sha256(b"fresh-file").hexdigest()
    symlink_sha = hashlib.sha256(b"symlink-target").hexdigest()

    write_snapshot_atomically(tmp_path, rollback_sha, b"writer-rollback", "txt")
    _age_file(tmp_path / f"{rollback_sha}.txt", aged)
    write_snapshot_atomically(tmp_path, committed_sha, b"gc-committed-before-unlink", "pdf")
    _age_file(tmp_path / f"{committed_sha}.pdf", aged)
    write_snapshot_atomically(tmp_path, referenced_sha, b"still-referenced", "txt")
    _age_file(tmp_path / f"{referenced_sha}.txt", aged)
    _seed_evidence_row(
        test_database_url,
        case_id,
        sha256=referenced_sha,
        storage_relpath=f"{referenced_sha}.txt",
    )
    write_snapshot_atomically(tmp_path, fresh_sha, b"fresh-file", "txt")
    _age_file(tmp_path / f"{fresh_sha}.txt", fresh)
    outside_target = tmp_path.parent / f"outside-{uuid.uuid4().hex}.txt"
    outside_target.write_bytes(b"symlink-target")
    _age_file(outside_target, aged)
    (tmp_path / f"{symlink_sha}.txt").symlink_to(outside_target)
    (tmp_path / "not-a-snapshot.txt").write_text("ignore me")

    async def scenario(pool: AsyncConnectionPool) -> Any:
        first = await reconcile_orphan_files(pool, evidence_dir=tmp_path, now=now)
        second = await reconcile_orphan_files(pool, evidence_dir=tmp_path, now=now)
        return first, second

    first, second = run_with_pool(test_database_url, scenario)
    assert set(first.deleted) == {f"{rollback_sha}.txt", f"{committed_sha}.pdf"}
    assert first.errors == ()
    assert second.deleted == ()
    assert second.errors == ()
    assert not (tmp_path / f"{rollback_sha}.txt").exists()
    assert not (tmp_path / f"{committed_sha}.pdf").exists()
    assert (tmp_path / f"{fresh_sha}.txt").exists()
    assert (tmp_path / f"{referenced_sha}.txt").exists()
    assert (tmp_path / f"{symlink_sha}.txt").is_symlink()
    assert outside_target.read_bytes() == b"symlink-target"
    assert (tmp_path / "not-a-snapshot.txt").exists()
    outside_target.unlink()


def test_reconcile_rechecks_file_age_and_database_references_under_session_lock(
    test_database_url: str, tmp_path: Path
) -> None:
    now = datetime.now(UTC)
    aged = now - timedelta(hours=30)
    re_referenced_sha = hashlib.sha256(b"re-referenced-during-scan").hexdigest()
    refreshed_sha = hashlib.sha256(b"refreshed-during-scan").hexdigest()
    case_id = _case(test_database_url, key=1)
    re_referenced_path = tmp_path / f"{re_referenced_sha}.txt"
    refreshed_path = tmp_path / f"{refreshed_sha}.txt"
    write_snapshot_atomically(tmp_path, re_referenced_sha, b"re-referenced-during-scan", "txt")
    write_snapshot_atomically(tmp_path, refreshed_sha, b"refreshed-during-scan", "txt")
    _age_file(re_referenced_path, aged)
    _age_file(refreshed_path, aged)

    lock_conn = psycopg.connect(test_database_url)
    try:
        lock_conn.execute("SELECT pg_advisory_lock(%s)", (sha256_lock_key(re_referenced_sha),))
        lock_conn.execute("SELECT pg_advisory_lock(%s)", (sha256_lock_key(refreshed_sha),))
        lock_conn.commit()

        async def scenario(pool: AsyncConnectionPool) -> Any:
            task = asyncio.create_task(reconcile_orphan_files(pool, evidence_dir=tmp_path, now=now))
            await _wait_for_lock_wait(test_database_url)
            async with pool.connection() as conn:
                await conn.execute(
                    """
                    INSERT INTO copilot_evidences (
                        case_id, source_origin, evidence_kind, facts_json, sha256, storage_relpath
                    )
                    VALUES (%s, 'fetcher', 'full_text', '[]'::jsonb, %s, %s)
                    """,
                    (case_id, re_referenced_sha, f"{re_referenced_sha}.txt"),
                )
                await conn.commit()
            refreshed_ts = (now - timedelta(minutes=5)).timestamp()
            await asyncio.to_thread(os.utime, refreshed_path, (refreshed_ts, refreshed_ts))
            lock_conn.execute("SELECT pg_advisory_unlock_all()")
            lock_conn.commit()
            return await task

        report = run_with_pool(test_database_url, scenario)
    finally:
        lock_conn.close()

    assert report.deleted == ()
    assert report.errors == ()
    assert re_referenced_path.exists()
    assert refreshed_path.exists()
    with psycopg.connect(test_database_url) as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM copilot_evidences WHERE sha256 = %s", (re_referenced_sha,)
            ).fetchone()[0]
            == 1
        )


def test_reconcile_keeps_file_and_reports_error_when_verification_is_impossible(
    test_database_url: str, tmp_path: Path
) -> None:
    now = datetime.now(UTC)
    sha = hashlib.sha256(b"unverifiable").hexdigest()
    path = tmp_path / f"{sha}.txt"
    write_snapshot_atomically(tmp_path, sha, b"unverifiable", "txt")
    _age_file(path, now - timedelta(hours=48))

    async def scenario(_pool: AsyncConnectionPool) -> Any:
        from traffic_law_chatbot.db.pool import create_pool

        unopened = create_pool(test_database_url)
        return await reconcile_orphan_files(unopened, evidence_dir=tmp_path, now=now)

    report = run_with_pool(test_database_url, scenario)
    assert report.deleted == ()
    assert path.exists()
    assert report.errors
    assert report.kept == (path.name,)


def test_snapshot_helper_is_idempotent_and_validates_extension(tmp_path: Path) -> None:
    content = b"idempotent"
    sha = hashlib.sha256(content).hexdigest()
    first = write_snapshot_atomically(tmp_path, sha, content, "txt")
    second = write_snapshot_atomically(tmp_path, sha, content, "txt")
    assert first == second == f"{sha}.txt"
    assert (tmp_path / first).read_bytes() == content
    with pytest.raises(ValueError, match="mở rộng"):
        snapshot_filename(sha, "../txt")
    with pytest.raises(ValueError, match="sha256"):
        snapshot_filename("ABC", "txt")
