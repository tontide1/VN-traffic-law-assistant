"""Repository hồ sơ Copilot, trích đoạn đã duyệt, đóng hồ sơ và đóng phản hồi (ADR-0015 §2, §4).

Tách bạch ba thao tác độc lập: duyệt phiếu nằm ở `copilot_evidence.py`, đóng phản hồi
(`copilot_feedback_resolutions`) và đóng hồ sơ (`closed_at`) nằm ở đây. Không sửa các bảng
`feedback`, `citation_reports`, `traces` hiện có.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool


async def get_feedback_ref(pool: AsyncConnectionPool, kind: str, feedback_id: int) -> dict[str, object] | None:
    query = """
        SELECT 'rating' AS kind, f.id, f.trace_id, f.rating, f.note, f.created_at,
               t.status AS trace_status, t.intent
        FROM feedback f JOIN traces t ON t.id = f.trace_id WHERE f.id = %s
    """ if kind == "rating" else """
        SELECT 'citation' AS kind, c.id, c.trace_id, c.chunk_id, c.reason, c.note, c.created_at,
               t.status AS trace_status, t.intent
        FROM citation_reports c JOIN traces t ON t.id = c.trace_id WHERE c.id = %s
    """
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(query, (feedback_id,))
        return await cur.fetchone()


async def get_chunk_doc_id(pool: AsyncConnectionPool, chunk_id: str | None) -> str | None:
    if not chunk_id:
        return None
    async with pool.connection() as conn:
        row = await (await conn.execute("SELECT doc_id FROM chunks WHERE chunk_id = %s", (chunk_id,))).fetchone()
    return str(row[0]) if row and row[0] else None


CASE_SOURCE_KINDS = frozenset({"schedule", "feedback"})
FEEDBACK_KINDS = frozenset({"rating", "citation"})
CASE_SCOPE_LEVELS = frozenset({"document", "article", "clause", "point", "annex"})
CASE_STATUSES = frozenset({"open", "unverified", "ready_for_review", "approved", "closed"})

DEFAULT_LIST_LIMIT = 50
MAX_LIST_LIMIT = 200

_CASE_COLUMNS = (
    "id, source_kind, schedule_key, feedback_kind, feedback_id, target_doc_id, target_scope_level, "
    "target_provision_ref, check_as_of_date, status, due_at, closed_at, closed_by_account_id, "
    "created_at, updated_at"
)
_EXCERPT_COLUMNS = (
    "id, case_id, source_field, redacted_text, approved_by_account_id, approved_at, revoked_at"
)
_RESOLUTION_COLUMNS = (
    "feedback_kind, feedback_id, resolved_by_account_id, resolved_at, resolution_note, linked_case_id"
)


@dataclass(frozen=True, slots=True)
class CaseRecord:
    id: int
    source_kind: str
    schedule_key: str | None
    feedback_kind: str | None
    feedback_id: int | None
    target_doc_id: str | None
    target_scope_level: str
    target_provision_ref: str | None
    check_as_of_date: date
    status: str
    due_at: datetime | None
    closed_at: datetime | None
    closed_by_account_id: int | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class ApprovedExcerpt:
    id: int
    case_id: int
    source_field: str
    redacted_text: str
    approved_by_account_id: int
    approved_at: datetime
    revoked_at: datetime | None


@dataclass(frozen=True, slots=True)
class FeedbackResolution:
    feedback_kind: str
    feedback_id: int
    resolved_by_account_id: int
    resolved_at: datetime
    resolution_note: str | None
    linked_case_id: int | None


def _require_choice(value: str, choices: frozenset[str], field: str) -> None:
    if value not in choices:
        raise ValueError(f"{field} không hợp lệ: {value!r}")


def _require_text(value: str | None, field: str) -> str:
    if value is None or not value.strip():
        raise ValueError(f"{field} không được rỗng")
    return value


def _require_positive_int(value: int, field: str) -> None:
    if value <= 0:
        raise ValueError(f"{field} phải lớn hơn 0")


def _clamp_limit(limit: int) -> int:
    return min(max(int(limit), 1), MAX_LIST_LIMIT)


def _clamp_offset(offset: int) -> int:
    return max(int(offset), 0)


def _case_from_row(row: dict) -> CaseRecord:
    return CaseRecord(**row)


def _excerpt_from_row(row: dict) -> ApprovedExcerpt:
    return ApprovedExcerpt(**row)


def _resolution_from_row(row: dict) -> FeedbackResolution:
    return FeedbackResolution(**row)


async def get_case(pool: AsyncConnectionPool, case_id: int) -> CaseRecord | None:
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(f"SELECT {_CASE_COLUMNS} FROM copilot_cases WHERE id = %s", (case_id,))
        row = await cur.fetchone()
    return _case_from_row(row) if row else None


async def get_case_by_feedback(
    pool: AsyncConnectionPool, *, feedback_kind: str, feedback_id: int
) -> CaseRecord | None:
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_CASE_COLUMNS} FROM copilot_cases WHERE feedback_kind = %s AND feedback_id = %s",
            (feedback_kind, feedback_id),
        )
        row = await cur.fetchone()
    return _case_from_row(row) if row else None


async def list_cases(
    pool: AsyncConnectionPool,
    *,
    source_kind: str | None = None,
    status: str | None = None,
    due_on_or_before: datetime | None = None,
    limit: int = DEFAULT_LIST_LIMIT,
    offset: int = 0,
) -> list[CaseRecord]:
    conditions: list[str] = []
    params: list[object] = []
    if source_kind is not None:
        _require_choice(source_kind, CASE_SOURCE_KINDS, "source_kind")
        conditions.append("source_kind = %s")
        params.append(source_kind)
    if status is not None:
        _require_choice(status, CASE_STATUSES, "status")
        conditions.append("status = %s")
        params.append(status)
    if due_on_or_before is not None:
        conditions.append("due_at IS NOT NULL AND due_at <= %s")
        params.append(due_on_or_before)
    where = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    params.extend((_clamp_limit(limit), _clamp_offset(offset)))
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_CASE_COLUMNS} FROM copilot_cases {where} "
            "ORDER BY created_at DESC, id DESC LIMIT %s OFFSET %s",
            params,
        )
        rows = await cur.fetchall()
    return [_case_from_row(row) for row in rows]


async def _insert_or_get_case(
    cur,
    *,
    insert_sql: str,
    insert_params: tuple[object, ...],
    lookup_sql: str,
    lookup_params: tuple[object, ...],
) -> tuple[CaseRecord, bool]:
    await cur.execute(insert_sql, insert_params)
    row = await cur.fetchone()
    if row is not None:
        return _case_from_row(row), True
    await cur.execute(lookup_sql, lookup_params)
    existing = await cur.fetchone()
    if existing is None:
        raise RuntimeError("Không đọc lại được hồ sơ Copilot sau khi chèn trùng khóa")
    return _case_from_row(existing), False


async def open_case_from_feedback(
    pool: AsyncConnectionPool,
    *,
    feedback_kind: str,
    feedback_id: int,
    target_doc_id: str | None = None,
    target_scope_level: str = "document",
    target_provision_ref: str | None = None,
    check_as_of_date: date | None = None,
    due_at: datetime | None = None,
) -> tuple[CaseRecord, bool]:
    """Mở hoặc lấy lại hồ sơ theo `(feedback_kind, feedback_id)`; trả `(hồ sơ, vừa_tạo)`."""
    _require_choice(feedback_kind, FEEDBACK_KINDS, "feedback_kind")
    _require_positive_int(feedback_id, "feedback_id")
    _require_choice(target_scope_level, CASE_SCOPE_LEVELS, "target_scope_level")
    if target_scope_level != "document":
        _require_text(target_provision_ref, "target_provision_ref")
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        return await _insert_or_get_case(
            cur,
            insert_sql=f"""
                INSERT INTO copilot_cases (
                    source_kind, feedback_kind, feedback_id, target_doc_id, target_scope_level,
                    target_provision_ref, check_as_of_date, due_at
                )
                VALUES ('feedback', %s, %s, %s, %s, %s,
                        COALESCE(%s::date, (now() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date), %s)
                ON CONFLICT (feedback_kind, feedback_id) DO NOTHING
                RETURNING {_CASE_COLUMNS}
            """,
            insert_params=(
                feedback_kind,
                feedback_id,
                target_doc_id,
                target_scope_level,
                target_provision_ref,
                check_as_of_date,
                due_at,
            ),
            lookup_sql=(
                f"SELECT {_CASE_COLUMNS} FROM copilot_cases "
                "WHERE feedback_kind = %s AND feedback_id = %s"
            ),
            lookup_params=(feedback_kind, feedback_id),
        )


async def open_scheduled_case(
    pool: AsyncConnectionPool,
    *,
    schedule_key: str,
    target_doc_id: str | None = None,
    target_scope_level: str = "document",
    target_provision_ref: str | None = None,
    check_as_of_date: date | None = None,
    due_at: datetime | None = None,
) -> tuple[CaseRecord, bool]:
    """Mở hoặc lấy lại việc theo `schedule_key` (idempotent khi PC tắt qua kỳ — AC08)."""
    _require_text(schedule_key, "schedule_key")
    _require_choice(target_scope_level, CASE_SCOPE_LEVELS, "target_scope_level")
    if target_scope_level != "document":
        _require_text(target_provision_ref, "target_provision_ref")
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        return await _insert_or_get_case(
            cur,
            insert_sql=f"""
                INSERT INTO copilot_cases (
                    source_kind, schedule_key, target_doc_id, target_scope_level,
                    target_provision_ref, check_as_of_date, due_at
                )
                VALUES ('schedule', %s, %s, %s, %s,
                        COALESCE(%s::date, (now() AT TIME ZONE 'Asia/Ho_Chi_Minh')::date), %s)
                ON CONFLICT (schedule_key) DO NOTHING
                RETURNING {_CASE_COLUMNS}
            """,
            insert_params=(
                schedule_key,
                target_doc_id,
                target_scope_level,
                target_provision_ref,
                check_as_of_date,
                due_at,
            ),
            lookup_sql=f"SELECT {_CASE_COLUMNS} FROM copilot_cases WHERE schedule_key = %s",
            lookup_params=(schedule_key,),
        )


async def set_case_status(pool: AsyncConnectionPool, *, case_id: int, status: str) -> CaseRecord | None:
    """Đổi trạng thái hồ sơ mở; đóng hồ sơ phải đi qua `close_case` để ghi `closed_at`."""
    _require_choice(status, CASE_STATUSES, "status")
    if status == "closed":
        raise ValueError("Đóng hồ sơ phải dùng close_case để ghi closed_at")
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            "UPDATE copilot_cases SET status = %s, updated_at = now() "
            f"WHERE id = %s AND closed_at IS NULL RETURNING {_CASE_COLUMNS}",
            (status, case_id),
        )
        row = await cur.fetchone()
    return _case_from_row(row) if row else None


async def close_case(
    pool: AsyncConnectionPool,
    *,
    case_id: int,
    closed_by_account_id: int,
    closed_at: datetime | None = None,
) -> CaseRecord | None:
    """Đóng hồ sơ độc lập, ghi `closed_at` đúng một lần để bắt đầu đồng hồ lưu giữ 90 ngày."""
    moment = closed_at or datetime.now(UTC)
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            UPDATE copilot_cases
            SET status = 'closed',
                closed_at = COALESCE(closed_at, %s),
                closed_by_account_id = COALESCE(closed_by_account_id, %s),
                updated_at = CASE WHEN closed_at IS NULL THEN now() ELSE updated_at END
            WHERE id = %s
            RETURNING {_CASE_COLUMNS}
            """,
            (moment, closed_by_account_id, case_id),
        )
        row = await cur.fetchone()
    return _case_from_row(row) if row else None


