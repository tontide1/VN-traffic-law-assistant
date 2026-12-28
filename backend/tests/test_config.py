"""Hợp đồng cấu hình: TOML hợp lệ, trần hợp đồng, env không lộ bí mật."""

from __future__ import annotations

from pathlib import Path

import pytest

from traffic_law_chatbot.config import (
    DEFAULT_CORPUS_DIR,
    MAX_EVIDENCE_COUNT,
    MAX_REGENERATIONS,
    PipelineContractError,
    Settings,
    load_pipeline_config,
)


def test_committed_pipeline_config_is_valid() -> None:
    config = load_pipeline_config()
    assert config.retrieval.evidence_count == MAX_EVIDENCE_COUNT
    assert config.generator.max_regenerations == MAX_REGENERATIONS
    assert config.generator.reasoning_effort == "none"
    assert config.rerank.batch_size == 20
    assert config.rerank.timeout_seconds == 3.0
    assert config.generator.timeout_seconds == 20.0
    assert config.turn.deadline_seconds == 45.0
    assert config.budget.turn_cost_reserve_usd == 0.005
    assert config.bm25.ambiguous_expansion_weight == 0.5
    assert config.mcp.call_deadline_seconds == 15.0
    assert config.mcp.slot_timeout_seconds == 0.5
    assert config.mcp.db_timeout_seconds == 2.0


def _write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "pipeline.toml"
    path.write_text(body, encoding="utf-8")
    return path


@pytest.mark.parametrize(
    "body",
    [
        "[retrieval]\nevidence_count = 11\n",
        "[generator]\nmax_regenerations = 2\n",
        "[retrieval]\nunknown_key = 1\n",
        "[retrieval]\nevidence_count = 5\ncandidates = 4\n",
        "[rerank]\nbatch_size = 0\n",
        "[mcp]\nslot_timeout_seconds = 20.0\n",
        "[mcp]\ndb_timeout_seconds = 20.0\n",
    ],
)
def test_pipeline_contract_violations(tmp_path: Path, body: str) -> None:
    with pytest.raises(PipelineContractError):
        load_pipeline_config(_write(tmp_path, body))


def test_missing_pipeline_config_fails_loudly(tmp_path: Path) -> None:
    with pytest.raises(PipelineContractError):
        load_pipeline_config(tmp_path / "khong-ton-tai.toml")


def test_corpus_dir_resolves_to_repo_corpus_from_backend_cwd(monkeypatch: pytest.MonkeyPatch) -> None:
    # `CORPUS_DIR=./corpus_v2` chạy từ cwd=backend/ phải trỏ về corpus ở gốc repo.
    monkeypatch.chdir(DEFAULT_CORPUS_DIR.parent / "backend")
    settings = Settings(corpus_dir=Path("./corpus_v2"))
    assert settings.resolved_corpus_dir() == DEFAULT_CORPUS_DIR.resolve()
    assert (settings.resolved_corpus_dir() / "MANIFEST.sha256").is_file()


def test_settings_read_env_and_do_not_expose_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://traffic_law:traffic_law@127.0.0.1:5433/traffic_law")
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-khong-duoc-lo")
    monkeypatch.setenv("ALLOWED_ORIGINS", "http://localhost:5173, http://127.0.0.1:5173 ,")
    settings = Settings()

    assert settings.database_url.endswith("/traffic_law")
    assert settings.openrouter_api_key.get_secret_value() == "sk-or-v1-khong-duoc-lo"
    assert "sk-or-v1-khong-duoc-lo" not in repr(settings)
    assert "sk-or-v1-khong-duoc-lo" not in str(settings)
    assert settings.allowed_origins_list == ["http://localhost:5173", "http://127.0.0.1:5173"]
    assert settings.resolved_pipeline_config().name == "pipeline.toml"


def test_mcp_quota_and_concurrency_defaults_match_contract() -> None:
    settings = Settings()

    assert settings.mcp_ip_hourly_quota == 60
    assert settings.mcp_account_daily_quota == 120
    assert 0 < settings.max_concurrent_mcp < settings.max_concurrent_chats
    assert settings.mcp_oauth_issuer == ""
    assert settings.mcp_oauth_allow_loopback_redirects is False


def test_mcp_oauth_settings_read_env_and_canonicalize_issuer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MCP_AUTH_MODE", "oauth")
    monkeypatch.setenv("COOKIE_SECURE", "true")
    monkeypatch.setenv("MCP_OAUTH_ISSUER", " HTTPS://MCP.Example.TEST:443/ ")
    monkeypatch.setenv("MCP_OAUTH_ALLOW_LOOPBACK_REDIRECTS", "true")
    settings = Settings(_env_file=None)
    assert settings.mcp_auth_mode == "oauth"
    assert settings.mcp_oauth_issuer == "https://mcp.example.test"
    assert settings.mcp_oauth_allow_loopback_redirects is True
    assert Settings(_env_file=None, mcp_oauth_issuer="https://MCP.Example.test:8443/").mcp_oauth_issuer == (
        "https://mcp.example.test:8443"
    )


@pytest.mark.parametrize(
    "issuer",
    [
        "http://mcp.example.test",
        "https://mcp.example.test/oauth",
        "https://mcp.example.test?x=1",
        "https://mcp.example.test#frag",
        "https://user:pass@mcp.example.test",
        "https://mcp.example.test:abc",
        "https://mcp.example.test:70000",
        "https://mcp.example.test:",
        "https://mcp.example.test\\evil",
        "mcp.example.test",
    ],
)
def test_mcp_oauth_issuer_requires_canonical_https_origin(issuer: str) -> None:
    with pytest.raises(ValueError):
        Settings(_env_file=None, mcp_oauth_issuer=issuer)
