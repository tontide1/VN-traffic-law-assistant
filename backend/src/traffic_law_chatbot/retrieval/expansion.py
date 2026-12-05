"""Mở rộng truy vấn từ `provenance/query_normalization.toml` (ADR-0006).

Chỉ nạp dòng `status == "đã duyệt"`; từ khoá gốc của người dùng luôn được giữ, cụm pháp lý
được nối thêm với trọng số thấp hơn khi dòng `ambiguous = true`.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from traffic_law_chatbot.retrieval.text import fold_vietnamese, tokenize

APPROVED_STATUS = "đã duyệt"
# ADR-0006: "xe máy" không được khớp khi nằm trong "xe máy chuyên dùng".
SURFACE_EXCLUSIONS = {"xe may": r"(?!\s+chuyen dung)"}
ORIGINAL_WEIGHT = 1.0


@dataclass(frozen=True, slots=True)
class ExpansionRule:
    surface: re.Pattern[str]
    targets: tuple[tuple[str, ...], ...]
    weight: float


def load_expansion_rules(path: Path, *, ambiguous_weight: float) -> tuple[ExpansionRule, ...]:
    declared = tomllib.loads(Path(path).read_text(encoding="utf-8")).get("rows", [])
    rules: list[ExpansionRule] = []
    for row in declared:
        if row.get("status") != APPROVED_STATUS:
            continue
        folded_surface = fold_vietnamese(row["surface"])
        if not folded_surface:
            continue
        pattern = re.compile(
            r"(?<!\w)" + re.escape(folded_surface) + SURFACE_EXCLUSIONS.get(folded_surface, r"(?!\w)")
        )
        targets = tuple(tuple(tokenize(target)) for target in row["legal"].split(",") if target.strip())
        targets = tuple(target for target in targets if target)
        if not targets:
            continue
        weight = ambiguous_weight if row.get("ambiguous") else ORIGINAL_WEIGHT
        rules.append(ExpansionRule(surface=pattern, targets=targets, weight=weight))
    return tuple(rules)


@dataclass(frozen=True, slots=True)
class ExpandedQuery:
    """Truy vấn đã mở rộng: giữ riêng token gốc để tính OOV và tách từng cụm để không sinh bigram ma."""

    original: tuple[str, ...]
    phrases: tuple[tuple[tuple[str, ...], float], ...]


def expand_query(query: str, rules: tuple[ExpansionRule, ...]) -> ExpandedQuery:
    """Token gốc (trọng số 1.0) và từng cụm pháp lý mở rộng tách riêng."""
    original = tuple(tokenize(query))
    if not original:
        return ExpandedQuery(original=(), phrases=())
    phrases: list[tuple[tuple[str, ...], float]] = [(original, ORIGINAL_WEIGHT)]
    folded_query = fold_vietnamese(query)
    for rule in rules:
        if not rule.surface.search(folded_query):
            continue
        for target in rule.targets:
            phrases.append((target, rule.weight))
    return ExpandedQuery(original=original, phrases=tuple(phrases))
