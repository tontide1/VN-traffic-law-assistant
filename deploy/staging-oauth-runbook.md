# Runbook nghiệm thu OAuth MCP qua HTTPS (T13) và checklist staging (T14/T15)

Tài liệu vận hành cho Chặng 2: cấu hình proxy Nginx + smoke HTTPS độc lập (T13), rồi xác minh
thủ công trên Claude.ai (T14) và ChatGPT (T15). **Chưa** chạy staging thật trong repo này:
chỉ chạy khi đã có hạ tầng HTTPS/domain và tài khoản thử nghiệm được phép.

## 1. Điều kiện tiên quyết

- Backend Chặng 2 đã sẵn sàng: discovery, DCR, `GET/POST /oauth/authorize`, `/oauth/consent`,
  `/oauth/token`, `/oauth/account/connections` và kiểm `audience`/`grant` ở `/mcp`.
- Chat SPA đã sẵn sàng route `/mcp-consent` (hiển thị tên ứng dụng, miền callback, quyền đọc)
  và mục quản lý **Kết nối OAuth MCP**.
- Ingress chạy đúng `deploy/nginx.conf`: `/mcp`, `/oauth/`, `/.well-known/` → backend;
  `/mcp-consent` → Chat SPA (`web-chat`), giữ nguyên bảo vệ T07 và header của luồng uỷ quyền.
- TLS công khai hợp lệ (hoặc TLS terminator/LB đặt trước nginx theo mục HTTPS trong
  [`README.md`](README.md)); `COOKIE_SECURE=true` và không bật loopback redirect ở staging.

## 2. Cấu hình production/staging

Tạo `deploy/.env` từ `deploy/.env.example` rồi đặt tối thiểu:

```dotenv
MCP_AUTH_MODE=oauth
# HTTPS origin công khai, không có dấu / cuối; resource discovery là <issuer>/mcp
MCP_OAUTH_ISSUER=https://mcp.example.vn
MCP_OAUTH_ALLOW_LOOPBACK_REDIRECTS=false
COOKIE_SECURE=true
ALLOWED_ORIGINS=https://mcp.example.vn
MCP_ALLOWED_HOSTS=mcp.example.vn
```

- Scope OAuth duy nhất là `mcp:read` (backend cố định; client xin đúng scope này, không mở rộng
  lúc refresh).
- Production khi bật MCP **chỉ** dùng `MCP_AUTH_MODE=oauth`; không dùng `none`,
  `static_token` hay `oauth_or_static` qua nginx. `static_token` chỉ còn cho thử nghiệm TLS
  cục bộ T07.
- Kiểm cấu hình proxy hiệu lực và khởi động lại stack:

```bash
DC="docker compose --env-file deploy/.env -f deploy/docker-compose.yml"
$DC config --format json >/dev/null
$DC up -d --build --wait
$DC ps
```

Kiểm nhanh qua nginx (thay `https://mcp.example.vn` bằng origin thật):

```bash
curl -fsS https://mcp.example.vn/.well-known/oauth-protected-resource
curl -fsS https://mcp.example.vn/.well-known/oauth-authorization-server
# Phải 401 kèm WWW-Authenticate: Bearer resource_metadata="https://mcp.example.vn/.well-known/oauth-protected-resource"
curl -si -X POST https://mcp.example.vn/mcp -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize"}'
# Phải 200 text/html (index.html của Chat SPA) kèm Cache-Control: no-store và Referrer-Policy: no-referrer
curl -si 'https://mcp.example.vn/mcp-consent?request_id=kiem-tra-proxy'
```

## 3. Smoke HTTPS độc lập (T13)

`deploy/t13-oauth-smoke.py` là client chỉ dùng thư viện chuẩn, không tự redirect, đi trọn luồng
bằng chính các URL discovery công bố:

1. `GET /.well-known/oauth-protected-resource` và `/.well-known/oauth-authorization-server`
   (issuer HTTPS, resource `/mcp`, endpoint dưới `/oauth/`, PKCE `S256`, public client `none`,
   scope `mcp:read`, không quảng bá CIMD).
2. `POST /mcp` chưa token → `401` + `WWW-Authenticate: Bearer resource_metadata="..."` tuyệt đối.
3. Dynamic Client Registration (`POST /oauth/register`) với callback HTTPS chính xác.
4. Đăng nhập tài khoản thử nghiệm (`POST /api/auth/login`) → cookie phiên có thuộc tính `Secure`.
5. `GET /oauth/authorize` → chuyển hướng `/mcp-consent?request_id=...`; tải `/mcp-consent`
   qua nginx để xác nhận đúng Chat SPA, `Cache-Control: no-store`, `Referrer-Policy: no-referrer`.
6. `GET /oauth/consent` thiếu phiên bị từ chối; có phiên trả `client_name`, `redirect_host`,
   `scope=mcp:read`, `csrf_nonce`.
