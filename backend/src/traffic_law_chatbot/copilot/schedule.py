"""Lịch nhắc vận hành Copilot và xuất sổ CSV một chiều (Ticket 02, runbook §3.1).

Chỉ tạo việc và bù việc quá hạn khi PC bật lại; tuyệt đối không gọi AI/Search/Fetcher.
CSV chỉ đọc từ PostgreSQL và không ghi ngược lại DB.
"""

from __future__ import annotations

import calendar
import csv
import io
import json
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.copilot.types import ScheduleSyncOut
from traffic_law_chatbot.db.copilot_cases import CaseRecord, list_cases, open_scheduled_case

HCM = ZoneInfo("Asia/Ho_Chi_Minh")
CSV_FIELDS: list[str] = [
    "due",
    "doc_id",
    "title",
    "frozen_on",
    "issued",
    "effective",
    "snapshot_status",
    "indexed",
    "loaded",
    "reviewer",
    "source_url",
    "checked_on",
    "observed_status",
    "related_document",
    "effective_change_on",
    "evidence",
    "action",
    "approved_by",
    "approved_on",
]
CHANGED_EFFECTS = frozenset({"amended", "repealed", "replaced", "suspended"})
PAGE_LIMIT = 200


@dataclass(frozen=True, slots=True)
class _ScheduleSpec:
    schedule_key: str
    target_doc_id: str | None
    target_scope_level: str = "document"
    target_provision_ref: str | None = None
    check_as_of_date: date | None = None
    due_at: datetime | None = None


def local_date(now: datetime) -> date:
    """Ngày theo múi giờ `Asia/Ho_Chi_Minh` của mốc hiện tại."""
    return now.astimezone(HCM).date()


def _week_monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _month_start(day: date) -> date:
    return day.replace(day=1)


def _add_months(day: date, months: int) -> date:
    absolute = day.year * 12 + (day.month - 1) + months
    year, month = divmod(absolute, 12)
    return date(year, month + 1, 1)


def _month_end(day: date) -> date:
    return day.replace(day=calendar.monthrange(day.year, day.month)[1])


def _quarter_number(day: date) -> int:
    return (day.month - 1) // 3 + 1


def _quarter_key(day: date) -> str:
    return f"{day.year:04d}-Q{_quarter_number(day)}"


def _quarter_start(day: date) -> date:
    return date(day.year, (_quarter_number(day) - 1) * 3 + 1, 1)


def _quarter_end(day: date) -> date:
    quarter = _quarter_number(day)
    month = quarter * 3
    return date(day.year, month, calendar.monthrange(day.year, month)[1])


def _add_quarters(day: date, quarters: int) -> date:
    absolute = day.year * 4 + (day.month - 1) // 3 + quarters
    year, quarter = divmod(absolute, 4)
    return date(year, quarter * 3 + 1, 1)


def _end_of_local_day(day: date) -> datetime:
    return datetime.combine(day, time(23, 59, 59), tzinfo=HCM)


def _start_of_local_day(day: date) -> datetime:
    return datetime.combine(day, time(0, 0, 0), tzinfo=HCM)


def _read_corpus_documents(corpus_dir: Path) -> list[dict[str, Any]]:
    path = Path(corpus_dir) / "data" / "documents.jsonl"
    if not path.is_file():
        return []
    documents: list[dict[str, Any]] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(item, dict) and isinstance(item.get("doc_id"), str):
                documents.append(item)
    return documents


def _read_effectivity_rows(corpus_dir: Path) -> list[dict[str, Any]]:
    path = Path(corpus_dir) / "provenance" / "effectivity_future.toml"
    if not path.is_file():
        return []
    try:
        with path.open("rb") as handle:
            data = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return []
    rows = data.get("rows", [])
    if not isinstance(rows, list):
        return []
    return [row for row in rows if isinstance(row, dict)]


def _scope_for_provision(provision_ref: str | None) -> str:
    if not provision_ref:
        return "document"
    lowered = provision_ref.casefold()
    if "điểm" in lowered or "diem" in lowered:
        return "point"
    if "khoản" in lowered or "khoan" in lowered:
        return "clause"
    if "điều" in lowered or "dieu" in lowered:
        return "article"
    if "phụ lục" in lowered or "phu luc" in lowered or "annex" in lowered:
        return "annex"
    return "document"


def _provision_part(provision_id: str) -> str | None:
    if ":" in provision_id:
        _, tail = provision_id.split(":", 1)
        tail = tail.strip()
        return tail or None
    return None


async def _list_all_cases(
    pool: AsyncConnectionPool,
    *,
    source_kind: str | None = None,
) -> list[CaseRecord]:
    result: list[CaseRecord] = []
    offset = 0
    while True:
        page = await list_cases(pool, source_kind=source_kind, limit=PAGE_LIMIT, offset=offset)
        result.extend(page)
        if len(page) < PAGE_LIMIT:
            break
        offset += PAGE_LIMIT
    return result


