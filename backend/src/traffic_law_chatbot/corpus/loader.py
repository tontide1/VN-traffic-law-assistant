"""Bộ nạp ngoại tuyến `corpus_v2` → PostgreSQL/pgvector (P2-01..P2-04).

Nạp nguyên tử trong một transaction, bỏ qua an toàn khi `corpus_meta` đã khớp, và tính trước
4 bảng tra cứu ADR-0007 để bước cấu trúc pháp lý chạy tất định.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal

import psycopg
from psycopg.types.json import Jsonb

from traffic_law_chatbot.corpus.integrity import CorpusDataset, load_dataset
from traffic_law_chatbot.corpus.lookups import (
    DocAlias,
    FutureEffectivityRow,
    build_amendment_links,
    build_doc_aliases,
    build_future_effectivity,
    build_repeal_spans,
)

CORPUS_TABLES = (
    "corpus_meta",
    "documents",
    "provisions",
    "chunks",
    "relations",
    "doc_aliases",
    "amendment_links",
    "repeal_spans",
    "future_effectivity",
)
TRUNCATE_SQL = f"TRUNCATE {', '.join(CORPUS_TABLES)} RESTART IDENTITY CASCADE"

Status = Literal["loaded", "skipped"]


@dataclass(frozen=True, slots=True)
class LoadResult:
    status: Status
    dataset_version: str
    manifest_sha256: str
    counts: dict[str, int]
    lookups: dict[str, int]

    def as_dict(self) -> dict[str, object]:
        return {
            "status": self.status,
            "dataset_version": self.dataset_version,
            "manifest_sha256": self.manifest_sha256,
            "counts": self.counts,
            "lookups": self.lookups,
        }


@dataclass(frozen=True, slots=True)
class LookupTables:
    aliases: tuple[DocAlias, ...]
    amendment_links: tuple
    repeal_spans: tuple
    future_effectivity: tuple[FutureEffectivityRow, ...]


def build_lookup_tables(dataset: CorpusDataset) -> LookupTables:
    return LookupTables(
        aliases=build_doc_aliases(dataset.documents),
        amendment_links=build_amendment_links(dataset.provisions, dataset.documents, dataset.chunks),
        repeal_spans=build_repeal_spans(dataset.chunks),
        future_effectivity=build_future_effectivity(
            dataset.provenance_dir, dataset.provisions, dataset.relations, dataset.chunks
        ),
    )


def _existing_meta(conn: psycopg.Connection[tuple]) -> tuple[str, str] | None:
    row = conn.execute("SELECT dataset_version, manifest_sha256 FROM corpus_meta").fetchone()
    return (row[0], row[1]) if row else None


def load_corpus(dsn: str, corpus_dir: Path, *, force: bool = False) -> LoadResult:
    """Kiểm toàn vẹn rồi nạp; `force=False` bỏ qua khi `corpus_meta` đã khớp dataset đang có."""
    dataset = load_dataset(Path(corpus_dir))
    lookups = build_lookup_tables(dataset)
    lookups_count = {
        "doc_aliases": len(lookups.aliases),
        "amendment_links": len(lookups.amendment_links),
        "repeal_spans": len(lookups.repeal_spans),
        "future_effectivity": len(lookups.future_effectivity),
    }
    with psycopg.connect(dsn) as conn, conn.transaction():
        existing = _existing_meta(conn)
        if not force and existing == (dataset.dataset_version, dataset.manifest_sha256):
            return LoadResult(
                status="skipped",
                dataset_version=dataset.dataset_version,
                manifest_sha256=dataset.manifest_sha256,
                counts={},
                lookups={},
            )
        conn.execute(TRUNCATE_SQL)
        _insert_documents(conn, dataset.documents)
        _insert_provisions(conn, dataset.provisions)
        _insert_chunks(conn, dataset)
        _insert_relations(conn, dataset.relations)
        _insert_corpus_meta(conn, dataset)
        _insert_lookups(conn, lookups)
    return LoadResult(
        status="loaded",
        dataset_version=dataset.dataset_version,
        manifest_sha256=dataset.manifest_sha256,
        counts=dict(dataset.counts),
        lookups=lookups_count,
    )


def _chunks(rows: Sequence[Sequence[object]], size: int = 1000) -> Iterator[Sequence[Sequence[object]]]:
    for start in range(0, len(rows), size):
        yield rows[start : start + size]


def _insert_documents(conn: psycopg.Connection[tuple], documents: Sequence[dict]) -> None:
    rows = [
        (
            doc["doc_id"],
            doc["number"],
            doc["type"],
            doc["kind"],
            doc["label"],
            doc["title"],
            doc["issued"],
            doc["effective"],
            doc["status"],
            doc["status_note"],
            doc["index"],
            doc["loaded"],
            doc["source"],
            doc["sources"],
            doc["parser"],
            doc["units"],
            None,  # `part_of` điền sau để không vướng khoá ngoại tự thân
            doc["part_of_loaded"],
            doc["consolidates"],
            Jsonb(doc["filter"]) if doc["filter"] is not None else None,
            doc["articles_total"] or 0,
            doc["articles_kept"] or 0,
            doc["nodes_total"] or 0,
            doc["nodes_kept"] or 0,
        )
        for doc in documents
    ]
    with conn.cursor() as cur:
        cur.executemany(
            """
            INSERT INTO documents (doc_id, number, type, kind, label, title, issued, effective, status,
                                   status_note, "index", loaded, source, sources, parser, units, part_of,
                                   part_of_loaded, consolidates, "filter", articles_total, articles_kept,
                                   nodes_total, nodes_kept)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                    %s, %s, %s)
            """,
            rows,
        )
        cur.executemany(
            "UPDATE documents SET part_of = %s WHERE doc_id = %s",
            [(doc["part_of"], doc["doc_id"]) for doc in documents if doc["part_of"]],
        )


def _insert_provisions(conn: psycopg.Connection[tuple], provisions: Sequence[dict]) -> None:
    rows = [
        (
            row["doc_id"],
            row["order"],
            row["id"],
            row["kind"],
            row["address"],
            row["parent"],
            row["title"],
            row["text"],
            row["chapter"],
            row["chapter_title"],
            row["section"],
            row["section_title"],
            row["annex_note"],
            row["index"],
            row["status"],
            row["status_via"],
            row["status_inherited_from"],
        )
        for row in provisions
    ]
    with conn.cursor() as cur:
        for batch in _chunks(rows):
            cur.executemany(
                """
                INSERT INTO provisions (doc_id, "order", id, kind, address, parent, title, text, chapter,
                                        chapter_title, section, section_title, annex_note, "index", status,
                                        status_via, status_inherited_from)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                batch,
            )


