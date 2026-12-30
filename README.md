# VN Traffic Law Assistant

**English** · [Tiếng Việt](README.vi.md)

An AI assistant that answers questions about **Vietnamese road traffic safety and road operations** with citations to the relevant legal provisions.

The retrieval-augmented generation (RAG) pipeline preserves the hierarchy of articles, clauses, and points when splitting legal texts. It combines keyword and vector search, checks for amendments and repeals, and verifies citations against the retrieved evidence. If a serious citation error persists after one retry, the assistant declines to answer.

[![RAG pipeline for Vietnamese traffic law: tree-based chunking, hybrid retrieval, legal validity checks and citation verification](RAG-PIPELINE.en.png)](RAG-PIPELINE.en.png)

## Architecture & technology

- **Backend (`backend/`, `traffic_law_chatbot`)**: FastAPI, async `psycopg`, PostgreSQL with `pgvector` for exact cosine search, and an in-memory BM25 implementation in Python. LangGraph orchestrates the query pipeline. Python environments are managed with `uv`.
- **Embeddings (`embedding-service/`)**: `AITeamVN/Vietnamese_Embedding` runs on CPU with ONNX Runtime, CLS pooling, and L2 normalization behind an OpenAI-compatible `/v1/embeddings` endpoint.
- **Models (OpenRouter)**: `typesafe/jev-1.14` handles input screening and reranking via `/api/alpha/decisions`. `deepseek/deepseek-v4.1-flash` generates answers and rewrites queries when needed.
- **Frontend (`frontend/`)**: Chat and Admin single-page apps built with React, Vite, and Tailwind CSS, managed with Bun.

## Quick checks

Run from the repository root with Docker Compose, `uv`, and Bun installed. Use a dedicated database for backend tests (`TEST_DATABASE_URL`); see [CONTEXT.md](CONTEXT.md).

```bash
# PostgreSQL + pgvector for development (port 5433)
docker compose -f deploy/docker-compose.dev.yml up -d

# Backend and embedding service
(cd backend && uv run ruff check && uv run pytest)
(cd embedding-service && uv run ruff check && uv run pytest)

# Frontend
cd frontend
bun install
bun run test
bun run build
```

## Preview the chat UI with mock data

After installing the frontend dependencies, open two terminals at the repository root:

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

## Documentation (Vietnamese)

- [AGENTS.md](AGENTS.md) — Tooling and repository conventions for coding agents.
- [ARCHITECTURE.md](ARCHITECTURE.md) — Offline indexing, online retrieval, system invariants, and [architecture decisions](docs/adr/).
- [GLOSSARY.md](GLOSSARY.md) — Legal and technical terminology.
- [CONTEXT.md](CONTEXT.md) — Repository layout, `corpus_v2` notes, HTTP/SSE contracts, and local setup.
- [ROADMAP.md](ROADMAP.md) — Milestones M0–M4 and implementation checklists P0–P9.
- [Legal corpus operations](docs/runbooks/legal-corpus-operations.md) — Monitoring vbpl.vn, approving changes, releasing updates, and rolling back the corpus.
- [HANDOFF.md](HANDOFF.md) — Engineering handoff notes.
