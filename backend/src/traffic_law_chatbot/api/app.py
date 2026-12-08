"""Factory `create_app()` cho uvicorn (`--factory traffic_law_chatbot.api:create_app`)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot import __version__
from traffic_law_chatbot.api.auth import router as auth_router
from traffic_law_chatbot.api.chat import router as chat_router
from traffic_law_chatbot.api.conversations import router as conversations_router
from traffic_law_chatbot.api.documents import router as documents_router
from traffic_law_chatbot.api.feedback import router as feedback_router
from traffic_law_chatbot.config import PipelineConfig, Settings, load_pipeline_config
from traffic_law_chatbot.db.accounts import AccountRepository
from traffic_law_chatbot.db.conversations import ConversationRepository
from traffic_law_chatbot.db.documents import DocumentRepository
from traffic_law_chatbot.db.pool import DEFAULT_MAX_SIZE, create_pool
from traffic_law_chatbot.db.sessions import SessionRepository
from traffic_law_chatbot.db.traces import TraceRepository
from traffic_law_chatbot.db.vector import PgVectorStore, VectorStore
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


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    pool: AsyncConnectionPool = app.state.db_pool
    await pool.open()

    created_http = app.state.http_client is None
    if created_http:
        app.state.http_client = httpx.AsyncClient()
    created_llm = app.state.llm_client is None
    created_decision = app.state.decision_client is None
    created_embedding = app.state.embedding_client is None
    try:
        settings = app.state.settings
        pipeline = app.state.pipeline
        if created_llm:
            app.state.llm_client = OpenRouterLLMClient(app.state.http_client, settings)
        if created_decision:
            app.state.decision_client = OpenRouterDecisionClient(
                app.state.http_client,
                settings,
                pipeline,
                app.state.llm_client,
            )
        if created_embedding:
            app.state.embedding_client = HttpEmbeddingClient(
                app.state.http_client,
                settings,
                pipeline.embedding.timeout_seconds,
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
        yield
    finally:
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
    app.state.embedding_client = embedding_client
    app.state.trace_repository = trace_repository
    app.state.doc_aliases = alias_map
    app.state.clock = resolved_clock
    app.state.password_hasher = password_hasher or PasswordHasher()
    app.state.rate_limiter = rate_limiter or RateLimiter(resolved_clock)
    app.state.account_repository = AccountRepository(pool)
    app.state.session_repository = SessionRepository(pool)
    app.state.conversation_repository = ConversationRepository(pool)

    app.include_router(documents_router, prefix="/api")
    app.include_router(chat_router, prefix="/api")
    app.include_router(auth_router, prefix="/api")
    app.include_router(conversations_router, prefix="/api")
    app.include_router(feedback_router, prefix="/api")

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
