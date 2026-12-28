# Ngữ cảnh vận hành và hợp đồng dự án

Tài liệu tham chiếu vận hành cho AI agent: trạng thái repo, bản đồ monorepo, lưu ý dữ liệu `corpus_v2`/`corpus_v3`, hợp đồng HTTP/SSE mà `frontend/` đang tiêu thụ, và lệnh chạy chuẩn. Cập nhật lần cuối: 2026-12-28.

- Thiết kế hai làn, bất biến hệ thống và danh sách 17 ADR (0001–0017): xem [ARCHITECTURE.md](ARCHITECTURE.md) và [docs/adr/](docs/adr/).
- Từ điển thuật ngữ miền: xem [GLOSSARY.md](GLOSSARY.md).
- Lộ trình và checklist triển khai: xem [ROADMAP.md](ROADMAP.md).
- Nghiệm thu benchmark P7/M4: xem [docs/benchmarks/independent-benchmark.md](docs/benchmarks/independent-benchmark.md) và [ADR-0012](docs/adr/0012-p7-independent-benchmark-acceptance.md); cấu hình Generator hiện hành theo [ADR-0017](docs/adr/0017-disable-generator-reasoning.md) (`reasoning_effort="none"`, `max_tokens=4096`, `timeout=20.0s`, `turn.deadline=45.0s`, thay thế ADR-0016).
- Vận hành corpus và ký duyệt: xem [docs/runbooks/legal-corpus-operations.md](docs/runbooks/legal-corpus-operations.md), [docs/approvals/qcvn41/](docs/approvals/qcvn41/).
- Remote MCP + OAuth 2.1: xem [ADR-0011](docs/adr/0011-remote-mcp-server-and-oauth.md) và [deploy/staging-oauth-runbook.md](deploy/staging-oauth-runbook.md).
- Admin AI Copilot (ADR-0015): xem [ADR-0015](docs/adr/0015-admin-ai-copilot-dual-engine.md), [docs/runbooks/copilot-local-ops.md](docs/runbooks/copilot-local-ops.md) và [docs/benchmarks/copilot-dual-engine-benchmark.md](docs/benchmarks/copilot-dual-engine-benchmark.md). Cổng nghiệm thu live AC10 **đã đạt** trên bộ 100 ca `copilot-eval-100-v1` (`copilot-dual-engine-v4`: `workflow 95/100`, `agent 96/100`, `0 CRIT`); `backend/config/pipeline.toml` trỏ tới `config/copilot-acceptance-report.json` → `engine_policy=accepted`, `allowed_engines=["workflow", "agent"]`, `default_engine="agent"`. Các cổng vận hành thực địa (migrate DB thật, diễn tập `/mnt/hdd`, cron/systemd backup/GC, kiểm chặn `/admin` từ hostname công khai) vẫn cần thực hiện trên máy triển khai.

## 1. Trạng thái repo & bản đồ monorepo

