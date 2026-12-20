# Stack dev cục bộ

Stack này chạy tiến trình ứng dụng trực tiếp trên host để phát triển. Bản đóng gói container để
triển khai nằm ở [Stack Compose (P8)](#stack-compose-p8) (dùng chung repo nhưng tách hoàn toàn
project, volume và tệp env).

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

---

# Stack Compose (P8)

`deploy/docker-compose.yml` đóng gói cả hệ thống vào container: `postgres` (pgvector),
`embedding-service` (ONNX CPU), `bootstrap` (one-shot: migration + nạp corpus), `api`
(FastAPI), `web-chat`, `web-admin` và `nginx` làm ingress duy nhất. Stack này **tách hoàn
toàn** với `deploy/dev-stack.sh`: project Docker, volume, mạng và tệp env riêng.

| Service | Image | Vai trò | Healthcheck |
| --- | --- | --- | --- |
| `postgres` | `pgvector/pgvector:0.8.7-pg17` | DB + `pgvector`, volume `pgdata` | `pg_isready` |
| `embedding-service` | build `embedding-service/` | `/v1/embeddings` + `/healthz` (ADR-0001) | `GET /healthz` = 200 sau khi nạp model |
| `bootstrap` | build `backend/` | `alembic upgrade head` → `load-corpus` (idempotent) | không (one-shot, exit 0) |
| `api` | build `backend/` | FastAPI + SSE, một process uvicorn (ADR-0009) | `GET /healthz` = 200 (có DB) |
| `web-chat` | build `frontend/` target `chat` | SPA chat (`/`) | `GET /index.html` |
| `web-admin` | build `frontend/` target `admin` | SPA quản trị (nginx ngoài bỏ tiền tố `/admin/`) | `GET /index.html` |
| `nginx` | `nginx:1.29-alpine` | ingress: `/`, `/admin/`, `/api/`, `/mcp`, `/oauth/`, `/.well-known/`, `/healthz`; `/mcp-consent` → Chat SPA | `GET /nginx-health` |

Chỉ `nginx` publish cổng, mặc định `127.0.0.1:${NGINX_PORT}`. PostgreSQL/API/embedding/web không
lộ cổng ra host nên bề mặt tấn công bằng đúng một cổng HTTP. `/mcp` khớp tuyệt đối (không
307/308), không buffer, ghi đè `X-Real-IP`, DNS động như `/api/` và áp dụng cùng security
headers. `/oauth/` và `/.well-known/` đi thẳng tới backend (giữ nguyên path/query, `no-store`,
`Referrer-Policy: no-referrer`, không log query OAuth/Referer nhạy cảm); `/mcp-consent` phục vụ
Chat SPA qua `web-chat` và cũng không log `request_id`. Mặc định `MCP_AUTH_MODE=disabled`;
production khi bật **chỉ** dùng `oauth` kèm `MCP_OAUTH_ISSUER` HTTPS và
`MCP_OAUTH_ALLOW_LOOPBACK_REDIRECTS=false`, scope `mcp:read`. **Không** bật `none` khi publish
qua nginx — `static_token` chỉ dùng cho thử nghiệm TLS cục bộ (T07). Xem
[`staging-oauth-runbook.md`](staging-oauth-runbook.md) cho cấu hình OAuth, smoke HTTPS độc lập
(T13) và checklist người vận hành Claude.ai/ChatGPT (T14/T15).

## Chuẩn bị

1. **Corpus**: `corpus_v2/` phải đủ dữ liệu (≈188 MB, đã gitignore). `bootstrap` kiểm
   `MANIFEST.sha256` + `dataset.json` trước khi ghi DB; thiếu hoặc lệch là dừng, API không khởi
   động. Đổi vị trí bằng `CORPUS_DIR_HOST` (mount `:ro`).
2. **Model ONNX**: tải một lần, không tải trong image:
   `cd embedding-service && uv run fetch-model --dest models/vietnamese_embedding` (artifact ở
   `models/vietnamese_embedding/onnx`). Compose mount thư mục đó `:ro` tại `/models`; đổi bằng
   `EMBEDDING_MODEL_HOST_DIR`. Dịch vụ luôn kiểm SHA-256 theo revision ghim trước khi phục vụ.
