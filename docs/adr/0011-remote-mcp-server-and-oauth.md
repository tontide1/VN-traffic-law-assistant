# Remote MCP Server và Xác thực OAuth 2.1 cho trợ lý AI bên ngoài

Status: active
Supersedes: -
Superseded-by: -

Mở rộng hệ thống bằng một Remote MCP Server (Streamable HTTP) để các trợ lý AI bên ngoài (Claude.ai Connectors, ChatGPT Apps, Claude Desktop, Cursor và các MCP client chuẩn) tra cứu trực tiếp **Kho văn bản** pháp luật giao thông đường bộ Việt Nam cùng **Bước cấu trúc pháp lý** của hệ thống.

## Kiến trúc triển khai và lộ trình 2 chặng

- **Mount trực tiếp trong `backend`**: Phục vụ endpoint `/mcp` (và ở Chặng 2 là `/oauth/*`, `/.well-known/oauth-protected-resource`, `/.well-known/oauth-authorization-server`) trong cùng tiến trình FastAPI (`traffic_law_chatbot`, 1 process uvicorn theo [ADR-0009](0009-backend-v1-foundations.md)) để dùng chung chỉ mục BM25 trong RAM, pool PostgreSQL/`pgvector`, client `embedding-service` và hệ thống tài khoản mà không nhân đôi bộ nhớ hay thêm container.
- **Giữ nguyên 100% hợp đồng `/api/*`**: Mọi route MCP và OAuth đặt ngoài prefix `/api/` để không phá hợp đồng `frontend/` và bộ kiểm `test_api_contract.py`.
- **Triển khai 2 chặng**:
  - **Chặng 1 (Lõi MCP)**: Streamable HTTP tại `/mcp`, 4 công cụ tra cứu, bảng nhật ký `mcp_calls`, hạn mức riêng và cấu hình `MCP_AUTH_MODE=none|static_token` (cho dev cục bộ hoặc tunnel test). Không thay đổi schema xác thực hay giao diện người dùng.
  - **Chặng 2 (OAuth 2.1 & Production)**: OAuth 2.1 (Authorization Code + PKCE `S256` + Dynamic Client Registration), màn hình **Cho phép (Consent)** và cài đặt MCP tối thiểu trên Chat SPA, cùng cấu hình HTTPS/TLS công khai để kết nối trực tiếp vào Claude.ai và ChatGPT.

## Bề mặt công cụ MCP và kiểm soát chi phí

Phơi bày đúng 4 công cụ trả về dữ liệu có cấu trúc kèm nguyên văn **Đoạn trích**, **Lời dẫn**, `so_hieu`, `dia_chi`, `hieu_luc`, `ngay_hieu_luc`, `ghi_chu` và metadata phạm vi **Kho văn bản** (50 văn bản giao thông đường bộ, mốc dữ liệu `06/10/2026`, chưa phủ phụ lục biển báo QCVN 41):

1. `search_traffic_law(query, limit=8)` — Trích **Địa chỉ pháp lý** tất định → truy hồi lai BM25 + `pgvector` + RRF → xếp lại Jev (chỉ khi được bật) → **Bước cấu trúc pháp lý** (ghim địa chỉ, kéo **Sửa đổi hậu văn bản**, chặn hoàn toàn **Điều khoản** đã bãi bỏ, gắn cảnh báo **Hiệu lực tương lai**, kéo tham chiếu trừ điểm GPLX). Trần cứng `limit <= 10` khớp trần **Bằng chứng**.
2. `lookup_legal_address(address)` — Tra đích danh theo **Địa chỉ pháp lý**, tự chuẩn hoá alias sang **Văn bản hợp nhất**, kéo **Sửa đổi hậu văn bản**; khi **Điều khoản** đã bãi bỏ vẫn trả rõ `hieu_luc: "bi_bai_bo"` kèm thông tin thay thế (nếu có) để trợ lý AI cảnh báo người dùng.
3. `list_documents(status=None)` — Liệt kê 50 **Văn bản pháp luật** trong **Kho văn bản**.
4. `get_document(doc_id, article=None, offset=0, limit=50)` — Đọc **Điều khoản** của một văn bản có lọc theo Điều và phân trang để tránh tràn ngữ cảnh client.

**Cơ chế bật/tắt Jev rerank 2 tầng (mặc định $0 OpenRouter)**:

