"""Bằng chứng Copilot, phiếu duyệt append-only, đóng phản hồi và dọn lưu trữ an toàn (ADR-0015 §2, §4).

Tệp bản chụp lưu ngoài Git theo nội dung (`<sha256>.<ext>`) và được quản lý bằng khóa
advisory theo từng SHA-256: writer giữ khóa transaction từ trước khi ghi tệp tới khi commit
metadata; GC giữ khóa session qua transaction xóa dòng, kiểm tra lại tham chiếu sau commit
rồi mới `unlink()`. Vì writer cũng tuần tự trên cùng khóa, không có thứ tự chen ngang nào
khiến tệp của hồ sơ mới bị xóa nhầm hay tệp của bản ghi còn hiệu lực bị mất.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import re
import stat
import tempfile
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection, AsyncCursor
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

SOURCE_ORIGINS = frozenset({"fetcher", "admin_manual"})
EVIDENCE_KINDS = frozenset(
    {
        "full_text",
        "metadata_property",
        "effectivity_history",
        "amending_act",
        "repealing_act",
        "consolidated_act",
        "official_gazette",
        "corpus_snapshot",
        "blocked_or_unreadable",
    }
)
APPROVAL_MODES = frozenset({"manual", "ai_assisted"})
FEEDBACK_KINDS = frozenset({"rating", "citation"})

RETENTION_DAYS = 90
ORPHAN_MINIMUM_AGE = timedelta(hours=24)

SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SNAPSHOT_NAME_RE = re.compile(r"^(?P<sha256>[0-9a-f]{64})\.(?P<ext>[A-Za-z0-9]{1,16})$")

_EVIDENCE_COLUMNS = (
    "id, case_id, run_id, source_origin, evidence_kind, facts_json, url, final_url, "
    "accessed_at, http_status, content_type, sha256, byte_length, storage_relpath, "
    "excerpt_text, pinned_for_approval, facts_confirmed_by_account_id, facts_confirmed_at, created_at"
)
_APPROVAL_COLUMNS = (
    "id, case_id, run_id, approval_mode, supersedes_approval_id, approved_by_account_id, "
    "agent_draft_snapshot, final_decision_json, decision, approved_at"
)
_RESOLUTION_COLUMNS = (
    "feedback_kind, feedback_id, resolved_by_account_id, resolved_at, resolution_note, linked_case_id"
)


class CopilotEvidenceError(Exception):
    """Lỗi nghiệp vụ của kho bằng chứng Copilot."""


class EvidenceNotInCase(CopilotEvidenceError):
    """Bằng chứng gắn với phiếu duyệt không tồn tại hoặc thuộc hồ sơ khác."""

    def __init__(self, evidence_ids: Sequence[int]) -> None:
        self.evidence_ids = tuple(sorted({int(item) for item in evidence_ids}))
        super().__init__(f"bằng chứng không thuộc hồ sơ hoặc không tồn tại: {list(self.evidence_ids)}")


class ApprovalNotFound(CopilotEvidenceError):
    """Bản duyệt cần đính chính không tồn tại."""


class ApprovalCaseMismatch(CopilotEvidenceError):
    """Bản duyệt cần đính chính thuộc hồ sơ khác."""


class EvidenceStorageError(CopilotEvidenceError):
    """Không thể ghi/xóa tệp bản chụp an toàn."""


@dataclass(frozen=True, slots=True)
class EvidenceRecord:
    id: int
    case_id: int
    run_id: int | None
    source_origin: str
    evidence_kind: str
    facts_json: list[dict[str, Any]]
    url: str | None
    final_url: str | None
    accessed_at: datetime
    http_status: int | None
    content_type: str | None
    sha256: str | None
    byte_length: int | None
    storage_relpath: str | None
    excerpt_text: str | None
    pinned_for_approval: bool
    facts_confirmed_by_account_id: int | None
    facts_confirmed_at: datetime | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class ApprovalRecord:
    id: int
    case_id: int
    run_id: int | None
    approval_mode: str
    supersedes_approval_id: int | None
    approved_by_account_id: int
    agent_draft_snapshot: dict[str, Any] | None
    final_decision_json: dict[str, Any]
    decision: str
    approved_at: datetime


@dataclass(frozen=True, slots=True)
class FeedbackResolution:
    feedback_kind: str
    feedback_id: int
    resolved_by_account_id: int
    resolved_at: datetime
    resolution_note: str | None
    linked_case_id: int | None


@dataclass(frozen=True, slots=True)
class PurgeReport:
    expired_case_ids: tuple[int, ...]
    deleted_evidences: int
    deleted_files: tuple[str, ...]
    errors: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ReconcileReport:
    deleted: tuple[str, ...]
    kept: tuple[str, ...]
    errors: tuple[str, ...]


def sha256_lock_key(sha256: str) -> int:
    """Khóa advisory 64-bit dùng chung cho writer (`xact`) và GC (`session`)."""
    digest = hashlib.sha256(f"copilot-evidence:{sha256}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def snapshot_filename(sha256: str, extension: str = "bin") -> str:
    _validate_sha256(sha256)
    if not re.fullmatch(r"[A-Za-z0-9]{1,16}", extension):
        raise ValueError(f"phần mở rộng tệp bản chụp không hợp lệ: {extension!r}")
    return f"{sha256}.{extension}"


def default_evidence_dir() -> Path:
    raw = os.environ.get("COPILOT_EVIDENCE_DIR", "").strip()
    if not raw:
        raise EvidenceStorageError("chưa cấu hình COPILOT_EVIDENCE_DIR cho kho bản chụp bằng chứng")
    return Path(raw)


def write_snapshot_atomically(evidence_dir: Path, sha256: str, content: bytes, extension: str = "bin") -> str:
    """Ghi tệp bản chụp theo kiểu tmp + `os.replace`; đã tồn tại thì giữ nguyên (idempotent)."""
    if hashlib.sha256(content).hexdigest() != sha256:
        raise ValueError("sha256 không khớp nội dung bản chụp")
    filename = snapshot_filename(sha256, extension)
    directory = Path(evidence_dir)
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / filename
    if os.path.lexists(destination):
        if not stat.S_ISREG(os.lstat(destination).st_mode):
            raise EvidenceStorageError(f"đích bản chụp không phải tệp thường: {destination}")
        return filename
    fd, temp_name = tempfile.mkstemp(prefix=f".{sha256}.", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, destination)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp_name)
        raise
    return filename


def _validate_sha256(value: str) -> None:
    if not SHA256_RE.fullmatch(value):
        raise ValueError(f"sha256 không hợp lệ: {value!r}")


def _validate_relpath(relpath: str, sha256: str | None) -> None:
    match = SNAPSHOT_NAME_RE.fullmatch(relpath)
    if match is None:
        raise ValueError(f"storage_relpath không đúng mẫu <sha256>.<ext>: {relpath!r}")
    if sha256 is not None and match.group("sha256") != sha256:
        raise ValueError("storage_relpath không khớp sha256")


def _safe_snapshot_path(evidence_dir: Path, relpath: str) -> Path:
    _validate_relpath(relpath, None)
    directory = Path(evidence_dir)
    path = directory / relpath
    if path.parent != directory:
        raise EvidenceStorageError(f"đường dẫn bản chụp vượt ra ngoài thư mục: {relpath!r}")
    return path


def _validate_facts(facts: Any) -> list[dict[str, Any]]:
    if not isinstance(facts, list):
        raise ValueError("facts_json phải là mảng JSON")
    if any(not isinstance(item, dict) for item in facts):
        raise ValueError("mỗi phần tử facts_json phải là đối tượng JSON")
    return facts


def _validate_choice(value: str, allowed: frozenset[str], field: str) -> None:
    if value not in allowed:
        raise ValueError(f"{field} không nằm trong danh mục: {value!r}")


def _validate_int_ids(values: Iterable[Any], field: str) -> list[int]:
    result: list[int] = []
    for value in values:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{field} chỉ được chứa số nguyên")
        result.append(value)
    return result


def _resolution_evidence_ids(final_decision: dict[str, Any]) -> list[int]:
    resolutions = final_decision.get("conflict_resolutions", [])
    if resolutions is None:
        return []
    if not isinstance(resolutions, list):
        raise ValueError("conflict_resolutions phải là mảng")
    ids: list[int] = []
    for item in resolutions:
        if not isinstance(item, dict):
            raise ValueError("mỗi conflict_resolutions phải là đối tượng")
        for field in ("conflicting_evidence_ids", "resolving_evidence_ids"):
            value = item.get(field, [])
            if not isinstance(value, list):
                raise ValueError(f"conflict_resolutions.{field} phải là mảng")
            ids.extend(_validate_int_ids(value, f"conflict_resolutions.{field}"))
    return ids


async def add_evidence(
    pool: AsyncConnectionPool,
    *,
    case_id: int,
    source_origin: str,
    evidence_kind: str,
    facts: list[dict[str, Any]] | None = None,
    url: str | None = None,
    final_url: str | None = None,
    accessed_at: datetime | None = None,
    http_status: int | None = None,
    content_type: str | None = None,
    content: bytes | None = None,
    extension: str | None = None,
    sha256: str | None = None,
    byte_length: int | None = None,
    storage_relpath: str | None = None,
    excerpt_text: str | None = None,
    run_id: int | None = None,
    facts_confirmed_by_account_id: int | None = None,
    facts_confirmed_at: datetime | None = None,
    evidence_dir: Path | None = None,
) -> EvidenceRecord:
    """Lưu một nguồn bằng chứng; có `content` thì ghi tệp nguyên tử dưới khóa SHA-256 trước khi insert."""
    _validate_choice(source_origin, SOURCE_ORIGINS, "source_origin")
    _validate_choice(evidence_kind, EVIDENCE_KINDS, "evidence_kind")
    payload = bytes(content) if content is not None else None
    validated_facts = _validate_facts([] if facts is None else facts)
    directory: Path | None = None
    relative_path = storage_relpath
    if payload is not None:
        computed = hashlib.sha256(payload).hexdigest()
        if sha256 is not None and sha256 != computed:
            raise ValueError("sha256 không khớp nội dung bản chụp")
        resolved_sha = computed
        resolved_extension = extension or "bin"
        relative_path = snapshot_filename(resolved_sha, resolved_extension)
        directory = Path(evidence_dir) if evidence_dir is not None else default_evidence_dir()
        resolved_length = len(payload)
    else:
        resolved_sha = sha256
        if resolved_sha is not None:
            _validate_sha256(resolved_sha)
        if relative_path is not None:
            _validate_relpath(relative_path, resolved_sha)
        resolved_length = byte_length
        if resolved_length is not None and resolved_length < 0:
            raise ValueError("byte_length phải không âm")
    confirmed_at = facts_confirmed_at
    if facts_confirmed_by_account_id is not None and confirmed_at is None and validated_facts:
        confirmed_at = datetime.now(UTC)

    async with pool.connection() as conn, conn.transaction():
        if payload is not None and directory is not None and resolved_sha is not None:
            async with conn.cursor() as cur:
                await cur.execute("SELECT pg_advisory_xact_lock(%s)", (sha256_lock_key(resolved_sha),))
            await asyncio.to_thread(
                write_snapshot_atomically,
                directory,
                resolved_sha,
                payload,
                extension or "bin",
            )
        async with conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                f"""
                INSERT INTO copilot_evidences (
                    case_id, run_id, source_origin, evidence_kind, facts_json, url, final_url,
                    accessed_at, http_status, content_type, sha256, byte_length, storage_relpath,
                    excerpt_text, pinned_for_approval, facts_confirmed_by_account_id, facts_confirmed_at
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, COALESCE(%s, now()), %s, %s, %s, %s, %s,
                        %s, false, %s, %s)
                RETURNING {_EVIDENCE_COLUMNS}
                """,
                (
                    case_id,
                    run_id,
                    source_origin,
                    evidence_kind,
                    Jsonb(validated_facts),
                    url,
                    final_url,
                    accessed_at,
                    http_status,
                    content_type,
                    resolved_sha,
                    resolved_length,
                    relative_path,
                    excerpt_text,
                    facts_confirmed_by_account_id,
                    confirmed_at,
                ),
            )
            row = await cur.fetchone()
    if row is None:
        raise RuntimeError("không nhận được bản ghi bằng chứng sau khi insert")
    return EvidenceRecord(**row)


async def get_evidence(pool: AsyncConnectionPool, evidence_id: int) -> EvidenceRecord | None:
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(f"SELECT {_EVIDENCE_COLUMNS} FROM copilot_evidences WHERE id = %s", (evidence_id,))
        row = await cur.fetchone()
    return EvidenceRecord(**row) if row else None


async def list_evidences(pool: AsyncConnectionPool, case_id: int) -> list[EvidenceRecord]:
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_EVIDENCE_COLUMNS} FROM copilot_evidences WHERE case_id = %s ORDER BY id",
            (case_id,),
        )
        rows = await cur.fetchall()
    return [EvidenceRecord(**row) for row in rows]


async def record_approval(
    pool: AsyncConnectionPool,
    *,
    case_id: int,
    approved_by_account_id: int,
    decision: str,
    final_decision: dict[str, Any],
    evidence_ids: Sequence[int] = (),
    approval_mode: str = "manual",
    run_id: int | None = None,
    agent_draft_snapshot: dict[str, Any] | None = None,
    supersedes_approval_id: int | None = None,
    approved_at: datetime | None = None,
) -> ApprovalRecord:
    """Ghi phiếu duyệt/đính chính append-only, gắn và ghim mọi bằng chứng trong một transaction."""
    _validate_choice(approval_mode, APPROVAL_MODES, "approval_mode")
    if approval_mode == "manual":
        if run_id is not None:
            raise ValueError("duyệt thủ công không được có run_id")
        if agent_draft_snapshot is not None:
            raise ValueError("duyệt thủ công không được có agent_draft_snapshot")
    else:
        if run_id is None:
            raise ValueError("duyệt ai_assisted bắt buộc có run_id")
        if not isinstance(agent_draft_snapshot, dict):
            raise ValueError("duyệt ai_assisted bắt buộc có agent_draft_snapshot")
    if not isinstance(decision, str) or not decision.strip():
        raise ValueError("decision không được để trống")
    if not isinstance(final_decision, dict):
        raise ValueError("final_decision phải là đối tượng JSON")
    explicit_ids = _validate_int_ids(evidence_ids, "evidence_ids")
    resolution_ids = _resolution_evidence_ids(final_decision)
    linked_ids = sorted(set(explicit_ids) | set(resolution_ids))

    async with pool.connection() as conn, conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        if supersedes_approval_id is not None:
            await cur.execute(
                "SELECT case_id FROM copilot_approvals WHERE id = %s",
                (supersedes_approval_id,),
            )
            previous = await cur.fetchone()
            if previous is None:
                raise ApprovalNotFound(f"không tìm thấy bản duyệt cần đính chính: {supersedes_approval_id}")
            if previous["case_id"] != case_id:
                raise ApprovalCaseMismatch("bản duyệt cần đính chính thuộc hồ sơ khác")
        if linked_ids:
            await cur.execute(
                "SELECT id FROM copilot_evidences WHERE case_id = %s AND id = ANY(%s)",
                (case_id, linked_ids),
            )
            found = {int(row["id"]) for row in await cur.fetchall()}
            if found != set(linked_ids):
                raise EvidenceNotInCase(sorted(set(linked_ids) - found))
        await cur.execute(
            f"""
            INSERT INTO copilot_approvals (
                case_id, run_id, approval_mode, supersedes_approval_id,
                approved_by_account_id, agent_draft_snapshot, final_decision_json,
                decision, approved_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, COALESCE(%s, now()))
            RETURNING {_APPROVAL_COLUMNS}
            """,
            (
                case_id,
                run_id,
                approval_mode,
                supersedes_approval_id,
                approved_by_account_id,
                Jsonb(agent_draft_snapshot) if agent_draft_snapshot is not None else None,
                Jsonb(final_decision),
                decision,
                approved_at,
            ),
        )
        approval_row = await cur.fetchone()
        if approval_row is None:
            raise RuntimeError("không nhận được phiếu duyệt sau khi insert")
        if linked_ids:
            await cur.execute(
                """
                INSERT INTO copilot_approval_evidences (approval_id, evidence_id)
                SELECT %s, unnest(%s::bigint[])
                """,
                (approval_row["id"], linked_ids),
            )
            await cur.execute(
                "UPDATE copilot_evidences SET pinned_for_approval = true WHERE id = ANY(%s)",
                (linked_ids,),
            )
        await cur.execute(
            "UPDATE copilot_cases SET status = 'approved', updated_at = now() WHERE id = %s",
            (case_id,),
        )
    return ApprovalRecord(**approval_row)


async def get_approval(pool: AsyncConnectionPool, approval_id: int) -> ApprovalRecord | None:
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(f"SELECT {_APPROVAL_COLUMNS} FROM copilot_approvals WHERE id = %s", (approval_id,))
        row = await cur.fetchone()
    return ApprovalRecord(**row) if row else None


async def list_approvals(pool: AsyncConnectionPool, case_id: int) -> list[ApprovalRecord]:
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_APPROVAL_COLUMNS} FROM copilot_approvals WHERE case_id = %s ORDER BY id",
            (case_id,),
        )
        rows = await cur.fetchall()
    return [ApprovalRecord(**row) for row in rows]


async def list_approval_evidence_ids(pool: AsyncConnectionPool, approval_id: int) -> list[int]:
    async with pool.connection() as conn, conn.cursor() as cur:
        await cur.execute(
            "SELECT evidence_id FROM copilot_approval_evidences WHERE approval_id = %s ORDER BY evidence_id",
            (approval_id,),
        )
        rows = await cur.fetchall()
    return [int(row[0]) for row in rows]


async def close_feedback(
    pool: AsyncConnectionPool,
    *,
    feedback_kind: str,
    feedback_id: int,
    resolved_by_account_id: int,
    resolution_note: str | None = None,
    linked_case_id: int | None = None,
    resolved_at: datetime | None = None,
) -> FeedbackResolution:
    """Đóng phản hồi theo khóa kép, tách biệt hoàn toàn với bảng `feedback`/`citation_reports`/`traces`."""
    _validate_choice(feedback_kind, FEEDBACK_KINDS, "feedback_kind")
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            INSERT INTO copilot_feedback_resolutions (
                feedback_kind, feedback_id, resolved_by_account_id, resolved_at,
                resolution_note, linked_case_id
            )
            VALUES (%s, %s, %s, COALESCE(%s, now()), %s, %s)
            ON CONFLICT (feedback_kind, feedback_id) DO NOTHING
            RETURNING {_RESOLUTION_COLUMNS}
            """,
            (
                feedback_kind,
                feedback_id,
                resolved_by_account_id,
                resolved_at,
                resolution_note,
                linked_case_id,
            ),
        )
        row = await cur.fetchone()
        if row is None:
            await cur.execute(
                f"""
                SELECT {_RESOLUTION_COLUMNS}
                FROM copilot_feedback_resolutions
                WHERE feedback_kind = %s AND feedback_id = %s
                """,
                (feedback_kind, feedback_id),
            )
            row = await cur.fetchone()
    if row is None:
        raise RuntimeError("không đọc được bản ghi đóng phản hồi")
    return FeedbackResolution(**row)


