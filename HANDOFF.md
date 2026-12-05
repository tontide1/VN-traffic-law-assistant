# Handoff

Bàn giao trạng thái công việc giữa các phiên làm việc lớn (hoàn thành milestone, thay đổi code/cấu trúc đáng kể, hoặc khi người dùng yêu cầu). Không cần ghi cho các phiên chỉ hỏi đáp hoặc rà soát ngắn. Mỗi phiên ghi thêm **một mục mới lên đầu** (ngay dưới dấu `---`), không sửa mục cũ.

## Cách dùng

Khi ghi bàn giao, nêu tối thiểu:
- Đã làm gì, ở đâu (đường dẫn tệp).
- Đã kiểm chứng bằng lệnh nào, kết quả ra sao.
- Việc còn dở và việc tiếp theo nên làm.
- Cảnh báo: giả định, chỗ chưa kiểm, rủi ro.
- Trạng thái git: commit nào, còn thay đổi chưa commit không.

Không ghi bí mật, khoá API, nội dung `.env`.

---

## Phiên 2026-12-05 (hoàn thành P2 — Offline Corpus Loader, ADR-0007 Lookups, BM25F RAM & Embedding Service ONNX)

### Mục tiêu phiên

Chốt baseline Git cho `M0 / Spikes / P1`, triển khai song song `P2-01..P2-07` cho `backend/` và `embedding-service/`, nghiệm thu và sửa triệt để 2 lỗi logic phát hiện khi review.

### Đã làm

1. Commit baseline `M0 / Spikes / P1` (`85f582f`, `6fae931`) và thêm `EMBEDDING_MODEL_DIR=` vào [.env.example](.env.example).
2. `backend/` (`P2-01..P2-05`, `P2-07`):
   - Thêm migration [0004_lookup_constraints.py](backend/migrations/versions/0004_lookup_constraints.py) (`UNIQUE NULLS NOT DISTINCT` cho `amendment_links` và `repeal_spans`).
   - Xây offline loader (`load-corpus` / `python -m traffic_law_chatbot.corpus`): kiểm SHA-256 `MANIFEST.sha256`, `dataset.json`, errata `168/2024/NĐ-CP`, `0/12 repealed_payload`; nạp nguyên tử `50` docs / `32.040` provisions / `3.190` chunks (+ `vector(1024)`) / `4.947` relations; tiền tính toán `doc_aliases=479`, `amendment_links=655`, `repeal_spans=32` (`14` stub / `6` phrase / `12` provision), `future_effectivity=38`.
   - Xây engine BM25F stdlib trong RAM (`retrieval/bm25.py`, `text.py`, `expansion.py`, `search.py`) nối vào `_lifespan` của `create_app()`, loại `14` chunk stub khỏi chỉ mục (`3.176/3.190` chunk), tách cụm mở rộng truy vấn để không sinh bigram ma và tính `oov_ratio` thuần trên token gốc.
3. `embedding-service/` (`P2-06`, `P2-07`):
   - Khởi tạo dự án `uv` độc lập (`embedding_service.api:create_app`, CLI `fetch-model` ghim rev `dea33aa1ab339f38d66ae0a40e6c40e0a9249568` + 3 SHA-256), ONNX Runtime CPU FP32 (`4/1` thread, `truncation=2048`, CLS + L2 normalize), `/healthz` + `/v1/embeddings` chuẩn OpenAI.
4. Review độc lập P2 & dọn sạch: xoá dead code `fold_tokens`/`bigrams` ở `retrieval/text.py`, inline `_bigram_stream` ở `retrieval/bm25.py`, đổi `asyncio.Semaphore` sang `anyio.Semaphore` ở `embedding_service/encoder.py`, track `embedding-service/tests/__init__.py`, và đồng bộ `ROADMAP.md`, `CONTEXT.md`, `HANDOFF.md`, `AGENTS.md`, `README.md`.

### Đã kiểm chứng

- `cd backend && uv run ruff check && uv run pytest -q` trên PostgreSQL `:5433` → `52 passed`.
- `cd embedding-service && uv run ruff check && uv run pytest -q` → `17 passed, 1 deselected`; `uv run pytest -m model_gate` → `1 passed` (`330` chunk phân tầng: `min=0.999991`, `p01=0.999995`, `mean=0.999998`).
- `cd frontend && bun run test && bun run build` → `21` tệp / `115` test pass, build sạch.
- `cd corpus_v2 && sha256sum -c MANIFEST.sha256` → 86/86 OK.

