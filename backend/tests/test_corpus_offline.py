"""Kiểm tra sản phẩm ngoại tuyến trên bản đóng băng thật."""

import csv
import json
from datetime import date
from pathlib import Path

import pytest

from traffic_law_chatbot.config import Settings
from traffic_law_chatbot.corpus.integrity import CorpusDataset, load_dataset
from traffic_law_chatbot.corpus.qcvn import export_qcvn
from traffic_law_chatbot.corpus.review import create_registers


@pytest.fixture(scope="module")
def corpus() -> CorpusDataset:
    return load_dataset(Settings().resolved_corpus_dir())


def test_qcvn_preserves_source_and_separates_signs_and_markings(corpus: CorpusDataset, tmp_path: Path) -> None:
    export_qcvn(corpus, tmp_path)
    chunks = [json.loads(line) for line in (tmp_path / "qcvn41.jsonl").read_text().splitlines()]
    source = [r for r in corpus.provisions if r["doc_id"] == "51/2024/TT-BGTVT"]
    orders = []
    for chunk in chunks:
        span = range(chunk["start"], chunk["end"] + 1)
        orders.extend(span)
        assert chunk["text"] == "\n".join(source[i]["text"] for i in span)
        assert len(chunk["text"]) <= 1600
    assert orders == [*range(23, 1755), *range(1761, 2904), *range(2910, 4331)]
    by_start = {c["start"]: c for c in chunks}
    # Kiểm tất cả tiêu đề biển theo dòng nguồn, không chỉ các ví dụ đã từng bị gộp.
    for row in source:
        if 1674 <= row["order"] <= 2641 and row["text"].startswith(("B.", "C.", "D.", "E.", "F.")):
            item = by_start[row["order"]]
            assert item["heading"] == row["text"] and item["sign_codes"]
    assert by_start[1255]["sign_codes"] == ["IE.457a", "IE.457b"]
    assert by_start[1703]["end"] == 1705
    assert by_start[1706]["end"] == 1709
    assert by_start[1706]["sign_codes"] == ["P.107a"]
    assert by_start[1706]["figure_refs"] == ["B.7a"]
    assert by_start[2136]["sign_codes"] == ["R.122"]
    assert by_start[2143]["sign_codes"] == [f"R.301{x}" for x in "abcdefgh"]
    assert by_start[1787]["sign_codes"] == [f"P.124{x}" for x in "abcdef"]
    assert by_start[1825]["sign_codes"] == ["P.127a"]
    assert by_start[1830]["sign_codes"] == ["P.127b"]
    assert by_start[1838]["sign_codes"] == ["DP.127", "DP.127a", "DP.127b", "DP.127c"]
    assert by_start[2844]["marking_codes"] == ["3.4"]
    assert by_start[2911]["marking_codes"] == ["4.1"]
    assert by_start[2923]["marking_codes"] == ["4.1", "4.2"]
    assert by_start[3116]["marking_codes"] == ["8.3"]
    assert by_start[3270]["item_start"] == 3151 and by_start[3270]["marking_codes"] == ["9.3"]
    assert "9.5.e" in by_start[3630]["marking_codes"]
    assert by_start[3649]["marking_codes"] == []
    assert all(c["review_status"] == "pending" for c in chunks)
    slope = next(c for c in chunks if c["start"] <= 1413 <= c["end"])
    assert "encoding" in slope["review_flags"]
    assert "30 m < R ≤ 100 m" in slope["review_text"]
    assert "độ dốc ≥ 3%" in next(c for c in chunks if c["start"] <= 1417 <= c["end"])["review_text"]
    assert "Ø40 - Ø50" in next(c for c in chunks if c["start"] <= 1607 <= c["end"])["review_text"]
    assert by_start[2960]["review_text"].count("Hướng xe chạy") == 1
    assert "Ghi chó" not in by_start[2960]["review_text"]
    for chunk in chunks:
        if "encoding" in chunk["review_flags"]:
            assert not any("\ue000" <= char <= "\uf8ff" or char in "§¬Þ¹�" for char in chunk["review_text"])
    tables = {t["id"]: t for t in json.loads((tmp_path / "tables.json").read_text())}
    assert {key for c in chunks for key in c["table_ids"]} == tables.keys() - {"N", "O"}
    assert "2" in by_start[297]["table_ids"] and "table" in by_start[297]["review_flags"]
    assert tables["2"]["rows"][0][1:] == ["2", "1,8", "1,25", "1"]
    assert tables["2"]["rows"][1] == ["Biển chỉ dẫn", "(**)", "2,0", "1,5", "1"]
    assert "không áp dụng" in tables["2"]["note"]
    assert ["80", "245"] in tables["G.1"]["rows"]
    assert tables["K.1"]["rows"][-1] == ["z", "4,19", "53,53", "4,67"]
    assert [row[0] for row in tables["N"]["rows"]] == [f"CT.{i:02}" for i in range(1, 23)]
    assert ["O.c", "Đường tỉnh", "ĐT.909", "33", "120", "55", "2,4", "Trắng"] in tables["O"]["rows"]
    assert tables["O"]["visual_only"] and tables["3"]["visual_only"]
    assert all(len(row) == len(t["columns"]) for t in tables.values() for row in t["rows"])
    report = json.loads((tmp_path / "report.json").read_text())
    assert set(report["missing_annex_text"]) == {"M", "N", "O", "P"}
    assert not report["part5"]["verified"]
    assert report["part5"]["url"] == "https://congbao.chinhphu.vn/van-ban/thong-tu-so-51-2024-tt-bgtvt-43387/53161.htm"
    sections = report["annex_sections"]
    assert [s["pages"] for s in sections if s["id"] == "P.7"] == [[93, 94], [1, 3]]
    assert [(s["part"], page) for s in sections for page in range(s["pages"][0], s["pages"][1] + 1)] == [
        (part, page) for part, start, end in [(3, 44, 94), (4, 1, 94), (5, 1, 45)] for page in range(start, end + 1)
    ]
    assert {s["coverage"] for s in sections if s["id"].startswith(("M.", "P."))} == {"draft_table"}
    annex_m = json.loads((tmp_path / "annex_m.json").read_text())
    m_tables = annex_m["tables"]
    m_signs = annex_m["signs"]
    m_table_by_id = {t["id"]: t for t in m_tables}
    m_sign_by_id = {s["id"]: s for s in m_signs}
    assert len(m_table_by_id) == len(m_tables) == report["annex_m_tables"] == 16
    assert len(m_sign_by_id) == len(m_signs) == report["annex_m_signs"] == 346
    assert all(t["review_status"] == "pending" and t["unit"] == "mm" for t in m_tables)
    assert all(len(row) == len(t["columns"]) for t in m_tables for row in t["rows"])
    assert all(s["review_status"] == "pending" and s["visual_only"] is True for s in m_signs)
    section_ranges = {(s["id"], s["part"]): range(s["pages"][0], s["pages"][1] + 1) for s in sections}
    m_table_pages: dict[str, set[tuple[int, int]]] = {}
    for table in m_tables:
        pages_for_table: set[tuple[int, int]] = set()
        for occ in table["occurrences"]:
            first_page, last_page = occ["pages"]
            assert first_page <= last_page
            assert occ["source_pdf"].endswith(f"-p{occ['part']}.pdf")
            allowed = section_ranges[(table["section"], occ["part"])]
            assert all(page in allowed for page in range(first_page, last_page + 1))
            pages_for_table.update((occ["part"], p) for p in range(first_page, last_page + 1))
        m_table_pages[table["id"]] = pages_for_table
    expected_m_pages = {(3, p) for p in range(44, 95)} | {(4, p) for p in range(1, 75)}
    covered_m_tables = set().union(*m_table_pages.values())
    covered_m_signs = {(s["part"], s["page"]) for s in m_signs}
    assert covered_m_tables == expected_m_pages
    assert covered_m_signs == expected_m_pages
    orders_by_page: dict[tuple[int, int], list[int]] = {}
    for sign in m_signs:
        assert sign["title"].strip()
        assert sign["source_pdf"].endswith(f"-p{sign['part']}.pdf")
        assert sign["page"] in section_ranges[(sign["section"], sign["part"])]
        assert (sign["part"], sign["page"]) in m_table_pages[sign["table_id"]]
        assert m_table_by_id[sign["table_id"]]["section"] == sign["section"]
        orders_by_page.setdefault((sign["part"], sign["page"]), []).append(sign["order"])
    assert all(orders == list(range(1, len(orders) + 1)) for orders in orders_by_page.values())
    assert [(s["part"], s["page"], s["order"]) for s in m_signs] == sorted(
        (s["part"], s["page"], s["order"]) for s in m_signs
    )
    # Chỉ 4 trang có nhiều bảng z(mm) khác nhau (p3:59, p3:91 có 3 bảng, p4:28, p4:50).
    assert {
        p for p in expected_m_pages if sum(p in pages for pages in m_table_pages.values()) > 1
    } == {(3, 59), (3, 91), (4, 28), (4, 50)}
    assert sum(len(pages) for pages in m_table_pages.values()) == len(expected_m_pages) + 5
    assert m_table_by_id["M.1.z.140"]["rows"] == [["z(mm)", "140", "126", "87,5", "70"]]
    assert m_table_by_id["M.4.z.100"]["rows"] == [["z(mm)", "100", "75", "50"]]
    assert m_table_by_id["M.5.z.90"]["rows"] == [["z(mm)", "90", "62,5", "50"]]
    assert m_table_by_id["M.1.z.p127a"]["rows"] == [["z(mm)", "126", "87,5", "70"]]
    assert m_table_by_id["M.2.z.w241"]["rows"] == [["z(mm)", "126", "87,5", "70"]]
    assert m_table_by_id["M.2.z.w242a"]["rows"] == [["z(mm)", "90", "62,5", "50"]]
    assert m_table_by_id["M.2.z.w242a"]["columns"][1] == "Đường cao tốc và đường đôi ngoài đô thị"
    assert m_table_by_id["M.2.z.90"]["columns"][1] == "Đường đôi ngoài đô thị"
    assert m_table_by_id["M.3.z.100"]["rows"] == [["z(mm)", "100", "90", "62,5", "50"]]
    assert m_table_by_id["M.4.z.i416"]["rows"] == [["z(mm)", "140", "105", "70"]]
    assert m_table_by_id["M.4.z.i440"]["rows"] == [["z(mm)", "75", "56.25", "37,5"]]
    assert m_table_by_id["M.4.z.80"]["rows"] == [["z(mm)", "80", "60", "40"]]
    # Khóa liên kết bảng trên 4 trang nhiều bảng và các tiêu đề từng chép sai.
    assert [(s["code"], s["table_id"]) for s in m_signs if (s["part"], s["page"]) == (3, 59)] == [
        ("P.127a", "M.1.z.p127a"),
        ("P.127b", "M.1.z.90"),
    ]
    assert [(s["code"], s["table_id"]) for s in m_signs if (s["part"], s["page"]) == (3, 91)] == [
        ("W.241", "M.2.z.w241"),
        ("W.242a", "M.2.z.w242a"),
        ("W.242b", "M.2.z.90"),
    ]
    assert [(s["code"], s["title"], s["table_id"]) for s in m_signs if (s["part"], s["page"]) == (4, 28)] == [
        ("R.E,10d", "Hết hạn chế tốc độ tối đa trong khu vực", "M.3.z.zone"),
        ("R.E,11a", "Đường hầm", "M.3.z.100"),
        ("R.E,11b", "Hết đường hầm", "M.3.z.100"),
    ]
    assert [(s["code"], s["table_id"]) for s in m_signs if (s["part"], s["page"]) == (4, 50)] == [
        ("I.437", "M.4.z.100"),
        ("I.439", "M.4.z.100"),
        ("I.440", "M.4.z.i440"),
    ]
    assert [(s["code"], s["title"], s["table_id"]) for s in m_signs if (s["part"], s["page"]) == (4, 74)] == [
        ("S.G,12a", "Biển chỉ dẫn làn đường không lưu thông", "M.5.z.90"),
        ("S.G,12b", "Biển chỉ dẫn làn đường không lưu thông", "M.5.z.90"),
        ("S.H,6", "Ngoại lệ", "M.5.z.90"),
    ]
    assert [s["code"] for s in m_signs if (s["part"], s["page"]) == (3, 77)] == ["W.211", "W.212"]
    assert m_sign_by_id["M.1.P.124b"]["title"] == "Cấm ô tô quay đầu xe"
    assert m_sign_by_id["M.1.P.124e"]["title"] == "Cấm ôtô rẽ trái và quay đầu xe"
    assert m_sign_by_id["M.1.P.124f"]["title"] == "Cấm ôtô rẽ phải và quay đầu xe"
    assert m_sign_by_id["M.1.P.126"]["title"] == "Cấm ôtô tải vượt"
    assert "note" not in m_sign_by_id["M.2.W.207e"]
    assert m_sign_by_id["M.2.W.214"]["title"] == "Cầu quay - cầu cất"
    assert m_sign_by_id["M.2.W.215b"]["title"] == "Kè, vực sâu bên đường phía bên trái"
    assert m_sign_by_id["M.2.W.215c"]["title"] == "Kè, vực sâu bên đường phía bên phải"
    assert m_sign_by_id["M.2.W.229"]["title"] == "Dài máy bay lên xuống"
    assert m_sign_by_id["M.2.W.242a"]["title"] == "Nơi đường sắt giao vuông góc với đường bộ"
    assert m_sign_by_id["M.2.W.242b"]["title"] == "Nơi đường sắt giao vuông góc với đường bộ"
    assert all(
        m_sign_by_id[f"M.2.W.243{k}"]["title"] == "Nơi đường sắt giao không vuông góc với đường bộ"
        for k in "abc"
    )
    assert all("cho phép" in m_sign_by_id[f"M.1.DP.127{k}"]["title"] for k in "abc")
    assert m_sign_by_id["M.2.W.247"]["part"] == 4 and m_sign_by_id["M.2.W.247"]["page"] == 1
    assert m_sign_by_id["M.2.W.247"]["table_id"] == "M.2.z.140"
    assert m_sign_by_id["M.2.W.201c-trai"]["code"] == "W.201c"
    assert m_sign_by_id["M.2.W.201c-phai"]["code"] == "W.201c"
    assert m_sign_by_id["M.3.R.E,9a"]["code"] == "R.E,9a"
    assert m_sign_by_id["M.4.419b"]["code"] == "419b"
    assert m_sign_by_id["M.5.SH.3a"]["code"] == "SH.3a"
    assert m_sign_by_id["M.5.S.G,12a"]["code"] == "S.G,12a"
    assert m_sign_by_id["M.5.S.H,6"]["code"] == "S.H,6"
    assert {s["id"] for s in m_signs if s["code"] == "I.448"} == {
        "M.4.I.448-2km",
        "M.4.I.448-1km",
        "M.4.I.448-300m",
    }
    annex_p = json.loads((tmp_path / "annex_p.json").read_text())
    by_p_id = {t["id"]: t for t in annex_p}
    assert len(by_p_id) == len(annex_p) == report["annex_p_tables"] == 68
    assert {t["id"] for t in annex_p if t.get("visual_only")} == {"P.3.phan-lan-toc-do", "P.4.IE.453c"}
    assert report["annex_p_visual_only"] == 2
    assert sum(len(t["rows"]) for t in annex_p) == 185
    assert sum(len(t["rows"]) for t in annex_p if not t.get("visual_only")) == 182
    assert all(t["review_status"] == "pending" for t in annex_p)
    assert all(len(row) == len(t["columns"]) for t in annex_p for row in t["rows"])
    assert {t["section"] for t in annex_p} == {f"P.{i}" for i in range(1, 27)}
    for table in annex_p:
        first_page, last_page = table["pages"]
        assert first_page <= last_page
        allowed = section_ranges[(table["section"], table["part"])]
        assert all(page in allowed for page in range(first_page, last_page + 1))
    # Kiểm đơn vị theo phạm vi nguồn: bảng d không có nhãn chung phía trên (nhãn cm thuộc bảng c).
    assert "unit" not in by_p_id["P.24.IE.472d"]
    assert "unit" not in by_p_id["P.3.phan-lan-toc-do"] and "unit" not in by_p_id["P.4.IE.453c"]
    assert {t["id"] for t in annex_p if t.get("unit") == "mm"} == {
        "P.11.IE.459b",
        "P.12.IE.461a",
        "P.12.IE.461b",
        "P.12.IE.461cd",
        "P.15.IE.463a",
        "P.16.IE.464b",
    }
    assert all(
        t.get("unit") == "cm"
        for t in annex_p
        if t["id"]
        not in {
            "P.3.phan-lan-toc-do",
            "P.4.IE.453c",
            "P.24.IE.472d",
            "P.11.IE.459b",
            "P.12.IE.461a",
            "P.12.IE.461b",
            "P.12.IE.461cd",
            "P.15.IE.463a",
            "P.16.IE.464b",
        }
    )
    # Phân biệt ô gộp thật và ô trống có đường kẻ ngang ở hai cột từng bị điền thừa.
    assert by_p_id["P.1.IE.450a"]["rows"][0][3] == "gt2; H₁=40; k₂=H₂=33; h₂=25"
    assert by_p_id["P.1.IE.450a"]["rows"][1][3] == "gt2; H₁=40; k₂=H₂=33; h₂=25"
    for blank_style_id in (
        "P.6.IE.455",
        "P.6.bieu-tuong-loi-ra",
        "P.7.IE.456a",
        "P.7.IE.456b",
        "P.7.IE.456c",
        "P.7.bieu-tuong-tram-dung-nghi",
    ):
        bg_row = next(r for r in by_p_id[blank_style_id]["rows"] if r[0] == "Nền")
        assert bg_row[3] == ""
    assert by_p_id["P.15.IE.463b"]["rows"][2][2] == "Màng phản quang loại VIII, IX, XI cấu trúc kim cương"
    for blank_material_id in ("P.11.IE.459b", "P.12.IE.461b"):
        arrow_row = next(r for r in by_p_id[blank_material_id]["rows"] if r[0] == "Mũi tên")
        assert arrow_row[2] == ""
    # Khóa dấu phẩy trên sau k ở 5 bảng P.2-P.4 (tránh nhầm k₁/k₂ giữa trị số 33 và 25/30).
    for prime_id in ("P.2.IE.451a", "P.2.IE.451b", "P.4.IE.453a", "P.4.IE.453b"):
        for row_idx in (0, 1):
            cell = by_p_id[prime_id]["rows"][row_idx][3]
            assert "k₁'=H₁'=30" in cell and "k₂=H₂=33" in cell and "k₂'=H₂'=25" in cell
    for row_idx in (0, 1):
        assert by_p_id["P.3.IE.452"]["rows"][row_idx][3] == "gt2; k₁=H₁=33; k₁'=H₁'=25"
    assert by_p_id["P.9.3"]["rows"][1] == ["Loại A", "75,0", "2,0", "13,2", "52,6", "5,0"]
    assert "79,0" in by_p_id["P.9.3"]["note"]
    assert by_p_id["P.13.9"]["rows"][1][-1] == "50"
    assert by_p_id["P.24.IE.472d"]["rows"][0][-1] == "Đơn vị: mm"
    assert by_p_id["P.21.IE.469"]["rows"][1] == ["Loại A", "60", "80", "30", "40", "2,0", "2,0"]
    assert by_p_id["P.1.IE.450a"]["source_pdf"].endswith("-p4.pdf")
    assert not any(t["source_pdf"] for t in annex_p if t["part"] == 5)
    # Phủ đủ 59 trang P (p4:81-94 và p5:1-45), không sót trang nào.
    covered_p = {(t["part"], page) for t in annex_p for page in range(t["pages"][0], t["pages"][1] + 1)}
    assert covered_p == {(4, p) for p in range(81, 95)} | {(5, p) for p in range(1, 46)}
    sign = by_start[1681]
    assert sign["end"] == 1684 and "Cấm đi ngược chiều" in sign["text"]
    for start, label, part in [(1761, "P.118", 2), (2911, "Vạch 4.1", 3)]:
        recovered = by_start[start]
        assert recovered["source_pdf"].endswith(f"-p{part}.pdf")
        assert recovered["kind"] == "preamble" and label in recovered["text"]
        assert "Ý nghĩa sử dụng" in recovered["text"] or "Để báo hạn chế" in recovered["text"]