def _insert_chunks(conn: psycopg.Connection[tuple], dataset: CorpusDataset) -> None:
    rows = [
        (
            chunk["chunk_id"],
            chunk["provision_id"],
            chunk["doc_id"],
            chunk["kind"],
            chunk["part"],
            chunk["clause_id"],
            chunk["chapter"],
            chunk["chapter_title"],
            chunk["section"],
            chunk["section_title"],
            chunk["header"],
            chunk["body"],
            chunk["text"],
            Jsonb(chunk["footnotes"]),
            chunk["n_tokens"],
            chunk["status"],
            chunk["via"],
            chunk["repealed_payload"],
            dataset.vector_literal(row),
        )
        for row, chunk in enumerate(dataset.chunks)
    ]
    with conn.cursor() as cur:
        for batch in _chunks(rows, 200):
            cur.executemany(
                """
                INSERT INTO chunks (chunk_id, provision_id, doc_id, kind, part, clause_id, chapter,
                                    chapter_title, section, section_title, header, body, text, footnotes,
                                    n_tokens, status, via, repealed_payload, embedding)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s::vector)
                """,
                batch,
            )


def _insert_relations(conn: psycopg.Connection[tuple], relations: Sequence[dict]) -> None:
    rows = [
        (
            row["level"],
            row["kind"],
            row["source_doc"],
            row["target_doc"],
            row["source_id"],
            row["target_id"],
            row["span"],
            row["start"],
            row["end"],
            row["detail"],
            row["origin"],
            row["resolution"],
            row["note"],
        )
        for row in relations
    ]
    with conn.cursor() as cur:
        for batch in _chunks(rows):
            cur.executemany(
                """
                INSERT INTO relations (level, kind, source_doc, target_doc, source_id, target_id, span,
                                       start, "end", detail, origin, resolution, note)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                batch,
            )


def _insert_corpus_meta(conn: psycopg.Connection[tuple], dataset: CorpusDataset) -> None:
    built_at = date.fromisoformat(dataset.dataset["built_at"])
    declared = dataset.dataset
    counts = {
        **declared["counts"],
        "document_status": declared["document_status"],
        "document_type": declared["document_type"],
        "provision_status": declared["provision_status"],
        "embedding": declared["embedding"],
    }
    conn.execute(
        "INSERT INTO corpus_meta (dataset_version, manifest_sha256, built_at, counts) VALUES (%s, %s, %s, %s)",
        (dataset.dataset_version, dataset.manifest_sha256, built_at, Jsonb(counts)),
    )


def _insert_lookups(conn: psycopg.Connection[tuple], lookups: LookupTables) -> None:
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO doc_aliases (alias, doc_id, kind, note) VALUES (%s, %s, %s, %s)",
            [(row.alias, row.doc_id, row.kind, row.note) for row in lookups.aliases],
        )
        cur.executemany(
            """
            INSERT INTO amendment_links (chunk_id, source_doc, source_id, target_doc, target_id, link_kind,
                                         resolution, resolved_chunk_id, note)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            [
                (
                    row.chunk_id,
                    row.source_doc,
                    row.source_id,
                    row.target_doc,
                    row.target_id,
                    row.link_kind,
                    row.resolution,
                    row.resolved_chunk_id,
                    row.note,
                )
                for row in lookups.amendment_links
            ],
        )
        cur.executemany(
            """
            INSERT INTO repeal_spans (chunk_id, provision_id, span, start, "end", kind, historical_only)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            [
                (row.chunk_id, row.provision_id, row.span, row.start, row.end, row.kind, row.historical_only)
                for row in lookups.repeal_spans
            ],
        )
        cur.executemany(
            """
            INSERT INTO future_effectivity (chunk_id, provision_id, source_doc, effective_from, source_quote,
                                            applies_to, note)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            [
                (
                    row.chunk_id,
                    row.provision_id,
                    row.source_doc,
                    row.effective_from,
                    row.source_quote,
                    row.applies_to,
                    row.note,
                )
                for row in lookups.future_effectivity
            ],
        )