7. `POST /oauth/authorize` JSON `{request_id, csrf_nonce, decision:"allow"}` → `redirect_url`
   trả nguyên `state` + authorization code; đổi code PKCE tại `token_endpoint` lấy access/refresh
   token (không lưu vào report).
8. Gọi `/mcp` (Bearer): `GET /mcp` = 405, `initialize`, notification 202, `tools/list` đúng 4
   tool chỉ đọc và gọi đủ 4 tool `search_traffic_law`, `lookup_legal_address`,
   `list_documents`, `get_document`.
9. Refresh token: xoay cả access lẫn refresh token, access mới gọi `/mcp` được; scope không mở
   rộng.
10. `GET /oauth/account/connections` bằng cookie thấy đúng grant vừa tạo với đủ trường
    `grant_id, client_name, created_at, expires_at, last_used_at`; Bearer MCP bị từ chối ở
    endpoint tài khoản.
11. `DELETE /oauth/account/connections/{grant_id}` → `204`; sau đó access token cũ bị `/mcp`
    từ chối `401` kèm discovery, refresh token cũ bị từ chối, grant biến mất khỏi danh sách.

T07 kiểm `X-Accel-Buffering: no` trực tiếp tại Nginx cho cả GET và POST `/mcp`.
[Cloudflare loại header này](https://developers.cloudflare.com/fundamentals/reference/http-headers/)
trước khi trả phản hồi cho client. T13 kiểm `Content-Type: application/json` cho phản hồi MCP
`200` và vẫn từ chối giá trị buffering khác `no` nếu có. Trường `mcp_tools.x_accel_buffering`
ghi giá trị nhận được khi `initialize` (`null` nếu vắng mặt), không đo độ trễ SSE của chat.

Chạy với tài khoản thử nghiệm (không truyền mật khẩu qua dòng lệnh):

```bash
python3 deploy/t13-oauth-smoke.py \
  --base-url https://mcp.example.vn \
  --email t13-smoke@example.vn \
  --password-file /duong-dan/mat-khau-600 \
  --report .dev-stack/t13/report.json
```

- `--origin` mặc định bằng `--base-url`; `--ca-cert <pem>` dùng cho CA nội bộ/TLS tự ký cục bộ.
- Có thể dùng `T13_SMOKE_EMAIL` và `T13_SMOKE_PASSWORD` (biến môi trường) thay cho `--email` và
  `--password-file`. Không dùng `--register` trên staging; cờ này chỉ dành cho stack cô lập
  trắng DB.
- `--client-name` và `--redirect-uri` chỉ đổi khi cần; callback mặc định là HTTPS chính xác
  `https://smoke-client.example/callback` (client chỉ đọc `code` từ `redirect_url`, không mở
  cổng callback).
- Stack local: dựng project Compose cô lập có Nginx TLS tự ký (cùng cách `deploy/t07-stack-test.sh`)
  với `MCP_AUTH_MODE=oauth`, `MCP_OAUTH_ISSUER=https://localhost:<port>`,
  `MCP_OAUTH_ALLOW_LOOPBACK_REDIRECTS=false`, `COOKIE_SECURE=true`,
  `ALLOWED_ORIGINS=https://localhost:<port>`, `MCP_ALLOWED_HOSTS=localhost,127.0.0.1`; chạy
  client với `--base-url https://localhost:<port> --ca-cert <cert>`.

### Bằng chứng và che dữ liệu

Report JSON chỉ chứa tên bước, cờ kiểm tra, `scope`, `expires_in`, thời lượng và trạng thái;
**không** chứa access token, refresh token, authorization code, cookie phiên, `request_id`,
`csrf_nonce`, PKCE verifier, `client_id`, email, mật khẩu hay `grant_id`. Khi dán vào ticket,
chỉ dán report đã che cùng ngày/chạy, môi trường, kết quả từng bước và giới hạn; không dán URL
đầy đủ có `code`/`state`/`request_id`, không dán cookie hay token.

Kiểm log nginx sau khi chạy smoke (không còn query OAuth hay Referer nhạy cảm):

```bash
$DC logs --no-color nginx | tail -n 200
# Phải thấy path rút gọn kiểu "GET /oauth/authorize" hoặc "GET /index.html"
# (rewrite nội bộ của /mcp-consent), KHÔNG thấy state=, request_id=, code=,
# csrf_nonce= hay Referer/callback nhạy cảm.
```

Khi có lỗi, đối chiếu mã HTTP trả cho client với `us` (trạng thái upstream) và các mốc
tính bằng giây: `uct` (kết nối), `uht` (nhận header), `urt` (phản hồi), `rt` (toàn yêu cầu).
Dấu `-` nghĩa là không có số liệu cho mốc đó.

- Với 502/504 không có `uct`, kiểm tra DNS và kết nối từ nginx đến `api:8000`.
  Có `uct` nhưng thiếu `uht` thì kiểm tra timeout và log API cùng thời điểm.
  Có `uht` và `us=5xx` thì kiểm tra phản hồi lỗi từ API.
- Với 429 tại `POST /oauth/token`, kiểm tra ngưỡng chung 120 yêu cầu/IP trong 60 giây
  cho đổi code và refresh, kể cả yêu cầu lỗi. Nếu nhiều client cùng bị chặn, kiểm tra
  ranh giới IP của LB theo `deploy/README.md` trước khi thay đổi ngưỡng.
- Không hạ mức `crit` trong khối HTTP để chẩn đoán: error log có thể kèm query và Referer.
  Lỗi tiến trình ngoài HTTP vẫn được ghi từ mức `error`.

## 4. Checklist người vận hành — Claude.ai (T14) và ChatGPT (T15)

Mỗi host phải được xác minh độc lập bằng tài khoản thử nghiệm được phép; **không** suy từ host
khác, từ ASGI hay từ smoke client. Chưa thử đủ các bước dưới đây thì chưa công bố hỗ trợ host
đó. Điền kết quả và giới hạn vào Comments của ticket T14/T15 tương ứng (không ghi bí mật).

Thông tin chung cho từng lần chạy:

- Ngày/giờ (UTC+7):
- Môi trường (URL HTTPS công khai, commit/bản triển khai):
- Người thực hiện + tài khoản thử nghiệm được phép (không ghi email/mật khẩu vào ticket):
- T13 smoke report đã chạy trước đó (đường dẫn/tóm tắt đã che):

### Các bước bắt buộc (làm giống nhau cho từng host)

| # | Bước | Claude.ai (T14) | ChatGPT (T15) | Ghi chú/giới hạn |
| --- | --- | --- | --- | --- |
| 1 | Nhập **một URL** HTTPS `/mcp` (connector/app), host tự gọi discovery | [ ] Đạt / [ ] Không đạt | [ ] Đạt / [ ] Không đạt | |
| 2 | Host đăng ký client (DCR) và nhận callback hợp lệ | [ ] Đạt / [ ] Không đạt | [ ] Đạt / [ ] Không đạt | |
| 3 | Đăng nhập bằng tài khoản thử nghiệm qua HTTPS | [ ] Đạt / [ ] Không đạt | [ ] Đạt / [ ] Không đạt | |
| 4 | Màn hình Consent hiển thị đúng tên ứng dụng, miền callback, quyền đọc `mcp:read`; bấm cho phép | [ ] Đạt / [ ] Không đạt | [ ] Đạt / [ ] Không đạt | |
| 5 | Danh sách công cụ hiện đủ 4: `search_traffic_law`, `lookup_legal_address`, `list_documents`, `get_document` | [ ] Đạt / [ ] Không đạt | [ ] Đạt / [ ] Không đạt | |
| 6 | Gọi từng công cụ và nhận kết quả đúng (có cảnh báo phạm vi Kho văn bản/citation) | [ ] Đạt / [ ] Không đạt | [ ] Đạt / [ ] Không đạt | |
| 7 | Refresh: sau khi access token hết hạn (hoặc dùng lại sau >1 giờ), host tự refresh trong grant, không đòi đăng nhập lại | [ ] Đạt / [ ] Không đạt | [ ] Đạt / [ ] Không đạt | |
| 8 | Thu hồi trong Chat SPA → mục **Kết nối OAuth MCP**: grant xuất hiện và bấm thu hồi thành công | [ ] Đạt / [ ] Không đạt | [ ] Đạt / [ ] Không đạt | |
| 9 | Sau thu hồi, gọi công cụ từ host bị chặn (không còn dữ liệu); host báo cần xác thực lại | [ ] Đạt / [ ] Không đạt | [ ] Đạt / [ ] Không đạt | |
| 10 | Kết nối lại từ host thành công (consent lại) | [ ] Đạt / [ ] Không đạt | [ ] Đạt / [ ] Không đạt | |

### Kết quả từng bước (ghi rõ lỗi nếu có, đã che token/bí mật)

**T14 — Claude.ai**

- Ngày/giờ:
- Môi trường:
- Bước 1–10 (đạt/không đạt + mô tả ngắn):
- Giới hạn/quan sát được:
- Kết luận: [ ] Đạt đủ điều kiện công bố / [ ] Chưa đạt

**T15 — ChatGPT**

- Ngày/giờ:
- Môi trường:
- Bước 1–10 (đạt/không đạt + mô tả ngắn):
- Giới hạn/quan sát được:
- Kết luận: [ ] Đạt đủ điều kiện công bố / [ ] Chưa đạt

Lưu ý ghi bằng chứng: chỉ ghi ngày, môi trường, kết quả từng bước và giới hạn; tuyệt đối không
ghi token, cookie, authorization code, `request_id`, `csrf_nonce`, mật khẩu hay key. Không
công bố hỗ trợ một host khi chưa hoàn tất đủ 10 bước cho chính host đó.
