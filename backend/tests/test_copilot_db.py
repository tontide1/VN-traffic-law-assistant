"""Repository hồ sơ Copilot và ràng buộc schema 0013-0016 trên PostgreSQL thật (Ticket 01)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import psycopg
import pytest
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from tests.support import run_with_pool
from traffic_law_chatbot.db import copilot_cases

CASE_DATE = date(2026, 12, 6)
DUE_AT = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


async def _account(pool: AsyncConnectionPool, email: str) -> int:
    async with pool.connection() as conn, conn.cursor() as cur:
        await cur.execute(
            "INSERT INTO accounts (email, password_hash) VALUES (%s, 'x') RETURNING id",
            (email,),
        )
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _open_scheduled(pool: AsyncConnectionPool, key: str = "case-schedule-1") -> copilot_cases.CaseRecord:
    record, _ = await copilot_cases.open_scheduled_case(
        pool,
        schedule_key=key,
        target_doc_id="168/2024/NĐ-CP",
        check_as_of_date=CASE_DATE,
    )
    return record


async def _insert_run(
    pool: AsyncConnectionPool,
    case_id: int,
    *,
    engine_mode: str = "workflow",
    status: str = "running",
) -> int:
    async with pool.connection() as conn, conn.cursor() as cur:
        await cur.execute(
            "INSERT INTO copilot_runs (case_id, engine_mode, status) VALUES (%s, %s, %s) RETURNING id",
            (case_id, engine_mode, status),
        )
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _insert_evidence(pool: AsyncConnectionPool, case_id: int, *, kind: str = "full_text") -> int:
    async with pool.connection() as conn, conn.cursor() as cur:
        await cur.execute(
            """
            INSERT INTO copilot_evidences (case_id, source_origin, evidence_kind, facts_json)
            VALUES (%s, 'fetcher', %s, '[]'::jsonb)
            RETURNING id
            """,
            (case_id, kind),
        )
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _expect_db_error(
    pool: AsyncConnectionPool,
    error_type: type[Exception],
    sql: str,
    params: tuple[object, ...] = (),
) -> None:
    with pytest.raises(error_type):
        async with pool.connection() as conn:
            await conn.execute(sql, params)


def test_cases_are_idempotent_by_source_key_and_filterable(test_database_url: str) -> None:
    async def scenario(pool: AsyncConnectionPool) -> None:
        rating, created_rating = await copilot_cases.open_case_from_feedback(
            pool,
            feedback_kind="rating",
            feedback_id=1,
            target_doc_id="168/2024/NĐ-CP",
            check_as_of_date=CASE_DATE,
        )
        citation, created_citation = await copilot_cases.open_case_from_feedback(
            pool,
            feedback_kind="citation",
            feedback_id=1,
            target_doc_id="168/2024/NĐ-CP",
            target_scope_level="article",
            target_provision_ref="Điều 6",
            check_as_of_date=CASE_DATE,
        )
        repeated, created_again = await copilot_cases.open_case_from_feedback(
            pool,
            feedback_kind="rating",
            feedback_id=1,
            target_doc_id="100/2019/NĐ-CP",
            check_as_of_date=date(2027, 1, 1),
        )
        assert created_rating is True and created_citation is True and created_again is False
        assert rating.id != citation.id
        assert repeated == rating
        assert repeated.target_doc_id == "168/2024/NĐ-CP"
        assert repeated.check_as_of_date == CASE_DATE
        assert citation.target_scope_level == "article" and citation.target_provision_ref == "Điều 6"

        scheduled, created_scheduled = await copilot_cases.open_scheduled_case(
            pool,
            schedule_key="2026-W50:weekly",
            target_doc_id="168/2024/NĐ-CP",
            check_as_of_date=CASE_DATE,
            due_at=DUE_AT,
        )
        scheduled_again, created_scheduled_again = await copilot_cases.open_scheduled_case(
            pool, schedule_key="2026-W50:weekly", due_at=DUE_AT + timedelta(days=1)
        )
        assert created_scheduled is True and created_scheduled_again is False
        assert scheduled_again == scheduled
        assert scheduled.due_at == DUE_AT

        feedback_cases = await copilot_cases.list_cases(pool, source_kind="feedback")
        assert {case.id for case in feedback_cases} == {rating.id, citation.id}
        due_cases = await copilot_cases.list_cases(pool, source_kind="schedule", due_on_or_before=DUE_AT)
        assert [case.id for case in due_cases] == [scheduled.id]
        earlier_due = await copilot_cases.list_cases(
            pool, source_kind="schedule", due_on_or_before=DUE_AT - timedelta(seconds=1)
        )
        assert earlier_due == []
        assert len(await copilot_cases.list_cases(pool, status="open")) == 3

        updated = await copilot_cases.set_case_status(pool, case_id=rating.id, status="ready_for_review")
        assert updated is not None and updated.status == "ready_for_review"
        with pytest.raises(ValueError):
            await copilot_cases.set_case_status(pool, case_id=rating.id, status="closed")
        with pytest.raises(ValueError):
            await copilot_cases.open_case_from_feedback(pool, feedback_kind="unknown", feedback_id=1)
        assert await copilot_cases.get_case_by_feedback(pool, feedback_kind="rating", feedback_id=999) is None

    run_with_pool(test_database_url, scenario)


def test_case_constraints_reject_invalid_source_scope_and_close_states(test_database_url: str) -> None:
    async def scenario(pool: AsyncConnectionPool) -> None:
        insert_case = "INSERT INTO copilot_cases (source_kind, schedule_key"
        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            f"{insert_case}) VALUES ('schedule', NULL)",
        )
        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            f"{insert_case}) VALUES ('schedule', '   ')",
        )
        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            f"{insert_case}, feedback_kind, feedback_id) VALUES ('schedule', 'k-1', 'rating', 1)",
        )
        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            "INSERT INTO copilot_cases (source_kind, feedback_kind, feedback_id) VALUES ('feedback', 'bogus', 1)",
        )
        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            "INSERT INTO copilot_cases (source_kind, schedule_key, target_scope_level) "
            "VALUES ('schedule', 'k-2', 'article')",
        )
        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            "INSERT INTO copilot_cases (source_kind, schedule_key, target_scope_level) "
            "VALUES ('schedule', 'k-3', 'chapter')",
        )
        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            "INSERT INTO copilot_cases (source_kind, schedule_key, status, closed_at) "
            "VALUES ('schedule', 'k-4', 'closed', NULL)",
        )
        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            "INSERT INTO copilot_cases (source_kind, schedule_key, status, closed_at) "
            "VALUES ('schedule', 'k-5', 'open', now())",
        )
        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            "INSERT INTO copilot_cases (source_kind, schedule_key, status) VALUES ('schedule', 'k-6', 'running')",
        )

    run_with_pool(test_database_url, scenario)


def test_excerpts_and_close_case_are_independent_and_idempotent(test_database_url: str) -> None:
    async def scenario(pool: AsyncConnectionPool) -> None:
        admin_id = await _account(pool, "excerpt-admin@example.com")
        other_id = await _account(pool, "other-admin@example.com")
        case = await _open_scheduled(pool, "case-close")
        approved_at = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)

        first = await copilot_cases.add_approved_excerpt(
            pool,
            case_id=case.id,
            source_field="feedback_note",
            redacted_text="[đã che] Ghi chú phản hồi",
            approved_by_account_id=admin_id,
            approved_at=approved_at,
        )
        second = await copilot_cases.add_approved_excerpt(
            pool,
            case_id=case.id,
            source_field="trace_question",
            redacted_text="[đã che] Câu hỏi",
            approved_by_account_id=admin_id,
        )
        assert first.revoked_at is None and first.approved_at == approved_at
        assert [item.id for item in await copilot_cases.list_excerpts(pool, case_id=case.id)] == [
            first.id,
            second.id,
        ]
        with pytest.raises(ValueError):
            await copilot_cases.add_approved_excerpt(
                pool,
                case_id=case.id,
                source_field="feedback_note",
                redacted_text="   ",
                approved_by_account_id=admin_id,
            )
        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            "INSERT INTO copilot_approved_excerpts (case_id, source_field, redacted_text, approved_by_account_id) "
            "VALUES (%s, 'feedback_note', '   ', %s)",
            (case.id, admin_id),
        )

        revoked_at = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
        revoked = await copilot_cases.revoke_excerpt(
            pool, case_id=case.id, excerpt_id=first.id, revoked_at=revoked_at
        )
        assert revoked is not None
        assert revoked.revoked_at == revoked_at and revoked.redacted_text == first.redacted_text
        re_revoked = await copilot_cases.revoke_excerpt(
            pool,
            case_id=case.id,
            excerpt_id=first.id,
            revoked_at=datetime(2026, 12, 8, 9, 0, tzinfo=UTC),
        )
        assert re_revoked is not None and re_revoked.revoked_at == revoked_at
        assert [item.id for item in await copilot_cases.list_excerpts(pool, case_id=case.id)] == [second.id]
        assert {
            item.id for item in await copilot_cases.list_excerpts(pool, case_id=case.id, include_revoked=True)
        } == {first.id, second.id}
        assert await copilot_cases.revoke_excerpt(pool, case_id=999999, excerpt_id=second.id) is None
        assert [item.id for item in await copilot_cases.list_excerpts(pool, case_id=case.id)] == [second.id]

        closed_at = datetime(2026, 12, 9, 9, 0, tzinfo=UTC)
        closed = await copilot_cases.close_case(
            pool, case_id=case.id, closed_by_account_id=admin_id, closed_at=closed_at
        )
        assert closed is not None
        assert closed.status == "closed" and closed.closed_at == closed_at
        assert closed.closed_by_account_id == admin_id
        closed_again = await copilot_cases.close_case(
            pool,
            case_id=case.id,
            closed_by_account_id=other_id,
            closed_at=closed_at + timedelta(days=1),
        )
        assert closed_again == closed
        assert await copilot_cases.close_case(pool, case_id=999999, closed_by_account_id=admin_id) is None

        async with pool.connection() as conn:
            row = await (
                await conn.execute(
                    "SELECT (SELECT count(*) FROM copilot_approvals), "
                    "(SELECT count(*) FROM copilot_feedback_resolutions)"
                )
            ).fetchone()
        assert row == (0, 0)

    run_with_pool(test_database_url, scenario)


def test_feedback_resolution_uses_composite_key_and_leaves_existing_tables_untouched(
    test_database_url: str,
) -> None:
    async def scenario(pool: AsyncConnectionPool) -> None:
        admin_id = await _account(pool, "resolution-admin@example.com")
        async with pool.connection() as conn, conn.cursor() as cur:
            await cur.execute("INSERT INTO traces (question, status) VALUES ('câu hỏi', 'answer') RETURNING id")
            trace_id = int((await cur.fetchone())[0])
            await cur.execute(
                "INSERT INTO feedback (trace_id, rating, note) VALUES (%s, 1, 'ghi chú cũ') RETURNING id",
                (trace_id,),
            )
            rating_id = int((await cur.fetchone())[0])
            await cur.execute(
                "INSERT INTO citation_reports (trace_id, chunk_id, reason, note) "
                "VALUES (%s, 'chunk-1', 'sai_so_hieu', 'ghi chú cũ') RETURNING id",
                (trace_id,),
            )
            citation_id = int((await cur.fetchone())[0])
        assert rating_id == citation_id == 1

        async def snapshots() -> tuple[list[tuple], list[tuple], list[tuple]]:
            async with pool.connection() as conn:
                cur = await conn.execute("SELECT id, rating, note FROM feedback ORDER BY id")
                feedback = list(await cur.fetchall())
                cur = await conn.execute(
                    "SELECT id, chunk_id, reason, note FROM citation_reports ORDER BY id"
                )
                citations = list(await cur.fetchall())
                cur = await conn.execute("SELECT id, question, status FROM traces ORDER BY id")
                traces = list(await cur.fetchall())
            return feedback, citations, traces

        before = await snapshots()
        case = await _open_scheduled(pool, "case-resolution")
        resolved_at = datetime(2026, 12, 6, 10, 0, tzinfo=UTC)
        rating_resolution, created_rating = await copilot_cases.close_feedback(
            pool,
            feedback_kind="rating",
            feedback_id=rating_id,
            resolved_by_account_id=admin_id,
            resolution_note="đã xử lý",
            linked_case_id=case.id,
            resolved_at=resolved_at,
        )
        citation_resolution, created_citation = await copilot_cases.close_feedback(
            pool,
            feedback_kind="citation",
            feedback_id=citation_id,
            resolved_by_account_id=admin_id,
            resolution_note="đã đối chiếu",
            linked_case_id=case.id,
            resolved_at=resolved_at,
        )
        assert created_rating is True and created_citation is True
        assert rating_resolution.resolved_at == resolved_at and rating_resolution.linked_case_id == case.id
        assert await copilot_cases.get_feedback_resolution(
            pool, feedback_kind="rating", feedback_id=rating_id
        ) == rating_resolution
        assert await copilot_cases.get_feedback_resolution(
            pool, feedback_kind="citation", feedback_id=citation_id
        ) == citation_resolution

        repeated, created_again = await copilot_cases.close_feedback(
            pool,
            feedback_kind="rating",
            feedback_id=rating_id,
            resolved_by_account_id=admin_id,
            resolution_note="ghi đè",
            resolved_at=resolved_at + timedelta(days=1),
        )
        assert created_again is False
        assert repeated == rating_resolution
        assert await copilot_cases.get_feedback_resolution(
            pool, feedback_kind="rating", feedback_id=999
        ) is None

        assert await snapshots() == before
        unchanged_case = await copilot_cases.get_case(pool, case.id)
        assert unchanged_case is not None and unchanged_case.closed_at is None
        assert unchanged_case.status == "open"

    run_with_pool(test_database_url, scenario)


def test_single_active_run_and_unique_step_event_sequences(test_database_url: str) -> None:
    async def scenario(pool: AsyncConnectionPool) -> None:
        case = await _open_scheduled(pool, "case-run")
        first_run = await _insert_run(pool, case.id, status="running")
        await _expect_db_error(
            pool,
            psycopg.errors.UniqueViolation,
            "INSERT INTO copilot_runs (case_id, engine_mode, status) VALUES (%s, 'workflow', 'running')",
            (case.id,),
        )
        stopped_run = await _insert_run(pool, case.id, status="stopped")
        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            "INSERT INTO copilot_runs (case_id, engine_mode, status) VALUES (%s, 'other', 'running')",
            (case.id,),
        )
        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            "INSERT INTO copilot_runs (case_id, engine_mode, status) VALUES (%s, 'workflow', 'paused_unknown')",
            (case.id,),
        )
        async with pool.connection() as conn:
            await conn.execute("UPDATE copilot_runs SET status = 'stopped' WHERE id = %s", (first_run,))
        second_run = await _insert_run(pool, case.id, engine_mode="agent", status="running")
        assert second_run != first_run and stopped_run not in (first_run, second_run)

        async with pool.connection() as conn:
            await conn.execute(
                "INSERT INTO copilot_run_steps (run_id, step_seq, status) VALUES (%s, 0, 'completed')",
                (second_run,),
            )
        await _expect_db_error(
            pool,
            psycopg.errors.UniqueViolation,
            "INSERT INTO copilot_run_steps (run_id, step_seq, status) VALUES (%s, 0, 'started')",
            (second_run,),
        )
        async with pool.connection() as conn:
            await conn.execute(
                "INSERT INTO copilot_run_steps (run_id, step_seq, status) VALUES (%s, 1, 'started')",
                (second_run,),
            )
            await conn.execute(
                "INSERT INTO copilot_run_events (run_id, event_seq, event_type) VALUES (%s, 1, 'step_started')",
                (second_run,),
            )
        await _expect_db_error(
            pool,
            psycopg.errors.UniqueViolation,
            "INSERT INTO copilot_run_events (run_id, event_seq, event_type) VALUES (%s, 1, 'done')",
            (second_run,),
        )
        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            "INSERT INTO copilot_run_events (run_id, event_seq, event_type) VALUES (%s, 2, 'bogus')",
            (second_run,),
        )

    run_with_pool(test_database_url, scenario)


def test_approvals_are_append_only_with_mode_constraints_and_evidence_links(
    test_database_url: str,
) -> None:
    async def scenario(pool: AsyncConnectionPool) -> None:
        admin_id = await _account(pool, "approval-admin@example.com")
        case = await _open_scheduled(pool, "case-approval")
        run_id = await _insert_run(pool, case.id, status="draft_ready")
        conflict_id = await _insert_evidence(pool, case.id, kind="metadata_property")
        resolve_id = await _insert_evidence(pool, case.id, kind="effectivity_history")
        decision = {
            "verdict": "verified_no_change",
            "conflict_resolutions": [
                {
                    "conflicting_evidence_ids": [conflict_id],
                    "resolving_evidence_ids": [resolve_id],
                    "reason": "Lịch sử hiệu lực đầy đủ xác nhận chưa sửa đổi",
                }
            ],
        }
        async with pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                INSERT INTO copilot_approvals (
                    case_id, run_id, approval_mode, approved_by_account_id,
                    final_decision_json, decision
                )
                VALUES (%s, NULL, 'manual', %s, %s, 'verified_no_change')
                RETURNING id
                """,
                (case.id, admin_id, Jsonb(decision)),
            )
            manual_id = int((await cur.fetchone())[0])
            await cur.execute(
                "INSERT INTO copilot_approval_evidences (approval_id, evidence_id) VALUES (%s, %s), (%s, %s)",
                (manual_id, conflict_id, manual_id, resolve_id),
            )
            await cur.execute(
                "SELECT final_decision_json FROM copilot_approvals WHERE id = %s",
                (manual_id,),
            )
            stored_decision = (await cur.fetchone())[0]
            await cur.execute(
                "SELECT evidence_id FROM copilot_approval_evidences WHERE approval_id = %s ORDER BY evidence_id",
                (manual_id,),
            )
            linked_ids = {int(row[0]) for row in await cur.fetchall()}
        assert stored_decision == decision
        assert linked_ids == {conflict_id, resolve_id}

        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            "INSERT INTO copilot_approvals (case_id, run_id, approval_mode, approved_by_account_id, "
            "final_decision_json, decision) VALUES (%s, %s, 'manual', %s, '{}'::jsonb, 'verified_no_change')",
            (case.id, run_id, admin_id),
        )
        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            "INSERT INTO copilot_approvals (case_id, run_id, approval_mode, approved_by_account_id, "
            "final_decision_json, decision) VALUES (%s, %s, 'ai_assisted', %s, '{}'::jsonb, 'unverified')",
            (case.id, run_id, admin_id),
        )
        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            "INSERT INTO copilot_approvals (case_id, approval_mode, approved_by_account_id, "
            "final_decision_json, decision) VALUES (%s, 'manual', %s, '[]'::jsonb, 'unverified')",
            (case.id, admin_id),
        )
        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            "INSERT INTO copilot_approvals (case_id, approval_mode, approved_by_account_id, "
            "final_decision_json, decision) VALUES (%s, 'manual', %s, '{}'::jsonb, '   ')",
            (case.id, admin_id),
        )
        async with pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                INSERT INTO copilot_approvals (
                    case_id, run_id, approval_mode, approved_by_account_id,
                    agent_draft_snapshot, final_decision_json, decision
                )
                VALUES (%s, %s, 'ai_assisted', %s, %s, '{"verdict": "unverified"}'::jsonb, 'unverified')
                RETURNING id
                """,
                (case.id, run_id, admin_id, Jsonb({"verdict": "unverified"})),
            )
            ai_id = int((await cur.fetchone())[0])
            await cur.execute(
                """
                INSERT INTO copilot_approvals (
                    case_id, approval_mode, supersedes_approval_id, approved_by_account_id,
                    final_decision_json, decision
                )
                VALUES (%s, 'manual', %s, %s, %s, 'supplemented')
                RETURNING id
                """,
                (case.id, manual_id, admin_id, Jsonb({"verdict": "supplemented"})),
            )
            correction_id = int((await cur.fetchone())[0])
        assert ai_id != manual_id and correction_id not in (manual_id, ai_id)

        await _expect_db_error(
            pool,
            psycopg.errors.RaiseException,
            "UPDATE copilot_approvals SET decision = 'khác' WHERE id = %s",
            (manual_id,),
        )
        await _expect_db_error(
            pool,
            psycopg.errors.RaiseException,
            "DELETE FROM copilot_approvals WHERE id = %s",
            (manual_id,),
        )
        await _expect_db_error(
            pool,
            psycopg.errors.ForeignKeyViolation,
            "DELETE FROM copilot_evidences WHERE id = %s",
            (conflict_id,),
        )
        async with pool.connection() as conn:
            row = await (
                await conn.execute(
                    "SELECT decision, supersedes_approval_id FROM copilot_approvals "
                    "WHERE id = %s OR id = %s ORDER BY id",
                    (manual_id, correction_id),
                )
            ).fetchall()
        assert row == [("verified_no_change", None), ("supplemented", manual_id)]

    run_with_pool(test_database_url, scenario)


def test_evidence_facts_roundtrip_and_kind_constraints(test_database_url: str) -> None:
    async def scenario(pool: AsyncConnectionPool) -> None:
        case = await _open_scheduled(pool, "case-evidence")
        facts = [
            {
                "target_doc_id": "168/2024/NĐ-CP",
                "target_scope_level": "article",
                "target_provision_ref": "Điều 6",
                "locator": "Điều 6 khoản 5",
                "effect": "amended",
                "effective_on": "2026-07-01",
                "history_through": "2026-12-01",
                "origin": "extractor",
            },
            {
                "target_doc_id": "100/2019/NĐ-CP",
                "target_scope_level": "document",
                "target_provision_ref": None,
                "locator": "toàn văn",
                "effect": "repealed",
                "effective_on": "2026-01-01",
                "history_through": "2026-12-01",
                "origin": "admin",
            },
        ]
        accessed_at = datetime(2026, 12, 6, 8, 0, tzinfo=UTC)
        sha256 = "a" * 64
        async with pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                INSERT INTO copilot_evidences (
                    case_id, run_id, source_origin, evidence_kind, facts_json, url, final_url,
                    accessed_at, http_status, content_type, sha256, byte_length, storage_relpath,
                    excerpt_text, pinned_for_approval
                )
                VALUES (%s, NULL, 'fetcher', 'amending_act', %s, 'https://congbao.chinhphu.vn/a',
                        'https://congbao.chinhphu.vn/a', %s, 200, 'text/html', %s, 2048,
                        %s, 'trích đoạn', false)
                RETURNING id
                """,
                (case.id, Jsonb(facts), accessed_at, sha256, f"{sha256}.html"),
            )
            evidence_id = int((await cur.fetchone())[0])
            await cur.execute(
                "SELECT facts_json, accessed_at, evidence_kind, source_origin FROM copilot_evidences WHERE id = %s",
                (evidence_id,),
            )
            stored_facts, stored_accessed_at, kind, origin = await cur.fetchone()
            await cur.execute(
                """
                INSERT INTO copilot_evidences (case_id, source_origin, evidence_kind)
                VALUES (%s, 'admin_manual', 'metadata_property')
                RETURNING facts_json
                """,
                (case.id,),
            )
            empty_facts = (await cur.fetchone())[0]
        assert stored_facts == facts
        assert len(stored_facts) == 2
        assert stored_facts[0]["target_doc_id"] != facts[1]["target_doc_id"]
        assert stored_accessed_at == accessed_at
        assert stored_accessed_at.date().isoformat() != stored_facts[0]["effective_on"]
        assert kind == "amending_act" and origin == "fetcher"
        assert empty_facts == []

        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            "INSERT INTO copilot_evidences (case_id, source_origin, evidence_kind) "
            "VALUES (%s, 'llm_guess', 'full_text')",
            (case.id,),
        )
        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            "INSERT INTO copilot_evidences (case_id, source_origin, evidence_kind) "
            "VALUES (%s, 'fetcher', 'llm_guess')",
            (case.id,),
        )
        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            "INSERT INTO copilot_evidences (case_id, source_origin, evidence_kind, facts_json) "
            "VALUES (%s, 'fetcher', 'full_text', '{}'::jsonb)",
            (case.id,),
        )
        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            "INSERT INTO copilot_evidences (case_id, source_origin, evidence_kind, sha256) "
            "VALUES (%s, 'fetcher', 'full_text', 'abc')",
            (case.id,),
        )

    run_with_pool(test_database_url, scenario)


