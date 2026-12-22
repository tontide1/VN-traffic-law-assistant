"""Hồi quy cách dựng đoạn trích QCVN 41: visual_only, đơn vị bảng và tách Phụ lục K."""

from __future__ import annotations

import pytest

from traffic_law_chatbot.config import DEFAULT_CORPUS_DIR
from traffic_law_chatbot.corpus.build_v3 import (
    DOC_ID,
    MANIFEST,
    SPLIT_TEXT_STARTS,
    _build_annex_m_chunks,
    _build_annex_p_chunks,
    _build_legacy_table_chunks,
    _build_qcvn_text_chunks,
    verify_qcvn_chunks_citation_check,
)
from traffic_law_chatbot.corpus.integrity import load_dataset
from traffic_law_chatbot.corpus.qcvn import _chunks
from traffic_law_chatbot.corpus.qcvn_review import review_tables
from traffic_law_chatbot.pipeline.citation_check import check_citations
from traffic_law_chatbot.pipeline.types import EvidenceChunk


def _words_tokens(text: str) -> int:
    return len(text.split())


def _evidence(chunk: dict) -> EvidenceChunk:
    return EvidenceChunk(
        n=1,
        chunk_id=chunk["chunk_id"],
        dia_chi=chunk["chunk_id"],
        noi_dung=chunk["body"],
        doc_id=chunk["doc_id"],
        check_text=chunk["text"],
        so_hieu=chunk["doc_id"],
        hieu_luc="con_hieu_luc",
    )


def _legacy_table(
    table_id: str, *, visual_only: bool, columns: list[str], rows: list[list[str]], note: str = ""
) -> dict:
    return {
        "id": table_id,
        "title": f"Bảng thử {table_id}",
        "part": 1 if table_id in {"3", "O"} else 4,
        "pages": [18, 18] if table_id == "3" else [77, 80],
        "source_pdf": "sources/51-2024-TT-BGTVT.congbao-p1.pdf",
        "columns": columns,
        "rows": rows,
        "note": note,
        "visual_only": visual_only,
    }


def _annex_p_table(
    table_id: str,
    *,
    unit: str | None,
    columns: list[str],
    rows: list[list[str]],
    visual_only: bool = False,
    sign_codes: list[str] | None = None,
    note: str = "",
) -> dict:
    section = ".".join(table_id.split(".")[:2])
    return {
        "id": table_id,
        "section": section,
        "title": f"Biển thử {table_id}",
        "part": 4,
        "pages": [81, 81],
        "source_pdf": "sources/51-2024-TT-BGTVT.congbao-p4.pdf",
        "sign_codes": sign_codes or [table_id.split(".")[-1]],
        "unit": unit,
        "columns": columns,
        "rows": rows,
        "note": note,
        "visual_only": visual_only,
    }


def _annex_m_table(table_id: str, *, rows: list[list[str]], columns: list[str], note: str = "") -> dict:
    return {
        "id": table_id,
        "section": "M.4",
        "title": f"Trị số z(mm) — Biển thử {table_id}",
        "unit": "mm",
        "columns": columns,
        "rows": rows,
        "occurrences": [
            {"part": 4, "pages": [50, 50], "source_pdf": "sources/51-2024-TT-BGTVT.congbao-p4.pdf"}
        ],
        "note": note,
    }