### Cảnh báo & Việc tiếp theo

- `.env` cục bộ vẫn trỏ cổng `5432` (cần truyền `127.0.0.1:5433` hoặc cập nhật `.env` cục bộ sang `:5433`).
- HF cache trên máy dev không chứa artifact `/onnx` (chỉ có snapshot gốc); khi chạy `embedding-service/` cần đặt `EMBEDDING_MODEL_DIR` (sẵn bản đã kiểm SHA-256 tại `.scratch/s01-onnx-spike/model/`) hoặc chạy `uv run fetch-model`.
- **Tiếp theo**: `/grill-me` và triển khai **Phase P3** (`P3-01..P3-08`, `POST /api/chat` SSE — khép mốc **M1 Walking Skeleton**).

### Trạng thái git

- Các commit trên `master`: `85f582f`, `6fae931`, `6375551` (`embedding-service`), `57d84df` (`backend` P2), `cb8a666` (`embedding-service/tests/__init__.py`), và commit đồng bộ tài liệu sau P2; working tree sạch.

---

## Phiên 2026-12-05 (chốt nền tảng backend v1 — ADR-0009, hoàn thành S-01, S-02 & P1)

### Mục tiêu phiên

Chốt các lỗ hổng thiết kế trước P1 thông qua `/grill-me` và chạy song song Spike `S-01`, Spike `S-02` cùng `P1` để mở khoá toàn bộ `P2` và `P3`.

### Đã làm

1. Tạo [docs/adr/0009-backend-v1-foundations.md](docs/adr/0009-backend-v1-foundations.md) ghi nhận toàn bộ quyết định nền tảng backend v1 (Python 3.13, Alembic SQL thuần, test PG thật + 3 lớp provider, `pipeline.toml` vs env, `traces`/`turns`, Budget Guard, 1 process không Redis).
2. Hoàn thành **P1 (`P1-01` → `P1-07`)**: khởi tạo `backend/` (`uv`, `traffic_law_chatbot`), `backend/config/pipeline.toml`, `deploy/docker-compose.dev.yml` (`pgvector:0.8.7-pg17` trên cổng `5433`), 3 Alembic SQL migrations (`0001_corpus`, `0002_legal_lookup`, `0003_app_and_ops`), `/healthz` và `/api/documents*`.
3. Hoàn thành **Spike S-02**: kiểm chứng `typesafe/jev-1.14` (`/api/alpha/decisions`) và `deepseek/deepseek-v4.1-flash`, cập nhật [docs/adr/0005-jev-decision-model-and-analyzer-split.md](docs/adr/0005-jev-decision-model-and-analyzer-split.md), chuyển 10 fixture đã lọc bí mật sang `backend/tests/fixtures/openrouter/`, chốt các khoá `pipeline.toml`.
4. Hoàn thành **Spike S-01**: kiểm chứng `/onnx` FP32 rev `dea33aa1ab339f38d66ae0a40e6c40e0a9249568` (`min 0.99975 / p01 0.99999` trên 3.190 chunk), loại dynamic INT8, chốt `4/1` thread & RSS đỉnh `1.699 MB`, cập nhật [docs/adr/0001-onnx-openai-embedding-service.md](docs/adr/0001-onnx-openai-embedding-service.md).
5. Đồng bộ [AGENTS.md](AGENTS.md), [ARCHITECTURE.md](ARCHITECTURE.md), [CONTEXT.md](CONTEXT.md), [ROADMAP.md](ROADMAP.md), [README.md](README.md), [.env.example](.env.example).

### Đã kiểm chứng

- `cd backend && uv run ruff check && TEST_DATABASE_URL=postgresql://traffic_law:traffic_law@127.0.0.1:5433/traffic_law_test uv run pytest -q` → 23/23 pass.
- `cd frontend && bun run test && bun run build` → 21 tệp / 115 test pass, build thành công.
- `cd corpus_v2 && sha256sum -c MANIFEST.sha256` → 86/86 OK.

### Cảnh báo & Việc tiếp theo

