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
    assert "table" in next(c for c in chunks if c["start"] <= 2753 <= c["end"])["review_flags"]
    assert "encoding" in next(c for c in chunks if c["start"] <= 1413 <= c["end"])["review_flags"]
    report = json.loads((tmp_path / "report.json").read_text())
    assert set(report["missing_annex_text"]) == {"M", "N", "O", "P"}
    sign = by_start[1681]
    assert sign["end"] == 1684 and "Cấm đi ngược chiều" in sign["text"]
    for start, label, part in [(1761, "P.118", 2), (2911, "Vạch 4.1", 3)]:
        recovered = by_start[start]
        assert recovered["source_pdf"].endswith(f"-p{part}.pdf")
        assert recovered["kind"] == "preamble" and label in recovered["text"]
        assert "Ý nghĩa sử dụng" in recovered["text"] or "Để báo hạn chế" in recovered["text"]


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
