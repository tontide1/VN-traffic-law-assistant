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
    sections = report["annex_sections"]
    assert [s["pages"] for s in sections if s["id"] == "P.7"] == [[93, 94], [1, 3]]
    assert [(s["part"], page) for s in sections for page in range(s["pages"][0], s["pages"][1] + 1)] == [
        (part, page) for part, start, end in [(3, 44, 94), (4, 1, 94), (5, 1, 45)] for page in range(start, end + 1)
    ]
    assert {s["coverage"] for s in sections if s["id"].startswith("P.")} == {"draft_table"}
    annex_p = json.loads((tmp_path / "annex_p.json").read_text())
    assert len(annex_p) == report["annex_p_tables"] == 68
    assert report["annex_p_visual_only"] == 2
    assert all(t["review_status"] == "pending" for t in annex_p)
    assert all(len(row) == len(t["columns"]) for t in annex_p for row in t["rows"])
    assert {t["section"] for t in annex_p} == {f"P.{i}" for i in range(1, 27)}
    by_p_id = {t["id"]: t for t in annex_p}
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
