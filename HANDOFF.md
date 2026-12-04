# Handoff

Bàn giao trạng thái công việc khi kết thúc một phiên. Mỗi phiên thêm **một mục mới lên đầu** (dưới phần hướng dẫn), không sửa mục cũ.

## Cách dùng

Khi kết thúc phiên, ghi tối thiểu:
- Đã làm gì, ở đâu (đường dẫn tệp).
- Đã kiểm chứng bằng lệnh nào, kết quả ra sao.
- Việc còn dở và việc tiếp theo nên làm.
- Cảnh báo: giả định, chỗ chưa kiểm, rủi ro.
- Trạng thái git: commit nào, còn thay đổi chưa commit không.

Không ghi bí mật, khoá API, nội dung `.env`.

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
