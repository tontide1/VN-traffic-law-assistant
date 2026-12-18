"""Phân giải trực tiếp Địa chỉ pháp lý trên cây `provisions` cho MCP `lookup_legal_address`.

Thứ tự bắt buộc: chuẩn hoá alias văn bản (ánh xạ văn bản gốc về Văn bản hợp nhất đang lập chỉ mục)
→ tìm đúng nút đích trên cây `provisions` (phân biệt Điều/Khoản/Điểm, kể cả `d`/`đ`) → mới ánh
xạ nút đích sang Đoạn trích (exact → parent → children) và các bảng tra cứu sửa đổi/bãi bỏ/hiệu lực.
Không bao giờ dò chuỗi văn bản để đoán địa chỉ.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Literal

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.pipeline.legal_address import AliasMap
from traffic_law_chatbot.pipeline.types import loai_van_ban_label
from traffic_law_chatbot.retrieval.address import format_address, format_dia_chi
from traffic_law_chatbot.retrieval.footnotes import format_chunk_footnotes
from traffic_law_chatbot.retrieval.text import fold_vietnamese, normalize

type LookupStatus = Literal["found", "not_found", "ambiguous", "metadata_only"]
type HieuLuc = Literal["con_hieu_luc", "bi_sua_doi", "bi_bai_bo"]

_DIEU = re.compile(r"(?<![a-zđ])(?:điều|dieu)\s*(\d+[a-zđ]?)")
_KHOAN = re.compile(r"(?<![a-zđ])(?:khoản|khoan)\s*(\d+[a-zđ]?)")
_DIEM = re.compile(r"(?<![a-zđ])(?:điểm|diem)\s*([a-zđ])(?![a-zđ])")
_NUMBER_CORE = re.compile(r"^(\d+/\d{4})/")
_DOC_NUMBER = re.compile(r"\d+/(?:\d{4}(?:/[a-z-]+)?|[a-z]+(?:-[a-z]+)*(?:@\d{4}-\d{2}-\d{2})?)")
_SEGMENT_DUPLICATE = re.compile(r"#\d+$")
_SPLIT_SUFFIX = re.compile(r"~(\d+)$")

REASON_MISSING_ARTICLE = "dia_chi_thieu_dieu"
REASON_UNKNOWN_DOCUMENT = "khong_tim_thay_van_ban"
REASON_UNKNOWN_PROVISION = "khong_tim_thay_dieu_khoan"
REASON_AMBIGUOUS = "nhieu_ket_qua_khop"
REASON_METADATA_ONLY = "van_ban_chi_co_metadata"

_REASON_TEXT = {
    REASON_MISSING_ARTICLE: "địa chỉ thiếu cấp Điều",
    REASON_UNKNOWN_DOCUMENT: "không tìm thấy văn bản theo số hiệu/alias",
    REASON_UNKNOWN_PROVISION: "không tìm thấy điều/khoản/điểm trên cây provisions",
    REASON_AMBIGUOUS: "khớp nhiều kết quả",
    REASON_METADATA_ONLY: "văn bản chỉ có metadata (loaded=false)",
}

WARNING_METADATA_ONLY = "Văn bản chỉ có metadata (loaded=false); không có nội dung Điều khoản trong Kho văn bản."
WARNING_FULL_REPEAL = "Điều khoản đã bị bãi bỏ toàn phần; chỉ dùng để tra cứu lịch sử."
WARNING_PARTIAL_REPEAL = "Điều khoản bị bãi bỏ một phần; đọc kỹ phần bị bãi bỏ trước khi trích dẫn."
WARNING_FUTURE_EFFECTIVITY = "Có mốc hiệu lực tương lai; kiểm tra ngày áp dụng so với ngày hiện tại."
WARNING_AMBIGUOUS = "Địa chỉ pháp lý mơ hồ; cần nêu rõ số hiệu văn bản hoặc địa chỉ đầy đủ hơn."

_DOCUMENTS_SQL = """
SELECT doc_id, number, type, kind, label, COALESCE(title, label) AS title,
       status, status_note, loaded, "index" AS index, effective
FROM documents
WHERE doc_id = ANY(%s)
ORDER BY doc_id
"""

_PROVISIONS_BY_DOCS_SQL = """
SELECT p.id, p.doc_id, p.kind, p.address, p.parent, p.text, p.status, p."order" AS sort_order
FROM provisions p
WHERE p.doc_id = ANY(%s)
  AND p.id IS NOT NULL
  AND (p.id LIKE %s OR p.id LIKE %s)
ORDER BY p.doc_id, p."order"
"""

_PROVISIONS_GLOBAL_SQL = """
SELECT p.id, p.doc_id, p.kind, p.address, p.parent, p.text, p.status, p."order" AS sort_order
FROM provisions p
JOIN documents d ON d.doc_id = p.doc_id
WHERE d.loaded AND d."index"
  AND p.id IS NOT NULL
  AND (p.id LIKE %s OR p.id LIKE %s)
