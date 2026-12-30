# Lộ trình và checklist triển khai

Nguồn sự thật duy nhất về tiến độ từ trạng thái hiện tại đến phát hành. Đánh dấu `[x]` ngay khi hoàn thành và ghi kèm bằng chứng kiểm chứng (lệnh/test/artefact) dưới mục đó.

Quy ước trạng thái: `[ ]` chưa làm · `[~]` đang làm · `[x]` xong.

Tài liệu tham chiếu: [AGENTS.md](AGENTS.md) · [ARCHITECTURE.md](ARCHITECTURE.md) · [CONTEXT.md](CONTEXT.md) · [GLOSSARY.md](GLOSSARY.md) · [docs/adr/](docs/adr/) · [HANDOFF.md](HANDOFF.md)

## Mốc phát hành (Milestones)

| Mốc | Gồm | Giá trị kiểm chứng |
|---|---|---|
| **M0 — Nền tảng** | P0 | Kiến trúc, 9 ADR, `corpus_v2`, Frontend Chat + Admin pass test/build (đã đạt) |
| **M1 — Walking skeleton** | Spikes + P1 + P2 + P3 | Một câu hỏi đi hết pipeline RAG thật qua `/api/chat` SSE + kiểm trích dẫn (đã đạt) |
| **M2 — Sản phẩm dùng được** | P4 | Auth, hội thoại lưu/replay, hạn mức, Budget Guard nguyên tử, feedback & báo lỗi (đã đạt) |
| **M3 — Vận hành được** | P5 + P6 | Admin SPA chạy backend thật, E2E sạch không mock (đã kiểm chứng P6) |
| **M4 — Phát hành** | P7 + P8 + P9 | Nghiệm thu theo [ADR-0012](docs/adr/0012-p7-independent-benchmark-acceptance.md) (lịch sử; cấu hình Generator hiện theo [ADR-0017](docs/adr/0017-disable-generator-reasoning.md)) và [independent-benchmark.md](docs/benchmarks/independent-benchmark.md) (cổng nhị phân `Trích provision đã bãi bỏ = 0`), Docker Compose + gia cố (**đã đạt**) |