3. **Env riêng của stack** (`deploy/.env.example` → `deploy/.env`, tệp này đã gitignore):
   `POSTGRES_PASSWORD` (chỉ chữ/số vì được ghép vào DSN), `SETTINGS_KEY`, `ALLOWED_ORIGINS`
   (phải đúng origin người dùng mở, nếu không mọi lệnh ghi bị 403), khoá OpenRouter nếu chạy thật.
   Mọi lệnh bên dưới truyền `--env-file` tường minh để **không** đọc `.env` dev ở gốc repo.

## Chạy và kiểm

```bash
cp deploy/.env.example deploy/.env      # rồi điền giá trị
DC="docker compose --env-file deploy/.env -f deploy/docker-compose.yml"

$DC up -d --build --wait                # dựng + chờ healthy; bootstrap chạy xong mới bật api
$DC ps
deploy/smoke-test.sh http://127.0.0.1:8088
$DC logs -f api                         # log một service (postgres|bootstrap|api|embedding-service|nginx|web-chat|web-admin)
```

`smoke-test.sh` chỉ gọi qua nginx nên kiểm luôn cấu hình proxy: health, Chat SPA, Admin SPA +
chuyển hướng `/admin` → `/admin/`, `GET /api/documents/<doc_id có %2F>` (mặc định văn bản
`168/2024/NĐ-CP`, đổi bằng `SMOKE_DOC_ID` nếu corpus khác), chặn Origin lạ, và SSE
(`text/event-stream`, `X-Accel-Buffering: no`, frame `done`).

