# TODO

Danh sách việc cần làm, sắp theo thứ tự phụ thuộc. Mỗi việc có mã `P<phase>-<số>` khớp với [ROADMAP.md](ROADMAP.md). Đánh dấu `[x]` khi xong và ghi bằng chứng (test/lệnh/PR) ngay dưới việc đó.

Quy ước: `[ ]` chưa làm · `[~]` đang làm · `[x]` xong.

## Đã xong

- [x] Kiến trúc hệ thống, từ điển miền, 8 ADR (`ARCHITECTURE.md`, `GLOSSARY.md`, `docs/adr/`).
- [x] Sơ đồ pipeline đúng hiện trạng: pgvector, ONNX CPU, kiểm trích dẫn phân tầng (`RAG-PIPELINE.svg/.png`).
- [x] Corpus v2 đóng gói, có manifest và tài liệu cảnh báo (`corpus_v2/`).
- [x] Frontend chat: nhập câu hỏi, SSE, hiển thị bằng chứng, cảnh báo, hội thoại, tài khoản, tài liệu.
- [x] Frontend quản trị: tài khoản, trace, feedback, usage, settings, biểu đồ.
- [x] Test frontend 21 tệp / 115 test pass; build chat + admin pass.
- [x] Cấu hình agent: `AGENTS.md`, `docs/agents/*`.
- [x] Tài liệu định hướng: `CONTEXT.md`, `ROADMAP.md`, `TODO.md`, `HANDOFF.md`.

## P1 — Khung backend và cơ sở dữ liệu

- [ ] P1-01 Chốt backend nằm trong repo này (`backend/`) hay repo riêng; ghi quyết định vào `CONTEXT.md`.
- [ ] P1-02 Tạo package Python `traffic_law_chatbot` với `create_app()` đúng tên frontend gọi.
- [ ] P1-03 Cấu hình đọc biến môi trường + `.env.example` (DB, OpenRouter, `SETTINGS_KEY`, Jev, timeout).
- [ ] P1-04 Migration bảng tài khoản, phiên, hội thoại, trace, feedback, citation report, settings.
- [ ] P1-05 Migration bảng corpus: documents, provisions, chunks, relations, vector `pgvector`.
- [ ] P1-06 Migration bảng tra cứu ADR-0007: alias, consolidated/active amendment, repeal flags, future effectivity.
- [ ] P1-07 Kết nối async `psycopg`, pool, health check `GET /healthz`.
- [ ] P1-08 Test khởi động app + migration lên/xuống trên Postgres có `pgvector`.
- [ ] P1-09 Dựng Postgres local (compose tối thiểu) phục vụ phát triển.

## P2 — Nạp corpus, chỉ mục và bảng tra cứu

- [ ] P2-01 Bộ nạp kiểm `MANIFEST.sha256` và đọc `dataset.json`, từ chối khi lệch.
- [ ] P2-02 Sinh `dataset_version` từ `dataset.json` + checksum manifest, lưu cùng chỉ mục.
- [ ] P2-03 Nạp 50 documents, 32.040 provisions, 3.190 chunks, 4.947 relations.
- [ ] P2-04 Nạp vector `chunks.npy` vào `pgvector`; kiểm 100% `chunk_id` khớp.
- [ ] P2-05 Dựng BM25 Python thuần (unigram + bigram) trong RAM lúc khởi động.
- [ ] P2-06 Dựng chỉ mục phụ bỏ dấu, bật có điều kiện theo tỉ lệ OOV/không dấu.
- [ ] P2-07 Nạp `query_normalization.toml` (chỉ mục `đã duyệt`, xử lý `ambiguous`).
- [ ] P2-08 Dựng bảng alias văn bản gốc → văn bản hợp nhất đang index (ADR-0007).
- [ ] P2-09 Phân loại `via` thành sửa đổi hợp nhất vs hậu văn bản; bảng ánh xạ 3 cấp exact/ancestor/descendant.
- [ ] P2-10 Tính `repeal_flags`/`repeal_spans`, loại chunk rỗng bị bãi bỏ khỏi truy hồi.
- [ ] P2-11 Ánh xạ `effectivity_future.toml` lên điều khoản hiệu lực và điều khoản nội dung.
- [ ] P2-12 Dịch vụ embedding ONNX CPU, endpoint `/v1/embeddings`, CLS pooling + L2 normalize.
- [ ] P2-13 Cổng kiểm cosine ≥ 0.995 so với `chunks.npy` trước khi phát hành dịch vụ embedding.
- [ ] P2-14 Test số đếm khớp `dataset.json`; test alias/repeal/future theo ADR-0007.