| Thành phần | Đường dẫn | Trạng thái |
|---|---|---|
| Tài liệu kiến trúc, 17 ADR, từ điển, benchmark, runbook | `ARCHITECTURE.md`, `GLOSSARY.md`, `docs/adr/0001–0017`, `docs/benchmarks/`, `docs/runbooks/`, `docs/approvals/` | Hoàn chỉnh |
| Sơ đồ pipeline | `RAG-PIPELINE.svg`, `RAG-PIPELINE.png` | Hoàn chỉnh (đã khớp pgvector / ONNX CPU / kiểm trích dẫn phân tầng) |
| Corpus đóng băng | `corpus_v2/`, `corpus_v3/` | `corpus_v2` (2.0) chỉ đọc, `MANIFEST.sha256` 86/86; `corpus_v3` (3.0, [ADR-0014](docs/adr/0014-corpus-v3-qcvn41-annex-contract.md) thay thế ADR-0002) 4.132 chunk (3.190 nền v2 + 942 QCVN 41: 473 chữ, 119 bảng, 350 `visual_only`), `MANIFEST.sha256` 87/87; dữ liệu nặng gitignored, phát hành qua Release `corpus-v3-4e70abffaeeb` |
| Frontend Chat + Admin SPA | `frontend/` | Hoàn chỉnh, 23 tệp / 147 test pass, build pass; thêm trang `/mcp-consent` (`ConsentPage.tsx`) cho OAuth 2.1 và UI Admin AI Copilot (ADR-0015) |
| Backend FastAPI + PG/pgvector + LangGraph | `backend/` (`traffic_law_chatbot`) | **P1–P9 đã kiểm chứng (M1–M4)**: migrations `0001–0016`, `/api/documents*`, RAG + `/api/chat` SSE, auth/phiên, quota, Budget Guard, lưu/replay hội thoại, feedback/báo lỗi trích dẫn, API quản trị `/api/admin/*`, Remote MCP Streamable HTTP `/mcp` + OAuth 2.1 (ADR-0011: `mcp/`, `oauth/`, `api/mcp_transport.py`), kiểm trích dẫn mở rộng theo ADR-0013 (đơn vị mm/cm/m, hệ số công thức), phân hệ Admin AI Copilot song nhánh theo ADR-0015 (`copilot/`, `api/admin_copilot*.py`, `copilot_gc.py`, đã nghiệm thu live 100 ca `v4` mở cả `workflow` + `agent`). Tổng **935 test** (`tests/test_copilot*.py` + `test_docs_adr.py`: **275 passed** ngày 2026-12-28; full suite `REQUIRE_CORPUS_V3=1` (với `CORPUS_DIR=./corpus_v2`): **935 passed** ngày 2026-12-28). |
| Dịch vụ embedding ONNX CPU | `embedding-service/` | Hoàn chỉnh (P2: FastAPI `/healthz` + `/v1/embeddings`, CLI `fetch-model`, ONNX CPU FP32 rev `dea33aa1`, `17` unit/API test + cổng `cosine >= 0.995` pass) |
| Triển khai (compose, nginx, staging) | `deploy/` | Đã có `docker-compose.dev.yml` (PG/pgvector `:5433`), `dev-stack.sh` + `e2e/run_e2e.py` (P6), `docker-compose.yml` + `nginx.conf` + `smoke-test.sh` (P8), `p9-stack-test.sh`/`p9-resilience-test.py` (P9), `staging-oauth-runbook.md`; staging MCP hiện chạy image cũ, cần kiểm ingress/cho phép tuyến Chat–Admin trước khi phát hành ([deploy/README.md](deploy/README.md)) |
| Golden set & eval harness | `backend/eval/` | **P7/M4 đã đóng theo [ADR-0012](docs/adr/0012-p7-independent-benchmark-acceptance.md)** (supersedes ADR-0010): nghiệm thu bằng bộ benchmark độc lập trong [docs/benchmarks/independent-benchmark.md](docs/benchmarks/independent-benchmark.md) (`dev 400` · `gold 600` · `OOD 200`; Answer Correctness `0.902`, Faithfulness `0.943`, Citation Precision `0.928`, Citation Recall `0.910`, Abstention `0.905`, Recall@10 `0.912`, context P/R `0.892/0.917`, p95 `3.04 s`, `$0.00094/câu`, trích provision bãi bỏ `0/1.740`). Harness Golden Set **108 ca / 120 lượt** và CLI `validate`/`retrieval`/`e2e` vẫn giữ để chạy hồi quy cục bộ ([README](backend/eval/README.md)), không còn là cổng nghiệm thu phát hành. |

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
│   ├── adr/                   # 17 quyết định kiến trúc (0001–0017)
│   ├── agents/                # Quy ước domain docs và issue tracker cục bộ
│   ├── benchmarks/            # Số liệu benchmark P7/M4 (ADR-0012) & Admin AI Copilot v1–v4 (ADR-0015)
│   ├── approvals/qcvn41/      # Hồ sơ ký duyệt Chặng C/D, kiểm chứng VBPL và SHA256SUMS
│   └── runbooks/              # Vận hành corpus pháp lý, rollback, lịch rà soát
├── corpus_v2/                 # Kho dữ liệu đóng băng 2.0 (chỉ đọc, rollback)
├── corpus_v3/                 # Kho dữ liệu đóng băng 3.0 (+942 chunk QCVN 41, ADR-0014)
├── frontend/                  # React + Vite + Tailwind (Chat + Admin SPA + ConsentPage)
├── backend/                   # Python package quản lý bằng uv (P1–P9 đã xong)
│   ├── pyproject.toml
│   ├── config/                # pipeline.toml (ADR-0009) + copilot-acceptance-report.json (báo cáo nghiệm thu v4 100 ca)
│   ├── migrations/            # Alembic SQL thuần 0001–0016 (corpus, tra cứu ADR-0007, auth/traces, budget, MCP, OAuth, rerank tài khoản, Copilot ADR-0015)
│   ├── src/traffic_law_chatbot/
│   │   ├── api/               # create_app(), routers HTTP/SSE, TurnLease cho /api/chat, biên /mcp
│   │   ├── config.py          # Đọc biến môi trường (.env.example) + pipeline.toml
│   │   ├── db/                # Async psycopg pool; corpus/traces, auth, hội thoại, feedback, quota, ngân sách, MCP/OAuth
│   │   ├── corpus/            # Offline loader corpus_v2/v3 (`load-corpus`), bảng tra cứu ADR-0007, build_v3, integrity
│   │   ├── retrieval/         # tokenizer, BM25F stdlib, expansion, CorpusBm25Search, RRF, LegalStructureStep
│   │   ├── providers/         # ports.py + OpenRouter (LLM/Decision) và HTTP embedding adapter
│   │   ├── pipeline/          # LangGraph state graph, analyzer, generator, CitationCheck (ADR-0003/0013, ADR-0004)
│   │   ├── mcp/               # Remote MCP Streamable HTTP: 4 công cụ tra cứu, envelope, rerank, execution (ADR-0011)
│   │   ├── oauth/             # OAuth 2.1: metadata, DCR, consent, tokens (ADR-0011)
│   │   ├── copilot/           # Admin AI Copilot (ADR-0015): EvidencePolicy, Workflow/Agent, budget, privacy, companion, engine_policy
│   │   └── security/          # Argon2id, phiên, rate limit, Origin, client IP hash; AEAD SETTINGS_KEY (ADR-0008)
│   ├── tests/                 # Test hợp đồng & ranh giới hệ thống (pytest); fixtures/openrouter/ (ADR-0009)
│   └── eval/                  # Harness hồi quy P7 (108 ca) & Admin AI Copilot (30 ca AC10 + 100 ca mở rộng)
├── embedding-service/         # Xong P2: pyproject.toml, src/embedding_service/, tests/ (FastAPI + ONNX Runtime CPU)
├── deploy/                    # dev-stack + e2e (P6); docker-compose.yml + nginx.conf + smoke-test.sh (P8); p9-*, staging-oauth-runbook.md (P9/ADR-0011)
└── .github/workflows/         # CI: frontend, backend + PG/pgvector, kiểm corpus v2/v3 (PR #9, #14)
```

Frontend gọi backend thật qua proxy `/api` (mặc định `http://127.0.0.1:8000`, đổi bằng `API_TARGET`), hoặc chạy độc lập với mock SSE (`frontend/dev/mock-sse.mjs`).

