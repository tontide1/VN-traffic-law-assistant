"""Chấm điểm P7 theo ADR-0010: ngưỡng, phủ dữ liệu, cổng bãi bỏ và hạch toán chi phí."""

from __future__ import annotations

import asyncio

import pytest
from eval import metrics
from eval.judge import JudgeError, LLMJudge, parse_judge_payload, resolve_judge_model
from eval.report import build_report, render_markdown
from eval.results import BUDGET_REFUSAL_REASON, CaseRun, EvidenceRef, JudgeScore, TurnRun
from eval.schema import LEGAL_AS_OF, GoldenCase, parse_case
from eval.spend import SpendLedger

from traffic_law_chatbot.providers.openrouter import ProviderError
from traffic_law_chatbot.providers.ports import LLMResult

ANSWER_CASE = "EVAL-ANSWER"
OOD_CASE = "EVAL-OOD"
GOLD = "doc:Điều6.Khoản3"
REPEALED = "doc:Điều5"


def make_case(
    case_id: str,
    *,
    ood: bool = False,
    allows_repealed: bool = False,
    evidence: str = "chunks",
    gold: tuple[str, ...] | None = None,
    turns: int = 1,
) -> GoldenCase:
    gold_ids = [] if ood or evidence == "metadata_only" else list(gold or (GOLD,))
    expected: dict[str, object] = {
        "status": "refusal" if ood else "answer",
        "abstain": ood,
        "evidence": evidence,
        "answer_points": [] if ood else ["phạt tiền từ 800.000 đồng đến 1.000.000 đồng"],
        "gold_chunk_ids": gold_ids,
        "gold_provision_ids": gold_ids,
        "allows_repealed_citation": allows_repealed,
    }
    return parse_case(
        {
            "id": case_id,
            "group": "ood" if ood else ("nhieu_luot" if turns > 1 else "muc_phat"),
            "turns": [f"câu hỏi {index}?" for index in range(1, turns + 1)],
            "expected": expected,
            "legal_as_of": LEGAL_AS_OF,
        }
    )


def answer_run(
    *,
    cited: tuple[str, ...] = (GOLD,),
    hieu_luc: str = "con_hieu_luc",
    ranked: tuple[str, ...] | None = (GOLD, "doc:khác"),
    evidence: tuple[EvidenceRef, ...] | None = None,
    judge: JudgeScore | None = None,
) -> CaseRun:
    return CaseRun(
        case_id=ANSWER_CASE,
        mode="e2e",
        status="answer",
        ranked_candidates=ranked,
        evidence=evidence if evidence is not None else (EvidenceRef(chunk_id=GOLD, n=1, hieu_luc=hieu_luc),),  # type: ignore[arg-type]
        cited_chunk_ids=cited,
        answer_text="Phạt tiền từ 800.000 đồng đến 1.000.000 đồng [1].",
        latency_ms=4200,
        cost_usd=0.002,
        judge=judge or JudgeScore(correctness=1.0, faithfulness=1.0, model="independent/model"),
    )


def refusal_run(case_id: str = OOD_CASE) -> CaseRun:
    return CaseRun(case_id=case_id, mode="e2e", status="refusal", latency_ms=900, cost_usd=0.0004)


