"""Công cụ ngoại tuyến, không ghi vào corpus hoặc cơ sở dữ liệu."""

import argparse
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from traffic_law_chatbot.config import Settings
from traffic_law_chatbot.corpus.integrity import load_dataset
from traffic_law_chatbot.corpus.qcvn import export_qcvn
from traffic_law_chatbot.corpus.review import create_registers


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    qcvn = commands.add_parser("qcvn")
    qcvn.add_argument("output", type=Path)
    qcvn.add_argument("--part5", type=Path, help="PDF Công báo 1367 + 1368 để đối chiếu SHA-256")
    review = commands.add_parser("review")
    review.add_argument("output", type=Path)
    review.add_argument("--date", type=date.fromisoformat)
    args = parser.parse_args()
    root = Settings().resolved_corpus_dir().resolve()
    output = args.output.resolve()
    if output.is_relative_to(root):
        parser.error("Thư mục kết quả phải nằm ngoài corpus")
    corpus = load_dataset(root)
    output.mkdir(parents=True, exist_ok=True)
    if args.command == "qcvn":
        export_qcvn(corpus, output, part5=args.part5)
    else:
        create_registers(corpus, output, args.date or datetime.now(ZoneInfo("Asia/Ho_Chi_Minh")).date())
    print(output)


if __name__ == "__main__":
    main()