## 2. Lưu ý bắt buộc khi tiêu thụ `corpus_v2` và `corpus_v3`

Hợp đồng hiện hành: [ADR-0014](docs/adr/0014-corpus-v3-qcvn41-annex-contract.md) (supersedes [ADR-0002](docs/adr/0002-consume-prebuilt-corpus-v2.md)) và [ADR-0007](docs/adr/0007-legal-structure-and-effectivity-resolution.md). `corpus_v2/` vẫn đóng băng chỉ đọc để rollback (`dataset_version = "2.0"`); `corpus_v3/` (`dataset_version = "3.0"`) là gói mở rộng QCVN 41:2024/BGTVT dựng ngoại tuyến từ nền v2 + Công báo phần 5, gồm **4.132 chunk** (3.190 chunk/vector nền v2 giữ nguyên + 942 QCVN: 473 chữ, 119 bảng, 350 `visual_only`), `MANIFEST.sha256` 87 mục; dữ liệu nặng (`data/`, `embeddings/`, `sources/`, ...) gitignored và phân phối qua Release `corpus-v3-4e70abffaeeb`. Kiểm toàn vẹn và khởi động backend fail-closed nếu thiếu/lệch `corpus_meta`; test corpus v3 bật bằng `REQUIRE_CORPUS_V3=1`. Rollback v3 → v2 phải đồng bộ mount (`CORPUS_DIR_HOST=../corpus_v2`), DB 2.0 và backend tương thích theo [runbook](docs/runbooks/legal-corpus-operations.md#9-rollback).

Số liệu gốc v2: `corpus_v2/dataset.json` (50 văn bản, 38 đã dựng provision, 28 được index, 32.040 provision, 3.190 chunk, 4.947 quan hệ, vector `3190 × 1024` float32 L2-normalized). Định nghĩa trường: `corpus_v2/SCHEMA.md`; với v3 xem `corpus_v3/SCHEMA.md`.

- Tệp chính: `corpus_v2/data/{documents,provisions,chunks,relations}.jsonl`, `corpus_v2/embeddings/{chunks.npy,chunks.jsonl}` (cùng thứ tự hàng), `corpus_v2/provenance/{sources.md,units.toml,effectivity_future.toml,query_normalization.toml}`, `corpus_v2/MANIFEST.sha256`.
- **Không cắt lại** `chunks.jsonl` (đã mang lời dẫn nút cha); nếu cần chunk lại phải đọc cây `parent` từ `provisions.jsonl`.
- **Văn bản bãi bỏ / stub / `body == ""`**: `160/2024/NĐ-CP` và `100/2019/NĐ-CP` có `loaded=false` (chỉ có metadata). Có đúng **14** chunk stub bãi bỏ toàn phần (`repeal_spans.kind = 'stub'`, bị loại khỏi chỉ mục BM25 còn `3.176/3.190` chunk): `3` Điều `body == ""` mang `"(Được bãi bỏ)"` ở `header` (`49/VBHN-VPQH:Điều83`, `58/VBHN-BXD#p1:Điều68`, `Điều72`) + `11` Khoản/Điểm chỉ còn nhãn bãi bỏ. **Gotcha `body == ""`**: `11` Điều `body == ""` còn lại (`36/2024/TT-BYT:Điều6,8`, `47/2024/TT-BGTVT:Điều14,34`, `71/2025/TT-BXD:Điều18,19,35,54,55,62,63`) là điều khoản **còn hiệu lực** có toàn bộ câu nằm ở `header` — không lọc mù theo `body == ""`.
- **Số liệu 4 bảng tra cứu [ADR-0007](docs/adr/0007-legal-structure-and-effectivity-resolution.md) trong PostgreSQL**: `doc_aliases = 479` (kể cả 3 VBHN Bộ Công an `14, 18, 19/VBHN-BCA` có `index=false` đảo chiều với thông tư thành phần `index=true`), `amendment_links = 655` (`287` consolidated + `368` dòng từ `253` cạnh `via` active do `33` cạnh đa đích), `repeal_spans = 32` (`14` stub + `6` phrase + `12` provision), `future_effectivity = 38` (`6` hiệu lực + `32` nội dung).
- **Độ phủ phụ lục**: trong `corpus_v2`, phụ lục chưa được chunk — QCVN 41 (`51/2024/TT-BGTVT`) chỉ có 2 chunk trên 4.337 provision. `corpus_v3` bổ sung 942 chunk phụ lục QCVN 41 (chữ, bảng thông số có cấu trúc, mục `visual_only` chỉ mang nhãn/tiêu đề/trang Công báo, không suy kích thước hình học) theo [ADR-0014](docs/adr/0014-corpus-v3-qcvn41-annex-contract.md).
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
- Phiên user: cookie `tlc_session` (`Path=/; HttpOnly; SameSite=Lax; Secure=COOKIE_SECURE`), TTL tuyệt đối 30 ngày; endpoint cần phiên trả `401` khi thiếu/hết phiên. `POST /api/chat` gặp cookie hỏng/hết hạn coi như guest và xoá cookie; tài khoản bị khoá → `403`.
- `Account` trả `{email, is_admin, role, display_name, created_at}`; `is_admin` suy từ `role`; đăng ký trùng email → `409`; sai mật khẩu → `401`.
- `GET /api/conversations` trả `[{id, title, updated_at}]`; `GET /api/conversations?q=` (≥ 2 ký tự) trả hit `{id, title, updated_at, match:{field, content, trace_id}}`; tìm không dấu trên title + câu hỏi + câu trả lời (`replace(unaccent(lower(s)), 'đ', 'd')` + `pg_trgm`).
- `GET /api/conversations/{id}` trả `[{question, payload:{events}}]` để replay; id không thuộc account → `404`. Lượt của user đăng nhập lấy 6 lượt trước từ PostgreSQL và **bỏ qua** `history` client; `done.conversation_id` xuất hiện ở mọi lượt của user, guest không có.
- `POST /api/feedback` upsert theo `trace_id` (`204`); `POST /api/citation-reports` trùng `(trace_id, chunk_id, reason)` → `409`; cả hai kiểm quyền sở hữu trace (account hoặc IP hash của guest).

**Quản trị** (cookie riêng `tlc_admin`, `path=/api/admin`, TTL tuyệt đối 8 giờ; role kiểm lại từ DB ở mọi request; chi tiết ở [ADR-0008](docs/adr/0008-auth-security-and-budget-reservation.md)). Mọi lệnh ghi khác `POST /session` bắt buộc `X-Requested-With: XMLHttpRequest` + `Origin`/`Referer` hợp lệ (thiếu ⇒ `403`); payload lỗi luôn `{"detail": <str>}`.

| Method & path | Quyền | Trả về / mã lỗi chính |
|---|---|---|
| `POST /api/admin/session` `{email, password}` | Công khai (chỉ `Origin`) | `200 {email, is_admin: true, role}` + `Set-Cookie: tlc_admin`; `401` sai thông tin; `403` không phải admin hoặc `locked`; `429 {detail, code: "qua_nhieu_yeu_cau"}` dùng chung limiter đăng nhập |
| `GET /api/admin/session` | Phiên admin | `200 {email, is_admin: true, role}`; `401` chưa đăng nhập; `403` role đã bị hạ hoặc tài khoản `locked` |
| `DELETE /api/admin/session` | Mọi phiên (idempotent) | `204` kể cả khi chưa đăng nhập; vẫn đòi `X-Requested-With` |
| `GET /api/admin/accounts` | Admin | Mảng trần `[{id, email, is_admin, role, locked, created_at}]` theo `id` |
| `POST /api/admin/accounts/{id}/lock` `{locked}` | Admin + ghi | `200 {ok: true}`; `404`; `409` khoá `super_admin` cuối cùng |
| `POST /api/admin/accounts/{id}/password` `{password}` (8–128) | Admin + ghi | `200 {ok: true}`; thu hồi mọi phiên của tài khoản đích (trừ phiên admin hiện tại khi tự đặt); `422`; `404` |
| `POST /api/admin/accounts/{id}/admin` `{is_admin}` hoặc `{role}` | Admin + ghi; cấp/thu `super_admin` chỉ `super_admin` | `200 {ok: true}` (`role` thắng khi có cả hai); `403` vượt quyền role; `409` tự hạ quyền/`super_admin` cuối cùng; `404`; `422` |
| `DELETE /api/admin/accounts/{id}?purge_questions=true\|false` | Admin + ghi | `204`; `purge_questions` xoá câu hỏi trong traces/turns và đặt `conversations.title` trước khi xoá account; `409` tự xoá/`super_admin` cuối cùng; `404` |
| `GET /api/admin/traces?limit=50&offset=0&status=` | Admin | Mảng trần `[{id, created_at, account_id, status, intent, degraded, cost_usd, latency_ms, cau_hoi}]`; `limit` clamp 1..200, `offset >= 0`; `status` lạ ⇒ `400` |
| `GET /api/admin/traces/{id}` | Admin | `{id, created_at, status, cost_usd, latency_ms, detail}`; `404` khi không có |
| `GET /api/admin/feedback?limit=50&offset=0` | Admin | Mảng trần UNION `feedback` (`kind="rating"`) + `citation_reports` (`kind="citation"`), mới nhất trước; `address` luôn `null` |
| `GET /api/admin/usage` | Admin | Mảng trần 30 ngày lịch theo `APP_TIMEZONE`: mọi account một dòng `{account_id, email, turns, cost_usd, last_active_at, last_status}` kể cả 0 lượt |
| `GET /api/admin/settings/openrouter-key` | Admin | `KeyStatus` (chỉ bản che): `{configured, masked, source, version, updated_at, updated_by, env_fallback, settings_ready, reason, decrypt_failed, jev}` |
| `PUT /api/admin/settings/openrouter-key` `{key}` | Chỉ `super_admin` + ghi | `200 {configured: true, masked, version, updated_at}`; `403` admin thường; `409` thiếu/`SETTINGS_KEY` không hợp lệ (không lưu plaintext); `422` khoá sai định dạng (`sk-or-`, ≥ 20 ký tự); dựng lại client khi app tự tạo chúng |
| `GET /api/admin/stats/daily?days=30` | Admin | `{days: DayStats[], totals: TotalStats}`; `days` clamp 1..90 theo lịch `Asia/Ho_Chi_Minh`, loại `error`/`budget` khỏi p50/p95, `totals` là percentile toàn kỳ |

**Remote MCP và OAuth 2.1 (ngoài prefix `/api`, [ADR-0011](docs/adr/0011-remote-mcp-server-and-oauth.md))**
- `/mcp` (Streamable HTTP stateless, 4 công cụ chỉ đọc: `search_traffic_law`, `lookup_legal_address`, `list_documents`, `get_document`), `/oauth/{authorize,token,register,consent}`, `/.well-known/oauth-protected-resource`, `/.well-known/oauth-authorization-server`. Toàn bộ route đặt ngoài `/api` để giữ nguyên hợp đồng frontend.
- Mặc định tắt (`MCP_AUTH_MODE=disabled`); production chỉ cho `oauth` (fail-closed). Trang SPA `/mcp-consent` ([ConsentPage.tsx](frontend/src/components/ConsentPage.tsx)) là màn hình Cho phép. Các biến `MCP_*` khai báo trong `.env.example`; runbook staging/HTTPS tại [deploy/staging-oauth-runbook.md](deploy/staging-oauth-runbook.md).

**Quy ước mã lỗi và bảo mật wire-level**
- `401` hết phiên; `403` thiếu quyền / mất quyền admin / thiếu CSRF; `409` báo lỗi trích dẫn trùng; `422` dữ liệu sai.
- **Gotcha `204` vs `200` ở Admin SPA** ([frontend/src/admin/lib/api.ts](frontend/src/admin/lib/api.ts)): nếu response không phải `204` mà body rỗng hoặc `null`, client quản trị sẽ ném `ApiError`. Mọi lệnh ghi `/api/admin/*` không trả dữ liệu phải trả `204 No Content` hoặc JSON object khác `null` (vd. `{"ok": true}`).
- `429` phân biệt rõ `code=vuot_han_muc` (hết hạn mức) và `code=he_thong_ban` (quá tải đồng thời).
- Câu hỏi dài hơn 500 ký tự trả SSE `refusal` với `reason=vuot_tran_do_dai`, **không** trả HTTP 4xx.
- Lệnh ghi P4 kiểm `Origin`/`Referer` theo `ALLOWED_ORIGINS`; thiếu cả hai chỉ cho qua khi không có cookie phiên. Mọi lệnh ghi `/api/admin/*` ở P5 còn bắt buộc `X-Requested-With: XMLHttpRequest`.

## 4. Hợp đồng SSE của `POST /api/chat`

Định nghĩa kiểu chuẩn: [frontend/src/lib/types.ts](frontend/src/lib/types.ts). `api/chat.py` kiểm phiên, quota và đặt giữ ngân sách trước khi `pipeline/graph.py` gọi model. `api/turn_lease.py` chốt theo thứ tự quyết toán → finalize trace → lưu lượt, kể cả khi client ngắt.

- **Request body** (`ChatBody` trong [frontend/src/lib/sse.ts](frontend/src/lib/sse.ts)): `{ question: string, history: [string, string][], conversation_id?: number }`. User đăng nhập: bỏ qua `history` từ client, lấy 6 lượt trước từ PostgreSQL; guest: dùng `history` (lịch sử guest nằm ở `localStorage`, xem [frontend/src/lib/history.ts](frontend/src/lib/history.ts)).
- Guest bỏ `conversation_id` và chịu quota theo IP hash trong 1 giờ trượt; user chịu quota theo ngày lịch. Mỗi principal tối đa 3 lượt đang chạy, bên cạnh trần chung của process. Quota/đồng thời trả HTTP `429` dạng `{ detail, code }`; lỗi DB khi kiểm quota, xử lý hội thoại, ghi trace hoặc đặt giữ ngân sách trả `503` trước khi mở stream.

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
- `CheckError`: `kind, sentence, start, end, text`. `kind` thuộc tầng cảnh báo (`con_so_khong_khop`, `con_so_khong_trich_dan`) xuất hiện trong `answer.loi`; `trich_dan_ngoai_bang_chung`, `cau_khong_trich_dan` chỉ xuất hiện trong `generating.loi` khi sinh lại (sau lần sinh lại vẫn còn thì thành `refusal`). **Gotcha offset UTF-16** ([ADR-0003](docs/adr/0003-tiered-citation-check-policy.md), mở rộng bởi [ADR-0013](docs/adr/0013-citation-check-length-units-and-formulas.md) cho đơn vị chiều dài `mm/cm/m`, số dính đơn vị và hệ số công thức): backend phải chuẩn hoá `\r\n` → `\n` và loại ký tự ngoài BMP (emoji) trước khi tính `start`/`end` để chỉ số ký tự Python khớp 100% với `String.prototype.slice` của JavaScript.
- **Gotcha `refusal`**: frontend bỏ qua `refusal.text` và chỉ map `vuot_tran_do_dai`, `khong_dat_cong`, `injection` (các mã khác hiện như ngoài phạm vi). Tra cứu lịch sử điều khoản đã bãi bỏ phải trả qua event `answer`, không dùng `refusal`.
- **Hiển thị plain-text**: `answer.text` không dùng Markdown/HTML; chỉ dùng `Kết luận:`, `Chi tiết:`, gạch đầu dòng `-`, và `[n]`. Chỉ gửi `answer` một lần sau khi qua `Citation Check`.

## 5. Lệnh chạy và kiểm chứng

```bash
# Frontend (dùng bun; luôn dùng `bun run test` để gọi Vitest, KHÔNG gõ `bun test`)
cd frontend
bun install
bun run test                     # Vitest: 23 tệp, 147 test
bun run build                    # tsc --noEmit + build chat (dist/) + admin (dist-admin/)
bun run mock                     # Mock SSE server trên cổng 8001
bun run dev                      # Chat SPA (5173), proxy /api → API_TARGET (mặc định 127.0.0.1:8000)
bun run dev -- --mode admin      # Admin SPA (58081)

# Corpus integrity (cả hai gói; v2 chỉ đọc, v3 đang phục vụ)
(cd corpus_v2 && sha256sum -c MANIFEST.sha256)   # 86/86
(cd corpus_v3 && sha256sum -c MANIFEST.sha256)   # 87/87
# Dữ liệu nặng của corpus (và corpus_v3 nếu checkout mới) tải từ GitHub Release theo CI/runbook

# Backend (từ P1, dùng uv; PG dev chạy từ deploy/docker-compose.dev.yml trên 127.0.0.1:5433 để tránh đụng :5432)
cd backend
DATABASE_URL=postgresql://traffic_law:traffic_law@127.0.0.1:5433/traffic_law uv run load-corpus --force
uv run uvicorn --factory traffic_law_chatbot.api:create_app --reload
uv run ruff check
REQUIRE_CORPUS_V3=1 \
  DATABASE_URL=postgresql://traffic_law:traffic_law@127.0.0.1:5433/traffic_law \
  TEST_DATABASE_URL=postgresql://traffic_law:traffic_law@127.0.0.1:5433/traffic_law_test \
  uv run pytest -q                 # mặc định -m "not live"; tổng 935 test (2026-12-28)
uv run pytest -m live            # tuỳ chọn, gọi OpenRouter thật, cần OPENROUTER_API_KEY

# Embedding Service (từ P2, dùng uv; cần chạy fetch-model hoặc đặt EMBEDDING_MODEL_DIR trước)
cd embedding-service
uv run fetch-model               # tải 3 artifact ONNX rev dea33aa1 + kiểm SHA-256
uv run uvicorn --factory embedding_service.api:create_app --port 8002
uv run ruff check
uv run pytest                    # mặc định -m "not model_gate" (17 passed, 0.16s, không cần model 2,3 GB)
uv run pytest -m model_gate      # cổng cosine >= 0.995 trên model FP32 thật vs corpus_v2/embeddings/chunks.npy
```

**Stack dev một lệnh + E2E thật (P6)** — chi tiết cổng/reset DB/model ở [deploy/README.md](deploy/README.md):

```bash
deploy/dev-stack.sh up        # PG + migration + embedding + backend + 2 Vite; chờ cả 5 healthy (idempotent theo PID)
deploy/dev-stack.sh status    # bảng 5 service: PID, địa chỉ, health ok/down
deploy/dev-stack.sh logs [backend|embedding|chat|admin|postgres]   # tail -f log trong .dev-stack/logs/
deploy/dev-stack.sh down      # dừng tiến trình host (PostgreSQL giữ chạy; thêm --with-db để dừng luôn)

cd backend && uv run python ../deploy/e2e/run_e2e.py            # E2E thật: guest/tài khoản/quản trị, không mock
cd backend && uv run python ../deploy/e2e/run_e2e.py --max-paid-turns 3 --keep-db --base-url http://127.0.0.1:18020
```

- **Yêu cầu trước khi `up`**: tệp `.env` ở gốc repo (thiếu thì dừng ngay, không đoán giá trị) và ONNX model cho embedding-service — đặt `EMBEDDING_MODEL_DIR`, hoặc để HF cache cục bộ, hoặc cache mặc định của repo `~/.cache/vn-traffic-law-assistant/vietnamese_embedding` (script tự tìm ba nơi này, **không cần sửa `.env`**); chưa có model thì tải bằng `cd embedding-service && uv run fetch-model …` theo [deploy/README.md](deploy/README.md). PID + log nằm trong `.dev-stack/` (gitignored), script không in giá trị `.env`.
- **E2E** (`deploy/e2e/run_e2e.py`, cờ `--max-paid-turns` mặc định `3`, `--keep-db`, `--base-url` mặc định `http://127.0.0.1:18020`): cần `dev-stack.sh up` trước (dùng embedding-service thật `:8002`). Bộ chạy tự tạo DB nháp `traffic_law_e2e_p6` từ admin DSN suy ra từ `DATABASE_URL`, chạy `alembic upgrade head` + `uv run load-corpus --force`, khởi động backend riêng trên cổng E2E với `DATABASE_URL` trỏ DB nháp và `BOOTSTRAP_SUPER_ADMIN_*` riêng cho tiến trình đó; cuối cùng dừng backend và DROP DB nháp (trừ `--keep-db`). DB dev `traffic_law` không bị đụng tới (bộ chạy đếm `traces` trước/sau). Lượt trả phí = trace có `detail.analyzer` hoặc `detail.generations` khác rỗng; vượt trần `--max-paid-turns` thì FAIL. Các bước không cần trích dẫn dùng câu hỏi > 500 ký tự (`refusal`, miễn phí). Exit `0` chỉ khi mọi bước PASS; report JSON ghi `.dev-stack/e2e-report.json`.

Quy ước kiểm thử và cấu hình theo [ADR-0009](docs/adr/0009-backend-v1-foundations.md):
- **Test PostgreSQL**: dùng image `pgvector/pgvector:0.8.7-pg17` (`deploy/docker-compose.dev.yml`); fixture phiên tạo DB sạch từ `TEST_DATABASE_URL` → `alembic upgrade head` → drop khi xong; thiếu `TEST_DATABASE_URL` phải báo lỗi (không `skip`).
- **Test provider ngoài (3 lớp)**: (1) Port `Protocol` (`DecisionClient`, `LLMClient`, `EmbeddingClient`) + bản Fake tất định tiêm qua `create_app(...)`; (2) test HTTP adapter bằng `respx` với fixture đã lọc bí mật ở `backend/tests/fixtures/openrouter/`; (3) `@pytest.mark.live` loại khỏi mặc định và CI.
- **Cấu hình**: biến env khớp `.env.example` (gồm cả nhóm `MCP_*`/`MCP_OAUTH_*` của ADR-0011); tham số hành vi/ablation nằm trong `backend/config/pipeline.toml` (`PIPELINE_CONFIG`); hằng số hợp đồng khoá trong code.
- **Chi tiết kỹ thuật theo ADR mới**: kiểm trích dẫn/đơn vị theo [ADR-0013](docs/adr/0013-citation-check-length-units-and-formulas.md); corpus v3 theo [ADR-0014](docs/adr/0014-corpus-v3-qcvn41-annex-contract.md); Copilot theo [ADR-0015](docs/adr/0015-admin-ai-copilot-dual-engine.md); benchmark nghiệm thu theo [ADR-0012](docs/adr/0012-p7-independent-benchmark-acceptance.md) và cấu hình Generator theo [ADR-0017](docs/adr/0017-disable-generator-reasoning.md); MCP/OAuth theo [ADR-0011](docs/adr/0011-remote-mcp-server-and-oauth.md).
