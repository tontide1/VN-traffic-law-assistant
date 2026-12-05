# Ngữ cảnh vận hành và hợp đồng dự án

Tài liệu tham chiếu vận hành cho AI agent: trạng thái repo, bản đồ monorepo, lưu ý dữ liệu `corpus_v2`, hợp đồng HTTP/SSE mà `frontend/` đang tiêu thụ, và lệnh chạy chuẩn. Cập nhật lần cuối: 2026-12-05.

- Thiết kế hai làn, bất biến hệ thống và danh sách 9 ADR: xem [ARCHITECTURE.md](ARCHITECTURE.md) và [docs/adr/](docs/adr/).
- Từ điển thuật ngữ miền: xem [GLOSSARY.md](GLOSSARY.md).
- Lộ trình và checklist triển khai: xem [ROADMAP.md](ROADMAP.md).

## 1. Trạng thái repo & bản đồ monorepo

| Thành phần | Đường dẫn | Trạng thái |
|---|---|---|
| Tài liệu kiến trúc, ADR, từ điển | `ARCHITECTURE.md`, `GLOSSARY.md`, `docs/adr/` | Hoàn chỉnh |
| Sơ đồ pipeline | `RAG-PIPELINE.svg`, `RAG-PIPELINE.png` | Hoàn chỉnh (đã khớp pgvector / ONNX CPU / kiểm trích dẫn phân tầng) |
| Corpus đóng băng | `corpus_v2/` | Hoàn chỉnh, xác minh bằng `MANIFEST.sha256` (chỉ đọc) |
| Frontend Chat + Admin SPA | `frontend/` | Hoàn chỉnh, 21 tệp / 115 test pass, build pass |
| Backend FastAPI + PG/pgvector + LangGraph | `backend/` (`traffic_law_chatbot`) | Đã khởi tạo (P1: khung FastAPI, cấu hình, migration pgvector, /api/documents*) |
| Dịch vụ embedding ONNX CPU | `embedding-service/` | Đã khởi tạo (P2: FastAPI `/v1/embeddings` + ONNX CPU FP32 rev `dea33aa1`, cổng `cosine >= 0.995` pass) |
| Triển khai (compose, nginx) | `deploy/` | **Chưa khởi tạo (P8)** |
| Golden set 100 câu & eval harness | `backend/eval/` | **Chưa khởi tạo (P7)** |

```text
/
├── AGENTS.md                  # Điểm vào và ràng buộc cho AI agent
├── README.md                  # Giới thiệu tổng quan
├── ARCHITECTURE.md            # Kiến trúc, bất biến, mục lục ADR (nguồn sự thật)
├── GLOSSARY.md                # Từ điển miền (nguồn sự thật)
├── CONTEXT.md                 # File này: hợp đồng wire-level, gotchas, lệnh chạy
├── ROADMAP.md                 # Lộ trình M1–M4 + checklist theo phase P0–P9
├── HANDOFF.md                 # Bàn giao giữa các phiên làm việc lớn
├── .env.example               # Danh sách biến môi trường chuẩn
├── RAG-PIPELINE.svg/.png      # Sơ đồ đường ống
├── docs/
│   ├── adr/                   # 9 quyết định kiến trúc (0001–0009)
│   └── agents/                # Quy ước domain docs và issue tracker cục bộ
├── corpus_v2/                 # Kho dữ liệu đóng băng (chỉ đọc)
├── frontend/                  # React + Vite + Tailwind (Chat + Admin SPA)
├── backend/                   # (P1+) Python package quản lý bằng uv
│   ├── pyproject.toml
│   ├── config/pipeline.toml   # Tham số hành vi/tinh chỉnh (ADR-0009); env chỉ giữ bí mật/hạ tầng/quota/ngân sách
│   ├── migrations/            # Alembic, SQL thuần qua op.execute (corpus, bảng tra cứu ADR-0007, nghiệp vụ/auth/traces)
│   ├── src/traffic_law_chatbot/
│   │   ├── api/               # create_app(), routers HTTP/SSE, tách schema wire tiếng Việt khỏi domain
│   │   ├── config.py          # Đọc biến môi trường khớp .env.example
│   │   ├── db/                # Async psycopg pool, VectorStore (pgvector exact scan), BudgetGuard
│   │   ├── corpus/            # Offline loader corpus_v2 + tiền tính toán 4 bảng tra cứu (ADR-0002, ADR-0007)
│   │   ├── retrieval/         # Tokenizer pháp lý, BM25 stdlib, RRF, LegalStructureStep (ADR-0006, ADR-0007)
│   │   ├── providers/         # DecisionClient (Jev + fallback), LLM client (DeepSeek), Embedding client
│   │   ├── pipeline/          # Đồ thị trạng thái LangGraph + CitationCheck tất định (ADR-0003, ADR-0004)
│   │   └── security/          # Argon2id, dual-cookie sessions, CSRF, hạn mức, AEAD SETTINGS_KEY (ADR-0008)
│   ├── tests/                 # Test hợp đồng & ranh giới hệ thống (pytest); Fake provider + fixtures/openrouter/ (ADR-0009)
│   └── eval/                  # (P7) Golden set 100 câu + harness 13 metrics
├── embedding-service/         # (P2+) FastAPI + ONNX Runtime CPU (/v1/embeddings)
└── deploy/                    # (P8+) docker-compose.yml + nginx.conf
```

