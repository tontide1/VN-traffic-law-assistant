"""Bộ công cụ truy vấn dữ liệu & đề xuất thao tác cho Admin AI Copilot (ADR-0018).

Nguyên tắc an toàn:
- Mọi công cụ ĐỌC chỉ trả số liệu vận hành và metadata kỹ thuật (không trả câu hỏi thô hay
  ghi chú người dùng chưa che PII ra LLM).
- Mọi công cụ GHI không bao giờ tự sửa DB; chỉ trả về thẻ xác nhận để Admin bấm duyệt.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from zoneinfo import ZoneInfo

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.copilot.budget import CopilotBudgetGuard
from traffic_law_chatbot.db.admin_accounts import AdminAccountRepository
from traffic_law_chatbot.db.admin_reads import AdminReadsRepository
from traffic_law_chatbot.db.admin_stats import fetch_admin_stats
from traffic_law_chatbot.db.law_checks import LawCheckRepository
from traffic_law_chatbot.security.clock import Clock

STATS_TIMEZONE = ZoneInfo("Asia/Ho_Chi_Minh")
_ALLOWED_TABS = frozenset({"overview", "cases", "feedback", "traces", "accounts", "cost", "settings"})


@dataclass(frozen=True, slots=True)
class ToolExecutionOutcome:
    output: dict[str, Any]
    ui_action: dict[str, Any] | None = None
    confirmation: dict[str, Any] | None = None


def _mask_email(email: str) -> str:
    if "@" not in email:
        return "***"
    local, domain = email.split("@", 1)
    prefix = local[:2] if len(local) >= 2 else local[:1]
    return f"{prefix}***@{domain}"


def _sanitize_trace_detail(detail: Any) -> Any:
    """Lọc bỏ câu hỏi/nội dung thô người dùng khỏi detail trace trước khi gửi LLM."""
    if not isinstance(detail, dict):
        return {}
    blocked = {"question", "cau_hoi", "user_message", "raw_question", "answer", "reply", "history"}
    out: dict[str, Any] = {}
    for key, value in detail.items():
        if str(key).lower() in blocked:
            continue
        if isinstance(value, dict):
            out[key] = _sanitize_trace_detail(value)
        elif isinstance(value, list):
            out[key] = value[:10]
        elif isinstance(value, str):
            out[key] = value[:300]
        else:
            out[key] = value
    return out


class AdminCopilotToolbox:
    """Thực thi các tool đọc dữ liệu, điều hướng UI và đề xuất thao tác ghi cho Admin Copilot."""

    def __init__(
        self,
        *,
        pool: AsyncConnectionPool,
        budget: CopilotBudgetGuard,
        clock: Clock,
    ) -> None:
        self._pool = pool
        self._budget = budget
        self._clock = clock

    def tool_schemas(self) -> list[dict[str, Any]]:
        return [
            {
                "type": "function",
                "function": {
                    "name": "get_overview_stats",
                    "description": (
                        "Đọc thống kê tổng quan hệ thống Chat (lượt hỏi, chi phí, độ trễ p50/p95, "
                        "số lỗi, phản hồi tích cực/tiêu cực) trong N ngày gần nhất."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "days": {"type": "integer", "minimum": 1, "maximum": 90, "default": 7},
                        },
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "list_traces",
                    "description": (
                        "Liệt kê các trace gần đây của hệ thống Chat "
                        "(lọc theo status nếu cần, vd: error, degraded, ok)."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "status": {"type": "string", "description": "Trạng thái trace (tuỳ chọn)"},
                            "limit": {"type": "integer", "minimum": 1, "maximum": 30, "default": 10},
                        },
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_trace_detail",
                    "description": "Xem chi tiết kỹ thuật của một trace cụ thể theo trace_id.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "trace_id": {"type": "integer", "minimum": 1},
                        },
                        "required": ["trace_id"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "list_feedback",
                    "description": "Liệt kê các phản hồi người dùng gần đây (rating hoặc báo cáo trích dẫn citation).",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "kind": {"type": "string", "enum": ["rating", "citation"]},
                            "limit": {"type": "integer", "minimum": 1, "maximum": 30, "default": 10},
                        },
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "list_accounts",
                    "description": (
                        "Liệt kê hoặc tìm tài khoản quản trị/người dùng "
                        "(lọc theo trạng thái khoá hoặc vai trò)."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "locked": {"type": "boolean"},
                            "role": {"type": "string", "enum": ["user", "admin", "super_admin"]},
                            "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
                        },
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_usage_and_budget",
                    "description": (
                        "Xem tình hình ngân sách Copilot tháng hiện tại "
                        "và top tài khoản tiêu thụ chi phí/lượt hỏi."
                    ),
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "list_law_check_status",
                    "description": (
                        "Xem trạng thái kiểm tra văn bản luật lỗi thời "
                        "(cần cập nhật, còn hiệu lực, chưa kiểm) và lịch tự động 30 ngày."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "status": {
                                "type": "string",
                                "enum": ["outdated", "repealed", "up_to_date", "unverified", "unchecked"],
                            },
                        },
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "search_corpus_documents",
                    "description": "Tìm văn bản pháp luật đang có trong corpus theo số hiệu hoặc tiêu đề.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {"type": "string", "minLength": 1, "maxLength": 120},
                        },
                        "required": ["query"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "navigate_admin",
                    "description": (
                        "Chuyển giao diện Web Admin sang một tab "
                        "(overview, cases [= Kiểm tra luật], feedback, traces, accounts, cost, settings)."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "tab": {
                                "type": "string",
                                "enum": ["overview", "cases", "feedback", "traces", "accounts", "cost", "settings"],
                            },
                            "abnormal_traces_only": {"type": "boolean"},
                        },
                        "required": ["tab"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "propose_law_check",
                    "description": (
                        "Tạo thẻ xác nhận để Admin bấm chạy kiểm tra 1 văn bản/điều khoản "
                        "hoặc toàn bộ văn bản đang hiệu lực."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "mode": {"type": "string", "enum": ["single", "all"]},
                            "doc_id": {"type": "string"},
                            "provision_ref": {"type": "string"},
                        },
                        "required": ["mode"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "propose_schedule_update",
                    "description": (
                        "Tạo thẻ xác nhận để Admin bật/tắt hoặc đổi chu kỳ (ngày) "
                        "lịch tự động kiểm tra văn bản luật."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "enabled": {"type": "boolean"},
                            "interval_days": {"type": "integer", "minimum": 1, "maximum": 365, "default": 30},
                        },
                        "required": ["enabled"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "propose_account_lock",
                    "description": "Tạo thẻ xác nhận để Admin khoá hoặc mở khoá một tài khoản theo account_id.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "account_id": {"type": "integer", "minimum": 1},
                            "locked": {"type": "boolean"},
                        },
                        "required": ["account_id", "locked"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "propose_close_feedback",
                    "description": "Tạo thẻ xác nhận để Admin đóng một phản hồi người dùng.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "feedback_kind": {"type": "string", "enum": ["rating", "citation"]},
                            "feedback_id": {"type": "integer", "minimum": 1},
                            "resolution_note": {"type": "string", "maxLength": 200},
                        },
                        "required": ["feedback_kind", "feedback_id"],
                    },
                },
            },
        ]

    async def execute(self, name: str, arguments: dict[str, Any]) -> ToolExecutionOutcome:
        args = arguments if isinstance(arguments, dict) else {}
        if name == "get_overview_stats":
            days = max(1, min(90, int(args.get("days") or 7)))
            end_date = self._clock.now().astimezone(STATS_TIMEZONE).date()
            start_date = end_date - timedelta(days=days - 1)
            daily, totals = await fetch_admin_stats(
                self._pool,
                start_date=start_date,
                end_date=end_date,
                timezone_name=STATS_TIMEZONE.key,
            )
            return ToolExecutionOutcome(
                output={
                    "days": days,
                    "range": f"{start_date.isoformat()}..{end_date.isoformat()}",
                    "turns": totals.turns,
                    "cost_usd": round(float(totals.cost_usd), 5),
                    "guests": totals.guests,
                    "accounts": totals.accounts,
                    "by_status": dict(totals.by_status),
                    "degraded": totals.degraded,
                    "latency_p50_ms": totals.latency_p50_ms,
                    "latency_p95_ms": totals.latency_p95_ms,
                    "feedback_up": totals.feedback_up,
                    "feedback_down": totals.feedback_down,
                    "recent_days": [
                        {"day": d.day.isoformat(), "turns": d.turns, "cost_usd": round(float(d.cost_usd), 5)}
                        for d in daily[-7:]
                    ],
                }
            )

        if name == "list_traces":
            limit = max(1, min(30, int(args.get("limit") or 10)))
            status = str(args["status"]).strip() if args.get("status") else None
            rows = await AdminReadsRepository(self._pool).list_traces(limit=limit, offset=0, status=status)
            return ToolExecutionOutcome(
                output={
                    "count": len(rows),
                    "traces": [
                        {
                            "id": r.id,
                            "created_at": r.created_at.isoformat(),
                            "status": r.status,
                            "intent": r.intent,
                            "degraded": r.degraded,
                            "cost_usd": round(float(r.cost_usd), 5),
                            "latency_ms": r.latency_ms,
                        }
                        for r in rows
                    ],
                }
            )

        if name == "get_trace_detail":
            trace_id = int(args.get("trace_id") or 0)
            row = await AdminReadsRepository(self._pool).get_trace(trace_id)
            if row is None:
                return ToolExecutionOutcome(output={"error": f"Không tìm thấy trace #{trace_id}"})
            return ToolExecutionOutcome(
                output={
                    "id": row.id,
                    "created_at": row.created_at.isoformat(),
                    "status": row.status,
                    "cost_usd": round(float(row.cost_usd), 5),
                    "latency_ms": row.latency_ms,
                    "detail": _sanitize_trace_detail(row.detail),
                }
            )

        if name == "list_feedback":
            limit = max(1, min(30, int(args.get("limit") or 10)))
            kind = str(args["kind"]).strip() if args.get("kind") else None
            rows = await AdminReadsRepository(self._pool).list_feedback(limit=limit, offset=0)
            if kind in {"rating", "citation"}:
                rows = [r for r in rows if r.kind == kind]
            return ToolExecutionOutcome(
                output={
                    "count": len(rows),
                    "items": [
                        {
                            "id": r.id,
                            "kind": r.kind,
                            "trace_id": r.trace_id,
                            "rating": r.rating,
                            "reason": r.reason,
                            "address": r.address,
                            "status": r.status,
                            "created_at": r.created_at.isoformat(),
                        }
                        for r in rows[:limit]
                    ],
                }
            )

        if name == "list_accounts":
            limit = max(1, min(50, int(args.get("limit") or 20)))
            locked_filter = args.get("locked") if isinstance(args.get("locked"), bool) else None
            role_filter = str(args["role"]).strip() if args.get("role") else None
            rows = await AdminAccountRepository(self._pool).list_accounts()
            filtered = [
                r
                for r in rows
                if (locked_filter is None or r.locked == locked_filter)
                and (role_filter is None or r.role == role_filter)
            ]
            return ToolExecutionOutcome(
                output={
                    "total_accounts": len(rows),
                    "matched": len(filtered),
                    "accounts": [
                        {
                            "id": r.id,
                            "email_masked": _mask_email(r.email),
                            "role": r.role,
                            "locked": r.locked,
                            "created_at": r.created_at.isoformat(),
                        }
                        for r in filtered[:limit]
                    ],
                }
            )

        if name == "get_usage_and_budget":
            budget_st = await self._budget.status()
            usage_rows = await AdminReadsRepository(self._pool).list_usage(limit=10, offset=0)
            return ToolExecutionOutcome(
                output={
                    "copilot_budget": {
                        "month": budget_st.month,
                        "spent_usd": float(budget_st.spent_usd),
                        "reserved_usd": float(budget_st.reserved_usd),
                        "limit_usd": float(budget_st.limit_usd),
                        "remaining_usd": float(budget_st.remaining_usd),
                        "warning_active": budget_st.warning_active,
                    },
                    "top_usage": [
                        {
                            "account_id": u.account_id,
                            "turns": u.turns,
                            "cost_usd": round(float(u.cost_usd), 5),
                            "last_status": u.last_status,
                        }
                        for u in usage_rows
                    ],
                }
            )

        if name == "list_law_check_status":
            repo = LawCheckRepository(self._pool)
            now = self._clock.now()
            docs = await repo.list_documents_with_latest()
            schedule = await repo.get_schedule(now=now)
            status_filter = str(args["status"]).strip() if args.get("status") else None
            summary_counts = {"outdated": 0, "repealed": 0, "up_to_date": 0, "unverified": 0, "unchecked": 0}
            matched: list[dict[str, Any]] = []
            for d in docs:
                st = d.latest_check.status if d.latest_check else "unchecked"
                if st in summary_counts:
                    summary_counts[st] += 1
                if status_filter is None or st == status_filter:
                    matched.append(
                        {
                            "doc_id": d.doc_id,
                            "number": d.number,
                            "title": d.title[:100],
                            "check_status": st,
                            "checked_at": d.latest_check.checked_at.isoformat() if d.latest_check else None,
                            "summary": d.latest_check.summary[:180] if d.latest_check else "",
                        }
                    )
            return ToolExecutionOutcome(
                output={
                    "counts": summary_counts,
                    "schedule": {
                        "enabled": schedule.enabled,
                        "interval_days": schedule.interval_days,
                        "last_run_at": schedule.last_run_at.isoformat() if schedule.last_run_at else None,
                        "next_run_at": schedule.next_run_at.isoformat() if schedule.next_run_at else None,
                        "last_status": schedule.last_status,
                    },
                    "documents": matched[:25],
                }
            )

        if name == "search_corpus_documents":
            q = f"%{str(args.get('query') or '').strip()}%"
            async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
                await cur.execute(
                    """
                    SELECT doc_id, number, COALESCE(title, label, doc_id) AS title, status, effective
                    FROM documents
                    WHERE doc_id ILIKE %s OR number ILIKE %s OR title ILIKE %s OR label ILIKE %s
                    ORDER BY doc_id
                    LIMIT 15
                    """,
                    (q, q, q, q),
                )
                rows = await cur.fetchall()
            return ToolExecutionOutcome(
                output={
                    "count": len(rows),
                    "documents": [
                        {
                            "doc_id": str(r["doc_id"]),
                            "number": str(r["number"] or r["doc_id"]),
                            "title": str(r["title"])[:120],
                            "status": str(r["status"] or ""),
                            "effective": r["effective"].isoformat() if r["effective"] else None,
                        }
                        for r in rows
                    ],
                }
            )

        if name == "navigate_admin":
            tab = str(args.get("tab") or "overview").strip()
            if tab not in _ALLOWED_TABS:
                return ToolExecutionOutcome(output={"error": "Tab không hợp lệ."})
            abnormal = bool(args.get("abnormal_traces_only"))
            action_type = "filter_traces" if tab == "traces" and abnormal else "navigate"
            ui_action: dict[str, Any] = {
                "type": action_type,
                "action": action_type,
                "tab": tab,
                "filter": {"abnormal_only": True} if tab == "traces" and abnormal else None,
            }
            return ToolExecutionOutcome(output={"navigated_to": tab}, ui_action=ui_action)

        if name == "propose_law_check":
            mode = "all" if args.get("mode") == "all" else "single"
            doc_id = str(args["doc_id"]).strip() if args.get("doc_id") else None
            provision_ref = str(args["provision_ref"]).strip() if args.get("provision_ref") else None
            if mode == "single" and not doc_id:
                return ToolExecutionOutcome(output={"error": "Cần cung cấp doc_id khi mode='single'."})
            body: dict[str, Any] = {"mode": mode}
            if doc_id:
                body["doc_id"] = doc_id
            if provision_ref:
                body["provision_ref"] = provision_ref
            title = (
                "Kiểm tra toàn bộ văn bản đang hiệu lực"
                if mode == "all"
                else f"Kiểm tra văn bản {doc_id}" + (f" · {provision_ref}" if provision_ref else "")
            )
            confirmation = {
                "action": "run_law_check",
                "kind": "run_law_check",
                "title": title,
                "description": title,
                "impact": "Đối chiếu nguồn pháp luật chính thức (tốn ngân sách Copilot trong trần $2/tháng).",
                "method": "POST",
                "endpoint": "/api/admin/law-check/run",
                "body": body,
                "payload": body,
            }
            return ToolExecutionOutcome(
                output={"proposed": True, "title": title},
                confirmation=confirmation,
            )

        if name == "propose_schedule_update":
            enabled = bool(args.get("enabled", True))
            interval_days = max(1, min(365, int(args.get("interval_days") or 30)))
            body = {"enabled": enabled, "interval_days": interval_days}
            title = f"{'Bật' if enabled else 'Tắt'} lịch kiểm tra văn bản tự động ({interval_days} ngày/lần)"
            confirmation = {
                "action": "update_law_schedule",
                "kind": "update_law_schedule",
                "title": title,
                "description": title,
                "impact": "Cập nhật cấu hình lịch kiểm tra văn bản định kỳ trong bảng law_check_schedule.",
                "method": "PUT",
                "endpoint": "/api/admin/law-check/schedule",
                "body": body,
                "payload": body,
            }
            return ToolExecutionOutcome(
                output={"proposed": True, "title": title},
                confirmation=confirmation,
            )

        if name == "propose_account_lock":
            account_id = int(args.get("account_id") or 0)
            locked = bool(args.get("locked", True))
            if account_id <= 0:
                return ToolExecutionOutcome(output={"error": "Cần cung cấp account_id hợp lệ."})
            action_name = "lock_account" if locked else "unlock_account"
            title = f"{'Khoá' if locked else 'Mở khoá'} tài khoản #{account_id}"
            confirmation = {
                "action": action_name,
                "kind": action_name,
                "title": title,
                "description": title,
                "impact": "Thay đổi trạng thái khoá tài khoản qua /api/admin/accounts/{id}/lock.",
                "method": "POST",
                "endpoint": f"/api/admin/accounts/{account_id}/lock",
                "body": {"locked": locked},
                "payload": {"locked": locked},
                "account_id": account_id,
            }
            return ToolExecutionOutcome(
                output={"proposed": True, "title": title},
                confirmation=confirmation,
            )

        if name == "propose_close_feedback":
            kind = str(args.get("feedback_kind") or "")
            feedback_id = int(args.get("feedback_id") or 0)
            note = str(args.get("resolution_note") or "").strip()
            if kind not in {"rating", "citation"} or feedback_id <= 0:
                return ToolExecutionOutcome(output={"error": "Cần cung cấp feedback_kind và feedback_id hợp lệ."})
            title = f"Đóng phản hồi {kind} #{feedback_id}"
            body = {"resolution_note": note} if note else {}
            confirmation = {
                "action": "close_feedback",
                "kind": "close_feedback",
                "title": title,
                "description": title,
                "impact": "Đánh dấu phản hồi đã được xử lý.",
                "method": "POST",
                "endpoint": f"/api/admin/copilot/feedback/{kind}/{feedback_id}/close",
                "body": body,
                "payload": body,
                "feedback_kind": kind,
                "feedback_id": feedback_id,
            }
            return ToolExecutionOutcome(
                output={"proposed": True, "title": title},
                confirmation=confirmation,
            )

        return ToolExecutionOutcome(output={"error": f"Công cụ không hỗ trợ: {name}"})


def format_tool_output(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))
