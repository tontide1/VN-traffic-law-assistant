"""CLI harness đối chứng: mock/live/batch/merge + kết xuất báo cáo.

Không sửa cấu hình vận hành. `--mode live` bắt buộc `--confirm-paid-run`; mọi lỗi
xác nhận/xung đột/đối số đều thoát mã 2.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from eval.copilot.report import (
    ReportValidationError,
    merge_batches,
    render_blind_review,
    render_markdown,
    serialize_report,
    validate_report_payload,
)
from eval.copilot.runner import (
    DEFAULT_CONFIG_ID,
    DEFAULT_MODEL,
    HarnessError,
    HarnessRequest,
    PaidRunNotConfirmed,
    load_report_file,
    run_harness,
)
from eval.copilot.schema import EXTENDED_CASE_SET_ID

DEFAULT_CASE_SET_ID = "copilot-eval-30-v1"


def _pending_selection(detail: str = "Chưa có quyết định chọn nhánh") -> dict[str, Any]:
    return {
        "status": "pending",
        "allowed_engines": [],
        "default_engine": None,
        "detail": detail,
    }


def select_report_engine(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Giao trực tiếp `report.json` cho Ticket 05 `evaluate_engine_report`; không tự cài lại quy tắc."""
    try:
        validate_report_payload(payload)
    except ReportValidationError as exc:
        return _pending_selection(f"Báo cáo không hợp lệ: {exc}")
    if payload["case_set_id"] == EXTENDED_CASE_SET_ID:
        return _pending_selection("Bộ mở rộng chỉ dùng chẩn đoán, không áp dụng AC10.")
    from traffic_law_chatbot.config import Settings, load_pipeline_config
    from traffic_law_chatbot.copilot.engine_policy import EnginePolicyConfig, evaluate_engine_report

    copilot = load_pipeline_config().copilot
    config = EnginePolicyConfig(
        report_path=copilot.acceptance_report_path,
        approved_case_set_id=copilot.approved_case_set_id,
        approved_config_id=copilot.approved_config_id,
        model=Settings().copilot_model,
    )
    selected = evaluate_engine_report(payload, config=config)
    return _policy_result_dict(selected)


def _policy_result_dict(selected: object) -> dict[str, Any]:
    result = dict(selected.as_api_dict())
    detail = getattr(selected, "detail", "")
    if isinstance(detail, str) and detail:
        result["detail"] = detail
    return result


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m eval.copilot.cli",
        description="Harness đối chứng Admin AI Copilot (mock $0 hoặc live có xác nhận).",
    )
    parser.add_argument("--mode", choices=("mock", "live"), default="mock")
    parser.add_argument("--out-dir", type=Path, default=Path(".scratch/copilot-eval"))
    parser.add_argument("--confirm-paid-run", action="store_true")
    parser.add_argument("--batch", type=int, default=None, dest="batch_size")
    parser.add_argument("--batch-index", type=int, default=0)
    parser.add_argument("--merge-batches", action="store_true")
    parser.add_argument("--config-id", default=DEFAULT_CONFIG_ID)
    parser.add_argument("--case-set-id", default=DEFAULT_CASE_SET_ID)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--cases-path", type=Path, default=None)
    parser.add_argument("--fixtures-dir", type=Path, default=None)
    parser.add_argument("--seed", default=None)
    return parser


def _batch_files(out_dir: Path) -> list[Path]:
    batch_dir = out_dir / "batches"
    files = sorted(batch_dir.glob("batch-*.json"))
    if not files:
        files = sorted(out_dir.glob("batch-*.json"))
    return files


