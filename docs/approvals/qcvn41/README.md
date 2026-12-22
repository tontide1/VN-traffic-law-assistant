# Hồ sơ phê duyệt QCVN 41:2024/BGTVT — corpus 3.0

**Đã ghi nhận quyết định của chủ dự án ngày 22/12/2026. Chưa mở triển khai.**
[Thuộc tính và lược đồ VBPL](vbpl-verification.md) cho thấy Thông tư 51/2024/TT-BGTVT còn hiệu lực. VBPL không hiển thị tab lịch sử cho hồ sơ này. Cần bổ sung lịch sử hiệu lực hoặc xác nhận đối chiếu tương đương của người phụ trách nội dung theo [runbook §5–6](../../runbooks/legal-corpus-operations.md). Phải sao lưu DB 2.0 trước khi nạp.

| Tài liệu | Phạm vi |
|---|---|
| [Biên bản Chặng C](stage-c-signoff.md) | Đầu vào, công thức, bảng, hình, quyết định tích hợp và phương án rollback |
| [Biên bản Chặng D](stage-d-signoff.md) | Quyết định ba vai trò, kiểm chứng kỹ thuật, phiên bản và rollback |
| [Phụ lục pháp lý](legal-verification.md) | Kết quả tra cứu ngày 22/12/2026, giới hạn xác minh và URL, SHA-256 của 5 phần Công báo |

Hai biên bản được giữ nguyên từng byte. Các đường dẫn `.scratch/` và tình trạng lưu tạm trong biên bản phản ánh thời điểm lập. Hồ sơ nay được lưu trong Git; bản gốc kèm PDF và bản sao lưu ngoài Git vẫn được giữ. **Đính chính:** URL `53152.htm` trong biên bản Chặng D là phần 2; phần 5 là `53161.htm`. Xem phụ lục pháp lý trước khi dùng nguồn.

## Đối chiếu phiên bản

Commit triển khai `dfcff7e`, bằng chứng kỹ thuật tại [HANDOFF.md](../../../HANDOFF.md) ở commit `94ef686`: Ruff sạch, 625 kiểm thử đạt trên PostgreSQL/pgvector, 1 cảnh báo. Review kỹ thuật không thay thế xác minh pháp lý.

Từ gốc repo, chạy:

```sh
(cd docs/approvals/qcvn41 && sha256sum -c SHA256SUMS)
sha256sum corpus_v2/MANIFEST.sha256 corpus_v3/MANIFEST.sha256
```

So sánh hai giá trị với [biên bản Chặng D](stage-d-signoff.md). `SHA256SUMS` chỉ kiểm tra các tài liệu trong thư mục này, không thay cho kiểm tra toàn bộ dữ liệu corpus hoặc chữ ký của người duyệt. Bổ sung kết quả mới bằng phụ lục, không sửa biên bản đã duyệt.
