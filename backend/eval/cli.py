"""Điểm vào dòng lệnh của harness đánh giá P7.

Ba lệnh, tách rõ phần miễn phí và phần tốn phí:

``python -m eval.cli validate``   đối chiếu nhãn Golden Set với corpus đã ghim (miễn phí).
``python -m eval.cli retrieval``  chạy truy hồi lai + bước cấu trúc trên corpus thật (miễn phí).
``python -m eval.cli e2e``        chạy đầu-cuối qua SSE + giám khảo độc lập (có phí, cần
                                  ``--allow-paid``, ``--max-cost-usd`` và ``EVAL_JUDGE_MODEL``).

Lần chạy `e2e` đọc `traces` đã chốt sổ theo `trace_id` trong `done` để lấy chi phí từng Lượt hỏi
và thứ hạng trước Bước cấu trúc (`detail.eval_ranking`, cần `EVAL_TRACE_RANKING=true` trên stack
đánh giá). Artefact (markdown + JSON của từng ca) ghi vào ``--out-dir``, mặc định
``.scratch/p7-eval`` để không lẫn vào cây mã nguồn.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import sys
from collections.abc import Sequence
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from psycopg_pool import AsyncConnectionPool

from eval.judge import JudgeError, LLMJudge, resolve_judge_model
from eval.report import EvalReport, build_report, render_markdown
from eval.results import CaseRun
from eval.runner import (
    E2eConversation,
    RankingCapture,
    SseChatClient,
    TraceSnapshot,
    TurnDependencies,
    build_case_run,
    run_retrieval_suite,
)
from eval.schema import GoldenCase, load_golden_set
from eval.spend import SpendLedger
from eval.validate_golden import check_labels, fetch_corpus_facts
from traffic_law_chatbot.config import PipelineConfig, Settings, load_pipeline_config
from traffic_law_chatbot.db.pool import create_pool
from traffic_law_chatbot.db.vector import PgVectorStore
from traffic_law_chatbot.pipeline.graph import load_doc_aliases
from traffic_law_chatbot.providers.embedding import HttpEmbeddingClient
from traffic_law_chatbot.providers.openrouter import OpenRouterLLMClient, ProviderError
from traffic_law_chatbot.retrieval.search import build_bm25_search

DEFAULT_OUT_DIR = Path(".scratch/p7-eval")
SMOKE_MAX_CASES = 12
SMOKE_MAX_COST_USD = 0.50
FULL_MAX_COST_USD = 5.00
# Khoản dự phòng thận trọng trước một lệnh chấm (bằng chứng tối đa + đầu ra ngắn của model
# giám khảo độc lập). Chỉ dùng để quyết định có bắt đầu lệnh kế tiếp; chi phí thật đọc từ provider.
JUDGE_CALL_RESERVE_USD = 0.04


def sha256_of(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


async def corpus_dataset_version(pool: AsyncConnectionPool) -> str:
    async with pool.connection() as conn, conn.cursor() as cur:
        await cur.execute("SELECT dataset_version FROM corpus_meta LIMIT 1")
        row = await cur.fetchone()
    return str(row[0]) if row else "không rõ (corpus_meta rỗng)"


async def retrieval_dependencies(
    settings: Settings,
    pipeline: PipelineConfig,
    pool: AsyncConnectionPool,
    http_client: httpx.AsyncClient,
) -> TurnDependencies:
    embedding_client = HttpEmbeddingClient(http_client, settings, pipeline.embedding.timeout_seconds)
    return TurnDependencies(
        settings=settings,
        pipeline=pipeline,
        pool=pool,
        document_search=await build_bm25_search(
            pool,
            corpus_dir=settings.resolved_corpus_dir(),
            config=pipeline.bm25,
        ),
        vector_store=PgVectorStore(pool),
        embedding_client=embedding_client,
        alias_map=await load_doc_aliases(pool),
    )


async def trace_snapshot(pool: AsyncConnectionPool, trace_id: int) -> TraceSnapshot | None:
    """Đọc `traces` đã chốt sổ: chi phí online và thứ hạng trước Bước cấu trúc (nếu có)."""
    async with pool.connection() as conn, conn.cursor() as cur:
        await cur.execute("SELECT status, cost_usd, detail FROM traces WHERE id = %s", (trace_id,))
        row = await cur.fetchone()
    if row is None or not isinstance(row[2], dict) or not row[2]:
        return None
    status, raw_cost, detail = row
    billing = detail.get("chi_phi")
    if status == "budget":
        # Lượt bị chặn trước khi gọi model, không có TurnRecorder.
        cost_usd = 0.0
    elif isinstance(billing, dict) and billing.get("cost_unknown") is False and raw_cost is not None:
        cost_usd = float(raw_cost)
        if not math.isfinite(cost_usd) or cost_usd < 0:
            cost_usd = None
    else:
        cost_usd = None
    return TraceSnapshot(cost_usd=cost_usd, ranking=RankingCapture.from_detail(detail))


def write_artifacts(
    out_dir: Path,
    report: EvalReport,
    runs: dict[str, CaseRun],
    *,
    name: str,
) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    markdown_path = out_dir / f"{name}-{stamp}.md"
    json_path = out_dir / f"{name}-{stamp}.json"
    markdown_path.write_text(render_markdown(report), encoding="utf-8")
    payload: dict[str, Any] = {
        "report": {**asdict(report), "verdict": report.verdict},
        "runs": {case_id: asdict(run) for case_id, run in runs.items()},
    }
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return markdown_path, json_path


async def _load_pool_context(
    settings: Settings, config_path: Path | None = None
) -> tuple[PipelineConfig, str, AsyncConnectionPool, str]:
    resolved = config_path or settings.resolved_pipeline_config()
    pipeline = load_pipeline_config(resolved)
    pool = create_pool(settings.database_url)
    await pool.open(wait=True)
    version = await corpus_dataset_version(pool)
    return pipeline, sha256_of(resolved), pool, version


async def run_validate(args: argparse.Namespace, cases: Sequence[GoldenCase]) -> int:
    dsn = args.database_url or Settings().database_url
    facts = await fetch_corpus_facts(dsn, cases)
    report = check_labels(cases, facts)
    print(f"Golden Set: {len(cases)} ca, {report.coverage['turns']} lượt")
    for key, value in sorted(report.coverage.items()):
        print(f"  {key}: {value}")
    for warning in report.warnings:
        print(f"WARN {warning}")
    for error in report.errors:
        print(f"ERROR {error}")
    print("KẾT LUẬN:", "nhãn khớp corpus" if report.ok else f"{len(report.errors)} lỗi nhãn")
    return 0 if report.ok else 1


async def run_retrieval(args: argparse.Namespace, cases: Sequence[GoldenCase]) -> int:
    settings = Settings()
    pipeline, pipeline_sha256, pool, version = await _load_pool_context(
        settings, Path(args.config) if args.config else None
    )
    try:
        async with httpx.AsyncClient() as http_client:
            deps = await retrieval_dependencies(settings, pipeline, pool, http_client)
            # Ca OOD chỉ đo được ở chế độ `e2e` (Input Gate), nên chế độ miễn phí bỏ qua chúng.
            answerable = [case for case in cases if case.is_answerable]
            selected = answerable if args.limit is None else answerable[: args.limit]
            runs = await run_retrieval_suite(selected, deps)
    finally:
        await pool.close()

    report = build_report(
        selected,
        runs,
        mode="retrieval",
        config_name=args.config_name,
        pipeline_sha256=pipeline_sha256,
        corpus_dataset_version=version,
        judge_model=None,
        golden_set_total=len(cases),
        extra_notes=(
            "Chế độ `retrieval` không gọi rerank/sinh: `answer_correctness`, `faithfulness`, trích dẫn "
            "và chi phí ở trạng thái `incomplete`; báo cáo chỉ để chẩn đoán/so ablation.",
            f"Chỉ chạy {len(selected)}/{len(cases)} ca trả lời được: cổng chống OOD (Input Gate) "
            "cần `e2e` nên `abstention_ood` không áp dụng ở chế độ này.",
            f"Model không chạy: rerank `{settings.jev_model}` (RRF trần), sinh/viết lại "
            f"`{settings.generator_model}`/`{settings.rewriter_model}`; embedding "
            f"`{settings.embedding_model}`.",
        ),
    )
    name = "retrieval" if args.config_name == "baseline" else f"retrieval-{args.config_name}"
    markdown_path, json_path = write_artifacts(Path(args.out_dir), report, runs, name=name)
    print(f"Verdict: {report.verdict}")
    print(f"đã ghi {markdown_path} và {json_path}")
    return 0 if report.verdict != "fail" else 1


async def run_e2e(args: argparse.Namespace, cases: Sequence[GoldenCase]) -> int:
    if not args.allow_paid:
        print(
            "Từ chối chạy live: cần `--allow-paid` sau khi điều phối viên duyệt trần chi phí (P7 checkpoint).",
            file=sys.stderr,
        )
        return 2
    smoke_size = len(args.case_ids) if args.case_ids is not None else args.limit
    is_smoke = smoke_size is not None
    if smoke_size is not None and not 1 <= smoke_size <= SMOKE_MAX_CASES:
        print(f"Từ chối chạy live: smoke chỉ nhận từ 1 đến {SMOKE_MAX_CASES} ca.", file=sys.stderr)
        return 2
    ceiling = SMOKE_MAX_COST_USD if is_smoke else FULL_MAX_COST_USD
    if not math.isfinite(args.max_cost_usd) or not 0 < args.max_cost_usd <= ceiling:
        print(f"Từ chối chạy live: cần `0 < --max-cost-usd <= {ceiling:.2f}` theo ADR-0010.", file=sys.stderr)
        return 2

    if args.case_ids is not None:
        if len(set(args.case_ids)) != len(args.case_ids):
            print("Từ chối chạy live: `--case-id` không được trùng.", file=sys.stderr)
            return 2
        by_id = {case.id: case for case in cases}
        unknown = [case_id for case_id in args.case_ids if case_id not in by_id]
        if unknown:
            print(f"Từ chối chạy live: ID không có trong Golden Set: {', '.join(unknown)}.", file=sys.stderr)
            return 2
        selected = [by_id[case_id] for case_id in args.case_ids]
    else:
        selected = list(cases[: args.limit])

    settings = Settings()
    try:
        judge_model = resolve_judge_model(args.judge_model or settings.eval_judge_model)
    except JudgeError as exc:
        print(f"Từ chối chạy live: {exc}", file=sys.stderr)
        return 2

    pipeline, pipeline_sha256, pool, version = await _load_pool_context(settings)
    ledger = SpendLedger(
        limit_usd=args.max_cost_usd,
        chat_reserve_usd=pipeline.budget.turn_cost_reserve_usd,
        judge_reserve_usd=JUDGE_CALL_RESERVE_USD,
    )
    runs: dict[str, CaseRun] = {}
    try:
        async with httpx.AsyncClient() as http_client:
            judge = LLMJudge(OpenRouterLLMClient(http_client, settings), judge_model)
            client = SseChatClient(http_client, args.base_url)

            async def read_trace(trace_id: int) -> TraceSnapshot | None:
                return await trace_snapshot(pool, trace_id)

            # Chạy từng ca/lượt để kiểm chi tiêu trước mỗi lệnh gọi model, không đốt cả lô rồi mới kiểm.
            for case in selected:
                conversation = E2eConversation(client, read_trace)
                for question in case.turns:
                    if not ledger.can_start_chat():
                        break
                    turn = await conversation.turn(question)
                    ledger.record_online(turn.cost_usd)
                    if turn.status == "budget" and not ledger.halted:
                        ledger.halt_reason = "stack đánh giá từ chối vì ngân sách (`vuot_ngan_sach`)"
                    if turn.failed or ledger.halted:
                        break
                # Ca bị cắt giữa chừng không được tính là đã trả lời ở mức chất lượng.
                if not conversation.turns:
                    break
                partial = len(conversation.turns) < len(case.turns)
                run = build_case_run(
                    case,
                    conversation.turns,
                    status="error" if partial else None,
                    error=ledger.halt_reason if partial else None,
                )
                runs[case.id] = run
                if ledger.halted:
                    break
                if not run.answered:
                    continue
                if not ledger.can_start_judge():
                    break
                try:
                    outcome = await judge.evaluate(case, run)
                except (ProviderError, httpx.HTTPError) as exc:
                    # Adapter đã bọc lỗi mạng/HTTP thành `ProviderError`; chi phí lệnh này
                    # không xác định ⇒ dừng fail-closed, không coi là 0.
                    runs[case.id] = replace(run, judge_error=f"{type(exc).__name__}: {exc}")
                    ledger.record_judge(None)
                    break
                ledger.record_judge(outcome.cost_usd)
                runs[case.id] = replace(
                    run,
                    judge=outcome.score,
                    judge_error=outcome.error,
                    judge_cost_usd=outcome.cost_usd,
                )
                if ledger.halted:
                    break
    finally:
        await pool.close()

    notes = [
        f"Giám khảo độc lập: `{judge_model}`.",
        f"Chi phí online (pipeline) `${ledger.online_usd:.4f}` + giám khảo `${ledger.judge_usd:.4f}` "
        f"= `${ledger.total_usd:.4f}` / trần `${args.max_cost_usd:.2f}`.",
    ]
    if is_smoke:
        notes.append("Mẫu smoke đã chọn (theo thứ tự): " + ", ".join(case.id for case in selected))
    budget_blocker = (
        "Đã vượt trần trong lệnh đang chạy." if ledger.remaining_usd < 0 else ledger.halt_reason
    )
    if budget_blocker:
        notes.append(f"Dừng chạy: {budget_blocker} Không dùng lần chạy này để công bố đạt P7.")
    report = build_report(
        selected,
        runs,
        mode="e2e",
        config_name=args.config_name,
        pipeline_sha256=pipeline_sha256,
        corpus_dataset_version=version,
        judge_model=judge_model,
        golden_set_total=len(cases),
        execution_blocker=budget_blocker,
        extra_notes=notes,
    )
    markdown_path, json_path = write_artifacts(Path(args.out_dir), report, runs, name=f"e2e-{args.config_name}")
    print(f"Verdict: {report.verdict}")
    print(f"đã ghi {markdown_path} và {json_path}")
    if budget_blocker or report.verdict == "fail" or (not is_smoke and report.verdict != "pass"):
        return 1
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Harness đánh giá Golden Set P7.")
    sub = parser.add_subparsers(dest="command", required=True)

    validate = sub.add_parser("validate", help="đối chiếu nhãn Golden Set với corpus (miễn phí)")
    validate.add_argument("--golden", help="đường dẫn golden_set.jsonl")
    validate.add_argument("--database-url", help="DSN corpus (mặc định: DATABASE_URL)")

    retrieval = sub.add_parser("retrieval", help="chạy truy hồi + cấu trúc, không gọi model trả phí")
    retrieval.add_argument("--limit", type=int, help="chỉ chạy N ca đầu (mặc định: toàn bộ)")
    retrieval.add_argument("--config", help="TOML pipeline của ablation (mặc định: PIPELINE_CONFIG)")
    retrieval.add_argument("--config-name", default="baseline", help="nhãn cấu hình trong báo cáo")
    retrieval.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="thư mục ghi artefact")

    e2e = sub.add_parser("e2e", help="chạy đầu-cuối qua SSE + giám khảo (có phí)")
    e2e.add_argument("--base-url", required=True, help="gốc HTTP của stack đánh giá, vd http://127.0.0.1:8099")
    e2e.add_argument("--allow-paid", action="store_true", help="xác nhận đã được duyệt ngân sách")
    e2e.add_argument(
        "--judge-model",
        help="model giám khảo độc lập (mặc định: đọc `EVAL_JUDGE_MODEL`; không có mặc định ngầm)",
    )
    e2e.add_argument("--config-name", default="baseline", help="tên cấu hình pipeline của lần chạy")
    e2e.add_argument("--max-cost-usd", type=float, default=0.0, help="trần chi phí của lần chạy (bắt buộc)")
    smoke = e2e.add_mutually_exclusive_group()
    smoke.add_argument("--limit", type=int, help=f"smoke: chỉ chạy N ca đầu (1-{SMOKE_MAX_CASES})")
    smoke.add_argument(
        "--case-id", dest="case_ids", action="append", metavar="ID",
        help=f"smoke: chọn ca theo ID Golden Set, lặp lại tối đa {SMOKE_MAX_CASES} lần",
    )
    e2e.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR), help="thư mục ghi artefact")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    cases = load_golden_set(getattr(args, "golden", None))
    if args.command == "validate":
        return asyncio.run(run_validate(args, cases))
    if args.command == "retrieval":
        return asyncio.run(run_retrieval(args, cases))
    return asyncio.run(run_e2e(args, cases))


if __name__ == "__main__":
    sys.exit(main())
