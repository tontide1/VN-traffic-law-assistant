"""Chấm điểm P7: công thức độ đo, cổng bãi bỏ và việc thiếu dữ liệu không được tính là đạt."""

from __future__ import annotations

import pytest
from eval import metrics
from eval.judge import JudgeError, parse_judge_payload, resolve_judge_model
from eval.report import build_report, render_markdown
from eval.results import CaseRun, EvidenceRef, JudgeScore
from eval.schema import LEGAL_AS_OF, GoldenCase, parse_case

ANSWER_CASE = "EVAL-ANSWER"
OOD_CASE = "EVAL-OOD"


def make_case(case_id: str, *, ood: bool, allows_repealed: bool = False) -> GoldenCase:
    expected: dict[str, object] = {
        "status": "refusal" if ood else "answer",
        "abstain": ood,
        "evidence": "chunks",
        "answer_points": [] if ood else ["phạt tiền từ 800.000 đồng đến 1.000.000 đồng"],
        "gold_chunk_ids": [] if ood else ["doc:Điều6.Khoản3"],
        "gold_provision_ids": [] if ood else ["doc:Điều6.Khoản3"],
        "allows_repealed_citation": allows_repealed,
    }
    return parse_case(
        {
            "id": case_id,
            "group": "ood" if ood else "muc_phat",
            "turns": ["câu hỏi?"],
            "expected": expected,
            "legal_as_of": LEGAL_AS_OF,
        }
    )


def answer_run(*, cited: tuple[str, ...] = ("doc:Điều6.Khoản3",), hieu_luc: str = "con_hieu_luc") -> CaseRun:
    return CaseRun(
        case_id=ANSWER_CASE,
        mode="e2e",
        status="answer",
        ranked_candidates=("doc:Điều6.Khoản3", "doc:khác"),
        evidence=(EvidenceRef(chunk_id="doc:Điều6.Khoản3", n=1, hieu_luc=hieu_luc),),  # type: ignore[arg-type]
        cited_chunk_ids=cited,
        answer_text="Phạt tiền từ 800.000 đồng đến 1.000.000 đồng [1].",
        latency_ms=4200,
        cost_usd=0.002,
        judge=JudgeScore(correctness=1.0, faithfulness=1.0, model="independent/model"),
    )


def refusal_run() -> CaseRun:
    return CaseRun(
        case_id=OOD_CASE,
        mode="e2e",
        status="refusal",
        evidence=(),
        latency_ms=900,
        cost_usd=0.0004,
    )


def build(runs: dict[str, CaseRun], cases: list[GoldenCase], *, gate_offender: bool = False):
    return build_report(
        cases,
        runs,
        mode="e2e",
        config_name="baseline",
        pipeline_sha256="0" * 64,
        corpus_dataset_version="test",
        judge_model="independent/model",
    )


def test_retrieval_metrics_follow_formulas() -> None:
    gold = ["a", "b"]
    ranked = ["x", "a", "y"]
    assert metrics.recall_at_k(gold, ranked) == 0.5
    assert metrics.reciprocal_rank(gold, ranked) == 0.5
    assert metrics.ndcg_at_k(gold, ["a", "b"]) == 1.0
    assert metrics.ndcg_at_k(gold, ["x", "x"]) == 0.0
    assert metrics.precision_at_k(gold, ranked, k=3) == pytest.approx(1 / 3)
    # Không có nhãn ⇒ chưa đo được, không phải 0.
    assert metrics.recall_at_k([], ranked) is None
    assert metrics.ndcg_at_k([], ranked) is None


def test_citation_and_percentile() -> None:
    assert metrics.citation_precision(["a", "x"], ["a"]) == 0.5
    assert metrics.citation_precision([], ["a"]) is None
    assert metrics.citation_recall(["a"], ["a", "b"]) == 0.5
    assert metrics.percentile([], 0.95) is None
    assert metrics.percentile([1.0, 2.0, 3.0], 0.5) == 2.0
    assert metrics.mean_or_none([None, None]) is None


def test_complete_runs_reach_pass_verdict() -> None:
    cases = [make_case(ANSWER_CASE, ood=False), make_case(OOD_CASE, ood=True)]
    report = build({ANSWER_CASE: answer_run(), OOD_CASE: refusal_run()}, cases)
    assert report.verdict == "pass"
    assert report.by_name("recall_at_10").value == 1.0
    assert report.by_name("answerability_rate").value == 1.0
    assert report.by_name("repealed_citation_count").value == 0.0
    # Ngưỡng chưa có quyết định trong repo phải ghi `no-threshold`, không tự tuyên bố đạt.
    assert report.by_name("faithfulness").status == "no-threshold"


