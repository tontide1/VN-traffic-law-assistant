"""Cấu hình backend: biến môi trường (bí mật/hạ tầng/quota) và TOML tham số hành vi.

Hằng số hợp đồng nằm trong code và không đọc từ TOML; TOML vượt trần phải làm ứng dụng
từ chối khởi động (ADR-0009).
"""

from __future__ import annotations

import math
import tomllib
from decimal import Decimal
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/src/traffic_law_chatbot/config.py -> backend/
BACKEND_DIR = Path(__file__).resolve().parents[2]
DEFAULT_PIPELINE_CONFIG = BACKEND_DIR / "config" / "pipeline.toml"
# Gốc repo; `CORPUS_DIR=./corpus_v2` phải phân giải được cả khi cwd là `backend/`.
DEFAULT_CORPUS_DIR = BACKEND_DIR.parent / "corpus_v2"
DEFAULT_COPILOT_EVIDENCE_DIR = BACKEND_DIR.parent / ".dev-stack" / "copilot-evidence"

# Hằng số hợp đồng (ADR-0009): đổi phải có ADR mới.
MAX_EVIDENCE_COUNT = 10
MAX_PINNED_ARTICLE_CHUNKS = 4
MAX_QUESTION_CHARS = 500
MAX_REGENERATIONS = 1
HISTORY_TURNS = 6
MAX_SUBQUERIES = 3
ADMIN_SESSION_TTL_HOURS = 8
USER_SESSION_TTL_DAYS = 30
MCP_AUTH_MODES = frozenset({"disabled", "none", "static_token", "oauth"})
MIN_MCP_STATIC_TOKEN_CHARS = 32
MIN_MCP_STATIC_TOKEN_DISTINCT_CHARS = 8
# Hằng số hợp đồng Admin AI Copilot (ADR-0015).
COPILOT_MODEL_DEFAULT = "deepseek/deepseek-v4.1-flash-1214"
COPILOT_MONTHLY_BUDGET_LIMIT_USD = Decimal("2.00")
COPILOT_MONTHLY_WARNING_USD = Decimal("1.60")
COPILOT_MAX_TOKENS_AGENT = 2000
COPILOT_MAX_TOKENS_WORKFLOW = 2500
COPILOT_MAX_TOKENS_COMPANION = 800
COPILOT_MAX_STEPS = 8
COPILOT_MAX_TOOL_CALLS_PER_TURN = 3
COPILOT_MAX_TOTAL_TOOL_CALLS = 12
COPILOT_RUN_DEADLINE_SECONDS = 120


def normalize_oauth_issuer(value: str) -> str:
    """Chuẩn hoá `MCP_OAUTH_ISSUER` về origin HTTPS: không path/query/fragment/userinfo."""
    raw = value.strip()
    if not raw:
        raise ValueError("MCP_OAUTH_ISSUER không được để trống")
    if any(char.isspace() for char in raw) or any(char in raw for char in "?#\\"):
        raise ValueError("MCP_OAUTH_ISSUER phải là origin HTTPS chuẩn, không chứa query/fragment/khoảng trắng")
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError as exc:
        raise ValueError("MCP_OAUTH_ISSUER không phải URL hợp lệ") from exc
    if parts.scheme.lower() != "https":
        raise ValueError("MCP_OAUTH_ISSUER phải dùng scheme https")
    if parts.username is not None or parts.password is not None:
        raise ValueError("MCP_OAUTH_ISSUER không được chứa userinfo")
    if parts.path not in ("", "/"):
        raise ValueError("MCP_OAUTH_ISSUER phải là origin HTTPS, không chứa đường dẫn")
    hostname = (parts.hostname or "").lower()
    if not hostname or hostname.startswith(".") or hostname.endswith(".") or ".." in hostname:
        raise ValueError("MCP_OAUTH_ISSUER thiếu hoặc sai host")
    host_part = f"[{hostname}]" if ":" in hostname else hostname
    if port is not None and not 0 < port <= 65535:
        raise ValueError("MCP_OAUTH_ISSUER có cổng không hợp lệ")
    netloc = host_part if port in (None, 443) else f"{host_part}:{port}"
    if parts.netloc.endswith(":"):
        raise ValueError("MCP_OAUTH_ISSUER có cổng không hợp lệ")
    return f"https://{netloc}"

