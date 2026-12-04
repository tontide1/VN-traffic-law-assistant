# Use PostgreSQL with pgvector and LangGraph Without Heavy LangChain Wrappers

We store documents, provisions, chunks, 1024-dim embeddings, legal relations, conversations (with SSE replay payloads), accounts, encrypted settings, and JSONB traces in a single PostgreSQL instance with `pgvector` (using an async `psycopg` connection pool), and we orchestrate the online pipeline with `LangGraph` while keeping direct `httpx`, `psycopg`, and pure-Python BM25 code inside graph nodes instead of `LangChain` retriever/chain wrappers. For 3,190 chunks (~13 MB float32), `pgvector` executes **exact cosine scans** without premature HNSW/IVFFlat indexes (< 5 ms on CPU with 100% exact recall), while `LangGraph` preserves a structured state graph for future agentic extensions without surrendering low-level control over OpenRouter billing fields or `typesafe/jev-1.14` calls.

## Considered Options

- **Standalone Qdrant (as drawn in `RAG-PIPELINE.svg`)**: Clean separation at large scale, but adds a container and RAM overhead on a CPU-first host for 13 MB of vectors.
- **Plain async Python generator instead of `LangGraph`**: Slightly lighter and more direct for a mostly linear pipeline with one retry loop, but gives up standard graph-state visualization and extensibility if multi-step legal tool-calling is added later.
- **Full `LangChain` stack (`BaseRetriever`, `LCEL`, `ChatOpenAI`)**: Obscures OpenRouter-specific usage/cost fields, per-turn dynamic DB keys, and `typesafe/jev-1.14` decision API calls.

## Consequences

- Keep a `VectorStore` port around `pgvector` so Qdrant or HNSW can be introduced later if corpus size exceeds ~50,000 chunks.
- `LangGraph` graph nodes map explicitly to both frontend SSE stage events (`analyzing`, `retrieving`, `evidence`, `generating`, `checking`) and admin trace `detail.ms` keys (`analyzer`, `retrieval`, `jev`, `generator`, `check`, `generator_retry`, `check_retry`).
- Because `LangGraph` sits between FastAPI SSE and `httpx` calls, automated integration tests must verify immediate task cancellation and downstream OpenRouter abort when a client disconnects or clicks "Dừng tạo".
- For accent-insensitive conversation search (`/api/conversations?q=`), define an `IMMUTABLE` SQL function `replace(unaccent(lower(s)), 'đ', 'd')` indexed with `pg_trgm` so server search matches `frontend/src/lib/search.ts`'s `foldVietnamese`.
