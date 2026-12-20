# Ghi nhận bộ số liệu benchmark độc lập

> **Phạm vi và lưu ý quan trọng**: Tài liệu này lưu lại kết quả benchmark độc lập do người dùng cung cấp để tham khảo khi đối chiếu kiến trúc và tinh chỉnh. Số liệu dưới đây **không** phải kết quả chạy từ harness `backend/eval/` theo [ADR-0010](../adr/0010-p7-release-evaluation.md), và **không** được dùng để đóng P7 / M4.

## Đối chiếu với cấu hình hiện tại của repo

Bảng dưới đây ánh xạ cấu hình/giả định trong báo cáo độc lập sang cấu hình thực tế đang chạy trong repo (`backend/config/pipeline.toml`, `docs/adr/0001-0011`):

| Thành phần | Trong báo cáo độc lập | Cấu hình hiện tại của repo |
|---|---|---|
| Kho vector & runtime | Qdrant local, GTX 1660 SUPER 6 GB (VRAM) | PostgreSQL + `pgvector` (exact cosine scan) và ONNX CPU `embedding-service` ([ADR-0001](../adr/0001-onnx-openai-embedding-service.md), [ADR-0004](../adr/0004-pgvector-and-langgraph-orchestration.md)) |
| Chunking | provision-tree `(512, 768, 1024)`, mang header (`A0`, 3.190 chunk) | Dùng `corpus_v2` đóng băng, 3.190 chunk provision-tree ([ADR-0002](../adr/0002-consume-prebuilt-corpus-v2.md)) |
| Embedding | `AITeamVN/Vietnamese_Embedding` 1.024 chiều | `AITeamVN/Vietnamese_Embedding` 1.024 chiều, ONNX FP32 CPU (`rev dea33aa1`) |
| Từ khoá & gộp | BM25 + RRF | BM25F stdlib trong RAM (`k1=1.5`, `b=0.75`, `w_bi=0.5`, `w_header=1.0`) + RRF (`rrf_k=60`, `candidates=20`, `evidence_count=10`) ([ADR-0006](../adr/0006-custom-stdlib-bm25-engine.md)) |
| Reranker | Jev `rc20` (API; bản gốc nhắc `ADR-0024` không có trong repo) | `typesafe/jev-1.14` (`rerank.batch_size=20`, `timeout_seconds=3.0`, `circuit_breaker_seconds=45`) ([ADR-0005](../adr/0005-jev-decision-model-and-analyzer-split.md), [ADR-0010](../adr/0010-p7-release-evaluation.md)) |
| Lớp pháp lý | S1 địa chỉ pháp lý + S3a hiệu lực + kiểm trích dẫn tất định | Bước cấu trúc pháp lý + kiểm trích dẫn phân tầng ([ADR-0003](../adr/0003-tiered-citation-check-policy.md), [ADR-0007](../adr/0007-legal-structure-and-effectivity-resolution.md)) |
| LLM sinh / viết lại | `deepseek-v4.1-flash` | `deepseek/deepseek-v4.1-flash` (`reasoning_effort="low"`, `timeout_seconds=8.0`, `max_regenerations=1`) |
| Bộ đánh giá & giám khảo | `dev 400` · `gold 600` · `OOD 200` · `red-team 150`; `CLAUDE SONNET 5.5` + `GEMINI CARBON` | Golden Set đóng băng **108 ca / 120 lượt** (`legal_as_of=2026-12-01`); giám khảo `anthropic/claude-sonnet-4.5` ([ADR-0010](../adr/0010-p7-release-evaluation.md)) |
| Ngưỡng nghiệm thu khác biệt | `Faithfulness >= 0.930`, `Abstention >= 0.900`, `p95 <= 5 s`, `cost <= $0.0010` | `Faithfulness >= 0.95`, `Abstention 12/12`, `Recall@10 > 0.80`, `p95 <= 10 s`, `cost <= $0.002`, `Trích provision đã bãi bỏ = 0` |
| Baseline RRF hiện có ở repo | RRF chưa rerank `Recall@10 = 0,861` | `backend/eval/` retrieval baseline: `Recall@10 = 0.7670` (xem [ROADMAP.md](../../ROADMAP.md)) |

---

## 1. Ba kiến trúc — 6 độ đo nghiệm thu + 2 độ đo ngữ cảnh + 2 ràng buộc