def test_qcvn_rejects_unverified_supplement(corpus: CorpusDataset, tmp_path: Path) -> None:
    pdf = tmp_path / "part5.pdf"
    pdf.write_bytes(b"%PDF-wrong edition")
    with pytest.raises(ValueError, match="SHA-256"):
        export_qcvn(corpus, tmp_path, part5=pdf)
    assert not (tmp_path / "qcvn41.jsonl").exists()
    assert not (tmp_path / "annex_m.json").exists()
    assert not (tmp_path / "annex_p.json").exists()


def test_register_periods_and_manual_evidence(corpus: CorpusDataset, tmp_path: Path) -> None:
    create_registers(corpus, tmp_path, date(2026, 12, 31))
    weekly = tmp_path / "weekly-2026-12-28.csv"
    with weekly.open() as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 28 and {r["due"] for r in rows} == {"2027-01-03"}
    assert all(not r["approved_by"] and not r["checked_on"] for r in rows)
    with (tmp_path / "monthly-2026-12.csv").open() as f:
        assert len({r["doc_id"] for r in csv.DictReader(f)}) == 50
    weekly.write_text("manual evidence")
    create_registers(corpus, tmp_path, date(2027, 1, 1))
    assert weekly.read_text() == "manual evidence"
    assert (tmp_path / "monthly-2027-01.csv").exists()
    assert len(list(tmp_path.iterdir())) == 3
