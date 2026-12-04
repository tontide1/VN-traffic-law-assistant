# Quản lý Spec và Ticket cục bộ

Spec tính năng đang làm và ticket triển khai được lưu dưới `.scratch/<feature-slug>/`.

- **Trạng thái Git**: `.scratch/` nằm trong `.gitignore`, là không gian làm việc cục bộ dùng chung giữa các agent trên cùng máy (không commit trừ khi được yêu cầu).
- **Spec**: `.scratch/<feature-slug>/spec.md`
- **Ticket**: mỗi ticket một file tại `.scratch/<feature-slug>/issues/<NN>-<slug>.md` (đánh số từ `01`, không gộp chung một file).
- **Metadata đầu file**:
  - `Status:` một trong các giá trị `needs-triage` | `needs-info` | `ready-for-agent` | `ready-for-human` | `in-progress` | `resolved` | `wontfix`
  - `Blocked by:` tuỳ chọn, danh sách số ticket cách nhau bằng dấu phẩy (`01, 02`)
- **Cập nhật**: ghi thêm trao đổi dưới mục `## Comments` hoặc kết luận dưới mục `## Answer`.