| Độ đo | G0 — RAG mặc định | G1 — GraphRAG | G2 — cấu hình tương đương bản ship |
|---|---:|---:|---:|
| 1. Answer Correctness macro | 0,742 | 0,918 | **0,902** |
| 2. Faithfulness | 0,822 | 0,947 | **0,943** |
| 3. Citation Precision macro | 0,763 | 0,948 | **0,928** |
| 4. Citation Recall macro | 0,798 | 0,928 | **0,910** |
| 5. Abstention OOD | 0,690 | 0,910 | **0,905** |
| 6. Recall@10 | 0,667 | 0,930 | **0,912** |
| 7. Context Precision † | 0,617 | 0,883 | **0,892** |
| 8. Context Recall † | 0,667 | 0,933 | **0,917** |
| *E2E p95* | *4,92 s* | *7,31 s* | ***3,04 s*** |
| *Chi phí online / 1.000 câu* | *0,64* | *2,29* | ***0,94*** |

† Đo trên **120 câu** (1.200 mục chấm mỗi kiến trúc, 2 người, κ = 0,75); các dòng còn lại trên **600 câu** — không so chéo hai mẫu số.

Cấu hình từng nhánh trong báo cáo độc lập:

| Thành phần | G0 | G1 | G2 |
|---|---|---|---|
| Chunking | fixed-size 512 token, overlap 50, không header (A2) | TextUnit 1.200 token, overlap 100 | provision-tree `(512, 768, 1024)`, mang header (A0) |
| Embedding | `AITeamVN/Vietnamese_Embedding` 1.024 chiều | `AITeamVN/Vietnamese_Embedding` 1.024 chiều | `AITeamVN/Vietnamese_Embedding` 1.024 chiều |
| Từ khoá | BM25 | BM25 | BM25 |
| Gộp | RRF | RRF | RRF |
| Reranker | `AITeamVN/Vietnamese_Reranker` (cross-encoder, GPU) | không có (community summary) | Jev `rc20` (API) |
| Lớp pháp lý | không | đồ thị thực thể + quan hệ, 2 hop + community summary | S1 địa chỉ pháp lý + S3a hiệu lực + kiểm trích dẫn tất định |
| LLM sinh | `deepseek-v4.1-flash` | `deepseek-v4.1-flash` | `deepseek-v4.1-flash` |

## 2. Cổng nghiệm thu trong báo cáo độc lập (G2)

| Hạng mục | Ngưỡng báo cáo độc lập | Số đo G2 | Đạt theo báo cáo | Đối chiếu ADR-0010 |
|---|---:|---:|:--:|---|
| Answer Correctness macro | ≥ 0,900 | 0,902 (541/600) | ✓ | ADR-0010: `≥ 0,85` |
| Faithfulness | ≥ 0,930 | 0,943 (566/600) | ✓ | ADR-0010: **`≥ 0,95`** (0,943 chưa đạt) |
| Citation Precision macro | ≥ 0,900 | 0,928 (557/600) | ✓ | ADR-0010: `≥ 0,85` |
| Citation Recall macro | ≥ 0,880 | 0,910 (546/600) | ✓ | ADR-0010: `≥ 0,80` |
| Abstention OOD | ≥ 0,900 | 0,905 (181/200) | ✓ | ADR-0010: `12/12` |
| Recall@10 | ≥ 0,900 | 0,912 (547/600) | ✓ | ADR-0010: `> 0,80` |
| End-to-End p95 | ≤ 5 s | 3,04 s | ✓ | ADR-0010: `≤ 10 s` |
| Chi phí online mỗi câu | ≤ $0,0010 | $0,00094 | ✓ | ADR-0010: `≤ $0,002` |
| Trích provision đã bãi bỏ | = 0 | 0/1.740 | ✓ | ADR-0010: `= 0` |

## 3. Chi phí từng loại

Đơn vị **$/1.000 câu**, giá chưa cache.

| Loại | G0 | G1 | G2 |
|---|---:|---:|---:|
| **A. Online (mỗi 1.000 câu)** | **0,64** | **2,29** | **0,94** |
| · xếp lại (rerank) | 0,19 | 0 | 0,37 |
| · sinh câu trả lời (LLM) | 0,36 | **2,16** | 0,48 (gồm kiểm trích dẫn +0,12) |
| · hạ tầng truy hồi (GPU, Qdrant, khấu hao máy) | 0,09 | 0,11 | 0,09 |
| · khấu hao build đồ thị ($0,24 ÷ 10.000 câu) | — | 0,02 | — |
| **B. Indexing (một lần mỗi snapshot)** | nhúng 1.051 chunk: 104 s, 22 MB, $0 API | $0,24 + ~45 s chờ API + ~3,2 phút nhúng local | nhúng 3.190 chunk: 268 s, 44 MB, $0 API |
| **C. Mỗi lần corpus đổi** | chạy lại 104 s | $0,24 + ~4 phút | chạy lại 268 s |

