"""Hợp đồng công cụ MCP Chặng 1: catalog, envelope chuẩn hoá, log HMAC không đụng model."""

from __future__ import annotations

import json

import pytest

from tests.mcp_support import (
    INITIALIZE_BODY,
    INITIALIZED_NOTIFICATION,
    call_tool_sync,
    make_mcp_app,
    mcp_call_rows,
    post_rpc_sync,
    seed_dataset_documents,
    structured,
    sync_mcp_client,
    table_count,
    text_content,
)


def test_tools_list_exposes_read_only_list_documents_and_handshake_is_not_logged(test_database_url: str) -> None:
    app = make_mcp_app(test_database_url, auth_mode="none")
    with sync_mcp_client(app) as client:
        initialized = post_rpc_sync(client, INITIALIZE_BODY)
        assert initialized.status_code == 200, initialized.text
        acknowledged = post_rpc_sync(client, INITIALIZED_NOTIFICATION)
        assert acknowledged.status_code == 202, acknowledged.text
        listed = post_rpc_sync(client, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        assert listed.status_code == 200, listed.text

    tools = {tool["name"]: tool for tool in listed.json()["result"]["tools"]}
    assert set(tools) == {"list_documents", "get_document", "lookup_legal_address", "search_traffic_law"}
    assert all(tool["annotations"]["readOnlyHint"] is True for tool in tools.values())
    description = tools["list_documents"]["description"]
    assert "50" in description
    assert "QCVN 41" in description
    assert "nguyên văn" in description
    assert tools["list_documents"]["annotations"]["readOnlyHint"] is True
    assert mcp_call_rows(test_database_url) == []
    assert table_count(test_database_url, "traces") == 0


def test_list_documents_returns_50_metadata_only_with_scope_warnings_and_guidance(test_database_url: str) -> None:
    seed_dataset_documents(test_database_url)
    app = make_mcp_app(test_database_url, auth_mode="none")
    with sync_mcp_client(app) as client:
        result = call_tool_sync(client, "list_documents", {})
        filtered = call_tool_sync(client, "list_documents", {"status": "in-force"})
        repealed = call_tool_sync(client, "list_documents", {"status": "repealed"})

    assert result["isError"] is False
    payload = structured(result)
    assert payload["ok"] is True
    assert payload["count"] == 50
    assert (payload["loaded_count"], payload["metadata_only_count"]) == (38, 12)
    documents = payload["documents"]
    assert len(documents) == 50
    assert all(set(item) == {"doc_id", "so_hieu", "ten", "trang_thai", "loaded", "ghi_chu"} for item in documents)
    assert any(item["loaded"] is False and item["ghi_chu"] for item in documents)
    scope = payload["corpus_scope"]
    assert scope["document_count"] == 50
    assert scope["data_as_of"] == "06/10/2026"
    assert "QCVN 41" in json.dumps(scope, ensure_ascii=False)
    assert any("QCVN 41" in warning for warning in payload["warnings"])
    assert "nguyên văn" in payload["citation_guidance"]

    text = text_content(result)
    assert "50 văn bản" in text
    assert "38 đã nạp nội dung, 12 chỉ có metadata" in text
    assert "QCVN 41" in text
    assert "nguyên văn" in text

    filtered_payload = structured(filtered)
    assert filtered_payload["count"] == 34
    assert (filtered_payload["loaded_count"], filtered_payload["metadata_only_count"]) == (27, 7)
    assert "27 đã nạp nội dung, 7 chỉ có metadata" in text_content(filtered)
    assert all(item["trang_thai"] == "in-force" for item in filtered_payload["documents"])
    repealed_payload = structured(repealed)
    assert repealed_payload["count"] == 1
    assert repealed_payload["documents"][0]["trang_thai"] == "repealed"
    assert repealed_payload["documents"][0]["loaded"] is False


def test_list_documents_invalid_status_is_standard_error_without_side_effects(test_database_url: str) -> None:
    app = make_mcp_app(test_database_url, auth_mode="none", mcp_ip_hourly_quota=1)
    with sync_mcp_client(app) as client:
        invalid = call_tool_sync(client, "list_documents", {"status": "khong-hop-le"})
        valid = call_tool_sync(client, "list_documents", {})

    assert invalid["isError"] is True
    error_payload = structured(invalid)
    assert error_payload["ok"] is False
    assert error_payload["error_code"] == "invalid_input"
    assert "trạng thái" in error_payload["message"].lower()
    assert error_payload["corpus_scope"]["document_count"] == 50
    assert "QCVN 41" in json.dumps(error_payload["warnings"], ensure_ascii=False)
    assert "nguyên văn" in error_payload["citation_guidance"]
    assert "Lỗi MCP" in text_content(invalid)

    assert valid["isError"] is False
    rows = mcp_call_rows(test_database_url)
    assert len(rows) == 1
    assert rows[0]["tool_name"] == "list_documents"
    assert rows[0]["status"] == "ok"
    assert table_count(test_database_url, "traces") == 0


@pytest.mark.parametrize(
    ("auth_mode", "expected_principal"),
    [("none", "ip"), ("static_token", "static_token")],
)
def test_list_documents_logs_hmac_ip_principal_and_never_model_traces(
    test_database_url: str,
    auth_mode: str,
    expected_principal: str,
) -> None:
    seed_dataset_documents(test_database_url)
    app = make_mcp_app(test_database_url, auth_mode=auth_mode)
    with sync_mcp_client(app) as client:
        result = call_tool_sync(client, "list_documents", {}, auth_mode=auth_mode)

    assert result["isError"] is False
    rows = mcp_call_rows(test_database_url)
    assert len(rows) == 1
    row = rows[0]
    assert row["principal_kind"] == expected_principal
    assert row["account_id"] is None
    assert row["client_ip_hash"] is not None
    assert row["client_ip_hash"].startswith("v1:")
    assert row["client_ip_hash"] != "127.0.0.1"
    assert "127.0.0.1" not in row["client_ip_hash"]
    assert row["tool_name"] == "list_documents"
    assert row["status"] == "ok"
    assert row["error_code"] is None
    assert row["rerank_used"] is False
    assert row["degraded"] is False
    assert row["cost_usd"] == 0
    assert row["latency_ms"] >= 0
    serialized = json.dumps(rows, default=str, ensure_ascii=False)
    assert "127.0.0.1" not in serialized
    assert "mcp-test-token" not in serialized
    assert table_count(test_database_url, "traces") == 0
