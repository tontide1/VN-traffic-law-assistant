"""Bản nháp QCVN 41 cho người kiểm duyệt, không phải đầu vào của loader."""

import json
import re
from collections import Counter
from collections.abc import Iterator
from itertools import pairwise
from pathlib import Path

from traffic_law_chatbot.corpus.integrity import CorpusDataset

DOC_ID = "51/2024/TT-BGTVT"
MANIFEST = "af5044ed1c11a0e125d26995b02b7bcf7eee8020d699b557cb054c4eaf54bc39"
# Theo order của bản đóng băng, gồm hai đầu. Phần tiếp trang có cả nội dung gắn nhãn preamble.
SPANS = ((23, 1754), (1761, 2903), (2910, 4330))
# Dòng rời trong bảng không mang nhãn; phải cảnh báo cả các đoạn tiếp nối.
TABLES = (
    (203, 273),
    (274, 296),
    (318, 336),
    (779, 791),
    (808, 1071),
    (1081, 1117),
    (1152, 1191),
    (1208, 1220),
    (1327, 1342),
    (1448, 1473),
    (1653, 1669),
    (2740, 2776),
    (3728, 3749),
    (3761, 4034),
    (4051, 4324),
)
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


def _chunks(rows: dict[int, dict], sources: list[str]) -> Iterator[dict]:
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
                if any(a <= end and b >= start for a, b in TABLES):
                    flags.append("table")
                # Ký tự font riêng có thể là dấu so sánh; không tự sửa giá trị pháp lý.
                if re.search(r"[\ue000-\uf8ff\ufffd§¬Þ¹]", text):
                    flags.append("encoding")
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
                    "review_flags": flags,
                    "text": text,
                }


def export_qcvn(corpus: CorpusDataset, output: Path) -> None:
    if corpus.manifest_sha256 != MANIFEST:
        raise ValueError("Phải rà soát lại ranh giới Công báo khi thay corpus")
    rows = {r["order"]: r for r in corpus.provisions if r["doc_id"] == DOC_ID}
    sources = next(d["sources"] for d in corpus.documents if d["doc_id"] == DOC_ID)
    chunks = list(_chunks(rows, sources))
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
        "review_required": [
            "Đối chiếu preamble, bảng và hình với PDF; tham chiếu hình không thay thế hình gốc.",
            "Phụ lục M có trang dạng ảnh sau Hình K.5: PDF phần 3 trang 44-94 và phần 4 trang 1-94.",
            "Mục lục (order 47) còn N, O, P. Phần 4 chỉ sang Công báo 1367 + 1368; kho không có phần 5.",
        ],
    }
    with (output / "qcvn41.jsonl").open("x", encoding="utf-8") as file:
        for chunk in chunks:
            print(json.dumps(chunk, ensure_ascii=False), file=file)
    with (output / "report.json").open("x", encoding="utf-8") as file:
        print(json.dumps(report, ensure_ascii=False, indent=2), file=file)