ORDER BY p.doc_id, p."order"
"""

_CHUNK_COLUMNS = "c.chunk_id, c.provision_id, c.doc_id, c.kind, c.part, c.header, c.body, c.footnotes, c.status"

_CHUNKS_BY_PROVISION_SQL = f"""
SELECT {_CHUNK_COLUMNS}
FROM chunks c
WHERE c.doc_id = %s AND c.provision_id = ANY(%s)
ORDER BY c.chunk_id
"""

_CHUNKS_BY_ID_SQL = f"""
SELECT {_CHUNK_COLUMNS}
FROM chunks c
WHERE c.chunk_id = ANY(%s)
ORDER BY c.chunk_id
"""

_DESCENDANT_CHUNKS_SQL = f"""
SELECT {_CHUNK_COLUMNS}
FROM chunks c
WHERE c.doc_id = %s AND c.provision_id LIKE %s
ORDER BY c.chunk_id
"""

_AMENDMENT_SQL = """
SELECT chunk_id, source_doc, source_id, target_doc, target_id, link_kind, resolution,
       resolved_chunk_id, note
FROM amendment_links
WHERE chunk_id = ANY(%s)
ORDER BY chunk_id, id
"""

_REPEAL_SQL = """
SELECT chunk_id, provision_id, span, kind
FROM repeal_spans
WHERE chunk_id = ANY(%s)
ORDER BY chunk_id, id
"""

_FUTURE_SQL = """
SELECT chunk_id, provision_id, source_doc, effective_from, source_quote, applies_to, note
FROM future_effectivity
WHERE chunk_id = ANY(%s)
ORDER BY effective_from, source_doc, provision_id, applies_to
"""

_RELATIONS_SQL = """
SELECT level, kind, source_doc, source_id, target_doc, target_id, span, detail, resolution, note
FROM relations
WHERE kind <> 'tham_chieu'
  AND (target_id = ANY(%s::text[]) OR (level = 'document' AND target_doc = %s))