def test_monthly_budget_constraints_and_independent_ledger(test_database_url: str) -> None:
    async def scenario(pool: AsyncConnectionPool) -> None:
        case = await _open_scheduled(pool, "case-budget")
        run_id = await _insert_run(pool, case.id, status="stopped")
        async with pool.connection() as conn, conn.cursor() as cur:
            await cur.execute("INSERT INTO copilot_budget_months (month) VALUES ('2026-12')")
            await cur.execute(
                """
                INSERT INTO copilot_budget_reservations (month, owner_kind, run_id, step_seq, attempt, amount_usd)
                VALUES ('2026-12', 'run_call', %s, 1, 2, %s) RETURNING id
                """,
                (run_id, Decimal("0.125000")),
            )
            run_reservation = int((await cur.fetchone())[0])
            await cur.execute(
                """
                INSERT INTO copilot_budget_reservations (month, owner_kind, companion_turn_id, amount_usd)
                VALUES ('2026-12', 'companion_call', 'turn-1', %s) RETURNING id
                """,
                (Decimal("0.010000"),),
            )
            companion_reservation = int((await cur.fetchone())[0])
            await cur.execute(
                """
                INSERT INTO copilot_budget_reservations (month, owner_kind, eval_call_key, amount_usd)
                VALUES ('2026-12', 'eval_call', 'eval-case-1', %s) RETURNING id
                """,
                (Decimal("0.020000"),),
            )
            eval_reservation = int((await cur.fetchone())[0])
            await cur.execute(
                "SELECT call_state, actual_usd, settled_at FROM copilot_budget_reservations "
                "WHERE id = ANY(%s) ORDER BY id",
                ([run_reservation, companion_reservation, eval_reservation],),
            )
            reservations = await cur.fetchall()
            await cur.execute("SELECT count(*) FROM budget_days")
            chat_days = (await cur.fetchone())[0]
        assert len(reservations) == 3
        assert all(
            state == "reserved" and actual is None and settled is None
            for state, actual, settled in reservations
        )
        assert chat_days == 0

        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            "INSERT INTO copilot_budget_months (month) VALUES ('2026-13')",
        )
        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            "INSERT INTO copilot_budget_months (month, spent_usd) VALUES ('2027-01', -1)",
        )
        await _expect_db_error(
            pool,
            psycopg.errors.ForeignKeyViolation,
            "INSERT INTO copilot_budget_reservations (month, owner_kind, eval_call_key, amount_usd) "
            "VALUES ('2030-01', 'eval_call', 'eval-x', 0.01)",
        )
        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            "INSERT INTO copilot_budget_reservations (month, owner_kind, eval_call_key, amount_usd) "
            "VALUES ('2026-12', 'other', 'eval-x', 0.01)",
        )
        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            "INSERT INTO copilot_budget_reservations (month, owner_kind, eval_call_key, call_state, amount_usd) "
            "VALUES ('2026-12', 'eval_call', 'eval-x', 'bogus', 0.01)",
        )
        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            "INSERT INTO copilot_budget_reservations (month, owner_kind, companion_turn_id, amount_usd) "
            "VALUES ('2026-12', 'run_call', 'turn-x', 0.01)",
        )
        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            "INSERT INTO copilot_budget_reservations (month, owner_kind, eval_call_key, amount_usd) "
            "VALUES ('2026-12', 'eval_call', 'eval-x', 0)",
        )
        await _expect_db_error(
            pool,
            psycopg.errors.CheckViolation,
            "UPDATE copilot_budget_reservations SET actual_usd = 0.01 WHERE id = %s",
            (run_reservation,),
        )
        async with pool.connection() as conn:
            await conn.execute(
                "UPDATE copilot_budget_reservations "
                "SET call_state = 'completed', actual_usd = %s, settled_at = now() WHERE id = %s",
                (Decimal("0.100000"), run_reservation),
            )
            row = await (
                await conn.execute(
                    "SELECT call_state, actual_usd FROM copilot_budget_reservations WHERE id = %s",
                    (run_reservation,),
                )
            ).fetchone()
        assert row is not None and row[0] == "completed" and row[1] == Decimal("0.100000")

    run_with_pool(test_database_url, scenario)
