# Chốt nền tảng triển khai backend v1: runtime, migration, kiểm thử, cấu hình, lưu trữ lượt hỏi và ngân sách

Status: active
Supersedes: -
Superseded-by: -

Trước khi bắt đầu P1, chúng ta chốt các lựa chọn nền tảng mà mọi agent làm `backend/` và `embedding-service/` phải dùng chung, để các phase song song không tự chọn khác nhau: Python `3.13` cho cả hai package (`requires-python = ">=3.13,<3.14"`); migration bằng **Alembic chỉ viết SQL thuần** (`op.execute`, SQLAlchemy chỉ là dependency của migration, app không dùng ORM); test chạy trên **PostgreSQL thật** (`pgvector/pgvector:0.8.7-pg17`) và chia 3 lớp cho provider ngoài; tham số hành vi đặt trong `backend/config/pipeline.toml`, còn env chỉ giữ bí mật, hạ tầng, quota và ngân sách; tách `traces` (kiểm toán, mọi lượt) khỏi `turns` (nội dung hội thoại của user); Budget Guard đặt giữ **một lần mỗi lượt** bằng một lệnh `UPDATE` có điều kiện; API chạy **1 process**, không dùng Redis.

## Các phương án đã cân nhắc

- **Runner migration tự viết / yoyo / dbmate**: Nhẹ hơn hoặc thuần SQL hơn, nhưng thêm code phải bảo trì (khoá khi nhiều tiến trình cùng chạy migration) hoặc agent ít quen; Alembic có sẵn upgrade/downgrade và thứ tự revision.
- **Test DB tự skip khi thiếu `TEST_DATABASE_URL` / mock lớp DB**: Tạo "pass" giả; các bất biến như đặt giữ nguyên tử, `unaccent`/`pg_trgm`, cosine `pgvector` chỉ kiểm được trên PG thật.
- **Đưa mọi tham số (kể cả hằng số hợp đồng) vào env**: Đổi trần bằng chứng hay độ dài câu hỏi thực chất là đổi hợp đồng/ADR, không phải chỉnh cấu hình.
- **Gộp `turns` vào `traces`**: Trộn bản ghi kiểm toán bất biến với nội dung người dùng có thể bị xoá cùng tài khoản.
- **Đặt giữ ngân sách trước từng lệnh gọi model / `SUM(cost_usd)` trong `SERIALIZABLE`**: Nhiều điểm ước tính hơn hoặc dễ retry serialization; một dòng/ngày với `UPDATE ... WHERE` là đủ nguyên tử.
- **Redis cho quota/đồng thời/rate limit**: Chỉ cần khi chạy nhiều worker/máy; v1 không cần, đổi lại thêm container, client và một kiểu lỗi mới.

## Hệ quả và ràng buộc

### Runtime & dependency

- Docker image và CI dùng Python `3.13`. Đã kiểm wheel `cp313` cho `onnxruntime`, `argon2-cffi-bindings`, `psycopg-binary`, `numpy` (12/2026).
- Thêm dependency mới phải dùng `uv add` và giữ `uv.lock` trong commit.

### Migration

- Revision Alembic nằm ở `backend/migrations/`, viết SQL thuần qua `op.execute()` cho cả `upgrade` và `downgrade`; không dùng `autogenerate`, không khai báo model ORM.
- Test P1 phải chạy `upgrade head` → `downgrade base` → `upgrade head` sạch.

### Kiểm thử

- **PostgreSQL**: `deploy/docker-compose.dev.yml` dùng image `pgvector/pgvector:0.8.7-pg17`. Fixture phiên pytest tạo database mới từ `TEST_DATABASE_URL`, chạy `alembic upgrade head`, drop khi xong. Thiếu `TEST_DATABASE_URL` thì test DB **báo lỗi**, không skip. CI dùng service container cùng image.
- **Provider ngoài** (Jev, DeepSeek, `embedding-service`), 3 lớp:
  1. Port `Protocol` (`DecisionClient`, `LLMClient`, `EmbeddingClient`) + bản **Fake tất định** trong `backend/tests/`, tiêm qua `create_app(...)` để test LangGraph, SSE, chế độ hạn chế, phân tầng `refusal`/`answer_warning`, hủy stream.
  2. Test adapter HTTP bằng `respx` với fixture JSON đã lọc bí mật ở `backend/tests/fixtures/openrouter/` (lấy từ response thật của Spike S-02).
  3. Marker `@pytest.mark.live` cần `OPENROUTER_API_KEY`, mặc định bị loại (`-m "not live"`), không chạy trong CI.

### Cấu hình

- **Env** (`.env.example`, đọc bằng `pydantic-settings`): bí mật, URL dịch vụ, tên model, cờ triển khai (`COOKIE_SECURE`, `ALLOWED_ORIGINS`, `TRUSTED_PROXY_IPS`, `JEV_ENABLED`), quota và ngân sách, `PIPELINE_CONFIG` (tuỳ chọn, trỏ file TOML khác cho ablation).
- **`backend/config/pipeline.toml`** (commit vào repo, đọc bằng `tomllib`, kiểm bằng pydantic): mọi tham số hành vi/tinh chỉnh. Tham số mới thuộc loại này phải vào TOML, không thêm biến env.
- **Hằng số hợp đồng trong code** (đổi phải có ADR): trần bằng chứng `10`, tối đa `4` chunk ghim cho địa chỉ cấp Điều, câu hỏi tối đa `500` ký tự, sinh lại tối đa `1` lần, lấy `6` lượt lịch sử, tối đa `3` truy vấn con, TTL phiên quản trị `8` giờ. Khởi động thất bại nếu TOML vượt các trần này (ví dụ `evidence_count > 10`).
- Khoá TOML khởi điểm (giá trị "S-02" chốt sau spike; `w_bi`, `w_header` là điểm khởi đầu, chốt ở P7):

