"""Bản nháp QCVN 41 cho người kiểm duyệt, không phải đầu vào của loader."""

import json
import re
from collections import Counter
from collections.abc import Iterator
from itertools import pairwise
from pathlib import Path

from traffic_law_chatbot.corpus.integrity import BASE_CORPUS_MANIFEST_SHA256 as MANIFEST
from traffic_law_chatbot.corpus.integrity import QCVN_DOC_ID as DOC_ID
from traffic_law_chatbot.corpus.integrity import QCVN_PRIVATE_GLYPH_RE, CorpusDataset
from traffic_law_chatbot.corpus.qcvn_review import (
    annex_review,
    font_review,
    review_annex_m,
    review_annex_p,
    review_tables,
)

# Theo order của bản đóng băng, gồm hai đầu. Phần tiếp trang có cả nội dung gắn nhãn preamble.
SPANS = ((23, 1754), (1761, 2903), (2910, 4330))
SECTION = re.compile(r"^(?:Phụ lục [A-Z]$|PHẦN \d+|CHƯƠNG \d+)")
HEADING = re.compile(
    r"^(?:Điều \d+\b|47\.\d+\. |[A-FIK]\.\d+(?:\.\d+)*[a-z]?\s|G\.?\d+(?:\.\d+)?\."
    r"|[a-zđ]\. (?:Vạch |Sử dụng |Bố trí |Minh họa bố trí |Một số loại vạch |Màu sắc mặt đường:)"
    r"|Vạch \d+\.\d+:|- Vạch 3\.4:)"
)
SIGN = re.compile(r"\b((?:DP|[PRWIS])\.\d+[a-z]?)\b(?: *\(([a-z](?:, *[a-z])+)\))?")
MARKING = re.compile(r"^(?:[a-zđ]\. )?Vạch (?:số )?(\d+\.\d+):")
FIGURE = re.compile(r"\b[Hh]ình ((?:[A-Z]\.)?\d+[a-z]?\b[\u2019']?)")
# G1.3.b có lời dẫn chung trước quy cách riêng; dòng 2845 tiếp tục mục bắt đầu ở 2844.
SHARED_MARKINGS = {2840: ["3.2", "3.3"], 2844: ["3.4"], 2923: ["4.1", "4.2"]}
MAX_CHARS = 1600
PREFERRED_BREAK = re.compile(r"^(?:\d+\.\d+\. |[a-zđ]\) |Biển số IE\.\d+\b)")


def _sign_codes(heading: str, lines: list[str]) -> list[str]:
    if heading.startswith("47."):
        # Hình 13-15 của 47.7 nằm xen trong 47.8, không gán IE.456 cho nơi đỗ xe.
        descriptions = (line for line in lines if not line.startswith("Hình "))
        return sorted(set(re.findall(r"\bIE\.\d+[a-z]?\b", "\n".join(descriptions))))
    # Không lấy biển được dẫn chiếu làm chủ đề (ví dụ P.127b trong mục DP.127).
    body = "\n".join(lines)
    codes = set()
    for code, suffixes in SIGN.findall(heading):
        if suffixes:
            codes.update(code + suffix.strip() for suffix in suffixes.split(","))
        else:
            codes.add(code)
    if not codes:
        # Các mục khu vực và biển phụ theo GMS ghi mã đầy đủ ở phần mô tả.
        return sorted(set(re.findall(r"\b(?:R\.E|S\.[GH]),\d+[a-z]?\b", body)))
    variants = {code for code, _ in SIGN.findall(body) if code[:-1] in codes and code[-1].isalpha()}
    return sorted(codes | variants)


def _split(rows: dict[int, dict], first: int, last: int) -> Iterator[tuple[int, int]]:
    """Giữ nguyên mục ngắn; khi quá dài ưu tiên ngắt ở Khoản/Điểm, không xé dòng nguồn."""
    start = first
    while start <= last:
        stop = start
        size = 0
        preferred = None
        while stop <= last:
            line = rows[stop]["text"]
            size += len(line) + (stop != start)
            if size > MAX_CHARS:
                break
            # Dòng 3270 bắt đầu dãy kích thước Hình G.74, không trộn với Hình G.73.
            if stop == 3270 or (stop > start + 1 and PREFERRED_BREAK.match(line)):
                preferred = stop
            stop += 1
        if stop == start:
            raise ValueError(f"Dòng {start} vượt trần ký tự")
        if stop <= last and preferred is not None:
            stop = preferred
        yield start, stop - 1
        start = stop