def _merge_cli(out_dir: Path, *, seed: int | str | None) -> int:
    files = _batch_files(out_dir)
    if not files:
        print(f"Lỗi: không tìm thấy tệp batch nào trong {out_dir}", file=sys.stderr)
        return 2
    payloads: list[Mapping[str, Any]] = []
    details: dict[str, dict[str, object]] = {"workflow": {}, "agent": {}}
    for path in files:
        try:
            batch = load_report_file(path)
            payloads.append(batch)
            sidecar = path.parent / "details" / path.name
            if sidecar.exists():
                package = json.loads(sidecar.read_text(encoding="utf-8"))
                if not isinstance(package, dict) or package.get("report") != batch:
                    raise ReportValidationError("Chi tiết không khớp báo cáo batch")
                if not isinstance(package.get("details"), dict):
                    raise ReportValidationError("Thiếu chi tiết batch")
                for engine in details:
                    rows = package["details"].get(engine)
                    if not isinstance(rows, dict) or set(rows) != {
                        case["case_id"] for case in batch["engines"][engine]["cases"]
                    }:
                        raise ReportValidationError("Sai danh sách ca trong chi tiết batch")
                    details[engine].update(rows)
        except (ReportValidationError, OSError, ValueError) as exc:
            print(f"Lỗi: batch không hợp lệ {path}: {exc}", file=sys.stderr)
            return 2
    try:
        merged = merge_batches(payloads)
    except ReportValidationError as exc:
        print(f"Lỗi gộp batch: {exc}", file=sys.stderr)
        return 2
    selection = select_report_engine(merged)
    out_dir.mkdir(parents=True, exist_ok=True)
    report_json = out_dir / "report.json"
    report_md = out_dir / "report.md"
    blind_md = out_dir / "blind_review.md"
    report_json.write_text(serialize_report(merged), encoding="utf-8")
    report_md.write_text(
        render_markdown(merged, selection=selection, illustrative=merged["mode"] == "mock"),
        encoding="utf-8",
    )
    blind_md.write_text(
        render_blind_review(merged, details=details, seed=seed if seed is not None else 0),
        encoding="utf-8",
    )
    print(f"Đã gộp {len(payloads)} batch: {report_json}")
    return 0


def _run_seed(raw: str | None) -> int | str | None:
    if raw is None:
        return None
    text = raw.strip()
    if text.isdigit():
        return int(text)
    return raw


def _run_cli(args: argparse.Namespace) -> int:
    if args.merge_batches:
        bad_combo = (
            args.confirm_paid_run
            or args.batch_size is not None
            or args.batch_index != 0
            or args.mode != "mock"
        )
        if bad_combo:
            print(
                "Lỗi: --merge-batches không kết hợp với --mode/--batch/--batch-index/--confirm-paid-run",
                file=sys.stderr,
            )
            return 2
        return _merge_cli(args.out_dir, seed=_run_seed(args.seed))

    if args.mode == "live" and not args.confirm_paid_run:
        print("Từ chối chạy --mode live: cần cờ xác nhận tường minh --confirm-paid-run.", file=sys.stderr)
        return 2
    if args.batch_size is not None and args.batch_size <= 0:
        print("Lỗi: --batch phải > 0.", file=sys.stderr)
        return 2
    if args.batch_index < 0:
        print("Lỗi: --batch-index phải >= 0.", file=sys.stderr)
        return 2
    if args.batch_index != 0 and args.batch_size is None:
        print("Lỗi: --batch-index chỉ hợp lệ khi có --batch.", file=sys.stderr)
        return 2
    if not str(args.config_id).strip() or not str(args.case_set_id).strip() or not str(args.model).strip():
        print("Lỗi: định danh cấu hình/bộ ca/model không được rỗng.", file=sys.stderr)
        return 2

    request = HarnessRequest(
        mode=args.mode,
        out_dir=args.out_dir,
        config_id=args.config_id,
        case_set_id=args.case_set_id,
        model=args.model,
        cases_path=args.cases_path,
        fixtures_dir=args.fixtures_dir,
        batch_size=args.batch_size,
        batch_index=args.batch_index,
        seed=_run_seed(args.seed),
    )
    try:
        outcome = asyncio.run(
            run_harness(
                request,
                confirm_paid_run=args.confirm_paid_run,
            )
        )
    except (PaidRunNotConfirmed, HarnessError, ReportValidationError, ValueError) as exc:
        print(f"Lỗi: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Lỗi không mong đợi: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(
        f"Hoàn tất ({outcome.completion_status}): {outcome.report_json}"
        + (f", {outcome.blind_review_md}" if outcome.blind_review_md is not None else "")
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        code = exc.code
        if code is None:
            return 0
        return int(code) if isinstance(code, int) else 2
    try:
        return _run_cli(args)
    except (ReportValidationError, OSError, ValueError) as exc:
        print(f"Lỗi: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Lỗi không mong đợi: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
