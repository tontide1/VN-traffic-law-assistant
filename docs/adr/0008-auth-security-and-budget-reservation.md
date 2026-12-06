# Áp dụng xác thực hai phiên tách biệt, mã hoá AEAD cho cấu hình và đặt giữ ngân sách nguyên tử

Chúng ta tách biệt phiên người dùng (`path=/`) và phiên quản trị (`path=/api/admin`, TTL 8 giờ) bằng token phiên băm SHA-256 lưu phía server trong cookie `HttpOnly; SameSite=Lax; Secure` (HTTPS), băm mật khẩu bằng Argon2id kèm giới hạn tần suất theo IP/email và giới hạn đồng thời, mã hoá khoá OpenRouter động bằng AEAD (`AES-256-GCM` hoặc `Fernet`) qua `SETTINGS_KEY`, và kiểm soát chi tiêu ngày qua cơ chế đặt giữ ngân sách mềm nguyên tử trong PostgreSQL theo múi giờ `Asia/Ho_Chi_Minh` trước mọi lệnh gọi model ngoài (kể cả Jev/analyzer ở Cổng vào).

## Các phương án đã cân nhắc

- **JWT stateless + truy vấn `SUM(cost_usd)` kiểm tra trước khi chạy**: Ban đầu đơn giản hơn, nhưng không thể thu hồi phiên tức thì khi khoá tài khoản/đổi mật khẩu, và dễ gặp race condition khiến nhiều lượt hỏi đồng thời vượt trần chi tiêu ngày.

## Hệ quả và ràng buộc

- **Thu hồi phiên & an toàn phân quyền**: Khoá tài khoản hoặc đặt lại/đổi mật khẩu thu hồi ngay các phiên đang hoạt động (chỉ giữ lại phiên hiện tại khi người dùng tự đổi mật khẩu). Hạ quyền admin trả HTTP `403` trên `GET /api/admin/session` để Admin SPA hiển thị thông báo mất quyền. `POST /api/admin/accounts/{id}/admin` chấp nhận cả `{ is_admin }` lẫn `{ role }`, chỉ `super_admin` mới được cấp quyền `super_admin`, chặn hạ quyền/xoá `super_admin` cuối cùng, và chỉ khởi tạo `super_admin` đầu tiên qua CLI/biến môi trường (không hardcode).
- **CSRF & tin cậy proxy**: Mọi route ghi `/api/admin/*` bắt buộc header `X-Requested-With: XMLHttpRequest` cùng kiểm tra `Origin`/`Referer` cùng nguồn; các route ghi `/api/*` của chat/auth kiểm soát bằng `SameSite=Lax` + `Origin`/`Referer`. Hạn mức guest theo giờ/IP và rate limit đăng nhập chỉ tin cậy header `X-Real-IP` do Nginx ghi đè (`$remote_addr`), không tin `X-Forwarded-For` thô.
- **Hạn mức & trần độ dài đầu vào**: Câu hỏi quá dài (> 500 ký tự) trả sự kiện SSE `refusal` (`reason = "vuot_tran_do_dai"`), không trả HTTP 400/422 (vì frontend coi 4xx là lỗi mất kết nối). Cả hạn mức guest theo IP/giờ lẫn hạn mức tài khoản theo ngày đều trả HTTP `429` với `code = "vuot_han_muc"`, tách biệt với quá tải đồng thời (`429`, `code = "he_thong_ban"`).
- **Khả năng chịu lỗi của Settings**: Nếu thiếu `SETTINGS_KEY` hoặc giải mã thất bại sau khi đổi khoá, server không sập lúc khởi động; `/api/admin/settings/openrouter-key` báo `settings_ready: false` / `decrypt_failed: true` và dự phòng sang `OPENROUTER_API_KEY` từ môi trường (`env_fallback: true`), tuyệt đối không ghi log khoá rõ.
- **Vệ sinh hội thoại & trace**: Xoá tài khoản vẫn giữ `traces` ẩn danh (`account_id = NULL`) và xoá toàn bộ hội thoại; khi `purge_questions=true` phải xoá thêm `cau_hoi` và chuỗi câu hỏi gốc bên trong `traces.detail`. Lượt hỏi của tài khoản đã đăng nhập đọc tối đa 6 lượt trước từ PostgreSQL theo `conversation_id` (bỏ qua `history` do client gửi) và lưu trọn danh sách sự kiện SSE (gồm cả `done`) trong `payload.events` để phát lại tất định.

