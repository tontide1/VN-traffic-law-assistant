"""Bộ dựng gói đóng băng `corpus_v3/` ngoại tuyến từ `corpus_v2/` + QCVN 41:2024/BGTVT (ADR-0014).

Chạy hoàn toàn ngoại tuyến, không sửa đổi `corpus_v2/` tại chỗ. Token counting và embedding
được truyền qua callback để tách phụ thuộc ONNX (`embedding-service`) khỏi `backend/`.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
from array import array
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from traffic_law_chatbot.corpus.integrity import (
    EMBEDDING_DIM,
    MAX_L2_NORM,
    MIN_L2_NORM,
    CorpusDataset,
    load_dataset,
)
from traffic_law_chatbot.corpus.npy import write_npy
from traffic_law_chatbot.corpus.qcvn import DOC_ID, MANIFEST, _chunks
from traffic_law_chatbot.corpus.qcvn_review import (
    PART5_SHA256,
    PART5_URL,
    annex_review,
    review_annex_m,
    review_annex_p,
    review_tables,
)
from traffic_law_chatbot.pipeline.citation_check import check_citations, extract_legal_numbers
from traffic_law_chatbot.pipeline.types import EvidenceChunk

PART5_REL_PATH = "sources/51-2024-TT-BGTVT.congbao-p5.pdf"
QCVN_STANDARD_HEADER = "Thông tư 51/2024/TT-BGTVT — QCVN 41:2024/BGTVT"
QCVN_SOFT_TOKEN_LIMIT = 512
QCVN_HARD_TOKEN_LIMIT = 768
# Hai đoạn Phụ lục K nằm sát trần cứng 768 khi kèm ngữ cảnh, bắt buộc tách nhỏ (ADR-0014 §3).
SPLIT_TEXT_STARTS = frozenset({3760, 4050})
# Công thức (1) dòng 2881-2883 (p2:93) được phê duyệt bổ sung thủ công (ADR-0014 §3).
FORMULA_1_START = 2866
FORMULA_1_BROKEN = "V2W\n(khi V ≤ 60 km/h) (1)\n155"
FORMULA_1_APPROVED = "L = V²W / 155 (khi V ≤ 60 km/h) (1)"
FORMULA_1_FOOTNOTE = {
    "anchor": "cong_thuc_1",
    "text": (
        "Công thức (1) (order 2881-2883, p2:93) được khôi phục thủ công có ký duyệt từ bản in Công báo: "
        "L = V²W / 155 (khi V ≤ 60 km/h)."
    ),
}
VISUAL_ONLY_FOOTNOTE = {
    "anchor": "visual_only",
    "text": (
        "Mục visual_only: chỉ mang nhãn, tiêu đề nhận diện và tham chiếu trang Công báo; "
        "không suy kích thước, tọa độ hay tỷ lệ hình học từ văn bản thô."
    ),
}
PRIVATE_GLYPH_RE = re.compile(r"[\ue000-\uf8ff\ufffd§¬Þ¹]")

TokenCounter = Callable[[str], int]
TextEmbedder = Callable[[Sequence[str]], Sequence[Sequence[float]]]


@dataclass(frozen=True, slots=True)
class BuildV3Result:
    output_dir: Path
    manifest_sha256: str
    total_chunks: int
    qcvn_chunks: int
    qcvn_text_chunks: int
    qcvn_table_chunks: int
    qcvn_visual_chunks: int
    max_qcvn_tokens: int


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _format_pages(part: int, pages: Sequence[int]) -> str:
    if len(pages) == 2 and pages[0] == pages[1]:
        return f"phần {part}, trang PDF {pages[0]}"
    if len(pages) == 2:
        return f"phần {part}, trang PDF {pages[0]}-{pages[1]}"
    return f"phần {part}, trang PDF {', '.join(str(p) for p in pages)}"


def _make_chunk(
    *,
    chunk_id: str,
    provision_id: str,
    kind: str,
    part: str | None,
    section: str | None,
    section_title: str | None,
    header: str,
    body: str,
    n_tokens: int,
    footnotes: list[dict[str, str]],
    visual_only: bool = False,
) -> dict:
    return {
        "chunk_id": chunk_id,
        "provision_id": provision_id,
        "doc_id": DOC_ID,
        "kind": kind,
        "part": part,
        "clause_id": None,
        "chapter": None,
        "chapter_title": None,
        "section": section,
        "section_title": section_title,
        "header": header,
        "body": body,
        "text": f"{header}\n{body}",
        "n_tokens": n_tokens,
        "footnotes": footnotes,
        "status": "con_hieu_luc",
        "via": [],
        "repealed_payload": [],
        "visual_only": visual_only,
    }


def _split_lines_under_limit(
    *,
    header: str,
    prefix_lines: Sequence[str],
    item_lines: Sequence[str],
    suffix_lines: Sequence[str],
    count_tokens: TokenCounter,
    max_tokens: int,
) -> list[str]:
    """Tách danh sách dòng/hàng thành nhiều đoạn sao cho mỗi đoạn kèm ngữ cảnh đều ≤ `max_tokens`."""
    bodies: list[str] = []
    current: list[str] = []

    def _render(items: Sequence[str], *, include_suffix: bool) -> str:
        lines = [*prefix_lines, *items]
        if include_suffix:
            lines.extend(suffix_lines)
        return "\n".join(lines)

    for idx, line in enumerate(item_lines):
        is_last = idx == len(item_lines) - 1
        candidate = [*current, line]
        candidate_body = _render(candidate, include_suffix=is_last)
        if current and count_tokens(f"{header}\n{candidate_body}") > max_tokens:
            bodies.append(_render(current, include_suffix=False))
            current = [line]
        else:
            current = candidate
    if current or not bodies:
        bodies.append(_render(current, include_suffix=True))
    return bodies


def _build_qcvn_text_chunks(
    raw_chunks: Sequence[dict],
    count_tokens: TokenCounter,
) -> list[dict]:
    built: list[dict] = []
    for raw in raw_chunks:
        if "front_matter" in raw["review_flags"]:
            continue
        body = raw["review_text"] if "encoding" in raw["review_flags"] else raw["text"]
        footnotes: list[dict[str, str]] = [
            {
                "anchor": "nguon",
                "text": f"Nguồn: {raw['source_pdf']} (order {raw['start']}-{raw['end']}).",
            }
        ]
        if raw["start"] == FORMULA_1_START:
            if FORMULA_1_BROKEN not in body:
                raise ValueError("Không tìm thấy cụm công thức (1) cần khôi phục tại order 2881-2883")
            body = body.replace(FORMULA_1_BROKEN, FORMULA_1_APPROVED, 1)
            footnotes.append(FORMULA_1_FOOTNOTE)

        if PRIVATE_GLYPH_RE.search(body):
            raise ValueError(f"Đoạn trích {raw['chunk_id']} vẫn còn ký tự lỗi font sau khi áp review_text")

        header_lines = [QCVN_STANDARD_HEADER]
        if raw["section"]:
            header_lines.append(raw["section"])
        if raw["start"] != raw["item_start"] and raw["heading"]:
            header_lines.append(raw["heading"])
        header = "\n".join(header_lines)
        provision_id = raw["chunk_id"]
        section = raw["section"] or None
        section_title = raw["heading"] or None

        if raw["start"] in SPLIT_TEXT_STARTS:
            lines = body.splitlines()
            # Giữ 3 dòng tiêu đề/đơn vị đầu bảng làm lời dẫn lặp lại cho từng nửa tách nhỏ.
            prefix = lines[:3]
            rest = lines[3:]
            parts = _split_lines_under_limit(
                header=header,
                prefix_lines=prefix,
                item_lines=rest,
                suffix_lines=[],
                count_tokens=count_tokens,
                max_tokens=QCVN_SOFT_TOKEN_LIMIT,
            )
            if len(parts) < 2:
                raise ValueError(f"Đoạn Phụ lục K {provision_id} phải được tách thành ít nhất 2 phần")
            for idx, part_body in enumerate(parts, start=1):
                n_tokens = count_tokens(f"{header}\n{part_body}")
                if n_tokens > QCVN_HARD_TOKEN_LIMIT:
                    raise ValueError(f"{provision_id}~{idx} vượt trần cứng {QCVN_HARD_TOKEN_LIMIT}: {n_tokens}")
                built.append(
                    _make_chunk(
                        chunk_id=f"{provision_id}~{idx}",
                        provision_id=provision_id,
                        kind="qcvn_text",
                        part="split",
                        section=section,
                        section_title=section_title,
                        header=header,
                        body=part_body,
                        n_tokens=n_tokens,
                        footnotes=list(footnotes),
                        visual_only=False,
                    )
                )
        else:
            n_tokens = count_tokens(f"{header}\n{body}")
            if n_tokens > QCVN_HARD_TOKEN_LIMIT:
                raise ValueError(f"{provision_id} vượt trần cứng {QCVN_HARD_TOKEN_LIMIT}: {n_tokens}")
            built.append(
                _make_chunk(
                    chunk_id=provision_id,
                    provision_id=provision_id,
                    kind="qcvn_text",
                    part=None,
                    section=section,
                    section_title=section_title,
                    header=header,
                    body=body,
                    n_tokens=n_tokens,
                    footnotes=footnotes,
                    visual_only=False,
                )
            )
    return built


def _format_table_row(columns: Sequence[str], row: Sequence[str]) -> str:
    parts = [f"{col}: {val}" for col, val in zip(columns, row, strict=True) if str(val).strip() != ""]
    return "- " + " | ".join(parts) if parts else "- (trống)"


def _emit_table_chunks(
    *,
    provision_id: str,
    section: str,
    section_title: str,
    header: str,
    prefix_lines: Sequence[str],
    row_lines: Sequence[str],
    suffix_lines: Sequence[str],
    footnotes: list[dict[str, str]],
    visual_only: bool,
    count_tokens: TokenCounter,
) -> list[dict]:
    kind = "qcvn_visual" if visual_only else "qcvn_table"
    full_body = "\n".join([*prefix_lines, *row_lines, *suffix_lines])
    full_tokens = count_tokens(f"{header}\n{full_body}")
    if full_tokens <= QCVN_SOFT_TOKEN_LIMIT:
        return [
            _make_chunk(
                chunk_id=provision_id,
                provision_id=provision_id,
                kind=kind,
                part=None,
                section=section,
                section_title=section_title,
                header=header,
                body=full_body,
                n_tokens=full_tokens,
                footnotes=list(footnotes),
                visual_only=visual_only,
            )
        ]

    parts = _split_lines_under_limit(
        header=header,
        prefix_lines=prefix_lines,
        item_lines=row_lines,
        suffix_lines=suffix_lines,
        count_tokens=count_tokens,
        max_tokens=QCVN_SOFT_TOKEN_LIMIT,
    )
    out: list[dict] = []
    for idx, part_body in enumerate(parts, start=1):
        n_tokens = count_tokens(f"{header}\n{part_body}")
        if n_tokens > QCVN_HARD_TOKEN_LIMIT:
            raise ValueError(f"{provision_id}~{idx} vượt trần cứng {QCVN_HARD_TOKEN_LIMIT}: {n_tokens}")
        out.append(
            _make_chunk(
                chunk_id=f"{provision_id}~{idx}" if len(parts) > 1 else provision_id,
                provision_id=provision_id,
                kind=kind,
                part="split" if len(parts) > 1 else None,
                section=section,
                section_title=section_title,
                header=header,
                body=part_body,
                n_tokens=n_tokens,
                footnotes=list(footnotes),
                visual_only=visual_only,
            )
        )
    return out


def _build_legacy_table_chunks(tables: Sequence[dict], count_tokens: TokenCounter) -> list[dict]:
    built: list[dict] = []
    for table in tables:
        tid = str(table["id"])
        is_visual = bool(table.get("visual_only"))
        if tid in {"N", "O"}:
            section = f"Phụ lục {tid}"
            title_line = f"Phụ lục {tid} — {table['title']}"
        elif tid.startswith(("A.", "G.", "I.", "K.")):
            section = f"Phụ lục {tid.split('.')[0]}"
            title_line = f"Bảng {tid} — {table['title']}"
        else:
            section = f"Bảng {tid}"
            title_line = f"Bảng {tid} — {table['title']}"
        header = f"{QCVN_STANDARD_HEADER}\n{title_line}"
        source_pdf = table["source_pdf"]
        pages_desc = _format_pages(table["part"], table["pages"])
        prefix = [f"Nguồn: {source_pdf} ({pages_desc})."]
        if is_visual:
            prefix.append(
                "Trạng thái hình học: visual_only (chỉ ghi nhãn, tiêu đề nhận diện và tham chiếu trang Công báo; "
                "không suy kích thước, tọa độ hay tỷ lệ hình học từ văn bản thô)."
            )
        prefix.append("Cột bảng: " + " | ".join(table["columns"]))
        row_lines = [_format_table_row(table["columns"], row) for row in table["rows"]]
        suffix = [f"Ghi chú nguồn: {table['note']}"] if table.get("note") else []
        footnotes = [{"anchor": "nguon", "text": f"Nguồn: {source_pdf} ({pages_desc})."}]
        if table.get("note"):
            footnotes.append({"anchor": "ghi_chu_nguon", "text": str(table["note"])})
        if is_visual:
            footnotes.append(VISUAL_ONLY_FOOTNOTE)

        built.extend(
            _emit_table_chunks(
                provision_id=f"{DOC_ID}:QCVN41:Bang:{tid}",
                section=section,
                section_title=str(table["title"]),
                header=header,
                prefix_lines=prefix,
                row_lines=row_lines,
                suffix_lines=suffix,
                footnotes=footnotes,
                visual_only=is_visual,
                count_tokens=count_tokens,
            )
        )
    return built


def _build_annex_p_chunks(annex_p: Sequence[dict], count_tokens: TokenCounter) -> list[dict]:
    built: list[dict] = []
    for table in annex_p:
        tid = str(table["id"])
        is_visual = bool(table.get("visual_only"))
        source_pdf = PART5_REL_PATH if table["part"] == 5 else str(table["source_pdf"])
        pages_desc = _format_pages(table["part"], table["pages"])
        header = f"{QCVN_STANDARD_HEADER}\nPhụ lục P ({table['section']}) — {table['title']}"
        prefix = [f"Nguồn: {source_pdf} ({pages_desc})."]
        if table.get("sign_codes"):
            prefix.append("Mã biển: " + ", ".join(table["sign_codes"]))
        # Không tự suy hay điền đơn vị cho 3 mục unit=None (ADR-0014 §4).
        if table.get("unit") is not None:
            prefix.append(f"Đơn vị theo nguồn: {table['unit']}")
        else:
            prefix.append("Đơn vị theo nguồn: không ghi nhãn đơn vị chung (giữ nguyên nguồn, không tự suy).")
        if is_visual:
            prefix.append(
                "Trạng thái hình học: visual_only (chỉ mang nhãn, tiêu đề nhận diện và tham chiếu trang Công báo; "
                "không suy kích thước, tọa độ hay tỷ lệ hình học từ văn bản thô)."
            )
        prefix.append("Cột bảng: " + " | ".join(table["columns"]))
        row_lines = [_format_table_row(table["columns"], row) for row in table["rows"]]
        suffix = [f"Ghi chú nguồn: {table['note']}"] if table.get("note") else []
        footnotes = [{"anchor": "nguon", "text": f"Nguồn: {source_pdf} ({pages_desc})."}]
        if table.get("note"):
            footnotes.append({"anchor": "ghi_chu_nguon", "text": str(table["note"])})
        if is_visual:
            footnotes.append(VISUAL_ONLY_FOOTNOTE)

        built.extend(
            _emit_table_chunks(
                provision_id=f"{DOC_ID}:QCVN41:{tid}",
                section=f"Phụ lục P — {table['section']}",
                section_title=str(table["title"]),
                header=header,
                prefix_lines=prefix,
                row_lines=row_lines,
                suffix_lines=suffix,
                footnotes=footnotes,
                visual_only=is_visual,
                count_tokens=count_tokens,
            )
        )
    return built


def _build_annex_m_chunks(annex_m: dict, count_tokens: TokenCounter) -> list[dict]:
    built: list[dict] = []
    for table in annex_m["tables"]:
        tid = str(table["id"])
        header = f"{QCVN_STANDARD_HEADER}\nPhụ lục M ({table['section']}) — {table['title']}"
        occ_desc = ", ".join(
            f"{occ['source_pdf']} ({_format_pages(occ['part'], occ['pages'])})" for occ in table["occurrences"]
        )
        prefix = [
            f"Đơn vị theo nguồn: {table['unit']}",
            f"Nguồn xuất hiện: {occ_desc}.",
            "Cột bảng: " + " | ".join(table["columns"]),
        ]
        row_lines = [_format_table_row(table["columns"], row) for row in table["rows"]]
        suffix = [f"Ghi chú nguồn: {table['note']}"] if table.get("note") else []
        footnotes = [{"anchor": "nguon", "text": f"Nguồn: {occ_desc}."}]
        if table.get("note"):
            footnotes.append({"anchor": "ghi_chu_nguon", "text": str(table["note"])})

        built.extend(
            _emit_table_chunks(
                provision_id=f"{DOC_ID}:QCVN41:{tid}",
                section=f"Phụ lục M — {table['section']}",
                section_title=str(table["title"]),
                header=header,
                prefix_lines=prefix,
                row_lines=row_lines,
                suffix_lines=suffix,
                footnotes=footnotes,
                visual_only=False,
                count_tokens=count_tokens,
            )
        )

    for sign in annex_m["signs"]:
        sid = str(sign["id"])
        header = (
            f"{QCVN_STANDARD_HEADER}\n"
            f"Phụ lục M ({sign['section']}) — Hình vẽ biển {sign['code']}: {sign['title']}"
        )
        page_desc = f"phần {sign['part']}, trang PDF {sign['page']}, mục thứ {sign['order']}"
        lines = [
            f"Mã biển: {sign['code']} — {sign['title']}",
            f"Bảng kích thước z(mm) áp dụng: {sign['table_id']}",
            f"Tham chiếu Công báo: {sign['source_pdf']} ({page_desc}).",
            (
                "Trạng thái hình học: visual_only (chỉ mang nhãn, tiêu đề nhận diện và tham chiếu trang Công báo; "
                "không suy kích thước, tọa độ hay tỷ lệ hình học từ văn bản thô)."
            ),
        ]
        footnotes = [
            {"anchor": "nguon", "text": f"Nguồn: {sign['source_pdf']} ({page_desc})."},
            VISUAL_ONLY_FOOTNOTE,
        ]
        if sign.get("note"):
            lines.append(f"Ghi chú nguồn: {sign['note']}")
            footnotes.append({"anchor": "ghi_chu_nguon", "text": str(sign["note"])})
        body = "\n".join(lines)
        n_tokens = count_tokens(f"{header}\n{body}")
        if n_tokens > QCVN_HARD_TOKEN_LIMIT:
            raise ValueError(f"{sid} vượt trần cứng {QCVN_HARD_TOKEN_LIMIT}: {n_tokens}")
        built.append(
            _make_chunk(
                chunk_id=f"{DOC_ID}:QCVN41:{sid}",
                provision_id=f"{DOC_ID}:QCVN41:{sid}",
                kind="qcvn_visual",
                part=None,
                section=f"Phụ lục M — {sign['section']}",
                section_title=f"{sign['code']}: {sign['title']}",
                header=header,
                body=body,
                n_tokens=n_tokens,
                footnotes=footnotes,
                visual_only=True,
            )
        )
    return built


def verify_qcvn_chunks_citation_check(chunks: Sequence[dict]) -> None:
    """Quét toàn bộ đoạn trích QCVN 41 mới qua `extract_legal_numbers` và `check_citations` (ADR-0014)."""
    for chunk in chunks:
        text = chunk["text"]
        # Phải chạy không ném ngoại lệ trên toàn văn đoạn trích.
        extract_legal_numbers(text)
        evidence = EvidenceChunk(
            n=1,
            chunk_id=chunk["chunk_id"],
            dia_chi=chunk["chunk_id"],
            noi_dung=chunk["body"],
            doc_id=chunk["doc_id"],
            check_text=chunk["text"],
            so_hieu=chunk["doc_id"],
            hieu_luc="con_hieu_luc",
        )
        # Kiểm trích dẫn trên câu đối chiếu trích từ chính chunk không được ném ngoại lệ.
        first_line = chunk["body"].splitlines()[0] if chunk["body"] else chunk["header"]
        check_citations(f"{first_line} [1].", [evidence])


def _write_jsonl(path: Path, rows: Sequence[dict]) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def _update_documents_for_v3(documents: Sequence[dict]) -> list[dict]:
    updated: list[dict] = []
    found = False
    for doc in documents:
        copy = dict(doc)
        if copy["doc_id"] == DOC_ID:
            found = True
            sources = list(copy["sources"])
            if PART5_REL_PATH not in sources:
                sources.append(PART5_REL_PATH)
            copy["sources"] = sources
            copy["status_note"] = (
                "đơn vị 9; PDF 5 part (p1-p5 Công báo số 1359+1360 đến 1367+1368 ngày 19/12/2024; "
                "bổ sung p5 và nạp phụ lục QCVN 41:2024/BGTVT theo ADR-0014)."
            )
        updated.append(copy)
    if not found:
        raise ValueError(f"Không tìm thấy văn bản {DOC_ID} trong documents.jsonl")
    return updated


def _update_provenance_for_v3(provenance_dir: Path) -> None:
    sources_md = provenance_dir / "sources.md"
    md_text = sources_md.read_text(encoding="utf-8")
    p4_token = "`sources/51-2024-TT-BGTVT.congbao-p4.pdf`"
    p5_token = f"`{PART5_REL_PATH}`"
    if p4_token in md_text and p5_token not in md_text:
        md_text = md_text.replace(p4_token, f"{p4_token}, {p5_token}", 1)
    note_line = (
        f"\n- Bổ sung `corpus_v3` (ADR-0014): `{PART5_REL_PATH}` — Công báo số `1367 + 1368` ngày 19-12-2024 "
        f"(SHA-256 `{PART5_SHA256}`, nguồn {PART5_URL}), phủ Phụ lục P (`p5:1-45`).\n"
    )
    if PART5_SHA256 not in md_text:
        md_text = md_text.rstrip("\n") + "\n" + note_line
    sources_md.write_text(md_text, encoding="utf-8")

    units_toml = provenance_dir / "units.toml"
    toml_text = units_toml.read_text(encoding="utf-8")
    old_list = (
        'sources = ["sources/51-2024-TT-BGTVT.congbao-p1.pdf", '
        '"sources/51-2024-TT-BGTVT.congbao-p2.pdf", '
        '"sources/51-2024-TT-BGTVT.congbao-p3.pdf", '
        '"sources/51-2024-TT-BGTVT.congbao-p4.pdf"]'
    )
    new_list = (
        'sources = ["sources/51-2024-TT-BGTVT.congbao-p1.pdf", '
        '"sources/51-2024-TT-BGTVT.congbao-p2.pdf", '
        '"sources/51-2024-TT-BGTVT.congbao-p3.pdf", '
        '"sources/51-2024-TT-BGTVT.congbao-p4.pdf", '
        f'"{PART5_REL_PATH}"]'
    )
    if old_list in toml_text:
        toml_text = toml_text.replace(old_list, new_list, 1)
        units_toml.write_text(toml_text, encoding="utf-8")


def _write_manifest(root: Path) -> str:
    entries: list[str] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if rel == "MANIFEST.sha256":
            continue
        entries.append(f"{_sha256_file(path)}  {rel}")
    manifest_text = "\n".join(entries) + "\n"
    manifest_path = root / "MANIFEST.sha256"
    manifest_path.write_text(manifest_text, encoding="utf-8")
    return hashlib.sha256(manifest_path.read_bytes()).hexdigest()


def _write_v3_docs(
    output_dir: Path,
    *,
    base_corpus_dir: Path,
    total_chunks: int,
    qcvn_chunks: int,
    qcvn_text_chunks: int,
    qcvn_table_chunks: int,
    qcvn_visual_chunks: int,
    source_files: int,
) -> None:
    (output_dir / ".gitignore").write_text(
        (base_corpus_dir / ".gitignore").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    readme = f"""# Bộ dữ liệu pháp luật giao thông đường bộ Việt Nam — corpus v3.0

