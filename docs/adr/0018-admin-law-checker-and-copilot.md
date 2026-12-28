# Tái cấu trúc Web Admin AI thành Kiểm tra văn bản định kỳ 30 ngày và Admin AI Copilot

Status: active
Supersedes: -
Superseded-by: -

Bổ sung trên nền [ADR-0015](0015-admin-ai-copilot-dual-engine.md) và [ADR-0009](0009-backend-v1-foundations.md), ADR này đơn giản hoá trải nghiệm AI trong Web Admin thành hai chức năng độc lập, tách bạch trách nhiệm và giữ nguyên các lớp bảo vệ (`CopilotBudgetGuard`, `PrivacyGuard`, `ControlledFetcher`, `SearchProvider`, `require_admin_write`):

1. **Chức năng 1 — Kiểm tra văn bản luật lỗi thời (`Law Checker`)**:
   - Thay thế giao diện Hồ sơ rà soát phức tạp bằng màn hình **Kiểm tra luật** tập trung trực tiếp vào các văn bản trong corpus (Luật, Nghị định, Thông tư, VBHN) và tuỳ chọn kiểm tra sâu theo **Điều / Khoản / Điểm**.
   - Gộp về một luồng kiểm tra duy nhất (`law_checker.py`): đọc metadata/điều khoản từ DB → dựng truy vấn pháp lý có cấu trúc → tìm nguồn chính thức qua `SearchProvider` (Tavily/Exa miễn phí) → lấy tối đa 2 trang Tầng 1/2 qua `ControlledFetcher` → gọi LLM 1 lần qua `CopilotBudgetGuard` để phân loại (`up_to_date`, `outdated`, `repealed`, `unverified`) kèm danh sách văn bản sửa đổi/bổ sung và link nguồn.
   - Hỗ trợ **2 chế độ kích hoạt**:
     - **Thủ công**: Admin tự kích hoạt kiểm tra 1 văn bản, 1 điều/khoản/điểm cụ thể, hoặc toàn bộ văn bản đang có hiệu lực.
     - **Định kỳ 30 ngày/lần**: tác vụ nền trong `lifespan` (1 tiến trình `uvicorn`, không Redis) kiểm tra lịch trong bảng `law_check_schedule`; khi đến hạn sẽ quét toàn bộ văn bản đang active ở cấp văn bản và dừng an toàn nếu chạm trần ngân sách Copilot.
   - Dữ liệu lưu ở 2 bảng SQL thuần (`0017_law_freshness_checks.py`): `law_check_schedule` và `law_check_results`. Các bảng `copilot_*` cũ từ [ADR-0015](0015-admin-ai-copilot-dual-engine.md) được giữ nguyên để đảm bảo tương thích ngược và dữ liệu lịch sử.

2. **Chức năng 2 — Admin AI Copilot (Truy vấn dữ liệu & Thao tác Web Admin)**:
   - Nâng cấp `CompanionOrchestrator` thành trợ lý dùng native tool calling có giới hạn bước (tối đa 4 lượt gọi công cụ/tin nhắn), đi qua `PrivacyGuard` và `CopilotBudgetGuard`.
   - **Thao tác đọc và điều hướng chạy ngay**: thống kê tổng quan, danh sách/chi tiết Trace, phản hồi người dùng (đã ẩn PII), danh sách tài khoản, chi phí & ngân sách, trạng thái kiểm tra văn bản, tra cứu corpus, và điều hướng tab trên giao diện.
   - **Thao tác ghi luôn qua thẻ xác nhận 1 bấm**: kích hoạt kiểm tra văn bản, cập nhật lịch 30 ngày, khoá/mở khoá tài khoản, đóng phản hồi — AI chỉ trả thẻ `proposed_confirmations`, trình duyệt chỉ gọi API ghi sau khi Admin bấm xác nhận.

## Hệ quả và ràng buộc

- Giữ nguyên 100% hợp đồng Chat, Remote MCP ([ADR-0011](0011-remote-mcp-server-and-oauth.md)), và các tab quản trị hiện có (Tổng quan, Phản hồi, Trace, Tài khoản, Chi phí, Cấu hình).
- Mọi endpoint mới dưới `/api/admin/law-check/*` tuân thủ `require_admin` (GET) và `require_admin_write` (POST/PUT).
- Toàn bộ lượt gọi LLM của `Law Checker` và `Admin AI Copilot` tiếp tục dùng chung trần cứng ngân sách Copilot ($2.00/tháng, cảnh báo từ $1.60/tháng).
