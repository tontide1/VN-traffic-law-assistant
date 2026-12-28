# syntax=docker/dockerfile:1.7
# Image backend dùng cho cả `api` và service one-shot `bootstrap` trong deploy/docker-compose.yml.
# Python 3.13 + uv (ADR-0009); tham số hành vi đọc từ `config/pipeline.toml`, env chỉ là
# bí mật/hạ tầng (ADR-0009 nên không nhân đôi cấu hình ở đây).
FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.5 /uv /usr/local/bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

# Tầng phụ thuộc đứng trước source để sửa code không phải cài lại toàn bộ.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY alembic.ini ./
COPY migrations ./migrations
COPY config ./config
COPY src ./src
RUN uv sync --frozen --no-dev

# Chạy non-root: chỉ cấp quyền ghi đúng thư mục snapshot bằng chứng Copilot (mount volume).
RUN useradd --create-home --uid 10001 app \
    && mkdir -p /srv/copilot-evidence \
    && chown -R app:app /srv/copilot-evidence
USER app

EXPOSE 8000

# `--no-proxy-headers`: chỉ ứng dụng quyết định tin `X-Real-IP` qua `TRUSTED_PROXY_IPS`
# (ADR-0008); uvicorn không được tự đổi `request.client` theo `X-Forwarded-For` thô.
# `--no-access-log`: access log mặc định của uvicorn ghi nguyên query string (state, code,
# request_id); nginx đã ghi access log không query cho mọi route nên giữ observability ở đó.
CMD ["uvicorn", "traffic_law_chatbot.api:create_app", "--factory", "--no-proxy-headers", "--no-access-log", "--host", "0.0.0.0", "--port", "8000"]
