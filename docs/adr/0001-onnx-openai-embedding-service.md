# Đóng gói `AITeamVN/Vietnamese_Embedding` thành dịch vụ ONNX CPU chuẩn OpenAI

Status: active
Supersedes: -
Superseded-by: -

Chúng ta phục vụ `AITeamVN/Vietnamese_Embedding` (kiến trúc XLM-RoBERTa / `bge-m3`, 568M tham số, 1024 chiều cosine, `max_seq_length = 2048`) trên CPU qua ONNX Runtime phía sau một dịch vụ FastAPI độc lập cung cấp endpoint chuẩn OpenAI `/v1/embeddings`, sử dụng artifact `/onnx` đã phát hành sẵn trên Hugging Face (ghim theo revision và checksum) hoặc bản export tương đương. Dịch vụ bắt buộc áp dụng **CLS pooling** (`last_hidden_state[:, 0]`, khớp `1_Pooling/config.json: pooling_mode_cls_token = true`) rồi **chuẩn hoá L2** để vector truy vấn nằm đúng trong không gian vector của `corpus_v2/embeddings/chunks.npy` mà không cần GPU nội bộ, đồng thời cô lập ~1,8 GB RSS của mô hình FP32 (đỉnh đo 1.699 MB cho artifact 2,11 GiB nhờ mmap) khỏi các worker API chính.

## Các phương án đã cân nhắc

- **Chạy PyTorch / `sentence-transformers` trực tiếp trong process API chính**: Triển khai đơn giản hơn, nhưng nhân bản bộ thư viện PyTorch nặng và ~2,3 GB RAM trên mỗi worker API, đồng thời gây tranh chấp CPU với FastAPI/Argon2id.
- **Nhúng lại toàn bộ corpus bằng API bên ngoài**: Không cần suy luận cục bộ, nhưng bỏ phí vector đã kiểm chứng của `corpus_v2` và phát sinh độ trễ mạng, chi phí, phụ thuộc tính sẵn sàng bên ngoài cho mọi lượt truy hồi.

## Hệ quả và ràng buộc

- Trước khi phát hành hoặc sau mỗi thay đổi lượng tử hoá, cổng kiểm tự động phải so sánh vector đầu ra ONNX với `corpus_v2/embeddings/chunks.npy` trên toàn bộ 3.190 chunk (hoặc mẫu phân tầng ≥ 300 chunk, báo cáo min và p01) và đạt `cosine >= 0.995`; dùng mean pooling hoặc bỏ chuẩn hoá L2 là lỗi nghiêm trọng. **Dynamic INT8 bị loại khỏi v1** (trượt cổng `0.995` ở cả per-tensor lẫn per-channel và làm mất ~6% `recall@10`).
- Dịch vụ phải ghim `providers=["CPUExecutionProvider"]` (tránh `AzureExecutionProvider` có sẵn trong wheel), `intra_op_num_threads = 4`, `inter_op_num_threads = 1`, `ORT_SEQUENTIAL`, bật tường minh `truncation = 2048` trên `tokenizer.json` (bỏ qua `8192` trong `sentence_bert_config.json`), giới hạn đồng thời/micro-batching, warmup khi khởi động và có endpoint readiness health check.
- Khi `/v1/embeddings` lỗi hoặc quá timeout (`embedding.timeout_seconds = 5.0`), đường ống trực tuyến chuyển sang chế độ hạn chế chỉ dùng BM25 (`Degraded Mode`, `degraded_reason = "dense_khong_kha_dung"`).

## Bằng chứng kiểm chứng — Spike S-01 (2026-12-05)

- **Artifact & revision ghim**: `dea33aa1ab339f38d66ae0a40e6c40e0a9249568` (dùng trực tiếp `/onnx` có sẵn trên Hugging Face + `tokenizers` thuần, không cần `optimum` hay `sentence-transformers`):
  - `onnx/model.onnx` (`745.085 B`): SHA256 `8abc48c79bda16d715a7ea838f91b21a97bf22c8f80ad1d11d7701f78ecbad1d`
  - `onnx/model.onnx_data` (`2.266.886.160 B`): SHA256 `f4de2a8bc780de9b4f6dda97e2f403ea93a40b29db05ebee065a92ccf69884bf`
  - `onnx/tokenizer.json` (`17.082.900 B`): SHA256 `8bf8afbfd11306bd872018c53bfdf2e160a56f8edbcf49933324404791c148d3`
- **Tương đương vector trên toàn bộ 3.190 chunk**:
  - **FP32** (CLS + L2, `max_seq_length=2048`): `min = 0.999747`, `p01 = 0.999995`, `mean = 0.999998` (0/3190 dưới `0.995`, bit-identical khi đổi thread/batch).
  - **Dynamic INT8**: per-tensor `min = 0.9543`, `p01 = 0.9616` (3190/3190 trượt); per-channel (464 chunk) `min = 0.9708`, `p01 = 0.9745` (trượt); `recall@10` tụt còn `0.9396`, top-1 lệch 10%.
- **Hiệu năng & tài nguyên (`FP32`, `4/1` nhanh hơn `2/1` 1,6–1,8×)**: truy vấn đơn `p50 50,7ms / p95 51,6ms`; dưới 4 request đồng thời trộn chunk dài nhất (763 token) `p50 549ms / p95 1.986ms / max 2.464ms` (~2,5× headroom dưới `embedding.timeout_seconds = 5.0`); RSS sau warmup `1.675 MB`, đỉnh `1.699 MB`.