Với `SMOKE_MIN_FRAME_GAP_MS` (mặc định 0): khi **không** đặt, script chỉ in mốc thời gian và
nói rõ là **chưa assert chống buffer** — không được tính đó là đã kiểm chống buffer. Đặt `> 0`
kèm upstream LLM chậm có chủ đích để khẳng định thêm "frame đầu tới trước khi lượt kết thúc";
xem mục [SSE chống buffer — đo offline](#sse-chống-buffer--đo-offline).

Thứ tự thực tế: `postgres` healthy → `bootstrap` exit 0 → `embedding-service` healthy + `api`
healthy → `nginx`. `bootstrap` chạy lại mỗi lần `up` nhưng **idempotent** (`load-corpus` trả
`"status": "skipped"` khi `corpus_meta` đã khớp); nó cũng tự kiểm toàn vẹn corpus mỗi lần chạy.

## Nginx sau khi service được recreate

nginx không dùng khối `upstream` tĩnh (chỉ phân giải một lần lúc nạp cấu hình, sẽ giữ IP cũ sau
khi `api`/`web-chat`/`web-admin` được recreate và trả `502`/`504` cho tới khi reload tay).
Thay vào đó, `proxy_pass` dùng biến và nginx phân giải tên service qua DNS nội bộ Docker
(`resolver 127.0.0.11 valid=10s`) **tại lúc request**: sau recreate, route tự phục hồi trong
≤ ~15s (tối đa 10s cache DNS + 5s connect timeout) mà không cần thao tác nào. Trong vài giây
đầu, request có thể nhận `502` (IP cũ còn bị container khác giữ) hoặc `504` (IP cũ trống) —
hiện tượng nhất thời, tự hết khi nginx tái phân giải. Đánh đổi: `proxy_pass` qua biến không
dùng được keepalive pool của khối `upstream` (nginx OSS), mỗi request mở một kết nối upstream
mới — không đáng kể cho SSE và lưu lượng SPA của stack này.

## SSE chống buffer — đo offline

SSE qua nginx được bảo chứng chống buffer bằng quan sát: frame đầu phải tới trước khi lượt
kết thúc, tức là khoảng cách `ttfb` → `time_total` của `POST /api/chat` phải xấp xỉ thời gian
upstream LLM trả lời. Muốn assert điều đó mà **không gọi OpenRouter thật**, dùng fixture
`deploy/fixtures/mock-openrouter.py` (chỉ thư viện chuẩn, chấp nhận khoá giả). Chạy mock trong
một container **cùng mạng compose** — bind thẳng lên host gateway có thể bị firewall chặn
(kiểm chứng thực: container không tới được cổng trên host qua gateway IP):

```bash
# 1) Chạy mock trong container riêng trên mạng nội bộ của compose (không lộ ra ngoài)
docker run -d --name vn-tl-p8-mock \
  --network vn-traffic-law-assistant_private \
  -v "$PWD/deploy/fixtures":/fixtures:ro -w /fixtures \
  -e MOCK_HOST=0.0.0.0 -e MOCK_PORT=9101 -e MOCK_LLM_DELAY_MS=2500 \
  python:3.13-slim python /fixtures/mock-openrouter.py

# 2) Trong deploy/.env đặt (đang mock nên không cần khoá thật):
#    OPENROUTER_API_KEY=mock-key-khong-dung
#    OPENROUTER_BASE_URL=http://vn-tl-p8-mock:9101/api
#    rồi $DC up -d --wait api   # recreate api để nhận cấu hình mới

# 3) Chạy smoke với ngưỡng gap: 2500ms trễ ở upstream ⇒ gap phải ≥ 1500ms
SMOKE_MIN_FRAME_GAP_MS=1500 deploy/smoke-test.sh http://127.0.0.1:8088

# 4) Xong: xoá mock và trả OPENROUTER_BASE_URL về mặc định
docker rm -f vn-tl-p8-mock
```

`MOCK_LLM_DELAY_MS` chỉ tạo độ trễ cho `/v1/chat/completions` (generator); `/alpha/decisions`
(gate/rerank) trả ngay để không vượt các timeout 3–3.5s của pipeline. Kết quả PASS khẳng định:
`X-Accel-Buffering: no` đi qua nginx và frame đầu tới **trước** khi lượt kết thúc (nếu nginx
buffer, mọi frame sẽ bị giữ tới cuối response và gap xấp xỉ 0).

## Kiểm chứng tải/SSE/khả năng phục hồi (P9-02)

`deploy/p9-stack-test.sh` dựng một project Docker **cô lập theo từng lần chạy**: định danh
`RUN_ID` ngẫu nhiên tạo project `vn-tl-p9-<RUN_ID>`, thư mục riêng
`.dev-stack/p9-load/runs/<RUN_ID>/`, cổng loopback còn trống, subnet không trùng mạng Docker
hiện có và tag image `vn-tl-p9-<RUN_ID>-*` riêng. Script từ chối chạy nếu project, container/
network/volume, thư mục chạy hoặc tag image đã tồn tại; tuyệt đối không đụng stack khác.
Gồm PostgreSQL/pgvector thật, embedding-service ONNX thật, nginx thật và fixture
`mock-openrouter` trong cùng mạng; sau đó chạy `deploy/p9-resilience-test.py` (tải đồng thời
có giới hạn, ngắt SSE giữa chừng, mất embedding, mất Jev xếp hạng, lỗi cổng vào/fallback, khôi
phục sau circuit breaker) rồi chạy `deploy/smoke-test.sh` với ngưỡng chống buffer SSE. Không
gọi OpenRouter thật và không ghi đè image/deploy/.env của stack khác.

Mọi lệnh `docker compose` chạy qua môi trường đã thanh lọc (`env -i`, chỉ giữ `PATH`, `HOME`
và các biến kết nối Docker cần thiết), nên biến shell như `OPENROUTER_API_KEY`,
`OPENROUTER_BASE_URL`, `POSTGRES_PASSWORD`, `SETTINGS_KEY`, `API_IMAGE`, `NGINX_PORT`...
không thể đè lên env-file sinh riêng cho lần chạy. Trước khi build/up, script chạy
`compose config --format json` và kiểm bằng máy rằng cấu hình hiệu lực chỉ trỏ OpenRouter về
mock, dùng khoá giả, đúng project/cổng/subnet/image/mount read-only — không in config hoặc
khoá. Có thể kiểm riêng bước này bằng `P9_PREFLIGHT_ONLY=1` (không build/up, tự dọn env tạm).

```bash
CORPUS_DIR_HOST=/duong-dan/corpus_v2 \
EMBEDDING_MODEL_HOST_DIR="$HOME/.cache/vn-traffic-law-assistant/vietnamese_embedding/onnx" \
deploy/p9-stack-test.sh
# Giữ stack để xem log: thêm P9_KEEP_STACK=1 (env tạm được giữ; lệnh down -v an toàn in ở cuối)
```

Fixture đọc chế độ tiêm lỗi từ biến `MOCK_CONTROL_FILE` (mặc định `normal`): `fail_rerank`
(lỗi câu hỏi `score`), `fail_gate` (lỗi câu hỏi `gate`), `fail_all`, `fail_completions`.
`p9-resilience-test.py` ghi report JSON (mặc định
`.dev-stack/p9-load/runs/<RUN_ID>/report.json`, gitignored) kèm số client/lượt, tỷ lệ thành
công, p95, trace/đặt giữ đã chốt sổ và các ca degraded; đây là bằng chứng P9-02 cục bộ
**không phải** kết quả Golden Set/ablation P7.

Khi không đặt `P9_KEEP_STACK=1`, trap `EXIT` chỉ dọn tài nguyên đã xác nhận thuộc project của
lần chạy này (sau khi đã kiểm không tồn tại trước đó), dùng `compose down -v` **không** kèm
`--remove-orphans`, xoá đúng tag image của lần chạy, rồi xoá env-file/override/control tạm;
report/log không chứa bí mật được giữ lại trong thư mục chạy. Nếu build lỗi trước khi `up`,
script không gọi `down` và không chạm project khác. Lần chạy nào cũng có `RUN_ID` mới; biến
`P9_RUN_ID` chỉ dùng khi cần tái hiện/kiểm thử collision và cũng bị từ chối nếu đã tồn tại.

## Nghiệm thu lõi MCP Chặng 1 qua TLS cục bộ (T07)

`deploy/t07-stack-test.sh` dựng một project Compose cô lập theo từng lần chạy
(`vn-tl-t07-<RUN_ID>`, thư mục `.dev-stack/t07/runs/<RUN_ID>`, cổng loopback, subnet và tag
image riêng), dùng **Nginx TLS thật** với chứng chỉ tự ký chỉ tin cho `localhost`/`127.0.0.1`
và `MCP_AUTH_MODE=static_token` (token sinh riêng, không bao giờ dùng `none` qua proxy).
PostgreSQL/pgvector, embedding-service ONNX và nạp corpus là thật; OpenRouter thay bằng
`deploy/fixtures/mock-openrouter.py` nên không gọi mạng hay phát sinh chi phí thật. Sau khi
stack healthy, script chạy:

- `deploy/t07-core-gate.py` — client MCP độc lập (thư viện chuẩn, TLS tin CA cục bộ): kiểm
  HTTP/headers `/mcp` (405 GET, không 307, `X-Accel-Buffering: no`, security headers),
  `initialize` → notification `202` → `tools/list` đúng 4 tool chỉ đọc → gọi từng tool;
  cùng địa chỉ bãi bỏ `55/VBHN-VPQH@2026-03-23 Điều 62 Khoản 7` thì search loại và lookup báo
  `bi_bai_bo`; kiểm cảnh báo phạm vi/citation; kiểm `X-Real-IP` giả bị nginx ghi đè.
- Tải hỗn hợp: burst MCP đồng thời với chat/auth — ghi cấu hình slot/timeout, xác nhận trần
  3 slot/principal, sau burst slot giải phóng, `mcp_calls` toàn `ok` với `cost_usd=0`,
  `rerank_used=false`, không tạo `traces`/khoản giữ ngân sách cho MCP, chat/auth vẫn phục vụ.
- Recreate `api` sang IP mới (không reload nginx) rồi gọi lại `/mcp` để chứng minh DNS động.
- `deploy/smoke-test.sh` qua cùng TLS proxy để xác nhận toàn bộ `/api/*`, Admin/Chat SPA và
  SSE không bị ảnh hưởng.

```bash
CORPUS_DIR_HOST=/duong-dan/corpus_v2 \
EMBEDDING_MODEL_HOST_DIR="$HOME/.cache/vn-traffic-law-assistant/vietnamese_embedding/onnx" \
deploy/t07-stack-test.sh
# Giữ stack để xem log: T07_KEEP_STACK=1; kiểm nhanh cô lập + TLS config không build/up:
# T07_PREFLIGHT_ONLY=1 deploy/t07-stack-test.sh
```

Report (không chứa token/bí mật) nằm ở `.dev-stack/t07/runs/<RUN_ID>/report.json` cùng
`dns-check.json` và `smoke.log`; script tự dọn project/volume/image riêng khi kết thúc. Đây là
bằng chứng **cục bộ với TLS tự ký**, không thay thế nghiệm thu domain/TLS công khai hay
staging thật (vẫn nằm ngoài phạm vi repo).

## Nghiệm thu OAuth qua HTTPS (T13) và checklist staging (T14/T15)

Chặng 2 bổ sung proxy `/oauth/`, `/.well-known/` và route SPA `/mcp-consent` trong
`deploy/nginx.conf`, wiring `MCP_AUTH_MODE=oauth`, `MCP_OAUTH_ISSUER` (HTTPS origin),
`MCP_OAUTH_ALLOW_LOOPBACK_REDIRECTS=false` (scope `mcp:read`) trong `deploy/docker-compose.yml`
và `deploy/.env.example`. Client smoke HTTPS độc lập `deploy/t13-oauth-smoke.py` kiểm từ
discovery, DCR, đăng nhập, consent, gọi đủ 4 công cụ MCP, refresh token tới thu hồi grant và
ghi report đã che dữ liệu nhạy cảm. Hướng dẫn chạy, cấu hình production/staging và checklist
thủ công bắt buộc cho Claude.ai (T14) / ChatGPT (T15) nằm ở
[`staging-oauth-runbook.md`](staging-oauth-runbook.md). Không chạy staging thật nếu chưa có hạ
tầng HTTPS/domain và tài khoản thử nghiệm được phép; không suy kết quả host này từ host khác.

## Vòng đời, dữ liệu và log

- Ở chế độ OAuth, API dọn tối đa 500 grant mỗi giờ, bắt đầu sau vòng dọn đầu tiên
  (khoảng một phút sau khởi động). Giữ grant thêm 30 ngày sau hạn tuyệt đối, kể cả khi
  đã thu hồi sớm. Xoá grant sẽ xoá code và mọi thế hệ token tương ứng, không xoá
  `mcp_calls`. Lần dùng gần nhất qua `/mcp` được cập nhật tối đa một lần mỗi phút.
- Nếu dùng cổng HTTPS không chuẩn, ví dụ `mcp.example.vn:8443`, TLS proxy phải giữ
  nguyên `Host` gồm cả cổng để `/mcp` đối chiếu với `MCP_ALLOWED_HOSTS`.

| Lệnh | Hành vi |
| --- | --- |
| `$DC restart api` | Khởi động lại API với **nguyên mount/env hiện tại** — dùng sau khi đổi cấu hình bên trong mount (ví dụ nạp corpus bằng `load-corpus` trực tiếp) để dựng lại BM25/`doc_aliases`. Đổi `CORPUS_DIR_HOST` thì phải `$DC up -d --wait` (recreate), xem mục Nâng `corpus_vX`. |
| `$DC down` | Dừng container, **giữ** volume `pgdata`; `up` lại là tiếp tục dữ liệu cũ. |
| `$DC down -v` | Xoá cả volume — chỉ dùng khi muốn DB trắng (migration + `bootstrap` sẽ dựng lại). |
| `$DC exec postgres psql` | Truy vấn vận hành (xem lệnh đầy đủ ở mục Backup và restore); không cần publish cổng DB. Trong container, `POSTGRES_USER`/`POSTGRES_DB` là biến môi trường đã đặt bởi compose — lệnh luôn nhắm đúng role/DB kể cả khi cấu hình khác mặc định. |

Restart policy là `unless-stopped` cho mọi service dài hạn (one-shot `bootstrap` là `no`). Tắt
container bằng `docker stop`/`docker kill` là "manual stop" nên policy **không** chạy lại; tiến
trình tự chết (crash, OOM) thì container được dựng lại. `api` có `stop_grace_period: 30s` để
trace nền ghi xong trước khi dừng.

## Backup và restore

Dump bằng `pg_dump -Fc` trong container, cất ngoài máy; restore vào **database thử nghiệm** để
kiểm trước khi động vào DB thật. Role/DB lấy từ biến môi trường **trong container**
(`$POSTGRES_USER`/`$POSTGRES_DB` do compose đặt) nên đúng cả khi cấu hình khác mặc định;
không source `deploy/.env` vào shell host (dọ dính bí mật vào lịch sử lệnh).

```bash
DC="docker compose --env-file deploy/.env -f deploy/docker-compose.yml"

# 1) Backup (ghi ra host, kèm checksum)
$DC exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > traffic_law-$(date +%F).dump
sha256sum traffic_law-$(date +%F).dump

# 2) Diễn tập restore vào DB tạm trong cùng instance
$DC exec -T postgres sh -c 'createdb -U "$POSTGRES_USER" traffic_law_restore_check'
$DC exec -T postgres sh -c 'pg_restore -U "$POSTGRES_USER" -d traffic_law_restore_check --no-owner' < traffic_law-$(date +%F).dump

# 3) So sánh trước khi tin bản backup (hai dòng kết quả phải giống hệt nhau)
# Dùng chr(124) thay '|' trong SQL để né xung đột dấu nháy giữa hai cấp shell.
COUNTS_SQL="SELECT (SELECT count(*) FROM documents), (SELECT count(*) FROM chunks), (SELECT dataset_version FROM corpus_meta), (SELECT md5(string_agg(chunk_id || text, chr(124) ORDER BY chunk_id)) FROM chunks);"
$DC exec -T postgres sh -c "psql -U \"\$POSTGRES_USER\" -d \"\$POSTGRES_DB\" -tAc \"$COUNTS_SQL\""
$DC exec -T postgres sh -c "psql -U \"\$POSTGRES_USER\" -d traffic_law_restore_check -tAc \"$COUNTS_SQL\""

$DC exec -T postgres sh -c 'dropdb -U "$POSTGRES_USER" traffic_law_restore_check'
```

Restore đè lên DB chính (sự cố thật): dừng `api` trước, `pg_restore --clean --if-exists` vào DB
chính, rồi `$DC up -d --wait api`. `pg_dump` bản này chứa cả extension (`vector`, `unaccent`,
`pg_trgm`) nên DB đích không cần dựng tay.

## Nâng `corpus_vX`

Nguyên tắc: **bootstrap và `api` phải dùng cùng mount corpus, và DB phải cùng bộ
`(dataset_version, sha256(MANIFEST))` với đĩa** — API kiểm hai giá trị này lúc khởi động
(`CorpusVersionMismatchError` trong log nếu lệch) thay vì trích dẫn sai. Vì thế tuyệt đối
không `$DC restart api` sau khi nạp corpus mới: `restart` giữ nguyên bind-mount cũ (chỉ
recreate bằng `up` mới áp cấu hình mới), API sẽ thấy DB đã lên bộ dữ liệu mới trong khi đĩa
vẫn corpus cũ và **từ chối khởi động**. Cửa sổ bảo trì: `api` bị dừng trong lúc nạp.

Backend ghim `dataset.json.version` (hiện `2.0`) nên bản nâng nội dung giữ nguyên version,
chỉ `sha256(MANIFEST.sha256)` thay đổi; version mới thực sự cần kèm thay đổi code backend.

1. **Trước khi nạp** (vẫn đang phục vụ bình thường): đặt corpus mới ở thư mục riêng trên host,
   chạy `sha256sum -c MANIFEST.sha256` và đối chiếu `dataset.json.version`; chụp backup theo
   mục trên. `load-corpus` sẽ tự kiểm lại toàn bộ trước khi ghi.
2. **Cửa sổ bảo trì — dừng API**: `$DC stop api` (nginx sẽ trả `502`/`504` tạm thời).
3. **Đổi cấu hình bền vững**: sửa `CORPUS_DIR_HOST=<thư mục mới>` trong `deploy/.env` (không
   truyền env chỉ cho một lần `run` — mount phải trôi theo mọi recreate sau này).
4. **Recreate cùng lúc bootstrap + api**: `$DC up -d --wait`. Compose thấy cấu hình của cả
   hai service đổi (mount mới) nên recreate cả hai: bootstrap kiểm toàn vẹn, `TRUNCATE` rồi
   nạp corpus mới trong **một transaction** (lỗi giữa đường thì DB quay về dữ liệu cũ), xong
   mới tới `api` khởi động với đúng mount đó.
5. **Kiểm trước khi đóng cửa sổ**:
   - `$DC ps` — `api` healthy, `bootstrap` `Exited (0)`.
   - `$DC exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "SELECT dataset_version, manifest_sha256 FROM corpus_meta;"'` — khớp `sha256sum MANIFEST.sha256` của thư mục mới.
   - `docker inspect` mount `/srv/corpus_v2` của container `api` trỏ đúng thư mục mới.
   - `deploy/smoke-test.sh` — health, `%2F`, Admin, SSE đều PASS.
6. **Rollback** (trả lại cặp DB + corpus cùng lúc): `$DC stop api` → restore dump của bước 1
   vào DB chính (`pg_restore --clean --if-exists`, xem mục Backup và restore) → trả
   `CORPUS_DIR_HOST` về thư mục cũ trong `deploy/.env` → `$DC up -d --wait` → kiểm như bước 5.
   Chỉ restore DB mà không trả mount (hoặc ngược lại) là API lại từ chối khởi động.

## HTTPS, cookie và ranh giới tin cậy

- **TLS không nằm trong stack này**: `deploy/nginx.conf` chỉ nghe HTTP 80 và chỉ publish trên `127.0.0.1`;
  harness T07 chỉ sinh một bản TLS cục bộ riêng trong `.dev-stack/` cho chứng chỉ tự ký.
  Production đặt sau TLS terminator/LB (hoặc thêm `server { listen 443 ssl; ... }` với cert thật)
  rồi mới đổi publish thành `0.0.0.0:80`/`:443`. HSTS bật ở tầng TLS, không bật trong nginx nội bộ.
- **Cookie**: đặt `COOKIE_SECURE=true` khi ingress đã có HTTPS (cookie `Secure` không gửi được qua
  HTTP). `ALLOWED_ORIGINS` phải là origin công khai thật (`https://<domain>`); sai origin là mọi
  lệnh ghi bị 403.
- **Ranh giới IP**: nginx **ghi đè** `X-Real-IP = $remote_addr`; API chỉ tin header đó khi socket IP
  nằm trong `TRUSTED_PROXY_IPS` (mặc định đúng IP tĩnh `${NGINX_IP}` của nginx trên mạng nội bộ) và
  không bao giờ đọc `X-Forwarded-For` thô (ADR-0008). Nếu đặt thêm LB **trước** nginx, phải bật
  `real_ip_header X-Forwarded-For` + `set_real_ip_from <dải LB>` trong nginx để `$remote_addr` vẫn
  là IP người dùng; không đổi `TRUSTED_PROXY_IPS` (vẫn chỉ là IP nginx).
- **Local**: client từ host vào cổng publish đi qua gateway của mạng Docker, nên `$remote_addr` mà
  nginx thấy là IP gateway (mọi client trên máy chung một IP) — hạn mức guest/rate limit chỉ tách
  đúng theo IP thật khi có client từ ngoài hoặc qua LB.
- **Mạng nội bộ**: dải `${COMPOSE_SUBNET}` mặc định `172.31.240.0/24`; đổi nếu trùng mạng Docker/LAN
  đang có. `NGINX_IP` phải nằm trong dải này vì API dùng chính nó cho `TRUSTED_PROXY_IPS`.

## Giới hạn của lần nghiệm thu local

Nghiệm thu P8 chạy trên một máy sạch cục bộ: không domain/TLS thật, không staging/VPS, không gọi
OpenRouter thật (provider thay bằng upstream treo/cục bộ để đo SSE mà không phát sinh chi phí),
không tải model qua mạng trong lúc chạy. Các phần **chưa** nghiệm thu: chứng chỉ TLS + HSTS thật,
DNS/domain, đa máy/HA (API vẫn là 1 process, ADR-0009), sao lưu tự động theo lịch.