Bản phát hành đóng băng `corpus_v3` theo `docs/adr/0014-corpus-v3-qcvn41-annex-contract.md`:
giữ nguyên toàn bộ nền `corpus_v2` (50 văn bản, 32.040 provision, 4.947 quan hệ, 3.190 chunk gốc,
3 bản sửa lỗi HTML của Nghị định `168/2024/NĐ-CP`, bất biến `repealed_payload`), đồng thời bổ sung
nguồn Công báo phần 5 (`sources/51-2024-TT-BGTVT.congbao-p5.pdf`, SHA-256 `{PART5_SHA256}`) và
đưa **QCVN 41:2024/BGTVT** (`51/2024/TT-BGTVT`) vào truy hồi.

## 1. Số liệu tổng hợp (`dataset.json`)

- **Tổng văn bản**: 50 (`38` `loaded=true`, `28` `index=true`)
- **Tổng tệp nguồn (`sources/`)**: {source_files} (65 tệp của `corpus_v2` + `51-2024-TT-BGTVT.congbao-p5.pdf`)
- **Tổng đoạn trích (`data/chunks.jsonl`)**: {total_chunks}
  - `3.190` đoạn trích nền `corpus_v2` (giữ nguyên thứ tự hàng `0..3189` và vector nhúng)
  - `{qcvn_chunks}` đoạn trích QCVN 41:2024/BGTVT mới:
    - `{qcvn_text_chunks}` đoạn trích phần chữ (`kind = "qcvn_text"`, loại 3 `front_matter`,
      áp `review_text` cho 15 đoạn lỗi font, bổ sung công thức `(1)` `L = V²W / 155`,
      tách nhỏ riêng `Phụ lục K` `K.1`/`K.2`)
    - `{qcvn_table_chunks}` đoạn trích bảng thông số có cấu trúc (`kind = "qcvn_table"`:
      14 bảng phần chữ + Bảng `N` + 66 bảng Phụ lục P + 16 bảng `z(mm)` Phụ lục M,
      giữ nguyên 3 mục `unit = null` và toàn bộ ghi chú mâu thuẫn nguồn)
    - `{qcvn_visual_chunks}` đoạn trích hình vẽ/biểu tượng `visual_only = true`
      (`kind = "qcvn_visual"`: Bảng `3` + Bảng `O` + 2 bản vẽ Phụ lục P + 346 mục hình biển Phụ lục M)
