"""Bước cấu trúc pháp lý trong trần cứng 10 chunk (ADR-0007).

Bước này dùng cấu trúc và đồ thị quan hệ thay vì độ tương đồng văn bản:

* **Nhánh metadata**: văn bản `loaded=false` (`160/2024`, `100/2019`, `82/2024`) không có
  chunk riêng; bằng chứng là chunk của văn bản sửa đổi/bãi bỏ **đang hiệu lực** trỏ tới qua
  `relations`. Không tạo `chunk_id` giả, không gán `bi_bai_bo` cho văn bản `in-force-amended`.
  Không có con trỏ cấp điều thì trả `chunks=()` + `metadata_only` (ticket 05 trả lời tất định).
* **Ghim địa chỉ**: tối đa `MAX_PINNED_ARTICLE_CHUNKS` (4) chunk cấp Điều; stub bãi bỏ chỉ
  được kéo khi `LegalAddress` nêu đích danh, gán `bi_bai_bo` và whitelist.
* **Trừ điểm**: tra ngược tham chiếu tới hành vi bị phạt, không suy số điểm từ tiêu đề Điều.
* **Sửa đổi/bãi bỏ/hiệu lực tương lai**: gắn `ghi_chu` và chèn chunk sửa đổi hậu văn bản.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from zoneinfo import ZoneInfo

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot.config import MAX_EVIDENCE_COUNT, MAX_PINNED_ARTICLE_CHUNKS
from traffic_law_chatbot.pipeline.types import EvidenceChunk, HieuLuc, LegalAddress, loai_van_ban_label
from traffic_law_chatbot.retrieval.address import (
    chunk_address,
    display_segment,
    format_dia_chi,
    machine_segment,
    split_address,
)
from traffic_law_chatbot.retrieval.footnotes import format_chunk_footnotes

TIMEZONE = ZoneInfo("Asia/Ho_Chi_Minh")
_METADATA_BRANCH_STATUS: HieuLuc = "con_hieu_luc"
_DIEU_IN_NOTE = re.compile(r"Điều\s*(\d+[a-zA-Zđ]*)")
_POINTER_CHUNKS_LIMIT = MAX_PINNED_ARTICLE_CHUNKS

_CHUNK_COLUMNS = """
    c.chunk_id, c.provision_id, c.doc_id, c.header, c.body, c.footnotes, c.status,
    c.kind = 'qcvn_visual' AS visual_only,
    d.number, d.label, d.type, d.status AS doc_status, d.status_note,
    d."index" AS doc_index, d.loaded, d.effective,
    EXISTS (SELECT 1 FROM repeal_spans r WHERE r.chunk_id = c.chunk_id AND r.kind = 'stub') AS is_stub
"""

_LOAD_CHUNKS_SQL = f"""
SELECT {_CHUNK_COLUMNS}
FROM chunks c
JOIN documents d ON d.doc_id = c.doc_id
WHERE c.chunk_id = ANY(%s)
"""

_ARTICLE_CHUNKS_SQL = f"""
SELECT {_CHUNK_COLUMNS}
FROM chunks c
JOIN documents d ON d.doc_id = c.doc_id
WHERE c.doc_id = %s
  AND (c.provision_id = %s OR c.provision_id LIKE %s)
