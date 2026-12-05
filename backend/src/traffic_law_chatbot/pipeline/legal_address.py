"""Trích `LegalAddress` từ câu hỏi và khớp `doc_aliases` (ADR-0007).

Thuần Python, không chạm database: `alias_map` (alias đã gập dấu -> `doc_id`) do tầng dựng
kho tiêm vào. Chuẩn hoá `"Điều 6"`/`"Điều6"`, `"Khoản 2a"`, `"Điểm đ"` về khoá máy.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from traffic_law_chatbot.pipeline.types import LegalAddress
from traffic_law_chatbot.retrieval.text import fold_vietnamese

type AliasMap = Mapping[str, tuple[str, ...] | str]

_DIEU = re.compile(r"(?<![a-z])dieu\s*(\d+[a-z]?)")
_KHOAN = re.compile(r"(?<![a-z])khoan\s*(\d+[a-z]?)")
_DIEM = re.compile(r"(?<![a-z])diem\s*([a-z])")
_NUMBER_CORE = re.compile(r"^(\d+/\d{4})/")
# Gom các mảnh địa chỉ nằm sát nhau trong cùng một câu hỏi thành một `LegalAddress`.
_ADDRESS_CLUSTER_GAP = 40


def extract_legal_addresses(question: str, alias_map: AliasMap) -> tuple[LegalAddress, ...]:
    """Trả các địa chỉ pháp lý theo thứ tự xuất hiện, kèm `doc_id` phân giải từ alias."""
    folded = fold_vietnamese(question)
    if not folded:
        return ()
    doc_matches = _match_documents(folded, alias_map)
    mentions = _match_address_parts(folded)
    if not doc_matches and not mentions:
        return ()

    clusters = _cluster_mentions(mentions, doc_matches)
    addresses: list[LegalAddress] = []
    for cluster in clusters:
        addresses.append(_build_address(cluster, doc_matches))

    for doc_match in doc_matches:
        if not any(address.resolved_doc_ids == doc_match.doc_ids for address in addresses):
            addresses.append(
                LegalAddress(
                    raw=doc_match.surface,
                    doc_hint=doc_match.surface,
                    resolved_doc_ids=doc_match.doc_ids,
                )
            )

    unique: list[LegalAddress] = []
    seen: set[tuple[tuple[str, ...], str | None, str | None, str | None]] = set()
    for address in addresses:
        key = (address.resolved_doc_ids, address.dieu, address.khoan, address.diem)
        if key in seen:
            continue
        seen.add(key)
        unique.append(address)
    return tuple(unique)


class _DocMatch:
    __slots__ = ("doc_ids", "start", "surface")

    def __init__(self, start: int, doc_ids: tuple[str, ...], surface: str) -> None:
        self.start = start
        self.doc_ids = doc_ids
        self.surface = surface


class _Mention:
    __slots__ = ("kind", "start", "value")

    def __init__(self, start: int, kind: str, value: str) -> None:
        self.start = start
        self.kind = kind
        self.value = value


class _Cluster:
    __slots__ = ("diem", "dieu", "doc_ids", "khoan", "start", "surface")

    def __init__(self, start: int, doc_ids: tuple[str, ...], surface: str | None) -> None:
        self.start = start
        self.doc_ids = doc_ids
        self.surface = surface
        self.dieu: str | None = None
        self.khoan: str | None = None
        self.diem: str | None = None


def _doc_ids(value: tuple[str, ...] | str) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value,)
    return tuple(value)


def _alias_variants(alias: str) -> set[str]:
    folded = fold_vietnamese(alias)
    variants = {folded}
    core = _NUMBER_CORE.match(folded)
    if core:
        variants.add(core.group(1))
    return {variant for variant in variants if variant}


def _match_documents(folded: str, alias_map: AliasMap) -> list[_DocMatch]:
    raw_matches: list[_DocMatch] = []
    for alias, value in alias_map.items():
        doc_ids = _doc_ids(value)
        for variant in _alias_variants(str(alias)):
            pattern = re.compile(rf"(?<![0-9a-z]){re.escape(variant)}(?![0-9a-z])")
            for match in pattern.finditer(folded):
                raw_matches.append(_DocMatch(match.start(), doc_ids, match.group(0)))
    # Alias dài thắng alias ngắn cùng vị trí; bỏ mảnh bị phủ hoàn toàn.
    raw_matches.sort(key=lambda item: (item.start, -len(item.surface)))
    accepted: list[_DocMatch] = []
    for candidate in raw_matches:
        end = candidate.start + len(candidate.surface)
        if any(
            other.start <= candidate.start and other.start + len(other.surface) >= end and other is not candidate
            for other in accepted
        ):
            continue
        if any(
            other.start == candidate.start and other.surface == candidate.surface and other.doc_ids == candidate.doc_ids
            for other in accepted
        ):
            continue
        accepted.append(candidate)
    accepted.sort(key=lambda item: item.start)
    return accepted


def _match_address_parts(folded: str) -> list[_Mention]:
    mentions: list[_Mention] = []
    for match in _DIEU.finditer(folded):
        mentions.append(_Mention(match.start(), "dieu", match.group(1)))
    for match in _KHOAN.finditer(folded):
        mentions.append(_Mention(match.start(), "khoan", match.group(1)))
    for match in _DIEM.finditer(folded):
        mentions.append(_Mention(match.start(), "diem", match.group(1)))
    mentions.sort(key=lambda item: item.start)
    return mentions


def _nearest_doc(start: int, doc_matches: list[_DocMatch]) -> _DocMatch | None:
    if not doc_matches:
        return None
    return min(doc_matches, key=lambda doc: abs(doc.start - start))


def _cluster_mentions(mentions: list[_Mention], doc_matches: list[_DocMatch]) -> list[_Cluster]:
    clusters: list[_Cluster] = []
    for mention in mentions:
        doc = _nearest_doc(mention.start, doc_matches)
        doc_ids = doc.doc_ids if doc else ()
        surface = doc.surface if doc else None
        current = clusters[-1] if clusters else None
        if current is not None and current.doc_ids == doc_ids and mention.start - current.start <= _ADDRESS_CLUSTER_GAP:
            cluster = current
        else:
            cluster = _Cluster(mention.start, doc_ids, surface)
            clusters.append(cluster)
        if getattr(cluster, mention.kind) is None:
            setattr(cluster, mention.kind, mention.value)
    return clusters


def _build_address(cluster: _Cluster, doc_matches: list[_DocMatch]) -> LegalAddress:
    dieu = f"Điều{cluster.dieu}" if cluster.dieu else None
    khoan = f"Khoản{cluster.khoan}" if cluster.khoan else None
    diem = f"Điểm{'đ' if cluster.diem == 'd' else cluster.diem}" if cluster.diem else None
    parts = [part for part in (dieu, khoan, diem) if part]
    surface = cluster.surface
    if surface is None:
        surface = next(
            (doc.surface for doc in doc_matches if doc.doc_ids == cluster.doc_ids),
            None,
        )
    raw = " ".join([part for part in (surface, *parts) if part])
    return LegalAddress(
        raw=raw,
        doc_hint=surface,
        resolved_doc_ids=cluster.doc_ids,
        dieu=dieu,
        khoan=khoan,
        diem=diem,
    )


def build_alias_map(rows: Iterable[tuple[str, str]]) -> dict[str, tuple[str, ...]]:
    """Gộp `(alias, doc_id)` từ bảng `doc_aliases` thành `alias -> doc_id` (giữ thứ tự)."""
    grouped: dict[str, list[str]] = {}
    for alias, doc_id in rows:
        folded = fold_vietnamese(alias)
        if not folded:
            continue
        bucket = grouped.setdefault(folded, [])
        if doc_id not in bucket:
            bucket.append(doc_id)
    return {alias: tuple(doc_ids) for alias, doc_ids in grouped.items()}