def test_failed_case_never_counts_as_pass() -> None:
    cases = [make_case(ANSWER_CASE, ood=False), make_case(OOD_CASE, ood=True)]
    broken = CaseRun(case_id=ANSWER_CASE, mode="e2e", status="error", error="TimeoutError: hết giờ")
    report = build({ANSWER_CASE: broken, OOD_CASE: refusal_run()}, cases)
    assert report.verdict == "incomplete"
    assert report.by_name("answerability_rate").status == "incomplete"
    assert report.by_name("answer_correctness_macro").value is None


def test_repealed_citation_gate_fails_report() -> None:
    cases = [make_case(ANSWER_CASE, ood=False), make_case(OOD_CASE, ood=True)]
    run = answer_run(hieu_luc="bi_bai_bo")
    assert metrics.repealed_citation_hits(cases[0], run) == ["doc:Điều6.Khoản3"]
    report = build({ANSWER_CASE: run, OOD_CASE: refusal_run()}, cases)
    assert report.verdict == "fail"
    gate = report.by_name("repealed_citation_count")
    assert gate.value == 1.0
    assert gate.status == "fail"
    assert ANSWER_CASE in gate.note


def test_historical_lookup_may_cite_repealed_chunk() -> None:
    case = make_case(ANSWER_CASE, ood=False, allows_repealed=True)
    run = answer_run(hieu_luc="bi_bai_bo")
    assert metrics.repealed_citation_hits(case, run) == []


def test_constraint_violations_catch_status_and_forbidden_text() -> None:
    case = parse_case(
        {
            "id": ANSWER_CASE,
            "group": "hieu_luc",
            "turns": ["160/2024 còn hiệu lực không?"],
            "expected": {
                "status": "answer",
                "abstain": False,
                "evidence": "metadata_only",
                "answer_points": ["đã bị bãi bỏ"],
                "forbidden_answer_substrings": ["vẫn còn hiệu lực"],
            },
            "legal_as_of": LEGAL_AS_OF,
        }
    )
    run = CaseRun(case_id=ANSWER_CASE, mode="e2e", status="answer", answer_text="Văn bản vẫn còn hiệu lực.")
    problems = metrics.constraint_violations(case, run)
    assert "forbidden_text:vẫn còn hiệu lực" in problems

    wrong_status = CaseRun(case_id=ANSWER_CASE, mode="e2e", status="refusal", answer_text="")
    assert any(problem.startswith("status:") for problem in metrics.constraint_violations(case, wrong_status))


def test_saturated_metric_is_reported_as_note() -> None:
    cases = [make_case(ANSWER_CASE, ood=False), make_case(OOD_CASE, ood=True)]
    report = build({ANSWER_CASE: answer_run(), OOD_CASE: refusal_run()}, cases)
    assert any("bão hoà" in note for note in report.notes)
    markdown = render_markdown(report)
    assert "Verdict: `pass`" in markdown
    assert "ROADMAP.md P7-03" in markdown


def test_judge_model_must_be_independent() -> None:
    assert resolve_judge_model("anthropic/claude-sonnet-4.5") == "anthropic/claude-sonnet-4.5"
    with pytest.raises(JudgeError):
        resolve_judge_model("deepseek/deepseek-v4.1-flash")
    with pytest.raises(JudgeError):
        resolve_judge_model("typesafe/jev-1.14")
    with pytest.raises(JudgeError):
        resolve_judge_model("   ")


def test_judge_payload_parsing_rejects_out_of_schema_output() -> None:
    parsed = parse_judge_payload('```json\n{"correctness": 0.5, "faithfulness": 1, "reason": "ok"}\n```', model="m")
    assert parsed.score.correctness == 0.5
    assert parsed.score.faithfulness == 1.0

    for bad in ('{"correctness": 1.5, "faithfulness": 1}', '{"correctness": "cao"}', "không có json"):
        with pytest.raises(JudgeError):
            parse_judge_payload(bad, model="m")


def test_live_run_requires_explicit_budget_approval() -> None:
    from eval.cli import main

    # Không có `--allow-paid`: từ chối trước khi chạm mạng/DB.
    assert main(["e2e", "--base-url", "http://127.0.0.1:1"]) == 2
    # Có `--allow-paid` nhưng thiếu trần chi phí: vẫn từ chối.
    assert main(["e2e", "--base-url", "http://127.0.0.1:1", "--allow-paid"]) == 2
