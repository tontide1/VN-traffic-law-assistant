"""Tách và định dạng địa chỉ pháp lý cho kết quả `/api/documents/search` và bằng chứng chat.

Mã máy (`Điều6.Khoản5.Điểmi`) là khoá nội bộ; mọi chuỗi gửi frontend dùng dạng hiển thị có
dấu cách (`Điều 6`, `Khoản 5`, `Điểm i`). `dia_chi` tiếng Việt luôn chứa số hiệu văn bản để
`splitSoHieu()` (`frontend/src/lib/format.ts`) tách và tô mã.
"""

from __future__ import annotations

import re

_ADDRESS_SUFFIX = re.compile(r"(#tail|~[0-9]+)$")
_ADDRESS_PREFIXES = ("Điều", "Khoản", "Điểm")


def chunk_address(chunk_id: str) -> str:
    """`168/2024/NĐ-CP:Điều6.Khoản5.Điểmi#tail` → `Điều6.Khoản5.Điểmi`."""
    _, _, address = chunk_id.partition(":")
    return _ADDRESS_SUFFIX.sub("", address)


def split_address(address: str) -> tuple[str | None, str | None, str | None]:
    """Tách địa chỉ pháp lý (`Điều6.Khoản5.Điểmi`) thành Điều/Khoản/Điểm (dạng mã máy)."""
    article = clause = point = None
    for segment in address.split("."):
        if segment.startswith("Điều"):
            article = segment
        elif segment.startswith("Khoản"):
            clause = segment
        elif segment.startswith("Điểm"):
            point = segment
    return article, clause, point


def machine_segment(segment: str | None) -> str | None:
    """`"Điều 7"`/`"Điều7"` → `"Điều7"`; giữ nguyên dạng mã máy để ghép `provision_id`."""
    if segment is None:
        return None
    return "".join(segment.split())


def display_segment(segment: str | None) -> str | None:
    """`"Điều6"` → `"Điều 6"`, `"Khoản2a"` → `"Khoản 2a"`, `"Điểmđ"` → `"Điểm đ"`."""
    if segment is None:
        return None
    for prefix in _ADDRESS_PREFIXES:
        if segment.startswith(prefix):
            rest = segment[len(prefix) :].strip()
            return f"{prefix} {rest}" if rest else prefix
    return segment


def format_address(address: str) -> str:
    """`"Điều6.Khoản5.Điểmi"` → `"Điều 6, Khoản 5, Điểm i"` (bỏ phần rỗng)."""
    article, clause, point = split_address(address)
    parts = [part for part in (display_segment(article), display_segment(clause), display_segment(point)) if part]
    return ", ".join(parts) if parts else address


def format_dia_chi(so_hieu: str | None, address: str) -> str:
    """`dia_chi` hiển thị chứa số hiệu: `"168/2024/NĐ-CP, Điều 6, Khoản 5, Điểm i"`."""
    formatted = format_address(address)
    if so_hieu and so_hieu not in formatted:
        return f"{so_hieu}, {formatted}" if formatted else so_hieu
    return formatted