- `.env` cục bộ chưa tự sửa cổng `5432` → `5433` (cổng `5432` đang bận bởi `vn-traffic-law-bot-postgres-1`).
- `.scratch/s01-onnx-spike/model/` (~3,5 GB) đang giữ sẵn `model.onnx` + `model.onnx_data` đã kiểm SHA256, có thể tái sử dụng cho `P2-06`.
- **Tiếp theo**: triển khai **P2** (nạp `corpus_v2`, BM25 stdlib, `embedding-service/`) và **P3** (LangGraph + `/api/chat` SSE).

### Trạng thái git

- Working tree đang giữ toàn bộ thay đổi tài liệu, `backend/`, `deploy/` và `docs/adr/0009-backend-v1-foundations.md` (chưa commit).

---

## Phiên 2026-12-05 (tối ưu tổ chức tài liệu & đồng bộ Bun)

### Mục tiêu phiên

Loại bỏ mâu thuẫn và trùng lặp giữa bộ tài liệu agent (`AGENTS.md`, `CONTEXT.md`, `ROADMAP.md`, `TODO.md`, `docs/agents/*`) và đồng bộ `frontend/` sang `bun` để mọi AI agent vào repo có một nguồn sự thật duy nhất.

### Đã làm

1. **Nâng cấp `AGENTS.md`**: bổ sung ràng buộc đã chốt (monorepo, LangGraph, pgvector + BM25 stdlib, 3 model, read-only `corpus_v2/`), context pointers theo nhánh, cảnh báo dùng `bun run test` (Vitest) thay vì `bun test`, và lệnh kiểm chứng tối thiểu.
2. **Giảm trùng lặp và dọn file thừa**:
   - Gộp `TODO.md` vào `ROADMAP.md` (xoá `TODO.md`), bổ sung 2 technical spikes (ONNX & OpenRouter), xoá câu hỏi mở `P1-01` (đã chốt monorepo), và cập nhật đủ 13 metrics + `Answerability Rate` + cổng 0-tolerance bãi bỏ ở P7.
   - Thu gọn `CONTEXT.md` (chỉ giữ trạng thái repo, bản đồ monorepo, gotchas `corpus_v2`, hợp đồng HTTP/SSE, lệnh chạy; dẫn link sang `ARCHITECTURE.md` cho phần kiến trúc/bất biến/ADR).
   - Xoá `docs/agents/triage-labels.md` (gộp 5 trạng thái vào `docs/agents/issue-tracker.md`); sửa ví dụ sai `ADR-0007` trong `docs/agents/domain.md`; thêm `.scratch/` vào `.gitignore`.
3. **Bổ sung điểm vào & hợp đồng cấu hình**: tạo `README.md` ở root và `.env.example` chốt tên biến môi trường dùng chung.
4. **Đồng bộ `frontend/` sang `bun`**: cập nhật `frontend/package.json` (`bun run ...`, `bun dev/mock-sse.mjs`), `frontend/Dockerfile` (`oven/bun:1-alpine` + `bun.lock`), sinh `frontend/bun.lock` và xoá `frontend/package-lock.json`.
5. **Việt hoá toàn bộ tài liệu & cập nhật rule**: viết lại toàn bộ `AGENTS.md`, `GLOSSARY.md`, `docs/adr/0001-0008`, `docs/agents/*`, `.env.example` và comment `.gitignore` sang tiếng Việt; bổ sung rule ưu tiên viết tài liệu và comment trong code bằng tiếng Việt (giữ tên định danh và commit message bằng tiếng Anh), hạn chế comment thừa và giữ bộ test CI gọn nhẹ.
6. **Rà soát chéo hợp đồng & dọn tham chiếu cũ**: chốt cấu trúc subpackage `backend/src/traffic_law_chatbot/` và chỉ mục tệp TypeScript hợp đồng trong `CONTEXT.md`, bỏ endpoint thừa `DELETE /api/conversations/{id}`, ghi rõ 3 bẫy wire-level (`204` vs `200` ở Admin SPA, hai bộ enum hiệu lực `documents` vs `chunks`, enum `CitationReason`), và xoá nốt các comment tham chiếu `ADR-0025` / đường dẫn file cũ trong `frontend/`.

### Đã kiểm chứng

