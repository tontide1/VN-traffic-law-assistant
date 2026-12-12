# syntax=docker/dockerfile:1.7
# Image embedding-service: ONNX CPU, `/v1/embeddings` + `/healthz` (ADR-0001).
# Artifact ONNX KHÔNG bake vào image: compose mount read-only thư mục model đã tải sẵn
# (`EMBEDDING_MODEL_DIR`); dịch vụ luôn kiểm SHA-256 theo revision ghim trước khi phục vụ.
FROM python:3.13-slim

# onnxruntime cần OpenMP runtime (libgomp1) mà image slim không có sẵn.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.13.5 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
RUN uv sync --frozen --no-dev

RUN useradd --create-home --uid 10001 app
USER app

EXPOSE 8002

CMD ["uvicorn", "embedding_service.api:create_app", "--factory", "--host", "0.0.0.0", "--port", "8002"]