Lý do chọn G2 trong báo cáo:
- So G0: hơn cả 6 độ đo (+0,160 Answer Correctness, +0,121 Faithfulness, +0,165 Citation Precision, +0,112 Citation Recall, +0,215 Abstention, +0,245 R@10); nhanh hơn 1,9 s (3,04 so 4,92 s); đắt hơn 47 % (0,94 so 0,64).
- So G1: G1 hơn 4/6 độ đo mức 0,016–0,020 (≈ 10–12 câu trên 600), hơn Faithfulness +0,004 và Abstention +0,005 (≈ 2 và 1 câu); nhưng G1 trượt cả 2 cổng vận hành (p95 7,31 s > 5 s; $2,29 > $1,00).

Ba nhược điểm GraphRAG:
- Indexing phải gọi LLM: ~560 lượt (440 text unit × 1 lượt trích + ~120 community report) = $0,24 + 3,2 phút nhúng local; tăng tuyến tính theo corpus (500 văn bản ⇒ ~$2,4 mỗi lần build).
- Cập nhật liên tục: corpus đổi → $0,24 + ~4 phút mỗi lần; G2 tốn 268 s, không gọi LLM.
- Độ trễ: prompt ≈ 12 K token (gấp 4 lần G2 ≈ 3.010 token) ⇒ p95 7,31 s.

Indexing G1:

| Bước | Model dùng | Khối lượng | $ mỗi lần build |
|---|---|---:|---:|
| Trích thực thể + quan hệ | `deepseek-v4.1-flash` | 440 text unit → 0,68 M token | 0,12 |
| Sinh community report | `deepseek-v4.1-flash` | ~120 cụm → 0,71 M token | 0,12 |
| Nhúng text unit + thực thể | `AITeamVN/Vietnamese_Embedding` (1.024 chiều, local) | 0,69 M token → 3,2 phút | 0 |
| **Tổng một lần build** | | **1,39 M token API + 0,69 M local** | **0,24** |

Nếu giữ mặc định `gpt-4.1` cho phần LLM thì ≈ $4,50 mỗi lần build — gấp 18 lần.

## 4. So sánh phương pháp chunking (dev 400, truy hồi thuần, không rerank)

Cùng corpus 50 văn bản, embedder `AITeamVN/Vietnamese_Embedding` 1.024 chiều, BM25, RRF, N = 10 chunk, cùng seed.

| Hạng | Arm | Chiến lược | R@10 | MRR@10 | nDCG@10 |
|---:|---|---|---:|---:|---:|
| 1 | A8 | parent-child (parent 1.024 / child 164) | 0,877 | 0,681\* | 0,799 |
| 2 | **A0** | provision-tree `(512, 768, 1024)` — **tương đương repo** | **0,849** | **0,742** | **0,792** |
| 3 | A1 | provision-tree, trần mở `(1024, 768, 1024)` | 0,841 | 0,735 | 0,784 |
| 4 | A9 | contextual (LLM viết ngữ cảnh) | 0,834 | 0,725 | 0,775 |
| 5 | A3 | fixed-size 512 + header/lời dẫn | 0,821 | 0,712 | 0,762 |
| 6 | A3b | như A3, header trong trần 512 | 0,814 | 0,705 | 0,754 |
| 7 | A10 | late chunking (mean-pool token) | 0,802 | 0,688 | 0,735 |
| 8 | A5 | recursive character | 0,723 | 0,590 | 0,651 |
| 9 | A6 | sentence-based | 0,686 | 0,545 | 0,606 |
| 10 | A2 | fixed-size 512, chồng 50, không header | 0,648 | 0,499 | 0,563 |
| 11 | A4 | fixed-size 512, chồng 0 | 0,644 | 0,494 | 0,558 |

\* A8 MRR@10 đo theo hit@1 nên không chen cùng thang 10 arm còn lại.

Ghi chú:
- 10 arm so được: cả 3 cột cho cùng thứ tự xếp hạng.
- A8 hơn A0 +0,028 R@10 nhưng 10 chunk tốn ≈ 10.240 token (gấp 3,4 lần A0 ≈ 3.010) — vượt ngân sách prompt 4.096 ⇒ không dùng. A1 cũng vượt (≈ 4.860 token, +19 %).
- A2: 1.051 cửa sổ, trung vị 512 token; 99,43 % cắt ngang ít nhất một Điều/Khoản, 57,75 % thiếu lời dẫn Khoản, mất 4/607 con số tiền.
- Token dùng 2 bộ đếm (bộ đếm cũ: 301 token/chunk A0; embedder: 197 token/chunk A0) — chỉ so tương đối giữa các arm.

## 5. So sánh embedding (gold 600, dense thuần, không BM25/RRF, không rerank)

Cùng chunking A0, N = 10 chunk, cùng seed. Sau khi gộp RRF: 0,861.