Frontend gọi backend thật qua proxy `/api` (mặc định `http://127.0.0.1:8000`, đổi bằng `API_TARGET`), hoặc chạy độc lập với mock SSE (`frontend/dev/mock-sse.mjs`).

## 2. Lưu ý bắt buộc khi tiêu thụ `corpus_v2`

Số liệu gốc: `corpus_v2/dataset.json` (50 văn bản, 38 đã dựng provision, 28 được index, 32.040 provision, 3.190 chunk, 4.947 quan hệ, vector `3190 × 1024` float32 L2-normalized). Định nghĩa trường: `corpus_v2/SCHEMA.md`. Chi tiết xử lý: [ADR-0002](docs/adr/0002-consume-prebuilt-corpus-v2.md) và [ADR-0007](docs/adr/0007-legal-structure-and-effectivity-resolution.md).

- Tệp chính: `corpus_v2/data/{documents,provisions,chunks,relations}.jsonl`, `corpus_v2/embeddings/{chunks.npy,chunks.jsonl}` (cùng thứ tự hàng), `corpus_v2/provenance/{sources.md,units.toml,effectivity_future.toml,query_normalization.toml}`, `corpus_v2/MANIFEST.sha256`.
- **Không cắt lại** `chunks.jsonl` (đã mang lời dẫn nút cha); nếu cần chunk lại phải đọc cây `parent` từ `provisions.jsonl`.
- **Văn bản bãi bỏ / chỉ có metadata**: `160/2024/NĐ-CP` và `100/2019/NĐ-CP` có `loaded=false` (chỉ có metadata); 20 chunk chứa dấu hiệu `"(Được bãi bỏ)"` gồm 3 stub rỗng thân cần loại khỏi truy hồi thường.
- **Độ phủ phụ lục**: phụ lục chưa được chunk — QCVN 41 (`51/2024/TT-BGTVT`) chỉ có 2 chunk trên 4.337 provision, câu hỏi về biển báo/vạch kẻ hiện nằm ngoài độ phủ.
- **Chuẩn hoá hậu tố**: tách chunk dùng `~1` (không phải `#~2` như lỗi chính tả trong `SCHEMA.md`); 8 văn bản gốc quan trọng nằm dưới VBHN (`index=false`) cần bảng alias ở [ADR-0007](docs/adr/0007-legal-structure-and-effectivity-resolution.md).

## 3. Hợp đồng HTTP Frontend ↔ Backend

Chỉ mục tệp hợp đồng gốc phía client (đọc trực tiếp tệp tương ứng khi code endpoint, không đoán):
- Chat SSE, feedback, báo lỗi trích dẫn: [frontend/src/lib/sse.ts](frontend/src/lib/sse.ts), [frontend/src/lib/types.ts](frontend/src/lib/types.ts), [frontend/src/lib/turn.ts](frontend/src/lib/turn.ts)
- Render câu trả lời & offset highlight: [frontend/src/lib/answerText.ts](frontend/src/lib/answerText.ts)
- Văn bản pháp luật: [frontend/src/lib/documents.ts](frontend/src/lib/documents.ts)
- Tài khoản, hội thoại & tìm kiếm không dấu: [frontend/src/lib/account.ts](frontend/src/lib/account.ts), [frontend/src/lib/search.ts](frontend/src/lib/search.ts)
- Quản trị, chi tiết trace & thống kê 30 ngày: [frontend/src/admin/lib/api.ts](frontend/src/admin/lib/api.ts), [frontend/src/admin/lib/session.ts](frontend/src/admin/lib/session.ts), [frontend/src/admin/lib/admin.ts](frontend/src/admin/lib/admin.ts), [frontend/src/admin/lib/trace-detail.ts](frontend/src/admin/lib/trace-detail.ts), [frontend/src/admin/lib/stats.ts](frontend/src/admin/lib/stats.ts)

