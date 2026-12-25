"""Kiểm thử cô lập cho hợp đồng báo cáo harness và cổng chặn chạy live.

Không chạy benchmark, không gọi mạng/DB/LLM.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from eval.copilot.cli import main as cli_main
from eval.copilot.report import (
    CaseResult,
    ReportValidationError,
    build_report_payload,
    merge_batches,
    render_blind_review,
    render_markdown,
    serialize_report,
    validate_report_payload,
)
from eval.copilot.runner import (
    DEFAULT_CONFIG_ID,
    DEFAULT_MODEL,
    HarnessRequest,
    PaidRunNotConfirmed,
    run_harness,
)

CASE_SET_ID = "copilot-eval-30-v1"


def _case(case_id: str, *, passed: bool = True) -> CaseResult:
    return CaseResult(
        case_id=case_id,
        group="periodic_review",
        passed=passed,
        crit_errors=(),
        cost_usd=0.01,
        reserved_usd=0.02,
        duration_ms=12,
        llm_calls=1,
        tool_calls=2,
    )


def _payload(
    cases: list[CaseResult],
    *,
    mode: str = "live",
    completion: str = "complete",
    config_id: str = DEFAULT_CONFIG_ID,
    cases_total: int = 30,
) -> dict[str, object]:
    return build_report_payload(
        mode=mode,  # type: ignore[arg-type]
        completion_status=completion,  # type: ignore[arg-type]
        model=DEFAULT_MODEL,
        config_id=config_id,
        case_set_id=CASE_SET_ID,
        cases_total=cases_total,
        branches={"workflow": list(cases), "agent": list(cases)},
    )


def test_serialized_report_is_ticket05_schema_without_conversion() -> None:
    payload = _payload([_case(f"C{index:02d}") for index in range(1, 31)])
    serialized = serialize_report(payload)
    loaded = __import__("json").loads(serialized)
    assert set(loaded) == {
        "schema_version",
        "mode",
        "status",
        "model",
        "config_id",
        "case_set_id",
        "engines",
    }
    assert set(loaded["engines"]) == {"workflow", "agent"}
    for engine in ("workflow", "agent"):
        branch = loaded["engines"][engine]
        assert set(branch) == {"config_id", "cases"}
        assert branch["config_id"] == DEFAULT_CONFIG_ID
        for case in branch["cases"]:
            assert {"case_id", "passed", "critical_errors", "cost_usd", "duration_ms"} <= set(case)
            assert "crit_errors" not in case
    assert loaded["status"] == "complete"

    minimal = {
        "schema_version": 1,
        "mode": "live",
        "status": "complete",
        "model": DEFAULT_MODEL,
        "config_id": DEFAULT_CONFIG_ID,
        "case_set_id": CASE_SET_ID,
        "engines": {
            engine: {
                "config_id": DEFAULT_CONFIG_ID,
                "cases": [
                    {
                        "case_id": f"C{index:02d}",
                        "passed": True,
                        "critical_errors": [],
                        "cost_usd": 0.0,
                        "duration_ms": 1,
                    }
                    for index in range(1, 31)
                ],
            }
            for engine in ("workflow", "agent")
        },
    }
    validate_report_payload(minimal)
    assert "Báo cáo đối chứng" in render_markdown(minimal)
    assert "Gói chấm mù" in render_blind_review(minimal)


def test_report_cannot_approve_its_own_identity() -> None:
    from eval.copilot.cli import select_report_engine

    payload = _payload([_case(f"C{index:02d}") for index in range(1, 31)], config_id="self-approved")
    assert select_report_engine(payload)["status"] == "pending"


def test_frozen_evidence_only_visible_after_fetch() -> None:
    from eval.copilot.frozen_ports import FrozenOfficialFetcher, FrozenSearchProvider
    from eval.copilot.runner import _Capture, _CaseBinding, _EvalToolbox
    from eval.copilot.schema import DEFAULT_FIXTURES_DIR, load_cases

    case = load_cases()[0]
    binding = _CaseBinding(case, 1, DEFAULT_FIXTURES_DIR)
    assert binding.public_case()["status"] == "open"
    assert binding.evidences_public() == []
    toolbox = _EvalToolbox(binding, FrozenSearchProvider([case]), FrozenOfficialFetcher([case]), _Capture())

    async def scenario() -> None:
        bad = await toolbox.call("search_official", {"query": "raw input"})
        assert not bad.ok
        url = binding.evidence_urls[case.evidence[0].id]
        result = await toolbox.call("fetch_official_doc", {"url": url})
        assert result.ok and result.result["evidence_id"] == 1
        context = await toolbox.call("inspect_case_context", {})
        assert [item["id"] for item in context.result["evidences"]] == [1]
        for _ in range(4):
            assert (await toolbox.call("fetch_official_doc", {"url": url})).ok
        assert (await toolbox.call("fetch_official_doc", {"url": url})).error_code == "fetch_limit_exceeded"

    asyncio.run(scenario())


def test_complete_report_rejects_mismatched_branch_ids_and_accepts_incomplete() -> None:
    left = [_case("C01")]
    right = [_case("C02")]
    with pytest.raises(ReportValidationError, match="cùng tập ID"):
        build_report_payload(
            mode="live",
            completion_status="complete",
            model=DEFAULT_MODEL,
            config_id=DEFAULT_CONFIG_ID,
            case_set_id=CASE_SET_ID,
            cases_total=30,
            branches={"workflow": left, "agent": right},
        )
    incomplete = build_report_payload(
        mode="live",
        completion_status="incomplete_budget",
        model=DEFAULT_MODEL,
        config_id=DEFAULT_CONFIG_ID,
        case_set_id=CASE_SET_ID,
        cases_total=30,
        branches={"workflow": left, "agent": []},
    )
    validate_report_payload(incomplete)
    assert incomplete["status"] == "incomplete_budget"
    assert incomplete["engines"]["agent"]["cases"] == []


def test_validate_rejects_unknown_crit_code_and_extra_fields() -> None:
    payload = _payload([_case("C01")], cases_total=30)
    payload["engines"]["workflow"]["cases"][0]["critical_errors"] = ["not-a-crit-code"]  # type: ignore[index]
    with pytest.raises(ReportValidationError, match="mã lỗi nghiêm trọng"):
        validate_report_payload(payload)

    old_schema = _payload([_case("C01")], cases_total=30)
    old_schema["branches"] = old_schema.pop("engines")  # type: ignore[assignment]
    old_schema["completion_status"] = old_schema.pop("status")
    with pytest.raises(ReportValidationError, match=r"thiếu trường|trường lạ"):
        validate_report_payload(old_schema)

    extra = _payload([_case("C01")], cases_total=30)
    extra["unexpected"] = True
    with pytest.raises(ReportValidationError, match="trường lạ"):
        validate_report_payload(extra)


def test_merge_batches_requires_disjoint_30_ids_and_same_identity(tmp_path: Path) -> None:
    batches = []
    for start in range(0, 30, 10):
        cases = [_case(f"C{index:02d}") for index in range(start + 1, start + 11)]
        batches.append(_payload(cases, cases_total=30))
    merged = merge_batches(batches)
    assert merged["status"] == "complete"
    assert len(merged["engines"]["workflow"]["cases"]) == 30
    assert {case["case_id"] for case in merged["engines"]["agent"]["cases"]} == {
        f"C{index:02d}" for index in range(1, 31)
    }
    directory = tmp_path / "batches"
    (directory / "details").mkdir(parents=True)
    for index, batch in enumerate(batches):
        path = directory / f"batch-{index}.json"
        path.write_text(serialize_report(batch), encoding="utf-8")
        details = {
            engine: {
                row["case_id"]: {"summary": f"Blind comment {row['case_id']}"}
                for row in branch["cases"]
            } for engine, branch in batch["engines"].items()
        }
        (directory / "details" / path.name).write_text(json.dumps({"report": batch, "details": details}))
    assert cli_main(["--merge-batches", "--out-dir", str(tmp_path)]) == 0
    assert "Blind comment C29" in (tmp_path / "blind_review.md").read_text()
    serialized = serialize_report(merged)
    assert serialized.endswith("\n")
    assert '"engines"' in serialized and '"critical_errors"' in serialized
    assert '"branches"' not in serialized and '"completion_status"' not in serialized

    with pytest.raises(ReportValidationError, match="trùng ca"):
        merge_batches([batches[0], batches[0]])
    with pytest.raises(ReportValidationError, match="khác batch 0"):
        merge_batches([batches[0], _payload([_case("C11"), _case("C12")], config_id="other")])
    with pytest.raises(ReportValidationError, match="sau khi gộp phải có đúng 30"):
        merge_batches([batches[0], batches[1]])
    incomplete = _payload(
        [_case(f"C{index:02d}") for index in range(1, 11)],
        completion="incomplete_budget",
    )
    with pytest.raises(ReportValidationError, match="incomplete_budget"):
        merge_batches([incomplete, batches[1], batches[2]])


def test_markdown_and_blind_review_never_publish_winner_for_mock_or_incomplete() -> None:
    cases = [_case(f"C{index:02d}") for index in range(1, 31)]
    selection = {
        "status": "accepted",
        "allowed_engines": ["workflow", "agent"],
        "default_engine": "workflow",
        "detail": "workflow thắng theo tiêu chí",
    }
    mock_payload = _payload(cases, mode="mock")
    mock_md = render_markdown(mock_payload, selection=selection, illustrative=True)
    assert "Trạng thái chính sách:** `pending`" in mock_md
    assert "Nhánh mặc định:** Minh họa (không cấp quyền): không có" in mock_md
    assert "Minh họa (`mock`)" in mock_md

    incomplete_payload = _payload(cases[:10], completion="incomplete_budget")
    incomplete_md = render_markdown(incomplete_payload, selection=selection)
    assert "incomplete_budget" in incomplete_md
    assert "không công bố bên thắng" in incomplete_md
    assert "Trạng thái chính sách" not in incomplete_md

    live_md = render_markdown(_payload(cases), selection=selection)
    assert "Trạng thái chính sách:** `accepted`" in live_md
    assert "Nhánh mặc định:** workflow" in live_md

    blind = render_blind_review(
        _payload(cases),
        seed=7,
        details={
            "workflow": {"C01": {"verdict": "unverified", "summary": "workflow nhánh"}},
            "agent": {"C01": {"verdict": "unverified", "summary": "agent nhánh"}},
        },
    )
    assert "workflow" not in blind.casefold()
    assert "agent" not in blind.casefold()
    assert "Method X" in blind and "Method Y" in blind


def test_live_harness_requires_explicit_confirmation_before_any_io(tmp_path: Path) -> None:
    out_dir = tmp_path / "never-created"
    request = HarnessRequest(mode="live", out_dir=out_dir)
    with pytest.raises(PaidRunNotConfirmed):
        asyncio.run(run_harness(request))
    assert not out_dir.exists()

    assert cli_main(["--mode", "live", "--out-dir", str(out_dir)]) == 2
    assert not out_dir.exists()


def test_cli_rejects_conflicting_batch_flags(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    code = cli_main(["--merge-batches", "--batch", "10", "--out-dir", str(tmp_path)])
    assert code == 2
    assert "không kết hợp" in capsys.readouterr().err
    assert not (tmp_path / "report.json").exists()
