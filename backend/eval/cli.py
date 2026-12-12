"""Điểm vào dòng lệnh của harness đánh giá P7.

Ba lệnh, tách rõ phần miễn phí và phần tốn phí:

``python -m eval.cli validate``   đối chiếu nhãn Golden Set với corpus đã ghim (miễn phí).
``python -m eval.cli retrieval``  chạy truy hồi lai + bước cấu trúc trên corpus thật (miễn phí).
``python -m eval.cli e2e``        chạy đầu-cuối qua SSE + giám khảo độc lập (có phí, cần
                                  ``--allow-paid`` và ngân sách đã được duyệt).

Artefact (markdown + JSON của từng ca) ghi vào ``--out-dir``, mặc định ``.scratch/p7-eval``
để không lẫn vào cây mã nguồn.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import sys
from collections.abc import Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from psycopg_pool import AsyncConnectionPool

from eval.judge import JUDGE_MODEL_ENV, JudgeError, LLMJudge, resolve_judge_model
from eval.report import EvalReport, build_report, render_markdown
from eval.results import CaseRun
from eval.runner import SseChatClient, TurnDependencies, run_e2e_case, run_retrieval_suite
from eval.schema import GoldenCase, load_golden_set
from eval.validate_golden import check_labels, fetch_corpus_facts
from traffic_law_chatbot.config import PipelineConfig, Settings, load_pipeline_config
from traffic_law_chatbot.db.pool import create_pool
from traffic_law_chatbot.db.vector import PgVectorStore
from traffic_law_chatbot.pipeline.graph import load_doc_aliases
from traffic_law_chatbot.providers.embedding import HttpEmbeddingClient
from traffic_law_chatbot.providers.openrouter import OpenRouterLLMClient
from traffic_law_chatbot.retrieval.search import build_bm25_search

DEFAULT_OUT_DIR = Path(".scratch/p7-eval")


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


async def trace_cost(pool: AsyncConnectionPool, trace_id: int) -> float | None:
    async with pool.connection() as conn, conn.cursor() as cur:
        await cur.execute("SELECT cost_usd FROM traces WHERE id = %s", (trace_id,))
        row = await cur.fetchone()
    return float(row[0]) if row else None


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
        "report": asdict(report),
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
        extra_notes=(
            "Chế độ `retrieval` không gọi rerank/sinh: `answer_correctness`, `faithfulness`, trích dẫn "
            "và chi phí ở trạng thái `incomplete`, không phải đạt.",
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
    if not args.max_cost_usd or args.max_cost_usd <= 0:
        print("Từ chối chạy live: bắt buộc đặt `--max-cost-usd` dương (cơ chế dừng theo chi phí).", file=sys.stderr)
        return 2
    settings = Settings()
    judge_model = resolve_judge_model(args.judge_model or os.environ.get(JUDGE_MODEL_ENV))
    _, pipeline_sha256, pool, version = await _load_pool_context(settings)
    judge_failed: list[str] = []
    spent = 0.0
    stopped_early = False
    try:
        async with httpx.AsyncClient() as http_client:
            judge = LLMJudge(OpenRouterLLMClient(http_client, settings), judge_model)

            async def cost_reader(trace_id: int) -> float | None:
                return await trace_cost(pool, trace_id)

            client = SseChatClient(http_client, args.base_url)
            selected = list(cases) if args.limit is None else list(cases[: args.limit])
            runs: dict[str, CaseRun] = {}
            # Chạy từng ca để chặn chi phí ngay khi chạm trần, không đốt hết lô rồi mới kiểm.
            for case in selected:
                run = await run_e2e_case(case, client, trace_cost=cost_reader)
                runs[case.id] = run
                spent += run.cost_usd or 0.0
                if run.answered:
                    try:
                        score = await judge.score(case, run)
                    except (JudgeError, httpx.HTTPError) as exc:
                        judge_failed.append(f"{case.id}:{type(exc).__name__}")
                    else:
                        runs[case.id] = CaseRun(**{**asdict(run), "judge": score})
                        spent += score.cost_usd
                if spent >= args.max_cost_usd:
                    stopped_early = True
                    break
    finally:
        await pool.close()

    notes = [
        f"Giám khảo độc lập: `{judge_model}`.",
        f"Chi phí đo được: `${spent:.4f}` / trần `${args.max_cost_usd:.2f}`.",
    ]
    if stopped_early:
        notes.append(
            f"Dừng sớm do chạm trần chi phí sau {len(runs)}/{len(selected)} ca; phần còn lại bị coi là thiếu dữ liệu."
        )
    if judge_failed:
        notes.append("Ca lỗi giám khảo (bị coi là thiếu dữ liệu): " + ", ".join(judge_failed))
    report = build_report(
        list(cases) if args.limit is None else selected,
        runs,
        mode="e2e",
        config_name=args.config_name,
        pipeline_sha256=pipeline_sha256,
        corpus_dataset_version=version,
        judge_model=judge_model,
        extra_notes=notes,
    )
    markdown_path, json_path = write_artifacts(Path(args.out_dir), report, runs, name=f"e2e-{args.config_name}")
    print(f"Verdict: {report.verdict}")
    print(f"đã ghi {markdown_path} và {json_path}")
    return 0 if report.verdict != "fail" else 1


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
    e2e.add_argument("--judge-model", help=f"model giám khảo (mặc định: {JUDGE_MODEL_ENV})")
    e2e.add_argument("--config-name", default="baseline", help="tên cấu hình pipeline của lần chạy")
    e2e.add_argument("--max-cost-usd", type=float, default=0.0, help="trần chi phí của lần chạy (bắt buộc)")
    e2e.add_argument("--limit", type=int, help="chỉ chạy N ca đầu")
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
