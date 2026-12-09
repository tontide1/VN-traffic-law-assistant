# Stack dev cục bộ

`deploy/dev-stack.sh` khởi động toàn bộ stack phát triển bằng **một lệnh** trên máy host
(không đóng gói container cho các tiến trình ứng dụng): PostgreSQL qua docker compose,
`embedding-service` ONNX, `backend` FastAPI và hai Vite (chat + admin). Lệnh `up` chỉ thành
công khi cả năm thành phần đều healthy; gọi `up` hai lần không tạo tiến trình thứ hai.

PID và log nằm trong thư mục `.dev-stack/` ở gốc repo (đã đưa vào `.gitignore`).
Script **không in giá trị `.env`** và không dùng `set -x`; log của từng service ghi vào
file, chỉ đổ ra terminal khi khởi động thất bại.

## Yêu cầu

- Hệ điều hành Linux có sẵn: `uv`, `bun`, `docker` (daemon đang chạy), `curl`, `ss`, `setsid`.
- Tệp `.env` ở gốc repo. Thiếu `.env` thì `up` dừng ngay kèm thông báo (không đoán giá trị):

  ```bash
  cp .env.example .env   # rồi điền giá trị thật
  ```

- ONNX model cho embedding-service (xem mục [Model ONNX](#model-onnx-embedding-service)).

## Lệnh

```bash
deploy/dev-stack.sh up                # khởi động 5 thành phần + migration, chờ healthy
deploy/dev-stack.sh status            # bảng trạng thái: service, PID, địa chỉ, health
deploy/dev-stack.sh logs              # tail -f mọi log host trong .dev-stack/logs/
deploy/dev-stack.sh logs backend      # tail -f một service (postgres|embedding|backend|chat|admin)
deploy/dev-stack.sh restart           # down + up
deploy/dev-stack.sh down              # dừng tiến trình host; PostgreSQL vẫn chạy tiếp
deploy/dev-stack.sh down --with-db    # dừng cả PostgreSQL (volume dữ liệu được giữ)
```

Script chạy được từ bất kỳ thư mục nào (tự trở về gốc repo theo vị trí của chính nó).

| Lệnh | Hành vi |
| --- | --- |
| `up` | Tiền kiểm `.env`/công cụ/cổng/model → `docker compose up -d` PostgreSQL → chờ `pg_isready` (cổng đọc từ `DATABASE_URL`, mặc định 5433; script tự export cùng cổng đó thành `POSTGRES_PORT` cho mọi lệnh compose) → cảnh báo nếu `corpus_meta` trống → `alembic upgrade head` → khởi động embedding (chờ `GET :8002/healthz` = 200), backend (chờ `GET :8000/healthz` = 200), Vite chat, Vite admin. Idempotent theo PID. |
| `down` | Gửi `TERM` tới đúng process-group của tiến trình đã ghi trong PID file kèm `starttime` để xác minh danh tính (pidfile cũ chỉ có số hoặc lệch `starttime` thì coi là stale: xoá PID file, không gửi tín hiệu — không giết tiến trình lạ). PostgreSQL mặc định giữ chạy; `--with-db` chạy thêm `docker compose down` (không xoá volume). |
| `status` | Năm hàng cho postgres/embedding/backend/chat/admin; health là `ok` hoặc `down`. Không cần `.env` để xem. |
| `logs [service]` | `tail -f` log tương ứng (PostgreSQL lấy qua `docker compose logs`). Bấm Ctrl-C để thoát. |
| `restart [--with-db]` | `down` rồi `up`; truyền `--with-db` sẽ tắt cả DB ở bước down. |

Nếu bấm **Ctrl-C trong lúc `up`** hoặc `up` dừng vì lỗi giữa đường: script dọn đúng các tiến
trình đã khởi động trong lần `up` đó theo thứ tự ngược (PostgreSQL và migration không bị đảo
ngược) rồi thoát với mã 130 (Ctrl-C) hoặc 1 (lỗi). Chạy lại `up` là đủ.

## Service và cổng

| Service | Địa chỉ | Lệnh chạy | Kiểm tra sẵn sàng |
| --- | --- | --- | --- |
| PostgreSQL | `127.0.0.1:5433` | `docker compose -f deploy/docker-compose.dev.yml up -d` | `pg_isready` trong container |
| embedding-service | `127.0.0.1:8002` | `uv run uvicorn embedding_service.api:create_app --factory --host 127.0.0.1 --port 8002` (cwd `embedding-service/`) | `GET /healthz` = 200 (503 khi model chưa sẵn sàng) |
| backend | `127.0.0.1:8000` | `uv run uvicorn --factory traffic_law_chatbot.api:create_app --host 127.0.0.1 --port 8000` (cwd `backend/`) | `GET /healthz` = 200 |
| chat (Vite) | `http://localhost:5173/` | `bun run dev -- --host 127.0.0.1 --port 5173 --strictPort` (cwd `frontend/`) | `GET /` = 200 |
| admin (Vite) | `http://localhost:58081/` | `bunx vite --mode admin --host 127.0.0.1 --port 58081 --strictPort` (cwd `frontend/`) | `GET /` = 200 |

Vite proxy `/api` tới `API_TARGET` (mặc định `http://127.0.0.1:8000` trong `frontend/vite.config.ts`);
script tự đặt `API_TARGET` theo cổng backend đã chọn khi khởi động Vite. Cả hai Vite đều được ép
`--host 127.0.0.1` vì mặc định bind `localhost` có thể thành IPv6 `::1` tuỳ máy, làm health-check
127.0.0.1 trượt dù server đã ready.

### Đổi cổng

Các cổng ứng dụng ghi đè bằng biến môi trường khi gọi script, ví dụ
`BACKEND_PORT=8001 deploy/dev-stack.sh up`:

| Biến | Mặc định | Lưu ý khi đổi |
| --- | --- | --- |
| `BACKEND_PORT` | `8000` | Script tự suy `API_TARGET` cho Vite proxy. |
| `EMBEDDING_PORT` | `8002` | Phải sửa cả `EMBEDDING_BASE_URL` trong `.env` cho khớp. |
| `CHAT_PORT` | `5173` | Thêm origin mới vào `ALLOWED_ORIGINS` trong `.env`. |
| `ADMIN_PORT` | `58081` | Cổng này vốn ghim trong `frontend/vite.config.ts`; script truyền `--port` để ghi đè — vẫn phải thêm origin mới vào `ALLOWED_ORIGINS`. |
| `POSTGRES_PORT` | `5433` khi `DATABASE_URL` không có cổng | Không cần đặt riêng: script suy cổng từ `DATABASE_URL` và tự export `POSTGRES_PORT` cho mọi lệnh compose (`up -d`, `down --with-db`, `ps`/`exec`/`logs`). **Đổi cổng PostgreSQL chỉ cần sửa cổng trong `DATABASE_URL` trong `.env`** — compose sẽ publish đúng cổng đó. |

## Model ONNX (embedding-service)

embedding-service nạp model `AITeamVN/Vietnamese_Embedding` tại revision đã ghim và luôn kiểm
SHA-256 lúc khởi động. Artifact được tìm theo thứ tự:

1. Thư mục `EMBEDDING_MODEL_DIR` trong `.env` (bố cục phẳng hoặc thư mục con `onnx/`, chứa đủ
   `model.onnx`, `model.onnx_data`, `tokenizer.json`);
2. HF cache cục bộ (`~/.cache/huggingface`, hoặc `$HF_HOME`) nếu biến trên để trống;
3. Cache mặc định của repo: `${XDG_CACHE_HOME:-$HOME/.cache}/vn-traffic-law-assistant/vietnamese_embedding`
   (bố cục phẳng hoặc `onnx/`). Nếu đủ artifact ở đây, script tự dùng và báo một dòng cho biết
   đường dẫn — **không cần sửa `.env`** (biến `EMBEDDING_MODEL_DIR` chỉ gắn cho lần chạy đó).

Thiếu model thì `up` dừng ngay ở bước tiền kiểm và in lệnh tải — không treo chờ health.
Tải model một lần vào cache mặc định như sau (artifact nằm ở thư mục `onnx/` bên trong):

```bash
cd embedding-service
uv run fetch-model --dest "$HOME/.cache/vn-traffic-law-assistant/vietnamese_embedding"
```

Tải ra thư mục khác thì đặt trong `.env` ở gốc repo: `EMBEDDING_MODEL_DIR=<dir>`.

## Reset DB dev

Chỉ xoá dữ liệu ở máy dev, tuyệt đối không áp dụng cho môi trường thật (lệnh dưới đây xoá
volume `pgdata`, mất toàn bộ DB dev):

```bash
deploy/dev-stack.sh down --with-db                              # dừng mọi tiến trình + PostgreSQL
docker compose -f deploy/docker-compose.dev.yml down -v         # xoá volume pgdata
deploy/dev-stack.sh up                                          # tạo DB trống + chạy migration
cd backend && uv run load-corpus                                # nạp corpus_v2 vào DB
deploy/dev-stack.sh restart                                     # backend dựng lại chỉ mục BM25 từ DB mới
```

Sau `up` mà chưa nạp corpus, script cảnh báo `corpus_meta trống` và backend chạy với chỉ mục
từ khoá rỗng; muốn giữ dữ liệu thay vì reset, chỉ cần chạy `load-corpus` rồi `restart`
(migration `up` chạy lại là no-op khi đã ở head).

## Xử lý sự cố

- **Cổng bị chiếm bởi tiến trình ngoài stack** — `up` dừng và nêu số cổng; dừng tiến trình đó
  hoặc đổi cổng như trên. Cổng do chính stack chiếm thì `up` báo "đã chạy" và bỏ qua.
- **Khởi động thất bại** — script in đoạn cuối log của service lỗi; xem đầy đủ bằng
  `deploy/dev-stack.sh logs <service>` (hoặc file trong `.dev-stack/logs/`).
- **Thiếu `.env` / thiếu model / thiếu công cụ** — thông báo tiền kiểm chỉ đường dẫn, không
  bao giờ in giá trị biến môi trường.
- **`down` không giết được tiến trình lạ** — chủ ý: PID file ghi kèm `starttime` của tiến
  trình; `down` chỉ dừng process-group khi `starttime` hiện tại khớp. Pidfile cũ (chỉ có số)
  hoặc lệch `starttime` bị coi là stale và bỏ qua không gửi tín hiệu. Muốn dọn, dừng tiến
  trình lạ bằng tay rồi `up` lại.