async def add_approved_excerpt(
    pool: AsyncConnectionPool,
    *,
    case_id: int,
    source_field: str,
    redacted_text: str,
    approved_by_account_id: int,
    approved_at: datetime | None = None,
) -> ApprovedExcerpt:
    """Duyệt riêng một trích đoạn đã che PII; không tự duyệt cả hồ sơ."""
    _require_text(source_field, "source_field")
    _require_text(redacted_text, "redacted_text")
    moment = approved_at or datetime.now(UTC)
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            INSERT INTO copilot_approved_excerpts (
                case_id, source_field, redacted_text, approved_by_account_id, approved_at
            )
            VALUES (%s, %s, %s, %s, %s)
            RETURNING {_EXCERPT_COLUMNS}
            """,
            (case_id, source_field, redacted_text, approved_by_account_id, moment),
        )
        row = await cur.fetchone()
    return _excerpt_from_row(row)


async def revoke_excerpt(
    pool: AsyncConnectionPool,
    *,
    case_id: int,
    excerpt_id: int,
    revoked_at: datetime | None = None,
) -> ApprovedExcerpt | None:
    """Thu hồi trích đoạn của đúng hồ sơ; giữ nguyên mốc thu hồi đầu tiên khi gọi lại."""
    moment = revoked_at or datetime.now(UTC)
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            UPDATE copilot_approved_excerpts
            SET revoked_at = COALESCE(revoked_at, %s)
            WHERE id = %s AND case_id = %s
            RETURNING {_EXCERPT_COLUMNS}
            """,
            (moment, excerpt_id, case_id),
        )
        row = await cur.fetchone()
    return _excerpt_from_row(row) if row else None