def _latest_week(existing_keys: Iterable[str]) -> date | None:
    latest: date | None = None
    for key in existing_keys:
        if not key.startswith("weekly-"):
            continue
        token = key.split(":", 1)[0][len("weekly-") :]
        try:
            parsed = date.fromisoformat(token)
        except ValueError:
            continue
        if latest is None or parsed > latest:
            latest = parsed
    return latest


def _latest_month(existing_keys: Iterable[str]) -> date | None:
    latest: date | None = None
    for key in existing_keys:
        if not key.startswith("monthly-"):
            continue
        token = key.split(":", 1)[0][len("monthly-") :]
        try:
            parsed = date.fromisoformat(f"{token}-01")
        except ValueError:
            continue
        if latest is None or parsed > latest:
            latest = parsed
    return latest


def _latest_quarter(existing_keys: Iterable[str]) -> date | None:
    latest: date | None = None
    for key in existing_keys:
        if not key.startswith("quarterly-"):
            continue
        token = key.split(":", 1)[0][len("quarterly-") :]
        try:
            year_text, quarter_text = token.split("-Q", 1)
            year = int(year_text)
            quarter = int(quarter_text)
            if quarter not in {1, 2, 3, 4}:
                continue
            parsed = date(year, (quarter - 1) * 3 + 1, 1)
        except (ValueError, IndexError):
            continue
        if latest is None or parsed > latest:
            latest = parsed
    return latest


def _weekly_periods(existing_keys: set[str], today: date) -> list[date]:
    current = _week_monday(today)
    latest = _latest_week(existing_keys)
    if latest is None or latest >= current:
        return [current]
    periods: list[date] = []
    cursor = latest + timedelta(days=7)
    while cursor <= current:
        periods.append(cursor)
        cursor += timedelta(days=7)
    return periods or [current]


def _monthly_periods(existing_keys: set[str], today: date) -> list[date]:
    current = _month_start(today)
    latest = _latest_month(existing_keys)
    if latest is None or latest >= current:
        return [current]
    periods: list[date] = []
    cursor = _add_months(latest, 1)
    while cursor <= current:
        periods.append(cursor)
        cursor = _add_months(cursor, 1)
    return periods or [current]


def _quarterly_periods(existing_keys: set[str], today: date) -> list[date]:
    current = _quarter_start(today)
    latest = _latest_quarter(existing_keys)
    if latest is None or latest >= current:
        return [current]
    periods: list[date] = []
    cursor = _add_quarters(latest, 1)
    while cursor <= current:
        periods.append(cursor)
        cursor = _add_quarters(cursor, 1)
    return periods or [current]


def _build_specs(
    *,
    existing_keys: set[str],
    today: date,
    corpus_dir: Path,
) -> list[_ScheduleSpec]:
    documents = _read_corpus_documents(corpus_dir)
    indexed_documents = [doc for doc in documents if bool(doc.get("index"))]
    specs: list[_ScheduleSpec] = []
    for monday in _weekly_periods(existing_keys, today):
        due_at = _end_of_local_day(monday + timedelta(days=6))
        week_key = monday.isoformat()
        targets = indexed_documents or [None]
        for doc in targets:
            doc_id = doc.get("doc_id") if doc else None
            suffix = doc_id or "all"
            specs.append(
                _ScheduleSpec(
                    schedule_key=f"weekly-{week_key}:{suffix}",
                    target_doc_id=doc_id,
                    check_as_of_date=today,
                    due_at=due_at,
                )
            )
    for month_start in _monthly_periods(existing_keys, today):
        due_at = _end_of_local_day(_month_end(month_start))
        month_key = f"{month_start.year:04d}-{month_start.month:02d}"
        targets = documents or [None]
        for doc in targets:
            doc_id = doc.get("doc_id") if doc else None
            suffix = doc_id or "all"
            specs.append(
                _ScheduleSpec(
                    schedule_key=f"monthly-{month_key}:{suffix}",
                    target_doc_id=doc_id,
                    check_as_of_date=today,
                    due_at=due_at,
                )
            )
    for quarter_start in _quarterly_periods(existing_keys, today):
        due_at = _end_of_local_day(_quarter_end(quarter_start))
        quarter_key = _quarter_key(quarter_start)
        targets = [doc for doc in documents if not bool(doc.get("loaded"))] or [None]
        for doc in targets:
            doc_id = doc.get("doc_id") if doc else None
            suffix = doc_id or "coverage-gaps"
            specs.append(
                _ScheduleSpec(
                    schedule_key=f"quarterly-{quarter_key}:{suffix}",
                    target_doc_id=doc_id,
                    check_as_of_date=today,
                    due_at=due_at,
                )
            )
    for row in _read_effectivity_rows(corpus_dir):
        provision_id = row.get("provision_id")
        effective_raw = row.get("effective_from")
        source_doc = row.get("source_doc")
        if not isinstance(provision_id, str) or not provision_id.strip():
            continue
        if not isinstance(effective_raw, str):
            continue
        try:
            effective_on = date.fromisoformat(effective_raw)
        except ValueError:
            continue
        target_doc = source_doc.strip() if isinstance(source_doc, str) and source_doc.strip() else None
        if target_doc is None and ":" in provision_id:
            target_doc = provision_id.split(":", 1)[0].strip() or None
        provision_ref = _provision_part(provision_id)
        specs.append(
            _ScheduleSpec(
                schedule_key=f"effectivity-{effective_on.isoformat()}-{provision_id.strip()}",
                target_doc_id=target_doc,
                target_scope_level=_scope_for_provision(provision_ref),
                target_provision_ref=provision_ref,
                check_as_of_date=effective_on,
                due_at=_start_of_local_day(effective_on),
            )
        )
    deduped: dict[str, _ScheduleSpec] = {}
    for spec in specs:
        deduped.setdefault(spec.schedule_key, spec)
    return list(deduped.values())


