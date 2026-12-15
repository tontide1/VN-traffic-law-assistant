# Remote MCP Server và Xác thực OAuth 2.1 cho trợ lý AI bên ngoài

Status: active
Supersedes: -
Superseded-by: -

Mở rộng hệ thống bằng một Remote MCP Server (Streamable HTTP) để các trợ lý AI bên ngoài (Claude.ai Connectors, ChatGPT Apps, Claude Desktop, Cursor và các MCP client chuẩn) tra cứu trực tiếp **Kho văn bản** pháp luật giao thông đường bộ Việt Nam cùng **Bước cấu trúc pháp lý** của hệ thống.

MCP là **đường đọc tra cứu riêng**, không phải cờ bỏ **Cổng vào** của luồng chat. Các ràng buộc của [ADR-0003](0003-tiered-citation-check-policy.md) và [ADR-0010](0010-p7-release-evaluation.md) vẫn giữ nguyên cho luồng chat web, và không dùng kết quả nghiệm thu eval của chat để tuyên bố chất lượng câu trả lời do trợ lý AI bên ngoài tự sinh.

## Kiến trúc triển khai, biên HTTP và lộ trình 2 chặng

- **Mount trực tiếp trong `backend`**: Phục vụ endpoint `/mcp` (và ở Chặng 2 là `/oauth/*`, `/.well-known/oauth-protected-resource`, `/.well-known/oauth-authorization-server`) trong cùng tiến trình FastAPI (`traffic_law_chatbot`, 1 process uvicorn theo [ADR-0009](0009-backend-v1-foundations.md)) để dùng chung chỉ mục BM25 trong RAM, pool PostgreSQL/`pgvector`, client `embedding-service` (ONNX vẫn ở process riêng) và hệ thống tài khoản mà không nhân đôi bộ nhớ hay thêm container.
- **Giữ nguyên 100% hợp đồng `/api/*`**: Mọi route MCP và OAuth (kể cả API cài đặt MCP và quản lý kết nối cho người dùng) đặt ngoài prefix `/api/` để không phá hợp đồng `frontend/` (kể cả `PATCH /api/auth/me`) và bộ kiểm `test_api_contract.py`.
- **Giao thức Streamable HTTP (stateless) và ma trận fail-closed**:
  - Bốn công cụ chỉ đọc không cần server push: dùng chế độ Streamable HTTP **stateless** (POST trả JSON, notification đã nhận trả `202` rỗng, GET không mở SSE trả `405`). Quản lý lifespan của MCP SDK bên trong lifespan cha của FastAPI và dừng trước khi đóng pool DB.
  - Mặc định **tắt** route `/mcp` (`MCP_AUTH_MODE=disabled`) khi chưa cấu hình tường minh. `none` chỉ được phép trên loopback dev (không publish qua Nginx/tunnel); `static_token` chỉ dùng để thử nghiệm qua TLS với token ngẫu nhiên đủ mạnh; môi trường production chỉ cho phép `oauth` (từ chối `oauth_or_static` vì đường tĩnh không chịu thu hồi tài khoản).
  - Bearer token là nguồn danh tính duy nhất tại `/mcp` (không dùng cookie phiên làm dự phòng). Kiểm tra `Host` và `Origin` trên cả GET/POST (`Origin` hiện diện không hợp lệ → `403`, không đòi `Origin` từ client máy chủ không gửi header này). Nginx proxy chính xác `/mcp`, `/oauth/` và `/.well-known/` không để 307 sang `/mcp/`, giữ DNS động, ghi đè `X-Real-IP`, include lại security headers và không ghi log query OAuth/Referer nhạy cảm.
- **Triển khai 2 chặng**:
  - **Chặng 1 (Lõi MCP)**: Streamable HTTP stateless tại `/mcp`, 4 công cụ tra cứu, bảng `mcp_calls`, mở rộng `budget_reservations` hỗ trợ `mcp_call_id`, hạn mức riêng và chế độ `disabled|none|static_token`. Không thay đổi giao diện người dùng.
  - **Chặng 2 (OAuth 2.1 & Production)**: OAuth 2.1 (Authorization Code + PKCE `S256` + Dynamic Client Registration tuỳ chọn cho trải nghiệm 1 URL + `resource` audience + bảng `oauth_grants`), màn hình **Cho phép (Consent)** tại route SPA riêng `/mcp-consent`, cài đặt MCP ngoài `/api/*` trên Chat SPA, và cấu hình HTTPS/TLS công khai.

## Bề mặt 4 công cụ MCP và bất biến pháp lý

