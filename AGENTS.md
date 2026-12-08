# Hướng dẫn dành cho AI Agent

## Công cụ & Kiểm chứng

- **Python** (`backend/`, `embedding-service/`): dùng `uv` (`uv sync`, `uv add`, `uv run ...`). Tuyệt đối không gọi trực tiếp `pip`, `poetry`, hay `conda`.
- **Frontend** (`frontend/`): dùng `bun` (`bun install`, `bun run ...`, `bunx ...`). Tuyệt đối không gọi trực tiếp `npm`, `yarn`, hay `pnpm`.
  - Chạy test bằng `bun run test` (gọi Vitest). **Không** chạy `bun test` trần (gọi native runner của Bun thay vì Vitest).
- **Kiểm chứng tối thiểu**:
  - Frontend: `cd frontend && bun run test && bun run build`
  - Toàn vẹn corpus: `cd corpus_v2 && sha256sum -c MANIFEST.sha256`
  - Backend (từ P1): `cd backend && uv run ruff check && uv run pytest`
  - Embedding Service (từ P2): `cd embedding-service && uv run ruff check && uv run pytest`

## Quyết định đã khoá

Không tự ý thay đổi nếu chưa có ADR mới trong `docs/adr/`:

- **Bố cục monorepo**: `frontend/` (Chat + Admin SPA hiện có), `corpus_v2/` (bộ dữ liệu đóng băng chỉ đọc), `backend/` (package Python `traffic_law_chatbot`, factory `traffic_law_chatbot.api:create_app`), `embedding-service/` (dịch vụ ONNX CPU độc lập), `deploy/` (compose + nginx).
- **Stack**: FastAPI + async `psycopg` + PostgreSQL/`pgvector` (quét cosine chính xác) + BM25 `stdlib` trong RAM + **LangGraph** (chỉ điều phối state-graph, không dùng wrapper nặng của LangChain).
- **Models**: `AITeamVN/Vietnamese_Embedding` (CPU ONNX `/v1/embeddings`, CLS pooling + L2 normalize), `typesafe/jev-1.14` (OpenRouter `/api/alpha/decisions` cho Input Gate + rerank), `deepseek/deepseek-v4.1-flash` (OpenRouter cho generator + rewriter có điều kiện; cấu hình tường minh `reasoning`).
- **Hợp đồng**: Giữ nguyên 100% hợp đồng HTTP/SSE mà `frontend/` đang tiêu thụ; coi `corpus_v2/` là dữ liệu chỉ đọc.
- **Nền tảng backend v1** ([ADR-0009](docs/adr/0009-backend-v1-foundations.md)): Python `3.13`; Alembic chỉ viết SQL thuần (không ORM); test DB trên PostgreSQL thật (`pgvector/pgvector:0.8.7-pg17`, không skip khi thiếu DB); provider ngoài test bằng Fake qua port + `respx` + marker `live` (CI không gọi mạng); tham số hành vi ở `backend/config/pipeline.toml`, env chỉ giữ bí mật/hạ tầng/quota/ngân sách; 1 process uvicorn, không Redis.

## Chỉ dẫn tài liệu (Context Pointers)

Chỉ đọc phần liên quan tới việc đang làm:

- **Pipeline, bất biến, kiến trúc** → `ARCHITECTURE.md`
- **Thuật ngữ miền & quyết định kiến trúc** → `GLOSSARY.md`, `docs/adr/` (quy tắc sử dụng: `docs/agents/domain.md`)
- **Bố cục package `backend/`, hợp đồng API/SSE, lưu ý `corpus_v2`, lệnh chạy** → `CONTEXT.md` (kèm chỉ mục các tệp TypeScript hợp đồng gốc trong `frontend/src/`)
- **Mốc phát hành, các phase và checklist** → `ROADMAP.md` (đánh dấu `[x]` kèm bằng chứng kiểm chứng khi xong)
- **Bàn giao liên phiên** → `HANDOFF.md` (đọc khi tiếp nhận dở dang; chỉ ghi thêm mục mới ở đầu sau phiên thay đổi code/milestone lớn hoặc khi được yêu cầu)
- **Spec & ticket đang làm** → `.scratch/<feature>/` (không gian cục bộ gitignored; quy ước tại `docs/agents/issue-tracker.md`)
- **Ghi chú vận hành theo ngày** → `notes/` (quy ước ở mục "Ghi chú theo ngày" bên dưới)

## Ghi chú theo ngày (`notes/`)

Giữ ghi chú có ngày trong `notes/`. Thêm một note khi một sự thật, quyết định hay bản fix sẽ bị mất nếu không ghi lại. **Không bao giờ xoá note**; note cũ hết đúng thì đánh dấu `stale` hoặc trỏ sang note mới hơn.

- Tên tệp: `notes/YYYY-MM-DD-<slug>.md` — ngày nằm ngay trong tên để `ls` và grep là ra, việc mới nhất nằm cuối.
- Đầu tệp vài dòng ngắn: `Loại` (incident / decision / runbook / fix …), `Trạng thái` (`open` / `done` / `stale` / `superseded by notes/...`), và một câu tóm tắt kết quả.
- Ghi cái đáng nhớ: một sự cố và cách xử lý, một quyết định kèm lý do, một cái bẫy khi vận hành, một lệnh kiểm chứng đã dùng.
- Không dùng `notes/` thay cho tài liệu đã có: ADR vẫn ở `docs/adr/`, spec/ticket vẫn ở `.scratch/<feature>/`, bàn giao liên phiên vẫn ở `HANDOFF.md`. Note chỉ giữ phần lịch sử/nhật ký mà các tệp kia không nên phình ra.
- Note là của con người: viết bằng tiếng Việt, đọc hiểu được mà không cần agent.

## Ràng buộc vận hành (Guardrails)

- **Ngôn ngữ**: Ưu tiên viết **tài liệu (`*.md`, ADR, glossary, spec/ticket), giao diện người dùng và comment trong code bằng tiếng Việt (Việt Nam)** để người dùng đọc hiểu nhanh. Tên định danh trong code (biến, hàm, class, kiểu) và commit message (Conventional Commits) viết bằng tiếng Anh.
- **Comment trong code**: Code là nguồn sự thật — hạn chế viết comment chi tiết hoặc lặp lại điều code đã thể hiện; chỉ viết comment ngắn gọn (tiếng Việt) cho đoạn quan trọng (bất biến không hiển nhiên, lưu ý nghiệp vụ/pháp lý) hoặc logic phức tạp.
- **Kiểm thử (Testing)**: Giữ CI gọn nhẹ — chỉ viết các test case có tác động mạnh ở ranh giới hệ thống thật (hợp đồng quan trọng, bất biến an toàn, lỗi hồi quy); không viết tràn lan test vụn vặt, trùng lặp hoặc bám chặt chi tiết cài đặt nội bộ.
- **Ghi chú theo ngày**: xem mục "Ghi chú theo ngày (`notes/`)" ở trên — ghi khi có việc đáng nhớ, không xoá note cũ.
- **Biến môi trường & Bảo mật**: Tuân thủ đúng tên chuẩn trong `.env.example`. Tuyệt đối không commit hoặc ghi log `.env`, `OPENROUTER_API_KEY`, hay `SETTINGS_KEY`.
