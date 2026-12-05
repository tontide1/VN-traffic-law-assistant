"""Dịch vụ HTTP chuẩn OpenAI `/v1/embeddings` + readiness `/healthz` (ADR-0001)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Literal

import anyio.to_thread
import numpy as np
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from .config import Settings
from .encoder import Encoder, OnnxEncoder
from .model_store import MODEL_REVISION, load_model_files

MAX_INPUTS = 32


class EmbeddingRequest(BaseModel):
    model: str | None = None
    input: str | list[str]
    # Chỉ hỗ trợ float; base64 (tuỳ chọn của OpenAI) chưa dùng tới nên bị từ chối 422.
    encoding_format: Literal["float"] = "float"
    user: str | None = None


class EmbeddingData(BaseModel):
    object: Literal["embedding"] = "embedding"
    index: int
    embedding: list[float]


class EmbeddingUsage(BaseModel):
    prompt_tokens: int
    total_tokens: int


class EmbeddingResponse(BaseModel):
    object: Literal["list"] = "list"
    data: list[EmbeddingData]
    model: str
    usage: EmbeddingUsage


def create_app(settings: Settings | None = None, encoder: Encoder | None = None) -> FastAPI:
    """Factory cho `uvicorn embedding_service.api:create_app --factory`.

    `encoder` được tiêm khi test; mặc định nạp model thật (kiểm SHA-256) trong `lifespan`.
    """
    configured = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        active = encoder
        if active is None:
            # Nạp + kiểm SHA-256 + warmup ngoài event loop; lỗi model thì app không mở cổng.
            active = await anyio.to_thread.run_sync(OnnxEncoder.from_files, load_model_files(configured), configured)
        await anyio.to_thread.run_sync(active.warmup)
        app.state.encoder = active
        app.state.ready = True
        try:
            yield
        finally:
            app.state.ready = False
            app.state.encoder = None

    app = FastAPI(title="embedding-service", version="0.1.0", lifespan=lifespan)
    app.state.ready = False
    app.state.encoder = None

    @app.get("/healthz")
    async def healthz() -> JSONResponse:
        active: Encoder | None = getattr(app.state, "encoder", None)
        ready = bool(getattr(app.state, "ready", False)) and active is not None
        payload = {
            "status": "ok" if ready else "chua_san_sang",
            "ready": ready,
            "model": configured.embedding_model,
            "revision": MODEL_REVISION,
            "dim": int(active.dim) if active is not None else 0,
        }
        return JSONResponse(status_code=200 if ready else 503, content=payload)

    @app.post("/v1/embeddings", response_model=EmbeddingResponse)
    async def embeddings(payload: EmbeddingRequest, request: Request) -> EmbeddingResponse:
        texts = [payload.input] if isinstance(payload.input, str) else list(payload.input)
        if not texts or any(not text.strip() for text in texts):
            raise HTTPException(status_code=422, detail="`input` phải có ít nhất một chuỗi không rỗng")
        if len(texts) > MAX_INPUTS:
            raise HTTPException(status_code=422, detail=f"`input` nhận tối đa {MAX_INPUTS} chuỗi mỗi request")

        active: Encoder | None = getattr(request.app.state, "encoder", None)
        if active is None:
            raise HTTPException(status_code=503, detail="model chưa sẵn sàng")
        batch = await active.aencode(texts)
        tokens = int(sum(batch.token_counts))
        return EmbeddingResponse(
            data=[
                EmbeddingData(index=index, embedding=np.asarray(vector, dtype=np.float32).tolist())
                for index, vector in enumerate(batch.vectors)
            ],
            model=payload.model or configured.embedding_model,
            usage=EmbeddingUsage(prompt_tokens=tokens, total_tokens=tokens),
        )

    return app