- **Embeddings**: `AITeamVN/Vietnamese_Embedding` (ONNX CPU, 1024 chiều float32 L2-normalized,
  `chunks.npy` shape `({total_chunks}, 1024)`).

## 2. Toàn vẹn và Rollback

- Kiểm toàn vẹn: `cd corpus_v3 && sha256sum -c MANIFEST.sha256`.
- `corpus_v2/` được giữ nguyên chỉ đọc để rollback đồng bộ
  (`CORPUS_DIR_HOST=../corpus_v2` + bản sao lưu DB `2.0` + backend tương thích `2.0`).
"""
    (output_dir / "README.md").write_text(readme, encoding="utf-8")

    base_schema = (base_corpus_dir / "SCHEMA.md").read_text(encoding="utf-8")
    v3_addendum = f"""

## 7. Mở rộng `corpus v3.0` — QCVN 41:2024/BGTVT (ADR-0014)

- `data/chunks.jsonl` bổ sung `{qcvn_chunks}` đoạn trích của `51/2024/TT-BGTVT`
  ngay sau 3.190 đoạn trích nền `corpus_v2`:
  - `kind`: bổ sung 3 giá trị `qcvn_text`, `qcvn_table`, `qcvn_visual` (cột `chunks.kind` không giới hạn enum).
  - `visual_only` (bool, mặc định `false` ở các đoạn cũ): đặt `true` tường minh cho đúng `350` mục
    `visual_only` (Bảng `3`, Bảng `O`, 2 bản vẽ Phụ lục P và 346 hình biển Phụ lục M).
  - `n_tokens`: đo theo `tokenizer.json` ONNX ghim
    (`8bf8afbfd11306bd872018c53bfdf2e160a56f8edbcf49933324404791c148d3`), mọi đoạn trích QCVN 41 đều `≤ 768`.
