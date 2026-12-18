"""Chuẩn hoá chú thích Văn bản hợp nhất (`chunks.footnotes` và `provisions.kind='footnote'`)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence


def format_footnote_note(*, text: str, anchor: str | None = None) -> str | None:
    """Định dạng một mục chú thích thành dòng ghi chú thống nhất."""
    cleaned_text = text.strip()
    if not cleaned_text:
        return None
    cleaned_anchor = (anchor or "").strip()
    if cleaned_anchor:
        return f"Chú thích ({cleaned_anchor}): {cleaned_text}"
    return f"Chú thích: {cleaned_text}"


def format_chunk_footnotes(footnotes: object) -> tuple[str, ...]:
    """Chuyển mảng JSONB `chunks.footnotes` thành các dòng ghi chú đã khử trùng lặp."""
    if not isinstance(footnotes, Sequence) or isinstance(footnotes, (str, bytes)):
        return ()
    notes: list[str] = []
    for item in footnotes:
        if not isinstance(item, Mapping):
            continue
        raw_text = item.get("text")
        if not isinstance(raw_text, str):
            continue
        raw_anchor = item.get("anchor")
        anchor = raw_anchor if isinstance(raw_anchor, str) else None
        note = format_footnote_note(text=raw_text, anchor=anchor)
        if note and note not in notes:
            notes.append(note)
    return tuple(notes)