Phơi bày đúng 4 công cụ có schema chuẩn hoá, đính kèm siêu dữ liệu phạm vi **Kho văn bản** (`50 văn bản giao thông đường bộ`, mốc dữ liệu `06/10/2026`, `chưa phủ phụ lục biển báo QCVN 41`) và dùng ngày nghiệp vụ từ `Clock` (khác mốc đóng băng dữ liệu).

1. `search_traffic_law(query, limit=8)` — Kiểm độ dài `query` (1..500 ký tự), clamp `limit` (`1..10`). Trích **Địa chỉ pháp lý** tất định → truy hồi lai BM25 + `pgvector` + RRF → xếp lại Jev (chỉ khi thoả bảng quyết định bên dưới) → **Bước cấu trúc pháp lý** với chính sách **tách biệt cho search: `allow_pinned_stubs = False`** (chặn hoàn toàn **Đoạn trích** bãi bỏ kể cả khi `query` nêu đích danh Điều đã bãi bỏ, và kiểm lại tập cuối sau khi kéo liên kết). Không cắt `[:limit]` làm mất **Sửa đổi hậu văn bản** bắt buộc; nếu `limit` quá nhỏ (vd. `limit=1`) không chứa đủ sửa đổi thì đánh dấu bằng chứng chưa đủ và chỉ rõ địa chỉ sửa đổi cần đọc tiếp.
2. `lookup_legal_address(address)` — Kiểm độ dài `address` (1..500 ký tự). Phân giải đúng nút đích trên cây `provisions` trước (phân biệt chính xác Điều, Khoản, Điểm kể cả `d`/`đ` và chuẩn hoá alias sang **Văn bản hợp nhất**), sau đó mới tìm **Đoạn trích** chứa đích và liên kết **Sửa đổi hậu văn bản**. Phân biệt rõ các trạng thái kết quả: `found`, `not_found`, `ambiguous`, `metadata_only`, bãi bỏ toàn phần và bãi bỏ một phần; chỉ trả văn bản thay thế khi có quan hệ chứng minh trong đồ thị. Tách riêng `trang_thai` văn bản với `hieu_luc` điều khoản, biểu diễn đoạn bãi bỏ một phần và ngày áp dụng riêng bằng dữ liệu có cấu trúc.
3. `list_documents(status=None)` — Liệt kê danh mục 50 **Văn bản pháp luật** trong **Kho văn bản** (`doc_id`, `so_hieu`, `ten`, `trang_thai`, `loaded`, `ghi_chu`), không trả nội dung điều khoản.
4. `get_document(doc_id, article=None, offset=0, limit=50, cursor=None)` — Lọc theo ID Điều đã chuẩn hoá và hậu duệ có dấu phân cách (Điều 6 khác Điều 60), đếm tổng cùng điều kiện và phân trang ngay tại SQL. Áp dụng trần byte cho cả `content` và `structuredContent` (corpus có dòng tới `34.288` ký tự), trả `next_offset`/`next_cursor` thực tế (hỗ trợ đọc tiếp chính xác bên trong một dòng quá lớn qua `cursor` mờ mà không lặp hay mất ký tự); trả kèm `loaded`, lý do thiếu thân và cảnh báo hiệu lực.

## Jev rerank 2 tầng và Giới hạn ngân sách chung

- **Bảng quyết định tường minh**: Chỉ `search_traffic_law` khi có ứng viên mới xét điều kiện:
  `mcp.allow_rerank AND has_effective_openrouter_key AND (oauth_mode ? account.mcp_rerank_enabled : mcp.default_rerank)`.
  Không cho tham số công cụ ghi đè cờ này. Đọc `DecisionClient` hiện hành từ `app.state` ở mỗi lời gọi để luôn khớp khi quản trị viên thay khoá OpenRouter lúc chạy. Thông báo rõ trên UI khi bật rằng truy vấn sẽ được gửi tới OpenRouter.
- **Mở rộng `budget_reservations` dùng chung sổ `budget_days`**:
  - Tạo bản ghi `mcp_calls` trước khi gọi Jev. Sửa `budget_reservations`: cho `trace_id` nullable (giữ `UNIQUE(trace_id)`), thêm `mcp_call_id UNIQUE REFERENCES mcp_calls(id)` và ràng buộc `CHECK ((trace_id IS NOT NULL) <> (mcp_call_id IS NOT NULL))`. Quyết toán bằng ID khoản giữ (hoặc chủ sở hữu có kiểu); không xoá `mcp_calls` khi còn khoản giữ mở; đường downgrade kiểm tra và không âm thầm xoá lịch sử chi tiêu.
  - Theo [ADR-0008](0008-auth-security-and-budget-reservation.md), **Giới hạn ngân sách** là **ngân sách mềm**: đặt giữ một lần trước lệnh gọi Jev (không đặt giữ khi circuit breaker đã mở), quyết toán đúng một lần kể cả khi huỷ/timeout (giữ dự phòng khi đã gửi nhưng chưa biết phí). Khi hết ngân sách ngày hoặc Jev lỗi/mở breaker, công cụ không trả lỗi mà hạ về **Chế độ vận hành hạn chế** (giữ thứ tự RRF, trả `degraded: true` và danh sách `degraded_reasons` đầy đủ kể cả khi cả dense lẫn Jev cùng lỗi). Hỗ trợ đặt trần chi tiêu phụ cho MCP trên cùng sổ `budget_days` để chừa ngân sách cho luồng chat.

