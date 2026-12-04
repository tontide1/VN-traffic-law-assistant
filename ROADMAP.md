# Lộ trình hoàn thiện dự án

Mục tiêu: đưa trợ lý tra cứu pháp luật giao thông đường bộ từ trạng thái "tài liệu + dữ liệu + frontend hoàn chỉnh, backend chưa có" thành một hệ thống chạy được đầu-cuối, có kiểm trích dẫn, có quản trị và có thể triển khai.

Tài liệu liên quan: [ARCHITECTURE.md](ARCHITECTURE.md) · [CONTEXT.md](CONTEXT.md) · [TODO.md](TODO.md) · [HANDOFF.md](HANDOFF.md) · [GLOSSARY.md](GLOSSARY.md) · [docs/adr/](docs/adr/)

## 1. Trạng thái hiện tại (xác minh 2026-12-05)

| Hạng mục | Trạng thái | Bằng chứng |
|---|---|---|
| Kiến trúc, từ điển miền, 8 ADR | Hoàn chỉnh | `ARCHITECTURE.md`, `GLOSSARY.md`, `docs/adr/0001-0008` |
| Sơ đồ pipeline | Hoàn chỉnh | `RAG-PIPELINE.svg`, `RAG-PIPELINE.png` |
| Corpus v2 | Hoàn chỉnh, đóng băng 06/10/2026 | `corpus_v2/dataset.json`: 50 văn bản, 38 đã dựng provision, 28 được index, 32.040 provision, 3.190 chunk, 4.947 quan hệ, vector 1024 chiều |
| Frontend chat + quản trị | Hoàn chỉnh phần giao diện, đang chạy bằng mock/API giả định | `frontend/src`, `frontend/dev/mock-sse.mjs`; 21 tệp test / 115 test pass, `npm run build` pass |
| Backend (FastAPI + PostgreSQL/pgvector + LangGraph) | **Chưa có trong repo** | Không có `backend/`, `src/traffic_law_chatbot/`; frontend chỉ tham chiếu `traffic_law_chatbot.api:create_app` |
| Dịch vụ embedding ONNX CPU | **Chưa có** | ADR-0001; chưa có mã dịch vụ |
| Triển khai (compose, nginx, DB) | **Chưa có** | Chỉ có `frontend/Dockerfile`; `deploy/nginx.conf` được nhắc nhưng chưa tồn tại |
| CI/CD | **Chưa có** | Không có `.github/` |
| Golden set + đánh giá chất lượng | **Chưa có trong repo** | ADR-0005/0006 nhắc golden set 100 câu nhưng chưa có artefact |
| Spec/issue gốc của các phase trước | **Không còn trong repo** | Frontend tham chiếu `.scratch/p4-answer-product/spec.md`, ticket `p4-16`, `p9-02`; `.scratch/` không tồn tại |

Hệ quả: mọi việc còn lại đều phụ thuộc vào việc dựng backend và mang các hợp đồng API/SSE mà frontend đã định nghĩa vào backend thật.

## 2. Nguyên tắc triển khai

- Bám ADR và bất biến ở `ARCHITECTURE.md` §7; không đổi hợp đồng dữ liệu ở §5 nếu chưa có ADR mới.
- CPU-first: BM25 Python thuần trong RAM, `pgvector` quét cosine chính xác, embedding ONNX Runtime CPU.
- Bằng chứng là trần cứng 10 chunk; kiểm trích dẫn tất định, phân tầng `refusal` / `answer_warning`.
- Không trộn hai lần dựng chỉ mục: một `dataset_version` cho BM25 và vector.
- Mỗi phase phải có tiêu chí "xong" kiểm chứng được (test, lệnh chạy, hoặc artefact).

## 3. Các giai đoạn

### P0 — Nền tảng tài liệu và dữ liệu (đã xong)

Đầu ra: kiến trúc, ADR, từ điển, corpus v2 đã kiểm toàn vẹn, frontend chat + quản trị chạy được với mock.

Xong khi: `sha256sum -c corpus_v2/MANIFEST.sha256` pass; `npm test` và `npm run build` trong `frontend/` pass. Đã đạt.

### P1 — Khung backend và cơ sở dữ liệu

Mục tiêu: dựng `traffic_law_chatbot` (FastAPI) + PostgreSQL/pgvector + migration + cấu hình, chạy được health check.