def test_visual_only_tables_render_labels_without_rows_or_dimensions() -> None:
    tables = [
        _legacy_table(
            "3",
            visual_only=True,
            columns=["Hàng hình", "Cột từ trái sang", "Nhãn"],
            rows=[["1", "1", "Ô tô"], ["2", "5", "Xe đạp"]],
        ),
        _legacy_table(
            "O",
            visual_only=True,
            columns=["Mục", "Loại đường", "Mẫu", "Cỡ chữ (cm)", "Rộng", "Cao", "R", "Màu nền"],
            rows=[
                ["O.a", "Đường cao tốc", "CT.09", "40", "150", "70", "3", "Vàng huỳnh quang"],
                ["O.b", "Quốc lộ", "QL.91B", "33", "120", "55", "2,4", "Trắng"],
            ],
            note="Màng phản quang loại VIII, IX, XI cấu trúc kim cương. Rộng 150.",
        ),
    ]
    annex_p_visual = _annex_p_table(
        "P.3.phan-lan-toc-do",
        unit=None,
        visual_only=True,
        sign_codes=["IE.452"],
        columns=["Mẫu", "Rộng tổng", "Cao tổng", "Đường kính biển tốc độ", "Bán kính góc"],
        rows=[["120 / 60", "4130", "2810", "1200", "R100"]],
        note="Trang chỉ có bản vẽ (tổng 4130x2810), không ghi đơn vị.",
    )

    built = _build_legacy_table_chunks(tables, _words_tokens) + _build_annex_p_chunks([annex_p_visual], _words_tokens)
    assert len(built) == 3
    by_id = {chunk["provision_id"]: chunk for chunk in built}

    for chunk in built:
        assert chunk["kind"] == "qcvn_visual"
        assert chunk["visual_only"] is True
        assert chunk["part"] is None
        assert chunk["chunk_id"] == chunk["provision_id"]
        assert "Cột bảng:" not in chunk["body"]
        assert "Ghi chú nguồn:" not in chunk["body"]
        assert all(not line.startswith("- ") for line in chunk["body"].splitlines())
        assert [item["anchor"] for item in chunk["footnotes"]] == ["nguon", "visual_only"]

    table_3 = by_id[f"{DOC_ID}:QCVN41:Bang:3"]["body"]
    assert "Nhãn: Ô tô; Xe đạp" in table_3
    assert "Hàng hình" not in table_3 and "Cột từ trái sang" not in table_3

    table_o = by_id[f"{DOC_ID}:QCVN41:Bang:O"]["body"]
    assert "Mục: O.a; O.b" in table_o
    for dimension in ("150", "70", "CT.09", "Màng phản quang"):
        assert dimension not in table_o

    p3 = by_id[f"{DOC_ID}:QCVN41:P.3.phan-lan-toc-do"]["body"]
    assert "Mã biển: IE.452" in p3
    assert "phần 4, trang PDF 81" in p3
    assert "4130" not in p3 and "Rộng tổng" not in p3
    assert "Trạng thái hình học: visual_only" in p3


def test_annex_m_sign_stays_single_visual_chunk_without_table_rows() -> None:
    annex_m = {
        "tables": [],
        "signs": [
            {
                "id": "M.4.I.440",
                "section": "M.4",
                "part": 4,
                "page": 50,
                "order": 2,
                "code": "I.440",
                "title": "Đường đang thi công",
                "table_id": "M.4.z.i440",
                "source_pdf": "sources/51-2024-TT-BGTVT.congbao-p4.pdf",
                "note": "Bảng z(mm) riêng đặt ngay dưới hình I.440 (75 / 56.25 / 37,5).",
            }
        ],
    }
    built = _build_annex_m_chunks(annex_m, _words_tokens)
    assert len(built) == 1
    chunk = built[0]
    assert chunk["kind"] == "qcvn_visual" and chunk["visual_only"] is True
    assert chunk["provision_id"] == chunk["chunk_id"] == f"{DOC_ID}:QCVN41:M.4.I.440"
    assert "Mã biển: I.440 — Đường đang thi công" in chunk["body"]
    assert "Bảng kích thước z(mm) áp dụng: M.4.z.i440" in chunk["body"]
    assert "phần 4, trang PDF 50" in chunk["body"]
    assert "Trạng thái hình học: visual_only" in chunk["body"]
    assert "- " not in chunk["body"]
    assert "56.25" not in chunk["text"]
    assert all("56.25" not in note["text"] for note in chunk["footnotes"])