## Tách nhật ký `mcp_calls`, hạn mức và bảo vệ tải chung

- **Bảng `mcp_calls`**: Chỉ ghi các lời gọi đã qua admission (lỗi trước admission như `rate_limited` hay `invalid_input` không INSERT vào `mcp_calls` để tránh phình DB và tự kéo dài cửa sổ chặn). Lưu `id`, `created_at`, `principal_kind` (`account` | `ip` | `static_token` — bất biến kể cả khi `account_id` bị `ON DELETE SET NULL`; chế độ `static_token` dùng cửa sổ hạn mức IP 60/giờ và lock tương ứng), `account_id`, `client_ip_hash` (HMAC có bí mật), `tool_name`, `rerank_used`, `degraded`, `cost_usd`, `latency_ms`, `status` (`running`, `ok`, `error`, `cancelled`), `error_code` (chỉ mã lỗi chuẩn, không lưu câu hỏi, token hay payload). Tách hoàn toàn khỏi `traces` của chat; chưa mở rộng giao diện Admin SPA ở Chặng 1–2.
- **Hạn mức sử dụng & chống race**: Dùng bộ giới hạn riêng cho MCP. Dưới lock theo principal trong tiến trình, kiểm tra hạn mức và ghi nhận bản ghi `running` trước khi thả lock; tính các lời gọi đã qua admission (không đếm lỗi trước admission như `rate_limited` hay `invalid_input` vào quota); dọn bản ghi `running` mồ côi và giải phóng slot trong `finally`; không giữ kết nối DB khi chờ model. Mặc định: **120 lượt/ngày/tài khoản** (theo ngày `Asia/Ho_Chi_Minh`), **60 lượt/giờ trượt/IP**, tối đa **3 lượt song song/principal**.
- **Bảo vệ tải chung**: Đặt trần đồng thời toàn cục cho MCP nhỏ hơn năng lực pool DB/embedding chung để ưu tiên giữ chỗ cho chat và auth; áp dụng deadline toàn lời gọi và timeout chờ slot/DB.

## Xác thực OAuth 2.1 và tách chủ sở hữu route (Chặng 2)

- **Discovery, `resource` và DCR**:
  - Công bố `/.well-known/oauth-protected-resource` và `/.well-known/oauth-authorization-server` theo URL HTTPS chuẩn (`resource` kết thúc bằng `/mcp`, tách biệt với `issuer`). Mọi lỗi chưa xác thực tại `/mcp` trả `401` kèm `WWW-Authenticate: Bearer resource_metadata="<absolute-url>"`; thiếu quyền trả `403`. Ràng buộc `resource` xuyên suốt `authorize → token → kiểm audience mỗi lời gọi`, không mở rộng `scope` lúc refresh.
  - Hỗ trợ Dynamic Client Registration (`POST /oauth/register`) để đạt trải nghiệm nhập 1 URL trên Claude.ai và ChatGPT (cả hai host hiện hỗ trợ nhiều phương thức gồm DCR, CIMD hoặc client đăng ký trước; không quảng bá CIMD khi chưa hỗ trợ). Chốt profile public client (`token_endpoint_auth_method = "none"`) + PKCE `S256`, rate-limit chặt, kiểm `redirect_uri` chính xác (chỉ HTTPS, hoặc `http://localhost`/`127.0.0.1` khi bật cờ dev; cấm wildcard/fragment/userinfo; đối chiếu chính xác cả khi authorize và đổi code).
