"""Helper test Chặng 1: gọi `/mcp` qua ASGI thật và dựng app không gọi model."""

from __future__ import annotations

from typing import Any

import httpx
import psycopg
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.fakes import FakeDecisionClient, FakeEmbeddingClient, FakeLLMClient
from traffic_law_chatbot.api import create_app
from traffic_law_chatbot.config import PipelineConfig, Settings, load_pipeline_config
from traffic_law_chatbot.corpus.integrity import load_dataset

STATIC_TOKEN = "mcp-test-token-0123456789abcdefghijklmnopqrstuvwxyz"
MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "Host": "127.0.0.1:8000",
}
INITIALIZE_BODY = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "test-client", "version": "1.0"},
    },
}
INITIALIZED_NOTIFICATION = {"jsonrpc": "2.0", "method": "notifications/initialized"}


def tools_call_body(name: str, arguments: dict[str, Any] | None = None, *, request_id: int = 1) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments or {}},
    }


def pipeline_with_mcp(**overrides: float) -> PipelineConfig:
    base = load_pipeline_config()
    return base.model_copy(update={"mcp": base.mcp.model_copy(update=overrides)})


def make_mcp_app(
    database_url: str,
    *,
    auth_mode: str = "none",
    pipeline: PipelineConfig | None = None,
    clock: Any = None,
    embedding_client: Any = None,
    decision_client: Any = None,
    llm_client: Any = None,
    document_repository: Any = None,
    static_token: str = STATIC_TOKEN,
    **setting_overrides: Any,
) -> FastAPI:
    """App MCP với provider mặc định cấm gọi mạng để chứng minh Chặng 1 không dùng model."""
    settings = Settings(
        database_url=database_url,
        mcp_auth_mode=auth_mode,
        mcp_static_token=static_token if auth_mode == "static_token" else "",
        **setting_overrides,
    )
    return create_app(
        settings=settings,
        pipeline=pipeline,
        clock=clock,
        document_repository=document_repository,
        embedding_client=embedding_client
        or FakeEmbeddingClient(error=AssertionError("MCP Chặng 1 không được gọi embedding")),
        decision_client=decision_client
        or FakeDecisionClient(
            gate_error=AssertionError("MCP Chặng 1 không được gọi Jev gate"),
            rerank_error=AssertionError("MCP Chặng 1 không được gọi Jev rerank"),
        ),
        llm_client=llm_client or FakeLLMClient(error=AssertionError("MCP Chặng 1 không được gọi LLM")),
    )


def mcp_headers(auth_mode: str = "none", *, extra: dict[str, str] | None = None) -> dict[str, str]:
    headers = dict(MCP_HEADERS)
    if auth_mode == "static_token":
        headers["Authorization"] = f"Bearer {STATIC_TOKEN}"
    if extra:
        headers.update(extra)
    return headers


def sync_mcp_client(app: FastAPI) -> TestClient:
    return TestClient(app, client=("127.0.0.1", 50000))


def async_mcp_client(app: FastAPI, *, auth_mode: str = "none") -> httpx.AsyncClient:
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    if auth_mode == "static_token":
        headers["Authorization"] = f"Bearer {STATIC_TOKEN}"
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:8000",
        headers=headers,
    )


def tool_result(response: httpx.Response) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    payload = response.json()
    assert "result" in payload, payload
    return payload["result"]


def post_rpc_sync(
    client: TestClient,
    body: dict[str, Any],
    *,
    auth_mode: str = "none",
    extra_headers: dict[str, str] | None = None,
) -> httpx.Response:
    return client.post("/mcp", headers=mcp_headers(auth_mode, extra=extra_headers), json=body)


def call_tool_sync(
    client: TestClient,
    name: str,
    arguments: dict[str, Any] | None = None,
    *,
    auth_mode: str = "none",
) -> dict[str, Any]:
    response = post_rpc_sync(client, tools_call_body(name, arguments), auth_mode=auth_mode)
    return tool_result(response)


async def call_tool_async(
    client: httpx.AsyncClient,
    name: str,
    arguments: dict[str, Any] | None = None,
    *,
    request_id: int = 1,
) -> dict[str, Any]:
    response = await client.post("/mcp", json=tools_call_body(name, arguments, request_id=request_id))
    return tool_result(response)


def structured(result: dict[str, Any]) -> dict[str, Any]:
    return result["structuredContent"]


def text_content(result: dict[str, Any]) -> str:
    return result["content"][0]["text"]


def seed_dataset_documents(database_url: str) -> None:
    """Nạp đủ 50 metadata documents từ corpus_v2, không cần chunks/embedding."""
    dataset = load_dataset(Settings().resolved_corpus_dir())
    rows = [
        (
            doc["doc_id"],
            doc["number"],
            doc["type"],
            doc["kind"],
            doc["label"],
            doc["title"],
            doc["status"],
            doc["status_note"],
            doc["index"],
            doc["loaded"],
        )
        for doc in dataset.documents
    ]
    with psycopg.connect(database_url) as conn:
        conn.execute("TRUNCATE corpus_meta, documents CASCADE")
        conn.execute(
            "INSERT INTO corpus_meta (dataset_version, manifest_sha256) VALUES (%s, %s)",
            (dataset.dataset_version, dataset.manifest_sha256),
        )
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO documents (doc_id, number, type, kind, label, title, status, status_note, "index", loaded)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                rows,
            )
        conn.commit()


def mcp_call_rows(database_url: str) -> list[dict[str, Any]]:
    with psycopg.connect(database_url, row_factory=psycopg.rows.dict_row) as conn:
        return list(conn.execute("SELECT * FROM mcp_calls ORDER BY id").fetchall())


def table_count(database_url: str, table: str) -> int:
    with psycopg.connect(database_url) as conn:
        return int(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0])