async def sync_schedule(
    pool: AsyncConnectionPool,
    *,
    corpus_dir: Path,
    now: datetime,
) -> ScheduleSyncOut:
    """Đồng bộ việc tuần/tháng/quý và mốc hiệu lực tương lai; bù kỳ đã lỡ, idempotent."""
    today = local_date(now)
    existing_cases = await _list_all_cases(pool, source_kind="schedule")
    existing_keys = {case.schedule_key for case in existing_cases if case.schedule_key}
    specs = _build_specs(existing_keys=existing_keys, today=today, corpus_dir=corpus_dir)
    created = 0
    existing = 0
    created_keys: list[str] = []
    records: dict[int, CaseRecord] = {case.id: case for case in existing_cases}
    for spec in specs:
        record, was_created = await open_scheduled_case(
            pool,
            schedule_key=spec.schedule_key,
            target_doc_id=spec.target_doc_id,
            target_scope_level=spec.target_scope_level,
            target_provision_ref=spec.target_provision_ref,
            check_as_of_date=spec.check_as_of_date,
            due_at=spec.due_at,
        )
        records[record.id] = record
        if was_created:
            created += 1
            created_keys.append(spec.schedule_key)
        else:
            existing += 1
    overdue = sum(
        1
        for record in records.values()
        if record.due_at is not None and record.status != "closed" and record.due_at < now
    )
    return ScheduleSyncOut(
        created=created,
        existing=existing,
        created_keys=created_keys,
        overdue=overdue,
        total_cases=len(records),
    )


