# Tự viết engine BM25 pháp lý bằng Python thuần thay cho thư viện ngoài

Status: active
Supersedes: -
Superseded-by: -

Chúng ta triển khai engine từ khoá BM25 bằng Python thuần (chỉ dùng `stdlib`) với ranh giới trách nhiệm nghiêm ngặt: engine chỉ nhận danh sách token đã tách sẵn và không bao giờ tự tách lại văn bản, trong khi một bộ tokenizer pháp lý duy nhất đảm nhận chuẩn hoá Unicode NFC, hạ chữ thường, giữ nguyên khối số hiệu văn bản (`168/2024/nđ-cp`, chuẩn hoá `nd-cp` → `nđ-cp`) và địa chỉ pháp lý (`Điều`, `Khoản`, `Điểm`), đồng thời giữ nguyên hư từ tiếng Việt (không lọc stopword). Chuẩn hoá độ dài của unigram và bigram được tách riêng (`BM25_unigram(k1=1.5, b=0.75) + w_bi * BM25_bigram(k1=1.5, b=0.75)`) để bigram không làm méo phép chuẩn hoá theo số âm tiết; ngoài ra dựng thêm chỉ mục phụ bỏ dấu trong RAM lúc khởi động làm nhánh dự phòng có hệ số phạt (ví dụ `0.85`) khi câu hỏi có tỉ lệ token không dấu/OOV cao (≥ 30%) hoặc nhánh chính trả về 0 kết quả — xử lý được cả câu hỏi không dấu hoàn toàn lẫn câu gõ dấu lẫn lộn.

## Các phương án đã cân nhắc

- **Dùng thư viện BM25 có sẵn (`bm25s`, `rank-bm25`, `BM25X`) hoặc `tsvector` của PostgreSQL**: Bộ tách từ mặc định chẻ nhỏ số hiệu văn bản theo dấu gạch chéo/gạch ngang, loại bỏ hư từ tiếng Việt làm đảo ngược nghĩa pháp lý (`không đội mũ` vs `đội mũ`), và khó tách riêng chuẩn hoá độ dài unigram/bigram.
- **Cắt dòng `repealed_payload` ngay trong BM25**: Đã kiểm chứng trên `corpus_v2` là không cần thiết (0/12 đoạn `repealed_payload` còn nằm trong `chunk.text`) và tiềm ẩn rủi ro khi dùng regex cắt dòng cảm tính; thay bằng assertion kiểm toàn vẹn lúc khởi động cộng với loại trừ các chunk stub đã bãi bỏ (xem ADR-0007).

## Hệ quả và ràng buộc

- Chỉ mục chính và chỉ mục phụ trong RAM dựng lại lúc khởi động trên ~3.190 chunk mất dưới 1 giây, không phụ thuộc thư viện ngoài, và được dùng chung cho truy hồi lai, xếp hạng chunk trong phạm vi một Điều, và `/api/documents/search`.
- Mở rộng truy vấn từ `query_normalization.toml` chỉ nạp các mục `status == "đã duyệt"`, áp dụng negative lookahead `\bxe máy\b(?!\s+chuyên dùng)`, tách các đích phân cách bằng dấu phẩy (`xe mô tô, xe gắn máy`), và nối thêm các mục `ambiguous = true` với trọng số thấp hơn mà không thay thế từ khoá gốc của người dùng.
- Phép gập dấu (`đ` → `d`) ở chỉ mục phụ phải có unit test riêng bảo đảm truy vấn ASCII (`diem`) khớp được `điểm` nhưng truy vấn có dấu không bị nhập nhằng `Điểm d` với `Điểm đ`.
- `w_bi` và `w_header` (trọng số phần `header` so với `body`) cấu hình được để chạy ablation theo `MRR@10` và `nDCG@10` trên bộ golden set 100 câu.
