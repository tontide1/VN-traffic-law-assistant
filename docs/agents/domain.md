# Tài liệu miền và ADR

Quy tắc sử dụng từ điển miền và các quyết định kiến trúc (ADR) của repo.

## Trước khi sửa logic miền hoặc kiến trúc, cần đọc

- `GLOSSARY.md` ở thư mục gốc repo.
- Các ADR liên quan trong `docs/adr/` cho phân hệ bạn sắp chạm vào.

## Bố cục repo

Monorepo một ngữ cảnh:

```text
/
├── GLOSSARY.md
├── docs/adr/
│   ├── 0001-onnx-openai-embedding-service.md
│   └── ...
├── corpus_v2/            # Bộ dữ liệu đóng băng chỉ đọc
├── frontend/             # Chat + Admin SPA
├── backend/              # traffic_law_chatbot (P1+)
├── embedding-service/    # CPU ONNX /v1/embeddings (P2+)
└── deploy/               # Docker Compose + Nginx (P8+)
```

## Kỷ luật từ vựng

- Dùng đúng thuật ngữ chuẩn trong `GLOSSARY.md` cho code, test, ticket và tài liệu. Không dùng các từ đồng nghĩa bị liệt kê ở mục `_Tránh dùng_`.
- Nếu phát sinh khái niệm miền mới thực sự cần thiết, bổ sung vào `GLOSSARY.md` thay vì tự đặt tên tuỳ tiện.

## Quy tắc xử lý xung đột ADR

- Tuyệt đối không âm thầm ghi đè một ADR đã được chấp nhận. Nếu yêu cầu mới mâu thuẫn với ADR hiện hành, phải nêu rõ trước khi viết code:
  > _Mâu thuẫn với ADR-0007 (phân giải cấu trúc pháp lý và hiệu lực lúc nạp kho), nhưng đáng mở lại vì…_
- Thay đổi kiến trúc bắt buộc phải tạo ADR mới trong `docs/adr/`; không sửa lịch sử ADR cũ.

## Trạng thái ADR (`Status`)

Mỗi ADR khai báo trạng thái ngay dưới tiêu đề bằng đúng 3 dòng `Key: value` (không YAML):

```markdown
# Tiêu đề ADR

Status: active
Supersedes: -
Superseded-by: -
```

- `Status` — `active` (còn hiệu lực) | `superseded` (đã bị ADR mới thay thế) | `withdrawn` (rút mà không có ADR thay thế).
- `Supersedes` — `-`, hoặc danh sách `ADR-0001, ADR-0004` mà ADR này thay thế.
- `Superseded-by` — `-`, hoặc đúng một `ADR-00NN` thay thế ADR này.

**Chỉ ADR `Status: active` mới là ràng buộc phải theo.** ADR `superseded`/`withdrawn` chỉ còn giá trị lịch sử: đọc để hiểu vì sao đổi, không dùng để quyết định hay để "đối chiếu với code". Liệt kê ADR còn hiệu lực bằng `rg -n '^Status: active' docs/adr`.

### Khi một quyết định thay đổi

1. Tạo ADR mới `<số kế tiếp>-<slug>.md` với `Status: active` và `Supersedes: ADR-000X`.
2. Nêu lý do thay thế trong mục *Các phương án đã cân nhắc* của ADR mới (vì sao quyết định cũ không còn đúng).
3. Trong ADR cũ **chỉ** sửa đúng hai dòng header: `Status: superseded` và `Superseded-by: ADR-00YY`. **Thân ADR bất động** — không xoá, không viết lại, không cập nhật số liệu.
4. `withdrawn` dùng khi bỏ hẳn quyết định mà không có gì thay thế; thêm ngay dưới header một dòng `> Rút ngày YYYY-MM-DD: <lý do>.`

Chuỗi `Supersedes`/`Superseded-by` phải đối xứng và kết thúc ở một ADR `active`; `backend/tests/test_docs_adr.py` chặn mọi sai lệch (ADR thiếu trạng thái, chuỗi một chiều, chu trình, code dẫn chiếu ADR không tồn tại).

### Khi ADR và code lệch nhau

ADR là ràng buộc tại ngày ghi, không phải mô tả code hiện tại. Số liệu trong ADR chỉ đúng ở thời điểm nó được viết. Khi thấy lệch: nêu rõ mâu thuẫn kèm `path:line` của cả hai bên, **không** tự chọn bên nào và **không** sửa thân ADR cũ — đẻ ADR mới thay thế.