def test_annex_p_and_m_rows_attach_source_units_and_citation_check_enforces_them() -> None:
    ie450a = _annex_p_table(
        "P.1.IE.450a",
        unit="cm",
        columns=["Hạng mục", "Màu sắc", "Vật liệu", "Kiểu chữ & Kích thước", "Ghi chú"],
        rows=[
            ["Chữ/Số/Khung", "Trắng", "Màng phản quang", "gt2; H₁=40; k₂=H₂=33; h₂=25", ""],
            ["Biểu tượng đường cao tốc", "Trắng", "Màng phản quang", "100 x 70", ""],
        ],
        note="Trên hình: kích thước mắt lưới = 10 x 10 mm.",
    )
    m_i440 = _annex_m_table(
        "M.4.z.i440",
        columns=["Loại đường", "Đường đôi ngoài đô thị", "Đường thông thường", "Đường đô thị"],
        rows=[["z(mm)", "75", "56.25", "37,5"]],
        note="Giữ nguyên dấu phân cách thập phân bản in: 56.25 (dấu chấm) và 37,5 (dấu phẩy).",
    )

    chunks = _build_annex_p_chunks([ie450a], _words_tokens) + _build_annex_m_chunks(
        {"tables": [m_i440], "signs": []}, _words_tokens
    )
    by_id = {chunk["provision_id"]: chunk for chunk in chunks}

    ie_chunk = by_id[f"{DOC_ID}:QCVN41:P.1.IE.450a"]
    assert "H₁=40 cm; k₂=H₂=33 cm; h₂=25 cm" in ie_chunk["body"]
    assert "100 cm x 70 cm" in ie_chunk["body"]
    assert "gt2 cm" not in ie_chunk["body"]
    assert "10 x 10 mm" in ie_chunk["body"]
    assert "10 x 10 mm mm" not in ie_chunk["body"]
    ie_evidence = _evidence(ie_chunk)
    assert check_citations("Chiều cao là 40 cm [1].", [ie_evidence]).status == "answer"
    wrong_ie = check_citations("Chiều cao là 40 mm [1].", [ie_evidence])
    assert wrong_ie.status == "answer_warning"
    assert [error.kind for error in wrong_ie.soft_errors] == ["con_so_khong_khop"]

    m_chunk = by_id[f"{DOC_ID}:QCVN41:M.4.z.i440"]
    assert "Đường đôi ngoài đô thị: 75 mm" in m_chunk["body"]
    assert "Đường thông thường: 56.25 mm" in m_chunk["body"]
    assert "Đường đô thị: 37,5 mm" in m_chunk["body"]
    m_evidence = _evidence(m_chunk)
    assert check_citations("Đường thông thường: 56.25 mm [1].", [m_evidence]).status == "answer"
    wrong_m = check_citations("Đường thông thường: 56.25 cm [1].", [m_evidence])
    assert wrong_m.status == "answer_warning"
    assert [error.kind for error in wrong_m.soft_errors] == ["con_so_khong_khop"]

    verify_qcvn_chunks_citation_check(chunks)

    # Bỏ hết đơn vị khỏi hàng bảng phải bị quét phát hiện, không chỉ ném ngoại lệ hình thức.
    broken = {**m_chunk, "footnotes": [{"text": "Ghi chú riêng: 10 mm"}]}
    for with_unit in ("75 mm", "56.25 mm", "37,5 mm"):
        broken["body"] = broken["body"].replace(with_unit, with_unit.removesuffix(" mm"))
    broken["text"] = f"{broken['header']}\n{broken['body']}"
    with pytest.raises(ValueError, match="thiếu trị số mang nhóm length_mm"):
        verify_qcvn_chunks_citation_check([broken])


def test_unit_null_table_and_non_length_markers_are_not_assigned_units() -> None:
    unit_null = _annex_p_table(
        "P.24.IE.472d",
        unit=None,
        columns=["Hạng mục", "Màu sắc", "Vật liệu", "Kiểu chữ & Kích thước", "Ghi chú"],
        rows=[["Chữ", "Đen", "Màng phản quang", "gt1; H₁=33; H₁'=25", "Đơn vị: mm"]],
        note="Không gán unit chung cho bảng; trên hình rộng 160, cao 100.",
    )
    p20 = _annex_p_table(
        "P.20.IE.468",
        unit="cm",
        columns=["A", "B", "C", "D", "E", "F"],
        rows=[["30", "12,5", "7,5", "45°", "80%", "1,6"]],
    )
    chunks = _build_annex_p_chunks([unit_null, p20], _words_tokens)
    by_id = {chunk["provision_id"]: chunk for chunk in chunks}

    null_chunk = by_id[f"{DOC_ID}:QCVN41:P.24.IE.472d"]
    assert "H₁=33; H₁'=25 | Ghi chú: Đơn vị: mm" in null_chunk["body"]
    assert "33 cm" not in null_chunk["body"] and "33 mm" not in null_chunk["body"]
    null_evidence = _evidence(null_chunk)
    assert check_citations("Giá trị 33 mm [1].", [null_evidence]).status == "answer_warning"

    p20_chunk = by_id[f"{DOC_ID}:QCVN41:P.20.IE.468"]
    assert "A: 30 cm" in p20_chunk["body"]
    assert "B: 12,5 cm" in p20_chunk["body"]
    assert "C: 7,5 cm" in p20_chunk["body"]
    assert "D: 45°" in p20_chunk["body"] and "45 cm" not in p20_chunk["body"]
    assert "E: 80%" in p20_chunk["body"] and "80 cm" not in p20_chunk["body"]
    assert "F: 1,6 cm" in p20_chunk["body"]
    verify_qcvn_chunks_citation_check(chunks)


