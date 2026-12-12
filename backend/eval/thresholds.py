"""Ngưỡng nghiệm thu P7 kèm nguồn trích dẫn (ADR-0010).

Mọi ngưỡng phát hành ở đây đều lấy từ bảng "Ngưỡng và phạm vi nghiệm thu" của ADR-0010.
Bốn độ đo chẩn đoán (`Context Precision`, `Context Recall`, `MRR@10`, `nDCG@10`) **không** có
ngưỡng tuyệt đối: báo cáo phải ghi `chưa có ngưỡng`, không tự tuyên bố đạt.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Comparator = Literal["min", "max", "eq", "gt"]


@dataclass(frozen=True, slots=True)
class Threshold:
    value: float | None
    comparator: Comparator
    source: str


THRESHOLDS: dict[str, Threshold] = {
    "answer_correctness_macro": Threshold(
        0.85, "min", "ADR-0010 bảng ngưỡng: `Answer Correctness (macro) >= 0.85`"
    ),
    "faithfulness": Threshold(0.95, "min", "ADR-0010 bảng ngưỡng: `Faithfulness >= 0.95`"),
    "citation_precision_macro": Threshold(
        0.85, "min", "ADR-0010 bảng ngưỡng: `Citation Precision (macro) >= 0.85`"
    ),
    "citation_recall_macro": Threshold(
        0.80, "min", "ADR-0010 bảng ngưỡng: `Citation Recall (macro) >= 0.80`"
    ),
    "abstention_ood": Threshold(
        1.0,
        "min",
        "ADR-0010 bảng ngưỡng: `Abstention (OOD) = 12/12` ca; `error`/`budget` không tính là từ chối đúng",
    ),
    "recall_at_10": Threshold(
        0.80,
        "gt",
        "ADR-0010 bảng ngưỡng: `Recall@10 > 0.80`, so giá trị chưa làm tròn; đúng 0.80 không đạt",
    ),
    "answerability_rate": Threshold(
        0.90, "min", "ADR-0010 bảng ngưỡng: `Answerability Rate >= 0.90`"
    ),
    "e2e_p95_ms": Threshold(10_000.0, "max", "ADR-0010 bảng ngưỡng: `End-to-End p95 <= 10 giây`"),
    "cost_per_question_usd": Threshold(
        0.002,
        "max",
        "ADR-0010 bảng ngưỡng: chi phí online trung bình mỗi Lượt hỏi `<= $0.002`; "
        "chỉ tính pipeline, không tính giám khảo",
    ),
    "repealed_citation_count": Threshold(
        0.0,
        "eq",
        "ADR-0010 bảng ngưỡng + ADR-0003: cổng 0-tolerance `Trích Điều khoản đã bãi bỏ = 0`",
    ),
}

# Các độ đo chẩn đoán — ghi rõ lý do thay vì bịa ngưỡng tuyệt đối.
NO_THRESHOLD_REASONS: dict[str, str] = {
    "context_precision": (
        "ADR-0010: chẩn đoán Bằng chứng sau Bước cấu trúc pháp lý, bắt buộc đo nhưng không có ngưỡng phát hành"
    ),
    "context_recall": (
        "ADR-0010: chẩn đoán Bằng chứng sau Bước cấu trúc pháp lý, bắt buộc đo nhưng không có ngưỡng phát hành"
    ),
    "mrr_at_10": "ADR-0010: so chênh lệch có cặp trên cùng tập ca (ablation), không có ngưỡng tuyệt đối",
    "ndcg_at_10": "ADR-0010: so chênh lệch có cặp trên cùng tập ca (ablation), không có ngưỡng tuyệt đối",
}


def threshold_for(metric: str) -> Threshold | None:
    return THRESHOLDS.get(metric)