Đầu ra:
- Package Python, `create_app()` theo đúng tên frontend đang gọi.
- Migration cho tài khoản, phiên, hội thoại, trace, feedback, citation report, settings, bảng corpus và các bảng tra cứu của ADR-0007.
- Kết nối async `psycopg`, cấu hình qua biến môi trường, `.env.example`.
- `GET /healthz` (hoặc tương đương) + test khởi động.

Xong khi: `uvicorn --factory traffic_law_chatbot.api:create_app` chạy; migration lên/xuống sạch trên Postgres có `pgvector`; test backend pass.

### P2 — Nạp corpus, chỉ mục và bảng tra cứu ngoại tuyến

Mục tiêu: biến `corpus_v2` thành kho chỉ mục dùng chung đúng ADR-0002/0004/0006/0007.

Đầu ra:
- Kiểm `MANIFEST.sha256` + đọc `dataset.json`, đóng dấu `dataset_version`.
- Nạp documents/provisions/chunks/relations vào PostgreSQL; nạp vector 1024 chiều vào `pgvector`.
- Dựng BM25 unigram + bigram + nhánh bỏ dấu trong RAM lúc khởi động.
- Bảng tra cứu: alias văn bản, sửa đổi hợp nhất vs hậu văn bản, cờ bãi bỏ, hiệu lực tương lai.
- Dịch vụ embedding ONNX `/v1/embeddings` (CLS pooling + L2 normalize, kiểm cosine ≥ 0.995 trên 3.190 chunk).

Xong khi: số đếm khớp `dataset.json`; kiểm tra vector ↔ chunk_id khớp 100%; test alias/repeal/effectivity theo ADR-0007 pass.

### P3 — Đường ống RAG trực tuyến

Mục tiêu: `POST /api/chat` trả đúng chuỗi sự kiện SSE mà frontend đã định nghĩa.

Đầu ra:
- Input Gate: phân loại Jev + fallback, chặn quá dài/ngoài chủ đề/injection, trả lời xã giao.
- Chuẩn hoá truy vấn + trích địa chỉ pháp lý.
- Truy hồi lai BM25 + dense, gộp RRF, rerank Jev 20 → 10, bước cấu trúc pháp lý trong trần 10.
- Sinh câu trả lời + kiểm trích dẫn tất định phân tầng, sinh lại tối đa 1 lần.
- Phát đủ event: `analyzing`, `retrieving`, `evidence`, `generating`, `checking`, `answer`/`refusal`, `error`, `done`.
- Degraded Mode khi embedding/rerank không khả dụng.

Xong khi: frontend thật (không mock) chạy được một lượt hỏi đến `done`; test kiểm trích dẫn cho cả `refusal` và `answer_warning`; p95 mục tiêu ≤ 10 giây.

### P4 — Tài khoản, phiên, hạn mức, ngân sách và lưu trữ

Mục tiêu: các endpoint `/api/auth/*`, `/api/conversations*`, `/api/feedback`, `/api/citation-reports` hoạt động đúng hợp đồng.

Đầu ra:
- Đăng ký/đăng nhập/đăng xuất/đổi mật khẩu; Argon2id; session SHA-256 trong cookie `HttpOnly; SameSite=Lax`.
- Hạn mức guest theo IP/giờ và tài khoản/ngày; mã lỗi `vuot_han_muc` vs `he_thong_ban`.
- Budget Guard đặt giữ nguyên tử trước mọi lệnh gọi model.
- Lưu hội thoại + `payload.events` để replay; tìm kiếm không dấu; feedback và báo lỗi trích dẫn.

Xong khi: test auth/CSRF/quota/budget pass; replay một hội thoại cho ra đúng chuỗi lượt như lúc hỏi.

### P5 — API quản trị và số liệu

Mục tiêu: Admin SPA chạy với backend thật.

Đầu ra:
- Phiên quản trị riêng `path=/api/admin`, TTL 8 giờ.
- Endpoint accounts, traces, feedback, usage, settings key, stats daily.
- Mã hoá `SETTINGS_KEY` (AES-256-GCM/Fernet), che khoá, fallback env.
- Thống kê theo ngày: trạng thái, chi phí, token, latency p50/p95, degraded, feedback.

Xong khi: đăng nhập admin, xem trace detail, khoá/mở tài khoản, đổi khoá OpenRouter, xem biểu đồ 30 ngày đều chạy; test quyền `super_admin` pass.

### P6 — Tích hợp thật và E2E

Mục tiêu: bỏ mock, chạy chat + admin + backend + DB + ONNX cùng lúc.