def build(runs: dict[str, CaseRun], cases: list[GoldenCase], *, golden_set_total: int | None = None):
    return build_report(
        cases,
        runs,
        mode="e2e",
        config_name="baseline",
        pipeline_sha256="0" * 64,
        corpus_dataset_version="test",
        judge_model="independent/model",
        golden_set_total=golden_set_total,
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


def test_complete_full_runs_pass_with_adr_thresholds() -> None:
    cases = [make_case(ANSWER_CASE), make_case(OOD_CASE, ood=True)]
    report = build({ANSWER_CASE: answer_run(), OOD_CASE: refusal_run()}, cases)

    assert report.verdict == "pass"
    assert report.by_name("recall_at_10").threshold is not None
    assert report.by_name("recall_at_10").threshold.comparator == "gt"
    assert report.by_name("faithfulness").status == "pass"
    # Bốn độ đo chẩn đoán vẫn không có ngưỡng tuyệt đối.
    for name in ("context_precision", "context_recall", "mrr_at_10", "ndcg_at_10"):
        assert report.by_name(name).status == "no-threshold"
    assert "ADR-0010" in render_markdown(report)


def test_recall_at_10_is_strictly_above_080_on_unrounded_value() -> None:
    gold = tuple(f"doc:Điều{index}" for index in range(1, 6))
    case = make_case(ANSWER_CASE, gold=gold)
    # 4/5 = 0.8 chưa làm tròn ⇒ đúng bằng ngưỡng nên KHÔNG đạt.
    exactly = answer_run(ranked=gold[:4])
    report = build({ANSWER_CASE: exactly}, [case])
    recall = report.by_name("recall_at_10")
    assert recall.value == 0.8
    assert recall.status == "fail"
    assert report.verdict == "fail"

    # 5/6 ≈ 0.8333 > 0.80 ⇒ đạt.
    gold6 = (*gold, "doc:Điều6")
    above = build({ANSWER_CASE: answer_run(ranked=gold)}, [make_case(ANSWER_CASE, gold=gold6)])
    assert above.by_name("recall_at_10").value == pytest.approx(5 / 6)
    assert above.by_name("recall_at_10").status == "pass"


def test_partial_run_cannot_pass_release() -> None:
    cases = [make_case(ANSWER_CASE), make_case(OOD_CASE, ood=True)]
    complete = build({ANSWER_CASE: answer_run(), OOD_CASE: refusal_run()}, cases)
    assert complete.verdict == "pass"

    truncated = build({ANSWER_CASE: answer_run(), OOD_CASE: refusal_run()}, cases, golden_set_total=3)
    assert truncated.verdict == "incomplete"
    assert any("2/3" in blocker for blocker in truncated.release_blockers)

    # Chế độ `retrieval` hoặc thiếu giám khảo cũng không đủ điều kiện nghiệm thu.
    no_judge = build_report(
        cases,
        {ANSWER_CASE: answer_run(), OOD_CASE: refusal_run()},
        mode="e2e",
        config_name="baseline",
        pipeline_sha256="0" * 64,
        corpus_dataset_version="test",
        judge_model=None,
    )
    assert no_judge.verdict == "incomplete"


def test_failed_case_never_counts_as_pass() -> None:
    cases = [make_case(ANSWER_CASE), make_case(OOD_CASE, ood=True)]
    broken = CaseRun(case_id=ANSWER_CASE, mode="e2e", status="error", error="TimeoutError: hết giờ")
    report = build({ANSWER_CASE: broken, OOD_CASE: refusal_run()}, cases)
    assert report.verdict == "incomplete"
    assert report.by_name("answerability_rate").status == "incomplete"
    assert report.by_name("answer_correctness_macro").value is None


def test_observed_repealed_citation_fails_even_on_incomplete_run() -> None:
    cases = [make_case(ANSWER_CASE), make_case(OOD_CASE, ood=True)]
    run = answer_run(hieu_luc="bi_bai_bo")
    assert metrics.repealed_citation_hits(cases[0], run) == [GOLD]
    # Ca ngoài phạm vi vẫn có thể trả lời sai và trích điều khoản bãi bỏ.
    report = build({OOD_CASE: run}, cases)
    assert report.verdict == "fail"
    gate = report.by_name("repealed_citation_count")
    assert gate.value == 1.0
    assert (gate.measured, gate.applicable) == (1, 2)
    assert gate.status == "fail"
    assert OOD_CASE in gate.note


def test_repealed_citation_in_middle_turn_is_observed() -> None:
    case = make_case(ANSWER_CASE, turns=2)
    turns = (
        TurnRun(
            status="answer",
            evidence=(EvidenceRef(chunk_id=REPEALED, n=1, hieu_luc="bi_bai_bo"),),
            cited_chunk_ids=(REPEALED,),
            answer_text="Theo quy định cũ [1].",
            latency_ms=1000,
            cost_usd=0.001,
        ),
        TurnRun(
            status="answer",
            evidence=(EvidenceRef(chunk_id=GOLD, n=1),),
            cited_chunk_ids=(GOLD,),
            answer_text="Theo quy định hiện hành [1].",
            latency_ms=2000,
            cost_usd=0.001,
            ranked_candidates=(GOLD,),
        ),
    )
    run = CaseRun(
        case_id=ANSWER_CASE,
        mode="e2e",
        status="answer",
        ranked_candidates=(GOLD,),
        evidence=turns[-1].evidence,
        cited_chunk_ids=(GOLD,),
        answer_text=turns[-1].answer_text,
        latency_ms=2000,
        cost_usd=0.002,
        judge=JudgeScore(correctness=1.0, faithfulness=1.0),
        turns=turns,
    )
    report = build({ANSWER_CASE: run}, [case])
    assert report.by_name("repealed_citation_count").status == "fail"
    # Chi phí/độ trễ đo trên cả hai lượt, không chỉ lượt cuối.
    assert report.by_name("cost_per_question_usd").measured == 2
    assert report.by_name("e2e_p95_ms").measured == 2

    # Lượt giữa đã phát vi phạm rồi lượt sau lỗi: vẫn là vi phạm đã quan sát.
    failed_later = CaseRun(
        case_id=ANSWER_CASE,
        mode="e2e",
        status="error",
        error="ProviderError: loi_sinh",
        turns=(turns[0], TurnRun(status="error", error="ProviderError: loi_sinh")),
    )
    assert build({ANSWER_CASE: failed_later}, [case]).by_name("repealed_citation_count").status == "fail"


def test_multi_turn_cost_unknown_is_incomplete_and_cost_split_is_separate() -> None:
    case = make_case(ANSWER_CASE, turns=2)
    turns = (
        TurnRun(status="answer", latency_ms=1000, cost_usd=0.001),
        TurnRun(status="answer", latency_ms=1000, cost_usd=None),
    )
    run = CaseRun(
        case_id=ANSWER_CASE,
        mode="e2e",
        status="answer",
        ranked_candidates=(GOLD,),
        evidence=(EvidenceRef(chunk_id=GOLD, n=1),),
        cited_chunk_ids=(GOLD,),
        answer_text="Trả lời [1].",
        latency_ms=1000,
        cost_usd=None,
        judge=JudgeScore(correctness=1.0, faithfulness=1.0),
        judge_cost_usd=0.02,
        turns=turns,
    )
    report = build({ANSWER_CASE: run}, [case])
    cost = report.by_name("cost_per_question_usd")
    assert (cost.measured, cost.applicable) == (1, 2)
    assert cost.status == "incomplete"
    assert report.online_cost_usd is None
    assert report.judge_cost_usd == pytest.approx(0.02)
    assert report.eval_cost_usd is None


def test_abstention_does_not_accept_error_or_budget_as_refusal() -> None:
    cases = [make_case(ANSWER_CASE), make_case(OOD_CASE, ood=True)]
    for broken in (
        CaseRun(case_id=OOD_CASE, mode="e2e", status="error", error="ProviderError: loi_sinh"),
        CaseRun(case_id=OOD_CASE, mode="e2e", status="budget", refusal_reason=BUDGET_REFUSAL_REASON),
    ):
        report = build({ANSWER_CASE: answer_run(), OOD_CASE: broken}, cases)
        abstention = report.by_name("abstention_ood")
        assert (abstention.measured, abstention.applicable) == (0, 1)
        assert abstention.status == "incomplete"
        assert report.verdict == "incomplete"


def test_in_domain_refusal_scores_zero_correctness_and_reduces_answerability() -> None:
    cases = [make_case(ANSWER_CASE)]
    run = CaseRun(case_id=ANSWER_CASE, mode="e2e", status="refusal", refusal_reason="khong_dat_cong")
    report = build({ANSWER_CASE: run}, cases)
    correctness = report.by_name("answer_correctness_macro")
    assert correctness.value == 0.0
    assert (correctness.measured, correctness.applicable) == (1, 1)
    assert report.by_name("answerability_rate").value == 0.0
    # Không chấm Faithfulness như thể đã có Đoạn trích.
    assert report.by_name("faithfulness").applicable == 0


def test_metadata_only_case_does_not_get_faithfulness_denominator() -> None:
    metadata_case = make_case("EVAL-METADATA", evidence="metadata_only")
    cases = [make_case(ANSWER_CASE), metadata_case]
    metadata_run = CaseRun(
        case_id="EVAL-METADATA",
        mode="e2e",
        status="answer",
        answer_text="Nghị định đã bị bãi bỏ.",
        latency_ms=800,
        cost_usd=0.0001,
        judge=JudgeScore(correctness=1.0, faithfulness=1.0),
    )
    report = build({ANSWER_CASE: answer_run(), "EVAL-METADATA": metadata_run}, cases)
    assert report.by_name("answer_correctness_macro").measured == 2
    assert report.by_name("faithfulness").measured == 1
    assert report.by_name("faithfulness").status == "pass"


def test_ranking_missing_is_incomplete_but_observed_empty_is_not() -> None:
    case = make_case(ANSWER_CASE)
    missing = answer_run(ranked=None)
    report = build({ANSWER_CASE: missing}, [case])
    assert report.by_name("recall_at_10").value is None
    assert report.by_name("recall_at_10").status == "incomplete"
    assert any("Thiếu dữ liệu thứ hạng" in note for note in report.notes)

    empty = answer_run(ranked=())
    report_empty = build({ANSWER_CASE: empty}, [case])
    assert report_empty.by_name("recall_at_10").value == 0.0
    assert report_empty.by_name("recall_at_10").status == "fail"


def test_saturated_metric_is_reported_as_note() -> None:
    cases = [make_case(ANSWER_CASE), make_case(OOD_CASE, ood=True)]
    report = build({ANSWER_CASE: answer_run(), OOD_CASE: refusal_run()}, cases)
    assert any("bão hoà" in note for note in report.notes)
    markdown = render_markdown(report)
    assert "Verdict: `pass`" in markdown
    assert "ADR-0010" in markdown


def test_refusal_and_warning_details_are_captured_for_diagnosis() -> None:
    cases = [make_case(ANSWER_CASE)]
    run = answer_run()
    run = CaseRun(
        case_id=run.case_id,
        mode="e2e",
        status="answer_warning",
        ranked_candidates=run.ranked_candidates,
        evidence=run.evidence,
        cited_chunk_ids=run.cited_chunk_ids,
        answer_text=run.answer_text,
        latency_ms=run.latency_ms,
        cost_usd=run.cost_usd,
        judge=run.judge,
        warnings=("loi:thieu_trich_dan", "degraded:rerank_khong_kha_dung"),
    )
    report = build({ANSWER_CASE: run}, cases)
    assert any("loi:thieu_trich_dan" in note for note in report.notes)
    assert any("degraded:rerank_khong_kha_dung" in note for note in report.notes)


def test_judge_model_must_be_independent_and_explicit() -> None:
    assert resolve_judge_model("anthropic/claude-sonnet-4.5") == "anthropic/claude-sonnet-4.5"
    with pytest.raises(JudgeError):
        resolve_judge_model(None)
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


class _FixedLLM:
    """Fake `LLMClient`: trả văn bản cố định kèm chi phí, hoặc ném `ProviderError`."""

    def __init__(self, text: str, *, cost_usd: float = 0.0, cost_unknown: bool = False, error: Exception | None = None):
        self._text = text
        self._cost_usd = cost_usd
        self._cost_unknown = cost_unknown
        self._error = error

    async def complete(self, messages, **kwargs):
        if self._error is not None:
            raise self._error
        return LLMResult(text=self._text, cost_usd=self._cost_usd, cost_unknown=self._cost_unknown)


def test_invalid_judge_score_still_billed() -> None:
    case = make_case(ANSWER_CASE)
    judge = LLMJudge(_FixedLLM("không phải JSON", cost_usd=0.011), "anthropic/claude-sonnet-4.5")
    outcome = asyncio.run(judge.evaluate(case, answer_run()))
    assert outcome.score is None
    assert outcome.error is not None
    assert outcome.cost_usd == pytest.approx(0.011)

    ledger = SpendLedger(limit_usd=0.5, chat_reserve_usd=0.005, judge_reserve_usd=0.02)
    ledger.record_judge(outcome.cost_usd)
    assert ledger.judge_usd == pytest.approx(0.011)
    assert ledger.online_usd == 0.0


def test_judge_provider_error_propagates_and_unknown_cost_halts() -> None:
    case = make_case(ANSWER_CASE)
    judge = LLMJudge(_FixedLLM("", error=ProviderError("loi_sinh")), "anthropic/claude-sonnet-4.5")
    with pytest.raises(ProviderError):
        asyncio.run(judge.evaluate(case, answer_run()))

    unknown = asyncio.run(
        LLMJudge(_FixedLLM("{}", cost_unknown=True), "anthropic/claude-sonnet-4.5").evaluate(case, answer_run())
    )
    assert unknown.cost_usd is None
    ledger = SpendLedger(limit_usd=0.5, chat_reserve_usd=0.005, judge_reserve_usd=0.02)
    ledger.record_judge(unknown.cost_usd)
    assert ledger.halted


def test_spend_ledger_checks_reserve_before_each_paid_call() -> None:
    ledger = SpendLedger(limit_usd=0.02, chat_reserve_usd=0.005, judge_reserve_usd=0.02)
    assert ledger.can_start_judge()  # còn đúng 0.02 dự phòng
    assert ledger.can_start_chat()
    ledger.record_online(0.001)
    assert not ledger.can_start_judge()
    assert ledger.halt_reason is not None

    chat_ledger = SpendLedger(limit_usd=0.01, chat_reserve_usd=0.005, judge_reserve_usd=0.02)
    chat_ledger.record_online(0.006)
    assert not chat_ledger.can_start_chat()
    assert chat_ledger.total_usd == pytest.approx(0.006)


def test_live_run_requires_explicit_budget_approval_and_judge(monkeypatch: pytest.MonkeyPatch) -> None:
    from eval.cli import main

    # Không có `--allow-paid`: từ chối trước khi chạm mạng/DB.
    assert main(["e2e", "--base-url", "http://127.0.0.1:1"]) == 2
    # Có `--allow-paid` nhưng thiếu trần chi phí: vẫn từ chối.
    assert main(["e2e", "--base-url", "http://127.0.0.1:1", "--allow-paid"]) == 2
    # Đủ hai điều kiện nhưng thiếu model giám khảo tường minh: vẫn từ chối trước DB.
    monkeypatch.setenv("EVAL_JUDGE_MODEL", "")
    assert main(["e2e", "--base-url", "http://127.0.0.1:1", "--allow-paid", "--max-cost-usd", "1"]) == 2
    monkeypatch.setenv("EVAL_JUDGE_MODEL", "anthropic/claude-sonnet-4.5")
    # Dù có opt-in và model, CLI không chấp nhận trần vô hạn hoặc vượt hạn mức đã duyệt.
    command = ["e2e", "--base-url", "http://127.0.0.1:1", "--allow-paid", "--max-cost-usd"]
    for amount, flags in (("nan", []), ("5.01", []), ("0.51", ["--limit", "12"]), ("0.51", ["--case-id", "MP-01"])):
        assert main([*command, amount, *flags]) == 2


def test_smoke_selection_rejects_invalid_ids_before_running(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    from eval.cli import main

    monkeypatch.setenv("EVAL_JUDGE_MODEL", "")
    command = ["e2e", "--base-url", "http://127.0.0.1:1", "--allow-paid", "--max-cost-usd", "0.50"]
    invalid_selections = (
        (["--case-id", "ABSENT"], "ID không có trong Golden Set: ABSENT"),
        (["--case-id", "MP-01", "--case-id", "MP-01"], "`--case-id` không được trùng"),
        ([part for n in range(1, 14) for part in ("--case-id", f"MP-{n:02d}")], "smoke chỉ nhận từ 1 đến 12 ca"),
    )
    for flags, message in invalid_selections:
        assert main([*command, *flags]) == 2
        assert message in capsys.readouterr().err

    with pytest.raises(SystemExit) as exc:
        main([*command, "--case-id", "MP-01", "--limit", "1"])
    assert exc.value.code == 2
