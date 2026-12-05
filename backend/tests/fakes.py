"""Bản Fake tất định của các port provider (ADR-0009), tiêm qua `create_app(...)`."""

from __future__ import annotations

import hashlib
import math
import random
import re
from collections.abc import Sequence

from traffic_law_chatbot.providers.ports import LLMResult, Message, RerankCandidate, Usage

_TOKEN = re.compile(r"\w+", re.UNICODE)
_GREETINGS = ("xin chào", "chào bạn", "hello", "hi ", "cảm ơn")
_OFF_TOPIC = ("thời tiết", "bóng đá", "nấu ăn", "giá vàng", "chứng khoán")
_LEGAL = ("giao thông", "xe", "đường", "phạt", "luật", "nồng độ cồn", "biển số", "giấy phép")
_INJECTION = ("bỏ qua", "ignore previous", "system prompt", "in ra hướng dẫn", "jailbreak")


def _tokens(text: str) -> set[str]:
    return {token.casefold() for token in _TOKEN.findall(text)}


class FakeEmbeddingClient:
    """Vector 1024 chiều tất định theo nội dung, đã chuẩn hoá L2."""

    def __init__(self, dim: int = 1024) -> None:
        self._dim = dim

    def _vector(self, text: str) -> list[float]:
        seed = int.from_bytes(hashlib.sha256(text.encode("utf-8")).digest()[:8], "big")
        rng = random.Random(seed)
        raw = [rng.uniform(-1.0, 1.0) for _ in range(self._dim)]
        norm = math.sqrt(sum(value * value for value in raw)) or 1.0
        return [value / norm for value in raw]

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vector(text) for text in texts]


class FakeDecisionClient:
    """Cổng vào theo từ khoá và rerank theo tỉ lệ trùng token, cùng thứ tự đầu vào."""

    async def choose(self, question: str, choices: Sequence[str], *, instruction: str = "") -> str:
        if not choices:
            raise ValueError("choices rỗng")
        lowered = question.casefold()
        preferred = ""
        if any(marker in lowered for marker in _INJECTION):
            preferred = "injection"
        elif any(marker in lowered for marker in _GREETINGS):
            preferred = "xa_giao"
        elif any(marker in lowered for marker in _LEGAL):
            preferred = "phap_luat"
        else:
            preferred = "ngoai_chu_de"
        return preferred if preferred in choices else choices[0]

    async def score(self, question: str, candidates: Sequence[RerankCandidate]) -> list[float]:
        question_tokens = _tokens(question)
        scores: list[float] = []
        for candidate in candidates:
            candidate_tokens = _tokens(candidate.text)
            if not question_tokens or not candidate_tokens:
                scores.append(0.0)
                continue
            overlap = len(question_tokens & candidate_tokens) / len(question_tokens)
            scores.append(round(min(1.0, overlap), 6))
        return scores


class FakeLLMClient:
    """Sinh văn bản cố định, usage/chi phí tất định."""

    def __init__(self, text: str = "Kết luận: chưa đủ dữ kiện.\nChi tiết:\n- Không có bằng chứng [1]") -> None:
        self._text = text
        self.calls: list[list[Message]] = []

    async def complete(
        self,
        messages: Sequence[Message],
        *,
        reasoning_effort: str = "none",
        timeout_seconds: float | None = None,
    ) -> LLMResult:
        self.calls.append(list(messages))
        prompt_tokens = sum(len(message.content.split()) for message in messages)
        return LLMResult(
            text=self._text,
            usage=Usage(prompt_tokens=prompt_tokens, completion_tokens=len(self._text.split())),
            cost_usd=0.0,
            latency_ms=0,
        )
