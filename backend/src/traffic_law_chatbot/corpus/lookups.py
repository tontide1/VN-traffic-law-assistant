"""Tính trước 4 bảng tra cứu của ADR-0007 từ `corpus_v2` (P2-03).

Hàm ở đây là thuần Python (không chạm database) để kiểm được bằng test nhanh: alias văn bản,
phân loại 540 cạnh `via` (consolidated vs active 3 cấp), dấu hiệu bãi bỏ trong chunk, và mốc
hiệu lực tương lai.
"""

from __future__ import annotations

import re
import tomllib
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from traffic_law_chatbot.retrieval.text import fold_vietnamese

REPEAL_LABEL = re.compile(r"\(\s*[Đđ]ược bãi bỏ\s*\)")
# Dòng chỉ còn nhãn bãi bỏ, có thể kèm số thứ tự Khoản/Điểm (`7. (được bãi bỏ)`, `d) (Được bãi bỏ);`).
REPEAL_LABEL_ONLY = re.compile(
    r"^(?:\d+\.\s*|[a-zđ]\s*\)\s*|[a-zđ]\.\s*)?\(\s*[Đđ]ược bãi bỏ\s*\)[;.]?$"
)
_DOC_NUMBER = re.compile(r"^(\d+)/(\d{4})/(.+)$")
_SHORT_PREFIXES = {
    "luat": ("luat",),
    "nghi-dinh": ("nd", "nghi dinh", "nghi-dinh"),
    "thong-tu": ("tt", "thong tu", "thong-tu"),
    "vbhn": ("vbhn", "van ban hop nhat"),
}
# Đích nội dung bị chi phối bởi mốc hiệu lực nhưng không có cạnh `tham_chieu` trong
# `relations.jsonl` (238/2026/NĐ-CP Điều 18 Khoản 4). Mục không có provision riêng là cây con.
CONTENT_TARGET_OVERRIDES: dict[str, tuple[str, ...]] = {
    "238/2026/NĐ-CP:Điều18.Khoản4": (
        "238/2026/NĐ-CP:Điều7.Khoản1.Điểmd",
        "238/2026/NĐ-CP:Điều9.Khoản1",
        "238/2026/NĐ-CP:Điều19.Khoản7",
        "168/2024/NĐ-CP:Điều20.Khoản5",
        "168/2024/NĐ-CP:Điều26.Khoản7",
    ),
}

Resolution = str
# Cùng một cặp (alias, doc_id) có thể tới từ nhiều quan hệ; `part_of` thắng `consolidates`.
_ALIAS_PRIORITY = {"number": 0, "short": 0, "title": 0, "label": 0, "consolidates": 1, "part_of": 2}


@dataclass(frozen=True, slots=True)
class DocAlias:
    alias: str
    doc_id: str
    kind: str
    note: str = ""


@dataclass(frozen=True, slots=True)
class AmendmentLink:
    chunk_id: str
    source_doc: str
    source_id: str
    target_doc: str
    target_id: str
    link_kind: str
    resolution: str
    resolved_chunk_id: str | None
    note: str = ""


@dataclass(frozen=True, slots=True)
class RepealSpan:
    chunk_id: str
    provision_id: str | None
    span: str
    start: int | None
    end: int | None
    kind: str
    historical_only: bool = True


@dataclass(frozen=True, slots=True)
class FutureEffectivityRow:
    chunk_id: str
    provision_id: str
    source_doc: str
    effective_from: date
    source_quote: str
    applies_to: str
    note: str = ""


class ProvisionIndex:
    """Cây `provisions` + ánh xạ provision → chunk, đủ cho phân giải 3 cấp."""

    def __init__(self, provisions: Sequence[dict], chunks: Sequence[dict]) -> None:
        self._by_id = {row["id"]: row for row in provisions if row["id"]}
        chunk_ids: dict[str, list[str]] = defaultdict(list)
        for chunk in chunks:
            chunk_ids[chunk["provision_id"]].append(chunk["chunk_id"])
        self._chunk_ids = {key: tuple(value) for key, value in chunk_ids.items()}
        children: dict[str, list[str]] = defaultdict(list)
        for row in provisions:
            parent = row.get("parent")
            if parent and row["id"]:
                children[parent].append(row["id"])
        self._children = {key: tuple(value) for key, value in children.items()}

    def provision(self, provision_id: str) -> dict | None:
        return self._by_id.get(provision_id)

    def chunk_ids(self, provision_id: str) -> tuple[str, ...]:
        return self._chunk_ids.get(provision_id, ())

    def resolve(self, provision_id: str) -> tuple[Resolution, tuple[str, ...]]:
        """Ba cấp exact → parent → children; không leo xuống cây con (ADR-0007)."""
        direct = self._chunk_ids.get(provision_id)
        if direct:
            return "exact", direct
        node = self._by_id.get(provision_id)
        while node is not None and node.get("parent"):
            node = self._by_id.get(node["parent"])
            if node is None:
                break
            parent_chunks = self._chunk_ids.get(node["id"])
            if parent_chunks:
                return "parent", parent_chunks
        children = self.descendant_chunks(provision_id)
        if children:
            return "children", children
        return "none", ()

    def descendant_chunks(self, provision_id: str) -> tuple[str, ...]:
        """Chunk của các provision con trực tiếp, rồi tới cả cây con (tổng hợp cho hiệu lực)."""
        found: list[str] = []
        for child in self._children.get(provision_id, ()):
            found.extend(self._chunk_ids.get(child, ()))
        if found:
            return tuple(found)
        prefix = provision_id + "."
        for key, chunk_ids in self._chunk_ids.items():
            if key.startswith(prefix):
                found.extend(chunk_ids)
        return tuple(found)