| Khoá | Khởi điểm | Thay cho biến env cũ |
|---|---|---|
| `retrieval.rrf_k` | `60` | — |
| `retrieval.candidates` | `20` | — |
| `retrieval.evidence_count` | `10` | — |
| `bm25.k1`, `bm25.b` | `1.5`, `0.75` | — |
| `bm25.w_bi`, `bm25.w_header` | `0.5`, `1.0` | — |
| `bm25.unaccent_penalty` | `0.85` | — |
| `bm25.unaccent_oov_ratio` | `0.30` | — |
| `embedding.timeout_seconds` | `5.0` | `EMBEDDING_TIMEOUT_SECONDS` |
| `rerank.batch_size` | `20` | `JEV_RERANK_BATCH_SIZE` |
| `rerank.circuit_breaker_seconds` | `45` | `JEV_CIRCUIT_BREAKER_SECONDS` |
| `rerank.timeout_seconds` | `3.0` | — |
| `gate.fallback_timeout_seconds` | `3.0` | — |
| `generator.reasoning_effort` | `"low"` (chốt từ S-02: 10/10 rubric) | `GENERATOR_REASONING_EFFORT` |
| `generator.timeout_seconds` | `8.0` | — |
| `turn.deadline_seconds` | `25.0` | — |
| `budget.turn_cost_reserve_usd` | `0.005` | — |

### Lượt hỏi, trace và hội thoại

- `traces` là bản ghi kiểm toán cho **mọi** lượt (kể cả guest): `id bigint identity` (= `trace_id` trên wire), `account_id` NULL cho guest, `conversation_id` NULL, `client_ip_hash` (HMAC-SHA256, không lưu IP thô), `question` NULL-able (ánh xạ sang `cau_hoi` trên wire của Admin API), `status`, `intent` NULL-able, `degraded boolean`, `cost_usd`, `latency_ms`, `detail jsonb`, `created_at`.
- `turns` chỉ cho user đăng nhập: `conversation_id` FK `ON DELETE CASCADE`, `trace_id` FK `UNIQUE`, `question`, `payload jsonb` (`{events: [[event, data], ...]}` gồm cả `done`) để replay.
- Xoá tài khoản: xoá `conversations`/`turns`; `traces` giữ lại với `account_id = NULL`. `purge_questions=true` đặt thêm `traces.question = NULL` và xoá chuỗi câu hỏi gốc bên trong `traces.detail` (theo ADR-0008).
- Bảng nghiệp vụ dùng `bigint identity`; bảng corpus giữ khoá tự nhiên dạng text (`doc_id`, `provision_id`, `chunk_id`).

### Budget Guard (bổ sung ADR-0008)

- Mỗi lượt đặt giữ **một lần**, trước lệnh gọi model đầu tiên (kể cả Input Gate), số tiền `budget.turn_cost_reserve_usd`.
- Một dòng mỗi ngày `Asia/Ho_Chi_Minh` trong `budget_days(day, spent_usd, reserved_usd)` (tạo trước bằng `INSERT ... ON CONFLICT DO NOTHING`); đặt giữ bằng một lệnh `UPDATE ... SET reserved_usd = reserved_usd + :est WHERE day = :d AND spent_usd + reserved_usd + :est <= :limit RETURNING`. Không có dòng trả về → SSE `refusal` với `status = "budget"`.
- Mỗi lần đặt giữ ghi một dòng `budget_reservations(trace_id, day, amount_usd, created_at, settled_at)`. Kết thúc lượt (kể cả lỗi hoặc client hủy, chạy trong khối được che khỏi cancellation) thì quyết toán: `reserved_usd -= amount`, `spent_usd += usage.cost thật`. Bản đặt giữ chưa quyết toán quá `2 × turn.deadline_seconds` được giải phóng khi khởi động và theo chu kỳ.
- Cho phép vượt trần nhẹ khi chi phí thật lớn hơn ước tính; trace luôn ghi chi phí thật.

### Process, quota và đồng thời

- API chạy **1 process** uvicorn. Chạy nhiều worker/máy cần ADR mới (khi đó mới thêm Redis).
- `MAX_CONCURRENT_CHATS`: `asyncio.Semaphore` trong process; đầy thì HTTP `429` `code=he_thong_ban`.
- Quota đếm từ `traces`: guest theo `client_ip_hash` trong 1 giờ trượt (`GUEST_HOURLY_QUOTA`), user theo `account_id` trong ngày `Asia/Ho_Chi_Minh` (`USER_DAILY_QUOTA`); vượt thì `429` `code=vuot_han_muc`.
- Rate limit đăng nhập theo IP/email giữ trong RAM (cửa sổ trượt), mất khi restart là chấp nhận được. Argon2id chạy trong threadpool để không chặn event loop.

### Thứ tự phụ thuộc của spike

- P1 và P2 làm song song với spike. **S-01** chặn P2-06 và nhánh dense của P3-04 (BM25 làm trước được). **S-02** chặn P3-02, P3-05, P3-07.
- S-02 phải giao: fixture JSON đã lọc bí mật ở `backend/tests/fixtures/openrouter/`, cập nhật ADR-0005 (schema request/response thật, latency, cost), và các giá trị TOML đánh dấu "S-02" ở trên.
- Nếu Jev không dùng được (API alpha đóng hoặc schema khác), Input Gate và rerank chuyển sang DeepSeek JSON có cấu trúc qua cùng port `DecisionClient`, ghi bằng ADR mới thay thế ADR-0005.
