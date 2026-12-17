"""Chính sách Bước cấu trúc pháp lý riêng cho search: chặn stub sau khi kéo liên kết."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import psycopg
import pytest

from tests.fakes import FakeEmbeddingClient
from tests.mcp_support import call_tool_sync, make_mcp_app, structured, sync_mcp_client
from tests.support import vector_literal

TOOL = "search_traffic_law"
DOC_AMENDED = "151/2024/NĐ-CP"
DOC_SOURCE = "184/2025/NĐ-CP"
DOC_STUB = "49/VBHN-VPQH"
AMENDED_CHUNK = f"{DOC_AMENDED}:Điều6.Khoản1"
AMENDMENT_CHUNK = f"{DOC_SOURCE}:Điều27.Khoản7"
STUB_CHUNK = f"{DOC_STUB}:Điều83"

TRUNCATE_CORPUS_TABLES = (
    "TRUNCATE amendment_links, repeal_spans, future_effectivity, doc_aliases, chunks, documents, relations "
    "RESTART IDENTITY CASCADE"
)


def _seed(conn: psycopg.Connection) -> None:
    conn.execute(TRUNCATE_CORPUS_TABLES)
    documents = [
        (
            DOC_AMENDED,
            DOC_AMENDED,
            "nghi-dinh",
            "Nghị định",
            "Nghị định 151/2024/NĐ-CP",
            "Quy định chi tiết thi hành Luật Trật tự, an toàn giao thông đường bộ",
            "in-force-amended",
            "",
        ),
        (
            DOC_SOURCE,
            DOC_SOURCE,
            "nghi-dinh",
            "Nghị định",
            "Nghị định 184/2025/NĐ-CP",
            "Sửa đổi, bổ sung một số điều của Nghị định 151/2024/NĐ-CP",
            "in-force",
            "",
        ),
        (
            DOC_STUB,
            "49/VBHN-VPQH",
            "vbhn",
            "Văn bản hợp nhất",
            "Luật 35/2024/QH15 (VBHN 49/VBHN-VPQH, 17/03/2026)",
            "Luật Đường bộ",
            "in-force",
            "",
        ),
    ]
    for doc_id, number, type_, kind, label, title, status, status_note in documents:
        conn.execute(
            """
            INSERT INTO documents (doc_id, number, type, kind, label, title, issued, effective, status,
                                   status_note, "index", loaded)
            VALUES (%s, %s, %s, %s, %s, %s, '2025-01-01', '2025-01-01', %s, %s, true, true)
            """,
            (doc_id, number, type_, kind, label, title, status, status_note),
        )
    chunks = [
        (
            AMENDED_CHUNK,
            DOC_AMENDED,
            "Nghị định 151/2024/NĐ-CP\nĐiều 6. Trách nhiệm hướng dẫn kỹ năng lái xe gắn máy an toàn cho học sinh",
            "1. Bộ Công an chủ trì xây dựng chương trình giảng dạy kỹ năng lái xe gắn máy an toàn.",
            "bi_sua_doi",
        ),
        (
            AMENDMENT_CHUNK,
            DOC_SOURCE,
            "Nghị định 184/2025/NĐ-CP\nĐiều 27. Sửa đổi, bổ sung Nghị định 151/2024/NĐ-CP",
            "7. Sửa đổi Điều 6 về trách nhiệm hướng dẫn kỹ năng lái xe gắn máy an toàn cho học sinh.",
            "con_hieu_luc",
        ),
        (
            STUB_CHUNK,
            DOC_STUB,
            "Luật 35/2024/QH15 (VBHN 49/VBHN-VPQH, 17/03/2026)\nĐiều 83. (Được bãi bỏ)",
            "",
            "con_hieu_luc",
        ),
    ]
    for chunk_id, doc_id, header, body, status in chunks:
        conn.execute(
            """
            INSERT INTO chunks (chunk_id, provision_id, doc_id, kind, part, header, body, text,
                                n_tokens, status, embedding)
            VALUES (%s, %s, %s, 'clause', NULL, %s, %s, %s, 12, %s, %s::vector)
            """,
            (chunk_id, chunk_id, doc_id, header, body, f"{header}\n{body}", status, vector_literal(value=0.1)),
        )
    conn.execute(
        "INSERT INTO doc_aliases (alias, doc_id, kind, note) VALUES ('49/vbhn-vpqh', %s, 'number', '')",
        (DOC_STUB,),
    )
    conn.execute(
        """
        INSERT INTO repeal_spans (chunk_id, provision_id, span, kind, historical_only)
        VALUES (%s, %s, '', 'stub', true)
        """,
        (STUB_CHUNK, STUB_CHUNK),
    )
    conn.execute(
        """
        INSERT INTO amendment_links (chunk_id, source_doc, source_id, target_doc, target_id, link_kind,
                                     resolution, resolved_chunk_id, note)
        VALUES (%s, %s, %s, %s, %s, 'active', 'exact', %s, ''),
               (%s, %s, %s, %s, %s, 'active', 'exact', %s, '')
        """,
        (
            AMENDED_CHUNK,
            DOC_SOURCE,
            AMENDMENT_CHUNK,
            DOC_AMENDED,
            AMENDED_CHUNK,
            AMENDMENT_CHUNK,
            AMENDED_CHUNK,
            DOC_STUB,
            STUB_CHUNK,
            DOC_AMENDED,
            AMENDED_CHUNK,
            STUB_CHUNK,
        ),
    )
    conn.commit()


@pytest.fixture
def stub_link_database(test_database_url: str) -> Iterator[str]:
    with psycopg.connect(test_database_url) as conn:
        _seed(conn)
    try:
        yield test_database_url
    finally:
        with psycopg.connect(test_database_url) as conn:
            conn.execute(TRUNCATE_CORPUS_TABLES)


def _evidence(result: dict[str, Any]) -> list[dict[str, Any]]:
    return structured(result)["evidence"]


def test_search_drops_stub_pulled_by_amendment_link_and_keeps_real_amendment(stub_link_database: str) -> None:
    app = make_mcp_app(stub_link_database, auth_mode="none", embedding_client=FakeEmbeddingClient())
    with sync_mcp_client(app) as client:
        result = call_tool_sync(
            client,
            TOOL,
            {"query": "Trách nhiệm hướng dẫn kỹ năng lái xe gắn máy an toàn cho học sinh", "limit": 4},
        )

    assert result["isError"] is False
    payload = structured(result)
    ids = [entry["chunk_id"] for entry in payload["evidence"]]
    assert AMENDED_CHUNK in ids
    assert AMENDMENT_CHUNK in ids
    assert STUB_CHUNK not in ids
    assert all(entry["hieu_luc"] != "bi_bai_bo" for entry in payload["evidence"])
    assert payload["incomplete_amendments"] is False
    assert payload["missing_amendment_addresses"] == []


def test_search_keeps_amendment_pair_at_limit_boundary(stub_link_database: str) -> None:
    with psycopg.connect(stub_link_database) as conn:
        conn.execute(
            """
            INSERT INTO chunks (chunk_id, provision_id, doc_id, kind, header, body, text, n_tokens, status, embedding)
            VALUES (%s, %s, %s, 'clause', 'Điều 5', 'Giáo trình', 'Giáo trình', 2, 'con_hieu_luc', %s::vector)
            """,
            (f"{DOC_AMENDED}:Điều5", f"{DOC_AMENDED}:Điều5", DOC_AMENDED, vector_literal(value=0.1)),
        )
    app = make_mcp_app(stub_link_database, auth_mode="none", embedding_client=FakeEmbeddingClient())
    with sync_mcp_client(app) as client:
        result = call_tool_sync(client, TOOL, {"query": "Giáo trình Bộ Công an", "limit": 2})

    assert [entry["chunk_id"] for entry in _evidence(result)] == [AMENDED_CHUNK, AMENDMENT_CHUNK]
    assert structured(result)["incomplete_amendments"] is False


def test_search_never_returns_pinned_stub(stub_link_database: str) -> None:
    app = make_mcp_app(stub_link_database, auth_mode="none", embedding_client=FakeEmbeddingClient())
    with sync_mcp_client(app) as client:
        result = call_tool_sync(client, TOOL, {"query": "49/VBHN-VPQH Điều 83", "limit": 4})

    assert result["isError"] is False
    evidence = _evidence(result)
    assert all(entry["chunk_id"] != STUB_CHUNK for entry in evidence)
    assert all(entry["hieu_luc"] != "bi_bai_bo" for entry in evidence)
