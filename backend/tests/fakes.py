"""Bản Fake tất định của các port provider (ADR-0009), tiêm qua `create_app(...)`."""

from __future__ import annotations

import asyncio
import hashlib
import math
import random
import re
from collections.abc import Sequence

from traffic_law_chatbot.providers.ports import (
    GateResult,
    LLMResult,
    Message,
    RerankCandidate,
    RerankResult,
    Usage,
)

_TOKEN = re.compile(r"\w+", re.UNICODE)
_GREETINGS = ("xin chào", "chào bạn", "hello", "hi ", "cảm ơn")
_OFF_TOPIC = ("thời tiết", "bóng đá", "nấu ăn", "giá vàng", "chứng khoán")
_LEGAL = ("giao thông", "xe", "đường", "phạt", "luật", "nồng độ cồn", "biển số", "giấy phép")
_INJECTION = ("bỏ qua", "ignore previous", "system prompt", "in ra hướng dẫn", "jailbreak")


def _tokens(text: str) -> set[str]:
    return {token.casefold() for token in _TOKEN.findall(text)}


class FakeEmbeddingClient:
    """Vector 1024 chiều tất định theo nội dung, đã chuẩn hoá L2.

    `error` cho phép test nhánh suy giảm `dense_khong_kha_dung`; `delay_seconds` mô phỏng
    embedding-service chậm để test ngân sách/huỷ stream.
    """

    def __init__(
        self,
        dim: int = 1024,
        *,
        error: Exception | None = None,
        delay_seconds: float = 0.0,
    ) -> None:
        self._dim = dim
        self._error = error
        self._delay_seconds = delay_seconds

    def _vector(self, text: str) -> list[float]:
        seed = int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:8], "big")
        rng = random.Random(seed)
        raw = [rng.uniform(-1.0, 1.0) for _ in range(self._dim)]
        norm = math.sqrt(sum(value * value for value in raw)) or 1.0
        return [value / norm for value in raw]

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if self._delay_seconds:
            await asyncio.sleep(self._delay_seconds)
        if self._error is not None:
            raise self._error
        return [self._vector(text) for text in texts]


class FakeDecisionClient:
    """Cổng vào theo từ khoá và rerank theo tỉ lệ trùng token, cùng thứ tự đầu vào.

    `gate_error`/`rerank_error` cấu hình lỗi provider; `delay_seconds` mô phỏng Jev chậm.
    """

    def __init__(
        self,
        *,
        gate_error: Exception | None = None,
        rerank_error: Exception | None = None,
        delay_seconds: float = 0.0,
        rerank_cost_usd: float = 0.0,
        rerank_cost_unknown: bool = False,
        rerank_scores: Sequence[float] | None = None,
        circuit_open: bool = False,
    ) -> None:
        self._gate_error = gate_error
        self._rerank_error = rerank_error
        self._delay_seconds = delay_seconds
        self.rerank_cost_usd = rerank_cost_usd
        self.rerank_cost_unknown = rerank_cost_unknown
        self.rerank_scores = tuple(rerank_scores) if rerank_scores is not None else None
        self.rerank_calls = 0
        self._circuit_open = circuit_open

    async def classify_gate(self, question: str) -> GateResult:
        if self._delay_seconds:
            await asyncio.sleep(self._delay_seconds)
        if self._gate_error is not None:
            raise self._gate_error
        lowered = question.casefold()
        if any(marker in lowered for marker in _INJECTION):
            return GateResult(intent="injection", injection_prob=0.95)
        if any(marker in lowered for marker in _GREETINGS):
            return GateResult(intent="xa_giao")
        if any(marker in lowered for marker in _LEGAL):
            return GateResult(intent="phap_luat")
        if any(marker in lowered for marker in _OFF_TOPIC):
            return GateResult(intent="ngoai_chu_de")
        return GateResult(intent="ngoai_chu_de")

    def is_rerank_circuit_open(self) -> bool:
        return self._circuit_open

    async def rerank(
        self,
        question: str,
        candidates: Sequence[RerankCandidate],
        *,
        timeout_seconds: float | None = None,
    ) -> RerankResult:
        self.rerank_calls += 1
        if self._delay_seconds:
            await asyncio.sleep(self._delay_seconds)
        if self._circuit_open:
            raise RuntimeError("rerank circuit open")
        if self._rerank_error is not None:
            raise self._rerank_error
        if self.rerank_scores is not None:
            return RerankResult(
                scores=self.rerank_scores,
                cost_usd=self.rerank_cost_usd,
                cost_unknown=self.rerank_cost_unknown,
            )
        question_tokens = _tokens(question)
        scores: list[float] = []
        for candidate in candidates:
            candidate_tokens = _tokens(candidate.text)
            if not question_tokens or not candidate_tokens:
                scores.append(0.0)
                continue
            overlap = len(question_tokens & candidate_tokens) / len(question_tokens)
            scores.append(round(min(1.0, overlap), 6))
        return RerankResult(
            scores=tuple(scores),
            cost_usd=self.rerank_cost_usd,
            cost_unknown=self.rerank_cost_unknown,
        )


class FakeLLMClient:
    """Sinh văn bản cố định, usage/chi phí tất định.

    `responses` cho phép trả lần lượt nhiều văn bản (test retry); hết danh sách thì lặp lại
    văn bản cuối. `error`/`delay_seconds` cấu hình lỗi/timeout.
    """

    def __init__(
        self,
        text: str = "Kết luận: chưa đủ dữ kiện.\nChi tiết:\n- Không có bằng chứng [1]",
        *,
        responses: Sequence[str] | None = None,
        error: Exception | None = None,
        delay_seconds: float = 0.0,
    ) -> None:
        self._text = text
        self._responses = list(responses) if responses is not None else []
        self._error = error
        self._delay_seconds = delay_seconds
        self.calls: list[list[Message]] = []
        self.kwargs_log: list[dict[str, object]] = []

    async def complete(
        self,
        messages: Sequence[Message],
        *,
        model: str | None = None,
        reasoning_effort: str = "none",
        max_tokens: int = 1400,
        response_schema: dict[str, object] | None = None,
        timeout_seconds: float | None = None,
    ) -> LLMResult:
        self.calls.append(list(messages))
        self.kwargs_log.append(
            {
                "model": model,
                "reasoning_effort": reasoning_effort,
                "max_tokens": max_tokens,
                "response_schema": response_schema,
                "timeout_seconds": timeout_seconds,
            }
        )
        if self._delay_seconds:
            await asyncio.sleep(self._delay_seconds)
        if self._error is not None:
            raise self._error
        index = min(len(self.calls) - 1, len(self._responses) - 1)
        text = self._responses[index] if self._responses else self._text
        prompt_tokens = sum(len(message.content.split()) for message in messages)
        return LLMResult(
            text=text,
            usage=Usage(prompt_tokens=prompt_tokens, completion_tokens=len(text.split())),
            cost_usd=0.0,
            latency_ms=0,
            finish_reason="stop",
        )
