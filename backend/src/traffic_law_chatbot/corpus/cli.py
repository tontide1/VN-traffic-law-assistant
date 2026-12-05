"""CLI `load-corpus`: kiểm toàn vẹn `corpus_v2` và nạp vào PostgreSQL (P2-01..P2-03)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from traffic_law_chatbot.config import Settings
from traffic_law_chatbot.corpus.integrity import CorpusIntegrityError
from traffic_law_chatbot.corpus.loader import load_corpus


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="load-corpus",
        description="Nạp corpus_v2 (đã kiểm SHA-256) vào PostgreSQL/pgvector",
    )
    parser.add_argument(
        "--database-url",
        default="",
        help="DSN PostgreSQL; mặc định lấy DATABASE_URL trong môi trường/.env",
    )
    parser.add_argument("--corpus-dir", default="", help="Thư mục corpus; mặc định CORPUS_DIR hoặc ../corpus_v2")
    parser.add_argument("--force", action="store_true", help="Nạp lại kể cả khi corpus_meta đã khớp")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    settings = Settings()
    dsn = args.database_url or settings.database_url
    corpus_dir = Path(args.corpus_dir) if args.corpus_dir else settings.resolved_corpus_dir()
    try:
        result = load_corpus(dsn, corpus_dir, force=args.force)
    except CorpusIntegrityError as exc:
        print(f"corpus không hợp lệ: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result.as_dict(), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