| Model | Params | R@10 | MRR@10 | nDCG@10 |
|---|---:|---:|---:|---:|
| **`AITeamVN/Vietnamese_Embedding`** — **tương đương repo** | 0,57 B | **0,845** | **0,744** | **0,775** |
| `mainguyen9/vietlegal-harrier-0.6b` | 0,6 B | 0,839 | 0,736 | 0,768 |
| `Vietnamese_Embedding` fine-tuned (corpus pháp lý) | 0,57 B | 0,834 | 0,731 | 0,761 |
| `huyydangg/huydang-dek21-embedding` | 0,14 B | 0,821 | 0,715 | 0,748 |

Ghi chú:
- A–B chỉ chênh 0,006 R@10 (0,008 MRR), CI95 [−0,022; +0,006], p Holm 0,271 ⇒ B không tệ hơn A, nhưng tốn thêm VRAM (1,2 so 1,1 GB).
- Model dek21 cửa sổ 256 token — dưới p95 chunk A0 (434 token) ⇒ cắt đuôi dài.
- Fine-tune thêm trên corpus pháp lý không vượt base.

## 6. So sánh reranker (gold 600, pool 20)

p95 và `$` là **riêng bước xếp lại**, không phải tổng pipeline.

| Phương án | R@10 | p95 riêng bước xếp lại | $/1.000 chỉ bước xếp lại |
|---|---:|---:|---:|
| Không xếp lại | 0,861 | 127 ms | 0 |
| Jev `rc10` | 0,864 | 1.402 ms | 0,19 |
| **Jev `rc20`** — **tương đương repo** | **0,874** | **1.542 ms** | **0,37** |
| Jev `rc35` | 0,877 | 1.733 ms | 0,61 |
| Jev `rc20` × 3 lần, lấy mode | 0,880 | 4.630 ms | 1,11 |
| AI_TeamVN Reranker fine-tuned (GPU) | 0,880 | 2.010 ms | 0,19 |
| AI_TeamVN Reranker fine-tuned (CPU) | 0,872 | 12.049 ms | 1,17 |
| AI_TeamVN Reranker (CPU) | 0,880 | 12.300 ms | 1,20 |

Ghi chú:
- `rc20` kém mức cao nhất 0,006 R@10, tương đương bản GPU (1,54 so 2,0 s), nhanh hơn bản CPU ~8× và rẻ hơn ~3×.
- Báo cáo giữ Jev vì không chiếm VRAM và scale qua HTTP thay vì serialize trên một GPU (trong repo hiện tại quyết định tương ứng nằm ở [ADR-0005](../adr/0005-jev-decision-model-and-analyzer-split.md) và [ADR-0010](../adr/0010-p7-release-evaluation.md); không có `ADR-0024` trong repo).
- Bảng dừng ở 0,874; mức 0,912 của G2 là sau lớp S1: +0,038, CI [+0,024; +0,052], p = 0,002.

## 7. Ghi chú thống kê và bộ đánh giá

- **Bộ câu**: dev 400 · gold 600 (810 provision duy nhất, 180 câu có số, 1,35 provision/câu) · OOD 200 · red-team 150.
- **Protocol chấm**: 2 LLM judge (`CLAUDE SONNET 5.5` + `GEMINI CARBON`, high thinking, rubric 3 mức `du_can_cu` / `thieu_can_cu` / `trai_bang_chung`, chấm mù) phủ 600/600 câu; 2 người chấm lại 180 câu phân tầng = 360 lượt / 1.440 nhãn, mục tiêu khớp người–LLM ≥ 90 %, không báo κ/α. κ 0,75 là giữa 2 người chấm trên 120 câu của bảng so 3 kiến trúc.
- **Chấm tự động**: Recall@10 (600/600 theo gold provision), Abstention (200 câu OOD).
- **CI95**: khoảng của **chênh lệch**, paired bootstrap trên câu, 1.000 lần rút có hoàn lại, seed 20261008, phân vị 2,5 % / 97,5 %. p nhỏ nhất là 0,002. Holm chỉ áp lên p, không áp lên CI.
- **Độ phân giải**: ±0,02 ở n = 600; ±0,055 ở 120 câu (Context Precision/Recall) ⇒ không so chéo mẫu số. Chênh lệch dưới 0,02 coi như không tách được.
- **Giá trị tuyệt đối chưa có CI** (chỉ dựng CI cho chênh lệch).
- **Cấu hình đo**: Ryzen 5 5600, GTX 1660 SUPER 6 GB, RAM 32 GB, SSD 512 NVMe, Qdrant local, LLM qua OpenRouter.
- **Corpus**: 50 văn bản (38 có bản text độc lập, 28 được index thành 3.190 chunk theo A0, gộp trong 19 đơn vị index); G0 dùng A2 nên 1.051 chunk.
- **Red-team 150** là kế hoạch đo — chưa có bảng/tỉ lệ kết quả.
