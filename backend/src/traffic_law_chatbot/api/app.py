"""Factory `create_app()` cho uvicorn (`--factory traffic_law_chatbot.api:create_app`)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from psycopg_pool import AsyncConnectionPool

from traffic_law_chatbot import __version__
from traffic_law_chatbot.api.documents import router as documents_router
from traffic_law_chatbot.config import PipelineConfig, Settings, load_pipeline_config
from traffic_law_chatbot.db.documents import DocumentRepository, SqlDocumentSearch
from traffic_law_chatbot.db.pool import create_pool
from traffic_law_chatbot.providers.ports import DecisionClient, EmbeddingClient, LLMClient
from traffic_law_chatbot.retrieval.ports import DocumentSearch

DB_PROBE_TIMEOUT_SECONDS = 2.0


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    pool: AsyncConnectionPool = app.state.db_pool
    await pool.open()
    try:
        yield
    finally:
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
    decision_client: DecisionClient | None = None,
    llm_client: LLMClient | None = None,
    embedding_client: EmbeddingClient | None = None,
) -> FastAPI:
    """Dựng ứng dụng với mọi phụ thuộc ngoài có thể thay bằng bản Fake khi test (ADR-0009)."""
    resolved_settings = settings or Settings()
    resolved_pipeline = pipeline or load_pipeline_config(resolved_settings.resolved_pipeline_config())
    owns_pool = db_pool is None
    pool = db_pool or create_pool(resolved_settings.database_url)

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
    app.state.document_search = document_search or SqlDocumentSearch(pool)
    app.state.decision_client = decision_client
    app.state.llm_client = llm_client
    app.state.embedding_client = embedding_client

    app.include_router(documents_router, prefix="/api")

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
