# Đóng gói `AITeamVN/Vietnamese_Embedding` thành dịch vụ ONNX CPU chuẩn OpenAI

Chúng ta phục vụ `AITeamVN/Vietnamese_Embedding` (kiến trúc XLM-RoBERTa / `bge-m3`, 568M tham số, 1024 chiều cosine, `max_seq_length = 2048`) trên CPU qua ONNX Runtime phía sau một dịch vụ FastAPI độc lập cung cấp endpoint chuẩn OpenAI `/v1/embeddings`, sử dụng artifact `/onnx` đã phát hành sẵn trên Hugging Face (ghim theo revision và checksum) hoặc bản export tương đương. Dịch vụ bắt buộc áp dụng **CLS pooling** (`last_hidden_state[:, 0]`, khớp `1_Pooling/config.json: pooling_mode_cls_token = true`) rồi **chuẩn hoá L2** để vector truy vấn nằm đúng trong không gian vector của `corpus_v2/embeddings/chunks.npy` mà không cần GPU nội bộ, đồng thời cô lập ~2,27 GB RAM của mô hình FP32 khỏi các worker API chính.

## Các phương án đã cân nhắc

- **Chạy PyTorch / `sentence-transformers` trực tiếp trong process API chính**: Triển khai đơn giản hơn, nhưng nhân bản bộ thư viện PyTorch nặng và ~2,3 GB RAM trên mỗi worker API, đồng thời gây tranh chấp CPU với FastAPI/Argon2id.
- **Nhúng lại toàn bộ corpus bằng API bên ngoài**: Không cần suy luận cục bộ, nhưng bỏ phí vector đã kiểm chứng của `corpus_v2` và phát sinh độ trễ mạng, chi phí, phụ thuộc tính sẵn sàng bên ngoài cho mọi lượt truy hồi.

## Hệ quả và ràng buộc

- Trước khi phát hành hoặc sau mỗi thay đổi lượng tử hoá (ví dụ dynamic INT8), cổng kiểm tự động phải so sánh vector đầu ra ONNX với `corpus_v2/embeddings/chunks.npy` trên toàn bộ 3.190 chunk (hoặc mẫu phân tầng báo cáo min và p01) và đạt `cosine >= 0.995`; dùng mean pooling hoặc bỏ chuẩn hoá L2 là lỗi nghiêm trọng.
- Dịch vụ phải ghim thread pool ONNX Runtime (`intra_op_num_threads` / `inter_op_num_threads`), giới hạn đồng thời/micro-batching, warmup khi khởi động và có endpoint readiness health check.
- Khi `/v1/embeddings` lỗi hoặc quá timeout, đường ống trực tuyến chuyển sang chế độ hạn chế chỉ dùng BM25 (`Degraded Mode`, `degraded_reason = "dense_khong_kha_dung"`).