## P3 — Đường ống RAG trực tuyến

- [ ] P3-01 Dựng đồ thị LangGraph cho các chặng online, map đúng tên stage SSE.
- [ ] P3-02 Input Gate: chặn quá dài (>500 ký tự), ngoài chủ đề, prompt injection; trả xã giao.
- [ ] P3-03 `DecisionClient` gọi Jev, validate response, circuit breaker 30–60s, fallback DeepSeek.
- [ ] P3-04 Trích địa chỉ pháp lý bằng regex + alias resolver; chuẩn hoá `#pN`, `~n`, `#tail`, `Khoản 2a`.
- [ ] P3-05 Rewriter cho câu nhiều phần / hội thoại nhiều lượt, tối đa 3 truy vấn con.
- [ ] P3-06 Truy hồi song song BM25 + dense; xử lý degraded khi embedding lỗi.
- [ ] P3-07 Gộp RRF, cấu hình số ứng viên.
- [ ] P3-08 Rerank Jev 20 → 10, batch cấu hình được, degraded về thứ tự RRF khi lỗi.
- [ ] P3-09 Bước cấu trúc pháp lý trong trần 10: ghim địa chỉ, kéo sửa đổi, chặn bãi bỏ, gắn cảnh báo hiệu lực.
- [ ] P3-10 Sinh câu trả lời với rubric, ép trích dẫn `[n]`, tắt reasoning cho rewriter.
- [ ] P3-11 Kiểm trích dẫn tất định: chỉ số hợp lệ, điều bãi bỏ, số tiền/con số, offset `start`/`end`.
- [ ] P3-12 Sinh lại tối đa 1 lần với vị trí lỗi; sau đó phân tầng `refusal` / `answer_warning`.
- [ ] P3-13 Phát đủ event SSE đúng thứ tự và payload; đảm bảo hủy stream dừng lệnh gọi model.
- [ ] P3-14 Test: mỗi loại lỗi trích dẫn cho ra đúng trạng thái; một lượt thành công đầu-cuối.
- [ ] P3-15 Đo p95 từng chặng, ghi vào trace `detail.ms`.

## P4 — Tài khoản, phiên, hạn mức, ngân sách, lưu trữ

- [ ] P4-01 Argon2id cho mật khẩu + giới hạn tần suất theo IP/email và số luồng.
- [ ] P4-02 Session server-side (SHA-256 hash), cookie `HttpOnly; SameSite=Lax; Secure`.
- [ ] P4-03 Endpoint `POST/GET /api/auth/*`, đổi mật khẩu thu hồi phiên cũ.
- [ ] P4-04 Hạn mức guest theo IP/giờ và tài khoản/ngày; trả `429` + `code` đúng.
- [ ] P4-05 Budget Guard đặt giữ nguyên tử trong PostgreSQL trước mọi lệnh gọi model.
- [ ] P4-06 Lưu hội thoại và `payload.events` đầy đủ để replay.
- [ ] P4-07 `GET /api/conversations` + tìm kiếm không dấu bằng `unaccent` + `pg_trgm`.
- [ ] P4-08 Feedback và citation report, chống trùng (`409`).
- [ ] P4-09 Test CSRF/Origin, thu hồi phiên, hạn mức, budget, replay.

## P5 — API quản trị và số liệu

