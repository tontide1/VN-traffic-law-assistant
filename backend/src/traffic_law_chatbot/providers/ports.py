"""Port của provider ngoài (ADR-0009).

Tầng pipeline chỉ phụ thuộc các `Protocol` này; adapter HTTP thật và bản Fake tất định
dùng chung một hợp đồng nên test không cần mạng.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal, Protocol, runtime_checkable

MessageRole = Literal["system", "user", "assistant"]


@dataclass(frozen=True, slots=True)
class Message:
    role: MessageRole
    content: str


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
    async def choose(self, question: str, choices: Sequence[str], *, instruction: str = "") -> str:
        """Chọn một nhãn trong `choices` (Cổng vào: xã giao/pháp luật/ngoài chủ đề/injection)."""
        ...

    async def score(self, question: str, candidates: Sequence[RerankCandidate]) -> list[float]:
        """Điểm liên quan trong [0, 1], cùng thứ tự với `candidates`."""
        ...


@runtime_checkable
class LLMClient(Protocol):
    async def complete(
        self,
        messages: Sequence[Message],
        *,
        reasoning_effort: str = "none",
        timeout_seconds: float | None = None,
    ) -> LLMResult:
        """Sinh văn bản thuần (rewriter/generator), trả usage và chi phí thật."""
        ...
