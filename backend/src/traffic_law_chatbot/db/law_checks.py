"""Truy vấn DB cho chức năng kiểm tra văn bản luật lỗi thời và lịch định kỳ 30 ngày (ADR-0018)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

ScheduleStatus = Literal["idle", "running", "completed", "paused_budget", "stopped", "error"]
LawCheckStatus = Literal["running", "up_to_date", "outdated", "repealed", "unverified", "error"]
TriggerKind = Literal["manual", "scheduled"]

ACTIVE_DOC_STATUSES: tuple[str, ...] = ("in-force", "in-force-amended")


@dataclass(frozen=True, slots=True)
class LawCheckSchedule:
    enabled: bool
    interval_days: int
    last_run_at: datetime | None
    next_run_at: datetime | None
    last_status: ScheduleStatus
    last_summary: dict[str, Any]
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class LawCheckResult:
    id: int
    doc_id: str
    provision_ref: str | None
    trigger_kind: TriggerKind
    status: LawCheckStatus
    summary: str
    amending_docs: list[dict[str, Any]]
    sources: list[dict[str, Any]]
    cost_usd: float
    checked_by_account_id: int | None
    checked_at: datetime
    completed_at: datetime | None
    acknowledged_at: datetime | None
    acknowledged_by_account_id: int | None


@dataclass(frozen=True, slots=True)
class LawCheckDocumentRow:
    doc_id: str
    number: str
    title: str
    corpus_status: str
    effective: str | None
    loaded: bool
    latest_check: LawCheckResult | None


def _row_to_schedule(row: dict[str, Any]) -> LawCheckSchedule:
    return LawCheckSchedule(
        enabled=bool(row["enabled"]),
        interval_days=int(row["interval_days"]),
        last_run_at=row["last_run_at"],
        next_run_at=row["next_run_at"],
        last_status=row["last_status"],
        last_summary=dict(row["last_summary"] or {}),
        updated_at=row["updated_at"],
    )


def _row_to_result(row: dict[str, Any]) -> LawCheckResult:
    return LawCheckResult(
        id=int(row["id"]),
        doc_id=str(row["doc_id"]),
        provision_ref=row["provision_ref"],
        trigger_kind=row["trigger_kind"],
        status=row["status"],
        summary=str(row["summary"] or ""),
        amending_docs=list(row["amending_docs"] or []),
        sources=list(row["sources"] or []),
        cost_usd=float(row["cost_usd"] or 0.0),
        checked_by_account_id=row["checked_by_account_id"],
        checked_at=row["checked_at"],
        completed_at=row["completed_at"],
        acknowledged_at=row["acknowledged_at"],
        acknowledged_by_account_id=row["acknowledged_by_account_id"],
    )


class LawCheckRepository:
    """Lưu trữ kết quả kiểm tra hiệu lực văn bản và lịch chạy 30 ngày."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def get_schedule(self, *, now: datetime) -> LawCheckSchedule:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                INSERT INTO law_check_schedule (id, enabled, interval_days, next_run_at, updated_at)
                VALUES (1, true, 30, %s, %s)
                ON CONFLICT (id) DO NOTHING
                """,
                (now + timedelta(days=30), now),
            )
            await cur.execute("SELECT * FROM law_check_schedule WHERE id = 1")
            row = await cur.fetchone()
        assert row is not None
        return _row_to_schedule(row)

    async def update_schedule(
        self,
        *,
        now: datetime,
        enabled: bool | None = None,
        interval_days: int | None = None,
    ) -> LawCheckSchedule:
        current = await self.get_schedule(now=now)
        next_enabled = current.enabled if enabled is None else enabled
        next_interval = current.interval_days if interval_days is None else interval_days
        anchor = current.last_run_at or now
        next_run_at = anchor + timedelta(days=next_interval) if next_enabled else None
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                UPDATE law_check_schedule
                SET enabled = %s,
                    interval_days = %s,
                    next_run_at = %s,
                    updated_at = %s
                WHERE id = 1
                RETURNING *
                """,
                (next_enabled, next_interval, next_run_at, now),
            )
            row = await cur.fetchone()
        assert row is not None
        return _row_to_schedule(row)

    async def mark_schedule_run_started(self, *, now: datetime) -> LawCheckSchedule:
        await self.get_schedule(now=now)
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                UPDATE law_check_schedule
                SET last_status = 'running',
                    updated_at = %s
                WHERE id = 1
                RETURNING *
                """,
                (now,),
            )
            row = await cur.fetchone()
        assert row is not None
        return _row_to_schedule(row)

    async def mark_schedule_run_finished(
        self,
        *,
        now: datetime,
        status: ScheduleStatus,
        summary: dict[str, Any],
    ) -> LawCheckSchedule:
        current = await self.get_schedule(now=now)
        next_run_at = now + timedelta(days=current.interval_days) if current.enabled else None
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                UPDATE law_check_schedule
                SET last_run_at = %s,
                    next_run_at = %s,
                    last_status = %s,
                    last_summary = %s::jsonb,
                    updated_at = %s
                WHERE id = 1
                RETURNING *
                """,
                (now, next_run_at, status, json.dumps(summary, ensure_ascii=False), now),
            )
            row = await cur.fetchone()
        assert row is not None
        return _row_to_schedule(row)

    async def list_documents_with_latest(self) -> list[LawCheckDocumentRow]:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT
                    d.doc_id,
                    d.number,
                    COALESCE(d.title, d.label, d.doc_id) AS title,
                    COALESCE(d.status, 'unknown') AS corpus_status,
                    d.effective,
                    COALESCE(d.loaded, false) AS loaded,
                    r.id AS check_id,
                    r.provision_ref AS check_provision_ref,
                    r.trigger_kind AS check_trigger_kind,
                    r.status AS check_status,
                    r.summary AS check_summary,
                    r.amending_docs AS check_amending_docs,
                    r.sources AS check_sources,
                    r.cost_usd AS check_cost_usd,
                    r.checked_by_account_id AS check_checked_by_account_id,
                    r.checked_at AS check_checked_at,
                    r.completed_at AS check_completed_at,
                    r.acknowledged_at AS check_acknowledged_at,
                    r.acknowledged_by_account_id AS check_acknowledged_by_account_id
                FROM documents d
                LEFT JOIN LATERAL (
                    SELECT *
                    FROM law_check_results lr
                    WHERE lr.doc_id = d.doc_id
                    ORDER BY lr.checked_at DESC, lr.id DESC
                    LIMIT 1
                ) r ON true
                ORDER BY d.loaded DESC, d.doc_id ASC
                """
            )
            rows = await cur.fetchall()

        items: list[LawCheckDocumentRow] = []
        for row in rows:
            latest: LawCheckResult | None = None
            if row["check_id"] is not None:
                latest = LawCheckResult(
                    id=int(row["check_id"]),
                    doc_id=str(row["doc_id"]),
                    provision_ref=row["check_provision_ref"],
                    trigger_kind=row["check_trigger_kind"],
                    status=row["check_status"],
                    summary=str(row["check_summary"] or ""),
                    amending_docs=list(row["check_amending_docs"] or []),
                    sources=list(row["check_sources"] or []),
                    cost_usd=float(row["check_cost_usd"] or 0.0),
                    checked_by_account_id=row["check_checked_by_account_id"],
                    checked_at=row["check_checked_at"],
                    completed_at=row["check_completed_at"],
                    acknowledged_at=row["check_acknowledged_at"],
                    acknowledged_by_account_id=row["check_acknowledged_by_account_id"],
                )
            eff = row["effective"]
            items.append(
                LawCheckDocumentRow(
                    doc_id=str(row["doc_id"]),
                    number=str(row["number"] or row["doc_id"]),
                    title=str(row["title"]),
                    corpus_status=str(row["corpus_status"]),
                    effective=eff.isoformat() if hasattr(eff, "isoformat") else (str(eff) if eff else None),
                    loaded=bool(row["loaded"]),
                    latest_check=latest,
                )
            )
        return items

    async def list_active_doc_ids(self) -> list[str]:
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                SELECT doc_id
                FROM documents
                WHERE loaded = true AND status = ANY(%s)
                ORDER BY doc_id ASC
                """,
                (list(ACTIVE_DOC_STATUSES),),
            )
            rows = await cur.fetchall()
        return [str(r[0]) for r in rows]

    async def create_running_result(
        self,
        *,
        doc_id: str,
        provision_ref: str | None,
        trigger_kind: TriggerKind,
        checked_by_account_id: int | None,
        now: datetime,
    ) -> LawCheckResult:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                INSERT INTO law_check_results (
                    doc_id, provision_ref, trigger_kind, status, checked_by_account_id, checked_at
                )
                VALUES (%s, %s, %s, 'running', %s, %s)
                RETURNING *
                """,
                (doc_id, provision_ref, trigger_kind, checked_by_account_id, now),
            )
            row = await cur.fetchone()
        assert row is not None
        return _row_to_result(row)

    async def complete_result(
        self,
        *,
        result_id: int,
        status: LawCheckStatus,
        summary: str,
        amending_docs: list[dict[str, Any]],
        sources: list[dict[str, Any]],
        cost_usd: float,
        completed_at: datetime,
    ) -> LawCheckResult:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                UPDATE law_check_results
                SET status = %s,
                    summary = %s,
                    amending_docs = %s::jsonb,
                    sources = %s::jsonb,
                    cost_usd = %s,
                    completed_at = %s
                WHERE id = %s
                RETURNING *
                """,
                (
                    status,
                    summary,
                    json.dumps(amending_docs, ensure_ascii=False),
                    json.dumps(sources, ensure_ascii=False),
                    cost_usd,
                    completed_at,
                    result_id,
                ),
            )
            row = await cur.fetchone()
        assert row is not None
        return _row_to_result(row)

    async def list_results(
        self,
        *,
        doc_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
    ) -> list[LawCheckResult]:
        clamped = max(1, min(200, limit))
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT *
                FROM law_check_results
                WHERE (%s::text IS NULL OR doc_id = %s)
                  AND (%s::text IS NULL OR status = %s)
                ORDER BY checked_at DESC, id DESC
                LIMIT %s
                """,
                (doc_id, doc_id, status, status, clamped),
            )
            rows = await cur.fetchall()
        return [_row_to_result(row) for row in rows]

    async def acknowledge_result(
        self,
        *,
        result_id: int,
        account_id: int,
        now: datetime,
    ) -> LawCheckResult | None:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                UPDATE law_check_results
                SET acknowledged_at = %s,
                    acknowledged_by_account_id = %s
                WHERE id = %s
                RETURNING *
                """,
                (now, account_id, result_id),
            )
            row = await cur.fetchone()
        return _row_to_result(row) if row else None