def _json_obj(value: object) -> Any:
    if isinstance(value, (bytes, bytearray)):
        try:
            return json.loads(value.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return None
    return value


def _decision_from_final(final_decision: Any, fallback: str | None) -> dict[str, Any]:
    parsed = _json_obj(final_decision)
    if isinstance(parsed, dict):
        nested = parsed.get("decision")
        if isinstance(nested, dict):
            return nested
        return parsed
    return {"verdict": fallback} if fallback else {}


def _fact_effective_change_on(facts: Any) -> date | None:
    parsed = _json_obj(facts)
    if not isinstance(parsed, list):
        return None
    found: list[date] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        if item.get("effect") not in CHANGED_EFFECTS:
            continue
        raw = item.get("effective_on")
        if not isinstance(raw, str):
            continue
        try:
            found.append(date.fromisoformat(raw))
        except ValueError:
            continue
    return min(found) if found else None


def _evidence_summary(evidence_rows: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for row in evidence_rows:
        facts = _json_obj(row.get("facts_json"))
        locators: list[str] = []
        if isinstance(facts, list):
            for item in facts:
                if isinstance(item, dict) and isinstance(item.get("locator"), str) and item["locator"].strip():
                    locators.append(item["locator"].strip())
        locator_text = ", ".join(dict.fromkeys(locators))
        reference = row.get("url") or row.get("sha256") or ""
        piece = f"#{row['id']} {row['evidence_kind']}"
        if reference:
            piece += f" {reference}"
        if locator_text:
            piece += f" [{locator_text}]"
        parts.append(piece)
    return "; ".join(parts)


async def export_register_csv(pool: AsyncConnectionPool) -> str:
    """Xuất CSV một chiều khớp mẫu cột runbook §3.1; không ghi ngược DB."""
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        await cur.execute(
            """
            SELECT c.id, c.source_kind, c.schedule_key, c.feedback_kind, c.feedback_id,
                   c.target_doc_id, c.target_scope_level, c.target_provision_ref,
                   c.check_as_of_date, c.status, c.due_at, c.closed_at, c.created_at,
                   d.title, d.issued, d.effective, d.status AS doc_status,
                   d."index" AS indexed, d.loaded
            FROM copilot_cases AS c
            LEFT JOIN documents AS d ON d.doc_id = c.target_doc_id
            ORDER BY c.id
            """
        )
        cases = await cur.fetchall()
        await cur.execute(
            """
            SELECT id, case_id, evidence_kind, url, sha256, facts_json
            FROM copilot_evidences
            ORDER BY case_id, id
            """
        )
        evidence_rows = await cur.fetchall()
        await cur.execute(
            """
            SELECT a.id, a.case_id, a.decision, a.final_decision_json, a.approved_at,
                   a.approved_by_account_id, ac.email AS approved_by_email
            FROM copilot_approvals AS a
            LEFT JOIN accounts AS ac ON ac.id = a.approved_by_account_id
            ORDER BY a.case_id, a.id
            """
        )
        approval_rows = await cur.fetchall()
        await cur.execute(
            """
            SELECT approval_id, evidence_id
            FROM copilot_approval_evidences
            ORDER BY approval_id, evidence_id
            """
        )
        approval_evidence_rows = await cur.fetchall()
    evidence_by_case: dict[int, list[dict[str, Any]]] = {}
    for row in evidence_rows:
        evidence_by_case.setdefault(int(row["case_id"]), []).append(row)
    evidence_by_id = {int(row["id"]): row for row in evidence_rows}
    approval_evidences: dict[int, list[int]] = {}
    for row in approval_evidence_rows:
        approval_evidences.setdefault(int(row["approval_id"]), []).append(int(row["evidence_id"]))
    approvals_by_case: dict[int, list[dict[str, Any]]] = {}
    for row in approval_rows:
        approvals_by_case.setdefault(int(row["case_id"]), []).append(row)

    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=CSV_FIELDS)
    writer.writeheader()
    for case in cases:
        case_id = int(case["id"])
        approvals = approvals_by_case.get(case_id, [])
        latest_approval = approvals[-1] if approvals else None
        decision: dict[str, Any] = {}
        if latest_approval is not None:
            decision = _decision_from_final(latest_approval.get("final_decision_json"), latest_approval.get("decision"))
        linked_evidence_ids: list[int] = []
        if latest_approval is not None:
            linked_evidence_ids = approval_evidences.get(int(latest_approval["id"]), [])
        if latest_approval is not None:
            linked_rows = [evidence_by_id[eid] for eid in linked_evidence_ids if eid in evidence_by_id]
        else:
            linked_rows = evidence_by_case.get(case_id, [])
        effective_change_on: date | None = None
        for row in linked_rows:
            candidate = _fact_effective_change_on(row.get("facts_json"))
            if candidate is not None and (effective_change_on is None or candidate < effective_change_on):
                effective_change_on = candidate
        due_date = ""
        due_at = case.get("due_at")
        if isinstance(due_at, datetime):
            due_date = due_at.astimezone(HCM).date().isoformat()
        observed_status = decision.get("verdict") if decision else None
        if not isinstance(observed_status, str) or not observed_status:
            observed_status = case["status"]
        action = decision.get("proposed_action") or decision.get("summary") or ""
        if not isinstance(action, str):
            action = ""
        approved_on = ""
        approved_by = ""
        reviewer = ""
        if latest_approval is not None:
            if isinstance(latest_approval.get("approved_at"), datetime):
                approved_on = latest_approval["approved_at"].astimezone(HCM).isoformat()
            approved_by = latest_approval.get("approved_by_email") or ""
            reviewer = approved_by
        doc_present = case.get("title") is not None or case.get("doc_status") is not None
        row = {
            "due": due_date,
            "doc_id": case.get("target_doc_id") or "",
            "title": case.get("title") or "",
            "frozen_on": "",
            "issued": case["issued"].isoformat() if isinstance(case.get("issued"), date) else "",
            "effective": case["effective"].isoformat() if isinstance(case.get("effective"), date) else "",
            "snapshot_status": case.get("doc_status") or "",
            "indexed": str(bool(case.get("indexed"))) if doc_present and case.get("indexed") is not None else "",
            "loaded": str(bool(case.get("loaded"))) if doc_present and case.get("loaded") is not None else "",
            "reviewer": reviewer,
            "source_url": (linked_rows[0].get("url") or "") if linked_rows else "",
            "checked_on": case["check_as_of_date"].isoformat() if case.get("check_as_of_date") else "",
            "observed_status": observed_status,
            "related_document": "",
            "effective_change_on": effective_change_on.isoformat() if effective_change_on else "",
            "evidence": _evidence_summary(linked_rows),
            "action": action,
            "approved_by": approved_by,
            "approved_on": approved_on,
        }
        writer.writerow(row)
    return buffer.getvalue()
