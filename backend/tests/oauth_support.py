"""Helper test OAuth Chặng 2: app thật trên PostgreSQL, issuer HTTPS cố định."""

from __future__ import annotations

from typing import Any

import psycopg
from fastapi import FastAPI
from psycopg.rows import dict_row

from tests.fakes import FakeDecisionClient, FakeEmbeddingClient, FakeLLMClient
from traffic_law_chatbot.api import create_app
from traffic_law_chatbot.config import Settings

OAUTH_ISSUER = "https://mcp.example.test"
OAUTH_RESOURCE = f"{OAUTH_ISSUER}/mcp"
OAUTH_RESOURCE_METADATA_URL = f"{OAUTH_ISSUER}/.well-known/oauth-protected-resource"


def oauth_settings(database_url: str, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": database_url,
        "mcp_auth_mode": "oauth",
        "cookie_secure": True,
        "mcp_oauth_issuer": OAUTH_ISSUER,
        "settings_key": "oauth-test-settings-key",
        "bootstrap_super_admin_email": "",
        "bootstrap_super_admin_password": "",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


def make_oauth_app(database_url: str, *, clock: Any = None, **overrides: Any) -> FastAPI:
    return create_app(
        settings=oauth_settings(database_url, **overrides),
        clock=clock,
        embedding_client=FakeEmbeddingClient(error=AssertionError("OAuth không được gọi embedding")),
        decision_client=FakeDecisionClient(
            gate_error=AssertionError("OAuth không được gọi Jev gate"),
            rerank_error=AssertionError("OAuth không được gọi Jev rerank"),
        ),
        llm_client=FakeLLMClient(error=AssertionError("OAuth không được gọi LLM")),
    )


def oauth_client_rows(database_url: str) -> list[dict[str, Any]]:
    with psycopg.connect(database_url, row_factory=dict_row) as conn:
        return list(conn.execute("SELECT * FROM oauth_clients ORDER BY created_at, client_id").fetchall())
