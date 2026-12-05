"""Tách địa chỉ pháp lý từ `chunk_id` cho kết quả `/api/documents/search`."""

from __future__ import annotations

import re

_ADDRESS_SUFFIX = re.compile(r"(#tail|~[0-9]+)$")


def chunk_address(chunk_id: str) -> str:
    """`168/2024/NĐ-CP:Điều6.Khoản5.Điểmi#tail` → `Điều6.Khoản5.Điểmi`."""
    _, _, address = chunk_id.partition(":")
    return _ADDRESS_SUFFIX.sub("", address)


def split_address(address: str) -> tuple[str | None, str | None, str | None]:
    """Tách địa chỉ pháp lý (`Điều6.Khoản5.Điểmi`) thành Điều/Khoản/Điểm."""
    article = clause = point = None
    for segment in address.split("."):
        if segment.startswith("Điều"):
            article = segment
        elif segment.startswith("Khoản"):
            clause = segment
        elif segment.startswith("Điểm"):
            point = segment
    return article, clause, point