- `cd frontend && bun install --frozen-lockfile && bun run test && bun run build` → 21 tệp / 115 test pass, build chat + admin thành công.
- `cd corpus_v2 && sha256sum -c MANIFEST.sha256` → 86/86 OK.
- `rg` kiểm tra không còn tham chiếu chết tới `TODO.md`, `triage-labels.md`, hay lệnh `npm` trong tài liệu vận hành hiện hành.

### Việc tiếp theo

1. Chạy 2 technical spikes (`S-01` ONNX CLS+L2 equivalence ≥ 0.995 và `S-02` OpenRouter Jev/DeepSeek).
2. Khởi tạo `backend/` (`P1`) theo `ROADMAP.md`.

---

## Phiên 2026-12-05

### Mục tiêu phiên

Sửa sơ đồ pipeline còn sai (Qdrant / GPU nội bộ / từ chối toàn bộ), cấu hình agent skills, và tạo bộ tài liệu định hướng dự án.

### Đã làm

1. **Sửa sơ đồ** `RAG-PIPELINE.svg` + render lại `RAG-PIPELINE.png` (2200×1320):
   - `Qdrant` → `pgvector`; dòng kho chỉ mục ghi `PostgreSQL · BM25 · 3.190 chunk · 28 văn bản`.
   - `Embedding ... (local GPU)` → `Nhúng 1.024 chiều · ONNX Runtime CPU`.
   - Bước 9: bỏ "từ chối toàn bộ", ghi `Sai → sinh lại 1 lần` và `Nặng → từ chối · nhẹ → cảnh báo`.
2. **Cấu hình agent skills** (commit `1ca6fef`):
   - `AGENTS.md` với block `## Agent skills`.
   - `docs/agents/issue-tracker.md` (local markdown, `.scratch/<feature>/`).
   - `docs/agents/triage-labels.md` (5 nhãn mặc định).
   - `docs/agents/domain.md` (single-context: `GLOSSARY.md` + `docs/adr/`).
3. **Tài liệu dự án mới**:
   - `ROADMAP.md` — 10 phase P0–P9, mốc M1–M4, tiêu chí xong, rủi ro.
   - `CONTEXT.md` — ngữ cảnh, kiến trúc, bản đồ thư mục, corpus, hợp đồng API/SSE, bất biến, lệnh chạy.
   - `TODO.md` — checklist theo phase P1–P9 + việc kỹ thuật đã biết.
   - `HANDOFF.md` — file này.
4. **Dọn tham chiếu chết**: bỏ các đường dẫn tới spec, cấu hình nginx và guide không tồn tại khỏi comment frontend và tài liệu; thay bằng mô tả không phụ thuộc tệp cụ thể.

### Đã kiểm chứng

- `cd frontend && npm test` → **21 tệp, 115 test pass**.
- `cd frontend && npm run build` → build chat + admin thành công.
- Render và kiểm tra trực quan các vùng sửa trong `RAG-PIPELINE.png`; chữ không tràn khung.
- `rg "Qdrant|GPU" RAG-PIPELINE.svg` → không còn kết quả.

### Phát hiện quan trọng

- **Backend chưa tồn tại trong repo.** Frontend tham chiếu package `traffic_law_chatbot.api:create_app` nhưng backend, cấu hình triển khai và spec gốc đều chưa có. Đây là việc lớn nhất của các phiên sau.
- Frontend hiện chạy được nhờ mock SSE (`frontend/dev/mock-sse.mjs`), không phải backend thật.
- Corpus đóng băng 06/10/2026; phụ lục QCVN 41 chưa được chunk.

### Việc tiếp theo

1. Chốt backend nằm trong repo này hay repo riêng (P1-01).
2. Dựng khung FastAPI + Postgres/pgvector + health check (P1).
3. Nạp corpus và dựng BM25/vector (P2).
4. Giữ `TODO.md` cập nhật khi làm.

### Trạng thái git

- Commit `8ee5f52`: khởi tạo repo (tài liệu, ADR, corpus metadata, frontend, sơ đồ đã sửa).
- Commit `1ca6fef`: cấu hình agent skills.
- Phiên này thêm `ROADMAP.md`, `CONTEXT.md`, `TODO.md`, `HANDOFF.md` và cập nhật `AGENTS.md` (commit riêng sau khi ghi file).
