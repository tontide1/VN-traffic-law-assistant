"""PrivacyGuard, CopilotBudgetGuard và OpenRouter Tool Client (Ticket 03, AC04 & AC07)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import psycopg
import pytest
import respx
from psycopg_pool import AsyncConnectionPool

from tests.support import FakeClock, run_with_pool, wait_until_lock_waits
from traffic_law_chatbot.config import Settings, load_pipeline_config
from traffic_law_chatbot.copilot.budget import (
    BudgetGrant,
    CopilotBudgetExceeded,
    CopilotBudgetGuard,
    CopilotCostBoundUnavailable,
    CopilotMaxTokensExceeded,
    CopilotPayloadTooLarge,
    amount_for_bound,
    payload_utf8_bytes,
)
from traffic_law_chatbot.copilot.privacy import (
    ApprovedExcerpt,
    PostgresPrivacyStore,
    PrivacyGuard,
    PrivacyViolation,
    assert_text_clean,
    detect_unapproved_question,
    scan_text,
    scrub_mapping,
    scrub_text,
)
from traffic_law_chatbot.providers.openrouter import OpenRouterLLMClient, ProviderError
from traffic_law_chatbot.providers.ports import (
    Message,
    ProviderMaxPrice,
    ProviderRouting,
    ToolCall,
)

CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"
TZ = ZoneInfo("Asia/Ho_Chi_Minh")
COPILOT_MODEL = "deepseek/deepseek-v4.1-flash-1214"
SMALL_PAYLOAD: dict[str, object] = {
    "model": COPILOT_MODEL,
    "messages": [{"role": "user", "content": "Mã lý do: het_hieu_luc"}],
}
BOUND_PROVIDER = ProviderRouting(
    max_price=ProviderMaxPrice(prompt=0.08, completion=0.40),
    allow_fallbacks=True,
)


def _settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "openrouter_api_key": "test-key",
        "openrouter_base_url": "https://openrouter.ai/api",
        "copilot_model": COPILOT_MODEL,
        "copilot_monthly_budget_usd": 2.00,
    }
    base.update(overrides)
    return Settings(_env_file=None, **base)


def _guard(pool: object, clock: FakeClock) -> CopilotBudgetGuard:
    return CopilotBudgetGuard(
        pool,  # type: ignore[arg-type]
        pipeline_config=load_pipeline_config(),
        settings=_settings(),
        clock=clock,
    )


@pytest.fixture
def copilot_budget_db(test_database_url: str) -> Iterator[str]:
    with psycopg.connect(test_database_url) as conn:
        conn.execute("DELETE FROM copilot_budget_reservations")
        conn.execute("DELETE FROM copilot_budget_months")
    try:
        yield test_database_url
    finally:
        with psycopg.connect(test_database_url) as conn:
            conn.execute("DELETE FROM copilot_budget_reservations")
            conn.execute("DELETE FROM copilot_budget_months")


def _month_row(database_url: str, month: str) -> tuple[Decimal, Decimal] | None:
    with psycopg.connect(database_url) as conn:
        row = conn.execute(
            "SELECT spent_usd, reserved_usd FROM copilot_budget_months WHERE month = %s", (month,)
        ).fetchone()
    return (row[0], row[1]) if row else None


def _reservation_rows(database_url: str) -> list[tuple[str, str, Decimal, Decimal | None]]:
    with psycopg.connect(database_url) as conn:
        rows = conn.execute(
            """
            SELECT month, call_state, amount_usd, actual_usd
            FROM copilot_budget_reservations
            ORDER BY id
            """
        ).fetchall()
    return [(str(month), str(state), amount, actual) for month, state, amount, actual in rows]


def _seed_month(database_url: str, month: str, *, spent: Decimal, reserved: Decimal = Decimal("0")) -> None:
    with psycopg.connect(database_url) as conn:
        conn.execute(
            """
            INSERT INTO copilot_budget_months (month, spent_usd, reserved_usd)
            VALUES (%s, %s, %s)
            ON CONFLICT (month) DO UPDATE SET spent_usd = EXCLUDED.spent_usd, reserved_usd = EXCLUDED.reserved_usd
            """,
            (month, spent, reserved),
        )


def test_copilot_config_defaults_and_settings_env(monkeypatch: pytest.MonkeyPatch) -> None:
    config = load_pipeline_config()
    assert config.copilot.max_payload_utf8_bytes == 32768
    assert config.copilot.template_overhead_tokens == 1024
    assert config.copilot.max_tokens_agent == 2000
    assert config.copilot.max_tokens_workflow == 2500
    assert config.copilot.max_tokens_companion == 800
    assert config.copilot.max_steps == 8
    assert config.copilot.max_tool_calls_per_turn == 3
    assert config.copilot.max_total_tool_calls_per_run == 12
    assert config.copilot.run_deadline_seconds == 120.0
    assert config.copilot.provider_max_price_prompt == 0.08
    assert config.copilot.provider_max_price_completion == 0.40
    assert config.copilot.allow_fallbacks is True

    monkeypatch.setenv("COPILOT_MODEL", COPILOT_MODEL)
    monkeypatch.setenv("COPILOT_MONTHLY_BUDGET_USD", "1.50")
    monkeypatch.setenv("TAVILY_API_KEY", "tavily-secret-value")
    monkeypatch.setenv("EXA_API_KEY", "exa-secret-value")
    settings = Settings(_env_file=None)
    assert settings.copilot_model == COPILOT_MODEL
    assert settings.copilot_monthly_budget_usd == 1.50
    assert settings.copilot_evidence_dir.name == "copilot-evidence"
    assert settings.tavily_api_key.get_secret_value() == "tavily-secret-value"
    assert settings.exa_api_key.get_secret_value() == "exa-secret-value"
    assert "tavily-secret-value" not in repr(settings)
    assert "exa-secret-value" not in str(settings)


# --------------------------------------------------------------------------- #
# PrivacyGuard
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Liên hệ a.b+1@example.com để biết thêm", ("email_detected",)),
        ("024 3822 1234", ("phone_detected",)),
        ("+84 24 3822 1234", ("phone_detected",)),
        ("Số điện thoại 0912345678 hoặc +84 912 345 678", ("phone_detected",)),
        ("Gửi kèm Bearer abcdefghijklmnop", ("token_detected",)),
        ("Dùng sk-or-v1-abcdefghijklmnop", ("token_detected",)),
        ("Nghị định 168/2024/NĐ-CP, Điều 6 khoản 5, ngày 01/01/2025", ()),
    ],
)
def test_scan_text_detects_pii_and_accepts_legal_citation(text: str, expected: tuple[str, ...]) -> None:
    assert scan_text(text) == expected


def test_assert_text_clean_reaches_specific_guard() -> None:
    with pytest.raises(PrivacyViolation) as excinfo:
        assert_text_clean("Gọi 0912345678 nhé", field="message")
    assert excinfo.value.code == "phone_detected"
    assert excinfo.value.field == "message"


def test_detect_unapproved_question_requires_approval() -> None:
    question = "Không đội mũ bảo hiểm bị phạt bao nhiêu tiền?"
    message = "Giải thích giúp: Không đội mũ bảo hiểm bị phạt bao nhiêu tiền?"
    assert detect_unapproved_question(message, [question]) is True
    assert detect_unapproved_question(message, [question], [question]) is False
    assert detect_unapproved_question("Mở hồ sơ #12", [question]) is False


class FakePrivacyStore:
    def __init__(self) -> None:
        self.excerpts: dict[int, ApprovedExcerpt] = {}
        self.questions: dict[int, str] = {}
        self.calls: list[tuple[int, tuple[int, ...] | None]] = []

    async def active_excerpts(
        self, case_id: int, excerpt_ids: list[int] | None = None
    ) -> list[ApprovedExcerpt]:
        ids = tuple(excerpt_ids) if excerpt_ids is not None else None
        self.calls.append((case_id, ids))
        return [
            excerpt
            for excerpt in self.excerpts.values()
            if excerpt.case_id == case_id
            and excerpt.revoked_at is None
            and (ids is None or excerpt.id in ids)
        ]

    async def linked_questions(self, case_id: int | None, feedback_ref: tuple[str, int] | None) -> list[str]:
        return []

    async def trace_question(self, trace_id: int) -> str | None:
        return self.questions.get(trace_id)


def test_privacy_guard_requeries_store_every_call_and_drops_revoked_excerpt() -> None:
    store = FakePrivacyStore()
    store.excerpts[7] = ApprovedExcerpt(
        id=7,
        case_id=1,
        source_field="feedback_content",
        redacted_text="Người phản ánh cho rằng trích dẫn đã hết hiệu lực.",
    )
    store.excerpts[8] = ApprovedExcerpt(
        id=8,
        case_id=2,
        source_field="feedback_content",
        redacted_text="Trích đoạn của hồ sơ khác.",
    )
    guard = PrivacyGuard(store)

    async def scenario() -> tuple[dict[str, object], dict[str, object]]:
        first = await guard.build_llm_public_payload(
            case_id=1,
            excerpt_ids=[7, 8],
            base_context={"active_tab": "cases", "case_id": 1, "reason": "het_hieu_luc"},
        )
        store.excerpts[7] = replace(store.excerpts[7], revoked_at=datetime(2026, 12, 15, tzinfo=UTC))
        # Mô phỏng resume từ checkpoint cũ: vẫn truyền excerpt_id 7 nhưng DB đã thu hồi.
        second = await guard.build_llm_public_payload(
            case_id=1,
            excerpt_ids=[7, 8],
            base_context={"active_tab": "cases", "case_id": 1, "reason": "het_hieu_luc"},
        )
        return first, second

    first, second = asyncio.run(scenario())
    assert first == {
        "context": {"active_tab": "cases", "case_id": 1, "reason": "het_hieu_luc"},
        "excerpts": [
            {
                "excerpt_id": 7,
                "source_field": "feedback_content",
                "redacted_text": "Người phản ánh cho rằng trích dẫn đã hết hiệu lực.",
            }
        ],
    }
    assert second["excerpts"] == []
    assert [entry[1] for entry in store.calls] == [(7, 8), (7, 8)]


def test_privacy_guard_filters_revoked_even_if_store_is_stale() -> None:
    class StaleStore(FakePrivacyStore):
        async def active_excerpts(
            self, case_id: int, excerpt_ids: list[int] | None = None
        ) -> list[ApprovedExcerpt]:
            return [
                ApprovedExcerpt(
                    id=9,
                    case_id=case_id,
                    source_field="feedback_content",
                    redacted_text="Trích đoạn đã thu hồi.",
                    revoked_at=datetime(2026, 12, 15, tzinfo=UTC),
                )
            ]

    guard = PrivacyGuard(StaleStore())

    async def scenario() -> dict[str, object]:
        return await guard.build_llm_public_payload(case_id=1, excerpt_ids=[9])

    assert asyncio.run(scenario())["excerpts"] == []


def test_privacy_guard_blocks_forbidden_context_and_pii_in_public_payload() -> None:
    guard = PrivacyGuard(FakePrivacyStore())

    async def scenario() -> tuple[PrivacyViolation, PrivacyViolation]:
        with pytest.raises(PrivacyViolation) as forbidden:
            await guard.build_llm_public_payload(case_id=1, base_context={"question": "câu hỏi thô"})
        with pytest.raises(PrivacyViolation) as pii:
            await guard.build_llm_public_payload(case_id=1, base_context={"reason": "0912345678"})
        return forbidden.value, pii.value

    forbidden, pii = asyncio.run(scenario())
    assert forbidden.code == "forbidden_context_field"
    assert forbidden.field == "question"
    assert pii.code == "phone_detected"
    assert pii.field == "reason"


def test_privacy_guard_blocks_companion_message_pii_and_unapproved_trace_question() -> None:
    store = FakePrivacyStore()
    question = "Không đội mũ bảo hiểm bị phạt bao nhiêu tiền?"
    store.questions[5] = question
    guard = PrivacyGuard(store)

    async def scenario() -> list[PrivacyViolation]:
        violations: list[PrivacyViolation] = []
        cases: list[tuple[str, dict[str, Any]]] = [
            ("Giải thích: " + question, {"trace_id": 5}),
            ("Liên hệ a@b.com để xem xét", {}),
            ("Gọi 0912345678 nhé", {}),
            ("Gửi Bearer abcdefghijklmnop", {}),
        ]
        for message, extra in cases:
            with pytest.raises(PrivacyViolation) as excinfo:
                await guard.assert_companion_message_allowed(message, **extra)
            violations.append(excinfo.value)
        await guard.assert_companion_message_allowed("Mở hồ sơ #12", trace_id=5)
        return violations

    codes = [violation.code for violation in asyncio.run(scenario())]
    assert codes == ["unapproved_trace_question", "email_detected", "phone_detected", "token_detected"]


def test_privacy_guard_allows_trace_question_when_covered_by_approved_excerpt() -> None:
    store = FakePrivacyStore()
    question = "Không đội mũ bảo hiểm bị phạt bao nhiêu tiền?"
    store.questions[5] = question
    store.excerpts[1] = ApprovedExcerpt(
        id=1,
        case_id=1,
        source_field="feedback_content",
        redacted_text=question,
    )
    guard = PrivacyGuard(store)

    asyncio.run(
        guard.assert_companion_message_allowed("Tóm tắt: " + question, case_id=1, trace_id=5)
    )


def test_privacy_guard_validates_summary_json_before_logging() -> None:
    store = FakePrivacyStore()
    question = "Không đội mũ bảo hiểm bị phạt bao nhiêu tiền?"
    guard = PrivacyGuard(store)

    async def scenario() -> None:
        await guard.validate_summary_json({"step": "tra_cuu", "count": 2, "notes": ["ổn định"]})
        with pytest.raises(PrivacyViolation) as email:
            await guard.validate_summary_json({"step": "tra_cuu", "detail": "a@b.com"})
        assert email.value.code == "email_detected"
        with pytest.raises(PrivacyViolation) as question_error:
            await guard.validate_summary_json(
                {"step": "tra_cuu", "notes": [{"text": question}]},
                unapproved_questions=[question],
            )
        assert question_error.value.code == "unapproved_trace_question"
        with pytest.raises(PrivacyViolation) as forbidden:
            await guard.validate_summary_json({"question": "nội dung thô"})
        assert forbidden.value.code == "forbidden_context_field"

    asyncio.run(scenario())


@pytest.fixture
def copilot_privacy_db(test_database_url: str) -> Iterator[str]:
    with psycopg.connect(test_database_url) as conn:
        conn.execute("DELETE FROM copilot_approved_excerpts")
        conn.execute("DELETE FROM copilot_cases")
        conn.execute("DELETE FROM accounts WHERE email = 't03-privacy@test.local'")
    try:
        yield test_database_url
    finally:
        with psycopg.connect(test_database_url) as conn:
            conn.execute("DELETE FROM copilot_approved_excerpts")
            conn.execute("DELETE FROM copilot_cases")
            conn.execute("DELETE FROM accounts WHERE email = 't03-privacy@test.local'")


def test_privacy_guard_rechecks_revoked_at_in_postgres_before_each_llm_call(copilot_privacy_db: str) -> None:
    question = "Không đội mũ bảo hiểm bị phạt bao nhiêu tiền?"
    with psycopg.connect(copilot_privacy_db) as conn:
        account_id = conn.execute(
            "INSERT INTO accounts (email, password_hash) VALUES ('t03-privacy@test.local', 'x') RETURNING id"
        ).fetchone()[0]
        case_id = conn.execute(
            """
            INSERT INTO copilot_cases (source_kind, feedback_kind, feedback_id)
            VALUES ('feedback', 'citation', 9999)
            RETURNING id
            """
        ).fetchone()[0]
        excerpt_id = conn.execute(
            """
            INSERT INTO copilot_approved_excerpts (case_id, source_field, redacted_text, approved_by_account_id)
            VALUES (%s, 'feedback_content', %s, %s)
            RETURNING id
            """,
            (case_id, "Người phản ánh cho rằng trích dẫn đã hết hiệu lực.", account_id),
        ).fetchone()[0]
        trace_id = conn.execute(
            "INSERT INTO traces (question, status) VALUES (%s, 'error') RETURNING id", (question,)
        ).fetchone()[0]

        feedback_id = conn.execute(
            "INSERT INTO feedback (trace_id, rating) VALUES (%s, -1) RETURNING id", (trace_id,)
        ).fetchone()[0]
        conn.execute("UPDATE copilot_cases SET feedback_kind='rating', feedback_id=%s WHERE id=%s",
                     (feedback_id, case_id))

    async def scenario(pool: AsyncConnectionPool) -> tuple[dict[str, object], dict[str, object], PrivacyViolation]:
        guard = PrivacyGuard(PostgresPrivacyStore(pool))
        first = await guard.build_llm_public_payload(case_id=int(case_id), excerpt_ids=[int(excerpt_id)])
        async with pool.connection() as conn:
            await conn.execute(
                "UPDATE copilot_approved_excerpts SET revoked_at = now() WHERE id = %s", (int(excerpt_id),)
            )
        second = await guard.build_llm_public_payload(case_id=int(case_id), excerpt_ids=[int(excerpt_id)])
        with pytest.raises(PrivacyViolation) as violation:
            await guard.assert_companion_message_allowed("Giải thích: " + question, trace_id=int(trace_id))
        for reference in ({"case_id": case_id}, {"feedback_ref": ("rating", feedback_id)},
                          {"case_id": case_id, "trace_id": trace_id + 1}):
            with pytest.raises(PrivacyViolation, match="unapproved_trace_question"):
                await guard.assert_companion_message_allowed(question, **reference)
        return first, second, violation.value

    first, second, violation = run_with_pool(copilot_privacy_db, scenario)
    assert first["excerpts"] == [
        {
            "excerpt_id": int(excerpt_id),
            "source_field": "feedback_content",
            "redacted_text": "Người phản ánh cho rằng trích dẫn đã hết hiệu lực.",
        }
    ]
    assert second["excerpts"] == []
    assert violation.code == "unapproved_trace_question"


# --------------------------------------------------------------------------- #
# CopilotBudgetGuard — pure fail-closed logic
# --------------------------------------------------------------------------- #


def test_cost_bound_uses_explicit_max_price_utf8_bytes_ceiling_and_rounds_up() -> None:
    guard = _guard(object(), FakeClock())
    payload = SMALL_PAYLOAD
    bound = guard.cost_bound(
        model=COPILOT_MODEL,
        payload=payload,
        max_tokens=2000,
        call_kind="agent",
        provider=BOUND_PROVIDER,
    )
    payload_bytes = len(httpx.Request("POST", CHAT_URL, json=payload).content)
    prompt_upper = payload_bytes + load_pipeline_config().copilot.template_overhead_tokens
    raw = (Decimal(prompt_upper) * Decimal("0.08") + Decimal(2000) * Decimal("0.40")) / Decimal(1_000_000)
    expected = raw.quantize(Decimal("0.000001"), rounding=ROUND_CEILING)
    assert bound.prompt_tokens_upper == prompt_upper
    assert bound.max_completion_tokens == 2000
    assert bound.prompt_price_per_mtok == Decimal("0.08")
    assert bound.completion_price_per_mtok == Decimal("0.40")
    assert bound.amount_usd == expected
    assert payload_utf8_bytes(payload) == payload_bytes
    assert amount_for_bound(
        prompt_tokens_upper=1,
        max_tokens=1,
        prompt_price_per_mtok=Decimal("0.1"),
        completion_price_per_mtok=Decimal("0.1"),
    ) == Decimal("0.000001")


def test_cost_bound_rejects_missing_max_price_or_unverified_model_before_http() -> None:
    guard = _guard(object(), FakeClock())

    with pytest.raises(CopilotCostBoundUnavailable) as missing:
        guard.cost_bound(
            model=COPILOT_MODEL,
            payload=SMALL_PAYLOAD,
            max_tokens=2000,
            call_kind="agent",
            provider=ProviderRouting(max_price=None, allow_fallbacks=True),
        )
    assert missing.value.reason == "khong_xac_dinh_duoc_can_tren_chi_phi"

    with pytest.raises(CopilotCostBoundUnavailable):
        guard.cost_bound(
            model="deepseek/deepseek-v4.1-flash",
            payload=SMALL_PAYLOAD,
            max_tokens=2000,
            call_kind="agent",
            provider=BOUND_PROVIDER,
        )

    with pytest.raises(CopilotCostBoundUnavailable):
        guard.cost_bound(
            model=COPILOT_MODEL,
            payload=SMALL_PAYLOAD,
            max_tokens=2000,
            call_kind="agent",
            provider=ProviderRouting(
                max_price=ProviderMaxPrice(prompt=0.08, completion=0.0), allow_fallbacks=True
            ),
        )


@pytest.mark.parametrize(
    ("call_kind", "max_tokens"),
    [("agent", 2001), ("workflow", 2501), ("companion", 801), ("agent", 0)],
)
def test_cost_bound_rejects_max_tokens_above_kind_ceiling(call_kind: str, max_tokens: int) -> None:
    guard = _guard(object(), FakeClock())
    with pytest.raises(CopilotMaxTokensExceeded) as excinfo:
        guard.cost_bound(
            model=COPILOT_MODEL,
            payload=SMALL_PAYLOAD,
            max_tokens=max_tokens,
            call_kind=call_kind,  # type: ignore[arg-type]
            provider=BOUND_PROVIDER,
        )
    assert excinfo.value.reason == "max_tokens_vuot_tran"


def test_cost_bound_rejects_payload_over_utf8_byte_ceiling() -> None:
    guard = _guard(object(), FakeClock())
    limit = load_pipeline_config().copilot.max_payload_utf8_bytes
    oversized = {"messages": [{"role": "user", "content": "ạ" * limit}]}
    with pytest.raises(CopilotPayloadTooLarge) as excinfo:
        guard.cost_bound(
            model=COPILOT_MODEL,
            payload=oversized,
            max_tokens=800,
            call_kind="companion",
            provider=BOUND_PROVIDER,
        )
    assert excinfo.value.reason == "payload_vuot_tran_utf8"
    assert excinfo.value.actual_bytes > limit


def test_cost_bound_accepts_explicit_payload_utf8_bytes_for_adapter_wiring() -> None:
    guard = _guard(object(), FakeClock())
    bound = guard.cost_bound(
        model=COPILOT_MODEL,
        payload_utf8_bytes=512,
        max_tokens=800,
        call_kind="companion",
        provider=guard.default_provider_routing(),
    )
    assert bound.prompt_tokens_upper == 512 + load_pipeline_config().copilot.template_overhead_tokens
    assert bound.prompt_price_per_mtok == Decimal("0.08")
    assert guard.configured_model == COPILOT_MODEL
    limit = load_pipeline_config().copilot.max_payload_utf8_bytes
    with pytest.raises(CopilotPayloadTooLarge):
        guard.cost_bound(
            model=COPILOT_MODEL,
            payload_utf8_bytes=limit + 1,
            max_tokens=800,
            call_kind="companion",
            provider=BOUND_PROVIDER,
        )
    with pytest.raises(ValueError):
        guard.cost_bound(
            model=COPILOT_MODEL,
            max_tokens=800,
            call_kind="companion",
            provider=BOUND_PROVIDER,
        )


def test_guard_constructor_rejects_budget_above_contract_ceiling() -> None:
    with pytest.raises(ValueError, match="vượt trần hợp đồng"):
        CopilotBudgetGuard(
            object(),  # type: ignore[arg-type]
            pipeline_config=load_pipeline_config(),
            settings=_settings().model_copy(update={"copilot_monthly_budget_usd": 2.01}),
            clock=FakeClock(),
        )
    # Settings cũng chặn ngay khi nạp env vượt trần.
    with pytest.raises(ValueError):
        _settings(copilot_monthly_budget_usd=2.01)


# --------------------------------------------------------------------------- #
# OpenRouter Tool Client (respx, no network)
# --------------------------------------------------------------------------- #


def _tool_response(usage_cost: float | None = 0.000321, content: str | None = None) -> dict[str, Any]:
    usage: dict[str, Any] = {"prompt_tokens": 120, "completion_tokens": 30}
    if usage_cost is not None:
        usage["cost"] = usage_cost
    message: dict[str, Any] = {
        "role": "assistant",
        "content": content,
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "corpus_lookup", "arguments": '{"doc_number": "168/2024/NĐ-CP"}'},
            },
            {
                "id": "call_2",
                "type": "function",
                "function": {"name": "search_official", "arguments": {"intent_topic": "hieu_luc"}},
            },
        ],
    }
    return {
        "choices": [{"message": message, "finish_reason": "tool_calls"}],
        "usage": usage,
    }


def test_complete_with_tools_sends_provider_max_price_and_parses_tool_calls() -> None:
    client = OpenRouterLLMClient(httpx.AsyncClient(), _settings())
    tools = [
        {
            "type": "function",
            "function": {
                "name": "corpus_lookup",
                "description": "Tra cứu văn bản nội bộ",
                "strict": True,
                "parameters": {"type": "object", "properties": {"doc_number": {"type": "string"}}},
            },
        }
    ]
    messages = [
        Message(role="system", content="Chỉ dẫn"),
        Message(role="user", content="Mã lý do: het_hieu_luc"),
        Message(
            role="assistant",
            content="",
            tool_calls=(ToolCall(id="call_0", name="corpus_lookup", arguments={"doc_number": "100/2019/NĐ-CP"}),),
        ),
        Message(role="tool", content='{"loaded": true}', tool_call_id="call_0", name="corpus_lookup"),
    ]
    with respx.mock(assert_all_called=True) as router:
        route = router.post(CHAT_URL).mock(
            return_value=httpx.Response(200, json=_tool_response())
        )
        result = asyncio.run(
            client.complete_with_tools(
                messages,
                tools=tools,
                tool_choice="auto",
                model=COPILOT_MODEL,
                reasoning_effort="low",
                max_tokens=2000,
                provider=BOUND_PROVIDER,
            )
        )
    body = json.loads(route.calls[0].request.content)
    assert body["provider"] == {
        "sort": "price",
        "max_price": {"prompt": 0.08, "completion": 0.40},
        "allow_fallbacks": True,
    }
    assert body["temperature"] == 0
    assert body["reasoning"] == {"effort": "low"}
    assert body["max_tokens"] == 2000
    assert body["tool_choice"] == "auto"
    assert body["tools"][0]["function"]["name"] == "corpus_lookup"
    assert "strict" not in body["tools"][0]["function"]
    assert body["messages"][2]["tool_calls"][0]["function"]["arguments"] == '{"doc_number": "100/2019/NĐ-CP"}'
    assert body["messages"][3]["tool_call_id"] == "call_0"
    assert body["messages"][3]["name"] == "corpus_lookup"

    assert [(call.id, call.name, call.arguments) for call in result.tool_calls] == [
        ("call_1", "corpus_lookup", {"doc_number": "168/2024/NĐ-CP"}),
        ("call_2", "search_official", {"intent_topic": "hieu_luc"}),
    ]
    assert result.usage.prompt_tokens == 120
    assert result.usage.completion_tokens == 30
    assert result.cost_usd == pytest.approx(0.000321)
    assert result.cost_unknown is False
    assert result.finish_reason == "tool_calls"


def test_complete_with_tools_rejects_missing_provider_max_price_before_http() -> None:
    client = OpenRouterLLMClient(httpx.AsyncClient(), _settings())
    with respx.mock(assert_all_called=False) as router:
        route = router.post(CHAT_URL).mock(return_value=httpx.Response(200, json=_tool_response()))
        with pytest.raises(ProviderError) as excinfo:
            asyncio.run(
                client.complete_with_tools(
                    [Message(role="user", content="Mã lý do: het_hieu_luc")],
                    tools=None,
                    provider=None,
                )
            )
    assert excinfo.value.reason == "thieu_provider_max_price"
    assert not route.called


def test_complete_with_tools_structured_output_omits_strict_and_parses_content() -> None:
    client = OpenRouterLLMClient(httpx.AsyncClient(), _settings())
    response = {
        "choices": [
            {"message": {"role": "assistant", "content": '{"verdict": "unverified"}', "tool_calls": []},
             "finish_reason": "stop"}
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.00001},
    }
    with respx.mock(assert_all_called=True) as router:
        route = router.post(CHAT_URL).mock(return_value=httpx.Response(200, json=response))
        result = asyncio.run(
            client.complete_with_tools(
                [Message(role="user", content="Tổng hợp nháp")],
                tools=None,
                tool_choice=None,
                model=COPILOT_MODEL,
                max_tokens=2500,
                provider=BOUND_PROVIDER,
                response_schema={"type": "object", "properties": {"verdict": {"type": "string"}}},
            )
        )
    body = json.loads(route.calls[0].request.content)
    assert "tools" not in body
    assert "tool_choice" not in body
    assert body["response_format"]["json_schema"]["schema"] == {
        "type": "object",
        "properties": {"verdict": {"type": "string"}},
    }
    assert "strict" not in body["response_format"]["json_schema"]
    assert json.loads(result.text) == {"verdict": "unverified"}
    assert result.tool_calls == ()


def test_complete_with_tools_cost_null_sets_cost_unknown_and_malformed_arguments_stay_raw() -> None:
    client = OpenRouterLLMClient(httpx.AsyncClient(), _settings())
    response = _tool_response(usage_cost=None)
    response["choices"][0]["message"]["tool_calls"] = [
        {
            "id": "call_bad",
            "type": "function",
            "function": {"name": "corpus_lookup", "arguments": "{không phải json"},
        }
    ]
    with respx.mock(assert_all_called=True) as router:
        router.post(CHAT_URL).mock(return_value=httpx.Response(200, json=response))
        result = asyncio.run(
            client.complete_with_tools(
                [Message(role="user", content="Mã lý do: het_hieu_luc")],
                tools=[],
                provider=BOUND_PROVIDER,
            )
        )
    assert result.cost_unknown is True
    assert result.cost_usd == 0.0
    assert result.tool_calls == (
        ToolCall(id="call_bad", name="corpus_lookup", arguments={}, raw_arguments="{không phải json",
                 arguments_invalid=True),
    )


# --------------------------------------------------------------------------- #
# CopilotBudgetGuard — PostgreSQL real (Ticket 01 schema/repository required)
# --------------------------------------------------------------------------- #


def test_warning_threshold_limit_refusal_and_chat_budget_isolation(copilot_budget_db: str) -> None:
    clock = FakeClock(datetime(2026, 12, 15, 3, 0, tzinfo=UTC))
    _seed_month(copilot_budget_db, "2026-12", spent=Decimal("1.599999"))
    with psycopg.connect(copilot_budget_db) as conn:
        conn.execute("DELETE FROM budget_days WHERE day = %s", (datetime(2026, 12, 15).date(),))
        conn.execute(
            "INSERT INTO budget_days (day, spent_usd, reserved_usd) VALUES (%s, 5.000000, 0.000000)",
            (datetime(2026, 12, 15).date(),),
        )

    before_status = run_with_pool(copilot_budget_db, lambda pool: _guard(pool, clock).status())
    assert before_status.warning_active is False

    async def reserve_one(pool: AsyncConnectionPool) -> BudgetGrant:
        guard = _guard(pool, clock)
        grant = await guard.reserve_call(
            owner_kind="companion_call",
            call_kind="companion",
            model=COPILOT_MODEL,
            payload=SMALL_PAYLOAD,
            max_tokens=800,
            provider=BOUND_PROVIDER,
            companion_turn_id="turn-warning",
        )
        await guard.mark_dispatched(grant.reservation_id)
        await guard.settle(grant.reservation_id, actual_cost_usd=grant.amount_usd)
        return grant

    grant = run_with_pool(copilot_budget_db, reserve_one)
    assert grant.status.warning_active is True
    assert grant.status.remaining_usd == Decimal("2.000000") - (Decimal("1.599999") + grant.amount_usd)
    assert _month_row(copilot_budget_db, "2026-12") == (
        Decimal("1.599999") + grant.amount_usd,
        Decimal("0.000000"),
    )

    # Chạm trần: không còn chỗ cho lượt kế tiếp, guard từ chối trước khi gọi HTTP.
    with psycopg.connect(copilot_budget_db) as conn:
        conn.execute(
            "UPDATE copilot_budget_months SET spent_usd = 1.999900, reserved_usd = 0 WHERE month = '2026-12'"
        )
    before_rows = _reservation_rows(copilot_budget_db)

    async def refused(pool: AsyncConnectionPool) -> tuple[CopilotBudgetExceeded, CopilotCostBoundUnavailable]:
        guard = _guard(pool, clock)
        with pytest.raises(CopilotBudgetExceeded) as exceeded:
            await guard.reserve_call(
                owner_kind="companion_call",
                call_kind="companion",
                model=COPILOT_MODEL,
                payload=SMALL_PAYLOAD,
                max_tokens=800,
                provider=BOUND_PROVIDER,
                companion_turn_id="turn-over-limit",
            )
        with pytest.raises(CopilotCostBoundUnavailable) as missing:
            await guard.reserve_call(
                owner_kind="companion_call",
                call_kind="companion",
                model=COPILOT_MODEL,
                payload=SMALL_PAYLOAD,
                max_tokens=800,
                provider=None,
                companion_turn_id="turn-missing-price",
            )
        return exceeded.value, missing.value

    exceeded, missing = run_with_pool(copilot_budget_db, refused)
    assert exceeded.reason == "ngan_sach_copilot_het"
    assert exceeded.status is not None
    assert exceeded.status.remaining_usd == Decimal("0.000100")
    assert missing.reason == "khong_xac_dinh_duoc_can_tren_chi_phi"
    assert _reservation_rows(copilot_budget_db) == before_rows

    # Ngân sách ngày của Chat hoàn toàn không bị đụng tới.
    with psycopg.connect(copilot_budget_db) as conn:
        row = conn.execute(
            "SELECT spent_usd, reserved_usd FROM budget_days WHERE day = %s",
            (datetime(2026, 12, 15).date(),),
        ).fetchone()
        other_days = conn.execute("SELECT count(*) FROM budget_days").fetchone()[0]
    assert row == (Decimal("5.000000"), Decimal("0.000000"))
    assert other_days == 1


def test_month_rollover_settles_into_reserved_month_not_current(copilot_budget_db: str) -> None:
    clock = FakeClock(datetime(2026, 12, 31, 23, 59, 50, tzinfo=TZ))

    async def reserve(pool: AsyncConnectionPool, turn: str) -> BudgetGrant:
        guard = _guard(pool, clock)
        return await guard.reserve_call(
            owner_kind="companion_call",
            call_kind="companion",
            model=COPILOT_MODEL,
            payload=SMALL_PAYLOAD,
            max_tokens=800,
            provider=BOUND_PROVIDER,
            companion_turn_id=turn,
        )

    first = run_with_pool(copilot_budget_db, lambda pool: reserve(pool, "turn-dec"))
    assert first.month == "2026-12"

    clock.set(datetime(2027, 1, 1, 0, 0, 10, tzinfo=TZ))

    async def settle_first(pool: AsyncConnectionPool) -> bool:
        return await _guard(pool, clock).settle(first.reservation_id, actual_cost_usd=Decimal("0.000100"))

    assert run_with_pool(copilot_budget_db, settle_first) is True
    assert _month_row(copilot_budget_db, "2026-12") == (Decimal("0.000100"), Decimal("0.000000"))
    assert _month_row(copilot_budget_db, "2027-01") is None

    second = run_with_pool(copilot_budget_db, lambda pool: reserve(pool, "turn-jan"))
    assert second.month == "2027-01"

    async def settle_second(pool: AsyncConnectionPool) -> bool:
        return await _guard(pool, clock).settle(second.reservation_id, actual_cost_usd=Decimal("0.000200"))

    assert run_with_pool(copilot_budget_db, settle_second) is True
    assert _month_row(copilot_budget_db, "2026-12") == (Decimal("0.000100"), Decimal("0.000000"))
    assert _month_row(copilot_budget_db, "2027-01") == (Decimal("0.000200"), Decimal("0.000000"))
    months = [_month_row(copilot_budget_db, month) for month in ("2026-12", "2027-01")]
    assert sum(row[0] for row in months if row is not None) == Decimal("0.000300")


def test_cost_unknown_timeout_and_reconcile_settle_full_reserve_into_reserved_month(
    copilot_budget_db: str,
) -> None:
    clock = FakeClock(datetime(2026, 12, 31, 23, 59, 50, tzinfo=TZ))

    async def first_call(pool: AsyncConnectionPool) -> BudgetGrant:
        guard = _guard(pool, clock)
        grant = await guard.reserve_call(
            owner_kind="companion_call",
            call_kind="companion",
            model=COPILOT_MODEL,
            payload=SMALL_PAYLOAD,
            max_tokens=800,
            provider=BOUND_PROVIDER,
            companion_turn_id="turn-null-cost",
        )
        await guard.mark_dispatched(grant.reservation_id)
        # usage.cost=null: phải thu đủ 100% reserve_usd dù báo actual 0.
        assert await guard.settle(grant.reservation_id, actual_cost_usd=0.0, cost_unknown=True) is True
        return grant

    first = run_with_pool(copilot_budget_db, first_call)
    assert _month_row(copilot_budget_db, "2026-12") == (first.amount_usd, Decimal("0.000000"))

    clock.set(datetime(2027, 1, 1, 0, 5, 0, tzinfo=TZ))

    async def timeout_and_restart(pool: AsyncConnectionPool) -> tuple[BudgetGrant, int, int]:
        guard = _guard(pool, clock)
        timed_out = await guard.reserve_call(
            owner_kind="companion_call",
            call_kind="companion",
            model=COPILOT_MODEL,
            payload=SMALL_PAYLOAD,
            max_tokens=800,
            provider=BOUND_PROVIDER,
            companion_turn_id="turn-timeout",
        )
        await guard.mark_dispatched(timed_out.reservation_id)
        assert await guard.settle(timed_out.reservation_id, uncertain=True) is True
        orphan = await guard.reserve_call(
            owner_kind="companion_call",
            call_kind="companion",
            model=COPILOT_MODEL,
            payload=SMALL_PAYLOAD,
            max_tokens=800,
            provider=BOUND_PROVIDER,
            companion_turn_id="turn-crash",
        )
        await guard.mark_dispatched(orphan.reservation_id)
        settled = await guard.reconcile_uncertain_crashes([orphan.reservation_id])
        again = await guard.reconcile_uncertain_crashes([orphan.reservation_id])
        return orphan, settled, again

    orphan, settled, again = run_with_pool(copilot_budget_db, timeout_and_restart)
    assert settled == 1
    assert again == 0
    assert _month_row(copilot_budget_db, "2026-12") == (first.amount_usd, Decimal("0.000000"))
    expected_jan = orphan.amount_usd * 2
    assert _month_row(copilot_budget_db, "2027-01") == (expected_jan, Decimal("0.000000"))
    rows = _reservation_rows(copilot_budget_db)
    assert [row[1] for row in rows] == ["completed", "uncertain_crash", "uncertain_crash"]
    assert rows[0][2] == first.amount_usd and rows[0][3] == first.amount_usd
    assert all(row[2] == row[3] for row in rows)


def test_concurrent_reserves_near_two_dollar_ceiling_grant_exactly_one(copilot_budget_db: str) -> None:
    clock = FakeClock(datetime(2026, 12, 15, 3, 0, tzinfo=UTC))
    bound = _guard(object(), clock).cost_bound(
        model=COPILOT_MODEL,
        payload=SMALL_PAYLOAD,
        max_tokens=800,
        call_kind="companion",
        provider=BOUND_PROVIDER,
    )
    amount = bound.amount_usd
    # Chỉ còn đủ chỗ cho đúng một khoản giữ (1.5 lần amount, làm tròn xuống 6 chữ số).
    spent = (Decimal("2.00") - amount * Decimal("1.5")).quantize(Decimal("0.000001"))
    assert spent + amount <= Decimal("2.00")
    assert spent + amount * 2 > Decimal("2.00")
    _seed_month(copilot_budget_db, "2026-12", spent=spent)

    async def scenario(pool: AsyncConnectionPool) -> list[object]:
        guard = _guard(pool, clock)
        async with pool.connection() as locker:
            await locker.execute(
                "SELECT 1 FROM copilot_budget_months WHERE month = '2026-12' FOR UPDATE"
            )
            tasks = [
                asyncio.create_task(
                    guard.reserve_call(
                        owner_kind="companion_call",
                        call_kind="companion",
                        model=COPILOT_MODEL,
                        payload=SMALL_PAYLOAD,
                        max_tokens=800,
                        provider=BOUND_PROVIDER,
                        companion_turn_id=f"turn-{index}",
                    )
                )
                for index in range(2)
            ]
            await wait_until_lock_waits(pool, expected=2, tasks=tasks, table="copilot_budget_months")
            await locker.rollback()
            return list(await asyncio.gather(*tasks, return_exceptions=True))

    results = run_with_pool(copilot_budget_db, scenario)
    grants = [result for result in results if isinstance(result, BudgetGrant)]
    failures = [result for result in results if isinstance(result, CopilotBudgetExceeded)]
    assert len(grants) == 1
    assert len(failures) == 1
    assert _month_row(copilot_budget_db, "2026-12") == (spent, amount)
    rows = _reservation_rows(copilot_budget_db)
    assert len(rows) == 1
    assert rows[0][0] == "2026-12" and rows[0][1] == "reserved" and rows[0][2] == amount


def test_scrub_text_redacts_forbidden_excerpts_windows_and_pii_only() -> None:
    long_excerpt = (
        "Trích đoạn đã duyệt: người điều khiển xe máy vi phạm nồng độ cồn vượt mức và bị xử phạt."
    )
    window = long_excerpt[10:34]
    short_marker = "dấu hiệu nhận biết"
    text = (
        f"Trả lời công khai: {long_excerpt} | cửa sổ rời: {window} | "
        f"marker: {short_marker.upper().replace(' ', '   ')} | "
        "liên hệ a@b.com 0912345678 Bearer abcdefghijklmnop"
    )

    scrubbed = scrub_text(text, [long_excerpt, short_marker])

    assert long_excerpt not in scrubbed
    assert window not in scrubbed
    assert short_marker.upper() not in scrubbed
    assert "a@b.com" not in scrubbed
    assert "0912345678" not in scrubbed
    assert "Bearer abcdefghijklmnop" not in scrubbed
    assert scrubbed.count("[excerpt_redacted]") >= 3
    assert scrubbed.count("[redacted]") >= 3
    assert "Trả lời công khai:" in scrubbed


def test_scrub_mapping_recurses_nested_containers_and_preserves_structure() -> None:
    excerpt = "Nội dung riêng tư cần xóa khỏi nhật ký và checkpoint."
    value = {
        "step": "tra_cuu",
        "count": 2,
        "nested": [{"text": excerpt}, "liên hệ a@b.com"],
    }

    scrubbed = scrub_mapping(value, [excerpt])

    assert scrubbed == {
        "step": "tra_cuu",
        "count": 2,
        "nested": [{"text": "[excerpt_redacted]"}, "liên hệ [redacted]"],
    }


def test_privacy_guard_excerpt_text_helpers_fall_back_for_legacy_fake_store() -> None:
    store = FakePrivacyStore()
    store.excerpts[1] = ApprovedExcerpt(
        id=1,
        case_id=3,
        source_field="question",
        redacted_text="Trích đoạn còn hiệu lực của hồ sơ.",
    )
    store.excerpts[2] = ApprovedExcerpt(
        id=2,
        case_id=3,
        source_field="question",
        redacted_text="Trích đoạn đã thu hồi của hồ sơ.",
        revoked_at=datetime(2026, 12, 15, tzinfo=UTC),
    )
    guard = PrivacyGuard(store)

    async def scenario() -> tuple[tuple[str, ...], tuple[str, ...]]:
        return await guard.all_excerpt_texts(case_id=3), await guard.revoked_excerpt_texts(case_id=3)

    all_texts, revoked_texts = asyncio.run(scenario())
    assert all_texts == ("Trích đoạn còn hiệu lực của hồ sơ.",)
    assert revoked_texts == ()


def test_postgres_privacy_store_loads_all_and_revoked_excerpt_texts(
    copilot_privacy_db: str,
) -> None:
    with psycopg.connect(copilot_privacy_db) as conn:
        account_id = conn.execute(
            "INSERT INTO accounts (email, password_hash) VALUES ('t03-privacy@test.local', 'x') RETURNING id"
        ).fetchone()[0]
        case_id = conn.execute(
            "INSERT INTO copilot_cases (source_kind, feedback_kind, feedback_id) "
            "VALUES ('feedback', 'citation', 9999) RETURNING id"
        ).fetchone()[0]
        active_id = conn.execute(
            """
            INSERT INTO copilot_approved_excerpts (case_id, source_field, redacted_text, approved_by_account_id)
            VALUES (%s, 'feedback_content', 'Trích đoạn còn hiệu lực.', %s)
            RETURNING id
            """,
            (case_id, account_id),
        ).fetchone()[0]
        conn.execute(
            """
            INSERT INTO copilot_approved_excerpts (
                case_id, source_field, redacted_text, approved_by_account_id, revoked_at
            )
            VALUES (%s, 'feedback_content', 'Trích đoạn đã thu hồi.', %s, now())
            """,
            (case_id, account_id),
        )

    async def scenario(pool: AsyncConnectionPool) -> tuple[tuple[str, ...], tuple[str, ...], list[int]]:
        guard = PrivacyGuard(PostgresPrivacyStore(pool))
        all_texts = await guard.all_excerpt_texts(case_id=int(case_id))
        revoked_texts = await guard.revoked_excerpt_texts(case_id=int(case_id))
        active = await guard.load_active_excerpts(case_id=int(case_id))
        return all_texts, revoked_texts, [excerpt.id for excerpt in active]

    all_texts, revoked_texts, active_ids = run_with_pool(copilot_privacy_db, scenario)
    assert set(all_texts) == {"Trích đoạn còn hiệu lực.", "Trích đoạn đã thu hồi."}
    assert revoked_texts == ("Trích đoạn đã thu hồi.",)
    assert active_ids == [int(active_id)]


def test_scrub_preserves_hex_sha256_while_still_redacting_real_phone_numbers() -> None:
    sha_with_zero_prefix = "a0123456789b" + "f" * 52
    sha_with_eightyfour_run = "ab84912345678cd" + "e" * 49
    assert len(sha_with_zero_prefix) == 64
    assert len(sha_with_eightyfour_run) == 64
    assert scan_text(sha_with_zero_prefix) == ()
    assert scan_text(sha_with_eightyfour_run) == ()

    text = (
        f"sha256={sha_with_zero_prefix} hash={sha_with_eightyfour_run} "
        "liên hệ 0912345678 hoặc +84 912 345 678"
    )
    scrubbed = scrub_text(text)

    assert sha_with_zero_prefix in scrubbed
    assert sha_with_eightyfour_run in scrubbed
    assert "0912345678" not in scrubbed
    assert "+84 912 345 678" not in scrubbed
    assert scrubbed.count("[redacted]") == 2
    assert scan_text("0912345678") == ("phone_detected",)

    mapping = scrub_mapping(
        {
            "sha256": sha_with_zero_prefix,
            "evidences": [{"sha256": sha_with_eightyfour_run}],
            "note": "gọi 024 3822 1234",
        }
    )
    assert mapping == {
        "sha256": sha_with_zero_prefix,
        "evidences": [{"sha256": sha_with_eightyfour_run}],
        "note": "gọi [redacted]",
    }
