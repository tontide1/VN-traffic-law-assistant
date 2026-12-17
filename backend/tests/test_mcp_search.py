"""Công cụ MCP `search_traffic_law`: truy hồi lai + Bước cấu trúc pháp lý qua ASGI thật."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import FastAPI

from tests.fakes import FakeEmbeddingClient
from tests.mcp_support import (
    INITIALIZE_BODY,
    INITIALIZED_NOTIFICATION,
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

TOOL = "search_traffic_law"
FUTURE_CHUNK = "238/2026/NĐ-CP:Điều7.Khoản1.Điểmd"
FUTURE_DATE = "2029-01-01"
AMENDED_CHUNK = "151/2024/NĐ-CP:Điều6.Khoản1"
AMENDMENT_CHUNK = "184/2025/NĐ-CP:Điều27.Khoản7"


@pytest.fixture(scope="module")
def search_database(test_database_url: str) -> str:
    corpus_dir = Settings().resolved_corpus_dir()
    assert load_dataset(corpus_dir).documents
    result = load_corpus(test_database_url, corpus_dir, force=True)
    assert result.status == "loaded"
    return test_database_url


def _search_app(database_url: str, **overrides: Any) -> FastAPI:
    overrides.setdefault("embedding_client", FakeEmbeddingClient())
    return make_mcp_app(database_url, auth_mode="none", **overrides)


def _search(client, query: str, limit: int | None = None) -> dict[str, Any]:
    arguments: dict[str, Any] = {"query": query}
    if limit is not None:
        arguments["limit"] = limit
    return call_tool_sync(client, TOOL, arguments)


def _evidence(result: dict[str, Any]) -> list[dict[str, Any]]:
    return structured(result)["evidence"]


def _by_id(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {item["chunk_id"]: item for item in _evidence(result)}


def test_tools_list_exposes_read_only_search_tool_and_handshake_is_not_logged(search_database: str) -> None:
    app = _search_app(search_database)
    with sync_mcp_client(app) as client:
        initialized = post_rpc_sync(client, INITIALIZE_BODY)
        assert initialized.status_code == 200, initialized.text
        acknowledged = post_rpc_sync(client, INITIALIZED_NOTIFICATION)
        assert acknowledged.status_code == 202, acknowledged.text
        listed = post_rpc_sync(client, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert listed.status_code == 200, listed.text

    tools = {tool["name"]: tool for tool in listed.json()["result"]["tools"]}
    assert TOOL in tools
    tool = tools[TOOL]
    assert "50" in tool["description"]
    assert "QCVN 41" in tool["description"]
    assert "nguyên văn" in tool["description"]
    assert tool["annotations"]["readOnlyHint"] is True
    properties = tool["inputSchema"]["properties"]
    assert "query" in properties
    assert properties["limit"]["default"] == 8
    assert mcp_call_rows(search_database) == []
    assert table_count(search_database, "traces") == 0


@pytest.mark.parametrize("query", ["", "   ", "x" * 501])
def test_search_rejects_invalid_query_before_admission(search_database: str, query: str) -> None:
    app = _search_app(search_database, mcp_ip_hourly_quota=1)
    with sync_mcp_client(app) as client:
        invalid = _search(client, query)
        valid = _search(client, "nồng độ cồn", limit=1)

    assert invalid["isError"] is True
    error_payload = structured(invalid)
    assert error_payload["ok"] is False
    assert error_payload["error_code"] == "invalid_input"
    assert error_payload["corpus_scope"]["document_count"] == 50
    assert "QCVN 41" in error_payload["warnings"][0] or any("QCVN 41" in item for item in error_payload["warnings"])
    assert "Lỗi MCP" in text_content(invalid)
    assert valid["isError"] is False
    rows = mcp_call_rows(search_database)
    assert len(rows) == 1
    assert rows[0]["tool_name"] == TOOL
    assert rows[0]["status"] == "ok"
    assert table_count(search_database, "traces") == 0


def test_search_accepts_500_chars_clamps_limit_and_defaults_to_eight(search_database: str) -> None:
    app = _search_app(search_database, mcp_ip_hourly_quota=10)
    with sync_mcp_client(app) as client:
        lowest = _search(client, "nồng độ cồn", limit=0)
        highest = _search(client, "nồng độ cồn", limit=99)
        defaulted = _search(client, "nồng độ cồn")
        longest = _search(client, "phạt " * 100, limit=1)

    assert len("phạt " * 100) == 500
    assert lowest["isError"] is False
    assert structured(lowest)["limit"] == 1
    assert len(_evidence(lowest)) == 1
    assert structured(highest)["limit"] == 10
    assert 1 < len(_evidence(highest)) <= 10
    assert structured(defaulted)["limit"] == 8
    assert 1 <= len(_evidence(defaulted)) <= 8
    assert longest["isError"] is False
    assert len(mcp_call_rows(search_database)) == 4


def test_search_returns_structured_evidence_without_model_or_traces(search_database: str) -> None:
    app = _search_app(search_database)
    with sync_mcp_client(app) as client:
        result = _search(client, "nồng độ cồn vượt quá 50 miligam trên 100 mililít máu")

    assert result["isError"] is False
    payload = structured(result)
    assert payload["ok"] is True
    assert payload["tool"] == TOOL
    assert payload["limit"] == 8
    assert payload["degraded"] is False
    assert payload["degraded_reasons"] == []
    assert payload["incomplete_amendments"] is False
    assert payload["missing_amendment_addresses"] == []
    assert payload["corpus_scope"]["document_count"] == 50
    assert any("QCVN 41" in warning for warning in payload["warnings"])
    assert "nguyên văn" in payload["citation_guidance"]

    evidence = payload["evidence"]
    assert 1 <= len(evidence) <= 8
    assert [item["n"] for item in evidence] == list(range(1, len(evidence) + 1))
    item = next(entry for entry in evidence if entry["chunk_id"] == "168/2024/NĐ-CP:Điều7.Khoản8")
    assert item["doc_id"] == "168/2024/NĐ-CP"
    assert item["so_hieu"] == "168/2024/NĐ-CP"
    assert item["loi_dan"].startswith("Nghị định 168/2024/NĐ-CP")
    assert item["noi_dung"].strip()
    assert "Điều 7" in item["dia_chi"]
    assert item["trang_thai"] == "in-force-amended"
    assert item["hieu_luc"] == "con_hieu_luc"
    assert set(item["hieu_luc_tung_phan"]) == {"co_phan_bi_bai_bo", "phan_bi_bai_bo"}
    assert item["hieu_luc_tung_phan"]["co_phan_bi_bai_bo"] is False
    assert item["ngay_hieu_luc"] == "2025-01-01"
    assert item["ngay_ap_dung"] == []
    assert item["hieu_luc_tuong_lai"] == []
    assert isinstance(item["ghi_chu"], list)

    text = text_content(result)
    assert item["so_hieu"] in text
    assert "Điều 7" in text
    assert "50 văn bản" in text
    assert "QCVN 41" in text
    assert "nguyên văn" in text

    rows = mcp_call_rows(search_database)
    assert len(rows) == 1
    row = rows[0]
    assert row["tool_name"] == TOOL
    assert row["status"] == "ok"
    assert row["rerank_used"] is False
    assert row["degraded"] is False
    assert row["cost_usd"] == 0
    assert table_count(search_database, "traces") == 0


def test_search_blocks_pinned_repealed_stub(search_database: str) -> None:
    app = _search_app(search_database)
    with sync_mcp_client(app) as client:
        result = _search(client, "49/VBHN-VPQH@2026-03-17 Điều 83", limit=8)

    assert result["isError"] is False
    evidence = _evidence(result)
    assert all(entry["chunk_id"] != "49/VBHN-VPQH@2026-03-17:Điều83" for entry in evidence)
    assert all(entry["hieu_luc"] != "bi_bai_bo" for entry in evidence)
    assert "Điều khoản đã bị bãi bỏ" not in text_content(result)


def test_search_pins_vbhn_alias_and_reports_partial_effectivity(search_database: str) -> None:
    app = _search_app(search_database)
    with sync_mcp_client(app) as client:
        result = _search(client, "Thông tư 79/2024/TT-BCA Điều 4", limit=3)

    evidence = _evidence(result)
    assert evidence
    pinned = evidence[0]
    assert pinned["chunk_id"] == "41/VBHN-BCA@2025-09-11:Điều4"
    assert pinned["so_hieu"] == "41/VBHN-BCA"
    assert pinned["trang_thai"] == "in-force-amended"
    assert pinned["hieu_luc"] == "con_hieu_luc"
    partial = pinned["hieu_luc_tung_phan"]
    assert partial["co_phan_bi_bai_bo"] is True
    assert any(entry["loai"] == "phrase" and entry["span"] == "(được bãi bỏ)" for entry in partial["phan_bi_bai_bo"])
    assert any("Có phần bị bãi bỏ" in note for note in pinned["ghi_chu"])
    text = text_content(result)
    assert "41/VBHN-BCA" in text
    assert "(được bãi bỏ)" in text


def test_search_pulls_point_deductions_after_fine_chunk(search_database: str) -> None:
    app = _search_app(search_database)
    with sync_mcp_client(app) as client:
        result = _search(
            client,
            "Giao phương tiện hoặc để cho người làm công, người đại diện điều khiển phương tiện",
            limit=6,
        )

    evidence = _evidence(result)
    ids = [entry["chunk_id"] for entry in evidence]
    fine_id = "168/2024/NĐ-CP:Điều32.Khoản13"
    assert fine_id in ids
    deductions = [
        entry
        for entry in evidence
        if entry["chunk_id"].startswith("168/2024/NĐ-CP:Điều32.Khoản21.")
        and "bị trừ điểm giấy phép lái xe" in entry["noi_dung"]
    ]
    assert deductions
    assert ids.index(deductions[0]["chunk_id"]) == ids.index(fine_id) + 1


def test_search_pulls_active_amendment_for_amended_chunk(search_database: str) -> None:
    app = _search_app(search_database)
    with sync_mcp_client(app) as client:
        result = _search(client, "151/2024/NĐ-CP Điều 6 Khoản 1", limit=8)

    payload = structured(result)
    assert payload["incomplete_amendments"] is False
    evidence = _by_id(result)
    assert AMENDED_CHUNK in evidence
    assert AMENDMENT_CHUNK in evidence
    amended = evidence[AMENDED_CHUNK]
    assert amended["hieu_luc"] == "bi_sua_doi"
    assert any("Sửa đổi bởi 184/2025/NĐ-CP" in note for note in amended["ghi_chu"])
    assert evidence[AMENDMENT_CHUNK]["hieu_luc"] == "con_hieu_luc"


def test_search_limit_one_flags_incomplete_amendments_in_both_forms(search_database: str) -> None:
    app = _search_app(search_database, mcp_ip_hourly_quota=10)
    with sync_mcp_client(app) as client:
        limited = _search(client, "151/2024/NĐ-CP Điều 6 Khoản 1", limit=1)
        complete = _search(client, "151/2024/NĐ-CP Điều 6 Khoản 1", limit=2)

    assert limited["isError"] is False
    payload = structured(limited)
    assert payload["incomplete_amendments"] is True
    assert payload["missing_amendment_addresses"]
    assert any(
        "184/2025/NĐ-CP" in address and "Điều 27" in address for address in payload["missing_amendment_addresses"]
    )
    assert any("184/2025/NĐ-CP" in warning and "sửa đổi" in warning.lower() for warning in payload["warnings"])
    evidence = payload["evidence"]
    assert [entry["chunk_id"] for entry in evidence] == [AMENDED_CHUNK]
    assert evidence[0]["hieu_luc"] == "bi_sua_doi"

    text = text_content(limited)
    assert "184/2025/NĐ-CP" in text
    assert "Điều 27" in text
    assert "sửa đổi" in text.lower()

    complete_payload = structured(complete)
    assert complete_payload["incomplete_amendments"] is False
    assert complete_payload["missing_amendment_addresses"] == []
    assert {entry["chunk_id"] for entry in complete_payload["evidence"]} == {AMENDED_CHUNK, AMENDMENT_CHUNK}


def test_search_future_effectivity_dates_and_notes_follow_clock(search_database: str, fake_clock: FakeClock) -> None:
    app = _search_app(search_database, clock=fake_clock)
    query = "thiết bị ghi nhận hình ảnh khoang chở khách"
    with sync_mcp_client(app) as client:
        before = _by_id(_search(client, query, limit=5))
        fake_clock.set(datetime(2029, 1, 2, 9, 0, tzinfo=UTC))
        after = _by_id(_search(client, query, limit=5))

    assert FUTURE_CHUNK in before
    future_before = before[FUTURE_CHUNK]
    assert future_before["ngay_ap_dung"] == [FUTURE_DATE]
    assert future_before["hieu_luc_tuong_lai"]
    assert future_before["hieu_luc_tuong_lai"][0]["ngay_ap_dung"] == FUTURE_DATE
    assert any("Hiệu lực từ 01/01/2029" in note for note in future_before["ghi_chu"])

    assert FUTURE_CHUNK in after
    future_after = after[FUTURE_CHUNK]
    assert future_after["ngay_ap_dung"] == []
    assert future_after["hieu_luc_tuong_lai"] == []
    assert all("Hiệu lực từ 01/01/2029" not in note for note in future_after["ghi_chu"])
    assert future_after["ngay_hieu_luc"] == future_before["ngay_hieu_luc"]


def test_search_dense_failure_returns_degraded_bm25_results_with_reason(search_database: str) -> None:
    app = _search_app(
        search_database,
        embedding_client=FakeEmbeddingClient(error=RuntimeError("embedding down")),
    )
    with sync_mcp_client(app) as client:
        result = _search(client, "nồng độ cồn vượt quá 50 miligam trên 100 mililít máu")

    assert result["isError"] is False
    payload = structured(result)
    assert payload["evidence"]
    assert payload["degraded"] is True
    assert payload["degraded_reasons"] == ["dense_khong_kha_dung"]
    assert any("dense_khong_kha_dung" in warning for warning in payload["warnings"])
    assert "dense_khong_kha_dung" in text_content(result)

    rows = mcp_call_rows(search_database)
    assert len(rows) == 1
    assert rows[0]["degraded"] is True
    assert rows[0]["rerank_used"] is False
    assert rows[0]["status"] == "ok"
    assert table_count(search_database, "traces") == 0