async def get_feedback_resolution(
    pool: AsyncConnectionPool,
    *,
    feedback_kind: str,
    feedback_id: int,
) -> FeedbackResolution | None:
    _validate_choice(feedback_kind, FEEDBACK_KINDS, "feedback_kind")
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            SELECT {_RESOLUTION_COLUMNS}
            FROM copilot_feedback_resolutions
            WHERE feedback_kind = %s AND feedback_id = %s
            """,
            (feedback_kind, feedback_id),
        )
        row = await cur.fetchone()
    return FeedbackResolution(**row) if row else None


async def _delete_expired_temp(cur: AsyncCursor[dict[str, Any]], case_ids: Sequence[int]) -> int:
    await cur.execute(
        """
        DELETE FROM copilot_run_steps
        WHERE run_id IN (SELECT id FROM copilot_runs WHERE case_id = ANY(%s))
        """,
        (list(case_ids),),
    )
    await cur.execute(
        """
        DELETE FROM copilot_run_events
        WHERE run_id IN (SELECT id FROM copilot_runs WHERE case_id = ANY(%s))
        """,
        (list(case_ids),),
    )
    await cur.execute(
        """
        UPDATE copilot_runs
        SET state_json = '{}'::jsonb, updated_at = now()
        WHERE case_id = ANY(%s) AND state_json <> '{}'::jsonb
        """,
        (list(case_ids),),
    )
    await cur.execute("DELETE FROM copilot_approved_excerpts WHERE case_id = ANY(%s)", (list(case_ids),))
    await cur.execute(
        """
        DELETE FROM copilot_evidences e
        WHERE e.case_id = ANY(%s)
          AND e.pinned_for_approval = false
          AND NOT EXISTS (
              SELECT 1 FROM copilot_approval_evidences ae WHERE ae.evidence_id = e.id
          )
        """,
        (list(case_ids),),
    )
    return max(cur.rowcount or 0, 0)


async def _release_session_lock(conn: AsyncConnection[Any], key: int) -> None:
    try:
        await conn.execute("SELECT pg_advisory_unlock(%s)", (key,))
        await conn.commit()
    except BaseException:
        with contextlib.suppress(Exception):
            await conn.close()


async def _acquire_session_lock(conn: AsyncConnection[Any], key: int) -> None:
    await conn.execute("SELECT pg_advisory_lock(%s)", (key,))
    await conn.commit()


def _unlink_snapshot(evidence_dir: Path, relpath: str) -> bool:
    path = _safe_snapshot_path(evidence_dir, relpath)
    try:
        os.unlink(path)
    except FileNotFoundError:
        return False
    return True


async def purge_expired_cases(
    pool: AsyncConnectionPool,
    *,
    evidence_dir: Path,
    now: datetime | None = None,
    retention_days: int = RETENTION_DAYS,
) -> PurgeReport:
    """Dọn dữ liệu tạm của hồ sơ đã đóng quá hạn; chỉ xóa tệp sau commit và khi không còn tham chiếu."""
    cutoff = (now or datetime.now(UTC)) - timedelta(days=retention_days)
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "SELECT id FROM copilot_cases WHERE closed_at IS NOT NULL AND closed_at < %s ORDER BY id",
            (cutoff,),
        )
        expired_ids = [int(row["id"]) for row in await cur.fetchall()]
        if not expired_ids:
            return PurgeReport(expired_case_ids=(), deleted_evidences=0, deleted_files=(), errors=())
        await cur.execute(
            """
            SELECT DISTINCT e.sha256
            FROM copilot_evidences e
            WHERE e.case_id = ANY(%s)
              AND e.pinned_for_approval = false
              AND e.sha256 IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM copilot_approval_evidences ae WHERE ae.evidence_id = e.id
              )
            ORDER BY e.sha256
            """,
            (expired_ids,),
        )
        candidate_shas = [str(row["sha256"]) for row in await cur.fetchall()]

    deleted_evidences = 0
    deleted_files: list[str] = []
    errors: list[str] = []
    ran_delete = False
    for sha256 in candidate_shas:
        key = sha256_lock_key(sha256)
        async with pool.connection() as conn:
            locked = False
            try:
                await _acquire_session_lock(conn, key)
                locked = True
                relpaths: set[str] = set()
                still_referenced = True
                batch_deleted = 0
                async with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
                    await cur.execute(
                        """
                        SELECT DISTINCT e.storage_relpath
                        FROM copilot_evidences e
                        WHERE e.case_id = ANY(%s)
                          AND e.sha256 = %s
                          AND e.pinned_for_approval = false
                          AND e.storage_relpath IS NOT NULL
                          AND NOT EXISTS (
                              SELECT 1 FROM copilot_approval_evidences ae WHERE ae.evidence_id = e.id
                          )
                        """,
                        (expired_ids, sha256),
                    )
                    relpaths = {str(row["storage_relpath"]) for row in await cur.fetchall()}
                    batch_deleted = await _delete_expired_temp(cur, expired_ids)
                    await cur.execute(
                        "SELECT EXISTS (SELECT 1 FROM copilot_evidences WHERE sha256 = %s) AS present",
                        (sha256,),
                    )
                    row = await cur.fetchone()
                    still_referenced = bool(row and row["present"])
                deleted_evidences += batch_deleted
                ran_delete = True
                if not still_referenced:
                    for relpath in sorted(relpaths):
                        try:
                            if _unlink_snapshot(evidence_dir, relpath):
                                deleted_files.append(relpath)
                        except (OSError, EvidenceStorageError, ValueError) as exc:
                            errors.append(f"{relpath}: {exc}")
            except Exception as exc:
                errors.append(f"sha256={sha256}: {exc}")
            finally:
                if locked:
                    await _release_session_lock(conn, key)

    if not ran_delete:
        async with pool.connection() as conn, conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
            deleted_evidences += await _delete_expired_temp(cur, expired_ids)

    return PurgeReport(
        expired_case_ids=tuple(expired_ids),
        deleted_evidences=deleted_evidences,
        deleted_files=tuple(deleted_files),
        errors=tuple(errors),
    )


def _scan_snapshot_candidates(
    evidence_dir: Path, cutoff_ts: float, errors: list[str]
) -> list[tuple[str, str, Path]]:
    candidates: list[tuple[str, str, Path]] = []
    try:
        iterator = os.scandir(evidence_dir)
    except FileNotFoundError:
        return candidates
    except OSError as exc:
        errors.append(f"{evidence_dir}: {exc}")
        return candidates
    with iterator:
        for entry in iterator:
            match = SNAPSHOT_NAME_RE.fullmatch(entry.name)
            if match is None:
                continue
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError as exc:
                errors.append(f"{entry.name}: {exc}")
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            if st.st_mtime >= cutoff_ts:
                continue
            candidates.append((entry.name, match.group("sha256"), Path(entry.path)))
    return candidates


def _recheck_file(path: Path, cutoff_ts: float) -> bool:
    """Tệp thường (không symlink), không đổi inode, vẫn quá tuổi tối thiểu; không theo symlink."""
    try:
        lst = os.lstat(path)
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(lst.st_mode) or lst.st_mtime >= cutoff_ts:
        return False
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        fst = os.fstat(fd)
    finally:
        os.close(fd)
    if not stat.S_ISREG(fst.st_mode) or fst.st_mtime >= cutoff_ts:
        return False
    return (fst.st_dev, fst.st_ino) == (lst.st_dev, lst.st_ino)


async def reconcile_orphan_files(
    pool: AsyncConnectionPool,
    *,
    evidence_dir: Path,
    now: datetime | None = None,
    minimum_age: timedelta = ORPHAN_MINIMUM_AGE,
) -> ReconcileReport:
    """Đối soát tệp bản chụp mồ côi; dưới khóa session kiểm lại tệp và tham chiếu DB trước khi xóa."""
    current = now or datetime.now(UTC)
    cutoff_ts = (current - minimum_age).timestamp()
    deleted: list[str] = []
    kept: list[str] = []
    errors: list[str] = []
    candidates = _scan_snapshot_candidates(Path(evidence_dir), cutoff_ts, errors)
    for name, sha256, path in candidates:
        key = sha256_lock_key(sha256)
        try:
            async with pool.connection() as conn:
                locked = False
                try:
                    await _acquire_session_lock(conn, key)
                    locked = True
                    if not await asyncio.to_thread(_recheck_file, path, cutoff_ts):
                        kept.append(name)
                        continue
                    async with conn.transaction(), conn.cursor() as cur:
                        await cur.execute(
                            "SELECT 1 FROM copilot_evidences WHERE sha256 = %s LIMIT 1",
                            (sha256,),
                        )
                        referenced = await cur.fetchone() is not None
                    if referenced:
                        kept.append(name)
                        continue
                    try:
                        os.unlink(path)
                    except FileNotFoundError:
                        continue
                    except OSError as exc:
                        kept.append(name)
                        errors.append(f"{name}: {exc}")
                        continue
                    deleted.append(name)
                finally:
                    if locked:
                        await _release_session_lock(conn, key)
        except Exception as exc:
            kept.append(name)
            errors.append(f"{name}: {exc}")
    return ReconcileReport(deleted=tuple(deleted), kept=tuple(kept), errors=tuple(errors))