**Chat và văn bản**
- `POST /api/chat` → SSE (mục 4)
- `POST /api/feedback` `{ trace_id, rating: 1|-1, note? }`
- `POST /api/citation-reports` `{ trace_id, chunk_id, reason, note? }` (`reason` thuộc `"sai_so_hieu" | "sai_dieu_khoan" | "noi_dung_lech" | "het_hieu_luc"`) → `409` nếu báo trùng
- `GET /api/documents`, `GET /api/documents/search?q=`, `GET /api/documents/{docId}`
  - **Gotcha định tuyến**: `docId` chứa `/` đã URL-encode (vd. `168%2F2024%2FN%C4%90-CP`). FastAPI phải đăng ký `/api/documents/search` **trước** `/{doc_id:path}`, và Nginx phải dùng `proxy_pass http://api:8000;` (không có trailing URI) để không giải mã mất `%2F`.
  - **Gotcha hai bộ nhãn hiệu lực**: `/api/documents*` trả `trang_thai` bằng mã tiếng Anh khớp `documents.jsonl` (`"in-force"`, `"in-force-amended"`, `"repealed"`, `"superseded"`), trong khi `Chunk.hieu_luc` trên SSE `/api/chat` dùng mã tiếng Việt khớp `chunks.jsonl` (`"con_hieu_luc"`, `"bi_sua_doi"`, `"bi_bai_bo"`). Không gộp chung hai enum này.

**Tài khoản và hội thoại**
- `GET/PATCH /api/auth/me`, `POST /api/auth/{login,register,logout,password}`
- `GET /api/conversations`, `GET /api/conversations?q=` (tìm không dấu từ 2 ký tự: `replace(unaccent(lower(s)), 'đ', 'd')` + `pg_trgm`), `GET /api/conversations/{id}` (frontend hiện không có endpoint xoá từng hội thoại lẻ)

**Quản trị** (cookie riêng `path=/api/admin`, TTL 8 giờ; chi tiết ở [ADR-0008](docs/adr/0008-auth-security-and-budget-reservation.md))
- `POST/GET/DELETE /api/admin/session`
- `GET /api/admin/accounts`, `POST /api/admin/accounts/{id}/{lock,password,admin}`, `DELETE /api/admin/accounts/{id}?purge_questions=`
- `GET /api/admin/traces`, `GET /api/admin/traces/{id}`, `GET /api/admin/feedback`
- `GET /api/admin/usage`
- `GET/PUT /api/admin/settings/openrouter-key`
- `GET /api/admin/stats/daily?days=30` (30 ngày lịch theo `Asia/Ho_Chi_Minh`, loại `error`/`budget` khỏi p50/p95, `totals` tính p50/p95 trên toàn kỳ)

**Quy ước mã lỗi và bảo mật wire-level**
- `401` hết phiên; `403` thiếu quyền / mất quyền admin / thiếu CSRF; `409` báo lỗi trích dẫn trùng; `422` dữ liệu sai.
- **Gotcha `204` vs `200` ở Admin SPA** ([frontend/src/admin/lib/api.ts](frontend/src/admin/lib/api.ts)): nếu response không phải `204` mà body rỗng hoặc `null`, client quản trị sẽ ném `ApiError`. Mọi lệnh ghi `/api/admin/*` không trả dữ liệu phải trả `204 No Content` hoặc JSON object khác `null` (vd. `{"ok": true}`).
- `429` phân biệt rõ `code=vuot_han_muc` (hết hạn mức) và `code=he_thong_ban` (quá tải đồng thời).
- Câu hỏi dài hơn 500 ký tự trả SSE `refusal` với `reason=vuot_tran_do_dai`, **không** trả HTTP 4xx.
- Mọi lệnh ghi `/api/admin/*` bắt buộc header `X-Requested-With: XMLHttpRequest` + kiểm `Origin`/`Referer`.

## 4. Hợp đồng SSE của `POST /api/chat`

Định nghĩa kiểu chuẩn: [frontend/src/lib/types.ts](frontend/src/lib/types.ts).

- **Request body** (`ChatBody` trong [frontend/src/lib/sse.ts](frontend/src/lib/sse.ts)): `{ question: string, history: [string, string][], conversation_id?: number }`. User đăng nhập: bỏ qua `history` từ client, lấy 6 lượt trước từ PostgreSQL; guest: dùng `history` (lịch sử guest nằm ở `localStorage`, xem [frontend/src/lib/history.ts](frontend/src/lib/history.ts)).
- Lỗi trước khi mở stream (quota, đồng thời) trả HTTP JSON `{ detail, code }`; sau khi stream đã mở thì chỉ dùng event SSE.

| Event | Payload chính |
|---|---|
| `analyzing` | `{}` |
| `retrieving` | `{}` |
| `evidence` | `{ chunks, ghi_chu, degraded, degraded_reason }` |
| `generating` | `{ lan, retry, loi: CheckError[] }` |
| `checking` | `{ lan }` |
| `answer` | `{ text, status, degraded, loi }` |
| `refusal` | `{ text, status, reason }` |
| `error` | `{ message, reason }` |
| `done` | `{ status, trace_id, conversation_id? }` |

