"""Sinh sổ rà soát theo kỳ, không tự kết luận hiệu lực."""

import csv
from calendar import monthrange
from datetime import date, timedelta
from pathlib import Path

from traffic_law_chatbot.corpus.integrity import CorpusDataset


def create_registers(corpus: CorpusDataset, output: Path, today: date) -> None:
    frozen = date.fromisoformat(corpus.dataset["downloaded_at"])
    if today <= frozen:
        raise ValueError("Ngày rà soát phải sau mốc đóng băng")
    monday = today - timedelta(days=today.weekday())
    periods = (
        (f"weekly-{monday}", monday + timedelta(days=6), [d for d in corpus.documents if d["index"]]),
        (f"monthly-{today:%Y-%m}", today.replace(day=monthrange(today.year, today.month)[1]), corpus.documents),
    )
    fields = [
        "due",
        "doc_id",
        "title",
        "frozen_on",
        "issued",
        "effective",
        "snapshot_status",
        "indexed",
        "loaded",
        "reviewer",
        "source_url",
        "checked_on",
        "observed_status",
        "related_document",
        "effective_change_on",
        "evidence",
        "action",
        "approved_by",
        "approved_on",
    ]
    for name, due, documents in periods:
        path = output / f"{name}.csv"
        if path.exists():
            continue
        with path.open("x", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, fieldnames=fields)
            writer.writeheader()
            for doc in documents:
                writer.writerow(
                    {
                        "due": due,
                        "frozen_on": frozen,
                        "doc_id": doc["doc_id"],
                        "title": doc["title"],
                        "issued": doc["issued"],
                        "effective": doc["effective"],
                        "snapshot_status": doc["status"],
                        "indexed": doc["index"],
                        "loaded": doc["loaded"],
                    }
                )
