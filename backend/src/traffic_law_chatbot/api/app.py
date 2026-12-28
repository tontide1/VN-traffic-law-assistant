"""Factory `create_app()` cho uvicorn (`--factory traffic_law_chatbot.api:create_app`)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager, suppress

import httpx
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from psycopg.errors import UndefinedTable
from psycopg_pool import AsyncConnectionPool
from starlette.routing import Route

from traffic_law_chatbot import __version__
from traffic_law_chatbot.api.admin_accounts import router as admin_accounts_router
from traffic_law_chatbot.api.admin_copilot import router as admin_copilot_router
from traffic_law_chatbot.api.admin_copilot_companion import router as admin_copilot_companion_router
from traffic_law_chatbot.api.admin_copilot_runs import router as admin_copilot_runs_router
from traffic_law_chatbot.api.admin_law_check import router as admin_law_check_router
from traffic_law_chatbot.api.admin_reads import router as admin_reads_router
from traffic_law_chatbot.api.admin_session import router as admin_session_router
from traffic_law_chatbot.api.admin_settings import router as admin_settings_router
from traffic_law_chatbot.api.admin_stats import router as admin_stats_router
from traffic_law_chatbot.api.auth import router as auth_router
from traffic_law_chatbot.api.chat import router as chat_router
from traffic_law_chatbot.api.conversations import router as conversations_router
from traffic_law_chatbot.api.documents import router as documents_router
from traffic_law_chatbot.api.feedback import router as feedback_router
from traffic_law_chatbot.api.mcp_transport import MCP_PATH, McpBoundary, McpRuntime
from traffic_law_chatbot.api.oauth import OAuthResponseHeadersMiddleware
from traffic_law_chatbot.api.oauth import router as oauth_router
from traffic_law_chatbot.api.oauth_connections import router as oauth_connections_router
from traffic_law_chatbot.api.oauth_preferences import router as oauth_preferences_router
from traffic_law_chatbot.api.turn_lease import PrincipalLimits
from traffic_law_chatbot.config import PipelineConfig, Settings, load_pipeline_config
from traffic_law_chatbot.copilot.agent_runner import build_agent_runner
from traffic_law_chatbot.copilot.engine_policy import COPILOT_MODEL, EnginePolicyConfig
from traffic_law_chatbot.copilot.law_checker import LAW_CHECK_POLL_INTERVAL_SECONDS, LawCheckerService
from traffic_law_chatbot.copilot.runtime import CopilotEngineRunner, CopilotRunManager
from traffic_law_chatbot.copilot.workflow_runner import build_workflow_runner
from traffic_law_chatbot.db.accounts import AccountRepository, normalize_email
from traffic_law_chatbot.db.admin_accounts import AdminAccountRepository
from traffic_law_chatbot.db.app_settings import resolve_effective_settings
from traffic_law_chatbot.db.budget import BUDGET_CLEANUP_INTERVAL_SECONDS, release_orphans
from traffic_law_chatbot.db.conversations import ConversationRepository
from traffic_law_chatbot.db.documents import DocumentRepository
from traffic_law_chatbot.db.mcp_calls import McpCallRepository
from traffic_law_chatbot.db.oauth_clients import OAuthClientRepository
from traffic_law_chatbot.db.oauth_consent import OAuthConsentRepository
from traffic_law_chatbot.db.oauth_grants import OAuthGrantRepository
from traffic_law_chatbot.db.oauth_tokens import OAuthTokenRepository
from traffic_law_chatbot.db.pool import DEFAULT_MAX_SIZE, create_pool
from traffic_law_chatbot.db.sessions import SessionRepository
from traffic_law_chatbot.db.traces import TraceRepository
from traffic_law_chatbot.db.vector import PgVectorStore, VectorStore
from traffic_law_chatbot.mcp.execution import McpAdmission, McpLimits, McpToolExecutor
from traffic_law_chatbot.pipeline.graph import drain_background_tasks, load_doc_aliases
from traffic_law_chatbot.pipeline.legal_address import AliasMap
from traffic_law_chatbot.providers.embedding import HttpEmbeddingClient
from traffic_law_chatbot.providers.openrouter import OpenRouterDecisionClient, OpenRouterLLMClient
from traffic_law_chatbot.providers.ports import DecisionClient, EmbeddingClient, LLMClient
from traffic_law_chatbot.retrieval.ports import DocumentSearch
from traffic_law_chatbot.retrieval.search import build_bm25_search
from traffic_law_chatbot.security.client_ip import warn_if_dev_settings_key
from traffic_law_chatbot.security.clock import Clock, SystemClock
from traffic_law_chatbot.security.passwords import PasswordHasher
from traffic_law_chatbot.security.rate_limit import RateLimiter

DB_PROBE_TIMEOUT_SECONDS = 2.0
OAUTH_GRANT_CLEANUP_INTERVAL_SECONDS = 3600
LOGGER = logging.getLogger(__name__)


async def _release_orphan_reservations(app: FastAPI) -> int:
    """Dọn đặt giữ mồ côi quá `2 * turn.deadline_seconds`; dùng đồng hồ ứng dụng."""
    state = app.state
    older_than_seconds = int(2 * state.pipeline.turn.deadline_seconds)
    released = await release_orphans(
        state.db_pool,
        now=state.clock.now(),
        older_than_seconds=older_than_seconds,
    )
    if released:
        LOGGER.info("đã dọn %s khoản đặt giữ ngân sách mồ côi", released)
    return released


async def _release_orphan_mcp_calls(app: FastAPI) -> int:
    """Dọn Lượt gọi MCP còn `running` quá `2 * mcp.call_deadline_seconds` theo đồng hồ app."""
    state = app.state
    older_than_seconds = max(1, int(2 * state.pipeline.mcp.call_deadline_seconds))
    released = await state.mcp_admission.cleanup_orphans(older_than_seconds=older_than_seconds)
    if released:
        LOGGER.info("đã dọn %s Lượt gọi MCP mồ côi", released)
    return released


async def _orphan_cleanup_loop(app: FastAPI) -> None:
    """Mỗi vòng bọc `try/except` + log để lỗi DB không làm chết task dọn dẹp."""
    loop = asyncio.get_running_loop()
    next_grant_cleanup = loop.time()
    next_law_check_poll = loop.time() + LAW_CHECK_POLL_INTERVAL_SECONDS
    while True:
        await asyncio.sleep(BUDGET_CLEANUP_INTERVAL_SECONDS)
        try:
            await _release_orphan_reservations(app)
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("dọn khoản đặt giữ ngân sách mồ côi thất bại")
        try:
            await _release_orphan_mcp_calls(app)
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("dọn Lượt gọi MCP mồ côi thất bại")
        if app.state.settings.mcp_auth_mode == "oauth" and loop.time() >= next_grant_cleanup:
            next_grant_cleanup = loop.time() + OAUTH_GRANT_CLEANUP_INTERVAL_SECONDS
            try:
                await app.state.oauth_grant_repository.cleanup_expired(app.state.clock.now())
            except Exception:
                LOGGER.exception("dọn grant OAuth hết hạn thất bại")
        if loop.time() >= next_law_check_poll:
            next_law_check_poll = loop.time() + LAW_CHECK_POLL_INTERVAL_SECONDS
            checker: LawCheckerService | None = getattr(app.state, "law_checker", None)
            if checker is not None:
                try:
                    await checker.run_scheduled_if_due()
                except UndefinedTable:
                    LOGGER.debug("bảng law_check_schedule chưa được migrate; bỏ qua kiểm tra lịch")
                except Exception:
                    LOGGER.exception("kiểm tra lịch rà soát văn bản 30 ngày thất bại")


async def _bootstrap_super_admin(app: FastAPI) -> bool:
    """Tạo super_admin đầu tiên từ env khi DB chưa có super_admin nào (P5-02).

    Tài khoản theo email đã tồn tại thì chỉ nâng role, không ghi đè mật khẩu.
    Không log email hay mật khẩu.
    """
    settings = app.state.settings
    email = normalize_email(settings.bootstrap_super_admin_email)
    password = settings.bootstrap_super_admin_password.get_secret_value()
    if not email or not password:
        return False
    repository = AdminAccountRepository(app.state.db_pool)
    if await repository.has_super_admin():
        return False
    password_hash = await app.state.password_hasher.hash_async(password)
    return await repository.bootstrap_super_admin(email=email, password_hash=password_hash)


@asynccontextmanager
async def _mcp_lifespan(app: FastAPI) -> AsyncIterator[None]:
    runtime: McpRuntime | None = app.state.mcp_runtime
    if runtime is None:
        yield
        return
    async with runtime.lifespan():
        yield


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    pool: AsyncConnectionPool = app.state.db_pool
    await pool.open()
    try:
        await _bootstrap_super_admin(app)
    except Exception:
        LOGGER.exception("tạo super_admin lúc khởi động thất bại")
    try:
        reconciled = await app.state.copilot_run_manager.reconcile_startup()
    except UndefinedTable:
        LOGGER.debug("bảng Copilot chưa được migrate; bỏ qua đối soát khởi động")
    except Exception:
        LOGGER.exception("đối soát run Copilot lúc khởi động thất bại")
    else:
        if reconciled:
            LOGGER.info("đã chuyển %s run Copilot còn running sang paused_restart", reconciled)

    created_http = app.state.http_client is None
    if created_http:
        app.state.http_client = httpx.AsyncClient()
    created_llm = app.state.llm_client is None
    created_decision = app.state.decision_client is None
    created_embedding = app.state.embedding_client is None
    try:
        settings = app.state.settings
        pipeline = app.state.pipeline
        # Khoá lưu trong DB thắng env khi dựng client; `app.state.settings` giữ nguyên
        # bản gốc để `env_fallback` ở GET settings phản ánh đúng môi trường.
        effective_settings = settings
        if created_llm or created_decision:
            try:
                effective_settings = await resolve_effective_settings(pool, settings)
            except Exception:
                LOGGER.exception("phân giải khoá OpenRouter từ DB thất bại; sẽ dùng khoá môi trường")
        app.state.owns_llm_client = created_llm
        app.state.owns_decision_client = created_decision
        if created_llm:
            app.state.llm_client = OpenRouterLLMClient(app.state.http_client, effective_settings)
        if created_decision:
            app.state.decision_client = OpenRouterDecisionClient(
                app.state.http_client,
                effective_settings,
                pipeline,
                app.state.llm_client,
            )
        if created_embedding:
            app.state.embedding_client = HttpEmbeddingClient(
                app.state.http_client,
                settings,
                pipeline.embedding.timeout_seconds,
            )
        if not app.state.copilot_runners_explicit:
            # Runner mặc định dùng chung HTTP client của lifespan nhưng tự phân giải khoá DB
            # theo từng run, nên xoay khoá OpenRouter có hiệu lực ngay mà không cần dựng lại.
            app.state.copilot_run_manager.set_runners(
                {
                    "workflow": build_workflow_runner(
                        pool=pool,
                        settings=settings,
                        pipeline_config=pipeline,
                        clock=app.state.clock,
                        http_client=app.state.http_client,
                    ),
                    "agent": build_agent_runner(
                        pool=pool,
                        settings=settings,
                        pipeline_config=pipeline,
                        clock=app.state.clock,
                        http_client=app.state.http_client,
                    ),
                }
            )
        if getattr(app.state, "law_checker", None) is None:
            app.state.law_checker = LawCheckerService(
                pool=pool,
                settings=settings,
                pipeline=pipeline,
                clock=app.state.clock,
                http_client=app.state.http_client,
            )
        if app.state.document_search is None:
            # Kiểm `corpus_meta` và dựng chỉ mục BM25 trước khi nhận request đầu tiên.
            app.state.document_search = await build_bm25_search(
                pool,
                corpus_dir=settings.resolved_corpus_dir(),
                config=pipeline.bm25,
            )
        if app.state.vector_store is None:
            app.state.vector_store = PgVectorStore(pool)
        if app.state.doc_aliases is None:
            app.state.doc_aliases = await load_doc_aliases(pool)
        if app.state.trace_repository is None:
            app.state.trace_repository = TraceRepository(pool)
        try:
            await _release_orphan_reservations(app)
        except Exception:
            LOGGER.exception("dọn khoản đặt giữ ngân sách mồ côi lúc khởi động thất bại")
        try:
            await _release_orphan_mcp_calls(app)
        except Exception:
            LOGGER.exception("dọn Lượt gọi MCP mồ côi lúc khởi động thất bại")
        app.state.orphan_cleanup_task = asyncio.create_task(
            _orphan_cleanup_loop(app),
            name="budget-orphan-cleanup",
        )
        # MCP dừng sạch trước khi dọn trace nền và đóng pool DB.
        async with _mcp_lifespan(app):
            yield
    finally:
        try:
            await app.state.copilot_run_manager.shutdown()
        except Exception:
            LOGGER.exception("dừng task Copilot lúc shutdown thất bại")
        cleanup_task = app.state.orphan_cleanup_task
        app.state.orphan_cleanup_task = None
        if cleanup_task is not None:
            cleanup_task.cancel()
            with suppress(asyncio.CancelledError):
                # Chờ task dọn dẹp dừng hẳn trước khi trả kết nối về pool/đóng pool.
                await cleanup_task
        # Trace nền phải ghi xong trước khi trả kết nối về/đóng pool.
        await drain_background_tasks()
        app.state.rate_limiter.clear()
        if created_llm:
            app.state.llm_client = None
        if created_decision:
            app.state.decision_client = None
        if created_embedding:
            app.state.embedding_client = None
        if created_http and app.state.http_client is not None:
            await app.state.http_client.aclose()
            app.state.http_client = None
        # Pool do test tiêm vào thuộc sở hữu của fixture, đóng ở đây sẽ không mở lại được.
        if app.state.owns_pool:
            await pool.close()


def create_app(
    *,
    settings: Settings | None = None,
    pipeline: PipelineConfig | None = None,
    db_pool: AsyncConnectionPool | None = None,
    document_repository: DocumentRepository | None = None,
    document_search: DocumentSearch | None = None,
    vector_store: VectorStore | None = None,
    decision_client: DecisionClient | None = None,
    llm_client: LLMClient | None = None,
    embedding_client: EmbeddingClient | None = None,
    trace_repository: TraceRepository | None = None,
    alias_map: AliasMap | None = None,
    http_client: httpx.AsyncClient | None = None,
    password_hasher: PasswordHasher | None = None,
    rate_limiter: RateLimiter | None = None,
    clock: Clock | None = None,
    copilot_runners: Mapping[str, CopilotEngineRunner] | None = None,
) -> FastAPI:
    """Dựng ứng dụng với mọi phụ thuộc ngoài có thể thay bằng bản Fake khi test (ADR-0009)."""
    resolved_settings = settings or Settings()
    resolved_pipeline = pipeline or load_pipeline_config(resolved_settings.resolved_pipeline_config())
    resolved_clock = clock or SystemClock()
    warn_if_dev_settings_key(resolved_settings)
    owns_pool = db_pool is None
    pool = db_pool or create_pool(
        resolved_settings.database_url,
        max_size=max(DEFAULT_MAX_SIZE, resolved_settings.max_concurrent_chats),
    )

    app = FastAPI(
        title="Trợ lý pháp luật giao thông đường bộ",
        version=__version__,
        lifespan=_lifespan,
    )
    app.add_middleware(OAuthResponseHeadersMiddleware)

    @app.exception_handler(RequestValidationError)
    async def _validation_error_handler(_request: Request, exc: RequestValidationError) -> JSONResponse:
        # Không phản chiếu `input` (có thể là mật khẩu/khoá) trong lỗi 422.
        sanitized = [{key: value for key, value in error.items() if key != "input"} for error in exc.errors()]
        return JSONResponse(status_code=422, content={"detail": jsonable_encoder(sanitized)})
    app.state.settings = resolved_settings
    app.state.pipeline = resolved_pipeline
    app.state.db_pool = pool
    app.state.owns_pool = owns_pool
    app.state.document_repository = document_repository or DocumentRepository(pool)
    # `None` = dựng từ PostgreSQL trong lifespan; test có thể tiêm bản Fake.
    app.state.document_search = document_search
    app.state.vector_store = vector_store
    app.state.http_client = http_client
    app.state.decision_client = decision_client
    app.state.llm_client = llm_client
    # PUT khoá OpenRouter chỉ dựng lại client khi app tự tạo chúng (xem admin_settings).
    app.state.owns_llm_client = llm_client is None
    app.state.owns_decision_client = decision_client is None
    app.state.embedding_client = embedding_client
    app.state.trace_repository = trace_repository
    app.state.doc_aliases = alias_map
    app.state.clock = resolved_clock
    app.state.password_hasher = password_hasher or PasswordHasher()
    app.state.rate_limiter = rate_limiter or RateLimiter(resolved_clock)
    app.state.account_repository = AccountRepository(pool)
    app.state.session_repository = SessionRepository(pool)
    app.state.conversation_repository = ConversationRepository(pool)
    # Trần đồng thời toàn cục và slot/lock theo principal nằm trong RAM (ADR-0009: 1 process).
    app.state.chat_semaphore = asyncio.Semaphore(resolved_settings.max_concurrent_chats)
    app.state.chat_principal_limits = PrincipalLimits()
    app.state.orphan_cleanup_task = None
    app.state.mcp_call_repository = McpCallRepository(pool)
    app.state.oauth_client_repository = OAuthClientRepository(pool)
    app.state.oauth_consent_repository = OAuthConsentRepository(pool)
    app.state.oauth_token_repository = OAuthTokenRepository(pool)
    app.state.oauth_grant_repository = OAuthGrantRepository(pool)
    app.state.mcp_limits = McpLimits(max_global=resolved_settings.max_concurrent_mcp)
    app.state.mcp_admission = McpAdmission(
        settings=resolved_settings,
        pipeline=resolved_pipeline,
        call_repository=app.state.mcp_call_repository,
        limits=app.state.mcp_limits,
        clock=resolved_clock,
    )
    app.state.mcp_executor = McpToolExecutor(
        settings=resolved_settings,
        pipeline=resolved_pipeline,
        admission=app.state.mcp_admission,
    )
    app.state.copilot_runners_explicit = copilot_runners is not None
    app.state.copilot_run_manager = CopilotRunManager(
        pool=pool,
        clock=resolved_clock,
        runners=copilot_runners,
        engine_policy_config=EnginePolicyConfig(
            report_path=resolved_pipeline.copilot.acceptance_report_path,
            approved_case_set_id=resolved_pipeline.copilot.approved_case_set_id,
            approved_config_id=resolved_pipeline.copilot.approved_config_id,
            model=resolved_settings.copilot_model or COPILOT_MODEL,
        ),
        budget_limit_usd=resolved_settings.copilot_monthly_budget_usd,
        timezone_name=resolved_settings.app_timezone,
    )
    app.state.mcp_runtime = (
        McpRuntime(resolved_settings, executor=app.state.mcp_executor)
        if resolved_settings.mcp_auth_mode != "disabled"
        else None
    )
    if app.state.mcp_runtime is not None:
        app.router.routes.append(
            Route(
                MCP_PATH,
                endpoint=McpBoundary(
                    app.state.mcp_runtime,
                    settings=resolved_settings,
                    oauth_tokens=app.state.oauth_token_repository,
                    clock=resolved_clock,
                ),
                include_in_schema=False,
            )
        )
    if resolved_settings.mcp_auth_mode == "oauth":
        app.include_router(oauth_router)
        app.include_router(oauth_connections_router)
        app.include_router(oauth_preferences_router)

    app.include_router(documents_router, prefix="/api")
    app.include_router(chat_router, prefix="/api")
    app.include_router(auth_router, prefix="/api")
    app.include_router(conversations_router, prefix="/api")
    app.include_router(feedback_router, prefix="/api")
    # Năm router admin tự mang prefix `/api/admin`; không truyền prefix lần nữa.
    app.include_router(admin_session_router)
    app.include_router(admin_accounts_router)
    app.include_router(admin_reads_router)
    app.include_router(admin_settings_router)
    app.include_router(admin_stats_router)
    app.include_router(admin_copilot_router)
    app.include_router(admin_copilot_companion_router)
    app.include_router(admin_copilot_runs_router)
    app.include_router(admin_law_check_router)

    @app.get("/healthz", tags=["health"], responses={503: {"description": "database_khong_kha_dung"}})
    async def healthz(request: Request) -> JSONResponse:
        try:
            async with request.app.state.db_pool.connection(timeout=DB_PROBE_TIMEOUT_SECONDS) as conn:
                await conn.execute("SELECT 1")
        except Exception:
            # Health check là ranh giới: nuốt lỗi kết nối để trả 503 thay vì 500 kèm DSN.
            return JSONResponse(status_code=503, content={"detail": "database_khong_kha_dung"})
        return JSONResponse(content={"status": "ok", "database": "ok"})

    return app