- [ ] P5-01 Phiên quản trị riêng (`path=/api/admin`, TTL 8 giờ); `403` khi mất quyền.
- [ ] P5-02 Accounts: list, lock, đặt mật khẩu tạm, đổi role, xoá + `purge_questions`.
- [ ] P5-03 Bảo vệ `super_admin` cuối cùng; bootstrap qua CLI/env.
- [ ] P5-04 Traces list/detail theo `status`, có `detail` đúng `frontend/src/admin/lib/trace-detail.ts`.
- [ ] P5-05 Feedback list; usage 30 ngày theo tài khoản.
- [ ] P5-06 Settings key: mã hoá AEAD, che khoá, `env_fallback`, không log plaintext.
- [ ] P5-07 `GET /api/admin/stats/daily?days=` gộp đúng `DayStats`/`Stats`.
- [ ] P5-08 CSRF header + Origin/Referer cho mọi lệnh ghi admin.
- [ ] P5-09 Test quyền, mã hoá, thống kê (percentile toàn kỳ).

## P6 — Tích hợp thật và E2E

- [ ] P6-01 Script khởi động backend + DB + ONNX + frontend.
- [ ] P6-02 Bỏ mock, chạy chat thật qua proxy Vite.
- [ ] P6-03 E2E guest: hỏi → trả lời → có trích dẫn → feedback.
- [ ] P6-04 E2E tài khoản: đăng ký → hội thoại lưu → tải lại → replay.
- [ ] P6-05 E2E admin: đăng nhập → trace → biểu đồ → khoá tài khoản.
- [ ] P6-06 Rà soát mọi endpoint frontend gọi đều tồn tại và đúng kiểu.

## P7 — Đánh giá và tinh chỉnh

- [ ] P7-01 Dựng golden set 100 câu kèm bằng chứng đúng, có câu ngoài phạm vi.
- [ ] P7-02 Chọn judge độc lập với Jev/DeepSeek; chốt thang đo.
- [ ] P7-03 Đo Answer Correctness, Faithfulness, Context Precision, Context Recall.
- [ ] P7-04 Đo tỉ lệ `refusal` / `answer_warning` đúng/sai.
- [ ] P7-05 Ablation `w_bi`, `w_header`, RRF, số ứng viên, batch rerank, reasoning generator.
- [ ] P7-06 Báo cáo baseline + ngưỡng chấp nhận trước phát hành.

## P8 — Triển khai

- [ ] P8-01 `compose` cho chat, admin, API, ONNX, PostgreSQL/pgvector, nginx.
- [ ] P8-02 `deploy/nginx.conf`: proxy SSE không đệm, timeout, ghi `X-Real-IP`.
- [ ] P8-03 Health check, thứ tự phụ thuộc, restart policy.
- [ ] P8-04 Volume DB, backup/restore, log.
- [ ] P8-05 Quy trình cập nhật corpus: bundle mới + kiểm manifest + đóng dấu phiên bản.
- [ ] P8-06 Smoke test `docker compose up` trên máy sạch.

## P9 — Gia cố và phát hành

- [ ] P9-01 Rà soát bảo mật: cookie, CSRF, rate limit, quyền, rò rỉ khoá.
- [ ] P9-02 Thử tải đồng thời, hủy stream, mất kết nối, degraded mode.
- [ ] P9-03 Giám sát trace/chi phí/latency/tỉ lệ refusal-warning.
- [ ] P9-04 Rà soát pháp lý nội dung, tuyên bố miễn trừ, nguồn dữ liệu.
- [ ] P9-05 CI: test backend, test frontend, build, kiểm corpus manifest.
- [ ] P9-06 Checklist phát hành + người chịu trách nhiệm vận hành.

## Việc kỹ thuật đã biết, chưa xếp phase

- [ ] Chunker phụ lục để phủ QCVN 41 (`51/2024/TT-BGTVT`, 15.573 node annex).
- [ ] Dựng lại spec/issue gốc của frontend (`.scratch/p4-answer-product/spec.md` đã mất).
- [ ] Bổ sung `docs/guide/GUIDE_IMPECCABLE.md` đang được `frontend/vite.config.ts` tham chiếu.
- [ ] Kiểm tra định kỳ văn bản còn hiệu lực trên vbpl.vn trước khi phục vụ người dùng thật.
