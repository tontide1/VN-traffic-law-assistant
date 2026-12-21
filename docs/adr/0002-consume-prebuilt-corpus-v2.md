# Tiêu thụ trực tiếp bộ dữ liệu dựng sẵn `corpus_v2` ở làn ngoại tuyến

Status: superseded
Supersedes: -
Superseded-by: ADR-0014

Đường ống lập chỉ mục ngoại tuyến tiêu thụ trực tiếp các sản phẩm đã cấu trúc sẵn trong `corpus_v2/data/*.jsonl`, `corpus_v2/embeddings/*` và `corpus_v2/provenance/*.toml` — kiểm tra toàn vẹn `MANIFEST.sha256`, đóng dấu chung một mã `dataset_version` giữa các chỉ mục, và assert các bản vá errata đã biết (3 bản sửa lỗi HTML của Nghị định `168/2024/NĐ-CP`) — thay vì parse lại HTML/PDF thô từ `corpus_v2/sources/`. Bộ dữ liệu dựng sẵn này đã tích hợp các bản sửa errata thủ công và bảng trích xuất bằng vision, nên việc dựng lại parser thô ngay từ đầu sẽ làm chậm tiến độ đưa RAG trực tuyến vào hoạt động và phát sinh rủi ro sai sót từ PDF/HTML.

## Các phương án đã cân nhắc

- **Dựng đầy đủ parser HTML/PDF và bộ cắt đoạn theo cây quy phạm từ `sources/` ngay từ đầu**: Cho phép tự nạp văn bản luật mới ngay lập tức, nhưng độ mong manh cao (PDF scan không có text layer, PDF Công báo nhiều phần, lỗi chính tả nguồn) trước khi sản phẩm trực tuyến được kiểm chứng.

## Hệ quả và ràng buộc

- **Giới hạn độ phủ đã biết (QCVN 41:2024 / `51/2024/TT-BGTVT`)**: Vì `corpus_v2` chưa cắt đoạn các nút `annex` (15.573 nút trên toàn bộ corpus), `51/2024/TT-BGTVT` chỉ có 2 chunk trên tổng số 4.337 provision. Các câu hỏi chi tiết về biển báo/vạch kẻ đường từ QCVN 41 hiện nằm ngoài độ phủ và cần được tính đến trong golden set cũng như thông điệp sản phẩm cho tới khi có chunker phụ lục riêng.
- Cả chỉ mục từ khoá (BM25) lẫn vector (`pgvector`) phải đóng dấu và kiểm tra khớp tuyệt đối cùng một `dataset_version` từ `corpus_v2/dataset.json` + checksum manifest trước khi phục vụ truy vấn.
- Việc cập nhật văn bản luật mới về sau đòi hỏi phát hành một gói `corpus_vX` mới hoặc xây dựng pipeline parser/chunker nguồn thô ở một luồng tách biệt.
