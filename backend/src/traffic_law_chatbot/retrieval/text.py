"""Chuẩn hoá và tách token pháp lý tiếng Việt cho BM25 (ADR-0006).

Tokenizer là nơi duy nhất chuẩn hoá chữ; engine BM25 chỉ nhận token đã tách sẵn.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

# Số hiệu văn bản (`168/2024/nđ-cp`, `49/vbhn-vpqh@2026-03-17`) và mã quy chuẩn
# (`41:2024/bgtvt`) phải là **một** token: cắt theo dấu `/` sẽ làm mất khả năng khớp.
_TOKEN_PATTERN = re.compile(
    r"""
    \d+/\d+/[^\W\d_]+(?:-[^\W\d_]+)*(?:@\d{4}-\d{2}-\d{2})?   # 168/2024/nđ-cp
    | \d+/[^\W\d_]+(?:-[^\W\d_]+)*(?:@\d{4}-\d{2}-\d{2})?       # 49/vbhn-vpqh@2026-03-17
    | \d+:\d+/[^\W\d_]+(?:-[^\W\d_]+)*                          # 41:2024/bgtvt
    | [^\W_]+                                                   # âm tiết, số, chữ cái
    """,
    re.VERBOSE,
)
_WHITESPACE = re.compile(r"\s+")
# `nd-cp` là cách gõ ASCII của `nđ-cp`; chỉ chuẩn hoá đuôi loại văn bản trong số hiệu.
_ND_CP = re.compile(r"/nd-cp\b")


def normalize(text: str) -> str:
    """NFC + chữ thường; giữ nguyên dấu tiếng Việt (phân biệt `đ` với `d`)."""
    return unicodedata.normalize("NFC", text).lower()


def fold_vietnamese(text: str) -> str:
    """Gập dấu như `fold_vietnamese()` trong PostgreSQL: NFD bỏ dấu kết hợp, `đ`→`d`, gom khoảng trắng."""
    decomposed = unicodedata.normalize("NFD", text.lower())
    stripped = "".join(char for char in decomposed if not unicodedata.combining(char))
    folded = unicodedata.normalize("NFC", stripped).replace("đ", "d")
    return _WHITESPACE.sub(" ", folded).strip()


def tokenize(text: str) -> list[str]:
    """Tách token từ chữ thô; không lọc hư từ vì hư từ mang nghĩa pháp lý."""
    return _TOKEN_PATTERN.findall(_ND_CP.sub("/nđ-cp", normalize(text)))


@dataclass(frozen=True, slots=True)
class TokenizedText:
    """Token của hai trường `header`/`body` ở chỉ mục chính (giữ dấu) và phụ (bỏ dấu)."""

    header: tuple[str, ...]
    body: tuple[str, ...]
    folded_header: tuple[str, ...]
    folded_body: tuple[str, ...]


def tokenize_fields(header: str, body: str) -> TokenizedText:
    header_tokens = tokenize(header)
    body_tokens = tokenize(body)
    return TokenizedText(
        header=tuple(header_tokens),
        body=tuple(body_tokens),
        folded_header=tuple(fold_vietnamese(token) for token in header_tokens),
        folded_body=tuple(fold_vietnamese(token) for token in body_tokens),
    )
