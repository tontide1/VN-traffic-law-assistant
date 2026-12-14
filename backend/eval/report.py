"""Tổng hợp 13 độ đo + `Answerability Rate` và xuất báo cáo P7 (ADR-0010).

Báo cáo phân biệt rõ `pass` / `fail` / `incomplete`. Thiếu dữ liệu (ca lỗi, chưa chạy giám
khảo, thiếu trace/chi phí) ⇒ `incomplete`; chỉ lần chạy `e2e` đủ toàn bộ Golden Set mới có
thể `pass`. Vi phạm cổng bãi bỏ đã quan sát thì `fail` ngay, kể cả khi phần còn lại thiếu.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from eval import metrics
from eval.results import CaseRun
from eval.schema import GoldenCase
from eval.thresholds import NO_THRESHOLD_REASONS, Threshold, threshold_for

MetricStatus = Literal["pass", "fail", "incomplete", "not-applicable", "no-threshold"]
Verdict = Literal["pass", "fail", "incomplete"]

# Ngưỡng phát hành (ADR-0010): 6 độ đo nghiệm thu + Answerability.
ACCEPTANCE_METRICS = (
    "answer_correctness_macro",
    "faithfulness",
    "citation_precision_macro",
    "citation_recall_macro",
    "abstention_ood",
    "recall_at_10",
)
# Chẩn đoán Bằng chứng sau Bước cấu trúc: bắt buộc đo, không có ngưỡng tuyệt đối.
CONTEXT_METRICS = ("context_precision", "context_recall")
OPS_METRICS = ("e2e_p95_ms", "cost_per_question_usd")
GATE_METRICS = ("repealed_citation_count",)
# Ablation: so chênh lệch có cặp giữa các cấu hình, không có ngưỡng tuyệt đối.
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
    golden_set_total: int
    judge_model: str | None
    metrics: tuple[MetricValue, ...]
    online_cost_usd: float | None = None
    judge_cost_usd: float | None = None
    execution_blocker: str | None = None
    failures: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()

    def by_name(self, name: str) -> MetricValue:
        for metric in self.metrics:
            if metric.name == name:
                return metric
        raise KeyError(name)

    @property
    def eval_cost_usd(self) -> float | None:
        if self.online_cost_usd is None or self.judge_cost_usd is None:
            return None
        return self.online_cost_usd + self.judge_cost_usd

    @property
    def release_blockers(self) -> tuple[str, ...]:
        """Điều kiện *hình thức* để một lần chạy được dùng nghiệm thu P7 (ADR-0010)."""
        blockers: list[str] = []
        if self.mode != "e2e":
            blockers.append(f"mode `{self.mode}` không phải lần chạy `e2e` đầy đủ")
        if self.golden_set_size != self.golden_set_total:
            blockers.append(f"chỉ chạy {self.golden_set_size}/{self.golden_set_total} ca của Golden Set")
        if not self.judge_model:
            blockers.append("chưa cấu hình model giám khảo độc lập")
        if self.execution_blocker:
            blockers.append(self.execution_blocker)
        return tuple(blockers)

    @property
    def verdict(self) -> Verdict:
        # Vi phạm đã quan sát thắng mọi trạng thái thiếu dữ liệu (ADR-0010).
        if any(metric.status == "fail" for metric in self.metrics):
            return "fail"
        required = [self.by_name(name) for name in REQUIRED_METRICS]
        if any(metric.status in {"incomplete", "not-applicable"} for metric in required):
            return "incomplete"
        if self.release_blockers:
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
    if threshold.comparator == "gt":
        # So giá trị chưa làm tròn: đúng bằng ngưỡng là không đạt (ADR-0010, Recall@10).
        return "pass" if value > threshold.value else "fail"  # type: ignore[operator]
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


def _judge_values(runs: Mapping[str, CaseRun], cases: Sequence[GoldenCase], kind: str) -> list[float | None]:
    """Giá trị giám khảo trên **lượt cuối**; bỏ ca không áp dụng khỏi mẫu số thay vì tính 0."""
    values: list[float | None] = []
    for case in cases:
        if not case.is_answerable or (kind == "faithfulness" and case.expected.evidence == "metadata_only"):
            continue
        run = runs.get(case.id)
        if run is None or run.failed:
            values.append(None)
            continue
        if not run.answered:
            if kind == "correctness":
                # Từ chối nhầm ca trả lời được: tính 0 cho Answer Correctness (ADR-0010).
                values.append(0.0)
            continue
        if run.judge is None or (kind == "faithfulness" and not run.evidence):
            values.append(None)
        else:
            values.append(getattr(run.judge, kind))
    return values


def _retrieval_values(runs: Mapping[str, CaseRun], cases: Sequence[GoldenCase], kind: str) -> list[float | None]:
    values: list[float | None] = []
    for case in cases:
        if not case.is_answerable or case.expected.evidence != "chunks":
            continue
        run = runs.get(case.id)
        if run is None or run.failed:
            values.append(None)
            continue
        gold = case.expected.gold_chunk_ids
        ranked = run.ranked_candidates
        if ranked is None:
            # Thiếu dữ liệu thứ hạng khác danh sách rỗng đã quan sát (ADR-0010).
            values.append(None)
            continue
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
        if run is None or run.failed:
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
        if run is None or run.failed:
            values.append(None)
            continue
        # Lượt không có văn bản trả lời (từ chối thật) đã phản ánh ở Answerability + Correctness 0.
        if not run.answered or not run.answer_text.strip():
            continue
        gold = case.expected.gold_chunk_ids
        if kind == "precision":
            values.append(metrics.citation_precision(run.cited_chunk_ids, gold))
        else:
            values.append(metrics.citation_recall(run.cited_chunk_ids, gold))
    return values


def _abstention_value(runs: Mapping[str, CaseRun], cases: Sequence[GoldenCase]) -> MetricValue:
    abstained, total = metrics.abstention(runs, cases)
    measured = sum(
        1 for case in cases if case.expected.abstain and (run := runs.get(case.id)) is not None and not run.failed
    )
    value = abstained / total if total and measured == total else None
    threshold = threshold_for("abstention_ood")
    return MetricValue(
        name="abstention_ood",
        value=value,
        applicable=total,
        measured=measured,
        status=_status_for(value, measured, total, threshold),
        threshold=threshold,
        note="lượt `error`/`budget` không tính là từ chối đúng (ADR-0010)",
    )


def _answerability_value(runs: Mapping[str, CaseRun], cases: Sequence[GoldenCase]) -> MetricValue:
    answered, total = metrics.answerability(runs, cases)
    measured = sum(
        1
        for case in cases
        if case.is_answerable and (run := runs.get(case.id)) is not None and not run.failed
    )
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
    measured = sum(1 for case in cases if (run := runs.get(case.id)) is not None and not run.failed)
    hits = 0
    offenders: list[str] = []
    for case in cases:
        run = runs.get(case.id)
        if run is None:
            continue
        # Không bỏ qua ca lỗi: câu trả lời đã phát ở lượt trước vẫn là vi phạm đã quan sát.
        case_hits = metrics.repealed_citation_hits(case, run)
        if case_hits:
            hits += 1
            offenders.append(f"{case.id}:{','.join(case_hits)}")
    threshold = threshold_for("repealed_citation_count")
    if hits:
        # Vi phạm đã quan sát ⇒ trượt cổng, kể cả khi lần chạy thiếu dữ liệu ở ca khác.
        value: float | None = float(hits)
        status = "fail"
    else:
        value = 0.0 if measured == len(cases) and cases else None
        status = _status_for(value, measured, len(cases), threshold)
    return MetricValue(
        name="repealed_citation_count",
        value=value,
        applicable=len(cases),
        measured=measured,
        status=status,
        threshold=threshold,
        note="; ".join(offenders) if offenders else "",
    )


def _ops_metrics(runs: Mapping[str, CaseRun], expected_turns: int) -> tuple[MetricValue, MetricValue]:
    # Đo trên **mọi** Lượt hỏi của Golden Set, kể cả lượt giữa; thiếu lượt ⇒ incomplete.
    turns = [turn for run in runs.values() for turn in run.turn_views()]
    applicable = max(len(turns), expected_turns)
    latencies = [float(turn.latency_ms) for turn in turns if turn.latency_ms is not None]
    costs = [turn.cost_usd for turn in turns if turn.cost_usd is not None]

    p95 = metrics.percentile(latencies, 0.95)
    p95_metric = MetricValue(
        name="e2e_p95_ms",
        value=p95,
        applicable=applicable,
        measured=len(latencies),
        status=_status_for(p95, len(latencies), applicable, threshold_for("e2e_p95_ms")),
        threshold=threshold_for("e2e_p95_ms"),
        detail={"p50_ms": round(metrics.percentile(latencies, 0.50) or 0.0, 1)},
    )

    mean_cost = metrics.mean_or_none(costs)
    cost_metric = MetricValue(
        name="cost_per_question_usd",
        value=mean_cost,
        applicable=applicable,
        measured=len(costs),
        status=_status_for(mean_cost, len(costs), applicable, threshold_for("cost_per_question_usd")),
        threshold=threshold_for("cost_per_question_usd"),
        note="chỉ tính chi phí pipeline từ `traces`, không tính lệnh chấm giám khảo",
        detail={"p95_usd": round(metrics.percentile(costs, 0.95) or 0.0, 6)},
    )
    return p95_metric, cost_metric


def _sum_or_none(values: Sequence[float | None]) -> float | None:
    if any(value is None for value in values):
        return None
    return sum(value for value in values if value is not None)


def _cost_split(runs: Mapping[str, CaseRun]) -> tuple[float | None, float | None]:
    online = [turn.cost_usd for run in runs.values() for turn in run.turn_views()]
    judge = [run.judge_cost_usd for run in runs.values() if run.judge_billed]
    return _sum_or_none(online), _sum_or_none(judge)


def _diagnostic_notes(runs: Mapping[str, CaseRun], cases: Sequence[GoldenCase]) -> list[str]:
    notes: list[str] = []
    refusals = [
        f"{case.id}:{runs[case.id].refusal_reason or 'khong_ro'}"
        for case in cases
        if case.is_answerable
        and (run := runs.get(case.id)) is not None
        and run.is_genuine_refusal
    ]
    if refusals:
        notes.append(f"Từ chối ở ca trả lời được ({len(refusals)}): " + ", ".join(refusals))

    failures = [
        f"{case.id}:{runs[case.id].error or runs[case.id].status}"
        for case in cases
        if (run := runs.get(case.id)) is not None and run.failed
    ]
    if failures:
        notes.append("Ca lỗi đo (provider/hạ tầng/thiếu trace/ngân sách): " + ", ".join(failures))

    warnings = Counter(code for run in runs.values() for code in run.warnings)
    if warnings:
        notes.append("Cảnh báo đã phát: " + ", ".join(f"{code} x{count}" for code, count in sorted(warnings.items())))

    judged_errors = [f"{case_id}:{run.judge_error}" for case_id, run in runs.items() if run.judge_error]
    if judged_errors:
        notes.append("Chấm lỗi (chi phí vẫn được tính): " + "; ".join(judged_errors))

    captured = [run for run in runs.values() if run.ranked_candidates is not None]
    if captured:
        fallback = sum(1 for run in captured if run.ranking_source == "rrf")
        notes.append(
            f"Thứ hạng trước Bước cấu trúc: {len(captured)} ca có dữ liệu, RRF fallback {fallback}/{len(captured)}"
        )
    ranked_chunk_cases = [case for case in cases if case.is_answerable and case.expected.evidence == "chunks"]
    missing = sum(
        1
        for case in ranked_chunk_cases
        if (run := runs.get(case.id)) is not None and run.ranked_candidates is None
    )
    if missing:
        notes.append(
            f"Thiếu dữ liệu thứ hạng ở {missing} ca có nhãn chunk (kiểm `EVAL_TRACE_RANKING` và trace đã chốt sổ)."
        )
    return notes


def build_report(
    cases: Sequence[GoldenCase],
    runs: Mapping[str, CaseRun],
    *,
    mode: str,
    config_name: str,
    pipeline_sha256: str,
    corpus_dataset_version: str,
    judge_model: str | None,
    golden_set_total: int | None = None,
    execution_blocker: str | None = None,
    extra_notes: Sequence[str] = (),
) -> EvalReport:
    p95_metric, cost_metric = _ops_metrics(runs, sum(len(case.turns) for case in cases))
    online_cost, judge_cost = _cost_split(runs)
    built = (
        _mean_metric("answer_correctness_macro", _judge_values(runs, cases, "correctness")),
        _mean_metric("faithfulness", _judge_values(runs, cases, "faithfulness")),
        _mean_metric("citation_precision_macro", _citation_values(runs, cases, "precision")),
        _mean_metric("citation_recall_macro", _citation_values(runs, cases, "recall")),
        _abstention_value(runs, cases),
        _mean_metric("recall_at_10", _retrieval_values(runs, cases, "recall")),
        _answerability_value(runs, cases if mode == "e2e" else ()),
        _mean_metric("context_precision", _context_values(runs, cases, "precision")),
        _mean_metric("context_recall", _context_values(runs, cases, "recall")),
        p95_metric,
        cost_metric,
        _gate_value(runs, cases if mode == "e2e" else ()),
        _mean_metric("mrr_at_10", _retrieval_values(runs, cases, "mrr")),
        _mean_metric("ndcg_at_10", _retrieval_values(runs, cases, "ndcg")),
    )
    failures = tuple(f"{metric.name}={metric.value}" for metric in built if metric.status == "fail")
    notes = [*extra_notes, *_diagnostic_notes(runs, cases)]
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
        golden_set_total=len(cases) if golden_set_total is None else golden_set_total,
        judge_model=judge_model,
        metrics=built,
        online_cost_usd=online_cost,
        judge_cost_usd=judge_cost,
        execution_blocker=execution_blocker,
        failures=failures,
        notes=tuple(notes),
    )


def _fmt(value: float | None) -> str:
    if value is None:
        return "—"
    if abs(value) >= 100:
        return f"{value:.1f}"
    return f"{value:.4f}"


def _fmt_usd(value: float | None) -> str:
    return "không xác định" if value is None else f"${value:.4f}"


def render_markdown(report: EvalReport) -> str:
    lines = [
        f"# Báo cáo đánh giá P7 — mode `{report.mode}` / config `{report.config_name}`",
        "",
        f"- Golden Set: **{report.golden_set_size}/{report.golden_set_total} ca**",
        f"- Corpus: `{report.corpus_dataset_version}`",
        f"- `pipeline.toml` sha256: `{report.pipeline_sha256}`",
        f"- Giám khảo: `{report.judge_model or 'chưa cấu hình'}`",
        f"- Chi phí online (pipeline): {_fmt_usd(report.online_cost_usd)}",
        f"- Chi phí giám khảo: {_fmt_usd(report.judge_cost_usd)}",
        f"- Tổng chi phí eval: {_fmt_usd(report.eval_cost_usd)}",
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
    if report.release_blockers:
        lines.extend(
            ["", "## Chưa đủ điều kiện nghiệm thu P7", "", *(f"- {item}" for item in report.release_blockers)]
        )
    if report.notes:
        lines.extend(["", "## Ghi chú", "", *(f"- {item}" for item in report.notes)])
    return "\n".join(lines) + "\n"