ORDER BY CASE level WHEN 'provision' THEN 0 ELSE 1 END, source_doc, source_id NULLS LAST, id
"""


@dataclass(frozen=True, slots=True)
class ParsedLegalAddress:
    """Địa chỉ đầu vào sau khi tách số hiệu/alias và Điều/Khoản/Điểm (mã máy giữ nguyên mức `d`/`đ`)."""

    raw: str
    dieu: str | None
    khoan: str | None
    diem: str | None
    doc_ids: tuple[str, ...]
    unresolved_document: bool = False

    @property
    def machine_address(self) -> str | None:
        parts = [part for part in (self.dieu, self.khoan, self.diem) if part]
        return ".".join(parts) if parts else None

    @property
    def display_address(self) -> str | None:
        machine = self.machine_address
        return format_address(machine) if machine else None


@dataclass(frozen=True, slots=True)
class LookupResult:
    payload: dict[str, object]
    content: str
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _DocumentRow:
    doc_id: str
    number: str
    type: str
    kind: str
    label: str
    title: str
    status: str
    status_note: str
    loaded: bool
    index: bool
    effective: date | None


@dataclass(frozen=True, slots=True)
class _ProvisionRow:
    id: str
    doc_id: str
    kind: str
    address: str | None
    parent: str | None
    text: str
    status: str
    sort_order: int


@dataclass(frozen=True, slots=True)
class _ChunkRow:
    chunk_id: str
    provision_id: str
    doc_id: str
    kind: str
    part: str | None
    header: str
    body: str
    status: str
    footnotes: object = ()


@dataclass(frozen=True, slots=True)
class _MatchedProvision:
    doc_id: str
    node: _ProvisionRow
    provisions: tuple[_ProvisionRow, ...]


def parse_legal_address(address: str, alias_map: AliasMap) -> ParsedLegalAddress:
    """Tách số hiệu/alias văn bản và các cấp Điều/Khoản/Điểm ngay trên đầu vào gốc."""
    raw = address.strip()
    normalized = normalize(raw)
    folded = fold_vietnamese(raw)
    dieu_match = _DIEU.search(normalized)
    khoan_match = _KHOAN.search(normalized)
    diem_match = _DIEM.search(normalized)
    doc_ids = _match_document_ids(folded, alias_map)
    return ParsedLegalAddress(
        raw=raw,
        dieu=f"Điều{dieu_match.group(1)}" if dieu_match else None,
        khoan=f"Khoản{khoan_match.group(1)}" if khoan_match else None,
        diem=f"Điểm{diem_match.group(1)}" if diem_match else None,
        doc_ids=doc_ids,
        unresolved_document=not doc_ids and bool(_DOC_NUMBER.search(folded)),
    )


def _match_document_ids(folded: str, alias_map: AliasMap) -> tuple[str, ...]:
    """Khớp alias đã gập dấu (kể cả biến thể lõi `168/2024`) với số hiệu/alias người dùng nêu."""
    if not folded:
        return ()
    raw_matches: list[tuple[int, str, tuple[str, ...]]] = []
    for alias, value in alias_map.items():
        doc_ids = (value,) if isinstance(value, str) else tuple(value)
        for variant in _alias_variants(str(alias)):
            if len(variant) > len(folded):
                continue
            pattern = re.compile(rf"(?<![0-9a-z]){re.escape(variant)}(?![0-9a-z])")
            for match in pattern.finditer(folded):
                raw_matches.append((match.start(), match.group(0), doc_ids))
    # Alias dài thắng alias ngắn cùng vị trí; bỏ mảnh bị phủ hoàn toàn.
    raw_matches.sort(key=lambda item: (item[0], -len(item[1])))
    accepted: list[tuple[int, str, tuple[str, ...]]] = []
    for start, surface, doc_ids in raw_matches:
        end = start + len(surface)
        if any(
            other_start <= start
            and other_start + len(other_surface) >= end
            and (other_start, other_surface) != (start, surface)
            for other_start, other_surface, _ in accepted
        ):
            continue
        if any(
            other_start == start and other_surface == surface and other_doc_ids == doc_ids
            for other_start, other_surface, other_doc_ids in accepted
        ):
            continue
        accepted.append((start, surface, doc_ids))
    accepted.sort(key=lambda item: item[0])
    ordered: dict[str, None] = {}
    for _, _, doc_ids in accepted:
        for doc_id in doc_ids:
            ordered.setdefault(doc_id, None)
    return tuple(ordered)


def _alias_variants(alias: str) -> set[str]:
    folded = fold_vietnamese(alias)
    variants = {folded}
    core = _NUMBER_CORE.match(folded)
    if core:
        variants.add(core.group(1))
    return {variant for variant in variants if variant}


def _machine_address(provision_id: str | None) -> str:
    if not provision_id:
        return ""
    prefix, separator, address = provision_id.partition(":")
    if not separator:
        address = prefix
    return ".".join(_SEGMENT_DUPLICATE.sub("", segment) for segment in address.split("."))


def _chunk_order_key(chunk_id: str) -> tuple[int, str]:
    match = _SPLIT_SUFFIX.search(chunk_id)
    return (int(match.group(1)) if match else 0, chunk_id)


async def lookup_legal_address(
    pool: AsyncConnectionPool,
    *,
    address: str,
    alias_map: AliasMap,
    today: date,
) -> LookupResult:
    """Tra đúng một địa chỉ pháp lý; mọi tính toán hiệu lực dùng ngày nghiệp vụ `today`."""
    parsed = parse_legal_address(address, alias_map)
    async with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        return await _lookup(cur, parsed=parsed, today=today)


async def _lookup(cur, *, parsed: ParsedLegalAddress, today: date) -> LookupResult:
    if parsed.unresolved_document:
        return _not_found(parsed, reason=REASON_UNKNOWN_DOCUMENT)
    if parsed.doc_ids:
        documents = await _load_documents(cur, parsed.doc_ids)
        if not documents:
            return _not_found(parsed, reason=REASON_UNKNOWN_DOCUMENT)
        loaded_docs = [document for document in documents.values() if document.loaded]
        metadata_docs = [document for document in documents.values() if not document.loaded]
        if metadata_docs and not loaded_docs:
            if len(metadata_docs) == 1:
                return await _metadata_only(cur, parsed, metadata_docs[0])
            return _ambiguous(
                parsed,
                [
                    _candidate_entry(document=document)
                    for document in sorted(metadata_docs, key=lambda item: item.doc_id)
                ],
            )
        candidate_docs = loaded_docs
        doc_ids_filter = [document.doc_id for document in candidate_docs]
    else:
        candidate_docs = []
        doc_ids_filter = []

    if not parsed.dieu:
        return _not_found(
            parsed,
            reason=REASON_MISSING_ARTICLE,
            document=_single_doc(candidate_docs),
        )

    patterns = _article_patterns(parsed.dieu)
    if doc_ids_filter:
        rows = await _fetch_provisions(cur, _PROVISIONS_BY_DOCS_SQL, (doc_ids_filter, *patterns))
    else:
        rows = await _fetch_provisions(cur, _PROVISIONS_GLOBAL_SQL, patterns)
    rows_by_doc: dict[str, list[_ProvisionRow]] = defaultdict(list)
    for row in rows:
        rows_by_doc[row.doc_id].append(row)

    matches = [
        _MatchedProvision(doc_id, node, tuple(doc_rows))
        for doc_id, doc_rows in rows_by_doc.items()
        for node in _matching_provisions(doc_rows, parsed)
    ]
    if not matches:
        return _not_found(
            parsed,
            reason=REASON_UNKNOWN_PROVISION,
            document=_single_doc(candidate_docs),
        )
    if len(matches) > 1:
        if not candidate_docs:
            documents = await _load_documents(cur, [match.doc_id for match in matches])
            candidate_docs = list(documents.values())
        docs_by_id = {document.doc_id: document for document in candidate_docs}
        candidates = [
            _candidate_entry(
                document=docs_by_id[match.doc_id],
                node=match.node,
            )
            for match in matches
        ]
        return _ambiguous(parsed, candidates)

    match = matches[0]
    if candidate_docs:
        docs_by_id = {document.doc_id: document for document in candidate_docs}
        document = docs_by_id.get(match.doc_id)
    else:
        document = None
    if document is None:
        document = (await _load_documents(cur, [match.doc_id])).get(match.doc_id)
    if document is None:
        return _not_found(parsed, reason=REASON_UNKNOWN_DOCUMENT)
    return await _found_result(cur, parsed=parsed, document=document, match=match, today=today)


def _article_patterns(article: str) -> tuple[str, str]:
    return (f"%:{article}", f"%:{article}.%")


async def _fetch_provisions(cur, sql: str, params: Sequence[object]) -> list[_ProvisionRow]:
    await cur.execute(sql, tuple(params))
    return [_ProvisionRow(**row) for row in await cur.fetchall()]


def _matching_provisions(rows: Sequence[_ProvisionRow], parsed: ParsedLegalAddress) -> list[_ProvisionRow]:
    if not parsed.dieu:
        return []
    if parsed.khoan:
        target = parsed.machine_address
        return [row for row in rows if _machine_address(row.id) == target]
    if parsed.diem:
        prefix = f"{parsed.dieu}."
        suffix = f".{parsed.diem}"
        return [
            row
            for row in rows
            if _machine_address(row.id).startswith(prefix) and _machine_address(row.id).endswith(suffix)
        ]
    return [row for row in rows if _machine_address(row.id) == parsed.dieu]


async def _load_documents(cur, doc_ids: Sequence[str]) -> dict[str, _DocumentRow]:
    ids = list(dict.fromkeys(doc_ids))
    if not ids:
        return {}
    await cur.execute(_DOCUMENTS_SQL, (ids,))
    return {row["doc_id"]: _DocumentRow(**row) for row in await cur.fetchall()}


async def _resolve_chunks(
    cur,
    document: _DocumentRow,
    node: _ProvisionRow,
    provisions: Sequence[_ProvisionRow],
) -> tuple[list[_ChunkRow], str]:
    rows_by_id = {row.id: row for row in provisions}
    ancestors: list[str] = []
    current = node.parent
    while current and current not in ancestors:
        ancestors.append(current)
        parent_row = rows_by_id.get(current)
        current = parent_row.parent if parent_row else None

    provision_ids = list(dict.fromkeys([node.id, *ancestors]))
    await cur.execute(_CHUNKS_BY_PROVISION_SQL, (document.doc_id, provision_ids))
    chunks_by_provision: dict[str, list[_ChunkRow]] = defaultdict(list)
    for row in await cur.fetchall():
        chunk = _ChunkRow(**row)
        chunks_by_provision[chunk.provision_id].append(chunk)

    exact = chunks_by_provision.get(node.id)
    if exact:
        return _sort_chunks(exact, provisions), "exact"
    for ancestor in ancestors:
        ancestor_chunks = chunks_by_provision.get(ancestor)
        if ancestor_chunks:
            return _sort_chunks(ancestor_chunks, provisions), "parent"

    await cur.execute(_DESCENDANT_CHUNKS_SQL, (document.doc_id, f"{node.id}.%"))
    descendants = [_ChunkRow(**row) for row in await cur.fetchall()]
    if descendants:
        return _sort_chunks(descendants, provisions), "children"
    return [], "provision_text"


def _sort_chunks(chunks: Sequence[_ChunkRow], provisions: Sequence[_ProvisionRow]) -> list[_ChunkRow]:
    order_by_id = {row.id: row.sort_order for row in provisions}
    return sorted(
        chunks,
        key=lambda chunk: (order_by_id.get(chunk.provision_id, 10**9), _chunk_order_key(chunk.chunk_id)),
    )


async def _found_result(
    cur,
    *,
    parsed: ParsedLegalAddress,
    document: _DocumentRow,
    match: _MatchedProvision,
    today: date,
) -> LookupResult:
    node = match.node
    chunks, chunk_resolution = await _resolve_chunks(cur, document, node, match.provisions)
    chunk_ids = [chunk.chunk_id for chunk in chunks]

    links = await _fetch_links(cur, chunk_ids)
    spans = await _fetch_spans(cur, chunk_ids)
    futures = await _fetch_futures(cur, chunk_ids)

    node_machine = _machine_address(node.id)
    descendant_rows = [
        row
        for row in match.provisions
        if row.id != node.id and _machine_address(row.id).startswith(f"{node_machine}.")
    ]
    ancestors = _ancestor_ids(node, match.provisions)
    related_ids = list(dict.fromkeys([node.id, *ancestors, *(row.id for row in descendant_rows)]))
    relations = await _fetch_relations(cur, related_ids, document.doc_id)

    resolved_chunks = await _fetch_chunks_by_ids(
        cur,
        [link["resolved_chunk_id"] for link in links if link["resolved_chunk_id"]],
    )
    extra_doc_ids = [
        *(link["source_doc"] for link in links),
        *(future["source_doc"] for future in futures),
        *(relation["source_doc"] for relation in relations),
        *(chunk.doc_id for chunk in resolved_chunks.values()),
    ]
    doc_map = {document.doc_id: document}
    doc_map.update(await _load_documents(cur, [doc_id for doc_id in extra_doc_ids if doc_id not in doc_map]))

    spans_by_chunk: dict[str, list[dict]] = defaultdict(list)
    for span in spans:
        spans_by_chunk[span["chunk_id"]].append(span)
    futures_by_chunk: dict[str, list[dict]] = defaultdict(list)
    for future in futures:
        futures_by_chunk[future["chunk_id"]].append(future)
    links_by_chunk: dict[str, list[dict]] = defaultdict(list)
    for link in links:
        links_by_chunk[link["chunk_id"]].append(link)

    stub_ids = {
        chunk_id
        for chunk_id, chunk_spans in spans_by_chunk.items()
        if any(span["kind"] == "stub" for span in chunk_spans)
    }
    full_repeal = node.status == "bi_bai_bo" or (bool(chunks) and len(stub_ids) == len(chunks))

    partial_entries = _partial_repeal_entries(chunks, spans_by_chunk, descendant_rows) if not full_repeal else []
    partial_repeal = not full_repeal and (
        bool(partial_entries) or bool(stub_ids) or any(row.status == "bi_bai_bo" for row in descendant_rows)
    )

    active_link_chunks = {
        link["chunk_id"] for link in links if link["link_kind"] == "active"
    }
    if full_repeal:
        hieu_luc: HieuLuc = "bi_bai_bo"
    elif (
        partial_repeal
        or node.status == "bi_sua_doi"
        or any(chunk.status == "bi_sua_doi" for chunk in chunks)
        or bool(active_link_chunks)
    ):
        hieu_luc = "bi_sua_doi"
    else:
        hieu_luc = "con_hieu_luc"

    chunk_payloads: list[dict[str, object]] = []
    all_notes: list[str] = []
    for chunk in chunks:
        chunk_notes = _chunk_notes(
            chunk,
            links_by_chunk.get(chunk.chunk_id, ()),
            spans_by_chunk.get(chunk.chunk_id, ()),
            futures_by_chunk.get(chunk.chunk_id, ()),
            today,
            is_stub=chunk.chunk_id in stub_ids,
        )
        all_notes.extend(chunk_notes)
        chunk_futures = futures_by_chunk.get(chunk.chunk_id, [])
        chunk_payloads.append(
            {
                "chunk_id": chunk.chunk_id,
                "provision_id": chunk.provision_id,
                "loai": chunk.kind,
                "phan": chunk.part,
                "loai_ghep": chunk_resolution,
                "so_hieu": document.number,
                "dia_chi": format_dia_chi(document.number, _machine_address(chunk.provision_id)),
                "loi_dan": chunk.header,
                "noi_dung": chunk.body.strip() or chunk.header,
                "hieu_luc": _chunk_hieu_luc(
                    chunk,
                    links_by_chunk.get(chunk.chunk_id, ()),
                    spans_by_chunk.get(chunk.chunk_id, ()),
                    is_stub=chunk.chunk_id in stub_ids,
                ),
                "ngay_ap_dung": _earliest_future_date(chunk_futures),
                "con_hieu_luc_tuong_lai": any(future["effective_from"] > today for future in chunk_futures),
                "ghi_chu": chunk_notes,
            }
        )

    descendant_repeal_notes = [f"Bãi bỏ điều khoản: {row.id}" for row in descendant_rows if row.status == "bi_bai_bo"]
    all_notes.extend(descendant_repeal_notes)
    if full_repeal and not any("bãi bỏ" in note.lower() for note in all_notes):
        all_notes.append("Điều khoản đã bị bãi bỏ (tra cứu lịch sử đích danh)")
    notes = list(dict.fromkeys(note for note in all_notes if note))

    moc_hieu_luc = [_future_entry(future, doc_map, today=today) for future in futures]
    future_dates = [future["effective_from"] for future in futures]
    future_active = any(future["effective_from"] > today for future in futures)

    link_payloads = [_link_entry(link, doc_map, resolved_chunks) for link in links]
    quan_he = [_relation_entry(relation, doc_map) for relation in relations]
    van_ban_thay_the = _replacement_entries(relations, doc_map)

    loi_dan = chunk_payloads[0]["loi_dan"] if chunk_payloads else node.text.splitlines()[0]
    noi_dung = (
        "\n\n".join(str(chunk["noi_dung"]) for chunk in chunk_payloads)
        if chunk_payloads
        else node.text
    )
    machine = _machine_address(node.id)
    dia_chi = format_dia_chi(document.number, machine)

    payload = _base_payload("found", parsed)
    _apply_document(payload, document)
    payload.update(
        {
            "hieu_luc": hieu_luc,
            "bi_bai_bo": {
                "toan_phan": full_repeal,
                "mot_phan": partial_repeal,
                "phan_bi_bai_bo": partial_entries,
            },
            "dia_chi": dia_chi,
            "loi_dan": loi_dan,
            "noi_dung": noi_dung,
            "ngay_ap_dung": min(future_dates).isoformat() if future_dates else None,
            "con_hieu_luc_tuong_lai": future_active,
            "moc_hieu_luc": moc_hieu_luc,
            "ghi_chu": notes,
            "doan_trich": chunk_payloads,
            "lien_ket_sua_doi": link_payloads,
            "quan_he": quan_he,
            "van_ban_thay_the": van_ban_thay_the,
            "dieu_khoan": {
                "provision_id": node.id,
                "loai": node.kind,
                "trang_thai": node.status,
                "loai_ghep": chunk_resolution,
                "dia_chi": dia_chi,
                "hieu_luc": hieu_luc,
            },
        }
    )

    warnings: list[str] = []
    if full_repeal:
        warnings.append(WARNING_FULL_REPEAL)
    if partial_repeal:
        warnings.append(WARNING_PARTIAL_REPEAL)
    if future_active:
        warnings.append(WARNING_FUTURE_EFFECTIVITY)
    content = _found_content(
        payload,
        document,
        hieu_luc=hieu_luc,
        full_repeal=full_repeal,
        partial_repeal=partial_repeal,
        future_active=future_active,
    )
    return LookupResult(payload=payload, content=content, warnings=tuple(warnings))


def _ancestor_ids(node: _ProvisionRow, provisions: Sequence[_ProvisionRow]) -> list[str]:
    rows_by_id = {row.id: row for row in provisions}
    ancestors: list[str] = []
    current = node.parent
    while current and current not in ancestors:
        ancestors.append(current)
        parent_row = rows_by_id.get(current)
        current = parent_row.parent if parent_row else None
    return ancestors


def _partial_repeal_entries(
    chunks: Sequence[_ChunkRow],
    spans_by_chunk: Mapping[str, Sequence[dict]],
    descendant_rows: Sequence[_ProvisionRow],
) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    seen: set[tuple[object, ...]] = set()

    def add(entry: dict[str, object], key: tuple[object, ...]) -> None:
        if key not in seen:
            seen.add(key)
            entries.append(entry)

    for chunk in chunks:
        for span in spans_by_chunk.get(chunk.chunk_id, ()):
            if span["kind"] == "phrase":
                add(
                    {
                        "loai": "phrase",
                        "chunk_id": chunk.chunk_id,
                        "provision_id": span["provision_id"],
                        "doan_van": span["span"],
                        "mo_ta": f"Có phần bị bãi bỏ: {span['span']}",
                    },
                    ("phrase", chunk.chunk_id, span["span"]),
                )
            elif span["kind"] == "provision":
                add(
                    {
                        "loai": "provision",
                        "chunk_id": chunk.chunk_id,
                        "provision_id": span["provision_id"],
                        "doan_van": "",
                        "mo_ta": f"Bãi bỏ điều khoản: {span['provision_id']}",
                    },
                    ("provision", span["provision_id"]),
                )
    for row in descendant_rows:
        if row.status == "bi_bai_bo":
            add(
                {
                    "loai": "provision",
                    "chunk_id": None,
                    "provision_id": row.id,
                    "doan_van": "",
                    "mo_ta": f"Bãi bỏ điều khoản: {row.id}",
                },
                ("provision", row.id),
            )
    return entries


def _chunk_notes(
    chunk: _ChunkRow,
    links: Sequence[dict],
    spans: Sequence[dict],
    futures: Sequence[dict],
    today: date,
    *,
    is_stub: bool,
) -> list[str]:
    notes: list[str] = []
    for link in links:
        message = link["note"] or _link_message(link)
        notes.append(message)
    for span in spans:
        if span["kind"] == "phrase":
            notes.append(f"Có phần bị bãi bỏ: {span['span']}")
        elif span["kind"] == "provision":
            notes.append(f"Bãi bỏ điều khoản: {span['provision_id']}")
    for future in futures:
        if future["effective_from"] > today:
            label = future["note"] or future["source_doc"]
            notes.append(f"Hiệu lực từ {future['effective_from'].strftime('%d/%m/%Y')}: {label}")
    if is_stub:
        notes.append("Điều khoản đã bị bãi bỏ (tra cứu lịch sử đích danh)")
    notes.extend(format_chunk_footnotes(chunk.footnotes))
    return list(dict.fromkeys(note for note in notes if note))


def _chunk_hieu_luc(
    chunk: _ChunkRow,
    links: Sequence[dict],
    spans: Sequence[dict],
    *,
    is_stub: bool,
) -> HieuLuc:
    if is_stub:
        return "bi_bai_bo"
    if (
        chunk.status == "bi_sua_doi"
        or any(link["link_kind"] == "active" for link in links)
        or any(span["kind"] in ("phrase", "provision") for span in spans)
    ):
        return "bi_sua_doi"
    return "con_hieu_luc"


def _link_message(link: Mapping[str, object]) -> str:
    if link["link_kind"] == "consolidated":
        return f"Sửa đổi đã hợp nhất bởi {link['source_doc']} ({link['source_id']})"
    return f"Sửa đổi bởi {link['source_doc']} ({link['source_id']})"


def _earliest_future_date(futures: Sequence[dict]) -> str | None:
    if not futures:
        return None
    return min(future["effective_from"] for future in futures).isoformat()


def _future_entry(future: dict, doc_map: Mapping[str, _DocumentRow], *, today: date) -> dict[str, object]:
    source_doc = future["source_doc"]
    return {
        "chunk_id": future["chunk_id"],
        "provision_id": future["provision_id"],
        "source_doc": source_doc,
        "nguon_so_hieu": _doc_number(doc_map, source_doc),
        "effective_from": future["effective_from"].isoformat(),
        "applies_to": future["applies_to"],
        "note": future["note"],
        "source_quote": future["source_quote"],
        "con_tuong_lai": future["effective_from"] > today,
    }


def _link_entry(
    link: dict,
    doc_map: Mapping[str, _DocumentRow],
    resolved_chunks: Mapping[str, _ChunkRow],
) -> dict[str, object]:
    source_doc = link["source_doc"]
    resolved = resolved_chunks.get(link["resolved_chunk_id"]) if link["resolved_chunk_id"] else None
    entry: dict[str, object] = {
        "chunk_id": link["chunk_id"],
        "nguon_so_hieu": _doc_number(doc_map, source_doc),
        "nguon_van_ban": source_doc,
        "nguon_id": link["source_id"],
        "loai": link["link_kind"],
        "resolution": link["resolution"],
        "resolved_chunk_id": link["resolved_chunk_id"],
        "resolved_so_hieu": None,
        "resolved_dia_chi": None,
        "resolved_loi_dan": None,
        "resolved_noi_dung": None,
        "ghi_chu": link["note"] or _link_message(link),
    }
    if resolved is not None:
        resolved_number = _doc_number(doc_map, resolved.doc_id)
        entry.update(
            {
                "resolved_so_hieu": resolved_number,
                "resolved_dia_chi": format_dia_chi(resolved_number, _machine_address(resolved.provision_id)),
                "resolved_loi_dan": resolved.header,
                "resolved_noi_dung": resolved.body.strip() or resolved.header,
            }
        )
    return entry


def _relation_entry(relation: dict, doc_map: Mapping[str, _DocumentRow]) -> dict[str, object]:
    source_doc = relation["source_doc"]
    number = _doc_number(doc_map, source_doc)
    source_id = relation["source_id"]
    machine = _machine_address(source_id) if source_id else ""
    return {
        "loai": relation["kind"],
        "cap": relation["level"],
        "nguon_van_ban": source_doc,
        "nguon_so_hieu": number,
        "nguon_id": source_id,
        "nguon_dia_chi": format_dia_chi(number, machine) if machine else None,
        "target_doc": relation["target_doc"],
        "target_id": relation["target_id"],
        "resolution": relation["resolution"],
        "ghi_chu": relation["note"],
    }


def _replacement_entries(
    relations: Sequence[dict],
    doc_map: Mapping[str, _DocumentRow],
) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    seen: set[tuple[object, ...]] = set()
    for relation in relations:
        is_replacement = relation["kind"] == "thay_the"
        if not is_replacement and relation["level"] == "document" and relation["kind"] == "repeal":
            is_replacement = "thay the" in fold_vietnamese(relation["note"] or "")
        if not is_replacement:
            continue
        source_doc = relation["source_doc"]
        key = (source_doc, relation["source_id"], relation["kind"])
        if key in seen:
            continue
        seen.add(key)
        entry: dict[str, object] = {
            "doc_id": source_doc,
            "so_hieu": _doc_number(doc_map, source_doc),
            "nguon_van_ban": source_doc,
            "nguon_id": relation["source_id"],
            "loai_quan_he": relation["kind"],
            "cap": relation["level"],
            "target_id": relation["target_id"],
            "ghi_chu": relation["note"],
        }
        entries.append(entry)
    return entries


def _doc_number(doc_map: Mapping[str, _DocumentRow], doc_id: str) -> str:
    document = doc_map.get(doc_id)
    return document.number if document is not None else doc_id


def _base_payload(status: LookupStatus, parsed: ParsedLegalAddress) -> dict[str, object]:
    return {
        "status": status,
        "address": parsed.raw,
        "ly_do": None,
        "so_hieu": None,
        "doc_id": None,
        "ten": None,
        "loai_van_ban": None,
        "nhan": None,
        "trang_thai": None,
        "trang_thai_ghi_chu": None,
        "loaded": None,
        "ngay_hieu_luc": None,
        "hieu_luc": None,
        "bi_bai_bo": None,
        "dia_chi": None,
        "loi_dan": None,
        "noi_dung": None,
        "ngay_ap_dung": None,
        "con_hieu_luc_tuong_lai": False,
        "moc_hieu_luc": [],
        "ghi_chu": [],
        "doan_trich": [],
        "lien_ket_sua_doi": [],
        "quan_he": [],
        "van_ban_thay_the": [],
        "ung_vien": [],
        "dieu_khoan": None,
    }


def _apply_document(payload: dict[str, object], document: _DocumentRow) -> None:
    payload.update(
        {
            "doc_id": document.doc_id,
            "so_hieu": document.number,
            "ten": document.title,
            "loai_van_ban": loai_van_ban_label(document.type),
            "nhan": document.label,
            "trang_thai": document.status,
            "trang_thai_ghi_chu": document.status_note or None,
            "loaded": document.loaded,
            "ngay_hieu_luc": document.effective.isoformat() if document.effective else None,
        }
    )


def _single_doc(documents: Sequence[_DocumentRow]) -> _DocumentRow | None:
    return documents[0] if len(documents) == 1 else None


def _candidate_entry(
    *,
    document: _DocumentRow,
    node: _ProvisionRow | None = None,
) -> dict[str, object]:
    machine = _machine_address(node.id) if node else ""
    return {
        "doc_id": document.doc_id,
        "so_hieu": document.number,
        "ten": document.title,
        "provision_id": node.id if node else None,
        "dia_chi": format_dia_chi(document.number, machine) if machine else None,
        "loai": node.kind if node else None,
        "trang_thai_dieu_khoan": node.status if node else None,
    }


def _ambiguous(parsed: ParsedLegalAddress, candidates: list[dict[str, object]]) -> LookupResult:
    payload = _base_payload("ambiguous", parsed)
    payload.update(
        {
            "ly_do": REASON_AMBIGUOUS,
            "ung_vien": candidates,
        }
    )
    lines = [f"Trạng thái: ambiguous — địa chỉ '{parsed.raw}' khớp {len(candidates)} ứng viên:"]
    for candidate in candidates:
        detail = candidate["dia_chi"] or candidate["ten"]
        lines.append(f"- {candidate['so_hieu']}: {detail}")
    return LookupResult(
        payload=payload,
        content="\n".join(lines),
        warnings=(WARNING_AMBIGUOUS,),
    )


def _not_found(
    parsed: ParsedLegalAddress,
    *,
    reason: str,
    document: _DocumentRow | None = None,
) -> LookupResult:
    payload = _base_payload("not_found", parsed)
    payload["ly_do"] = reason
    if document is not None:
        _apply_document(payload, document)
    lines = [f"Trạng thái: not_found — {_REASON_TEXT.get(reason, reason)} (địa chỉ: {parsed.raw})."]
    if document is not None:
        lines.append(f"Văn bản đã xác định: {document.number} — {document.title} [{document.status}]")
    lines.append("Không suy diễn nội dung khi Kho văn bản không có dữ liệu.")
    return LookupResult(payload=payload, content="\n".join(lines))


async def _metadata_only(cur, parsed: ParsedLegalAddress, document: _DocumentRow) -> LookupResult:
    relations = await _fetch_relations(cur, [], document.doc_id)
    doc_map = {document.doc_id: document}
    doc_map.update(
        await _load_documents(cur, [relation["source_doc"] for relation in relations if relation["source_doc"]])
    )
    quan_he = [_relation_entry(relation, doc_map) for relation in relations]
    van_ban_thay_the = _replacement_entries(relations, doc_map)
    notes = [document.status_note] if document.status_note else []
    payload = _base_payload("metadata_only", parsed)
    _apply_document(payload, document)
    payload.update(
        {
            "ly_do": REASON_METADATA_ONLY,
            "quan_he": quan_he,
            "van_ban_thay_the": van_ban_thay_the,
            "ghi_chu": notes,
        }
    )
    lines = [
        f"Trạng thái: metadata_only — {document.number}: văn bản chỉ có metadata (loaded=false), "
        "không có nội dung điều khoản trong Kho văn bản.",
        f"Văn bản: {document.number} — {document.title} [{document.status}]",
    ]
    if document.status_note:
        lines.append(f"Ghi chú: {document.status_note}")
    for entry in van_ban_thay_the:
        lines.append(f"Văn bản thay thế (có quan hệ chứng minh): {entry['so_hieu']} — {entry['ghi_chu']}")
    for relation in quan_he:
        lines.append(f"Quan hệ: {relation['loai']} bởi {relation['nguon_so_hieu']} — {relation['ghi_chu']}")
    return LookupResult(payload=payload, content="\n".join(lines), warnings=(WARNING_METADATA_ONLY,))


def _found_content(
    payload: Mapping[str, object],
    document: _DocumentRow,
    *,
    hieu_luc: HieuLuc,
    full_repeal: bool,
    partial_repeal: bool,
    future_active: bool,
) -> str:
    lines = [
        f"Trạng thái: found — {payload['dia_chi']}",
        f"Văn bản: {document.number} — {document.title} [{document.status}]",
    ]
    if document.status_note:
        lines.append(f"Ghi chú văn bản: {document.status_note}")
    lines.append(f"Hiệu lực điều khoản: {hieu_luc}")
    if full_repeal:
        lines.append("Bãi bỏ: toàn phần")
    elif partial_repeal:
        lines.append("Bãi bỏ: một phần")
    for note in payload["ghi_chu"]:
        lines.append(f"- {note}")
    if payload["loi_dan"]:
        lines.append(f"Lời dẫn:\n{payload['loi_dan']}")
    if payload["noi_dung"]:
        lines.append(f"Nội dung:\n{payload['noi_dung']}")
    links = payload["lien_ket_sua_doi"]
    if links:
        lines.append("Liên kết sửa đổi:")
        for link in links:
            source = f"{link['nguon_so_hieu']} ({link['nguon_id']})"
            if link["resolved_chunk_id"]:
                lines.append(f"- {link['loai']}: {source} → {link['resolved_dia_chi']}")
            else:
                lines.append(f"- {link['loai']}: {source} — {link['ghi_chu']}")
    replacements = payload["van_ban_thay_the"]
    if replacements:
        lines.append("Văn bản thay thế (có quan hệ chứng minh):")
        for entry in replacements:
            note = f" — {entry['ghi_chu']}" if entry["ghi_chu"] else ""
            lines.append(f"- {entry['so_hieu']} ({entry['loai_quan_he']}){note}")
    if payload["ngay_ap_dung"]:
        status = "còn tương lai" if future_active else "đã đến/qua"
        lines.append(f"Ngày áp dụng: {payload['ngay_ap_dung']} ({status})")
    return "\n".join(lines)


async def _fetch_links(cur, chunk_ids: Sequence[str]) -> list[dict]:
    ids = list(dict.fromkeys(chunk_ids))
    if not ids:
        return []
    await cur.execute(_AMENDMENT_SQL, (ids,))
    return list(await cur.fetchall())


async def _fetch_spans(cur, chunk_ids: Sequence[str]) -> list[dict]:
    ids = list(dict.fromkeys(chunk_ids))
    if not ids:
        return []
    await cur.execute(_REPEAL_SQL, (ids,))
    return list(await cur.fetchall())


async def _fetch_futures(cur, chunk_ids: Sequence[str]) -> list[dict]:
    ids = list(dict.fromkeys(chunk_ids))
    if not ids:
        return []
    await cur.execute(_FUTURE_SQL, (ids,))
    return list(await cur.fetchall())


async def _fetch_relations(cur, target_ids: Sequence[str], doc_id: str) -> list[dict]:
    await cur.execute(_RELATIONS_SQL, (list(dict.fromkeys(target_ids)), doc_id))
    return list(await cur.fetchall())


async def _fetch_chunks_by_ids(cur, chunk_ids: Sequence[str]) -> dict[str, _ChunkRow]:
    ids = list(dict.fromkeys(chunk_ids))
    if not ids:
        return {}
    await cur.execute(_CHUNKS_BY_ID_SQL, (ids,))
    return {row["chunk_id"]: _ChunkRow(**row) for row in await cur.fetchall()}
