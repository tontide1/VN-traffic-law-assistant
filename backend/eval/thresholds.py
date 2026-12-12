"""Ngưỡng nghiệm thu kèm nguồn trích dẫn.

Chỉ ba ngưỡng dưới đây có quyết định rõ trong repo. Mọi độ đo còn lại **chưa có ngưỡng**:
báo cáo phải ghi `chưa có ngưỡng` và đề xuất, tuyệt đối không tự tuyên bố đạt.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Comparator = Literal["min", "max", "eq"]


@dataclass(frozen=True, slots=True)
class Threshold:
    value: float | None
    comparator: Comparator
    source: str


THRESHOLDS: dict[str, Threshold] = {
    "answerability_rate": Threshold(0.90, "min", "ROADMAP.md P7-03: `Answerability Rate >= 0.90`"),
    "e2e_p95_ms": Threshold(
        10_000.0,
        "max",
        "ROADMAP.md P3 (mục tiêu p95 <= 10 giây); ADR-0005 mục ngân sách độ trễ",
    ),
    "repealed_citation_count": Threshold(
        0.0,
        "eq",
        "ROADMAP.md P7-04: cổng nhị phân 0-tolerance `Trích provision đã bãi bỏ = 0`",
    ),
}

# Các độ đo chưa có ngưỡng trong repo — ghi rõ lý do thay vì bịa số.
NO_THRESHOLD_REASONS: dict[str, str] = {
    "answer_correctness_macro": "ROADMAP P7-03 nêu độ đo nhưng không chốt ngưỡng số",
    "faithfulness": "ROADMAP P7-03 nêu độ đo nhưng không chốt ngưỡng số",
    "citation_precision_macro": "ROADMAP P7-03 nêu độ đo nhưng không chốt ngưỡng số",
    "citation_recall_macro": "ROADMAP P7-03 nêu độ đo nhưng không chốt ngưỡng số",
    "abstention_ood": "ROADMAP P7-03 nêu độ đo nhưng không chốt ngưỡng số",
    "recall_at_10": "ROADMAP P7-03 nêu độ đo nhưng không chốt ngưỡng số",
    "context_precision": "ROADMAP P7-04 chỉ gọi là độ đo chẩn đoán ngữ cảnh, không có ngưỡng",
    "context_recall": "ROADMAP P7-04 chỉ gọi là độ đo chẩn đoán ngữ cảnh, không có ngưỡng",
    "cost_per_question_usd": (
        "chưa có ngưỡng chi phí mỗi câu trong repo; `budget.turn_cost_reserve_usd=0.005` là khoản đặt giữ, "
        "không phải ngưỡng chất lượng"
    ),
    "mrr_at_10": "ROADMAP P7-05 dùng để so ablation, không có ngưỡng tuyệt đối",
    "ndcg_at_10": "ROADMAP P7-05 dùng để so ablation, không có ngưỡng tuyệt đối",
}


def threshold_for(metric: str) -> Threshold | None:
    return THRESHOLDS.get(metric)