## Bổ sung khi triển khai P4 / M2 (2026-12-06)

Các điểm dưới đây cụ thể hoá ADR này cho P4; không thay đổi quyết định gốc.

- **Phiên người dùng**: cookie `tlc_session` (`Path=/`, `HttpOnly`, `SameSite=Lax`, `Secure=COOKIE_SECURE`), token 32 byte ngẫu nhiên, server lưu `sha256(token)` hex, TTL tuyệt đối **30 ngày** (hằng `USER_SESSION_TTL_DAYS`, không sliding). Phiên quản trị P5 dùng cookie riêng `tlc_admin` (`Path=/api/admin`, TTL 8 giờ); hạ tầng session hỗ trợ `scope='user'|'admin'` từ P4 nhưng chưa mở route admin.
- **Đăng ký/đăng nhập**: đăng ký tự do, không xác thực email; email chuẩn hoá lowercase+strip, trùng → `409`; mật khẩu 8–128 ký tự; Argon2id mặc định của `argon2.PasswordHasher`, chạy threadpool. Rate limit trong RAM: 5 lần sai/15 phút theo `(ip,email)`, 20 lần sai/giờ theo `ip`, 10 lượt đăng ký/giờ theo `ip`; vượt → `429`.
- **Hạn mức**: guest theo `client_ip_hash` trong 1 giờ trượt; user theo ngày lịch `Asia/Ho_Chi_Minh`. Chỉ đếm `traces` status `answer|answer_warning|refusal|xa_giao`; không đếm `error`/`budget`. Hết hạn mức → `429 code=vuot_han_muc`; đầy đồng thời → `429 code=he_thong_ban`.
- **Budget Guard**: đặt giữ sau `begin_trace` (ràng buộc FK) nhưng trước mọi lệnh gọi model; hết ngân sách phát SSE `refusal(status="budget")` + `done(status="budget")`; lỗi DB lúc đặt giữ fail-closed. Quyết toán dùng chi phí thật, nếu `cost_unknown` thì dùng đúng số đã giữ; reservation mồ côi quá `2 × turn.deadline_seconds` được dọn lúc khởi động và mỗi 60 giây.
- **`client_ip_hash`**: HMAC-SHA256 với key dẫn xuất từ `SETTINGS_KEY` và domain separation `client-ip:`; nếu `SETTINGS_KEY` rỗng (dev) dùng hằng dev có tên rõ và cảnh báo log. Không thêm biến môi trường mới.
- **Phiên hỏng trên chat**: `/api/chat` coi cookie sai/hết hạn là guest (không `401`, bỏ `conversation_id`, áp quota guest); tài khoản bị khoá vẫn `403`. `/api/auth/*` và `/api/conversations*` trả `401` khi thiếu phiên.
- **Feedback & citation report**: feedback upsert theo `trace_id` (đổi rating được, `204`); citation report trùng `(trace_id, chunk_id, reason)` → `409`. Cả hai ràng buộc quyền sở hữu: trace của account phải đúng account, trace guest phải khớp `client_ip_hash` hiện tại; trace không tồn tại → `404`.
- **Tìm kiếm hội thoại**: thêm migration `0005` cột `turns.answer_text` + GIN `fold_vietnamese(question|answer_text)`; ưu tiên khớp `title > question > answer`, trả `trace_id` của lượt khớp mới nhất. `conversation_id` không thuộc account bị coi như không có (tạo hội thoại mới), không trả `403` để không lộ tồn tại.

Spec/ticket triển khai: `.scratch/p4-auth-conversations/` (không commit).
