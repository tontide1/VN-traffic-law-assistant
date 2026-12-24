"""Đọc công khai vụ điều tra mới nhất cho chi tiết hồ sơ Copilot (Ticket 02).

Cố ý không chọn `state_json`: checkpoint thô chỉ phục vụ runtime, không trả ra API.
`draft_json` được tầng router lọc whitelist trước khi serialize.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool


@dataclass(frozen=True, slots=True)
class LatestRunRecord:
    id: int
    case_id: int
    engine_mode: str
    status: str
    step_count: int
    tool_call_count: int
    cost_usd: Decimal
    cost_unknown: bool
    last_call_uncertain: bool
    cancel_requested_at: datetime | None
    draft_json: Any | None


async def get_latest_run_for_case(
    pool: AsyncConnectionPool,
    *,
    case_id: int,
) -> LatestRunRecord | None:
    """Trả vụ mới nhất theo `id` của hồ sơ; tuyệt đối không đọc `state_json`."""
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT id, case_id, engine_mode, status, step_count, tool_call_count,
                   cost_usd, cost_unknown, last_call_uncertain, cancel_requested_at,
                   draft_json
            FROM copilot_runs
            WHERE case_id = %s
            ORDER BY id DESC
            LIMIT 1
            """,
            (case_id,),
        )
        row = await cur.fetchone()
    if row is None:
        return None
    return LatestRunRecord(
        id=int(row["id"]),
        case_id=int(row["case_id"]),
        engine_mode=str(row["engine_mode"]),
        status=str(row["status"]),
        step_count=int(row["step_count"] or 0),
        tool_call_count=int(row["tool_call_count"] or 0),
        cost_usd=row["cost_usd"],
        cost_unknown=bool(row["cost_unknown"]),
        last_call_uncertain=bool(row["last_call_uncertain"]),
        cancel_requested_at=row["cancel_requested_at"],
        draft_json=row["draft_json"],
    )
