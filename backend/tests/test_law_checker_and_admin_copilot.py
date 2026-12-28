"""Unit test cho Law Checker (ADR-0018) và Admin AI Copilot tool calling."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

from traffic_law_chatbot.copilot.admin_tools import AdminCopilotToolbox, ToolExecutionOutcome, _mask_email
from traffic_law_chatbot.copilot.companion import (
    CompanionContext,
    CompanionOrchestrator,
)
from traffic_law_chatbot.copilot.law_checker import (
    _build_queries,
    _DocInfo,
    _parse_llm_verdict,
)
from traffic_law_chatbot.providers.ports import Message, ToolCall, ToolLLMResult


def test_build_queries_extracts_doc_number_and_article_ref() -> None:
    doc = _DocInfo(
        doc_id="168/2024/NĐ-CP",
        number="168/2024/NĐ-CP",
        title="Nghị định quy định xử phạt vi phạm hành chính",
        status="in-force",
        effective="2025-01-01",
    )
    queries = _build_queries(doc, "Điều 7 Khoản 2 Điểm a")
    assert len(queries) == 2
    assert queries[0].doc_number == "168/2024/NĐ-CP"
    assert queries[0].article_ref == "Điều 7"


def test_parse_llm_verdict_accepts_valid_json_and_falls_back_safely() -> None:
    raw_json = (
        '```json\n{"status":"outdated","summary":"Đã sửa đổi một phần.",'
        '"amending_docs":[{"doc_number":"99/2026/NĐ-CP","title":"Nghị định sửa đổi",'
        '"effective_on":"2026-06-01","url":"https://vanban.chinhphu.vn/x","note":"Sửa Điều 7"}]}\n```'
    )
    status, summary, docs = _parse_llm_verdict(raw_json)
    assert status == "outdated"
    assert "sửa đổi" in summary
    assert len(docs) == 1
    assert docs[0]["doc_number"] == "99/2026/NĐ-CP"

    bad_status, _, bad_docs = _parse_llm_verdict("không phải json")
    assert bad_status == "unverified"
    assert bad_docs == []


def test_mask_email_hides_local_part() -> None:
    assert _mask_email("admin.user@example.com") == "ad***@example.com"
    assert _mask_email("a@b.vn") == "a***@b.vn"


class _FakePrivacy:
    async def assert_companion_message_allowed(self, *_args: Any, **_kwargs: Any) -> None:
        return None


@dataclass
class _FakeGrant:
    reservation_id: int = 1
    amount_usd: float = 0.0002


class _FakeBudget:
    async def status(self) -> Any:
        return {"month": "2026-12", "spent_usd": 0.01, "reserved_usd": 0.0, "limit_usd": 2.0, "remaining_usd": 1.99}

    async def reserve_call(self, **_kwargs: Any) -> _FakeGrant:
        return _FakeGrant()

    async def mark_dispatched(self, _reservation_id: int) -> None:
        return None

    async def settle(self, _reservation_id: int, **_kwargs: Any) -> bool:
        return True


class _FakeRunManager:
    async def start_run(self, **_kwargs: Any) -> Any:
        raise AssertionError("không gọi start_run trong test này")


class _FakeToolLLM:
    def __init__(self) -> None:
        self.calls = 0

    async def complete_with_tools(
        self,
        messages: list[Message],
        *,
        tools: Any = None,
        **_kwargs: Any,
    ) -> ToolLLMResult:
        self.calls += 1
        if self.calls == 1:
            assert tools, "phải truyền danh sách Admin tools ở lượt 1"
            return ToolLLMResult(
                text="",
                tool_calls=(
                    ToolCall(id="tc-1", name="list_law_check_status", arguments={"status": "outdated"}),
                    ToolCall(
                        id="tc-2",
                        name="propose_law_check",
                        arguments={"mode": "single", "doc_id": "168/2024/NĐ-CP"},
                    ),
                ),
                cost_usd=0.0001,
            )
        assert any(m.role == "tool" and m.name == "list_law_check_status" for m in messages)
        return ToolLLMResult(
            text="Hiện có 1 văn bản cần cập nhật là 168/2024/NĐ-CP. Bấm xác nhận bên dưới để kiểm tra lại.",
            cost_usd=0.0001,
        )


class _FakeAdminToolbox(AdminCopilotToolbox):
    def __init__(self) -> None:
        pass

    async def execute(self, name: str, arguments: dict[str, Any]) -> ToolExecutionOutcome:
        if name == "list_law_check_status":
            return ToolExecutionOutcome(output={"counts": {"outdated": 1}, "documents": [{"doc_id": "168/2024/NĐ-CP"}]})
        if name == "propose_law_check":
            return ToolExecutionOutcome(
                output={"proposed": True},
                confirmation={
                    "action": "run_law_check",
                    "kind": "run_law_check",
                    "title": f"Kiểm tra văn bản {arguments['doc_id']}",
                    "description": f"Kiểm tra văn bản {arguments['doc_id']}",
                    "impact": "Đối chiếu nguồn chính thức.",
                    "method": "POST",
                    "endpoint": "/api/admin/law-check/run",
                    "body": {"mode": "single", "doc_id": arguments["doc_id"]},
                    "payload": {"mode": "single", "doc_id": arguments["doc_id"]},
                },
            )
        raise AssertionError(f"unexpected tool {name}")


def test_companion_tool_calling_reads_data_and_returns_confirmation_card() -> None:
    orchestrator = CompanionOrchestrator(
        privacy=_FakePrivacy(),
        budget=_FakeBudget(),
        run_manager=_FakeRunManager(),
        llm=_FakeToolLLM(),
        admin_toolbox=_FakeAdminToolbox(),
    )
    resp = asyncio.run(
        orchestrator.handle_message(
            message="Có văn bản luật nào đang bị outdated không? Nếu có thì đề xuất kiểm tra lại 168/2024/NĐ-CP.",
            context=CompanionContext(active_tab="overview"),
            actor_account_id=1,
        )
    )
    assert resp.kind == "proposed_confirmation"
    assert resp.llm_used is True
    assert "168/2024/NĐ-CP" in resp.reply
    assert len(resp.proposed_confirmations) == 1
    assert resp.proposed_confirmations[0].action == "run_law_check"
    assert resp.proposed_confirmations[0].endpoint == "/api/admin/law-check/run"
