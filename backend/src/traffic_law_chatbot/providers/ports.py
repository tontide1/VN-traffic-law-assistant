"""Port của provider ngoài (ADR-0009).

Tầng pipeline chỉ phụ thuộc các `Protocol` này; adapter HTTP thật và bản Fake tất định
dùng chung một hợp đồng nên test không cần mạng.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Literal, Protocol, runtime_checkable

from traffic_law_chatbot.config import ReasoningEffort

MessageRole = Literal["system", "user", "assistant", "tool"]
GateIntent = Literal["xa_giao", "phap_luat", "ngoai_chu_de", "injection"]


@dataclass(frozen=True, slots=True)
class ToolCall:
    """Lời gọi công cụ do model trả về (native tool calling)."""

    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    raw_arguments: str = ""
    arguments_invalid: bool = False


@dataclass(frozen=True, slots=True)
class Message:
    role: MessageRole
    content: str
    tool_call_id: str | None = None
    name: str | None = None
    tool_calls: tuple[ToolCall, ...] = ()


@dataclass(frozen=True, slots=True)
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    reasoning_tokens: int = 0


@dataclass(frozen=True, slots=True)
class LLMResult:
    text: str
    usage: Usage = field(default_factory=Usage)
    cost_usd: float = 0.0
    latency_ms: int = 0
    finish_reason: str | None = None
    cost_unknown: bool = False


@dataclass(frozen=True, slots=True)
class ToolLLMResult:
    """Kết quả một lượt Chat Completions có native tool calling."""

    text: str = ""
    tool_calls: tuple[ToolCall, ...] = ()
    usage: Usage = field(default_factory=Usage)
    cost_usd: float = 0.0
    latency_ms: int = 0
    finish_reason: str | None = None
    cost_unknown: bool = False


@dataclass(frozen=True, slots=True)
class ProviderMaxPrice:
    """Trần đơn giá OpenRouter (USD / 1 triệu token) đã xác minh."""

    prompt: float | Decimal
    completion: float | Decimal

    def validated(self) -> tuple[float, float]:
        for value in (self.prompt, self.completion):
            if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
                raise ValueError("provider.max_price phải là số")
            if not math.isfinite(value) or float(value) <= 0:
                raise ValueError("provider.max_price phải hữu hạn và dương")
        return float(self.prompt), float(self.completion)


@dataclass(frozen=True, slots=True)
class ProviderRouting:
    """Cấu hình `provider` gửi OpenRouter; thiếu `max_price` sẽ bị guard từ chối."""

    max_price: ProviderMaxPrice | None
    allow_fallbacks: bool
    sort: Literal["price"] = "price"


@dataclass(frozen=True, slots=True)
class GateResult:
    intent: GateIntent
    injection_prob: float = 0.0
    usage: Usage = field(default_factory=Usage)
    cost_usd: float = 0.0
    latency_ms: int = 0
    fallback_used: bool = False
    cost_unknown: bool = False


@dataclass(frozen=True, slots=True)
class RerankResult:
    scores: tuple[float, ...] = ()
    usage: Usage = field(default_factory=Usage)
    cost_usd: float = 0.0
    latency_ms: int = 0
    cost_unknown: bool = False


@dataclass(frozen=True, slots=True)
class RerankCandidate:
    chunk_id: str
    text: str


@runtime_checkable
class EmbeddingClient(Protocol):
    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """Trả vector đã chuẩn hoá L2, cùng thứ tự với `texts` (1024 chiều)."""
        ...


@runtime_checkable
class DecisionClient(Protocol):
    async def classify_gate(self, question: str) -> GateResult:
        """Phân loại câu hỏi ở Cổng vào (xã giao/pháp luật/ngoài chủ đề/injection)."""
        ...

    async def rerank(
        self,
        question: str,
        candidates: Sequence[RerankCandidate],
        *,
        timeout_seconds: float | None = None,
    ) -> RerankResult:
        """Điểm liên quan trong [0, 1], cùng thứ tự với `candidates`."""
        ...


@runtime_checkable
class ToolLLMClient(Protocol):
    async def complete_with_tools(
        self,
        messages: Sequence[Message],
        *,
        tools: Sequence[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = "auto",
        model: str | None = None,
        reasoning_effort: ReasoningEffort = "low",
        max_tokens: int = 2000,
        provider: ProviderRouting | None = None,
        response_schema: dict[str, object] | None = None,
        timeout_seconds: float | None = None,
    ) -> ToolLLMResult:
        """Gọi Chat Completions có native tool calling và `provider.max_price`."""
        ...


@runtime_checkable
class LLMClient(Protocol):
    async def complete(
        self,
        messages: Sequence[Message],
        *,
        model: str | None = None,
        reasoning_effort: ReasoningEffort = "none",
        max_tokens: int = 4096,
        response_schema: dict[str, object] | None = None,
        timeout_seconds: float | None = None,
    ) -> LLMResult:
        """Sinh văn bản thuần (rewriter/generator), trả usage và chi phí thật."""
        ...
