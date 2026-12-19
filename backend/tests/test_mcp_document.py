"""Hợp đồng công cụ MCP Chặng 1: `get_document` lọc Điều, phân trang SQL và trần byte dòng dài."""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tests.mcp_support import (
    call_tool_sync,
    make_mcp_app,
    mcp_call_rows,
    post_rpc_sync,
    structured,
    sync_mcp_client,
    table_count,
    text_content,
)
from tests.support import FakeClock
from traffic_law_chatbot.config import Settings
from traffic_law_chatbot.corpus.integrity import load_dataset
from traffic_law_chatbot.corpus.loader import load_corpus
from traffic_law_chatbot.mcp.tools.document import (
    MAX_GET_DOCUMENT_CONTENT_BYTES,
    MAX_GET_DOCUMENT_LIMIT,
    MAX_GET_DOCUMENT_OFFSET,
    MAX_GET_DOCUMENT_STRUCTURED_BYTES,
)

DOC_ARTICLE_6_60 = "158/2024/NĐ-CP"
DOC_LONG_LINE = "27/VBHN-BXD@2026-06-12"
LONG_LINE_CHARS = 34_288
ARTICLE_6_ROWS = 17
ARTICLE_60_ROWS = 12


@pytest.fixture(scope="module")
def corpus_dir() -> Path:
    return Settings().resolved_corpus_dir()


@pytest.fixture(scope="module")
def dataset(corpus_dir: Path):
    return load_dataset(corpus_dir)


@pytest.fixture(scope="module")
def loaded_corpus(test_database_url: str, corpus_dir: Path) -> str:
    result = load_corpus(test_database_url, corpus_dir, force=True)
    assert result.status == "loaded"
    return test_database_url


def _structured_bytes(payload: dict[str, Any]) -> int:
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def _assert_within_byte_caps(result: dict[str, Any]) -> dict[str, Any]:
    payload = structured(result)
    assert len(text_content(result).encode("utf-8")) <= MAX_GET_DOCUMENT_CONTENT_BYTES
    assert _structured_bytes(payload) <= MAX_GET_DOCUMENT_STRUCTURED_BYTES
    return payload