def is_stub_chunk(header: str, body: str) -> bool:
    """Chunk bãi bỏ toàn phần: thân rỗng có nhãn bãi bỏ ở header, hoặc thân chỉ còn nhãn `(Được bãi bỏ)`."""
    stripped = body.strip()
    if not stripped:
        return bool(REPEAL_LABEL.search(header))
    return bool(REPEAL_LABEL_ONLY.fullmatch(stripped))


def build_doc_aliases(documents: Sequence[dict]) -> tuple[DocAlias, ...]:
    """Alias hiển thị của văn bản gốc trỏ thẳng tới `doc_id` đang `index = true` (ADR-0007)."""
    docs = {row["doc_id"]: row for row in documents}
    aliases: dict[tuple[str, str], DocAlias] = {}
    priority: dict[tuple[str, str], int] = {}

    def add(alias: str, doc_id: str, kind: str, note: str = "") -> None:
        folded = fold_vietnamese(alias)
        if not folded:
            return
        key = (folded, doc_id)
        rank = _ALIAS_PRIORITY.get(kind, 0)
        if key in aliases and priority[key] >= rank:
            return
        aliases[key] = DocAlias(alias=folded, doc_id=doc_id, kind=kind, note=note)
        priority[key] = rank

    for doc in documents:
        self_aliases = _self_aliases(doc)
        if doc["index"]:
            for alias, alias_kind in self_aliases:
                add(alias, doc["doc_id"], alias_kind)
            continue
        parent = docs.get(doc["part_of"]) if doc["part_of"] else None
        if parent is not None and parent["index"]:
            note = f"{doc['doc_id']} hợp nhất trong {parent['doc_id']}"
            for alias, alias_kind in self_aliases:
                add(alias, parent["doc_id"], _cross_kind(alias_kind, "part_of"), note)
            continue
        components = [member for member in doc["consolidates"] if docs[member]["index"]]
        if components:
            note = f"{doc['doc_id']} hợp nhất {', '.join(components)}"
            for alias, alias_kind in self_aliases:
                for component in components:
                    add(alias, component, _cross_kind(alias_kind, "consolidates"), note)
            continue
        # Văn bản chỉ có metadata (bãi bỏ/chưa có nguồn): giữ alias chính chủ cho tra cứu lịch sử.
        for alias, alias_kind in self_aliases:
            add(alias, doc["doc_id"], alias_kind)

    for doc in documents:
        if not doc["index"]:
            continue
        for member in doc["consolidates"]:
            note = f"{member} hợp nhất trong {doc['doc_id']}"
            for alias, alias_kind in _self_aliases(docs[member]):
                add(alias, doc["doc_id"], _cross_kind(alias_kind, "consolidates"), note)
    return tuple(aliases.values())


def _cross_kind(alias_kind: str, default: str) -> str:
    """Số hiệu/cách gọi tắt nhận kind của quan hệ; tiêu đề/nhãn giữ kind riêng."""
    return default if alias_kind in {"number", "short"} else alias_kind


def _self_aliases(doc: dict) -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = [(doc["number"], "number")]
    number_without_date = doc["number"].split("@", 1)[0]
    if number_without_date != doc["number"]:
        items.append((number_without_date, "number"))
    if doc["title"]:
        items.append((doc["title"], "title"))
    if doc["label"]:
        items.append((doc["label"], "label"))
    items.extend((short, "short") for short in _short_forms(doc))
    return items


def _short_forms(doc: dict) -> list[str]:
    match = _DOC_NUMBER.match(doc["number"].split("@", 1)[0])
    if not match:
        return []
    serial, year, suffix = match.groups()
    prefixes = list(_SHORT_PREFIXES.get(doc["type"], ()))
    prefixes.append(suffix)
    forms: list[str] = []
    for prefix in dict.fromkeys(prefixes):
        forms.append(f"{prefix} {serial}")
        forms.append(f"{prefix} {serial}/{year}")
    return forms


