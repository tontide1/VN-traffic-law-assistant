"""Bản nháp QCVN 41 cho người kiểm duyệt, không phải đầu vào của loader."""

import json
import re
from collections import Counter
from pathlib import Path

from traffic_law_chatbot.corpus.integrity import CorpusDataset

DOC_ID = "51/2024/TT-BGTVT"
# Bỏ đầu/cuối Công báo, không bỏ nội dung tiếp trang bị gắn nhãn preamble.
SPANS = ((23, 1754), (1761, 2903), (2910, 4330))
SECTION = re.compile(r"^(?:Phụ lục [A-Z]$|PHẦN \d+|CHƯƠNG \d+)")
HEADING = re.compile(r"^(?:Điều \d+\b|[A-Z]\.?\d+(?:\.\d+)*\.?\s|(?:[a-zđ]\. )?Vạch \d+\.\d+:)")


def export_qcvn(corpus: CorpusDataset, output: Path) -> None:
    if corpus.manifest_sha256 != "af5044ed1c11a0e125d26995b02b7bcf7eee8020d699b557cb054c4eaf54bc39":
        raise ValueError("Phải rà soát lại ranh giới Công báo khi thay corpus")
    rows = {r["order"]: r for r in corpus.provisions if r["doc_id"] == DOC_ID}
    chunks = []
    section = heading = ""
    counts: Counter[str] = Counter()
    for first, last in SPANS:
        for order in range(first, last + 1):
            row = rows[order]
            text, kind = row["text"], row["kind"]
            counts[kind] += 1
            boundary = True
            if SECTION.match(text):
                section, heading = text, ""
            elif HEADING.match(text):
                heading = text
            elif order != first and kind == chunks[-1]["kind"]:
                boundary = len(chunks[-1]["text"]) + 1 + len(text) > 1600
            if boundary:
                chunks.append(
                    {
                        "chunk_id": f"{DOC_ID}:QCVN41:{order}",
                        "doc_id": DOC_ID,
                        "start": order,
                        "end": order,
                        "kind": kind,
                        "section": section,
                        "heading": heading,
                        "text": text,
                    }
                )
            else:
                chunks[-1]["end"] = order
                chunks[-1]["text"] += "\n" + text

    report = {
        "manifest_sha256": corpus.manifest_sha256,
        "doc_id": DOC_ID,
        "chunks": len(chunks),
        "included_by_kind": counts,
        "inclusive_ranges": SPANS,
        "excluded_ranges": [(0, 22), (1755, 1760), (2904, 2909), (4331, 4336)],
        "review_required": [
            "Đối chiếu các đoạn preamble với bản Công báo.",
            "Chưa kiểm hình ảnh, bảng, số liệu rời và phần tiếp sau Hình K.5 (thiếu part 5).",
        ],
    }
    with (output / "qcvn41.jsonl").open("x", encoding="utf-8") as file:
        for chunk in chunks:
            print(json.dumps(chunk, ensure_ascii=False), file=file)
    with (output / "report.json").open("x", encoding="utf-8") as file:
        print(json.dumps(report, ensure_ascii=False, indent=2), file=file)
