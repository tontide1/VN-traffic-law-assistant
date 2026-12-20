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
    sign = next(c for c in chunks if c["start"] == 1681)
    assert sign["end"] == 1684 and "Cấm đi ngược chiều" in sign["text"]
    for start, label in [(1761, "P.118"), (2911, "Vạch 4.1")]:
        recovered = next(c for c in chunks if c["start"] == start)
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