- **Đơn vị thu hồi `oauth_grants` và chống replay**:
  - Tách bảng `oauth_grants` làm đơn vị **Kết nối OAuth MCP** ổn định (`grant_id`, `account_id`, `client_id`, `resource`, `scope`, `created_at`, `expires_at` tuyệt đối 30 ngày, `revoked_at`), gắn cả `oauth_codes` và từng thế hệ `oauth_tokens` (hash SHA-256 `UNIQUE`) vào `grant_id`.
  - Xoay vòng Refresh Token **không ghi đè hash cũ**: giữ bản ghi đã dùng tới hết cửa sổ replay; đổi code/refresh thực hiện một lần nguyên tử; phát hiện tái sử dụng refresh token đã dùng → thu hồi toàn bộ `oauth_grants` đó và commit thu hồi trước khi trả lỗi.
  - Access Token sống **1 giờ**; Refresh Token xoay vòng trong hạn tuyệt đối **30 ngày** của grant. Mọi lời gọi `/mcp` phải kiểm tra cả hạn/trạng thái của `oauth_grants` và `accounts.locked`, không chỉ hạn Access Token.
  - **Thu hồi đồng bộ**: Tự thu hồi chỉ vô hiệu đúng `oauth_grants` thuộc người dùng được chọn cùng code và mọi thế hệ token của grant đó. Đổi mật khẩu thật (`change_password`), quản trị viên đặt lại mật khẩu hoặc khoá tài khoản (`locked=true`) thì vô hiệu toàn bộ `oauth_grants`, `oauth_codes` chưa đổi và giao dịch consent còn treo của tài khoản đó trong cùng giao dịch (hoặc qua epoch tài khoản). Tuyệt đối **không** móc vào mọi lệnh `update_password` vì luồng đăng nhập cũng rehash mật khẩu.
- **Tách chủ sở hữu route Consent và API tài khoản MCP**:
  - Backend sở hữu `GET /oauth/authorize` (kiểm tham số OAuth, tạo giao dịch consent ngắn hạn trong DB và chuyển hướng tới route SPA riêng `/mcp-consent?request_id=<opaque-id>`), `GET /oauth/consent?request_id=...` (yêu cầu phiên `tlc_session`, trả tên client, miền callback, scope và `csrf_nonce` mới với `Cache-Control: no-store`, ràng buộc giao dịch với phiên/tài khoản và lưu hash nonce) và `POST /oauth/authorize` (kiểm lại đúng phiên, `Origin`, hạn, trạng thái và `csrf_nonce` một lần tách khỏi `state` của client, tiêu thụ một lần kể cả khi `access_denied`, trả nguyên `state`). Nếu chưa đăng nhập thì đăng nhập rồi tiếp tục bằng `request_id` mờ, không nhận URL quay lại tuỳ ý.
  - Màn hình tài khoản trên Chat SPA quản lý công tắc `mcp_rerank_enabled` và danh sách **Kết nối OAuth MCP** qua các endpoint cookie user riêng ngoài `/api/*` (`/oauth/account/preferences` và `/oauth/account/connections`, kiểm chủ sở hữu và `Origin`, không chấp nhận Bearer token MCP để tự sửa cài đặt).

## Các phương án đã cân nhắc

- **Tách `mcp-server/` thành service độc lập**: Không chọn vì phải nhân đôi chỉ mục BM25 trong RAM, duy trì thêm container/pool DB và lặp lại logic **Bước cấu trúc pháp lý**, **Giới hạn ngân sách** và xác thực tài khoản.
- **Cung cấp tool chạy trọn đường ống RAG (gồm DeepSeek generator + Kiểm trích dẫn)**: Không chọn vì phát sinh chi phí sinh văn bản hai lần, tăng độ trễ và trùng vai trò với trợ lý AI bên ngoài. Đổi lại, hệ thống chấp nhận không chạy **Kiểm trích dẫn** sau sinh và bù bằng đầu ra có cấu trúc kèm cảnh báo hiệu lực/phạm vi tường minh.
- **Dùng chung bảng `traces` và hạn mức chat web cho MCP**: Không chọn vì một câu hỏi trên Claude/ChatGPT thường gọi 2–4 công cụ MCP và không có **Cổng vào** LLM hay **Kiểm trích dẫn**, làm sai lệch số liệu vận hành và p95 của **Lượt hỏi** chat.
- **Ghi đè `PATCH /api/auth/me` hoặc để SPA trực tiếp sở hữu `GET /oauth/authorize`**: Không chọn vì phá đóng băng hợp đồng `/api/*` và gây xung đột định tuyến với khối proxy `/oauth/` trên Nginx.
- **Chỉ dùng client đăng ký trước thay vì DCR**: Cân nhắc cho giai đoạn pilot hẹp để tránh mở endpoint đăng ký công khai, nhưng vẫn chọn DCR có kiểm soát chặt `redirect_uri`/rate-limit cho Chặng 2 để giữ đúng trải nghiệm nhập một URL duy nhất như sản phẩm tham chiếu.