ReasoningEffort = Literal["none", "minimal", "low", "medium", "high"]


class PipelineContractError(ValueError):
    """TOML vi phạm hằng số hợp đồng hoặc sai lược đồ."""


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class RetrievalConfig(_Section):
    rrf_k: int = Field(default=60, ge=1, le=200)
    candidates: int = Field(default=20, ge=1, le=100)
    evidence_count: int = Field(default=10, ge=1)


class Bm25Config(_Section):
    k1: float = Field(default=1.5, gt=0, le=5)
    b: float = Field(default=0.75, ge=0, le=1)
    w_bi: float = Field(default=0.5, ge=0, le=3)
    w_header: float = Field(default=1.0, ge=0, le=3)
    unaccent_penalty: float = Field(default=0.85, gt=0, le=1)
    unaccent_oov_ratio: float = Field(default=0.30, gt=0, le=1)
    ambiguous_expansion_weight: float = Field(default=0.5, gt=0, le=1)


class EmbeddingConfig(_Section):
    timeout_seconds: float = Field(default=5.0, gt=0, le=30)


class RerankConfig(_Section):
    batch_size: int = Field(default=20, ge=1, le=50)
    circuit_breaker_seconds: float = Field(default=45.0, ge=5, le=300)
    timeout_seconds: float = Field(default=3.0, gt=0, le=120)


class GateConfig(_Section):
    fallback_timeout_seconds: float = Field(default=3.0, gt=0, le=30)


class AnalyzerConfig(_Section):
    timeout_seconds: float = Field(default=3.5, gt=0, le=30)


class RewriterConfig(_Section):
    timeout_seconds: float = Field(default=2.0, gt=0, le=30)
    max_tokens: int = Field(default=400, ge=1, le=4000)


class GeneratorConfig(_Section):
    reasoning_effort: ReasoningEffort = "none"
    timeout_seconds: float = Field(default=20.0, gt=0, le=180)
    max_regenerations: int = Field(default=MAX_REGENERATIONS, ge=0)


class TurnConfig(_Section):
    deadline_seconds: float = Field(default=45.0, gt=0, le=120)
    history_turns: int = Field(default=HISTORY_TURNS, gt=0)
    history_turn_max_chars: int = Field(default=2000, gt=0)
    history_max_chars: int = Field(default=6000, gt=0)
    question_payload_max_chars: int = Field(default=2000, gt=0)


class BudgetConfig(_Section):
    turn_cost_reserve_usd: float = Field(default=0.005, gt=0, le=1)
    mcp_rerank_reserve_usd: float = Field(default=0.005, gt=0, le=1)


class McpConfig(_Section):
    allow_rerank: bool = False
    default_rerank: bool = False
    call_deadline_seconds: float = Field(default=15.0, gt=0, le=60)
    slot_timeout_seconds: float = Field(default=0.5, gt=0, le=10)
    db_timeout_seconds: float = Field(default=2.0, gt=0, le=30)