- Mặc định **Lượt gọi công cụ MCP** không gọi Jev rerank hay DeepSeek generator (chi phí OpenRouter = `$0`; trợ lý AI bên ngoài đảm nhận bước tổng hợp câu trả lời).
- **Tầng hệ thống**: `pipeline.toml` khai báo `mcp.allow_rerank` và `mcp.default_rerank = false`. Nếu hệ thống tắt hoặc chưa có khoá OpenRouter thì không ai bật được Jev rerank.
- **Tầng người dùng**: Mỗi tài khoản có tuỳ chọn `mcp_rerank_enabled` (mặc định `false`, bật/tắt trong phần cài đặt tài khoản ở Chặng 2; ở Chặng 1 đọc mặc định từ `pipeline.toml` kèm cờ dev nếu cần).
- **An toàn ngân sách**: Mọi lần gọi Jev rerank từ MCP bắt buộc đi qua **Giới hạn ngân sách** (`Budget Guard`) dùng chung ([ADR-0008](0008-auth-security-and-budget-reservation.md)). Khi hết ngân sách ngày hoặc Jev lỗi/mở circuit breaker, công cụ **không trả lỗi** mà tự động hạ về **Chế độ vận hành hạn chế** (giữ thứ tự RRF, trả `degraded: true` kèm `degraded_reason`).

## Tách biệt nhật ký, hạn mức và xác thực OAuth 2.1

- **Bảng nhật ký riêng `mcp_calls`**: Lưu `id`, `created_at`, `account_id`, `client_ip_hash`, `tool_name`, `rerank_used`, `degraded`, `cost_usd`, `latency_ms`, `status`, `error_code`. Tách hoàn toàn khỏi bảng `traces` của **Lượt hỏi** chat để không làm nhiễu thống kê chất lượng/p95 trên Admin SPA. Không mở rộng giao diện Admin SPA trong Chặng 1–2.
- **Hạn mức sử dụng riêng cho MCP** (cấu hình được qua env/`pipeline.toml`):
  - Độ dài tối đa `query` / `address`: **500 ký tự**.
  - Hạn mức gọi: **120 lượt gọi/ngày/tài khoản** (Chặng 2), **60 lượt gọi/giờ/IP** (khi không có tài khoản), tối đa **3 lượt gọi đồng thời/principal**.
- **OAuth 2.1 ở Chặng 2**:
  - Hỗ trợ `/.well-known/oauth-protected-resource`, `/.well-known/oauth-authorization-server`, Dynamic Client Registration (`POST /oauth/register`, rate-limit chặt và chỉ chấp nhận `redirect_uri` HTTPS hoặc `localhost`/`127.0.0.1` khi dev) và Authorization Code + PKCE (`S256`).
  - Màn hình **Cho phép (Consent)** tại `/oauth/authorize` dùng lại hệ thống `accounts` và phiên `tlc_session` trên Chat SPA; tài khoản có mục quản lý công tắc `mcp_rerank_enabled` và danh sách **Kết nối OAuth MCP** kèm nút thu hồi.
  - Access Token sống **1 giờ**, Refresh Token xoay vòng **30 ngày**, lưu dạng hash SHA-256 trong PostgreSQL. Khi đổi mật khẩu hoặc admin khoá tài khoản (`locked=true`), toàn bộ **Kết nối OAuth MCP** của tài khoản đó bị thu hồi tức thì ([ADR-0008](0008-auth-security-and-budget-reservation.md)).

## Các phương án đã cân nhắc

- **Tách `mcp-server/` thành service độc lập**: Không chọn vì sẽ phải nhân đôi chỉ mục BM25 trong RAM, duy trì thêm container/pool DB và lặp lại logic **Bước cấu trúc pháp lý**, **Giới hạn ngân sách** và xác thực tài khoản.
- **Cung cấp tool chạy trọn đường ống RAG (gồm DeepSeek generator + Kiểm trích dẫn)**: Không chọn vì tốn chi phí sinh văn bản hai lần (DeepSeek rồi lại Claude/ChatGPT), tăng độ trễ và trùng vai trò với trợ lý AI bên ngoài. Đổi lại, hệ thống chấp nhận không chạy **Kiểm trích dẫn** sau sinh trên câu trả lời của client ngoài và bù bằng đầu ra có cấu trúc kèm cảnh báo hiệu lực/phạm vi tường minh.
- **Dùng chung bảng `traces` và hạn mức chat web cho MCP**: Không chọn vì một câu hỏi trên Claude/ChatGPT thường gọi 2–4 công cụ MCP và không có **Cổng vào** LLM hay **Kiểm trích dẫn**, dễ làm sai lệch số liệu vận hành và p95 của **Lượt hỏi** chat.
- **Chỉ dùng API Key tĩnh thay vì OAuth 2.1**: Không chọn cho Chặng 2 vì Claude.ai Connectors và ChatGPT Apps yêu cầu luồng OAuth 2.1 + DCR để người dùng kết nối trực tiếp bằng tài khoản trên trình duyệt.
