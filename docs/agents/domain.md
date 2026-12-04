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