def _chunks(rows: dict[int, dict], sources: list[str], tables: list[dict]) -> Iterator[dict]:
    section = ""
    for pdf, (first, last) in zip(sources[:3], SPANS, strict=True):
        starts = [first]
        for order in range(first + 1, last + 1):
            line = rows[order]["text"]
            if (
                SECTION.match(line)
                or (HEADING.match(line) and order != 2845)
                or rows[order]["kind"] != rows[order - 1]["kind"]
            ):
                starts.append(order)
        for item, stop in pairwise([*starts, last + 1]):
            heading = rows[item]["text"]
            if SECTION.match(heading):
                section = heading
                heading = ""
            annex = section.removeprefix("Phụ lục ") if section.startswith("Phụ lục ") else None
            lines = [rows[i]["text"] for i in range(item, stop)]
            signs = []
            markings = []
            if heading.startswith("47.") or (annex in {"B", "C", "D", "E", "F"} and heading):
                signs = _sign_codes(heading, lines)
                if not signs:
                    raise ValueError(f"Mục biển báo chưa xác định mã: {item}")
            elif annex == "G":
                markings = SHARED_MARKINGS.get(item, MARKING.findall(heading))
                # Giữ nguyên cách viết của nguồn, kể cả 9.5.e.
                variants = re.findall(r"[Vv]ạch (\d+\.\d+)(\.?[a-z])\b", "\n".join(lines))
                markings = sorted(set(markings) | {base + suffix for base, suffix in variants if base in markings})
            for start, end in _split(rows, item, stop - 1):
                text = "\n".join(lines[start - item : end - item + 1])
                figures = sorted(set(FIGURE.findall(text)))
                flags = []
                if start < 48:
                    flags.append("front_matter")
                if rows[start]["kind"] == "preamble":
                    flags.append("preamble")
                table_ids = [
                    t["id"] for t in tables if "orders" in t and t["orders"][0] <= end and t["orders"][1] >= start
                ]
                if table_ids:
                    flags.append("table")
                review = {}
                if QCVN_PRIVATE_GLYPH_RE.search(text):
                    flags.append("encoding")
                    review = font_review(rows, start, end)
                if figures or re.search(r"(?m)^(?:[\d ,.]+\n){3}", text):
                    flags.append("visual")
                yield {
                    "chunk_id": f"{DOC_ID}:QCVN41:{start}",
                    "doc_id": DOC_ID,
                    "standard": "QCVN 41:2024/BGTVT",
                    "source_pdf": pdf,
                    "start": start,
                    "end": end,
                    "kind": rows[start]["kind"],
                    "section": section,
                    "annex": annex,
                    "item_start": item,
                    "heading": heading,
                    "sign_codes": signs,
                    "marking_codes": markings,
                    "figure_refs": figures,
                    "table_ids": table_ids,
                    "review_flags": flags,
                    "review_status": "pending",
                    **review,
                    "text": text,
                }


def export_qcvn(corpus: CorpusDataset, output: Path, *, part5: Path | None = None) -> None:
    if corpus.manifest_sha256 != MANIFEST:
        raise ValueError("Phải rà soát lại ranh giới Công báo khi thay corpus")
    rows = {r["order"]: r for r in corpus.provisions if r["doc_id"] == DOC_ID}
    sources = next(d["sources"] for d in corpus.documents if d["doc_id"] == DOC_ID)
    tables = review_tables(rows, sources)
    annex = annex_review(sources, part5)
    annex_m = review_annex_m(sources)
    annex_p = review_annex_p(sources, part5)
    chunks = list(_chunks(rows, sources, tables))
    counts: Counter[str] = Counter()
    for chunk in chunks:
        counts[chunk["kind"]] += chunk["end"] - chunk["start"] + 1
    report = {
        "manifest_sha256": corpus.manifest_sha256,
        "doc_id": DOC_ID,
        "chunks": len(chunks),
        "sign_codes": len({code for c in chunks for code in c["sign_codes"]}),
        "marking_codes": len({code for c in chunks for code in c["marking_codes"]}),
        "chunks_by_flag": Counter(flag for c in chunks for flag in c["review_flags"]),
        "included_by_kind": counts,
        "inclusive_ranges": SPANS,
        "excluded_ranges": [(0, 22), (1755, 1760), (2904, 2909), (4331, 4336)],
        "missing_annex_text": ["M", "N", "O", "P"],
        **annex,
        "tables": len(tables),
        "annex_m_tables": len(annex_m["tables"]),
        "annex_m_signs": len(annex_m["signs"]),
        "annex_p_tables": len(annex_p),
        "annex_p_visual_only": sum(1 for t in annex_p if t.get("visual_only")),
        "font_review_lines": sum(len(c.get("corrections", [])) for c in chunks),
        "review_required": [
            "Chưa phê duyệt để lập chỉ mục. Đối chiếu preamble, bảng, hình và mọi sửa đổi với PDF.",
            (
                "M có bảng z(mm) và chỉ mục hình visual_only trong annex_m.json; "
                "N, O trong tables.json; P trong annex_p.json."
            ),
            "Công thức (1) dòng 2881-2883 (p2 trang 93) là L=V²W/155 (V ≤ 60 km/h); không khôi phục qua sửa dấu.",
            "Bảng 3 chỉ ghi nhãn; không suy ra biểu tượng, công thức hoặc kích thước từ thứ tự dòng.",
        ],
    }
    with (output / "tables.json").open("x", encoding="utf-8") as file:
        print(json.dumps(tables, ensure_ascii=False, indent=2), file=file)
    with (output / "annex_m.json").open("x", encoding="utf-8") as file:
        print(json.dumps(annex_m, ensure_ascii=False, indent=2), file=file)
    with (output / "annex_p.json").open("x", encoding="utf-8") as file:
        print(json.dumps(annex_p, ensure_ascii=False, indent=2), file=file)
    with (output / "qcvn41.jsonl").open("x", encoding="utf-8") as file:
        for chunk in chunks:
            print(json.dumps(chunk, ensure_ascii=False), file=file)
    with (output / "report.json").open("x", encoding="utf-8") as file:
        print(json.dumps(report, ensure_ascii=False, indent=2), file=file)