class CopilotConfig(_Section):
    max_payload_utf8_bytes: int = Field(default=32_768, ge=1024, le=2_000_000)
    template_overhead_tokens: int = Field(default=1024, ge=0, le=16_384)
    max_tokens_agent: int = Field(default=COPILOT_MAX_TOKENS_AGENT, ge=1, le=COPILOT_MAX_TOKENS_AGENT)
    max_tokens_workflow: int = Field(default=COPILOT_MAX_TOKENS_WORKFLOW, ge=1, le=COPILOT_MAX_TOKENS_WORKFLOW)
    max_tokens_companion: int = Field(default=COPILOT_MAX_TOKENS_COMPANION, ge=1, le=COPILOT_MAX_TOKENS_COMPANION)
    max_steps: int = Field(default=COPILOT_MAX_STEPS, ge=1, le=COPILOT_MAX_STEPS)
    max_tool_calls_per_turn: int = Field(
        default=COPILOT_MAX_TOOL_CALLS_PER_TURN, ge=1, le=COPILOT_MAX_TOOL_CALLS_PER_TURN
    )
    max_total_tool_calls_per_run: int = Field(
        default=COPILOT_MAX_TOTAL_TOOL_CALLS, ge=1, le=COPILOT_MAX_TOTAL_TOOL_CALLS
    )
    run_deadline_seconds: float = Field(default=COPILOT_RUN_DEADLINE_SECONDS, gt=0, le=COPILOT_RUN_DEADLINE_SECONDS)
    provider_max_price_prompt: float = Field(default=0.08, gt=0, le=1000)
    provider_max_price_completion: float = Field(default=0.40, gt=0, le=1000)
    allow_fallbacks: bool = True
    acceptance_report_path: str = ""
    approved_case_set_id: str = ""
    approved_config_id: str = ""


class PipelineConfig(_Section):
    retrieval: RetrievalConfig = RetrievalConfig()
    bm25: Bm25Config = Bm25Config()
    embedding: EmbeddingConfig = EmbeddingConfig()
    rerank: RerankConfig = RerankConfig()
    gate: GateConfig = GateConfig()
    analyzer: AnalyzerConfig = AnalyzerConfig()
    rewriter: RewriterConfig = RewriterConfig()
    generator: GeneratorConfig = GeneratorConfig()
    turn: TurnConfig = TurnConfig()
    budget: BudgetConfig = BudgetConfig()
    mcp: McpConfig = McpConfig()
    copilot: CopilotConfig = CopilotConfig()


def validate_pipeline_contract(config: PipelineConfig) -> None:
    """Chặn TOML vượt hằng số hợp đồng; gọi ngay sau khi nạp."""
    if config.retrieval.evidence_count > MAX_EVIDENCE_COUNT:
        raise PipelineContractError(
            f"retrieval.evidence_count={config.retrieval.evidence_count} vượt trần hợp đồng {MAX_EVIDENCE_COUNT}"
        )
    if config.retrieval.candidates < config.retrieval.evidence_count:
        raise PipelineContractError("retrieval.candidates phải >= retrieval.evidence_count")
    if config.generator.max_regenerations > MAX_REGENERATIONS:
        raise PipelineContractError(
            f"generator.max_regenerations={config.generator.max_regenerations} vượt trần hợp đồng {MAX_REGENERATIONS}"
        )
    if config.gate.fallback_timeout_seconds > config.analyzer.timeout_seconds:
        raise PipelineContractError("gate.fallback_timeout_seconds phải <= analyzer.timeout_seconds")
    step_budget = (
        config.analyzer.timeout_seconds
        + config.embedding.timeout_seconds
        + config.rerank.timeout_seconds
        + config.generator.timeout_seconds
    )
    if step_budget > config.turn.deadline_seconds:
        raise PipelineContractError(
            f"tổng timeout analyzer+embedding+rerank+generator={step_budget} vượt turn.deadline_seconds="
            f"{config.turn.deadline_seconds}"
        )
    for field_name in (
        "history_turns",
        "history_turn_max_chars",
        "history_max_chars",
        "question_payload_max_chars",
    ):
        if getattr(config.turn, field_name) <= 0:
            raise PipelineContractError(f"turn.{field_name} phải > 0")
    if config.turn.history_max_chars < config.turn.history_turn_max_chars:
        raise PipelineContractError("turn.history_max_chars phải >= turn.history_turn_max_chars")
    if config.mcp.slot_timeout_seconds > config.mcp.call_deadline_seconds:
        raise PipelineContractError("mcp.slot_timeout_seconds phải <= mcp.call_deadline_seconds")
    if config.mcp.db_timeout_seconds > config.mcp.call_deadline_seconds:
        raise PipelineContractError("mcp.db_timeout_seconds phải <= mcp.call_deadline_seconds")
    if config.copilot.max_total_tool_calls_per_run < config.copilot.max_tool_calls_per_turn:
        raise PipelineContractError("copilot.max_total_tool_calls_per_run phải >= copilot.max_tool_calls_per_turn")
    for field_name in ("provider_max_price_prompt", "provider_max_price_completion"):
        value = getattr(config.copilot, field_name)
        if not math.isfinite(value) or value <= 0:
            raise PipelineContractError(f"copilot.{field_name} phải là số hữu hạn > 0")