- `DoneStatus`: `answer` | `answer_warning` | `refusal` | `xa_giao` | `error` | `budget`.
- Hết ngân sách ngày (Budget Guard) phát event `refusal` với `status: "budget"` (`RefusalStatus = "refusal" | "budget"`), rồi `done.status = "budget"`.
- `Chunk` (14 trường): `n, chunk_id, dia_chi, noi_dung, doc_id, so_hieu, loai_van_ban, nhan, dieu, khoan, diem, hieu_luc, ngay_hieu_luc, ghi_chu`.
- `CheckError`: `kind, sentence, start, end, text`. `kind` thuộc tầng cảnh báo (`con_so_khong_khop`, `con_so_khong_trich_dan`) xuất hiện trong `answer.loi`; `trich_dan_ngoai_bang_chung`, `cau_khong_trich_dan` chỉ xuất hiện trong `generating.loi` khi sinh lại (sau lần sinh lại vẫn còn thì thành `refusal`). **Gotcha offset UTF-16** ([ADR-0003](docs/adr/0003-tiered-citation-check-policy.md)): backend phải chuẩn hoá `\r\n` → `\n` và loại ký tự ngoài BMP (emoji) trước khi tính `start`/`end` để chỉ số ký tự Python khớp 100% với `String.prototype.slice` của JavaScript.
- **Gotcha `refusal`**: frontend bỏ qua `refusal.text` và chỉ map `vuot_tran_do_dai`, `khong_dat_cong`, `injection` (các mã khác hiện như ngoài phạm vi). Tra cứu lịch sử điều khoản đã bãi bỏ phải trả qua event `answer`, không dùng `refusal`.
- **Hiển thị plain-text**: `answer.text` không dùng Markdown/HTML; chỉ dùng `Kết luận:`, `Chi tiết:`, gạch đầu dòng `-`, và `[n]`. Chỉ gửi `answer` một lần sau khi qua `Citation Check`.

## 5. Lệnh chạy và kiểm chứng

```bash
# Frontend (dùng bun; luôn dùng `bun run test` để gọi Vitest, KHÔNG gõ `bun test`)
cd frontend
bun install
bun run test                     # Vitest: 21 tệp, 115 test
bun run build                    # tsc --noEmit + build chat (dist/) + admin (dist-admin/)
bun run mock                     # Mock SSE server trên cổng 8001
bun run dev                      # Chat SPA (5173), proxy /api → API_TARGET (mặc định 127.0.0.1:8000)
bun run dev -- --mode admin      # Admin SPA (58081)

# Corpus integrity
cd corpus_v2 && sha256sum -c MANIFEST.sha256

# Backend (từ P1, dùng uv)
cd backend
uv run load-corpus               # nạp corpus_v2 vào PostgreSQL (thêm --force để nạp lại)
uv run uvicorn --factory traffic_law_chatbot.api:create_app --reload
uv run ruff check
uv run pytest                    # mặc định -m "not live"; cần TEST_DATABASE_URL (PG từ deploy/docker-compose.dev.yml)
uv run pytest -m live            # tuỳ chọn, gọi OpenRouter thật, cần OPENROUTER_API_KEY

# Embedding Service (từ P2, dùng uv)
cd embedding-service
uv run fetch-model               # tải 3 artifact ONNX rev dea33aa1 + kiểm SHA-256
uv run uvicorn --factory embedding_service.api:create_app --port 8002
uv run ruff check
uv run pytest                    # mặc định -m "not model_gate" (0.16s, không cần model 2,3 GB)
uv run pytest -m model_gate      # cổng cosine >= 0.995 trên model FP32 thật vs corpus_v2/embeddings/chunks.npy
```

Quy ước kiểm thử và cấu hình theo [ADR-0009](docs/adr/0009-backend-v1-foundations.md):
- **Test PostgreSQL**: dùng image `pgvector/pgvector:0.8.7-pg17` (`deploy/docker-compose.dev.yml`); fixture phiên tạo DB sạch từ `TEST_DATABASE_URL` → `alembic upgrade head` → drop khi xong; thiếu `TEST_DATABASE_URL` phải báo lỗi (không `skip`).
- **Test provider ngoài (3 lớp)**: (1) Port `Protocol` (`DecisionClient`, `LLMClient`, `EmbeddingClient`) + bản Fake tất định tiêm qua `create_app(...)`; (2) test HTTP adapter bằng `respx` với fixture đã lọc bí mật ở `backend/tests/fixtures/openrouter/`; (3) `@pytest.mark.live` loại khỏi mặc định và CI.
- **Cấu hình**: biến env khớp `.env.example`; tham số hành vi/ablation nằm trong `backend/config/pipeline.toml` (`PIPELINE_CONFIG`); hằng số hợp đồng khoá trong code.
