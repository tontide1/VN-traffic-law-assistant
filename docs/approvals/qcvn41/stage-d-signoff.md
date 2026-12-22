# Chặng D — Quyết định duyệt QCVN 41:2024/BGTVT cho corpus 3.0

Ngày ghi nhận: 22/12/2026 (Asia/Ho_Chi_Minh). Bản lưu tạm ngoài Git, chưa chuyển vào kho biên bản chính thức.

## Quyết định của chủ dự án

Chủ dự án (tontide1, theo định danh biên bản Chặng C) xác nhận trong hội thoại sau khi xem phạm vi ba vai trò: “oke tôi duyệt, bạn mark giúp tôi đi”. Đây là một xác nhận chung của chủ dự án, không phải ba chữ ký độc lập hoặc chứng nhận của luật sư.

- [x] Kiểm duyệt kỹ thuật — chủ dự án, 22/12/2026.
- [x] Chịu trách nhiệm nội dung pháp lý — chủ dự án, 22/12/2026.
- [x] Phê duyệt phát hành phiên bản 3.0 bên dưới — chủ dự án, 22/12/2026.

Quyết định không thay thế bằng chứng đối chiếu nguồn và không phải lệnh triển khai.

## Phạm vi và bằng chứng

- Nhánh `feat/qcvn41`, commit `dfcff7e`; kết quả kiểm chứng tại `HANDOFF.md` trong `94ef686`. Kế thừa `.scratch/qcvn41-review-signoff-2026-12-22.md` (Chặng C).
- 2.0 — SHA-256 của `corpus_v2/MANIFEST.sha256`: `af5044ed1c11a0e125d26995b02b7bcf7eee8020d699b557cb054c4eaf54bc39`.
- 3.0 — SHA-256 của `corpus_v3/MANIFEST.sha256`: `4e70abffaeeb36a78a1b51f1ed39b029641adf14d318bb319391502995c6718a`.
- Giữ nguyên 3.190 đoạn và vector nền, thêm 942 đoạn QCVN (473 chữ, 119 bảng, 350 hình), tổng 4.132. Sau C1–C3, sửa 22 đoạn và vector thuộc 11 bảng. Kiểm 526 trị số đúng và 526 trường hợp sai đơn vị.
- Ruff sạch; PostgreSQL 17/pgvector 0.8.7: 625 kiểm thử đạt, 1 cảnh báo; kiểm manifest 86/86 và 87/87; `agy` review kỹ thuật PASS.
- Thông tư 51/2024/TT-BGTVT: `corpus_v3/provenance/sources.md:59,126`, 5 phần Công báo. URL phần 5 theo hồ sơ: https://congbao.chinhphu.vn/van-ban/thong-tu-so-51-2024-tt-bgtvt-43387/53152.htm.

## Việc còn mở trước khi phục vụ

- [ ] Bổ sung URL văn bản và nguồn từng phần còn thiếu, ngày truy cập thực tế và bằng chứng kiểm tra hiệu lực, sửa đổi/thay thế. Không coi trạng thái bản chụp là xác minh hiện hành.
- [ ] Lưu biên bản và bằng chứng vào kho ngoài Git có phân quyền và sao lưu hoặc ticket nội bộ theo runbook §6.
- [ ] Sao lưu DB 2.0 trước khi nạp. Nếu rollback, khôi phục đồng bộ DB 2.0, mount `corpus_v2`, backend tương thích; khởi động lại, kiểm tra manifest, BM25, pgvector và truy vấn mẫu. Kiểm thử rollback trên DB tạm không thay thế bản sao lưu vận hành.