async def list_excerpts(
    pool: AsyncConnectionPool,
    *,
    case_id: int,
    include_revoked: bool = False,
) -> list[ApprovedExcerpt]:
    condition = "" if include_revoked else " AND revoked_at IS NULL"
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_EXCERPT_COLUMNS} FROM copilot_approved_excerpts WHERE case_id = %s{condition} ORDER BY id",
            (case_id,),
        )
        rows = await cur.fetchall()
    return [_excerpt_from_row(row) for row in rows]


async def close_feedback(
    pool: AsyncConnectionPool,
    *,
    feedback_kind: str,
    feedback_id: int,
    resolved_by_account_id: int,
    resolution_note: str | None = None,
    linked_case_id: int | None = None,
    resolved_at: datetime | None = None,
) -> tuple[FeedbackResolution, bool]:
    """Đóng một phản hồi theo khóa kép; trả `(bản_ghi, vừa_tạo)` và không ghi đè bản đã có."""
    _require_choice(feedback_kind, FEEDBACK_KINDS, "feedback_kind")
    _require_positive_int(feedback_id, "feedback_id")
    moment = resolved_at or datetime.now(UTC)
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"""
            INSERT INTO copilot_feedback_resolutions (
                feedback_kind, feedback_id, resolved_by_account_id, resolved_at,
                resolution_note, linked_case_id
            )
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (feedback_kind, feedback_id) DO NOTHING
            RETURNING {_RESOLUTION_COLUMNS}
            """,
            (feedback_kind, feedback_id, resolved_by_account_id, moment, resolution_note, linked_case_id),
        )
        row = await cur.fetchone()
        if row is not None:
            return _resolution_from_row(row), True
        await cur.execute(
            f"SELECT {_RESOLUTION_COLUMNS} FROM copilot_feedback_resolutions "
            "WHERE feedback_kind = %s AND feedback_id = %s",
            (feedback_kind, feedback_id),
        )
        existing = await cur.fetchone()
    if existing is None:
        raise RuntimeError("Không đọc lại được bản ghi đóng phản hồi sau khi chèn trùng khóa")
    return _resolution_from_row(existing), False


async def get_feedback_resolution(
    pool: AsyncConnectionPool, *, feedback_kind: str, feedback_id: int
) -> FeedbackResolution | None:
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            f"SELECT {_RESOLUTION_COLUMNS} FROM copilot_feedback_resolutions "
            "WHERE feedback_kind = %s AND feedback_id = %s",
            (feedback_kind, feedback_id),
        )
        row = await cur.fetchone()
    return _resolution_from_row(row) if row else None