ORDER BY CASE WHEN c.provision_id = %s THEN 0 ELSE 1 END, c.chunk_id
LIMIT %s
"""

_ARTICLE_CHUNKS_REFERENCING_SQL = f"""
SELECT {_CHUNK_COLUMNS}
FROM chunks c
JOIN documents d ON d.doc_id = c.doc_id
WHERE c.doc_id = %s AND (c.header LIKE %s OR c.body LIKE %s)
ORDER BY c.chunk_id
LIMIT %s
"""

_DOCUMENTS_SQL = """
SELECT doc_id, number, label, status, status_note, loaded, "index"
FROM documents
WHERE doc_id = ANY(%s)
"""

_RELATIONS_SQL = """
SELECT level, kind, source_doc, source_id, target_doc, note
FROM relations
WHERE target_doc = ANY(%s)
ORDER BY CASE level WHEN 'provision' THEN 0 ELSE 1 END, source_doc, source_id NULLS LAST, id
"""

# Một khoản có thể gom nhiều điểm vào một chunk, ở cả hai đầu của tham chiếu.
_POINT_DEDUCTIONS_SQL = f"""
SELECT DISTINCT ON (c.chunk_id) {_CHUNK_COLUMNS}
FROM provisions target
JOIN relations r ON r.target_id = target.id
JOIN provisions source ON source.id = r.source_id
JOIN chunks c ON c.provision_id IN (source.id, source.parent)
JOIN documents d ON d.doc_id = c.doc_id
WHERE (target.id = %s OR (target.parent = %s AND target.kind = 'item'))
  AND target.status <> 'bi_bai_bo' AND source.status <> 'bi_bai_bo'
  AND r.kind = 'tham_chieu' AND r.resolution = 'cung_van_ban'
  AND source.doc_id = target.doc_id
  AND source.text ~ 'bị trừ điểm giấy phép lái xe [0-9]+ điểm'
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
WHERE chunk_id = ANY(%s) AND kind IN ('phrase', 'provision')
ORDER BY chunk_id, id
"""

_FUTURE_SQL = """
SELECT chunk_id, effective_from, source_doc, note
FROM future_effectivity
WHERE chunk_id = ANY(%s)
ORDER BY chunk_id, effective_from, id
"""


@dataclass(frozen=True, slots=True)
class StructureOutcome:
    """Kết quả bước cấu trúc; `metadata_only` chỉ bật khi metadata không có chunk nguồn."""

    chunks: tuple[EvidenceChunk, ...] = ()
    allowed_repealed_chunk_ids: tuple[str, ...] = ()
    metadata_only: bool = False
    metadata_branch: bool = False


@dataclass(frozen=True, slots=True)
class _ChunkRow:
    chunk_id: str
    provision_id: str
    doc_id: str
    header: str
    body: str
    status: str
    number: str
    label: str
    type: str
    doc_status: str
    status_note: str
    doc_index: bool
    loaded: bool
    effective: date | None
    is_stub: bool
    visual_only: bool
    footnotes: object = ()


@dataclass(frozen=True, slots=True)
class _DocumentRow:
    doc_id: str
    number: str
    label: str
    status: str
    status_note: str
    loaded: bool
    index: bool


def _content(header: str, body: str, label: str, number: str) -> str:
    """Bỏ dòng đầu `header` trùng nhãn/số hiệu, ghép `body`; `body == ""` rơi về `header`."""
    lines = header.splitlines()
    if lines and (
        lines[0].strip().casefold() == label.strip().casefold()
        or lines[0].strip().casefold() == number.strip().casefold()
    ):
        lines = lines[1:]
    if not body.strip():
        return header
    return "\n".join([*lines, body]).strip()


def _hieu_luc_of(row: _ChunkRow) -> HieuLuc:
    if row.is_stub:
        return "bi_bai_bo"
    if row.status == "bi_sua_doi":
        return "bi_sua_doi"
    return "con_hieu_luc"


def _evidence(row: _ChunkRow, *, n: int, ghi_chu: Sequence[str] = (), hieu_luc: HieuLuc | None = None) -> EvidenceChunk:
    address = chunk_address(row.chunk_id)
    article, clause, point = split_address(address)
    footnote_notes = format_chunk_footnotes(row.footnotes)
    notes = tuple(dict.fromkeys(note for note in (*ghi_chu, *footnote_notes) if note))
    base_check_text = f"{row.header}\n{row.body}"
    check_text = "\n".join([base_check_text, *footnote_notes]) if footnote_notes else base_check_text
    return EvidenceChunk(
        n=n,
        chunk_id=row.chunk_id,
        dia_chi=format_dia_chi(row.label, address),
        noi_dung=_content(row.header, row.body, row.label, row.number),
        doc_id=row.doc_id,
        check_text=check_text,
        so_hieu=row.number,
        loai_van_ban=loai_van_ban_label(row.type),
        nhan=row.label,
        dieu=display_segment(article),
        khoan=display_segment(clause),
        diem=display_segment(point),
        hieu_luc=hieu_luc or _hieu_luc_of(row),
        ngay_hieu_luc=row.effective.isoformat() if row.effective else None,
        ghi_chu=notes,
        visual_only=row.visual_only,
    )


def _pin_targets(doc_id: str, address: LegalAddress) -> tuple[str, ...]:
    """Đích ghim từ chi tiết nhất (Điểm → Khoản → Điều) để không cắt mất khoản nằm sau giới hạn Điều."""
    article = machine_segment(address.dieu)
    if not article:
        return ()
    clause = machine_segment(address.khoan)
    point = machine_segment(address.diem)
    targets: list[str] = []
    if clause and point:
        targets.append(f"{doc_id}:{article}.{clause}.{point}")
    if clause:
        targets.append(f"{doc_id}:{article}.{clause}")
    targets.append(f"{doc_id}:{article}")
    return tuple(targets)


class LegalStructureStep:
    """Ghép bằng chứng cuối cùng từ ứng viên rerank, địa chỉ pháp lý và bảng quan hệ."""

    def __init__(
        self,
        pool: AsyncConnectionPool,
        *,
        max_evidence: int = MAX_EVIDENCE_COUNT,
        max_pinned: int = MAX_PINNED_ARTICLE_CHUNKS,
        today: date | None = None,
        allow_pinned_stubs: bool = True,
        enforce_amendment_adjacency: bool = False,
    ) -> None:
        if max_evidence > MAX_EVIDENCE_COUNT:
            raise ValueError(f"max_evidence vượt trần hợp đồng {MAX_EVIDENCE_COUNT}")
        self._pool = pool
        self._max_evidence = max_evidence
        self._max_pinned = min(max_pinned, MAX_PINNED_ARTICLE_CHUNKS)
        self._today = today
        # Chính sách chat giữ stub ghim đích danh (bi_bai_bo); search luôn chặn stub.
        self._allow_pinned_stubs = allow_pinned_stubs
        # Search cắt theo limit nên phải kéo sửa đổi đã là ứng viên về ngay sau chunk bị sửa.
        self._enforce_amendment_adjacency = enforce_amendment_adjacency

    async def run(
        self,
        candidates: Sequence[str],
        addresses: Sequence[LegalAddress] = (),
    ) -> StructureOutcome:
        """Trả bằng chứng đã cấu trúc; `candidates` là chunk_id theo thứ tự rerank."""
        doc_ids = tuple(dict.fromkeys(doc for address in addresses for doc in address.resolved_doc_ids))
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            documents = await self._load_documents(cur, doc_ids)
            metadata_docs = [document for document in documents if not document.loaded]
            if metadata_docs:
                return await self._metadata_outcome(cur, metadata_docs)
            return await self._evidence_outcome(cur, candidates, addresses, documents)

    async def _load_documents(self, cur, doc_ids: Sequence[str]) -> list[_DocumentRow]:
        if not doc_ids:
            return []
        await cur.execute(_DOCUMENTS_SQL, (list(doc_ids),))
        return [_DocumentRow(**row) for row in await cur.fetchall()]

    async def _metadata_outcome(self, cur, metadata_docs: Sequence[_DocumentRow]) -> StructureOutcome:
        """Chọn chunk nguồn **đang hiệu lực** qua `relations`; không tạo chunk_id giả."""
        target_ids = [document.doc_id for document in metadata_docs]
        await cur.execute(_RELATIONS_SQL, (target_ids,))
        relations = await cur.fetchall()
        notes_by_target: dict[str, list[str]] = {doc_id: [] for doc_id in target_ids}
        pointers: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for relation in relations:
            notes_by_target[relation["target_doc"]].append(relation["note"])
            pointer = await self._pointer_for_relation(cur, relation)
            if pointer and pointer not in seen:
                seen.add(pointer)
                pointers.append(pointer)

        rows: list[_ChunkRow] = []
        seen_chunks: set[str] = set()
        for source_doc, article_id in pointers:
            article_rows = await self._article_chunks(cur, source_doc, article_id, limit=_POINTER_CHUNKS_LIMIT)
            for row in article_rows:
                if row.chunk_id in seen_chunks or row.is_stub:
                    continue
                seen_chunks.add(row.chunk_id)
                rows.append(row)
                if len(rows) >= self._max_evidence:
                    break
            if len(rows) >= self._max_evidence:
                break

        status_notes = {document.doc_id: document.status_note for document in metadata_docs if document.status_note}
        chunks = tuple(
            _evidence(
                row,
                n=index,
                ghi_chu=self._metadata_notes(metadata_docs, notes_by_target, status_notes),
                hieu_luc=_METADATA_BRANCH_STATUS,
            )
            for index, row in enumerate(rows, start=1)
        )
        return StructureOutcome(
            chunks=chunks,
            metadata_only=not chunks,
            metadata_branch=True,
        )

    @staticmethod
    def _metadata_notes(
        metadata_docs: Sequence[_DocumentRow],
        notes_by_target: dict[str, list[str]],
        status_notes: dict[str, str],
    ) -> tuple[str, ...]:
        notes: list[str] = []
        for document in metadata_docs:
            notes.extend(notes_by_target.get(document.doc_id, ()))
            if document.doc_id in status_notes:
                notes.append(status_notes[document.doc_id])
        return tuple(dict.fromkeys(note for note in notes if note))

    async def _pointer_for_relation(self, cur, relation: dict) -> tuple[str, str] | None:
        """Suy ra con trỏ cấp điều: `source_id` cấp điều/khoản, `Điều N` trong note, hoặc thân trích."""
        source_id = relation["source_id"]
        source_doc = relation["source_doc"]
        if source_id:
            prefix, _, address = source_id.partition(":")
            article = address.split(".", 1)[0]
            if article.startswith("Điều"):
                return prefix or source_doc, f"{prefix or source_doc}:{article}"
        match = _DIEU_IN_NOTE.search(relation["note"] or "")
        if match:
            return source_doc, f"{source_doc}:Điều{match.group(1)}"
        # Không có con trỏ tường minh: chỉ nhận chunk nguồn thân trích nhắc số hiệu đích.
        target = relation["target_doc"]
        await cur.execute(
            _ARTICLE_CHUNKS_REFERENCING_SQL,
            (source_doc, f"%{target}%", f"%{target}%", _POINTER_CHUNKS_LIMIT),
        )
        rows = await cur.fetchall()
        if not rows:
            return None
        article = rows[0]["provision_id"].partition(":")[2].split(".", 1)[0]
        if not article.startswith("Điều"):
            return None
        return source_doc, f"{source_doc}:{article}"

    async def _article_chunks(self, cur, doc_id: str, article_id: str, *, limit: int) -> list[_ChunkRow]:
        await cur.execute(
            _ARTICLE_CHUNKS_SQL,
            (doc_id, article_id, f"{article_id}.%", article_id, limit),
        )
        return [_ChunkRow(**row) for row in await cur.fetchall()]

    async def _evidence_outcome(
        self,
        cur,
        candidates: Sequence[str],
        addresses: Sequence[LegalAddress],
        documents: Sequence[_DocumentRow],
    ) -> StructureOutcome:
        documents_by_id = {document.doc_id: document for document in documents}
        pinned_ids: list[str] = []
        stub_ids: list[str] = []
        for address in addresses:
            if not address.dieu:
                continue
            for doc_id in address.resolved_doc_ids:
                document = documents_by_id.get(doc_id)
                if document is None or not document.index:
                    continue
                pin_rows: list[_ChunkRow] = []
                for target_id in _pin_targets(doc_id, address):
                    pin_rows = await self._article_chunks(cur, doc_id, target_id, limit=_POINTER_CHUNKS_LIMIT)
                    if pin_rows:
                        break
                for row in pin_rows:
                    if row.chunk_id in pinned_ids:
                        continue
                    if row.is_stub and not self._allow_pinned_stubs:
                        continue
                    pinned_ids.append(row.chunk_id)
                    if row.is_stub:
                        stub_ids.append(row.chunk_id)
                    if len(pinned_ids) >= self._max_pinned:
                        break
                if len(pinned_ids) >= self._max_pinned:
                    break
            if len(pinned_ids) >= self._max_pinned:
                break

        candidate_ids = [chunk_id for chunk_id in dict.fromkeys(candidates) if chunk_id not in pinned_ids]
        rows = await self._load_rows(cur, [*pinned_ids, *candidate_ids])
        row_by_id = {row.chunk_id: row for row in rows}
        ordered = [row_by_id[chunk_id] for chunk_id in [*pinned_ids, *candidate_ids] if chunk_id in row_by_id]
        # Stub không nêu đích danh không bao giờ vào bằng chứng (bất biến 3 của spec).
        ordered = [row for row in ordered if not row.is_stub or row.chunk_id in stub_ids]
        pinned = set(pinned_ids)

        ordered = await self._insert_point_deductions(cur, ordered, candidates, len(pinned))
        ordered = await self._insert_active_amendments(cur, ordered, pinned)
        if not self._allow_pinned_stubs:
            # Search kiểm lại sau khi kéo liên kết để chặn stub lọt qua sửa đổi hậu văn bản.
            ordered = [row for row in ordered if not row.is_stub]
        ordered = ordered[: self._max_evidence]
        final_ids = [row.chunk_id for row in ordered]
        ghi_chu, link_kinds = await self._notes(cur, final_ids, stub_ids)
        chunks = tuple(
            _evidence(
                row,
                n=index,
                ghi_chu=ghi_chu.get(row.chunk_id, ()),
                hieu_luc=self._hieu_luc(row, link_kinds.get(row.chunk_id, ()), stub_ids),
            )
            for index, row in enumerate(ordered, start=1)
        )
        return StructureOutcome(
            chunks=chunks,
            allowed_repealed_chunk_ids=tuple(stub_ids),
            metadata_branch=False,
        )

    async def _load_rows(self, cur, chunk_ids: Sequence[str]) -> list[_ChunkRow]:
        if not chunk_ids:
            return []
        await cur.execute(_LOAD_CHUNKS_SQL, (list(chunk_ids),))
        return [_ChunkRow(**row) for row in await cur.fetchall()]

    async def _insert_point_deductions(
        self, cur, rows: list[_ChunkRow], candidates: Sequence[str], pinned_count: int
    ) -> list[_ChunkRow]:
        # Chỉ mở rộng mức phạt xếp cao nhất theo rerank, không theo thứ tự ghim cấp Điều.
        fines = {
            row.chunk_id: row
            for row in rows[: self._max_evidence]
            if "phạt tiền" in row.header.lower() or "phạt tiền" in row.body.lower()
        }
        fine = next((fines[key] for key in candidates if key in fines), None)
        if fine is None:
            return rows

        position = max(pinned_count, rows.index(fine) + 1)
        if position >= self._max_evidence:
            return rows
        await cur.execute(_POINT_DEDUCTIONS_SQL, (fine.provision_id, fine.provision_id))
        prefix = rows[:position]
        seen = {row.chunk_id for row in prefix}
        deductions = [
            _ChunkRow(**row) for row in await cur.fetchall() if not row["is_stub"] and row["chunk_id"] not in seen
        ]
        if not deductions:
            return rows

        promoted = {row.chunk_id for row in deductions}
        tail = [row for row in rows[position:] if row.chunk_id not in promoted]
        return [*prefix, *deductions, *tail][: self._max_evidence]

    async def _insert_active_amendments(self, cur, rows: Sequence[_ChunkRow], pinned: set[str]) -> list[_ChunkRow]:
        """Chèn sửa đổi hậu văn bản trong giới hạn bằng chứng của lượt tra cứu."""
        chunk_ids = [row.chunk_id for row in rows]
        if not chunk_ids:
            return list(rows)
        await cur.execute(_AMENDMENT_SQL, (chunk_ids,))
        links = await cur.fetchall()
        extra_ids = [
            link["resolved_chunk_id"] for link in links if link["link_kind"] == "active" and link["resolved_chunk_id"]
        ]
        missing = [chunk_id for chunk_id in dict.fromkeys(extra_ids) if chunk_id not in chunk_ids]
        if not missing and not self._enforce_amendment_adjacency:
            return list(rows)
        rows_by_id = {row.chunk_id: row for row in rows}
        extra_rows = {row.chunk_id: row for row in await self._load_rows(cur, missing)}
        rows_by_id.update(extra_rows)
        if self._enforce_amendment_adjacency:
            amendments: dict[str, list[_ChunkRow]] = {}
            for link in links:
                extra = rows_by_id.get(link["resolved_chunk_id"])
                if link["link_kind"] == "active" and extra and not extra.is_stub:
                    amendments.setdefault(link["chunk_id"], []).append(extra)
            return self._select_search_evidence(rows, amendments, pinned)

        result = list(rows)
        for link in links:
            if link["link_kind"] != "active" or not link["resolved_chunk_id"]:
                continue
            extra = rows_by_id.get(link["resolved_chunk_id"])
            if extra is None or extra.chunk_id == link["chunk_id"]:
                continue
            if extra.is_stub and not self._allow_pinned_stubs:
                continue
            amended_at = next((index for index, row in enumerate(result) if row.chunk_id == link["chunk_id"]), None)
            if amended_at is None:
                continue
            if any(row.chunk_id == extra.chunk_id for row in result):
                continue
            if len(result) >= self._max_evidence:
                evict_at = next(
                    (
                        index
                        for index in range(len(result) - 1, -1, -1)
                        if index != amended_at and result[index].chunk_id not in pinned
                    ),
                    None,
                )
                if evict_at is None:
                    continue
                result.pop(evict_at)
                if evict_at < amended_at:
                    amended_at -= 1
            result.insert(amended_at + 1, extra)
        return result

    def _select_search_evidence(
        self, rows: Sequence[_ChunkRow], amendments: dict[str, list[_ChunkRow]], pinned: set[str]
    ) -> list[_ChunkRow]:
        """Xếp bản gốc cùng sửa đổi, không để một nhóm cuối lấn hết kết quả xếp trên."""
        selected: dict[str, _ChunkRow] = {}
        protected = set(pinned)
        for row in rows:
            if len(selected) >= self._max_evidence:
                break
            if row.chunk_id in selected:
                continue
            group = {row.chunk_id: row}
            for extra in amendments.get(row.chunk_id, ()):
                if extra.chunk_id not in selected:
                    group[extra.chunk_id] = extra
            available = self._max_evidence - len(selected)
            if len(group) > available and selected:
                # Thiếu một chỗ ở biên: thay đoạn đơn không ghim, không tách nhóm đã chọn.
                replace = next((key for key in reversed(selected) if key not in protected), None)
                if len(group) == available + 1 and replace is not None:
                    del selected[replace]
                elif row.chunk_id not in pinned:
                    continue
            selected.update(group)
            if row.chunk_id in amendments:
                protected.add(row.chunk_id)
                protected.update(extra.chunk_id for extra in amendments[row.chunk_id])
        return list(selected.values())[: self._max_evidence]

    async def _notes(
        self,
        cur,
        chunk_ids: Sequence[str],
        stub_ids: Sequence[str],
    ) -> tuple[dict[str, tuple[str, ...]], dict[str, tuple[str, ...]]]:
        notes: dict[str, list[str]] = {chunk_id: [] for chunk_id in chunk_ids}
        link_kinds: dict[str, list[str]] = {chunk_id: [] for chunk_id in chunk_ids}
        if not chunk_ids:
            return {}, {}
        await cur.execute(_AMENDMENT_SQL, (list(chunk_ids),))
        for link in await cur.fetchall():
            if link["link_kind"] == "consolidated":
                message = link["note"] or f"Sửa đổi đã hợp nhất bởi {link['source_doc']} ({link['source_id']})"
            else:
                message = link["note"] or f"Sửa đổi bởi {link['source_doc']} ({link['source_id']})"
            notes[link["chunk_id"]].append(message)
            link_kinds[link["chunk_id"]].append(link["link_kind"])
        await cur.execute(_REPEAL_SQL, (list(chunk_ids),))
        for span in await cur.fetchall():
            if span["kind"] == "phrase":
                notes[span["chunk_id"]].append(f"Có phần bị bãi bỏ: {span['span']}")
            else:
                notes[span["chunk_id"]].append(f"Bãi bỏ điều khoản: {span['provision_id']}")
        today = self._today or datetime.now(TIMEZONE).date()
        await cur.execute(_FUTURE_SQL, (list(chunk_ids),))
        for future in await cur.fetchall():
            if future["effective_from"] > today:
                note = future["note"] or future["source_doc"]
                notes[future["chunk_id"]].append(f"Hiệu lực từ {future['effective_from'].strftime('%d/%m/%Y')}: {note}")
        for chunk_id in stub_ids:
            notes.setdefault(chunk_id, []).append("Điều khoản đã bị bãi bỏ (tra cứu lịch sử đích danh)")
        return (
            {chunk_id: tuple(dict.fromkeys(values)) for chunk_id, values in notes.items()},
            {chunk_id: tuple(values) for chunk_id, values in link_kinds.items()},
        )

    @staticmethod
    def _hieu_luc(row: _ChunkRow, link_kinds: Sequence[str], stub_ids: Sequence[str]) -> HieuLuc:
        if row.chunk_id in stub_ids:
            return "bi_bai_bo"
        # Chỉ có cạnh `consolidated` (không `active`) => trạng thái thực thi là còn hiệu lực.
        if link_kinds and all(kind == "consolidated" for kind in link_kinds):
            return "con_hieu_luc"
        return _hieu_luc_of(row)