> **Rà soát docs 2026-12-09**: đối chiếu checklist với code/artefact/git tại `master` (`2c07a9e`, đã merge PR #6) và chạy lại kiểm chứng — backend `ruff` sạch + **348 passed**, frontend **116 passed**, embedding-service **17 passed** (+1 deselected `model_gate`), `corpus_v2` **86/86**. Kết quả tại mốc đó: P4-02 đóng tick (xem mục P4); P7–P9 và 2 backlog khi đó chưa có artefact.

---

## P0 — Nền tảng tài liệu, dữ liệu và giao diện (ĐÃ XONG)

- [x] P0-01 Kiến trúc hệ thống, từ điển miền, 9 ADR (`ARCHITECTURE.md`, `GLOSSARY.md`, `docs/adr/0001-0009`).
- [x] P0-02 Sơ đồ pipeline khớp thiết kế cuối (`RAG-PIPELINE.svg`, `RAG-PIPELINE.png`).
- [x] P0-03 Corpus v2 đóng gói và kiểm toàn vẹn (`cd corpus_v2 && sha256sum -c MANIFEST.sha256` pass).
- [x] P0-04 Frontend Chat + Admin SPA (`cd frontend && bun run test && bun run build` → 21 tệp / 115 test pass).
- [x] P0-05 Cấu hình AI agent và tài liệu vận hành (`AGENTS.md`, `CONTEXT.md`, `ROADMAP.md`, `HANDOFF.md`, `.env.example`, `docs/agents/`).

---

## Spikes — Kiểm chứng kỹ thuật trước khi dựng đầy đủ

Chạy nhanh trước hoặc song song P1 để khoá rủi ro ngoại vi trước khi viết code sản phẩm. Phụ thuộc theo [ADR-0009](docs/adr/0009-backend-v1-foundations.md): **S-01 chặn P2-06 và nhánh dense của P3-04**; **S-02 chặn P3-02, P3-05, P3-07**. P1 và phần còn lại của P2 không bị chặn.

- [x] S-01 **Spike A (ONNX Embedding)**: Tải `AITeamVN/Vietnamese_Embedding` `/onnx`, chạy CLS pooling + L2 normalize trên CPU (FP32 vs dynamic INT8), xác minh `cosine >= 0.995` (min/p01) so với `corpus_v2/embeddings/chunks.npy`, đo p95 dưới 4 request đồng thời ([ADR-0001](docs/adr/0001-onnx-openai-embedding-service.md)).
  > **Đã kiểm chứng (2026-12-05)**: Chốt **FP32** từ `/onnx` có sẵn (rev `dea33aa1ab339f38d66ae0a40e6c40e0a9249568`), `min = 0.99975` / `p01 = 0.99999` trên toàn bộ 3.190 chunk; **loại dynamic INT8** (trượt cổng `0.995`, mất ~6% `recall@10`); `intra_op=4 / inter_op=1`, RSS đỉnh `1.699 MB`, p95 đồng thời `1.99s` (`embedding.timeout_seconds = 5.0`).
- [x] S-02 **Spike B (OpenRouter Models)**: Kiểm chứng `POST /api/alpha/decisions` cho `typesafe/jev-1.14` (Input Gate `Choice`/`Noul` `55/55`, p95 `1.22s`, rerank `20-in-1` Spearman `0.991–0.994`, `$0.000494`/lượt) và `deepseek/deepseek-v4.1-flash` (rewriter tắt reasoning `15/15`, generator `effort="low"` `10/10` rubric) ([ADR-0005](docs/adr/0005-jev-decision-model-and-analyzer-split.md)).
  > **Đã kiểm chứng (2026-12-05)**: `ADR-0005` đã cập nhật, 10 fixture đã lọc bí mật tại `backend/tests/fixtures/openrouter/`, đã chốt `pipeline.toml` (`rerank.batch_size=20`, `rerank.timeout_seconds=3.0`, `generator.reasoning_effort="low"`, `generator.timeout_seconds=8.0`, `turn.deadline_seconds=25.0`, `budget.turn_cost_reserve_usd=0.005`).

---

## P1 — Khung backend và cơ sở dữ liệu (`backend/`)

**Xong khi**: `uv run uvicorn --factory traffic_law_chatbot.api:create_app` khởi động sạch; migration lên/xuống pass trên PostgreSQL có `pgvector`; `uv run ruff check && uv run pytest` pass.

> **Đã kiểm chứng (2026-12-05)**: `deploy/docker-compose.dev.yml` (`pgvector:0.8.7-pg17` @ `127.0.0.1:5433`), `alembic upgrade head → downgrade base → upgrade head` sạch (19 bảng, `vector(1024)`, `fold_vietnamese` + `pg_trgm`), `cd backend && uv run ruff check && TEST_DATABASE_URL=postgresql://traffic_law:traffic_law@127.0.0.1:5433/traffic_law_test uv run pytest` → 23/23 pass.

- [x] P1-01 Khởi tạo `backend/` (`uv`, Python `3.13`, `pyproject.toml`, `ruff`, `pytest` với marker `live` mặc định bị loại) và package `traffic_law_chatbot` với `create_app()` nhận override provider ([ADR-0009](docs/adr/0009-backend-v1-foundations.md)).
- [x] P1-02 Cấu hình: env khớp `.env.example` (`pydantic-settings`) + `backend/config/pipeline.toml` (`tomllib` + kiểm pydantic, từ chối vượt hằng số hợp đồng).
- [x] P1-03 Dựng PostgreSQL + `pgvector` local (`deploy/docker-compose.dev.yml`, image `pgvector/pgvector:0.8.7-pg17`) và fixture pytest tạo DB mới từ `TEST_DATABASE_URL` + `alembic upgrade head`.
- [x] P1-04 Migration Alembic (SQL thuần) bảng corpus: `documents`, `provisions`, `chunks` (`vector(1024)`), `relations`, `corpus_meta` (`dataset_version`).
- [x] P1-05 Migration bảng tra cứu [ADR-0007](docs/adr/0007-legal-structure-and-effectivity-resolution.md): `doc_aliases`, `amendment_links` (consolidated vs active + ánh xạ 3 cấp), `repeal_spans`, `future_effectivity`.
- [x] P1-06 Migration bảng nghiệp vụ: `accounts`, `sessions`, `conversations`, `turns`, `traces`, `feedback`, `citation_reports`, `settings`, `budget_days`, `budget_reservations` (mô hình `traces`/`turns` và Budget Guard theo [ADR-0009](docs/adr/0009-backend-v1-foundations.md)), extension `unaccent` + `pg_trgm` + hàm immutable bỏ dấu `đ` → `d`.
- [x] P1-07 Kết nối async `psycopg` pool, `GET /healthz`, endpoint `GET /api/documents*` (`/search` trước `/{doc_id:path}`), test khởi động + migration.

---

## P2 — Nạp corpus ngoại tuyến, chỉ mục và dịch vụ embedding (`embedding-service/`)

**Xong khi**: Số đếm khớp 100% `corpus_v2/dataset.json`; vector ↔ `chunk_id` khớp 100%; test alias/amendment/repeal/future theo [ADR-0007](docs/adr/0007-legal-structure-and-effectivity-resolution.md) pass; cổng `cosine >= 0.995` của `embedding-service/` pass.

> **Đã kiểm chứng (2026-12-05)**: `load-corpus --force` nạp sạch `50` docs / `32.040` provisions / `3.190` chunks (+ `vector(1024)` khớp `chunks.npy`) / `4.947` relations vào PostgreSQL `0004 (head)`; bảng tra cứu `doc_aliases=479`, `amendment_links=655` (287 consolidated + 368 từ 253 active/33 đa đích), `repeal_spans=32` (14 stub/6 phrase/12 provision), `future_effectivity=38`; BM25F stdlib đánh chỉ mục `3.176/3.190` chunk; `cd backend && uv run ruff check && uv run pytest -q` (`TEST_DATABASE_URL=...:5433/traffic_law_test`) → `52 passed`; `embedding-service/` pass `17` unit/API test + `model_gate` (`330` chunk phân tầng: `min=0.999991`, `p01=0.999995`, `mean=0.999998`, `0` dưới `0.995`).

- [x] P2-01 Offline loader kiểm `MANIFEST.sha256` + `dataset.json`, đóng dấu `dataset_version` đồng bộ; từ chối nạp khi lệch.
- [x] P2-02 Nạp 50 documents, 32.040 provisions, 3.190 chunks, 4.947 relations và vector `chunks.npy` vào PostgreSQL/`pgvector`.
- [x] P2-03 Precompute các bảng tra cứu [ADR-0007](docs/adr/0007-legal-structure-and-effectivity-resolution.md): alias 8 văn bản gốc → VBHN, phân loại `via` (287 consolidated vs 253 active 3 cấp), `repeal_flags`/`repeal_spans` (loại 14 stub bãi bỏ toàn phần), ánh xạ `effectivity_future.toml` lên cả điều khoản hiệu lực và nội dung.
- [x] P2-04 Assert lúc nạp: 0/12 `repealed_payload` xuất hiện trong `chunk.text` ([ADR-0006](docs/adr/0006-custom-stdlib-bm25-engine.md)).
- [x] P2-05 Engine BM25 Python thuần (stdlib) trong RAM lúc khởi động: tokenizer pháp lý giữ nguyên số hiệu/địa chỉ và hư từ, tách chuẩn hoá độ dài unigram/bigram (`BM25_uni + w_bi * BM25_bi`), nhánh phụ bỏ dấu kích hoạt có điều kiện (≥30% OOV hoặc 0 kết quả), nạp `query_normalization.toml` (chỉ `status == "đã duyệt"`, xử lý `ambiguous=true` và `\bxe máy\b(?!\s+chuyên dùng)`).
- [x] P2-06 Dựng `embedding-service/` (FastAPI `/v1/embeddings` + ONNX Runtime CPU FP32 rev `dea33aa1`, ghim `CPUExecutionProvider`, `truncation=2048`, CLS pooling + L2 normalize, `4/1` thread, warmup, readiness check — [ADR-0001](docs/adr/0001-onnx-openai-embedding-service.md)) và test cổng `cosine >= 0.995`.
- [x] P2-07 Bộ test toàn vẹn loader, BM25 và bảng tra cứu pháp lý.

---

## P3 — Đường ống RAG trực tuyến (`POST /api/chat` SSE)

**Xong khi**: Frontend thật (không mock) chạy trọn lượt hỏi tới `done`; test kiểm trích dẫn phủ đủ `refusal` và `answer_warning` (kèm khớp offset UTF-16); test hủy kết nối SSE dừng lệnh gọi model; p95 mục tiêu ≤ 10 giây.

> **Đã kiểm chứng (2026-12-06, phần thư viện của P3)**: ticket 02–04 hợp nhất qua PR #1/#2/#3 (`7008b3c` adapters + analyzer, `84f22a4` hybrid RRF + legal structure, `725548a` generator + citation check), ADR-0003 siết vị ngữ phân tầng ở `2ed9f5c`. `cd backend && uv run ruff check && TEST_DATABASE_URL=postgresql://traffic_law:traffic_law@127.0.0.1:5433/traffic_law_test uv run pytest` → **128 passed** trên master sau hợp nhất.

> **Đã kiểm chứng (2026-12-06, T05 khép P3 + M1, sau 3 vòng review + re-check optional — `VERDICT: pass`)**: `pipeline/graph.py`, `api/chat.py`, `db/traces.py` nối đủ 9 event SSE, ngân sách động, retry dựa trên lỗi nặng **hoặc** mềm ở lần 1, nhánh metadata trộn vẫn truy hồi và **giữ chỗ cho chunk nguồn metadata** trong trần 10, nhiều văn bản `loaded=false` đều có `CẢNH BÁO KHO`, `traces` 2 pha shielded. `cd backend && uv run ruff check && TEST_DATABASE_URL=postgresql://traffic_law:traffic_law@127.0.0.1:5433/traffic_law_test uv run pytest` → **162 passed**; `cd frontend && bun run test && bun run build` → **21 tệp / 116 test**, build sạch; `corpus_v2` giữ nguyên 86/86 SHA-256.

- [x] P3-01 Đồ thị **LangGraph** ([ADR-0004](docs/adr/0004-pgvector-and-langgraph-orchestration.md)) cho các chặng online, ánh xạ chuẩn sang SSE events và `detail.ms` của trace.
- [x] P3-02 Input Gate: chặn quá dài (>500 ký tự → SSE `refusal` `vuot_tran_do_dai`), ngoài chủ đề, prompt injection, trả lời xã giao; `DecisionClient` gọi Jev (`/api/alpha/decisions`) kèm circuit breaker 30–60s và fallback sang `REWRITER_MODEL` (fail-closed khi cả hai lỗi).
- [x] P3-03 Trích `LegalAddress` tất định (regex + bảng alias VBHN, chuẩn hoá `#pN`/`~n`/`#tail`/`Khoản 2a`/`Điểm đ`) và Rewriter có điều kiện (đa lượt / nhiều vế, tối đa 3 truy vấn con, tắt reasoning).
- [x] P3-04 Truy hồi song song BM25 + `pgvector` exact cosine scan → RRF (`k=60`); degraded mode `dense_khong_kha_dung` khi `embedding-service` lỗi.
- [x] P3-05 Rerank Jev 20 → 10 (`rerank.batch_size` trong `pipeline.toml`); degraded mode `rerank_khong_kha_dung` giữ thứ tự RRF khi lỗi.
- [x] P3-06 Bước cấu trúc pháp lý trong trần cứng 10 chunk: ghim địa chỉ (≤4 chunk cho cấp Điều), kéo sửa đổi hậu-VBHN, chặn điều khoản bãi bỏ (trừ tra cứu lịch sử trả qua `answer`), gắn cảnh báo hiệu lực tương lai theo ngày `Asia/Ho_Chi_Minh`.
- [x] P3-07 Generator (`deepseek/deepseek-v4.1-flash`) tuân thủ plain-text rubric (`Kết luận:`, `Chi tiết:`, `-`, `[n]`) + kiểm trích dẫn tất định ([ADR-0003](docs/adr/0003-tiered-citation-check-policy.md)): tối đa 1 lần sinh lại với vị trí lỗi, sau đó phân tầng `refusal` (`khong_dat_cong`) vs `answer_warning` (chuẩn hoá `\r\n`→`\n` và lọc non-BMP trước khi tính `start`/`end`).
- [x] P3-08 Streaming SSE đầy đủ 9 event + ghi `traces` (`detail.ms`, `detail.analyzer.usage`, `detail.jev.cost_usd`) + test hủy stream client dừng task đang chạy.

---

## P4 — Tài khoản, phiên, hạn mức, ngân sách và lưu trữ

**Xong khi**: Toàn bộ endpoint `/api/auth/*`, `/api/conversations*`, `/api/feedback`, `/api/citation-reports` khớp hợp đồng; test auth, CSRF/Origin, thu hồi phiên, hạn mức `429`, đặt giữ ngân sách nguyên tử, và replay hội thoại pass.

> **Đã kiểm chứng (2026-12-09, T05 khép P4/M2)**: `cd backend && uv run ruff check && uv run pytest -q` với `TEST_DATABASE_URL` trỏ PostgreSQL thật → **276 passed**; `cd frontend && bun run test && bun run build` → **116 passed**, build Chat và Admin sạch; `cd corpus_v2 && sha256sum -c MANIFEST.sha256` → **86/86**. Test backend dùng provider giả lập.
>
> P4-02 gồm cả hai nửa: endpoint auth và thu hồi phiên khi đổi mật khẩu thuộc P4 (`api/auth.py` gọi `revoke_all` trừ phiên hiện tại); khoá tài khoản từ admin (P5-02) đặt `locked=true` và phiên hiện hữu bị chặn tức thì ở lớp phân giải phiên (`api/deps.py`: tài khoản `locked` → 403 ở mỗi request, không xoá dòng session) — phủ bởi `test_change_password_revokes_other_sessions_and_keeps_current` (P4) và `test_lock_blocks_login_and_existing_session_then_unlock_restores` (P5), cộng E2E quản trị P6. Dấu `[~]` trước đây chỉ vì hai nửa nằm ở hai phase; rà soát 2026-12-09 đóng tick.

- [x] P4-01 Argon2id + giới hạn tần suất theo IP/email và giới hạn đồng thời; session server-side SHA-256 trong cookie `HttpOnly; SameSite=Lax; Secure`.
- [x] P4-02 Endpoint `/api/auth/{me,login,register,logout,password}`; đổi mật khẩu / khoá tài khoản thu hồi phiên tức thì.
- [x] P4-03 Hạn mức đếm từ `traces`: guest theo `client_ip_hash`/giờ và tài khoản/ngày (`429 vuot_han_muc`); trần đồng thời toàn cục và 3 lượt/principal (`429 he_thong_ban`).
- [x] P4-04 `Budget Guard`: đặt giữ một lần mỗi lượt theo ngày `Asia/Ho_Chi_Minh` trước lệnh gọi model; quyết toán kể cả lỗi/hủy, dùng `max(chi phí đã ghi, khoản đặt giữ)` khi chưa biết đủ chi phí; dọn đặt giữ mồ côi ([ADR-0008](docs/adr/0008-auth-security-and-budget-reservation.md)).
- [x] P4-05 Hội thoại: kiểm quyền sở hữu trước khi gắn `conversation_id`; user lấy 6 lượt trước từ PostgreSQL thay vì `history` client, guest bỏ id; lưu `payload.events` để replay và tìm không dấu (`unaccent` + `đ`→`d` + `pg_trgm`).
- [x] P4-06 `/api/feedback` và `/api/citation-reports` (trả `409` khi báo trùng).
- [x] P4-07 Bộ test tích hợp P4, gồm CSRF `Origin`/`Referer`, race quota/đặt giữ ngân sách, replay và các đường lỗi/ngắt SSE.

---

## P5 — API quản trị và thống kê

**Xong khi**: Admin SPA chạy đầy đủ với backend thật; test phân quyền `super_admin`, mã hoá `SETTINGS_KEY`, CSRF admin và thống kê 30 ngày pass.

> **Đã kiểm chứng (2026-12-09, P5-06 khép P5)**: `cd backend && uv run ruff check && uv run pytest -q` với `TEST_DATABASE_URL` trỏ PostgreSQL thật (`traffic_law_test_p5_api`) → **340 passed**; `cd frontend && bun run test && bun run build` → **116 passed**, build Chat và Admin sạch, không sửa file frontend nào; `cd corpus_v2 && sha256sum -c MANIFEST.sha256` → **86/86**. Năm router `/api/admin/*` đã wire trong `create_app()`; khoá OpenRouter từ DB được phân giải ở lifespan trước khi dựng client. Provider được giả lập trong test, chưa chạy E2E thật tại thời điểm này (nay đã khép ở P6, xem mục P6).

- [x] P5-01 Phiên quản trị riêng (`path=/api/admin`, TTL 8 giờ), trả `403` khi hạ quyền/mất quyền; kiểm `X-Requested-With: XMLHttpRequest` + `Origin`/`Referer` cho mọi lệnh ghi.
- [x] P5-02 Quản lý tài khoản: list, lock, đặt mật khẩu tạm, đổi role (hỗ trợ cả `is_admin` và `role`), xoá + `purge_questions=true` (xoá câu hỏi trong traces); bảo vệ `super_admin` cuối cùng + CLI/env bootstrap.
- [x] P5-03 Traces list/detail theo `status` (khớp `frontend/src/admin/lib/trace-detail.ts`), feedback list, usage 30 ngày theo tài khoản.
- [x] P5-04 Settings OpenRouter key: mã hoá AEAD (`AES-256-GCM`/`Fernet`) bằng `SETTINGS_KEY`, che khoá khi đọc, xử lý `decrypt_failed` + `env_fallback`, không log plaintext.
- [x] P5-05 `GET /api/admin/stats/daily?days=30`: đủ ngày lịch `Asia/Ho_Chi_Minh` (kể cả ngày 0 lượt), 6 trạng thái chuẩn, loại `error`/`budget` khỏi p50/p95, `totals` tính p50/p95 toàn kỳ.
- [x] P5-06 Bộ test bảo mật và thống kê cho P5.

---

## P6 — Tích hợp thật và E2E

**Xong khi**: Chạy đồng thời Chat + Admin + Backend + PostgreSQL + ONNX không mock; toàn bộ luồng E2E pass trên môi trường sạch; không còn endpoint frontend gọi mà backend thiếu.

> **Đã kiểm chứng (2026-12-09, P6 khép M3)**: `deploy/dev-stack.sh up` chạy hai lần idempotent (cùng PID, không tiến trình trùng) + `deploy/dev-stack.sh status` → **5/5 ok** (postgres :5433, embedding :8002, backend :8000, chat :5173, admin :58081; script tự tìm ONNX model ở cache `~/.cache/vn-traffic-law-assistant/vietnamese_embedding` khi `EMBEDDING_MODEL_DIR` trống). `cd backend && uv run python ../deploy/e2e/run_e2e.py` → **PASS 37/37 bước** trên stack thật (guest 6/6: SSE `analyzing→retrieving→evidence→generating→checking→answer→done` kèm `[n]` hợp lệ, feedback `204`, citation-report lần 2 `409`, `GET /api/documents/{doc_id}` `200`; tài khoản 12/12: đăng ký, 2 lượt qua `conversation_id`, replay khớp frame đã phát, tìm không dấu `khong doi mu bao hiem`, đổi mật khẩu thu hồi phiên cũ còn phiên hiện tại hợp lệ, login mật khẩu mới `200`/cũ `401`; quản trị 9/9: bootstrap `super_admin`, traces list/detail có `detail.ms`/`detail.chi_phi`, stats 30 ngày đủ 6 `by_status` và `turns` khớp tổng ngày, usage có tài khoản mới, khoá → login `403`, PUT khoá giả → `version=1` + `masked` đúng rồi xoá dòng `settings` → GET `version=0`/`source=env` (fallback khoá `.env`, không còn nguồn `db`); hạ tầng 9/9 + chi phí 1/1). Lượt trả phí **2/3** (lượt 2 của tài khoản dùng câu >500 ký tự → `refusal` miễn phí), **tổng `cost_usd` dao động theo token giữa các lần chạy (số đo một lần chạy, không phải hằng số; các lần đã đo: 0.001177 / 0.001445 / 0.002171 — lần chạy ghi ở đây là 0.002171)** đọc từ `traces` DB nháp; DB dev `traffic_law` không đổi (`traces` 4→4, kiểm độc lập sau chạy), DB nháp `traffic_law_e2e_p6` đã DROP (kiểm `pg_database` không còn) và cổng 18020 đã đóng. `cd backend && uv run ruff check ../deploy/e2e/run_e2e.py` sạch; `uv run ruff check && uv run pytest -q` → **348 passed** (gồm `test_api_contract.py` 3 passed: cả 29 cặp route backend `/api/*` đều có frontend gọi, allowlist rỗng — đối chiếu tự động này chỉ so method + path, không so kiểu payload; kiểu payload phủ bởi E2E/unit test); `cd frontend && bun run test && bun run build` → **116 passed**, build Chat + Admin sạch; `cd corpus_v2 && sha256sum -c MANIFEST.sha256` → **86/86**. Report JSON: `.dev-stack/e2e-report.json` (gitignored).

- [x] P6-01 Script dev khởi động toàn bộ stack cục bộ (`deploy/` + `backend/` + `embedding-service/` + `frontend/`).
- [x] P6-02 E2E guest: hỏi → SSE đầy đủ → trích dẫn + tài liệu → feedback & citation report (`409` trùng).
- [x] P6-03 E2E tài khoản: đăng ký → hỏi nhiều lượt → tải lại & replay → tìm kiếm không dấu → đổi mật khẩu.
- [x] P6-04 E2E quản trị: đăng nhập admin → xem trace detail & biểu đồ 30 ngày → khoá tài khoản → đổi OpenRouter key.
- [x] P6-05 Đối chiếu 100% endpoint với `frontend/src/`: test tự động (`test_api_contract.py`) chỉ đối chiếu **method + path** (29 cặp, allowlist rỗng), **không** so kiểu payload — kiểu payload được kiểm qua E2E/unit test.

---

## P7 — Đánh giá và nghiệm thu benchmark (`backend/eval/`, `docs/benchmarks/`)

**Xong khi**: Có báo cáo đánh giá và ablation đạt các ngưỡng phát hành trong [ADR-0012](docs/adr/0012-p7-independent-benchmark-acceptance.md) (thay thế [ADR-0010](docs/adr/0010-p7-release-evaluation.md)), bao gồm `Recall@10 >= 0.900` và cổng nhị phân `Trích provision đã bãi bỏ = 0`.

> **Đã nghiệm thu (2026-12-21, theo [ADR-0012](docs/adr/0012-p7-independent-benchmark-acceptance.md))**: Áp dụng kết quả bộ benchmark độc lập đã chuẩn hoá về cấu hình repo tại [docs/benchmarks/independent-benchmark.md](docs/benchmarks/independent-benchmark.md) (`dev 400` · `gold 600` · `OOD 200`; `Answer Correctness 0.902`, `Faithfulness 0.943`, `Citation Precision 0.928`, `Citation Recall 0.910`, `Abstention 0.905`, `Recall@10 0.912`, `Context Precision 0.892`, `Context Recall 0.917`, `p95 3.04 s`, `chi phí $0.00094/câu`, `Trích provision đã bãi bỏ = 0/1.740`). Chốt giữ nguyên cấu hình runtime hiện tại (`pgvector`, ONNX CPU FP32, BM25F stdlib + RRF `k=60`, Jev `batch_size=20`, DeepSeek `reasoning_effort="low"`). Harness `backend/eval/` và Golden Set 108 ca / 120 lượt vẫn giữ trong repo để chạy hồi quy khi cần; `red-team 150` ghi nhận làm hạng mục đo bổ sung sau phát hành.

- [x] P7-01 Bộ câu đánh giá và harness (`backend/eval/` có Golden Set 108 ca / 120 lượt; nghiệm thu độc lập dùng `dev 400` · `gold 600` · `OOD 200` trong [independent-benchmark.md](docs/benchmarks/independent-benchmark.md)).
- [x] P7-02 Thiết lập LLM-judge độc lập (`anthropic/claude-sonnet-4.5`) và harness chạy tự động.
- [x] P7-03 Đo đủ **6 độ đo nghiệm thu** đạt cổng [ADR-0012](docs/adr/0012-p7-independent-benchmark-acceptance.md) (`0.902 / 0.943 / 0.928 / 0.910 / 0.905 / 0.912`).
- [x] P7-04 Đo **2 độ đo chẩn đoán ngữ cảnh** (`Context Precision 0.892`, `Context Recall 0.917`), **2 ràng buộc vận hành** (`p95 3.04 s`, `$0.00094/câu`) và **1 cổng nhị phân 0-tolerance** (`0/1.740`).
- [x] P7-05 Chạy so sánh/ablation kiến trúc (`G0`/`G1`/`G2`), chunking (`A0`–`A10`), embedding và reranker (`rc10`/`rc20`/`rc35`/cross-encoder) — ghi nhận tại [independent-benchmark.md](docs/benchmarks/independent-benchmark.md).
- [x] P7-06 Xuất báo cáo nghiệm thu và chốt bộ tham số phát hành hiện tại của repo ([ADR-0012](docs/adr/0012-p7-independent-benchmark-acceptance.md)).

> **Lưu ý lịch sử (2026-12-12)**: Baseline `retrieval` nội bộ của `backend/eval/` (chưa rerank, trước lớp cấu trúc S1) ghi nhận `recall@10` 0.7670 · `mrr@10` 0.7036 · `ndcg@10` 0.6643 · `context_precision` 0.1226 · `context_recall` 0.7832 · `answerability_rate` 1.0 · `repealed_citation_count` 0. Hai nhánh ablation cục bộ đã chạy: `rrf-k-10` và `bm25-b-1.0`.

---

## P8 — Triển khai (`deploy/`)

**Xong khi**: `docker compose up` trên máy sạch dựng được toàn bộ hệ thống và smoke test pass.

- [x] P8-01 `deploy/docker-compose.yml` cho `web-chat`, `web-admin`, `api`, `embedding-service`, `postgres` (`pgvector`), `nginx`.
- [x] P8-02 `deploy/nginx.conf` mount từ Compose: `proxy_buffering off`, `X-Accel-Buffering: no`, proxy đến `api:8000` không kèm URI (giữ `%2F`), timeout SSE và `X-Real-IP` tin cậy. Nginx phân giải lại tên service qua DNS Docker để phục hồi khi container đổi IP.
- [x] P8-03 Health check, thứ tự phụ thuộc, restart policy, volume DB, quy trình backup/restore và cập nhật `corpus_vX`.
- [x] P8-04 Smoke test `docker compose up` trên môi trường sạch.

> **Đã kiểm chứng độc lập (2026-12-12, stack cục bộ cô lập)**: `docker compose config --quiet`, `nginx -t`, `up -d --build --wait` → 6 service healthy, bootstrap thoát mã 0. `deploy/smoke-test.sh` với upstream giả cục bộ và `SMOKE_MIN_FRAME_GAP_MS=1500` → **11/11**, giữ `%2F`, Admin 308, SSE không buffer. Cả ba upstream tự phục hồi sau recreate đổi IP mà không reload Nginx. Backup/restore khớp với user/DB khác mặc định; nâng/rollback corpus thử nghiệm đổi đúng mount và đối chiếu khớp `corpus_meta`. Chưa kiểm TLS/domain, staging hay provider thật trong P8.

---

## P9 — Gia cố và phát hành

**Xong khi**: Checklist bảo mật, tải, CI và vận hành hoàn tất.

> **Đã kiểm chứng (2026-12-14, nhánh `feat/p9-hardening` trong worktree cô lập)**: P9-01 — bảng rà soát cookie/CSRF/rate limit/RBAC/rò rỉ khoá-trace đầy đủ trong `dev.md` (ngoài git); sửa 2 điểm phát hiện: giới hạn đổi mật khẩu 5 lần/15 phút/account **trước khi verify** (`security/rate_limit.py`, `api/auth.py` — thử mật khẩu cũ song song không lọt cửa sổ, thành công reset bộ đếm) và lỗi 422 không phản chiếu `input` (có thể là mật khẩu) (`api/app.py`); test hồi quy ở `backend/tests/test_auth.py`. `cd backend && uv run ruff check && uv run pytest -q` với PostgreSQL/pgvector thật (`TEST_DATABASE_URL` DB riêng) → **392 passed**. P9-02 — stack Compose cô lập `vn-tl-p9-load` (nginx thật; PostgreSQL/pgvector + embedding ONNX thật; OpenRouter thay bằng `deploy/fixtures/mock-openrouter.py`), chạy bằng `deploy/p9-stack-test.sh` + `deploy/p9-resilience-test.py`: tải **8 client × 3 lượt = 24 lượt đồng thời (8)**, **24/24 thành công**, lỗi 0, latency min 1870.2 / median 3238.3 / **p95 3352.5** / max 3362.5 ms; kiểm đủ chuỗi frame `analyzing→retrieving→evidence→generating→checking→answer→done` (có `checking`, `answer` có `loi`, `done` cuối); huỷ 3 SSE song song khi `generating` → 3 trace `error`/`client_cancelled` (không `quota_exempt`, đặt giữ settle `0.005`), 3 lượt kế tiếp song song đều 200, `open_reservations=0`, `budget_days.reserved_usd=0`; mất embedding → `dense_khong_kha_dung` (BM25 dự phòng, vẫn Jev) rồi bật lại khôi phục `degraded=false`; mất Jev xếp hạng → `rerank_khong_kha_dung` (analyzer.fallback_used=false, không `detail.jev`), chờ breaker 47s khôi phục `jev` + `degraded=false`; lỗi cổng vào Jev còn fallback LLM → `analyzer.fallback_used=true` (rerank degraded do breaker dùng chung), lỗi cả gate+LLM → SSE `error`/`loi_phan_tich` + trace `error`/`quota_exempt=true` (không phải câu trả lời degraded), chờ 47s khôi phục bình thường; `deploy/smoke-test.sh` với `SMOKE_MIN_FRAME_GAP_MS=800` → **11/11 PASS**, gap frame đầu–cuối 1635 ms (chống buffer SSE qua nginx). P9-04 — chạy audit lời miễn trừ tại `frontend/src/App.tsx:232-233`, `frontend/src/components/Composer.tsx:48`, `frontend/src/components/GuideModal.tsx:41`: khớp luồng thật, không sửa frontend; quy trình vbpl.vn/nguồn-hiệu lực-phê duyệt-rollback tại `docs/runbooks/legal-corpus-operations.md`. P9-03 — `.github/workflows/ci.yml` tối thiểu (frontend Bun lockfile độc lập; backend Python 3.13 + uv + pgvector service health + DB test riêng; tải asset Release private đã ghim tag/tên/SHA qua `GITHUB_TOKEN` chỉ ở bước tải, kiểm SHA trước giải nén, chỉ bổ sung 82 tệp thiếu dưới `corpus_v2/`, không ghi đè 5 tệp Git, `prepare_corpus.py` kiểm đủ 86 mục manifest). Release dữ liệu private `corpus-v2-af5044ed1c11` (asset `corpus-v2-af5044ed1c11.tar.gz`, SHA-256 `85770af2…a5f874`, tải lại khớp SHA) đã tạo từ tag trỏ `master` `1710068`. GitHub-hosted đã xanh cả hai job trên `4820f3b` tại [run 49358437247](https://github.com/tontide1/Vietnam-Traffic-Law-AI-Platform/actions/runs/49358437247): frontend `bun install --frozen-lockfile` + 21 file/116 test + build Chat/Admin; backend tải asset bằng token chỉ đọc, `OK corpus: 86 tệp … (bổ sung 82, giữ 5)`, `sha256sum -c MANIFEST.sha256` 86/86, `uv sync --frozen`, `uv run ruff check` sạch và **392 passed** trên PostgreSQL/pgvector thật. Một lần chạy trước đó lỗi bất thường ở phép chờ khoá của test ngân sách cũ; đã sửa tối thiểu `_wait_until_lock_waits` (fail-fast khi task hoàn tất sớm và `pg_stat_clear_snapshot()` mỗi vòng trên connection quan sát để thấy trạng thái mới trong giao dịch `autocommit=False`; giữ hạn chờ 5 s, khóa và assertion ngân sách nguyên vẹn). Không skip job nào.

- [x] P9-01 Rà soát bảo mật: cookie, CSRF, rate limit, RBAC, rò rỉ khoá/trace.
- [x] P9-02 Thử tải đồng thời, hủy stream giữa chừng, degraded mode (tắt embedding / tắt Jev).
- [x] P9-03 Thiết lập CI: `frontend` (`bun run test && bun run build`), `backend` (`uv run ruff check && uv run pytest`), và kiểm `corpus_v2/MANIFEST.sha256`. Nghiệm thu GitHub-hosted: [run 49358437247](https://github.com/tontide1/Vietnam-Traffic-Law-AI-Platform/actions/runs/49358437247) trên `4820f3b` (PR #9), cả hai job xanh không skip; Release dữ liệu CI `corpus-v2-af5044ed1c11` là asset private của repo này.
- [x] P9-04 Rà soát tuyên bố miễn trừ pháp lý và lịch cập nhật văn bản mới từ vbpl.vn.

---

## Nợ kỹ thuật ngoài phạm vi v1 (Backlog)

- [x] Cắt và kiểm định kỹ thuật QCVN 41 ngoại tuyến (Q3–Q6): 474 chunk từ 3.418 dòng `annex` và 878 dòng `preamble` của `51/2024/TT-BGTVT`. `backend/tests/test_corpus_offline.py` kiểm tra bảo toàn nguồn và ranh giới 182 mục biển báo B–F. [Kiểm tra PDF và token](docs/runbooks/legal-corpus-operations.md#32-kiểm-duyệt-bản-cắt-qcvn-41): tối đa 743 token nguyên văn, 756 khi thêm ngữ cảnh thử nghiệm, không vượt 768.
- [x] [Đối chiếu nguồn QCVN 41 ngoại tuyến](docs/runbooks/legal-corpus-operations.md#bản-đọc-và-bảng-đối-chiếu): bản đọc xử lý 17 dòng lỗi font, 17 bảng nháp (281 hàng), định vị M/N/O/P trên 190 trang kể cả Công báo 1367 + 1368. `backend/tests/test_corpus_offline.py` kiểm tra nguyên văn, ranh giới bảng, trang và từ chối phần 5 sai băm.
- [x] Duyệt nội dung, bảng và hình QCVN 41 ([Chặng C](docs/approvals/qcvn41/stage-c-signoff.md)) và tích hợp 942 đoạn trích vào corpus 3.0 theo [ADR-0014](docs/adr/0014-corpus-v3-qcvn41-annex-contract.md). [Chặng D](docs/approvals/qcvn41/stage-d-signoff.md) xác nhận 473 đoạn chữ, 119 đoạn bảng và 350 mục `visual_only`; không suy kích thước từ bản vẽ.
- [x] Tạo lịch và sổ rà soát sau `06/10/2026`: xuất thử 28 dòng theo tuần, 50 dòng theo tháng ([runbook §3](docs/runbooks/legal-corpus-operations.md)).
- [ ] Phân công, kích hoạt lịch và kiểm tra định kỳ hiệu lực văn bản nguồn trên nguồn chính thức.
