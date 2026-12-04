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