def load_pipeline_config(path: Path | str | None = None) -> PipelineConfig:
    """Nạp và kiểm TOML; lỗi cấu hình phải nổi lên lúc khởi động, không nuốt."""
    config_path = Path(path) if path else DEFAULT_PIPELINE_CONFIG
    try:
        with config_path.open("rb") as handle:
            raw = tomllib.load(handle)
    except FileNotFoundError as exc:
        raise PipelineContractError(f"không tìm thấy pipeline config: {config_path}") from exc
    try:
        config = PipelineConfig.model_validate(raw)
    except ValueError as exc:
        raise PipelineContractError(f"pipeline config không hợp lệ ({config_path}): {exc}") from exc
    validate_pipeline_contract(config)
    return config


class Settings(BaseSettings):
    """Biến môi trường khớp `.env.example`; bí mật dùng SecretStr để không lộ khi in/log."""

    model_config = SettingsConfigDict(
        env_file=("../.env", ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    database_url: str = "postgresql://traffic_law:traffic_law@127.0.0.1:5433/traffic_law"
    test_database_url: str = ""
    corpus_dir: Path = Path("./corpus_v2")
    pipeline_config: str = ""

    embedding_base_url: str = "http://127.0.0.1:8002"
    embedding_model: str = "AITeamVN/Vietnamese_Embedding"
    embedding_model_dir: str = ""
    onnx_intra_op_threads: int = 4
    onnx_inter_op_threads: int = 1

    openrouter_api_key: SecretStr = SecretStr("")
    openrouter_base_url: str = "https://openrouter.ai/api"
    jev_model: str = "typesafe/jev-1.14"
    jev_enabled: bool = True
    rewriter_model: str = "deepseek/deepseek-v4.1-flash"
    generator_model: str = "deepseek/deepseek-v4.1-flash"

    # Cờ stack đánh giá (ADR-0010): mặc định tắt, production không ghi thêm dữ liệu vào trace.
    eval_trace_ranking: bool = False
    eval_judge_model: str = ""

    settings_key: SecretStr = SecretStr("")
    cookie_secure: bool = False
    allowed_origins: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:58081,http://127.0.0.1:58081"
    trusted_proxy_ips: str = "127.0.0.1"
    bootstrap_super_admin_email: str = ""
    bootstrap_super_admin_password: SecretStr = SecretStr("")

    mcp_auth_mode: str = "disabled"
    mcp_static_token: SecretStr = SecretStr("")
    mcp_oauth_issuer: str = ""
    mcp_oauth_allow_loopback_redirects: bool = False
    mcp_allowed_hosts: str = ""
    mcp_ip_hourly_quota: int = Field(default=60, ge=1, le=10_000)
    mcp_account_daily_quota: int = Field(default=120, ge=1, le=100_000)
    max_concurrent_mcp: int = Field(default=10, ge=1, le=1_000)

    copilot_model: str = COPILOT_MODEL_DEFAULT
    copilot_monthly_budget_usd: float = Field(default=2.00, gt=0, le=2.00)
    copilot_evidence_dir: Path = DEFAULT_COPILOT_EVIDENCE_DIR
    copilot_state_dir: Path | None = None
    copilot_ops_lock: Path | None = None
    copilot_gc_log: Path | None = None
    tavily_api_key: SecretStr = SecretStr("")
    exa_api_key: SecretStr = SecretStr("")

    app_timezone: str = "Asia/Ho_Chi_Minh"
    daily_budget_usd: float = 5.00
    mcp_daily_budget_usd: float = Field(default=1.00, gt=0, le=10_000)
    guest_hourly_quota: int = 15
    user_daily_quota: int = 100
    max_concurrent_chats: int = 20

    @field_validator("mcp_auth_mode", mode="before")
    @classmethod
    def _normalize_mcp_auth_mode(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip().lower()
        return value

    @field_validator("mcp_oauth_issuer", mode="after")
    @classmethod
    def _normalize_mcp_oauth_issuer(cls, value: str) -> str:
        if not value.strip():
            return ""
        return normalize_oauth_issuer(value)

    @model_validator(mode="after")
    def _validate_mcp_auth(self) -> Settings:
        mode = self.mcp_auth_mode
        if mode == "oauth_or_static":
            raise ValueError("MCP_AUTH_MODE=oauth_or_static bị từ chối: không pha đường xác thực tĩnh với OAuth")
        if mode not in MCP_AUTH_MODES:
            raise ValueError(f"MCP_AUTH_MODE không hợp lệ: {mode!r}")
        if mode == "oauth":
            if not self.cookie_secure:
                raise ValueError("MCP_AUTH_MODE=oauth yêu cầu COOKIE_SECURE=true để phiên luôn được gửi qua HTTPS")
            if not self.mcp_oauth_issuer:
                raise ValueError("MCP_AUTH_MODE=oauth yêu cầu MCP_OAUTH_ISSUER là origin HTTPS chuẩn")
            if self.mcp_static_token.get_secret_value():
                raise ValueError("MCP_AUTH_MODE=oauth không được pha với MCP_STATIC_TOKEN")
        elif mode != "disabled" and self.cookie_secure:
            raise ValueError(
                f"MCP_AUTH_MODE={mode} không được phép khi COOKIE_SECURE=true (production chỉ bật oauth)"
            )
        if mode == "static_token":
            token = self.mcp_static_token.get_secret_value()
            if len(token) < MIN_MCP_STATIC_TOKEN_CHARS:
                raise ValueError(
                    f"MCP_STATIC_TOKEN quá yếu: cần ít nhất {MIN_MCP_STATIC_TOKEN_CHARS} ký tự ngẫu nhiên"
                )
            if any(char.isspace() for char in token) or len(set(token)) < MIN_MCP_STATIC_TOKEN_DISTINCT_CHARS:
                raise ValueError("MCP_STATIC_TOKEN quá yếu: cần token ngẫu nhiên đủ đa dạng, không chứa khoảng trắng")
        return self

    @property
    def allowed_origins_list(self) -> list[str]:
        return [item.strip() for item in self.allowed_origins.split(",") if item.strip()]

    @property
    def trusted_proxy_ips_list(self) -> list[str]:
        return [item.strip() for item in self.trusted_proxy_ips.split(",") if item.strip()]

    @property
    def mcp_allowed_hosts_list(self) -> list[str]:
        return [item.strip() for item in self.mcp_allowed_hosts.split(",") if item.strip()]

    def resolved_pipeline_config(self) -> Path:
        return Path(self.pipeline_config) if self.pipeline_config else DEFAULT_PIPELINE_CONFIG

    def resolved_copilot_evidence_dir(self) -> Path:
        return BACKEND_DIR.parent / self.copilot_evidence_dir.expanduser()

    def resolved_corpus_dir(self) -> Path:
        """Phân giải `corpus_dir` tương đối: ưu tiên gốc repo, rồi cwd, cuối cùng là mặc định."""
        if self.corpus_dir.is_absolute():
            return self.corpus_dir
        from_repo_root = DEFAULT_CORPUS_DIR.parent / self.corpus_dir
        if from_repo_root.is_dir():
            return from_repo_root.resolve()
        from_cwd = self.corpus_dir.resolve()
        if from_cwd.is_dir():
            return from_cwd
        return DEFAULT_CORPUS_DIR
