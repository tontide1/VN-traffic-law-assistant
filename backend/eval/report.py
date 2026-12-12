"""Tổng hợp 13 độ đo + `Answerability Rate` và xuất báo cáo P7.

Báo cáo phân biệt rõ `pass` / `fail` / `incomplete`. Thiếu dữ liệu (ca lỗi, chưa chạy
giám khảo, chưa đo chi phí) ⇒ `incomplete`, không bao giờ `pass`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from eval import metrics
from eval.results import CaseRun
from eval.schema import GoldenCase
from eval.thresholds import NO_THRESHOLD_REASONS, Threshold, threshold_for

MetricStatus = Literal["pass", "fail", "incomplete", "not-applicable", "no-threshold"]
Verdict = Literal["pass", "fail", "incomplete"]

# Thứ tự hiển thị: 6 độ đo nghiệm thu, Answerability, 2 chẩn đoán ngữ cảnh, 2 ràng buộc vận
# hành, cổng nhị phân, 2 độ đo ablation.
ACCEPTANCE_METRICS = (
    "answer_correctness_macro",
    "faithfulness",
    "citation_precision_macro",
    "citation_recall_macro",
    "abstention_ood",
    "recall_at_10",
)
CONTEXT_METRICS = ("context_precision", "context_recall")
OPS_METRICS = ("e2e_p95_ms", "cost_per_question_usd")
GATE_METRICS = ("repealed_citation_count",)
ABLATION_METRICS = ("mrr_at_10", "ndcg_at_10")
REQUIRED_METRICS = (
    *ACCEPTANCE_METRICS,
    "answerability_rate",
    *CONTEXT_METRICS,
    *OPS_METRICS,
    *GATE_METRICS,
    *ABLATION_METRICS,
)

BOUNDED_TO_ONE = {
    "answer_correctness_macro",
    "faithfulness",
    "citation_precision_macro",
    "citation_recall_macro",
    "abstention_ood",
    "recall_at_10",
    "context_precision",
    "context_recall",
    "answerability_rate",
    "mrr_at_10",
    "ndcg_at_10",
}


@dataclass(frozen=True, slots=True)
class MetricValue:
    name: str
    value: float | None
    applicable: int
    measured: int
    status: MetricStatus
    threshold: Threshold | None = None
    note: str = ""
    detail: Mapping[str, float] = field(default_factory=dict)

    @property
    def coverage(self) -> float:
        return self.measured / self.applicable if self.applicable else 0.0

    @property
    def saturated(self) -> bool:
        return self.name in BOUNDED_TO_ONE and self.value is not None and self.value >= 1.0


@dataclass(frozen=True, slots=True)
class EvalReport:
    mode: str
    config_name: str
    pipeline_sha256: str
    corpus_dataset_version: str
    golden_set_size: int
    judge_model: str | None
    metrics: tuple[MetricValue, ...]
    failures: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()

    def by_name(self, name: str) -> MetricValue:
        for metric in self.metrics:
            if metric.name == name:
                return metric
        raise KeyError(name)

    @property
    def verdict(self) -> Verdict:
        if any(metric.status == "fail" for metric in self.metrics):
            return "fail"
        required = [self.by_name(name) for name in REQUIRED_METRICS]
        if any(metric.status in {"incomplete", "not-applicable"} for metric in required):
            return "incomplete"
        return "pass"


def _status_for(value: float | None, measured: int, applicable: int, threshold: Threshold | None) -> MetricStatus:
    if applicable == 0:
        return "not-applicable"
    if value is None or measured < applicable:
        return "incomplete"
    if threshold is None:
        return "no-threshold"
    if threshold.comparator == "min":
        return "pass" if value >= threshold.value else "fail"  # type: ignore[operator]
    if threshold.comparator == "max":
        return "pass" if value <= threshold.value else "fail"  # type: ignore[operator]
    return "pass" if value == threshold.value else "fail"


def _mean_metric(name: str, values: Sequence[float | None], *, note: str = "") -> MetricValue:
    present = [value for value in values if value is not None]
    value = metrics.mean_or_none(present)
    threshold = threshold_for(name)
    status = _status_for(value, len(present), len(values), threshold)
    return MetricValue(
        name=name,
        value=value,
        applicable=len(values),
        measured=len(present),
        status=status,
        threshold=threshold,
        note=note or (NO_THRESHOLD_REASONS.get(name, "") if threshold is None else ""),
    )


def _judge_values(runs: Mapping[str, CaseRun], cases: Sequence[GoldenCase], field_name: str) -> list[float | None]:
    values: list[float | None] = []
    for case in cases:
        if not case.is_answerable:
            continue
        run = runs.get(case.id)
        if run is None or run.error or run.judge is None:
            values.append(None)
        else:
            values.append(getattr(run.judge, field_name))
    return values


def _retrieval_values(runs: Mapping[str, CaseRun], cases: Sequence[GoldenCase], kind: str) -> list[float | None]:
    values: list[float | None] = []
    for case in cases:
        if not case.is_answerable or case.expected.evidence != "chunks":
            continue
        run = runs.get(case.id)
        if run is None or run.error:
            values.append(None)
            continue
        gold = case.expected.gold_chunk_ids
        ranked = run.ranked_candidates
        if kind == "recall":
            values.append(metrics.recall_at_k(gold, ranked))
        elif kind == "mrr":
            values.append(metrics.reciprocal_rank(gold, ranked))
        else:
            values.append(metrics.ndcg_at_k(gold, ranked))
    return values


def _context_values(runs: Mapping[str, CaseRun], cases: Sequence[GoldenCase], kind: str) -> list[float | None]:
    values: list[float | None] = []
    for case in cases:
        if not case.is_answerable or case.expected.evidence != "chunks":
            continue
        run = runs.get(case.id)
        if run is None or run.error:
            values.append(None)
            continue
        evidence_ids = tuple(item.chunk_id for item in run.evidence)
        gold = case.expected.gold_chunk_ids
        if kind == "precision":
            values.append(metrics.precision_at_k(gold, evidence_ids, k=len(evidence_ids) or 1))
        else:
            values.append(metrics.recall_at_k(gold, evidence_ids, k=len(evidence_ids) or 1))
    return values


def _citation_values(runs: Mapping[str, CaseRun], cases: Sequence[GoldenCase], kind: str) -> list[float | None]:
    values: list[float | None] = []
    for case in cases:
        if not case.is_answerable or case.expected.evidence != "chunks":
            continue
        run = runs.get(case.id)
        # Chưa sinh câu trả lời (chế độ `retrieval`) hoặc lượt không có văn bản ⇒ không có gì để chấm trích dẫn.
        if run is None or run.error or not run.answered or not run.answer_text.strip():
            values.append(None)
            continue
        gold = case.expected.gold_chunk_ids
        if kind == "precision":
            values.append(metrics.citation_precision(run.cited_chunk_ids, gold))
        else:
            values.append(metrics.citation_recall(run.cited_chunk_ids, gold))
    return values


def _abstention_value(runs: Mapping[str, CaseRun], cases: Sequence[GoldenCase]) -> MetricValue:
    abstained, total = metrics.abstention(runs, cases)
    measured = sum(1 for case in cases if case.expected.abstain and case.id in runs and not runs[case.id].error)
    value = abstained / total if total and measured == total else None
    threshold = threshold_for("abstention_ood")
    return MetricValue(
        name="abstention_ood",
        value=value,
        applicable=total,
        measured=measured,
        status=_status_for(value, measured, total, threshold),
        threshold=threshold,
        note=NO_THRESHOLD_REASONS["abstention_ood"],
    )


def _answerability_value(runs: Mapping[str, CaseRun], cases: Sequence[GoldenCase]) -> MetricValue:
    answered, total = metrics.answerability(runs, cases)
    measured = sum(1 for case in cases if case.is_answerable and case.id in runs and not runs[case.id].error)
    value = answered / total if total and measured == total else None
    threshold = threshold_for("answerability_rate")
    return MetricValue(
        name="answerability_rate",
        value=value,
        applicable=total,
        measured=measured,
        status=_status_for(value, measured, total, threshold),
        threshold=threshold,
    )


def _gate_value(runs: Mapping[str, CaseRun], cases: Sequence[GoldenCase]) -> MetricValue:
    answerable = [case for case in cases if case.is_answerable]
    measured = sum(1 for case in answerable if case.id in runs and not runs[case.id].error)
    hits = 0
    offenders: list[str] = []
    for case in answerable:
        run = runs.get(case.id)
        if run is None or run.error:
            continue
        case_hits = metrics.repealed_citation_hits(case, run)
        if case_hits:
            hits += 1
            offenders.append(f"{case.id}:{','.join(case_hits)}")
    value = float(hits) if measured == len(answerable) and answerable else None
    threshold = threshold_for("repealed_citation_count")
    return MetricValue(
        name="repealed_citation_count",
        value=value,
        applicable=len(answerable),
        measured=measured,
        status=_status_for(value, measured, len(answerable), threshold),
        threshold=threshold,
        note="; ".join(offenders) if offenders else "",
    )


def _ops_metrics(runs: Mapping[str, CaseRun]) -> tuple[MetricValue, MetricValue]:
    all_runs = list(runs.values())
    latencies = [float(run.latency_ms) for run in all_runs if run.latency_ms is not None]
    costs = [run.cost_usd for run in all_runs if run.cost_usd is not None]

    p95 = metrics.percentile(latencies, 0.95)
    p95_status = _status_for(p95, len(latencies), len(all_runs), threshold_for("e2e_p95_ms"))
    p95_metric = MetricValue(
        name="e2e_p95_ms",
        value=p95,
        applicable=len(all_runs),
        measured=len(latencies),
        status=p95_status,
        threshold=threshold_for("e2e_p95_ms"),
        detail={"p50_ms": round(metrics.percentile(latencies, 0.50) or 0.0, 1)},
    )

    mean_cost = metrics.mean_or_none(costs)
    cost_status = _status_for(mean_cost, len(costs), len(all_runs), threshold_for("cost_per_question_usd"))
    cost_metric = MetricValue(
        name="cost_per_question_usd",
        value=mean_cost,
        applicable=len(all_runs),
        measured=len(costs),
        status=cost_status,
        threshold=threshold_for("cost_per_question_usd"),
        note=NO_THRESHOLD_REASONS["cost_per_question_usd"],
        detail={"p95_usd": round(metrics.percentile(costs, 0.95) or 0.0, 6)},
    )
    return p95_metric, cost_metric


def build_report(
    cases: Sequence[GoldenCase],
    runs: Mapping[str, CaseRun],
    *,
    mode: str,
    config_name: str,
    pipeline_sha256: str,
    corpus_dataset_version: str,
    judge_model: str | None,
    extra_notes: Sequence[str] = (),
) -> EvalReport:
    p95_metric, cost_metric = _ops_metrics(runs)
    built = (
        _mean_metric("answer_correctness_macro", _judge_values(runs, cases, "correctness")),
        _mean_metric("faithfulness", _judge_values(runs, cases, "faithfulness")),
        _mean_metric("citation_precision_macro", _citation_values(runs, cases, "precision")),
        _mean_metric("citation_recall_macro", _citation_values(runs, cases, "recall")),
        _abstention_value(runs, cases),
        _mean_metric("recall_at_10", _retrieval_values(runs, cases, "recall")),
        _answerability_value(runs, cases),
        _mean_metric("context_precision", _context_values(runs, cases, "precision")),
        _mean_metric("context_recall", _context_values(runs, cases, "recall")),
        p95_metric,
        cost_metric,
        _gate_value(runs, cases),
        _mean_metric("mrr_at_10", _retrieval_values(runs, cases, "mrr")),
        _mean_metric("ndcg_at_10", _retrieval_values(runs, cases, "ndcg")),
    )
    failures = tuple(f"{metric.name}={metric.value}" for metric in built if metric.status == "fail")
    notes = list(extra_notes)
    if any(metric.saturated for metric in built):
        notes.append(
            "độ đo bão hoà (đạt 1.0, không còn phân biệt được cấu hình): "
            + ", ".join(metric.name for metric in built if metric.saturated)
        )
    return EvalReport(
        mode=mode,
        config_name=config_name,
        pipeline_sha256=pipeline_sha256,
        corpus_dataset_version=corpus_dataset_version,
        golden_set_size=len(cases),
        judge_model=judge_model,
        metrics=built,
        failures=failures,
        notes=tuple(notes),
    )


def _fmt(value: float | None) -> str:
    if value is None:
        return "—"
    if abs(value) >= 100:
        return f"{value:.1f}"
    return f"{value:.4f}"


def render_markdown(report: EvalReport) -> str:
    lines = [
        f"# Báo cáo đánh giá P7 — mode `{report.mode}` / config `{report.config_name}`",
        "",
        f"- Golden Set: **{report.golden_set_size} ca**",
        f"- Corpus: `{report.corpus_dataset_version}`",
        f"- `pipeline.toml` sha256: `{report.pipeline_sha256}`",
        f"- Giám khảo: `{report.judge_model or 'chưa cấu hình'}`",
        f"- **Verdict: `{report.verdict}`**",
        "",
        "| # | Độ đo | Giá trị | Đo/Áp dụng | Ngưỡng | Nguồn ngưỡng | Trạng thái |",
        "|---|---|---|---|---|---|---|",
    ]
    for index, metric in enumerate(report.metrics, start=1):
        threshold = "—" if metric.threshold is None else f"{metric.threshold.comparator} {metric.threshold.value}"
        source = "—" if metric.threshold is None else metric.threshold.source
        lines.append(
            f"| {index} | `{metric.name}` | {_fmt(metric.value)} | {metric.measured}/{metric.applicable} | "
            f"{threshold} | {source} | {metric.status} |"
        )
    if report.failures:
        lines.extend(["", "## Ngưỡng không đạt", "", *(f"- {item}" for item in report.failures)])
    if report.notes:
        lines.extend(["", "## Ghi chú", "", *(f"- {item}" for item in report.notes)])
    return "\n".join(lines) + "\n"