def build_amendment_links(
    provisions: Sequence[dict], documents: Sequence[dict], chunks: Sequence[dict]
) -> tuple[AmendmentLink, ...]:
    """Phân loại toàn bộ cạnh `via`: `consolidated` (giữ xuất xứ) và `active` (phân giải 3 cấp)."""
    docs = {row["doc_id"]: row for row in documents}
    index = ProvisionIndex(provisions, chunks)
    links: dict[tuple[str, str, str | None], AmendmentLink] = {}
    for chunk in chunks:
        for source_id in dict.fromkeys(chunk["via"]):
            source = index.provision(source_id)
            if source is None:
                raise ValueError(f"cạnh via trỏ tới provision không tồn tại: {source_id}")
            source_doc = source["doc_id"]
            if not docs[source_doc]["index"]:
                key = (chunk["chunk_id"], source_id, None)
                links.setdefault(
                    key,
                    AmendmentLink(
                        chunk_id=chunk["chunk_id"],
                        source_doc=source_doc,
                        source_id=source_id,
                        target_doc=chunk["doc_id"],
                        target_id=chunk["provision_id"],
                        link_kind="consolidated",
                        resolution="none",
                        resolved_chunk_id=None,
                        note="Sửa đổi đã hợp nhất: chỉ giữ xuất xứ, không kéo thêm chunk",
                    ),
                )
                continue
            resolution, resolved = index.resolve(source_id)
            targets: tuple[str | None, ...] = resolved or (None,)
            for resolved_chunk_id in targets:
                key = (chunk["chunk_id"], source_id, resolved_chunk_id)
                links.setdefault(
                    key,
                    AmendmentLink(
                        chunk_id=chunk["chunk_id"],
                        source_doc=source_doc,
                        source_id=source_id,
                        target_doc=chunk["doc_id"],
                        target_id=chunk["provision_id"],
                        link_kind="active",
                        resolution=resolution,
                        resolved_chunk_id=resolved_chunk_id,
                    ),
                )
    return tuple(links.values())


def build_repeal_spans(chunks: Sequence[dict]) -> tuple[RepealSpan, ...]:
    """Dấu hiệu bãi bỏ trong chunk: `stub`, `phrase` (còn khoản hiệu lực) và `provision`."""
    rows: list[RepealSpan] = []
    seen: set[tuple[str, str | None, str, str]] = set()

    def add(row: RepealSpan) -> None:
        key = (row.chunk_id, row.provision_id, row.span, row.kind)
        if key not in seen:
            seen.add(key)
            rows.append(row)

    for chunk in chunks:
        body = chunk["body"]
        if is_stub_chunk(chunk["header"], body):
            add(RepealSpan(chunk["chunk_id"], chunk["provision_id"], "", None, None, "stub"))
            continue
        for match in REPEAL_LABEL.finditer(body):
            add(
                RepealSpan(
                    chunk["chunk_id"],
                    chunk["provision_id"],
                    match.group(0),
                    match.start(),
                    match.end(),
                    "phrase",
                )
            )
        for provision_id in chunk["repealed_payload"]:
            add(RepealSpan(chunk["chunk_id"], provision_id, "", None, None, "provision"))
    return tuple(rows)


def build_future_effectivity(
    provisions_dir: Path, provisions: Sequence[dict], relations: Sequence[dict], chunks: Sequence[dict]
) -> tuple[FutureEffectivityRow, ...]:
    """Ánh xạ 6 mốc hiệu lực tương lai lên cả chunk điều khoản hiệu lực và chunk nội dung bị chi phối."""
    index = ProvisionIndex(provisions, chunks)
    declared = tomllib.loads((provisions_dir / "effectivity_future.toml").read_text(encoding="utf-8"))["rows"]
    reference_targets: dict[str, list[str]] = defaultdict(list)
    for relation in relations:
        if relation["kind"] == "tham_chieu" and relation.get("source_id") and relation.get("target_id"):
            reference_targets[relation["source_id"]].append(relation["target_id"])

    rows: dict[tuple[str, str, date], FutureEffectivityRow] = {}
    for entry in declared:
        provision_id = entry["provision_id"]
        effective_from = date.fromisoformat(entry["effective_from"])
        effective_chunks = index.resolve(provision_id)[1] or index.descendant_chunks(provision_id)
        for chunk_id in effective_chunks:
            rows.setdefault(
                (chunk_id, provision_id, effective_from),
                FutureEffectivityRow(
                    chunk_id=chunk_id,
                    provision_id=provision_id,
                    source_doc=entry["source_doc"],
                    effective_from=effective_from,
                    source_quote=entry["source_quote"],
                    applies_to="effectivity",
                    note=entry.get("note", ""),
                ),
            )
        targets = list(reference_targets.get(provision_id, ()))
        targets.extend(CONTENT_TARGET_OVERRIDES.get(provision_id, ()))
        for target in targets:
            chunk_ids = index.resolve(target)[1] or index.descendant_chunks(target)
            for chunk_id in chunk_ids:
                rows.setdefault(
                    (chunk_id, provision_id, effective_from),
                    FutureEffectivityRow(
                        chunk_id=chunk_id,
                        provision_id=provision_id,
                        source_doc=entry["source_doc"],
                        effective_from=effective_from,
                        source_quote=entry["source_quote"],
                        applies_to="content",
                        note=entry.get("note", ""),
                    ),
                )
    return tuple(rows.values())
