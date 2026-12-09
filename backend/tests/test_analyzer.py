"""Test tầng Analyzer (Cổng vào + Rewriter có điều kiện) và trích LegalAddress."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator

import pytest

from tests.fakes import FakeDecisionClient, FakeLLMClient
from traffic_law_chatbot.config import Settings, load_pipeline_config
from traffic_law_chatbot.pipeline.analyzer import (
    QuestionTooLongError,
    analyze_question,
    should_rewrite,
)
from traffic_law_chatbot.pipeline.legal_address import build_alias_map, extract_legal_addresses
from traffic_law_chatbot.providers.ports import GateResult, Usage

LEGAL_QUESTION = "Mức phạt lỗi không đội mũ bảo hiểm?"
ALIAS_ROWS = [
    ("160/2024/NĐ-CP", "160/2024/NĐ-CP"),
    ("nghị định 160/2024", "160/2024/NĐ-CP"),
    ("100/2019/NĐ-CP", "100/2019/NĐ-CP"),
    ("82/2024/TT-BCA", "82/2024/TT-BCA"),
    ("168/2024/NĐ-CP", "168/2024/NĐ-CP"),
    ("nd 168", "168/2024/NĐ-CP"),
]


def _settings() -> Settings:
    return Settings(openrouter_api_key="test-key")


def _clock(values: list[float]) -> object:
    iterator: Iterator[float] = iter(values)

    def tick() -> float:
        try:
            return next(iterator)
        except StopIteration:
            return values[-1]

    return tick


def _run(question: str, **kwargs: object):
    params: dict[str, object] = {
        "history": (),
        "alias_map": build_alias_map(ALIAS_ROWS),
        "decision_client": FakeDecisionClient(),
        "llm_client": FakeLLMClient(),
        "pipeline": load_pipeline_config(),
        "settings": _settings(),
    }
    params.update(kwargs)
    return asyncio.run(analyze_question(question, **params))


def test_single_clause_question_skips_rewriter() -> None:
    llm = FakeLLMClient()
    output = _run(LEGAL_QUESTION, llm_client=llm)
    assert output.intent == "phap_luat"
    assert output.queries == (LEGAL_QUESTION,)
    assert llm.calls == []


def test_history_triggers_rewriter_with_bounded_timeout() -> None:
    llm = FakeLLMClient(text='{"queries": ["mức phạt không đội mũ bảo hiểm", "chở người không đội mũ"]}')
    output = _run(
        "Còn nếu chở người không đội mũ bảo hiểm thì bị phạt thế nào?",
        history=(("Mức phạt không đội mũ bảo hiểm?", "Phạt 400.000 đến 600.000 đồng [1]."),),
        llm_client=llm,
        clock=_clock([0.0, 1.0]),
    )
    assert output.queries == ("mức phạt không đội mũ bảo hiểm", "chở người không đội mũ")
    assert llm.kwargs_log[0]["max_tokens"] == 400
    assert llm.kwargs_log[0]["reasoning_effort"] == "none"
    assert llm.kwargs_log[0]["timeout_seconds"] == pytest.approx(2.0)
    assert output.fallback_used is False


def test_rewriter_timeout_falls_back_to_question() -> None:
    llm = FakeLLMClient(error=TimeoutError())
    output = _run(
        "Còn nếu chở người không đội mũ bảo hiểm thì bị phạt thế nào?",
        history=(("Mức phạt không đội mũ bảo hiểm?", "Phạt 400.000 đồng [1]."),),
        llm_client=llm,
        clock=_clock([0.0, 1.0]),
    )
    assert output.queries == ("Còn nếu chở người không đội mũ bảo hiểm thì bị phạt thế nào?",)
    assert output.cost_unknown is True


def test_rewriter_invalid_json_falls_back_to_question() -> None:
    llm = FakeLLMClient(text="không phải json")
    output = _run(
        "Còn nếu chở người không đội mũ bảo hiểm thì bị phạt thế nào?",
        history=(("Mức phạt không đội mũ bảo hiểm?", "Phạt 400.000 đồng [1]."),),
        llm_client=llm,
        clock=_clock([0.0, 1.0]),
    )
    assert output.queries == ("Còn nếu chở người không đội mũ bảo hiểm thì bị phạt thế nào?",)


def test_non_legal_intent_skips_rewriter_and_addresses() -> None:
    llm = FakeLLMClient()
    output = _run("xin chào bạn", llm_client=llm)
    assert output.intent == "xa_giao"
    assert output.addresses == ()
    assert llm.calls == []


def test_usage_and_cost_are_aggregated() -> None:
    class GateStub:
        def __init__(self) -> None:
            self.calls = 0

        async def classify_gate(self, question: str) -> GateResult:
            self.calls += 1
            return GateResult(
                intent="phap_luat",
                usage=Usage(prompt_tokens=10, completion_tokens=2),
                cost_usd=0.1,
            )

        async def rerank(self, question, candidates):  # pragma: no cover - không dùng
            raise NotImplementedError

    gate = GateStub()
    llm = FakeLLMClient(text='{"queries": ["một truy vấn"]}')
    output = _run(
        "Còn nếu chở người không đội mũ bảo hiểm thì bị phạt thế nào?",
        history=(("Mức phạt không đội mũ bảo hiểm?", "Phạt 400.000 đồng [1]."),),
        decision_client=gate,
        llm_client=llm,
        clock=_clock([0.0, 1.0]),
    )
    assert output.usage.prompt_tokens > 10
    assert output.usage.completion_tokens >= 2
    assert output.cost_usd == pytest.approx(0.1)


def test_rewriter_timeout_falls_back_to_original_question() -> None:
    llm = FakeLLMClient(delay_seconds=1.0)
    output = _run(
        LEGAL_QUESTION,
        history=(("Mức phạt không đội mũ bảo hiểm?", "Phạt 400.000 đồng [1]."),),
        decision_client=FakeDecisionClient(delay_seconds=0.2),
        llm_client=llm,
        timeout_seconds=0.5,
    )

    assert output.queries == (LEGAL_QUESTION,)
    assert output.intent == "phap_luat"
    assert llm.calls  # đã thử Rewriter nhưng quá hạn thì fallback, không lỗi lượt
    assert output.cost_unknown is True


def test_question_over_limit_raises_before_any_model_call() -> None:
    class FailIfCalled:
        calls = 0

        async def classify_gate(self, question: str) -> GateResult:
            self.calls += 1
            raise AssertionError("không được gọi model")

        async def rerank(self, question, candidates):  # pragma: no cover - không dùng
            raise AssertionError

    decision = FailIfCalled()
    llm = FakeLLMClient()
    with pytest.raises(QuestionTooLongError):
        _run("x" * 501, decision_client=decision, llm_client=llm)
    assert decision.calls == 0
    assert llm.calls == []


def test_extract_legal_addresses_matches_core_numbers_and_normalises() -> None:
    alias_map = build_alias_map(ALIAS_ROWS)
    addresses = extract_legal_addresses("Theo Nghị định 160/2024 thì Điều6 Khoản 2a Điểm đ xử phạt thế nào?", alias_map)
    assert len(addresses) == 1
    address = addresses[0]
    assert address.resolved_doc_ids == ("160/2024/NĐ-CP",)
    assert address.dieu == "Điều6"
    assert address.khoan == "Khoản2a"
    assert address.diem == "Điểmđ"
    assert address.dieu_display == "Điều 6"
    assert address.khoan_display == "Khoản 2a"
    assert address.diem_display == "Điểm đ"


def test_extract_legal_addresses_matches_82_2024_without_article() -> None:
    addresses = extract_legal_addresses("Thông tư 82/2024 quy định gì?", build_alias_map(ALIAS_ROWS))
    assert len(addresses) == 1
    assert addresses[0].resolved_doc_ids == ("82/2024/TT-BCA",)
    assert addresses[0].dieu is None


def test_extract_legal_addresses_separates_two_documents() -> None:
    addresses = extract_legal_addresses(
        "So sánh Điều 6 Nghị định 168/2024 với Điều 5 Nghị định 160/2024", build_alias_map(ALIAS_ROWS)
    )
    resolved = {address.resolved_doc_ids for address in addresses}
    assert ("168/2024/NĐ-CP",) in resolved
    assert ("160/2024/NĐ-CP",) in resolved


def test_analyzer_attaches_legal_address_from_question() -> None:
    output = _run(
        "Điều 6 Nghị định 160/2024 xử phạt hành vi gì?",
    )
    assert output.intent == "phap_luat"
    assert output.addresses[0].resolved_doc_ids == ("160/2024/NĐ-CP",)


def test_should_rewrite_rules() -> None:
    assert should_rewrite("một câu hỏi đơn giản?", ()) is False
    assert should_rewrite("vượt đèn đỏ? không gương chiếu hậu?", ()) is True
    assert should_rewrite("vừa vượt đèn đỏ vừa không gương chiếu hậu", ()) is True
    assert should_rewrite("bị phạt thế nào? đồng thời có bị tước giấy phép không?", ()) is True
    assert should_rewrite("ngắn?", (("hỏi trước", "đáp trước"),)) is True
    assert should_rewrite("x" * 170 + " và bị phạt bao nhiêu?", ()) is True
