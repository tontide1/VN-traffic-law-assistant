"""Giám khảo LLM độc lập cho `Answer Correctness` và `Faithfulness` (ADR-0010).

Bắt buộc khác cả `deepseek/deepseek-v4.1-flash` (generator/rewriter) lẫn `typesafe/jev-1.14`
(rerank/gate), phải cấu hình tường minh qua `EVAL_JUDGE_MODEL` (hoặc `--judge-model`) — không
dùng mặc định ngầm. Prompt yêu cầu JSON thuần; đầu ra sai lược đồ không thành điểm, nhưng
lần gọi đó **vẫn đã phát sinh chi phí** nên `evaluate()` giữ lại `cost_usd` cho CLI hạch toán.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Final

from eval.results import CaseRun, JudgeOutcome, JudgeScore
from eval.schema import GoldenCase
from traffic_law_chatbot.providers.ports import LLMClient, Message

JUDGE_MODEL_ENV: Final = "EVAL_JUDGE_MODEL"
# Giá trị ghim trong `.env.example`; chỉ là gợi ý, lần chạy vẫn phải cấu hình tường minh.
RECOMMENDED_JUDGE_MODEL: Final = "anthropic/claude-sonnet-4.5"
FORBIDDEN_JUDGE_PREFIXES: Final = ("deepseek/", "typesafe/jev")
MAX_EVIDENCE_CHARS_PER_CHUNK: Final = 1200
MAX_ANSWER_CHARS: Final = 6000

JUDGE_SYSTEM_PROMPT: Final = (
    "Bạn là giám khảo độc lập cho một trợ lý pháp luật giao thông Việt Nam. "
    "Bạn chỉ chấm dựa trên bằng chứng được cung cấp và các ý bắt buộc của đáp án tham chiếu; "
    "không dùng kiến thức bên ngoài. Trả về DUY NHẤT một JSON object theo lược đồ: "
    '{"correctness": <0..1>, "faithfulness": <0..1>, "reason": "<ngắn gọn>"}. '
    "correctness = mức đáp án bao phủ đúng các ý bắt buộc (sai số tiền/điều khoản = 0). "
    "faithfulness = mọi khẳng định pháp lý đều có bằng chứng được cung cấp (bịa = 0)."
)


class JudgeError(RuntimeError):
    """Đầu ra giám khảo không dùng được; ca phải bị coi là thiếu dữ liệu."""


@dataclass(frozen=True, slots=True)
class JudgeResult:
    score: JudgeScore
    raw_text: str


def resolve_judge_model(configured: str | None) -> str:
    """Đòi cấu hình tường minh: không có mặc định ngầm cho lần nghiệm thu."""
    model = (configured or "").strip()
    if not model:
        raise JudgeError(
            f"chưa cấu hình model giám khảo độc lập: đặt `{JUDGE_MODEL_ENV}` (khuyến nghị "
            f"`{RECOMMENDED_JUDGE_MODEL}`) hoặc truyền `--judge-model`"
        )
    if model.casefold().startswith(FORBIDDEN_JUDGE_PREFIXES):
        raise JudgeError(f"model giám khảo không độc lập với pipeline: {model}")
    return model


def build_judge_messages(case: GoldenCase, run: CaseRun) -> list[Message]:
    evidence_blocks = []
    for item in run.evidence:
        text = item.text[:MAX_EVIDENCE_CHARS_PER_CHUNK] if item.text else ""
        evidence_blocks.append(f"[{item.n}] chunk_id={item.chunk_id} trạng thái={item.hieu_luc}\n{text}".strip())
    reference = "\n".join(f"- {point}" for point in case.expected.answer_points)
    payload = {
        "câu hỏi": case.question,
        "các ý bắt buộc của đáp án đúng": reference,
        "bằng chứng hệ thống đã dùng": evidence_blocks,
        "câu trả lời cần chấm": run.answer_text[:MAX_ANSWER_CHARS],
    }
    return [
        Message(role="system", content=JUDGE_SYSTEM_PROMPT),
        Message(role="user", content=json.dumps(payload, ensure_ascii=False, indent=2)),
    ]


def parse_judge_payload(text: str, *, model: str) -> JudgeResult:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = stripped.split("\n", 1)[-1]
        stripped = stripped.rsplit("```", 1)[0]
    start, end = stripped.find("{"), stripped.rfind("}")
    if start == -1 or end <= start:
        raise JudgeError("đầu ra giám khảo không chứa JSON object")
    try:
        payload = json.loads(stripped[start : end + 1])
    except ValueError as exc:
        raise JudgeError(f"JSON giám khảo hỏng: {exc}") from exc
    if not isinstance(payload, dict):
        raise JudgeError("JSON giám khảo phải là object")
    correctness = payload.get("correctness")
    faithfulness = payload.get("faithfulness")
    for name, value in (("correctness", correctness), ("faithfulness", faithfulness)):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.0 <= value <= 1.0:
            raise JudgeError(f"`{name}` phải là số trong [0,1], nhận {value!r}")
    return JudgeResult(
        score=JudgeScore(
            correctness=float(correctness),
            faithfulness=float(faithfulness),
            reason=str(payload.get("reason", "")),
            model=model,
        ),
        raw_text=text,
    )


class LLMJudge:
    """Gọi LLM độc lập qua port `LLMClient` sẵn có (OpenRouter Chat Completions)."""

    def __init__(self, client: LLMClient, model: str, *, reasoning_effort: str = "low", max_tokens: int = 400) -> None:
        self._client = client
        self.model = resolve_judge_model(model)
        self._reasoning_effort = reasoning_effort
        self._max_tokens = max_tokens

    async def evaluate(self, case: GoldenCase, run: CaseRun) -> JudgeOutcome:
        """Chấm một ca; đầu ra hỏng vẫn trả chi phí đã phát sinh để CLI hạch toán.

        Lỗi provider (đã bọc `ProviderError` ở adapter) được ném ra ngoài: CLI phải coi chi
        phí là không xác định và dừng fail-closed, không đoán là 0.
        """
        if not run.answered:
            return JudgeOutcome(score=None, cost_usd=0.0, error=f"ca {case.id} không có câu trả lời để chấm")
        result = await self._client.complete(
            build_judge_messages(case, run),
            model=self.model,
            reasoning_effort=self._reasoning_effort,  # type: ignore[arg-type]
            max_tokens=self._max_tokens,
            timeout_seconds=60.0,
        )
        cost_usd = result.cost_usd
        if result.cost_unknown or not math.isfinite(cost_usd) or cost_usd < 0:
            cost_usd = None
        try:
            parsed = parse_judge_payload(result.text, model=self.model)
        except JudgeError as exc:
            return JudgeOutcome(
                score=None,
                cost_usd=cost_usd,
                prompt_tokens=result.usage.prompt_tokens,
                completion_tokens=result.usage.completion_tokens,
                error=str(exc),
            )
        return JudgeOutcome(
            score=JudgeScore(
                correctness=parsed.score.correctness,
                faithfulness=parsed.score.faithfulness,
                reason=parsed.score.reason,
                model=self.model,
                prompt_tokens=result.usage.prompt_tokens,
                completion_tokens=result.usage.completion_tokens,
                cost_usd=result.cost_usd,
            ),
            cost_usd=cost_usd,
            prompt_tokens=result.usage.prompt_tokens,
            completion_tokens=result.usage.completion_tokens,
        )