Đầu ra:
- Script dev khởi động toàn bộ dịch vụ; proxy Vite trỏ backend thật.
- E2E: guest hỏi → trả lời có trích dẫn; đăng ký → hội thoại lưu; admin xem trace.
- Sửa các lệch hợp đồng phát hiện được (SSE, mã lỗi, kiểu dữ liệu).

Xong khi: bộ E2E pass trên môi trường sạch; không còn endpoint frontend gọi mà backend thiếu.

### P7 — Đánh giá và tinh chỉnh

Mục tiêu: đo chất lượng trước khi phát hành.

Đầu ra:
- Golden set 100 câu (có nhãn bằng chứng), phủ câu hỏi số hiệu, mức phạt, tình huống, câu ngoài phạm vi.
- Đo Answer Correctness, Faithfulness, Context Precision/Recall bằng judge độc lập.
- Ablation: `w_bi`, `w_header`, RRF, kích thước ứng viên, batch rerank, reasoning của generator.
- Báo cáo sai số và các trường hợp refusal/warning.

Xong khi: có báo cáo baseline + ngưỡng chấp nhận; các thay đổi tham số có số liệu trước/sau.

### P8 — Triển khai

Mục tiêu: một lệnh dựng được hệ thống.

Đầu ra:
- `compose` cho web chat, admin, API, ONNX, PostgreSQL/pgvector, nginx.
- `deploy/nginx.conf`: proxy SSE không đệm, timeout phù hợp, `X-Real-IP` do nginx ghi.
- Health check, volume DB, backup, log, biến môi trường mẫu.
- Quy trình cập nhật corpus (bundle `corpus_vX` mới + đóng dấu phiên bản).

Xong khi: `docker compose up` trên máy sạch cho ra hệ thống dùng được; smoke test pass.

### P9 — Gia cố và phát hành

Mục tiêu: an toàn, ổn định, có chủ sở hữu vận hành.

Đầu ra:
- Rà soát bảo mật: CSRF, cookie, rate limit, rò rỉ khoá, quyền admin.
- Tải/thử nghiệm: đồng thời, hủy stream, mất kết nối, degraded mode.
- Giám sát: trace, chi phí, tỉ lệ refusal/warning, latency.
- Rà soát pháp lý nội dung + tuyên bố miễn trừ; kế hoạch cập nhật văn bản luật.
- CI chạy test backend + frontend + build.

Xong khi: checklist phát hành hoàn tất; có người chịu trách nhiệm vận hành và lịch cập nhật dữ liệu.

## 4. Mốc

| Mốc | Gồm | Giá trị |
|---|---|---|
| M1 — Walking skeleton | P1 + P2 + P3 tối thiểu | Một câu hỏi đi hết pipeline với dữ liệu thật |
| M2 — Sản phẩm dùng được | P3 đầy đủ + P4 | Guest và tài khoản hỏi đáp, có lưu lịch sử |
| M3 — Vận hành được | P5 + P6 | Quản trị và tích hợp thật |
| M4 — Phát hành | P7 + P8 + P9 | Có số liệu chất lượng, triển khai và gia cố |

## 5. Rủi ro và câu hỏi mở

- **Backend nằm ở đâu?** Nếu backend đã có ở repo khác, cần nhập vào đây hoặc ghi rõ đường dẫn; nếu chưa, P1 là việc lớn nhất.
- **Spec gốc đã mất**: `.scratch/p4-answer-product/spec.md` và các ticket cũ không còn. Hợp đồng hiện được suy ra từ code frontend; cần dựng lại spec/issue chuẩn để tránh lệch.
- **Phụ lục QCVN 41 chưa được chunk**: 15.573 node annex không vào corpus, `51/2024/TT-BGTVT` chỉ có 2 chunk. Cần chunker phụ lục nếu muốn trả lời câu hỏi biển báo/vạch kẻ.
- **Dữ liệu đóng băng 06/10/2026**: phải có quy trình cập nhật trước khi phục vụ người dùng thật.
- **Chi phí và độ trễ model ngoài**: Jev + DeepSeek qua OpenRouter; cần theo dõi ngân sách và p95.

## 6. Cách cập nhật

- Đánh dấu tiến độ trong [TODO.md](TODO.md); roadmap chỉ đổi khi thêm/bớt phase hoặc đổi tiêu chí "xong".
- Kết thúc mỗi phiên làm việc, ghi lại vào [HANDOFF.md](HANDOFF.md).
- Quyết định kiến trúc mới phải thành ADR trong `docs/adr/` trước khi triển khai.