def test_legacy_measurements_are_citable_with_their_source_units() -> None:
    corpus = load_dataset(DEFAULT_CORPUS_DIR)
    assert corpus.manifest_sha256 == MANIFEST
    rows = {row["order"]: row for row in corpus.provisions if row["doc_id"] == DOC_ID}
    sources = next(document["sources"] for document in corpus.documents if document["doc_id"] == DOC_ID)
    chunks = _build_legacy_table_chunks(review_tables(rows, sources), _words_tokens)
    examples = {
        "1": ("700 mm", "20 mm", "30 mm"),
        "4": ("60 km/h", "30,0 cm"),
        "46.5.3": ("80,0 cm",),
        "6": ("110 m",),
        "7": ("30 km/h", "50 km/h", "120 m", "12 m"),
        "56.3.2": ("60 km/h", "220 mm"),
        "A.1": ("50 m",),
        "G.1": ("120 m",),
        "I.3": ("300 mm",),
        "K.1": ("85,86 mm",),
        "K.2": ("57,10 mm",),
    }
    for tid, values in examples.items():
        chunk = next(c for c in chunks if c["provision_id"] == f"{DOC_ID}:QCVN41:Bang:{tid}")
        for value in values:
            assert check_citations(f"Giá trị {value} [1].", [_evidence(chunk)]).status == "answer", (tid, value)
    mixed = next(c for c in chunks if c["provision_id"].endswith(":Bang:56.3.2"))
    assert "60 mm" not in mixed["body"]
    broken = {**mixed, **{key: mixed[key].replace("220 mm", "220") for key in ("body", "text")}}
    with pytest.raises(ValueError, match=r"56\.3\.2"):
        verify_qcvn_chunks_citation_check([broken])


def _k_fixture(start: int, table_id: str) -> tuple[list[dict], list[list[str]]]:
    corpus = load_dataset(DEFAULT_CORPUS_DIR)
    assert corpus.manifest_sha256 == MANIFEST
    rows = {row["order"]: row for row in corpus.provisions if row["doc_id"] == DOC_ID}
    sources = next(document["sources"] for document in corpus.documents if document["doc_id"] == DOC_ID)
    tables = review_tables(rows, sources)
    raw = [chunk for chunk in _chunks(rows, sources, tables) if chunk["start"] in SPLIT_TEXT_STARTS]
    built = _build_qcvn_text_chunks(raw, lambda text: len(text.split()) * 2)
    chunks = [chunk for chunk in built if chunk["provision_id"] == f"{DOC_ID}:QCVN41:{start}"]
    expected_rows = next(table["rows"] for table in tables if table["id"] == table_id)
    return chunks, expected_rows


def test_k_annex_splits_only_between_complete_rows_and_repeats_headers() -> None:
    for start, table_id in ((3760, "K.1"), (4050, "K.2")):
        chunks, expected_rows = _k_fixture(start, table_id)
        assert len(chunks) >= 2
        assert all(chunk["part"] == "split" and chunk["n_tokens"] <= 512 for chunk in chunks)

        reconstructed: list[list[str]] = []
        for chunk in chunks:
            lines = chunk["body"].splitlines()
            assert lines[:11] == [
                lines[0],
                lines[1],
                "Đơn vị tính: mm - Chiều cao chữ 100 mm",
                "Chữ in hoa",
                "Chữ thường",
                "Lề trái",
                "Giữa",
                "Lề phải",
                "Lề trái",
                "Giữa",
                "Lề phải",
            ]
            assert lines[0].startswith(f"{table_id} Kiểu chữ")
            note_index = next(
                (index for index, line in enumerate(lines) if index >= 11 and line.startswith("Ghi chú:")),
                len(lines),
            )
            cells = lines[11:note_index]
            assert len(cells) % 4 == 0, chunk["chunk_id"]
            reconstructed.extend(cells[index : index + 4] for index in range(0, len(cells), 4))

        assert reconstructed == [list(row) for row in expected_rows]
