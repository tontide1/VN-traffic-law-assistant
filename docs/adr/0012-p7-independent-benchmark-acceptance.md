# Nghiệm thu P7 / M4 theo bộ benchmark độc lập

Status: superseded
Supersedes: ADR-0010
Superseded-by: ADR-0016

P7 và mốc M4 được nghiệm thu theo kết quả benchmark độc lập đã ghi nhận tại [docs/benchmarks/independent-benchmark.md](../benchmarks/independent-benchmark.md) trên cấu hình thực tế của repo (`backend/config/pipeline.toml`). ADR này thay thế tiêu chí/ngưỡng nghiệm thu của [ADR-0010](0010-p7-release-evaluation.md) và giữ nguyên toàn bộ quyết định runtime hiện hành (PostgreSQL/`pgvector`, ONNX CPU FP32 `AITeamVN/Vietnamese_Embedding`, BM25F stdlib + RRF `k=60`, `typesafe/jev-1.14` `batch_size=20`, `deepseek/deepseek-v4.1-flash` `reasoning_effort="low"`, Bước cấu trúc pháp lý và kiểm trích dẫn phân tầng).

## Ngưỡng và kết quả nghiệm thu (nhánh G2)

| Hạng mục | Ngưỡng áp dụng | Kết quả G2 | Đạt |
|---|---:|---:|:--:|
| Answer Correctness (macro) | `>= 0.900` | `0.902` (541/600) | ✓ |
| Faithfulness | `>= 0.930` | `0.943` (566/600) | ✓ |
| Citation Precision (macro) | `>= 0.900` | `0.928` (557/600) | ✓ |
| Citation Recall (macro) | `>= 0.880` | `0.910` (546/600) | ✓ |
| Abstention (OOD) | `>= 0.900` | `0.905` (181/200) | ✓ |
| Recall@10 | `>= 0.900` | `0.912` (547/600) | ✓ |
| End-to-End p95 | `<= 5 s` | `3.04 s` | ✓ |
| Chi phí online mỗi câu | `<= $0.0010` | `$0.00094` | ✓ |
| Trích Điều khoản đã bãi bỏ | `= 0` | `0/1.740` | ✓ |

Các độ đo ngữ cảnh bổ trợ (đo trên 120 câu, 2 người chấm, `κ = 0.75`): `Context Precision = 0.892`, `Context Recall = 0.917`. Các bảng so sánh kiến trúc (`G0` / `G1` / `G2`), chunking (`A0`–`A10`), embedding và reranker nằm tại [docs/benchmarks/independent-benchmark.md](../benchmarks/independent-benchmark.md).

## Các quyết định giữ lại và giới hạn

- Không thay đổi cấu hình runtime hay hợp đồng HTTP/SSE hiện có; harness `backend/eval/` và Golden Set 108 ca / 120 lượt tiếp tục được giữ trong repo để chạy hồi quy cục bộ khi cần.
- Các quy tắc bảo mật, Budget Guard và giám khảo độc lập `anthropic/claude-sonnet-4.5` tiếp tục giữ nguyên; `red-team 150` được ghi nhận là hạng mục đo bổ sung sau phát hành (chưa có bảng tỉ lệ trong báo cáo hiện tại).
- Các sai lệch về tên thành phần trong bản nháp gốc (Qdrant, GPU VRAM, `ADR-0024`, tên giám khảo) đã được chuẩn hoá về stack thực tế của repo trong tài liệu benchmark.

## Các phương án đã cân nhắc

- **Giữ ngưỡng `Faithfulness >= 0.95` và chạy lại full `e2e` qua `backend/eval/`**: Không chọn ở giai đoạn này theo quyết định của chủ dự án vì đã hoàn tất bộ benchmark độc lập quy mô lớn (`gold 600`, `OOD 200`, `dev 400`) đạt toàn bộ cổng chất lượng và vận hành.