def test_get_document_filters_article_descendants_and_paginates_by_offset(loaded_corpus: str) -> None:
    app = make_mcp_app(loaded_corpus, auth_mode="none", clock=FakeClock())
    with sync_mcp_client(app) as client:
        listed = post_rpc_sync(client, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert listed.status_code == 200, listed.text
        registered = {tool["name"]: tool for tool in listed.json()["result"]["tools"]}
        tool = registered["get_document"]
        assert tool["annotations"]["readOnlyHint"] is True
        assert "50" in tool["description"] and "QCVN 41" in tool["description"]
        assert "nguyên văn" in tool["description"]
        assert set(tool["inputSchema"]["properties"]) == {"doc_id", "article", "offset", "limit", "cursor"}
        assert tool["inputSchema"]["required"] == ["doc_id"]
        first = call_tool_sync(
            client,
            "get_document",
            {"doc_id": DOC_ARTICLE_6_60, "article": "Điều 6", "limit": 5},
        )
        first_payload = _assert_within_byte_caps(first)
        assert first["isError"] is False
        assert first_payload["found"] is True
        assert first_payload["loaded"] is True
        assert first_payload["article"] == "Điều6"
        assert first_payload["document"]["doc_id"] == DOC_ARTICLE_6_60
        assert first_payload["total"] == ARTICLE_6_ROWS
        assert first_payload["returned"] == 5
        assert first_payload["has_more"] is True
        assert first_payload["next_offset"] == 5
        assert isinstance(first_payload["next_cursor"], str)
        assert "Điều 6" in text_content(first)

        pages: list[dict[str, Any]] = [first_payload]
        while pages[-1]["next_cursor"] is not None:
            page = call_tool_sync(
                client,
                "get_document",
                {
                    "doc_id": DOC_ARTICLE_6_60,
                    "article": "Điều 6",
                    "limit": 5,
                    "offset": pages[-1]["next_offset"],
                    "cursor": pages[-1]["next_cursor"],
                },
            )
            page_payload = _assert_within_byte_caps(page)
            assert page["isError"] is False
            assert page_payload["offset"] == pages[-1]["next_offset"]
            pages.append(page_payload)

        article_6 = [item for page in pages for item in page["provisions"]]
        assert len(pages) == 4
        assert len(article_6) == ARTICLE_6_ROWS
        assert [item["order"] for item in article_6] == sorted(item["order"] for item in article_6)
        assert len({item["order"] for item in article_6}) == ARTICLE_6_ROWS
        assert all(
            item["id"] == f"{DOC_ARTICLE_6_60}:Điều6" or item["id"].startswith(f"{DOC_ARTICLE_6_60}:Điều6.")
            for item in article_6
        )
        assert all(not (item["id"] or "").startswith(f"{DOC_ARTICLE_6_60}:Điều60") for item in article_6)
        last = pages[-1]
        assert last["returned"] == 2
        assert last["next_offset"] is None
        assert last["next_cursor"] is None
        assert last["has_more"] is False
        article_60 = call_tool_sync(
            client,
            "get_document",
            {"doc_id": DOC_ARTICLE_6_60, "article": "Điều 60", "limit": 50},
        )
        article_60_payload = _assert_within_byte_caps(article_60)
        assert article_60_payload["total"] == ARTICLE_60_ROWS
        assert article_60_payload["article"] == "Điều60"
        assert article_60_payload["has_more"] is False
        assert "trang cuối" in text_content(article_60)
        assert all(
            item["id"] == f"{DOC_ARTICLE_6_60}:Điều60" or item["id"].startswith(f"{DOC_ARTICLE_6_60}:Điều60.")
            for item in article_60_payload["provisions"]
        )
        article_6_compact = call_tool_sync(
            client,
            "get_document",
            {"doc_id": DOC_ARTICLE_6_60, "article": "Điều6", "limit": 50},
        )
        assert structured(article_6_compact)["total"] == ARTICLE_6_ROWS

        rows = mcp_call_rows(loaded_corpus)
        assert rows
        assert all(row["tool_name"] == "get_document" and row["status"] == "ok" for row in rows)
        assert table_count(loaded_corpus, "traces") == 0


def test_get_document_reassembles_34288_char_line_without_loss_or_duplication(
    loaded_corpus: str,
    dataset,
) -> None:
    long_provision = next(
        row
        for row in dataset.provisions
        if row["doc_id"] == DOC_LONG_LINE and len(row["text"]) == LONG_LINE_CHARS
    )
    doc_provisions = sorted(
        (row for row in dataset.provisions if row["doc_id"] == DOC_LONG_LINE),
        key=lambda row: row["order"],
    )
    long_index = next(index for index, row in enumerate(doc_provisions) if row["order"] == long_provision["order"])
    assert long_index > 0

    app = make_mcp_app(loaded_corpus, auth_mode="none", clock=FakeClock())
    collected: list[str] = []
    seen_orders: Counter[int] = Counter()
    pages = 0
    expected_next_offset: int | None = None
    with sync_mcp_client(app) as client:
        response = call_tool_sync(
            client,
            "get_document",
            {"doc_id": DOC_LONG_LINE, "offset": long_index, "limit": 50},
        )
        while True:
            pages += 1
            assert pages <= 20
            assert response["isError"] is False
            payload = _assert_within_byte_caps(response)
            assert payload["found"] is True
            assert payload["loaded"] is True
            assert payload["total"] == len(doc_provisions)
            if expected_next_offset is not None:
                assert payload["offset"] == expected_next_offset
            assert payload["has_more"] == (payload["next_cursor"] is not None)
            assert payload["has_more"] == (payload["next_offset"] is not None)
            assert payload["returned"] == len(payload["provisions"])
            assert payload["returned"] >= 1
            for item in payload["provisions"]:
                seen_orders[item["order"]] += 1
                assert item["text_length"] == len(item["text"])
                assert item["text_total_chars"] > 0
                if item["order"] == long_provision["order"]:
                    assert item["text_total_chars"] == LONG_LINE_CHARS
                    assert item["text_offset"] == len("".join(collected))
                    assert item["text"] in text_content(response)
                    collected.append(item["text"])
            if not payload["has_more"]:
                break
            expected_next_offset = payload["next_offset"]
            response = call_tool_sync(
                client,
                "get_document",
                {
                    "doc_id": DOC_LONG_LINE,
                    "limit": 50,
                    "offset": payload["next_offset"],
                    "cursor": payload["next_cursor"],
                },
            )

    assert pages > 1
    assert "".join(collected) == long_provision["text"]
    assert seen_orders[long_provision["order"]] >= 1
    assert set(seen_orders) == {row["order"] for row in doc_provisions[long_index:]}
    assert all(count == 1 for order, count in seen_orders.items() if order != long_provision["order"])
    last_payload = structured(response)
    assert last_payload["next_offset"] is None
    assert last_payload["next_cursor"] is None
    assert last_payload["has_more"] is False
    assert "trang cuối" in text_content(response)


def test_get_document_reports_loaded_missing_reason_and_effectivity_warnings_by_clock(
    loaded_corpus: str,
) -> None:
    clock = FakeClock(datetime(2026, 6, 1, 9, 0, tzinfo=UTC))
    app = make_mcp_app(loaded_corpus, auth_mode="none", clock=clock)
    with sync_mcp_client(app) as client:
        missing_body = call_tool_sync(client, "get_document", {"doc_id": "160/2024/NĐ-CP"})
        missing_payload = _assert_within_byte_caps(missing_body)
        assert missing_body["isError"] is False
        assert missing_payload["found"] is True
        assert missing_payload["loaded"] is False
        assert missing_payload["provisions"] == []
        assert missing_payload["total"] == 0
        assert missing_payload["next_offset"] is None
        assert missing_payload["next_cursor"] is None
        assert "bãi bỏ" in missing_payload["ly_do_thieu_than"]
        assert missing_payload["document"]["loaded"] is False
        assert any("metadata" in warning or "thân" in warning for warning in missing_payload["warnings"])
        assert any("bãi bỏ" in warning for warning in missing_payload["warnings"])
        missing_text = text_content(missing_body)
        assert "Lý do thiếu thân" in missing_text
        assert "loaded: false" in missing_text

        unknown = call_tool_sync(client, "get_document", {"doc_id": "khong-ton-tai/2026"})
        unknown_payload = _assert_within_byte_caps(unknown)
        assert unknown_payload["found"] is False
        assert unknown_payload["loaded"] is False
        assert unknown_payload["document"] is None
        assert unknown_payload["provisions"] == []
        assert "Không tìm thấy" in unknown_payload["ly_do_thieu_than"]
        assert any("Không tìm thấy" in warning for warning in unknown_payload["warnings"])

        future_document = call_tool_sync(
            client,
            "get_document",
            {"doc_id": "238/2026/NĐ-CP", "article": "Điều 1"},
        )
        future_doc_payload = _assert_within_byte_caps(future_document)
        assert future_doc_payload["loaded"] is True
        assert future_doc_payload["total"] > 0
        future_warnings = " ".join(future_doc_payload["warnings"])
        assert "15/08/2026" in future_warnings
        assert "chưa có hiệu lực" in future_warnings
        assert "15/08/2026" in text_content(future_document)

        clock.set(datetime(2026, 9, 1, 9, 0, tzinfo=UTC))
        effective_document = call_tool_sync(
            client,
            "get_document",
            {"doc_id": "238/2026/NĐ-CP", "article": "Điều 1"},
        )
        effective_warnings = " ".join(structured(effective_document)["warnings"])
        assert "15/08/2026" not in effective_warnings
        assert "chưa có hiệu lực" not in effective_warnings

        future_provision = call_tool_sync(
            client,
            "get_document",
            {"doc_id": "236/2026/NĐ-CP", "article": "Điều 18"},
        )
        future_provision_payload = _assert_within_byte_caps(future_provision)
        provision_item = next(
            item
            for item in future_provision_payload["provisions"]
            if item["id"] == "236/2026/NĐ-CP:Điều18.Khoản2"
        )
        assert provision_item["id"] == "236/2026/NĐ-CP:Điều18.Khoản2"
        assert any("01/07/2027" in note for note in provision_item["ghi_chu"])
        assert any("01/07/2027" in warning for warning in future_provision_payload["warnings"])

        clock.set(datetime(2027, 8, 1, 9, 0, tzinfo=UTC))
        past_provision = call_tool_sync(
            client,
            "get_document",
            {"doc_id": "236/2026/NĐ-CP", "article": "Điều 18"},
        )
        past_item = next(
            item
            for item in structured(past_provision)["provisions"]
            if item["id"] == "236/2026/NĐ-CP:Điều18.Khoản2"
        )
        assert not any("01/07/2027" in note for note in past_item["ghi_chu"])
        assert not any("01/07/2027" in warning for warning in structured(past_provision)["warnings"])

        repealed_part = call_tool_sync(
            client,
            "get_document",
            {"doc_id": "151/2024/NĐ-CP", "article": "Điều 8"},
        )
        repealed_payload = _assert_within_byte_caps(repealed_part)
        assert repealed_payload["provisions"][0]["status"] == "bi_bai_bo"
        assert any("bãi bỏ" in warning for warning in repealed_payload["warnings"])


def test_get_document_validates_input_and_wrong_cursor_before_admission(loaded_corpus: str) -> None:
    app = make_mcp_app(
        loaded_corpus,
        auth_mode="none",
        clock=FakeClock(),
        mcp_ip_hourly_quota=2,
    )
    invalid_cases: list[dict[str, Any]] = [
        {"doc_id": ""},
        {"doc_id": "   "},
        {"doc_id": "x" * 201},
        {"doc_id": DOC_ARTICLE_6_60, "article": "Khoản 1"},
        {"doc_id": DOC_ARTICLE_6_60, "article": "Điều"},
        {"doc_id": DOC_ARTICLE_6_60, "article": "Điều abc"},
        {"doc_id": DOC_ARTICLE_6_60, "offset": -1},
        {"doc_id": DOC_ARTICLE_6_60, "offset": MAX_GET_DOCUMENT_OFFSET + 1},
        {"doc_id": DOC_ARTICLE_6_60, "limit": 0},
        {"doc_id": DOC_ARTICLE_6_60, "limit": MAX_GET_DOCUMENT_LIMIT + 1},
        {"doc_id": DOC_ARTICLE_6_60, "cursor": "khong-hop-le"},
        {"doc_id": DOC_ARTICLE_6_60, "cursor": "eyJ2IjoxfQ.c2ln"},
    ]
    with sync_mcp_client(app) as client:
        for arguments in invalid_cases:
            result = call_tool_sync(client, "get_document", arguments)
            assert result["isError"] is True, arguments
            payload = structured(result)
            assert payload["ok"] is False
            assert payload["error_code"] == "invalid_input"
            assert payload["corpus_scope"]["document_count"] == 50
            assert any("QCVN 41" in warning for warning in payload["warnings"])
            assert "nguyên văn" in payload["citation_guidance"]
        assert mcp_call_rows(loaded_corpus) == []

        first = call_tool_sync(
            client,
            "get_document",
            {"doc_id": DOC_ARTICLE_6_60, "article": "Điều 6", "limit": 2},
        )
        first_payload = structured(first)
        assert first["isError"] is False
        assert first_payload["returned"] == 2
        valid_cursor = first_payload["next_cursor"]
        valid_offset = first_payload["next_offset"]
        assert isinstance(valid_cursor, str)

        tampered = valid_cursor[:-1] + ("A" if valid_cursor[-1] != "A" else "B")
        wrong_cursor_cases: list[dict[str, Any]] = [
            {"doc_id": DOC_ARTICLE_6_60, "article": "Điều 6", "cursor": tampered},
            {"doc_id": DOC_ARTICLE_6_60, "article": "Điều 60", "cursor": valid_cursor},
            {"doc_id": "168/2024/NĐ-CP", "article": "Điều 6", "cursor": valid_cursor},
            {"doc_id": DOC_ARTICLE_6_60, "article": "Điều 6", "cursor": valid_cursor[:10]},
        ]
        for arguments in wrong_cursor_cases:
            result = call_tool_sync(client, "get_document", arguments)
            assert result["isError"] is True, arguments
            payload = structured(result)
            assert payload["error_code"] == "invalid_input"
        assert len(mcp_call_rows(loaded_corpus)) == 1

        second = call_tool_sync(
            client,
            "get_document",
            {
                "doc_id": DOC_ARTICLE_6_60,
                "article": "Điều 6",
                "offset": valid_offset,
                "cursor": valid_cursor,
            },
        )
        assert second["isError"] is False
        assert structured(second)["provisions"][0]["id"].startswith(f"{DOC_ARTICLE_6_60}:Điều6")
        assert len(mcp_call_rows(loaded_corpus)) == 2

        exhausted = call_tool_sync(
            client,
            "get_document",
            {"doc_id": DOC_ARTICLE_6_60, "article": "Điều 6", "limit": 1},
        )
        assert exhausted["isError"] is True
        assert structured(exhausted)["error_code"] == "rate_limited"
        rows = mcp_call_rows(loaded_corpus)
        assert [row["tool_name"] for row in rows] == ["get_document", "get_document"]
        assert [row["status"] for row in rows] == ["ok", "ok"]
        assert table_count(loaded_corpus, "traces") == 0


def test_get_document_attaches_vbhn_footnotes_to_article_provisions_without_polluting_warnings(
    loaded_corpus: str,
) -> None:
    app = make_mcp_app(loaded_corpus, auth_mode="none", clock=FakeClock())
    with sync_mcp_client(app) as client:
        result = call_tool_sync(
            client,
            "get_document",
            {"doc_id": "55/VBHN-VPQH@2026-03-23", "article": "Điều 62", "limit": 50},
        )
    assert result["isError"] is False
    payload = _assert_within_byte_caps(result)
    text = text_content(result)

    clause_7 = next(
        item for item in payload["provisions"] if item["id"] == "55/VBHN-VPQH@2026-03-23:Điều62.Khoản7"
    )
    assert all(item["kind"] != "footnote" for item in payload["provisions"])
    assert any("118/2025/QH15" in note and "khoản 23 Điều 7" in note for note in clause_7["ghi_chu"])
    assert not any("118/2025/QH15" in warning for warning in payload["warnings"])
    assert "118/2025/QH15" in text
    assert "khoản 23 Điều 7" in text
