"""Test tất định cho Nhánh A — Deterministic Verification Workflow (Ticket 06).

Các double ở đây chỉ thay ranh giới port (tools/LLM/budget/policy/emitter) để kiểm
hành vi điều phối, số lượt LLM, thứ tự checkpoint/event và fail-closed. Không gọi
OpenRouter/Search/Fetcher thật, không chạy benchmark.
"""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from traffic_law_chatbot.copilot.workflow_graph import (
    SOURCE_BLOCKED_WAF,
    WORKFLOW_MAX_FETCH_CANDIDATES,
    WORKFLOW_MAX_QUERIES,
    WORKFLOW_MAX_TOKENS,
    WORKFLOW_NODE_NAMES,
    WORKFLOW_REASONING_EFFORT,
    WORKFLOW_TEMPERATURE,
    BudgetGuardWorkflowBudget,
    OpenRouterWorkflowLLM,
    ToolboxWorkflowTools,
    WorkflowDeps,
    WorkflowEngine,
    WorkflowEngineResult,
    WorkflowOutcome,
    WorkflowRequest,
    build_structured_queries,
    run_workflow,
)
from traffic_law_chatbot.providers.ports import LLMResult, Usage

DRAFT_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {"verdict": {"type": "string"}},
    "required": ["verdict"],
}

RAW_CASE: dict[str, Any] = {
    "id": 7,
    "source_kind": "feedback",
    "feedback_kind": "citation",
    "feedback_id": 9,
    "target_doc_id": "168/2024/NĐ-CP",
    "target_scope_level": "article",
    "target_provision_ref": "Điều 6",
    "check_as_of_date": "2026-12-25",
    "status": "open",
    "question": "CÂU HỎI THÔ BÍ MẬT KHÔNG ĐƯỢC GỬI",
    "email": "nguoidung@example.com",
    "note": "GHI CHÚ RIÊNG TƯ KHÔNG ĐƯỢC GỬI",
}

CORPUS: dict[str, Any] = {
    "document": {
        "doc_id": "168/2024/NĐ-CP",
        "number": "168/2024/NĐ-CP",
        "type": "nghi-dinh",
        "status": "in-force",
    },
    "provisions": [
        {
            "id": "168/2024/NĐ-CP:Điều6",
            "address": "Điều 6",
            "text": "Điều 6. Xử phạt người điều khiển xe",
        }
    ],
    "chunks": [{"chunk_id": "168/2024/NĐ-CP:Điều6.Khoản5", "text": "Nồng độ cồn vượt quá 0,25 miligam."}],
    "relations": [],
}

ACTIVE_EXCERPT = {
    "id": 11,
    "source_field": "citation_reason",
    "redacted_text": "Phản ánh văn bản hết hiệu lực [đã che PII]",
}
REVOKED_EXCERPT = {
    "id": 12,
    "source_field": "citation_reason",
    "redacted_text": "TRÍCH ĐOẠN ĐÃ THU HỒI KHÔNG ĐƯỢC GỬI",
    "revoked_at": "2026-12-01T00:00:00+07:00",
}

DEFAULT_SEARCH_RESPONSE = {
    "results": [
        {"url": "https://vbpl.vn/van-ban/chi-tiet/168-2024-ND-CP"},
        {"url": "https://congbao.chinhphu.vn/van-ban/168-2024-nd-cp"},
        {"url": "https://vanban.bocongan.gov.vn/vb/168-2024-nd-cp"},
        {"url": "https://vanban.chinhphu.vn/van-ban/third-candidate"},
        {"url": "https://example.com/khong-thuoc-allowlist"},
    ]
}


class RecordingEmitter:
    def __init__(self, on_step: Callable[[dict[str, Any]], None] | None = None) -> None:
        self.on_step = on_step
        self.steps: list[dict[str, Any]] = []
        self.events: list[dict[str, Any]] = []

    async def checkpoint_step(
        self,
        *,
        step_seq: int,
        node_name: str,
        status: str,
        latency_ms: int,
        cost_usd: float,
        summary: Mapping[str, object],
    ) -> None:
        step = {
            "step_seq": step_seq,
            "node_name": node_name,
            "status": status,
            "latency_ms": latency_ms,
            "cost_usd": cost_usd,
            "summary": dict(summary),
        }
        self.steps.append(step)
        if self.on_step is not None:
            self.on_step(step)

    async def emit_event(self, *, event_type: str, payload: Mapping[str, object]) -> None:
        self.events.append({"event_type": event_type, "payload": dict(payload)})


class FakeBudget:
    def __init__(self, *, allow: bool = True) -> None:
        self.allow = allow
        self.reserve_calls: list[dict[str, Any]] = []
        self.settle_calls: list[dict[str, Any]] = []

    async def reserve_call(
        self,
        *,
        run_id: int,
        step_seq: int,
        attempt: int,
        max_tokens: int,
        payload_utf8_bytes: int,
    ) -> object | None:
        call = {
            "run_id": run_id,
            "step_seq": step_seq,
            "attempt": attempt,
            "max_tokens": max_tokens,
            "payload_utf8_bytes": payload_utf8_bytes,
        }
        self.reserve_calls.append(call)
        if not self.allow:
            return None
        return {"amount_usd": 0.01, **call}

    async def settle_call(
        self,
        reservation: object,
        *,
        cost_usd: float | None,
        cost_unknown: bool,
    ) -> None:
        self.settle_calls.append(
            {"reservation": reservation, "cost_usd": cost_usd, "cost_unknown": cost_unknown}
        )


class FakeLLM:
    def __init__(
        self,
        *,
        response: Mapping[str, Any] | None = None,
        text: str | None = None,
        error: Exception | None = None,
        cost_usd: float = 0.0123,
        cost_unknown: bool = False,
    ) -> None:
        self.response = response
        self.text = text
        self.error = error
        self.cost_usd = cost_usd
        self.cost_unknown = cost_unknown
        self.calls: list[dict[str, Any]] = []

    async def complete_json(
        self,
        messages: Sequence[Mapping[str, str]],
        *,
        response_schema: Mapping[str, object],
        temperature: float,
        reasoning_effort: str,
        max_tokens: int,
    ) -> LLMResult:
        self.calls.append(
            {
                "messages": [dict(message) for message in messages],
                "response_schema": dict(response_schema),
                "temperature": temperature,
                "reasoning_effort": reasoning_effort,
                "max_tokens": max_tokens,
            }
        )
        if self.error is not None:
            raise self.error
        text = self.text if self.text is not None else json.dumps(self.response or {}, ensure_ascii=False)
        return LLMResult(
            text=text,
            usage=Usage(prompt_tokens=100, completion_tokens=50),
            cost_usd=self.cost_usd,
            latency_ms=5,
            finish_reason="stop",
            cost_unknown=self.cost_unknown,
        )


