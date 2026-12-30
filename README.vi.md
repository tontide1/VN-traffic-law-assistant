# VN Traffic Law Assistant

[English](README.md) · **Tiếng Việt**

Trợ lý AI tra cứu pháp luật Việt Nam về **trật tự, an toàn giao thông đường bộ** và **hoạt động đường bộ**, dựa trên kho văn bản cấu trúc theo cây quy phạm (`corpus_v2`), bước cấu trúc pháp lý (VBHN/sửa đổi/bãi bỏ/hiệu lực tương lai), và kiểm trích dẫn tất định phân tầng.

[![Pipeline RAG: cắt đoạn theo cây điều khoản, truy hồi lai BM25 và pgvector, đối chiếu hiệu lực và kiểm tra trích dẫn trước khi trả lời](RAG-PIPELINE.png)](RAG-PIPELINE.png)

## Kiến trúc & Công nghệ

- **Backend (`backend/`, `traffic_law_chatbot`)**: FastAPI, async `psycopg`, PostgreSQL + `pgvector` (exact cosine scan), BM25 Python thuần trong RAM, điều phối trực tuyến bằng LangGraph. Quản lý môi trường bằng `uv`.
- **Embedding (`embedding-service/`)**: `AITeamVN/Vietnamese_Embedding` chạy ONNX Runtime CPU (CLS pooling + L2 normalize) sau API chuẩn OpenAI `/v1/embeddings`.
- **LLM & Decision Models (OpenRouter)**: `typesafe/jev-1.14` (`/api/alpha/decisions`) cho Input Gate + Rerank; `deepseek/deepseek-v4.1-flash` cho Generator + Rewriter có điều kiện.
- **Frontend (`frontend/`)**: React + Vite + Tailwind (Chat SPA + Admin SPA), quản lý bằng `bun`.

## Kiểm chứng nhanh

Chạy từ thư mục gốc với Docker Compose, `uv` và Bun. Dùng cơ sở dữ liệu riêng cho kiểm thử backend (`TEST_DATABASE_URL`), xem [CONTEXT.md](CONTEXT.md).

```bash
# PostgreSQL + pgvector dev (:5433)
docker compose -f deploy/docker-compose.dev.yml up -d

# Backend & Embedding Service
(cd backend && uv run ruff check && uv run pytest)
(cd embedding-service && uv run ruff check && uv run pytest)

# Frontend
cd frontend
bun install
bun run test
bun run build
```

## Chạy thử giao diện với dữ liệu mô phỏng

Sau khi cài các gói frontend, mở hai terminal tại thư mục gốc:

```bash
# Terminal 1
cd frontend
bun run mock
```

```bash
# Terminal 2
cd frontend
API_TARGET=http://127.0.0.1:8001 bun run dev
```

## Tài liệu

- [AGENTS.md](AGENTS.md) — Điểm vào, tooling và ràng buộc cho AI agent.
- [ARCHITECTURE.md](ARCHITECTURE.md) — Kiến trúc hai làn, bất biến hệ thống, các quyết định kiến trúc ([docs/adr/](docs/adr/)).
- [GLOSSARY.md](GLOSSARY.md) — Từ điển thuật ngữ miền.
- [CONTEXT.md](CONTEXT.md) — Bản đồ monorepo, lưu ý `corpus_v2`, hợp đồng HTTP/SSE và lệnh chạy.
- [ROADMAP.md](ROADMAP.md) — Lộ trình M0–M4 và checklist triển khai P0–P9.
- [docs/runbooks/legal-corpus-operations.md](docs/runbooks/legal-corpus-operations.md) — Vận hành pháp lý: theo dõi vbpl.vn, phê duyệt và phát hành/rollback corpus.
- [HANDOFF.md](HANDOFF.md) — Ghi chú bàn giao giữa các phiên làm việc lớn.