- `sources/` bổ sung `sources/51-2024-TT-BGTVT.congbao-p5.pdf` (SHA-256 `{PART5_SHA256}`).
"""
    (output_dir / "SCHEMA.md").write_text(
        base_schema.replace("# Schema bộ dữ liệu (corpus v2.0)", "# Schema bộ dữ liệu (corpus v3.0)", 1) + v3_addendum,
        encoding="utf-8",
    )


def build_corpus_v3(
    *,
    corpus_v2_dir: Path,
    part5_pdf: Path,
    output_dir: Path,
    count_tokens: TokenCounter,
    embed_texts: TextEmbedder,
    built_at: date | None = None,
) -> BuildV3Result:
    """Dựng thư mục `corpus_v3/` hoàn chỉnh và kiểm toàn vẹn trước khi trả về."""
    corpus_v2_dir = Path(corpus_v2_dir).resolve()
    part5_pdf = Path(part5_pdf).resolve()
    output_dir = Path(output_dir).resolve()
    if output_dir == corpus_v2_dir or output_dir.is_relative_to(corpus_v2_dir):
        raise ValueError("Thư mục đầu ra corpus_v3 phải nằm ngoài corpus_v2")
    if output_dir.exists() and any(output_dir.iterdir()):
        raise ValueError(f"Thư mục đầu ra đã tồn tại và không rỗng: {output_dir}")

    corpus_v2: CorpusDataset = load_dataset(corpus_v2_dir)
    if corpus_v2.dataset_version != "2.0" or corpus_v2.manifest_sha256 != MANIFEST:
        raise ValueError("Đầu vào phải là bản đóng băng corpus_v2 (version=2.0, manifest af5044ed1c11...)")
    if not part5_pdf.is_file() or _sha256_file(part5_pdf) != PART5_SHA256:
        raise ValueError(f"SHA-256 không khớp PDF Công báo phần 5 ({PART5_SHA256}): {part5_pdf}")

    rows_51 = {r["order"]: r for r in corpus_v2.provisions if r["doc_id"] == DOC_ID}
    sources_51 = next(d["sources"] for d in corpus_v2.documents if d["doc_id"] == DOC_ID)
    annex_review(sources_51, part5_pdf)
    tables = review_tables(rows_51, sources_51)
    annex_m = review_annex_m(sources_51)
    annex_p = review_annex_p(sources_51, part5_pdf)
    raw_qcvn = list(_chunks(rows_51, sources_51, tables))

    qcvn_text_chunks = _build_qcvn_text_chunks(raw_qcvn, count_tokens)
    qcvn_legacy_tables = _build_legacy_table_chunks(tables, count_tokens)
    qcvn_annex_p = _build_annex_p_chunks(annex_p, count_tokens)
    qcvn_annex_m = _build_annex_m_chunks(annex_m, count_tokens)

    qcvn_all = [*qcvn_text_chunks, *qcvn_legacy_tables, *qcvn_annex_p, *qcvn_annex_m]
    # Kiểm chứng không trùng chunk_id và quét citation_check 0 ngoại lệ (ADR-0014).
    all_chunks = [*corpus_v2.chunks, *qcvn_all]
    chunk_ids = [c["chunk_id"] for c in all_chunks]
    if len(chunk_ids) != len(set(chunk_ids)):
        dups = [cid for cid, cnt in Counter(chunk_ids).items() if cnt > 1][:5]
        raise ValueError(f"Phát hiện chunk_id trùng trong corpus_v3: {dups}")

    verify_qcvn_chunks_citation_check(qcvn_all)

    # Nhúng toàn bộ chunk QCVN 41 mới; giữ nguyên vector 3.190 chunk nền corpus_v2.
    new_vectors = embed_texts([c["text"] for c in qcvn_all])
    if len(new_vectors) != len(qcvn_all):
        raise ValueError(f"embed_texts trả về {len(new_vectors)} vector, cần {len(qcvn_all)}")

    combined_values = array("f", corpus_v2.embeddings.values)
    norm_min = float(corpus_v2.dataset["embedding"]["norm_min"])
    norm_max = float(corpus_v2.dataset["embedding"]["norm_max"])
    for idx, vec in enumerate(new_vectors):
        if len(vec) != EMBEDDING_DIM:
            raise ValueError(f"Vector mới hàng {idx} có {len(vec)} chiều, cần {EMBEDDING_DIM}")
        row_f32 = array("f", vec)
        norm = math.sqrt(math.fsum(v * v for v in row_f32))
        if not MIN_L2_NORM <= norm <= MAX_L2_NORM:
            raise ValueError(f"Vector mới hàng {idx} chưa chuẩn hoá L2 (norm={norm:.6f})")
        norm_min = min(norm_min, norm)
        norm_max = max(norm_max, norm)
        combined_values.extend(row_f32)

    # Tạo cấu trúc thư mục đích.
    output_dir.mkdir(parents=True, exist_ok=True)
    for sub in ("sources", "extracted", "provenance"):
        shutil.copytree(corpus_v2_dir / sub, output_dir / sub)
    shutil.copy2(part5_pdf, output_dir / PART5_REL_PATH)
    _update_provenance_for_v3(output_dir / "provenance")

    data_dir = output_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    updated_docs = _update_documents_for_v3(corpus_v2.documents)
    _write_jsonl(data_dir / "documents.jsonl", updated_docs)
    shutil.copy2(corpus_v2_dir / "data" / "provisions.jsonl", data_dir / "provisions.jsonl")
    shutil.copy2(corpus_v2_dir / "data" / "relations.jsonl", data_dir / "relations.jsonl")
    _write_jsonl(data_dir / "chunks.jsonl", all_chunks)

    emb_dir = output_dir / "embeddings"
    emb_dir.mkdir(parents=True, exist_ok=True)
    write_npy(emb_dir / "chunks.npy", combined_values, (len(all_chunks), EMBEDDING_DIM))
    emb_meta = [
        {
            "vector_row": row_idx,
            "chunk_id": chunk["chunk_id"],
            "doc_id": chunk["doc_id"],
            "provision_id": chunk["provision_id"],
            "clause_id": chunk["clause_id"],
            "kind": chunk["kind"],
            "part": chunk["part"],
            "status": chunk["status"],
        }
        for row_idx, chunk in enumerate(all_chunks)
    ]
    _write_jsonl(emb_dir / "chunks.jsonl", emb_meta)

    source_files_count = sum(1 for p in (output_dir / "sources").iterdir() if p.is_file())
    qcvn_table_count = sum(1 for c in qcvn_all if c["kind"] == "qcvn_table")
    qcvn_visual_count = sum(1 for c in qcvn_all if c["kind"] == "qcvn_visual")
    max_qcvn_tokens = max(c["n_tokens"] for c in qcvn_all)

    dataset_json = {
        "name": corpus_v2.dataset["name"],
        "version": "3.0",
        "built_at": (built_at or date.today()).isoformat(),
        "downloaded_at": corpus_v2.dataset["downloaded_at"],
        "scope": corpus_v2.dataset["scope"],
        "counts": {
            "documents": len(updated_docs),
            "documents_loaded": sum(1 for d in updated_docs if d["loaded"]),
            "documents_indexed": sum(1 for d in updated_docs if d["index"]),
            "provisions": len(corpus_v2.provisions),
            "chunks": len(all_chunks),
            "relations": len(corpus_v2.relations),
            "source_files": source_files_count,
        },
        "document_status": dict(Counter(d["status"] for d in updated_docs)),
        "document_type": dict(Counter(d["type"] for d in updated_docs)),
        "provision_status": dict(Counter(p["status"] for p in corpus_v2.provisions)),
        "embedding": {
            **corpus_v2.dataset["embedding"],
            "rows": len(all_chunks),
            "norm_min": norm_min,
            "norm_max": norm_max,
            "chunk_id_matched": len(all_chunks),
            "chunk_id_unmatched": 0,
        },
        "qcvn41": {
            "doc_id": DOC_ID,
            "part5_source": PART5_REL_PATH,
            "part5_sha256": PART5_SHA256,
            "chunks_total": len(qcvn_all),
            "chunks_text": len(qcvn_text_chunks),
            "chunks_table": qcvn_table_count,
            "chunks_visual_only": qcvn_visual_count,
            "max_tokens": max_qcvn_tokens,
            "base_corpus_manifest_sha256": MANIFEST,
        },
    }
    (output_dir / "dataset.json").write_text(
        json.dumps(dataset_json, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    _write_v3_docs(
        output_dir,
        base_corpus_dir=corpus_v2_dir,
        total_chunks=len(all_chunks),
        qcvn_chunks=len(qcvn_all),
        qcvn_text_chunks=len(qcvn_text_chunks),
        qcvn_table_chunks=qcvn_table_count,
        qcvn_visual_chunks=qcvn_visual_count,
        source_files=source_files_count,
    )

    manifest_sha256 = _write_manifest(output_dir)
    return BuildV3Result(
        output_dir=output_dir,
        manifest_sha256=manifest_sha256,
        total_chunks=len(all_chunks),
        qcvn_chunks=len(qcvn_all),
        qcvn_text_chunks=len(qcvn_text_chunks),
        qcvn_table_chunks=qcvn_table_count,
        qcvn_visual_chunks=qcvn_visual_count,
        max_qcvn_tokens=max_qcvn_tokens,
    )