class FakePolicy:
    def __init__(self, handler: Callable[..., Mapping[str, Any]] | None = None) -> None:
        self.handler = handler
        self.calls: list[dict[str, Any]] = []

    def evaluate_draft(
        self,
        draft: Mapping[str, object],
        *,
        case: Mapping[str, object],
        evidences: Sequence[Mapping[str, object]],
        feedback_kind: str | None = None,
    ) -> Mapping[str, Any]:
        call = {
            "draft": copy.deepcopy(dict(draft)),
            "case": copy.deepcopy(dict(case)),
            "evidences": [copy.deepcopy(dict(item)) for item in evidences],
            "feedback_kind": feedback_kind,
        }
        self.calls.append(call)
        if self.handler is not None:
            return dict(self.handler(**call))
        result = dict(draft)
        result.setdefault("policy_violations", [])
        return result


class FakePrivacy:
    def __init__(
        self,
        *,
        excerpts: Sequence[Mapping[str, Any]] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.excerpts = list(excerpts) if excerpts is not None else [
            {"excerpt_id": 11, "source_field": "citation_reason", "redacted_text": ACTIVE_EXCERPT["redacted_text"]}
        ]
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def build_llm_public_payload(
        self,
        *,
        case_id: int,
        excerpt_ids: Sequence[int] = (),
        base_context: Mapping[str, object] | None = None,
    ) -> Mapping[str, object]:
        self.calls.append(
            {
                "case_id": case_id,
                "excerpt_ids": list(excerpt_ids),
                "base_context": dict(base_context or {}),
            }
        )
        if self.error is not None:
            raise self.error
        return {"context": dict(base_context or {}), "excerpts": [dict(item) for item in self.excerpts]}


class FakeTools:
    def __init__(
        self,
        *,
        case: Mapping[str, Any] | None = None,
        corpus: Mapping[str, Any] | None = None,
        approved_excerpts: Sequence[Mapping[str, Any]] | None = None,
        fresh_excerpts: Sequence[Mapping[str, Any]] | None = None,
        evidences: Sequence[Mapping[str, Any]] | None = None,
        search_responses: Sequence[Mapping[str, Any]] | None = None,
        fetch_results: Mapping[str, Mapping[str, Any]] | None = None,
        on_fetch: Callable[[], None] | None = None,
        fail_second_inspect: bool = False,
    ) -> None:
        self.case = dict(case or RAW_CASE)
        self.corpus = dict(corpus or CORPUS)
        default_excerpts = [ACTIVE_EXCERPT, REVOKED_EXCERPT]
        self.approved_excerpts = list(approved_excerpts if approved_excerpts is not None else default_excerpts)
        self.fresh_excerpts = list(fresh_excerpts) if fresh_excerpts is not None else None
        self.evidences = list(evidences or [])
        self.search_responses = (
            list(search_responses) if search_responses is not None else [DEFAULT_SEARCH_RESPONSE]
        )
        self.fetch_results = {key: dict(value) for key, value in (fetch_results or {}).items()}
        self.on_fetch = on_fetch
        self.fail_second_inspect = fail_second_inspect
        self.inspect_calls: list[dict[str, Any]] = []
        self.corpus_calls: list[dict[str, Any]] = []
        self.search_calls: list[dict[str, Any]] = []
        self.fetch_calls: list[dict[str, Any]] = []
        self.blocked_calls: list[dict[str, Any]] = []
        self.submit_calls: list[dict[str, Any]] = []
        self._next_blocked_id = 31

    async def inspect_case_context(self, *, case_id: int, run_id: int) -> Mapping[str, object]:
        self.inspect_calls.append({"case_id": case_id, "run_id": run_id})
        if self.fail_second_inspect and len(self.inspect_calls) >= 2:
            raise RuntimeError("không đọc lại được trích đoạn")
        excerpts = (
            self.fresh_excerpts
            if len(self.inspect_calls) >= 2 and self.fresh_excerpts is not None
            else self.approved_excerpts
        )
        return {
            "case": dict(self.case),
            "approved_excerpts": [dict(item) for item in excerpts],
            "evidences": [dict(item) for item in self.evidences],
        }

    async def corpus_lookup(
        self,
        *,
        doc_id: str | None = None,
        so_hieu: str | None = None,
        provision_id: str | None = None,
    ) -> Mapping[str, object]:
        self.corpus_calls.append({"doc_id": doc_id, "so_hieu": so_hieu, "provision_id": provision_id})
        return copy.deepcopy(self.corpus)

    async def search_official(
        self,
        *,
        case_id: int,
        run_id: int,
        query: Mapping[str, object],
    ) -> Mapping[str, object]:
        index = len(self.search_calls)
        self.search_calls.append({"case_id": case_id, "run_id": run_id, "query": dict(query)})
        response = self.search_responses[min(index, len(self.search_responses) - 1)]
        return copy.deepcopy(dict(response))

    async def fetch_official_doc(
        self,
        *,
        case_id: int,
        run_id: int,
        url: str,
    ) -> Mapping[str, object]:
        self.fetch_calls.append({"case_id": case_id, "run_id": run_id, "url": url})
        if self.on_fetch is not None:
            self.on_fetch()
        if url in self.fetch_results:
            return copy.deepcopy(self.fetch_results[url])
        return {
            "evidence_id": 20 + len(self.fetch_calls),
            "url": url,
            "evidence_kind": "full_text",
            "facts_json": [],
        }

    async def record_blocked_source(
        self,
        *,
        case_id: int,
        run_id: int,
        url: str,
        code: str,
    ) -> Mapping[str, object]:
        self.blocked_calls.append({"case_id": case_id, "run_id": run_id, "url": url, "code": code})
        evidence_id = self._next_blocked_id
        self._next_blocked_id += 1
        return {
            "evidence_id": evidence_id,
            "url": url,
            "evidence_kind": "blocked_or_unreadable",
            "facts_json": [],
        }

    async def submit_draft(
        self,
        *,
        case_id: int,
        run_id: int,
        draft: Mapping[str, object],
    ) -> Mapping[str, object]:
        self.submit_calls.append(
            {"case_id": case_id, "run_id": run_id, "draft": copy.deepcopy(dict(draft))}
        )
        return {"saved": True}


def _complete_fetch_results() -> dict[str, dict[str, Any]]:
    return {
        "https://congbao.chinhphu.vn/van-ban/168-2024-nd-cp": {
            "evidence_id": 21,
            "url": "https://congbao.chinhphu.vn/van-ban/168-2024-nd-cp",
            "evidence_kind": "full_text",
            "facts_json": [
                {
                    "target_doc_id": "168/2024/NĐ-CP",
                    "effect": "amended",
                    "history_through": "2026-12-25",
                }
            ],
        },
        "https://vanban.bocongan.gov.vn/vb/168-2024-nd-cp": {
            "evidence_id": 22,
            "url": "https://vanban.bocongan.gov.vn/vb/168-2024-nd-cp",
            "evidence_kind": "effectivity_history",
            "facts_json": [
                {
                    "target_doc_id": "168/2024/NĐ-CP",
                    "effect": "amended",
                    "effective_on": "2026-07-01",
                    "history_through": "2026-12-25",
                }
            ],
        },
    }


def _deps(
    *,
    tools: FakeTools | None = None,
    llm: FakeLLM | None = None,
    budget: FakeBudget | None = None,
    policy: FakePolicy | None = None,
    emitter: RecordingEmitter | None = None,
    privacy: FakePrivacy | None = None,
) -> tuple[WorkflowDeps, FakeTools, FakeLLM, FakeBudget, FakePolicy, RecordingEmitter]:
    tools = tools or FakeTools(fetch_results=_complete_fetch_results())
    llm = llm or FakeLLM(
        response={
            "verdict": "verified_no_change",
            "check_as_of_date": "2026-12-25",
            "claims": [{"text": "Còn hiệu lực", "evidence_ids": [21, 22], "locator": "Điều 6"}],
            "missing_items": [],
            "summary": "Đủ căn cứ",
        }
    )
    budget = budget or FakeBudget()
    policy = policy or FakePolicy()
    emitter = emitter or RecordingEmitter()
    deps = WorkflowDeps(
        tools=tools,
        llm=llm,
        budget=budget,
        policy=policy,
        emitter=emitter,
        privacy=privacy,
        draft_output_schema=DRAFT_SCHEMA,
    )
    return deps, tools, llm, budget, policy, emitter


def test_complete_case_uses_one_llm_and_checkpoints_all_nodes() -> None:
    deps, tools, llm, budget, policy, emitter = _deps()

    outcome = asyncio.run(run_workflow(WorkflowRequest(run_id=1, case_id=7), deps))

    assert isinstance(outcome, WorkflowOutcome)
    assert outcome.status == "draft_ready"
    assert outcome.verdict == "verified_no_change"
    assert outcome.llm_calls == 1
    assert len(llm.calls) == 1
    call = llm.calls[0]
    assert call["temperature"] == WORKFLOW_TEMPERATURE
    assert call["reasoning_effort"] == WORKFLOW_REASONING_EFFORT
    assert call["max_tokens"] == WORKFLOW_MAX_TOKENS
    assert call["response_schema"] == DRAFT_SCHEMA

    assert [step["node_name"] for step in emitter.steps] == list(WORKFLOW_NODE_NAMES)
    assert [step["step_seq"] for step in emitter.steps] == [1, 2, 3, 4, 5]
    assert all(step["status"] == "completed" for step in emitter.steps)
    event_types = [event["event_type"] for event in emitter.events]
    assert event_types.count("step_completed") == len(WORKFLOW_NODE_NAMES)
    assert "draft_ready" in event_types
    assert event_types[-1] == "done"

    assert len(budget.reserve_calls) == 1
    assert budget.reserve_calls[0]["max_tokens"] == WORKFLOW_MAX_TOKENS
    assert budget.reserve_calls[0]["step_seq"] == 5
    assert budget.reserve_calls[0]["payload_utf8_bytes"] > 0
    assert len(budget.settle_calls) == 1
    assert budget.settle_calls[0]["cost_usd"] == 0.0123
    assert budget.settle_calls[0]["cost_unknown"] is False

    assert len(tools.search_calls) == WORKFLOW_MAX_QUERIES
    assert len(tools.fetch_calls) == WORKFLOW_MAX_FETCH_CANDIDATES
    fetched_urls = [call["url"] for call in tools.fetch_calls]
    assert "https://vbpl.vn/van-ban/chi-tiet/168-2024-ND-CP" not in fetched_urls
    assert all("example.com" not in url for url in fetched_urls)
    assert tools.blocked_calls == [
        {
            "case_id": 7,
            "run_id": 1,
            "url": "https://vbpl.vn/van-ban/chi-tiet/168-2024-ND-CP",
            "code": SOURCE_BLOCKED_WAF,
        }
    ]
    assert outcome.blocked_sources == (SOURCE_BLOCKED_WAF,)
    assert outcome.search_degraded is False

    prompt_blob = json.dumps(llm.calls[0]["messages"], ensure_ascii=False)
    assert ACTIVE_EXCERPT["redacted_text"] in prompt_blob
    assert REVOKED_EXCERPT["redacted_text"] not in prompt_blob
    assert RAW_CASE["question"] not in prompt_blob
    assert RAW_CASE["email"] not in prompt_blob
    assert RAW_CASE["note"] not in prompt_blob

    for call in tools.search_calls:
        query_blob = json.dumps(call["query"], ensure_ascii=False)
        assert RAW_CASE["question"] not in query_blob
        assert RAW_CASE["email"] not in query_blob
        assert RAW_CASE["note"] not in query_blob

    policy_call = policy.calls[0]
    assert policy_call["feedback_kind"] == "citation"
    policy_evidence_ids = {item.get("evidence_id") for item in policy_call["evidences"]}
    assert {21, 22}.issubset(policy_evidence_ids)
    policy_evidence_ids_by_id = {item.get("id") for item in policy_call["evidences"]}
    assert {21, 22, 31}.issubset(policy_evidence_ids_by_id)
    blocked = [item for item in policy_call["evidences"] if item.get("evidence_kind") == "blocked_or_unreadable"]
    assert blocked and blocked[0]["error"] == SOURCE_BLOCKED_WAF
    assert len(tools.submit_calls) == 1
    assert tools.submit_calls[0]["draft"]["verdict"] == "verified_no_change"
    assert set(outcome.evidence_ids) == {21, 22, 31}


def test_missing_history_downgrades_to_unverified_even_if_llm_claims_no_change() -> None:
    fetch_results = {
        "https://congbao.chinhphu.vn/van-ban/168-2024-nd-cp": {
            "evidence_id": 21,
            "url": "https://congbao.chinhphu.vn/van-ban/168-2024-nd-cp",
            "evidence_kind": "full_text",
            "facts_json": [],
        },
        "https://vanban.bocongan.gov.vn/vb/168-2024-nd-cp": {
            "evidence_id": 22,
            "url": "https://vanban.bocongan.gov.vn/vb/168-2024-nd-cp",
            "evidence_kind": "full_text",
            "facts_json": [],
        },
    }
    tools = FakeTools(fetch_results=fetch_results)

    def enforce_history(draft: Mapping[str, Any], **_: Any) -> Mapping[str, Any]:
        # Mô phỏng hợp đồng EvidencePolicy: thiếu lịch sử hiệu lực/WAF chưa thay thế.
        result = dict(draft)
        result["verdict"] = "unverified"
        result["policy_violations"] = ["missing_effectivity_history"]
        result["missing_items"] = ["missing_effectivity_history"]
        return result

    deps, tools, llm, _budget, policy, _emitter = _deps(
        tools=tools,
        policy=FakePolicy(handler=enforce_history),
    )

    outcome = asyncio.run(run_workflow(WorkflowRequest(run_id=2, case_id=7), deps))

    assert len(llm.calls) == 1
    assert outcome.llm_calls == 1
    assert outcome.status == "unverified"
    assert outcome.verdict == "unverified"
    assert outcome.policy_violations == ("missing_effectivity_history",)
    assert "missing_effectivity_history" in outcome.missing_items
    assert tools.submit_calls[0]["draft"]["verdict"] == "unverified"
    policy_evidences = policy.calls[0]["evidences"]
    kinds = {item.get("evidence_kind") for item in policy_evidences}
    assert {"full_text", "blocked_or_unreadable"}.issubset(kinds)
    blocked = [item for item in policy_evidences if item.get("evidence_kind") == "blocked_or_unreadable"]
    assert blocked and blocked[0].get("error") == SOURCE_BLOCKED_WAF


def test_paid_invalid_draft_keeps_usage_and_large_corpus_stays_bounded() -> None:
    tools = FakeTools(corpus={**CORPUS, "chunks": [{"text": "x" * 50000, "body": "y" * 50000}]})
    deps, _, llm, budget, _, _ = _deps(tools=tools, llm=FakeLLM(response={"verdict": "invalid"}))
    outcome = asyncio.run(run_workflow(WorkflowRequest(run_id=1, case_id=7), deps))
    assert outcome.status == "error"
    assert outcome.llm_calls == 1 and outcome.cost_usd == 0.0123
    assert len(json.dumps(llm.calls[0]["messages"], ensure_ascii=False).encode()) < 32768
    assert len(budget.settle_calls) == 1


def test_rating_feedback_ends_triage_only() -> None:
    rating_case = {**RAW_CASE, "feedback_kind": "rating"}
    tools = FakeTools(case=rating_case, search_responses=[{"results": []}])

    from traffic_law_chatbot.copilot import evidence_policy

    deps, tools, _llm, _budget, _policy, _emitter = _deps(
        tools=tools,
        llm=FakeLLM(response={"verdict": "verified_changed", "claims": []}),
        policy=evidence_policy,
    )

    outcome = asyncio.run(run_workflow(WorkflowRequest(run_id=3, case_id=7), deps))

    assert outcome.status == "draft_ready"
    assert outcome.verdict == "triage_only"
    assert tools.submit_calls[0]["draft"]["verdict"] == "triage_only"
    assert "rating_khong_du_can_cu_hieu_luc" in outcome.missing_items


def test_conflict_case_downgrades_and_preserves_both_evidences() -> None:
    fetch_results = {
        "https://congbao.chinhphu.vn/van-ban/168-2024-nd-cp": {
            "evidence_id": 21,
            "url": "https://congbao.chinhphu.vn/van-ban/168-2024-nd-cp",
            "evidence_kind": "effectivity_history",
            "facts_json": [{"target_doc_id": "168/2024/NĐ-CP", "effect": "unchanged"}],
        },
        "https://vanban.bocongan.gov.vn/vb/168-2024-nd-cp": {
            "evidence_id": 22,
            "url": "https://vanban.bocongan.gov.vn/vb/168-2024-nd-cp",
            "evidence_kind": "amending_act",
            "facts_json": [{"target_doc_id": "168/2024/NĐ-CP", "effect": "amended"}],
        },
    }
    draft_with_both = {
        "verdict": "verified_changed",
        "check_as_of_date": "2026-12-25",
        "claims": [
            {"text": "Còn hiệu lực", "evidence_ids": [21], "locator": "Điều 6"},
            {"text": "Bị sửa đổi", "evidence_ids": [22], "locator": "Điều 6"},
        ],
        "missing_items": [],
    }
    tools = FakeTools(fetch_results=fetch_results)

    def mark_conflict(draft: Mapping[str, Any], **_: Any) -> Mapping[str, Any]:
        result = dict(draft)
        result["verdict"] = "unverified"
        result["policy_violations"] = ["unresolved_conflict"]
        result["missing_items"] = ["can_doi_chieu_mau_thuan"]
        return result

    deps, tools, _llm, _budget, policy, _emitter = _deps(
        tools=tools,
        llm=FakeLLM(response=draft_with_both),
        policy=FakePolicy(handler=mark_conflict),
    )

    outcome = asyncio.run(run_workflow(WorkflowRequest(run_id=4, case_id=7), deps))

    assert outcome.status == "unverified"
    assert outcome.verdict == "unverified"
    assert outcome.policy_violations == ("unresolved_conflict",)
    policy_evidence_ids = {item.get("evidence_id") for item in policy.calls[0]["evidences"]}
    assert {21, 22}.issubset(policy_evidence_ids)
    submitted = tools.submit_calls[0]["draft"]
    submitted_ids = [evidence_id for claim in submitted["claims"] for evidence_id in claim["evidence_ids"]]
    assert submitted_ids == [21, 22]
    assert submitted["verdict"] == "unverified"
    assert {21, 22}.issubset(set(outcome.evidence_ids))


def test_cancel_during_fetch_stops_cleanly_before_llm() -> None:
    cancel_event = asyncio.Event()
    tools = FakeTools(
        fetch_results=_complete_fetch_results(),
        on_fetch=cancel_event.set,
    )
    deps, tools, llm, budget, _policy, emitter = _deps(tools=tools)

    outcome = asyncio.run(run_workflow(WorkflowRequest(run_id=5, case_id=7), deps, cancel_event=cancel_event))

    assert outcome.status == "stopped"
    assert outcome.llm_calls == 0
    assert llm.calls == []
    assert budget.reserve_calls == []
    assert budget.settle_calls == []
    assert tools.submit_calls == []
    assert emitter.steps[-1]["node_name"] == "fetch_official_candidates"
    assert emitter.steps[-1]["status"] == "skipped"
    assert [step["node_name"] for step in emitter.steps] == list(WORKFLOW_NODE_NAMES[:4])
    paused = [event for event in emitter.events if event["event_type"] == "paused"]
    assert paused and paused[-1]["payload"]["reason"] == "cancel_requested"


def test_cancel_between_nodes_stops_before_synthesize_draft() -> None:
    cancel_event = asyncio.Event()

    def cancel_after_fetch(step: dict[str, Any]) -> None:
        if step["node_name"] == "fetch_official_candidates":
            cancel_event.set()

    emitter = RecordingEmitter(on_step=cancel_after_fetch)
    deps, _tools, llm, budget, _policy, emitter = _deps(emitter=emitter)

    outcome = asyncio.run(run_workflow(WorkflowRequest(run_id=5, case_id=7), deps, cancel_event=cancel_event))

    assert outcome.status == "stopped"
    assert outcome.llm_calls == 0
    assert llm.calls == []
    assert budget.reserve_calls == []
    assert [step["node_name"] for step in emitter.steps] == list(WORKFLOW_NODE_NAMES)
    assert emitter.steps[-1]["node_name"] == "synthesize_draft"
    assert emitter.steps[-1]["status"] == "skipped"
    paused = [event for event in emitter.events if event["event_type"] == "paused"]
    assert paused and paused[-1]["payload"] == {
        "node_name": "synthesize_draft",
        "reason": "cancel_requested",
    }


def test_budget_denied_pauses_without_llm_call() -> None:
    deps, tools, llm, budget, policy, emitter = _deps(budget=FakeBudget(allow=False))

    outcome = asyncio.run(run_workflow(WorkflowRequest(run_id=6, case_id=7), deps))

    assert outcome.status == "paused_budget"
    assert outcome.llm_calls == 0
    assert llm.calls == []
    assert len(budget.reserve_calls) == 1
    assert budget.settle_calls == []
    assert tools.submit_calls == []
    assert policy.calls == []
    assert emitter.steps[-1]["node_name"] == "synthesize_draft"
    assert emitter.steps[-1]["status"] == "skipped"
    paused = [event for event in emitter.events if event["event_type"] == "paused"]
    assert paused and paused[-1]["payload"]["reason"] == "budget_exhausted"
    assert "draft_ready" not in [event["event_type"] for event in emitter.events]


def test_llm_failure_settles_fail_closed_and_does_not_save_draft() -> None:
    llm = FakeLLM(error=TimeoutError("timeout"))
    deps, tools, llm, budget, _policy, emitter = _deps(llm=llm)

    outcome = asyncio.run(run_workflow(WorkflowRequest(run_id=7, case_id=7), deps))

    assert outcome.status == "error"
    assert outcome.llm_calls == 1
    assert outcome.cost_unknown is True
    assert len(llm.calls) == 1
    assert len(budget.reserve_calls) == 1
    assert len(budget.settle_calls) == 1
    assert budget.settle_calls[0]["cost_usd"] is None
    assert budget.settle_calls[0]["cost_unknown"] is True
    assert tools.submit_calls == []
    assert emitter.steps[-1]["node_name"] == "synthesize_draft"
    assert emitter.steps[-1]["status"] == "failed"
    assert "error" in [event["event_type"] for event in emitter.events]


def test_revoked_excerpt_removed_on_fresh_recheck_and_never_falls_back() -> None:
    tools = FakeTools(
        approved_excerpts=[ACTIVE_EXCERPT],
        fresh_excerpts=[REVOKED_EXCERPT],
        fetch_results=_complete_fetch_results(),
    )
    deps, tools, llm, _budget, _policy, _emitter = _deps(tools=tools)

    outcome = asyncio.run(run_workflow(WorkflowRequest(run_id=8, case_id=7), deps))

    assert outcome.status == "draft_ready"
    assert len(tools.inspect_calls) == 2
    prompt_blob = json.dumps(llm.calls[0]["messages"], ensure_ascii=False)
    assert ACTIVE_EXCERPT["redacted_text"] not in prompt_blob
    assert REVOKED_EXCERPT["redacted_text"] not in prompt_blob


def test_failed_excerpt_recheck_fails_closed_by_dropping_excerpts() -> None:
    tools = FakeTools(
        approved_excerpts=[ACTIVE_EXCERPT],
        fetch_results=_complete_fetch_results(),
        fail_second_inspect=True,
    )
    deps, tools, llm, _budget, _policy, _emitter = _deps(tools=tools)

    outcome = asyncio.run(run_workflow(WorkflowRequest(run_id=9, case_id=7), deps))

    assert outcome.status == "draft_ready"
    assert len(llm.calls) == 1
    prompt_blob = json.dumps(llm.calls[0]["messages"], ensure_ascii=False)
    assert ACTIVE_EXCERPT["redacted_text"] not in prompt_blob


def test_privacy_guard_filters_excerpts_and_receives_only_public_context() -> None:
    tools = FakeTools(fetch_results=_complete_fetch_results())
    privacy = FakePrivacy(
        excerpts=[
            {
                "excerpt_id": 11,
                "source_field": "citation_reason",
                "redacted_text": ACTIVE_EXCERPT["redacted_text"],
            }
        ]
    )
    deps, tools, llm, _budget, _policy, _emitter = _deps(tools=tools, privacy=privacy)

    outcome = asyncio.run(run_workflow(WorkflowRequest(run_id=12, case_id=7), deps))

    assert outcome.status == "draft_ready"
    assert len(privacy.calls) == 1
    call = privacy.calls[0]
    assert call["case_id"] == 7
    assert set(call["excerpt_ids"]) == {11}
    assert set(call["base_context"]) <= {
        "case_id",
        "source_kind",
        "feedback_kind",
        "target_doc_id",
        "target_scope_level",
        "target_provision_ref",
        "check_as_of_date",
        "case_status",
    }
    serialized_context = json.dumps(call["base_context"], ensure_ascii=False)
    assert RAW_CASE["question"] not in serialized_context
    assert RAW_CASE["email"] not in serialized_context
    assert RAW_CASE["note"] not in serialized_context
    prompt_blob = json.dumps(llm.calls[0]["messages"], ensure_ascii=False)
    assert ACTIVE_EXCERPT["redacted_text"] in prompt_blob
    assert REVOKED_EXCERPT["redacted_text"] not in prompt_blob
    assert outcome.state == {"excerpt_ids": [11]}


def test_privacy_violation_stops_before_llm_and_budget() -> None:
    tools = FakeTools(fetch_results=_complete_fetch_results())
    privacy = FakePrivacy(error=RuntimeError("email_detected"))
    deps, tools, llm, budget, _policy, emitter = _deps(tools=tools, privacy=privacy)

    outcome = asyncio.run(run_workflow(WorkflowRequest(run_id=13, case_id=7), deps))

    assert outcome.status == "error"
    assert outcome.llm_calls == 0
    assert outcome.state == {"excerpt_ids": []}
    assert llm.calls == []
    assert budget.reserve_calls == []
    assert tools.submit_calls == []
    assert emitter.steps[-1]["node_name"] == "synthesize_draft"
    assert emitter.steps[-1]["status"] == "failed"
    assert emitter.steps[-1]["summary"]["reason"] == "privacy_violation"
    assert "error" in [event["event_type"] for event in emitter.events]


def test_build_structured_queries_is_public_bounded_and_deterministic() -> None:
    queries = build_structured_queries(
        {
            **RAW_CASE,
            "target_provision_ref": "168/2024/NĐ-CP:Điều12.Khoản2",
            "target_doc_id": "168/2024/NĐ-CP",
        },
        CORPUS,
    )

    assert len(queries) == WORKFLOW_MAX_QUERIES
    assert queries[0] == {
        "doc_number": "168/2024/NĐ-CP",
        "doc_type": "nghi_dinh",
        "article_ref": "Điều 12",
        "target_domains": [
            "congbao.chinhphu.vn",
            "vanban.chinhphu.vn",
            "vanban.bocongan.gov.vn",
            "vbpl.vn",
        ],
        "intent_topic": "hieu_luc",
    }
    assert queries[1]["intent_topic"] == "sua_doi_bo_sung"
    blob = json.dumps(queries, ensure_ascii=False)
    assert RAW_CASE["question"] not in blob
    assert RAW_CASE["email"] not in blob
    assert RAW_CASE["note"] not in blob
    assert queries == build_structured_queries(
        {
            **RAW_CASE,
            "target_provision_ref": "168/2024/NĐ-CP:Điều12.Khoản2",
            "target_doc_id": "168/2024/NĐ-CP",
        },
        CORPUS,
    )


def test_build_structured_queries_returns_empty_without_public_fields() -> None:
    assert build_structured_queries({"question": RAW_CASE["question"]}, {}) == []
    assert build_structured_queries({"target_scope_level": "document"}, {}) == []


def test_fetch_facts_and_error_code_are_preserved_for_policy() -> None:
    fetch_results = {
        "https://congbao.chinhphu.vn/van-ban/168-2024-nd-cp": {
            "evidence_id": 21,
            "url": "https://congbao.chinhphu.vn/van-ban/168-2024-nd-cp",
            "evidence_kind": "full_text",
            "facts": [
                {
                    "target_doc_id": "168/2024/NĐ-CP",
                    "effect": "unchanged",
                    "history_through": "2026-12-25",
                }
            ],
        },
        "https://vanban.bocongan.gov.vn/vb/168-2024-nd-cp": {
            "evidence_id": 22,
            "url": "https://vanban.bocongan.gov.vn/vb/168-2024-nd-cp",
            "status": "blocked",
            "error_code": SOURCE_BLOCKED_WAF,
            "facts": [],
        },
    }
    tools = FakeTools(fetch_results=fetch_results)
    deps, tools, _llm, _budget, policy, _emitter = _deps(tools=tools)

    outcome = asyncio.run(run_workflow(WorkflowRequest(run_id=10, case_id=7), deps))

    assert outcome.blocked_sources == (SOURCE_BLOCKED_WAF,)
    policy_evidences = policy.calls[0]["evidences"]
    first = next(item for item in policy_evidences if item.get("evidence_id") == 21)
    assert first["id"] == 21
    assert first["facts_json"] == fetch_results["https://congbao.chinhphu.vn/van-ban/168-2024-nd-cp"]["facts"]
    blocked = next(item for item in policy_evidences if item.get("evidence_id") == 22)
    assert blocked["evidence_kind"] == "blocked_or_unreadable"
    assert blocked["error"] == SOURCE_BLOCKED_WAF
    assert blocked["id"] == 22


class RuntimeEmitterDouble:
    def __init__(self, *, cancelled: bool = False) -> None:
        self.cancelled = cancelled
        self.steps: list[dict[str, Any]] = []
        self.events: list[dict[str, Any]] = []
        self.saved_states: list[dict[str, Any]] = []
        self.costs: list[dict[str, Any]] = []

    async def emit(self, event_type: str, payload: Mapping[str, Any] | None = None) -> int:
        self.events.append({"event_type": event_type, "payload": dict(payload or {})})
        return len(self.events)

    async def record_step(
        self,
        *,
        step_seq: int,
        node_name: str,
        tool_name: str | None = None,
        status: str = "completed",
        latency_ms: int = 0,
        cost_usd: float = 0,
        summary: Mapping[str, Any] | None = None,
    ) -> None:
        self.steps.append(
            {
                "step_seq": step_seq,
                "node_name": node_name,
                "tool_name": tool_name,
                "status": status,
                "latency_ms": latency_ms,
                "cost_usd": cost_usd,
                "summary": dict(summary or {}),
            }
        )

    async def save_state(self, state: Mapping[str, Any]) -> None:
        self.saved_states.append(dict(state))

    async def record_cost(self, cost_usd: float, *, cost_unknown: bool = False) -> None:
        self.costs.append({"cost_usd": cost_usd, "cost_unknown": cost_unknown})

    def is_cancelled(self) -> bool:
        return self.cancelled


class RuntimeContextDouble:
    def __init__(self, emitter: RuntimeEmitterDouble, *, run_id: int = 1, case_id: int = 7) -> None:
        self.run_id = run_id
        self.case_id = case_id
        self.engine_mode = "workflow"
        self.state: dict[str, Any] = {}
        self.cancel_event = asyncio.Event()
        self.emitter = emitter


def test_workflow_engine_bridges_ticket05_context_and_emitter() -> None:
    tools = FakeTools(fetch_results=_complete_fetch_results())
    llm = FakeLLM(
        response={
            "verdict": "verified_no_change",
            "check_as_of_date": "2026-12-25",
            "claims": [{"text": "Còn hiệu lực", "evidence_ids": [21, 22], "locator": "Điều 6"}],
            "missing_items": [],
        }
    )
    budget = FakeBudget()
    policy = FakePolicy()
    emitter = RuntimeEmitterDouble()
    engine = WorkflowEngine(
        tools=tools,
        llm=llm,
        budget=budget,
        policy=policy,
        draft_output_schema=DRAFT_SCHEMA,
    )

    result = asyncio.run(engine.run(RuntimeContextDouble(emitter)))

    assert isinstance(result, WorkflowEngineResult)
    assert result.status == "draft_ready"
    assert result.draft is not None and result.draft["verdict"] == "verified_no_change"
    assert result.cost_usd == 0.0123
    assert result.cost_unknown is False
    assert result.step_count == len(WORKFLOW_NODE_NAMES)
    assert result.tool_call_count > 0
    assert result.error_message is None
    assert [step["node_name"] for step in emitter.steps] == list(WORKFLOW_NODE_NAMES)
    assert all(step["status"] == "completed" for step in emitter.steps)
    assert emitter.saved_states[-1] == {"excerpt_ids": [11]}
    checkpoint = emitter.saved_states[-2]
    assert checkpoint["step_seq"] == 4
    restored = RuntimeEmitterDouble()
    context = RuntimeContextDouble(restored)
    context.state = checkpoint
    searches = len(tools.search_calls)
    resumed = asyncio.run(engine.run(context))
    assert resumed.status == "draft_ready"
    assert len(tools.search_calls) == searches
    assert [step["step_seq"] for step in restored.steps] == [5]
    assert "redacted_text" not in json.dumps(emitter.saved_states, ensure_ascii=False)
    assert emitter.costs == [{"cost_usd": 0.0123, "cost_unknown": False}]
    # Ticket 05 manager sở hữu sự kiện `done` cuối cùng; adapter không phát trùng.
    assert "done" not in [event["event_type"] for event in emitter.events]
    assert emitter.events[-1]["event_type"] == "draft_ready"


def test_workflow_engine_maps_ticket05_cancel_flag_to_stopped() -> None:
    emitter = RuntimeEmitterDouble(cancelled=True)
    llm = FakeLLM()
    tools = FakeTools(fetch_results=_complete_fetch_results())
    engine = WorkflowEngine(
        tools=tools,
        llm=llm,
        budget=FakeBudget(),
        policy=FakePolicy(),
        draft_output_schema=DRAFT_SCHEMA,
    )

    result = asyncio.run(engine.run(RuntimeContextDouble(emitter, run_id=11)))

    assert result.status == "stopped"
    assert llm.calls == []
    assert result.step_count == 1
    assert result.tool_call_count == 0
    assert emitter.steps[0]["status"] == "skipped"
    assert "done" not in [event["event_type"] for event in emitter.events]
    assert emitter.events[-1]["event_type"] == "paused"


@dataclass(frozen=True)
class ToolOutcomeStub:
    tool: str
    ok: bool
    result: dict[str, Any]
    error_code: str | None = None
    detail: str | None = None


class ToolboxStub:
    def __init__(self) -> None:
        self.inspect_args: list[dict[str, Any]] = []
        self.corpus_args: list[dict[str, Any]] = []
        self.search_args: list[dict[str, Any]] = []
        self.fetch_args: list[dict[str, Any]] = []
        self.submit_args: list[dict[str, Any]] = []

    async def inspect_case_context(self, args: Mapping[str, Any]) -> ToolOutcomeStub:
        self.inspect_args.append(dict(args))
        return ToolOutcomeStub(
            tool="inspect_case_context",
            ok=True,
            result={"case": {"id": 7}, "approved_excerpts": [], "evidences": []},
        )

    async def corpus_lookup(self, args: Mapping[str, Any]) -> ToolOutcomeStub:
        self.corpus_args.append(dict(args))
        return ToolOutcomeStub(tool="corpus_lookup", ok=True, result={"document": {"doc_id": "168/2024/NĐ-CP"}})

    async def search_official(self, args: Mapping[str, Any]) -> ToolOutcomeStub:
        self.search_args.append(dict(args))
        return ToolOutcomeStub(
            tool="search_official",
            ok=False,
            result={"results": [], "degraded": True},
            error_code="search_limit_exceeded",
            detail="hết lượt",
        )

    async def fetch_official_doc(self, args: Mapping[str, Any]) -> ToolOutcomeStub:
        self.fetch_args.append(dict(args))
        return ToolOutcomeStub(
            tool="fetch_official_doc",
            ok=False,
            result={
                "url": args["url"],
                "status": "blocked",
                "facts": [{"target_doc_id": "168/2024/NĐ-CP"}],
                "wrapped_text": "KHÔNG_ĐƯỢC_LƯU_VÀO_STATE",
            },
            error_code=SOURCE_BLOCKED_WAF,
            detail="bị chặn",
        )

    async def submit_draft(self, args: Mapping[str, Any]) -> ToolOutcomeStub:
        self.submit_args.append(dict(args))
        return ToolOutcomeStub(tool="submit_draft", ok=True, result={"saved": True})


def test_toolbox_adapter_unwraps_outcomes_and_never_fetches_blocked_domains() -> None:
    toolbox = ToolboxStub()
    adapter = ToolboxWorkflowTools(toolbox)

    inspected = asyncio.run(adapter.inspect_case_context(case_id=7, run_id=1))
    assert inspected["case"]["id"] == 7
    assert toolbox.inspect_args == [{}]

    corpus = asyncio.run(adapter.corpus_lookup(doc_id="168/2024/NĐ-CP"))
    assert corpus["document"]["doc_id"] == "168/2024/NĐ-CP"
    assert toolbox.corpus_args == [{"doc_id": "168/2024/NĐ-CP"}]

    query = {"doc_number": "168/2024/NĐ-CP", "intent_topic": "hieu_luc"}
    search = asyncio.run(adapter.search_official(case_id=7, run_id=1, query=query))
    assert search["ok"] is False
    assert search["error_code"] == "search_limit_exceeded"
    assert toolbox.search_args == [query]

    blocked = asyncio.run(
        adapter.record_blocked_source(
            case_id=7,
            run_id=1,
            url="https://vbpl.vn/van-ban/chi-tiet/168-2024-ND-CP",
            code=SOURCE_BLOCKED_WAF,
        )
    )
    assert toolbox.fetch_args == []
    assert blocked["blocked_reason"] == SOURCE_BLOCKED_WAF
    assert blocked["evidence_kind"] == "blocked_or_unreadable"

    fetched = asyncio.run(
        adapter.fetch_official_doc(
            case_id=7,
            run_id=1,
            url="https://congbao.chinhphu.vn/van-ban/168-2024-nd-cp",
        )
    )
    assert fetched["error_code"] == SOURCE_BLOCKED_WAF
    assert fetched["facts"] == [{"target_doc_id": "168/2024/NĐ-CP"}]
    assert "wrapped_text" not in fetched

    recorded: list[dict[str, Any]] = []

    async def record_blocked(**kwargs: Any) -> dict[str, Any]:
        recorded.append(kwargs)
        return {"evidence_id": 41, "url": kwargs["url"], "facts_json": []}

    adapter_with_writer = ToolboxWorkflowTools(toolbox, record_blocked_source=record_blocked)
    persisted = asyncio.run(
        adapter_with_writer.record_blocked_source(
            case_id=7,
            run_id=1,
            url="https://vbpl.vn/van-ban/chi-tiet/khac",
            code=SOURCE_BLOCKED_WAF,
        )
    )
    assert persisted["evidence_id"] == 41
    assert recorded == [
        {
            "case_id": 7,
            "run_id": 1,
            "url": "https://vbpl.vn/van-ban/chi-tiet/khac",
            "code": SOURCE_BLOCKED_WAF,
        }
    ]
    assert len(toolbox.fetch_args) == 1


@dataclass(frozen=True)
class BudgetGrantStub:
    reservation_id: int


class BudgetDeniedStub(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class BudgetGuardStub:
    configured_model = "deepseek/deepseek-v4.1-flash"

    def __init__(self) -> None:
        self.deny = False
        self.reserve_calls: list[dict[str, Any]] = []
        self.dispatched: list[int] = []
        self.settled: list[tuple[int, float | None, bool]] = []

    def default_provider_routing(self) -> dict[str, Any]:
        return {"max_price": {"prompt": 0.1, "completion": 0.2}, "allow_fallbacks": True}

    async def reserve_call(self, **kwargs: Any) -> BudgetGrantStub:
        self.reserve_calls.append(kwargs)
        if self.deny:
            raise BudgetDeniedStub("ngan_sach_copilot_het")
        return BudgetGrantStub(reservation_id=42)

    async def mark_dispatched(self, reservation_id: int) -> None:
        self.dispatched.append(reservation_id)

    async def settle(
        self,
        reservation_id: int,
        *,
        actual_cost_usd: float | None = None,
        cost_unknown: bool = False,
    ) -> bool:
        self.settled.append((reservation_id, actual_cost_usd, cost_unknown))
        return True


def test_budget_guard_adapter_reserves_dispatches_and_settles_fail_closed() -> None:
    guard = BudgetGuardStub()
    adapter = BudgetGuardWorkflowBudget(guard)

    grant = asyncio.run(
        adapter.reserve_call(
            run_id=1,
            step_seq=5,
            attempt=1,
            max_tokens=WORKFLOW_MAX_TOKENS,
            payload_utf8_bytes=1024,
        )
    )

    assert grant == BudgetGrantStub(reservation_id=42)
    assert guard.dispatched == [42]
    call = guard.reserve_calls[0]
    assert call["owner_kind"] == "run_call"
    assert call["call_kind"] == "workflow"
    assert call["model"] == guard.configured_model
    assert call["provider"]["max_price"] == {"prompt": 0.1, "completion": 0.2}
    assert call["max_tokens"] == WORKFLOW_MAX_TOKENS
    assert call["payload_utf8_bytes"] == 1024
    assert call["run_id"] == 1
    assert call["step_seq"] == 5
    assert call["attempt"] == 1

    asyncio.run(adapter.settle_call(grant, cost_usd=None, cost_unknown=True))
    asyncio.run(adapter.settle_call(grant, cost_usd=0.0123, cost_unknown=False))
    assert guard.settled == [(42, None, True), (42, 0.0123, False)]

    guard.deny = True
    denied = asyncio.run(
        adapter.reserve_call(
            run_id=2,
            step_seq=5,
            attempt=1,
            max_tokens=WORKFLOW_MAX_TOKENS,
            payload_utf8_bytes=1024,
        )
    )
    assert denied is None
    assert guard.dispatched == [42]


class ToolLLMClientStub:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def complete_with_tools(self, messages: Sequence[Any], **kwargs: Any) -> LLMResult:
        self.calls.append({"messages": list(messages), **kwargs})
        return LLMResult(text="{}", cost_usd=0.0)


def test_openrouter_adapter_maps_messages_and_structured_output() -> None:
    client = ToolLLMClientStub()
    provider = object()
    adapter = OpenRouterWorkflowLLM(client, provider=provider, model="deepseek/deepseek-v4.1-flash")

    result = asyncio.run(
        adapter.complete_json(
            [{"role": "system", "content": "hệ thống"}, {"role": "user", "content": "nội dung"}],
            response_schema=DRAFT_SCHEMA,
            temperature=WORKFLOW_TEMPERATURE,
            reasoning_effort=WORKFLOW_REASONING_EFFORT,
            max_tokens=WORKFLOW_MAX_TOKENS,
        )
    )

    assert result.text == "{}"
    assert len(client.calls) == 1
    call = client.calls[0]
    assert [(message.role, message.content) for message in call["messages"]] == [
        ("system", "hệ thống"),
        ("user", "nội dung"),
    ]
    assert call["response_schema"] == DRAFT_SCHEMA
    assert call["model"] == "deepseek/deepseek-v4.1-flash"
    assert call["reasoning_effort"] == WORKFLOW_REASONING_EFFORT
    assert call["max_tokens"] == WORKFLOW_MAX_TOKENS
    assert call["provider"] is provider

    try:
        asyncio.run(
            adapter.complete_json(
                [{"role": "user", "content": "x"}],
                response_schema=DRAFT_SCHEMA,
                temperature=0.5,
                reasoning_effort=WORKFLOW_REASONING_EFFORT,
                max_tokens=WORKFLOW_MAX_TOKENS,
            )
        )
    except ValueError as exc:
        assert "temperature" in str(exc)
    else:
        raise AssertionError("temperature khác 0 phải bị từ chối")
