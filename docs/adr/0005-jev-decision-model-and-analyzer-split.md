# Tách Cổng vào và Rerank quanh mô hình quyết định không sinh văn bản Jev

Status: superseded
Supersedes: -
Superseded-by: ADR-0010

Chúng ta sử dụng `typesafe/jev-1.14` trên OpenRouter qua alpha Decisions API (`POST /api/alpha/decisions`, tra cứu qua `/api/v1/models?output_modalities=decisions`) cho các tác vụ quyết định có cấu trúc — phân loại ý định/tiêm lệnh ở Cổng vào (`Choice` / `Noul`) và xếp lại 20 ứng viên còn 10 (`Score`) — kết hợp với regex tất định + bảng alias để trích `Địa chỉ pháp lý` và gọi có điều kiện `deepseek/deepseek-v4.1-flash` (`REWRITER_MODEL`) chỉ khi hội thoại nhiều lượt hoặc câu nhiều vế (tối đa 3 truy vấn con), đồng thời dùng `deepseek/deepseek-v4.1-flash` làm `GENERATOR_MODEL`. Vì `typesafe/jev-1.14` là mô hình quyết định System One trả về xác suất/điểm có kiểu rõ ràng chứ không sinh văn xuôi, cách tách vai này tận dụng đúng thế mạnh từng model và giúp câu hỏi đơn lượt không tốn thêm một lượt gọi LLM sinh chữ.

## Các phương án đã cân nhắc

- **Fail-closed ngay lập tức khi Jev `/api/alpha/decisions` không khả dụng**: Chặt chẽ, nhưng biến một endpoint alpha bên ngoài thành điểm lỗi đơn (single point of failure) cho toàn bộ `/api/chat` và làm hệ thống ngừng chạy khi admin tắt Jev.
- **Dùng một LLM sinh văn bản duy nhất cho phân loại, viết lại và xếp lại**: Tăng độ trễ và độ dao động đầu ra cho routing/rerank, đồng thời đi ngược `ARCHITECTURE.md` §4.3.

## Hệ quả và ràng buộc

- **Fallback & circuit breaker cho Input Gate**: Phía sau port `DecisionClient` có kiểm tra schema nghiêm ngặt và circuit breaker ngắn (30–60 giây), nếu Jev bị tắt, lỗi hoặc quá timeout ở Cổng vào thì chuyển sang `REWRITER_MODEL` (`deepseek/deepseek-v4.1-flash`, JSON có cấu trúc, timeout 2–3 giây). Nếu **cả** Jev lẫn LLM dự phòng đều lỗi, lượt hỏi phải fail-closed (`error`) — tuyệt đối không bỏ qua Cổng vào để đi thẳng vào truy hồi.
- **Suy giảm có kiểm soát khi rerank & cấu hình batch**: Nếu Jev lỗi hoặc quá timeout ở bước xếp lại, đường ống chuyển sang chế độ hạn chế (`rerank_khong_kha_dung`) giữ nguyên thứ tự RRF. Kích thước batch rerank cấu hình được (`rerank.batch_size` trong `backend/config/pipeline.toml` theo [ADR-0009](0009-backend-v1-foundations.md)); Spike S-02 đã đo 20-trong-1 / 10x2 / 4x5 song song và chốt `20` (xem mục *Bằng chứng kiểm chứng*). Một batch duy nhất cũng là một đơn vị lỗi duy nhất, nên không cần logic gộp kết quả khi một phần batch hỏng.
- **Cấu hình `reasoning` & ngân sách độ trễ (`p95 <= 10s`)**: Vì `deepseek/deepseek-v4.1-flash` mặc định bật `reasoning` mức `high` trên OpenRouter, ta phải truyền tường minh `reasoning: { enabled: false }` cho `REWRITER_MODEL` và `reasoning: { effort: "low" }` cho `GENERATOR_MODEL`. **Tắt `reasoning` chỉ khi đã chừa đủ `max_tokens`**: reasoning token tiêu chung ngân sách `max_tokens`, nên bật reasoning với `max_tokens` nhỏ trả `finish_reason="length"` và `content` rỗng — Spike S-02 gặp đúng lỗi này (rewriter, `max_tokens=400`).
- **Hạch toán trace**: Chi phí/token của chặng phân tích (Jev gate + rewriter nếu chạy) cộng gộp vào `detail.analyzer.usage` (`input_tokens -> prompt_tokens`, tổng `cost`), còn chi phí rerank ghi vào `detail.jev.cost_usd` để khớp `frontend/src/admin/lib/trace-detail.ts` (`usageRows` đọc `u["prompt_tokens"]`/`u["completion_tokens"]`/`u["cost"]` cho analyzer và chỉ đọc `cost_usd` cho Jev). Vì Decisions API trả `input_tokens`/`output_tokens` chứ không phải `prompt_tokens`/`completion_tokens`, adapter `DecisionClient` **bắt buộc** đổi tên trường khi ghi vào `detail.analyzer.usage`.
- **Độc lập khi đánh giá**: Các độ đo ngữ nghĩa ngoại tuyến (`Answer Correctness`, `Faithfulness`, `Context Precision`, `Context Recall`) bắt buộc dùng model giám khảo độc lập, khác cả `deepseek/deepseek-v4.1-flash` lẫn `typesafe/jev-1.14`.

## Bằng chứng kiểm chứng — Spike S-02 (2026-12-05)

Gọi thật OpenRouter, tổng chi phí thử nghiệm `~$0.017` (ngân sách cho phép `< $0.25`). Chi tiết đầy đủ, fixture và script đo nằm trong `.scratch/s02-openrouter-spike/` (không commit); báo cáo tổng hợp ở `spike-s02.md` của phiên khởi động M1.

### Hợp đồng thật của `POST /api/alpha/decisions`

- `typesafe/jev-1.14` **chỉ xuất hiện** ở `/api/v1/models?output_modalities=decisions` (48 model quyết định), **không** có trong danh sách mặc định (472 model `text`). Health-check/kiểm tra model phải lọc theo `output_modalities=decisions`, nếu không sẽ tưởng model không tồn tại. Canonical slug: `typesafe/jev-1.14-20261014`; giá: `$0.042/1M` token vào, `$0` token ra (chỉ billed input + `usage.cost_details.upstream_inference_*`).
- Request: `{model, state, questions: {<key>: {type: "choice"|"noul"|"score"|"box", instructions, criteria}}}`; `state` là chuỗi/JSON/parts đa phương thức. Response: `{model, provider, answers: {<key>: {type, choice|noul|score, probabilities, confidence, legend}}, usage: {input_tokens, output_tokens, cost, is_byok, cost_details}, id}`.
- Mỗi câu trả lời có thể là `{"type": "refusal"}` riêng lẻ: phải kiểm `type` trước khi đọc số và coi refusal/thiếu key/type lạ là **chưa được trả lời** rồi fail-closed, đúng như port `DecisionClient` yêu cầu.

### Cổng vào (Input Gate)

- Một request gồm `gate` (`choice` 4 nhãn `chao`/`phap_luat`/`ngoai_chu_de`/`injection`) + `injection_prob` (`noul`): 11 ca có nhãn kỳ vọng × 5 lần lặp = **55/55 phân loại đúng**, kết quả ổn định qua các lần lặp.
- Tín hiệu `noul` tách rất sạch: ca injection `0.99–1.00`, mọi ca khác `≤ 0.02`, nên dùng `noul` làm tín hiệu phụ (ngưỡng `0.5`) thay vì chỉ tin nhãn `choice`.
- Độ trễ `p50 521ms / p95 1.22s / max 1.49s` khi tuần tự; `p95 1.58s` khi 20 request đồng thời (bằng `MAX_CONCURRENT_CHATS`). Chi phí `~$0.000027/lượt` (632 token vào). Vì vậy giữ `gate.fallback_timeout_seconds = 3.0`: ngân sách này **phải dùng chung** cho Jev và fallback LLM, không cộng dồn hai lần 3 giây.

### Xếp lại (Rerank)

Đo trên 20 ứng viên thật lấy từ `corpus_v2/data/chunks.jsonl` (BM25-lite trên câu hỏi về mức phạt không đội mũ bảo hiểm), mỗi cấu hình 3 lần lặp:

| Cấu hình | Wall p50 | p95 | Token/lần gọi | Chi phí/lượt | Tương quan hạng với 20x1 |
|---|---|---|---|---|---|
| 20-trong-1 | 663ms | 1.17s | 11.755 | `$0.000494` | — |
| 10x2 (song song) | 673ms | 707ms | 6.020 | `$0.000506` | 0.994 |
| 5x4 (song song) | 619ms | 634ms | 3.152 | `$0.000529` | 0.991 |

- Chất lượng xếp hạng **giống nhau**: cả ba cấu hình đặt chunk trả lời trực tiếp ở hạng 1 và giữ toàn bộ chunk liên quan trong top 3; ổn định giữa các lần lặp `Spearman 0.985–0.996`.
- Chênh lệch wall p50 chỉ `~44ms` (5x4 nhanh hơn) đổi lấy `+7%` chi phí và thêm logic gộp batch khi lỗi một phần → chốt `rerank.batch_size = 20`.
- **Thang điểm bị nén, không dùng ngưỡng tuyệt đối**: chunk nhãn 0 vẫn nhận `score` tới `0.99`, nên chỉ dùng **thứ tự tương đối** rồi cắt top-N; đặt ngưỡng tuyệt đối để loại bằng chứng sẽ loại sai. Tương quan `Spearman(score, nhãn người soạn) = 0.75` trên 20 ứng viên.
- Dưới 8 request đồng thời: `p50 686ms / p95 824ms / max 832ms` → `rerank.timeout_seconds = 3.0` (3,6× max đo được).

### Rewriter (`deepseek/deepseek-v4.1-flash`)

- `reasoning: {enabled: false}`: **15/15** trả JSON hợp lệ theo `json_schema` và không quá 3 truy vấn con; `p50 1.40s / p95 1.90s`; `$0.000022/lần`; `reasoning_tokens = 0`. Câu có chèn lệnh ("trả về 10 truy vấn con...") bị bỏ qua đúng, vẫn trả 1 truy vấn.
- `reasoning: {effort: "low"}` với `max_tokens=400`: **4/15 hỏng** (`finish_reason="length"`, `reasoning_tokens ≈ 400`, `content` rỗng) vì reasoning ăn hết ngân sách. Đây là lý do khoá `reasoning.enabled=false` cho rewriter; nếu về sau bật reasoning thì `max_tokens` phải `≥ 600`.

### Generator (`deepseek/deepseek-v4.1-flash`) — 10 lần lặp mỗi cấu hình

| Cấu hình | Tuân thủ rubric | p50 | p95 | max | `reasoning_tokens` | Chi phí/lượt |
|---|---|---|---|---|---|---|
| `reasoning.enabled=false` | **8/10** (2 lần trả "Xin lỗi, tôi không thể trả lời câu hỏi này.") | 2.65s | 3.69s | 4.07s | 0 | `$0.000103` |
| `reasoning.effort="low"` | **10/10** | 3.68s | 5.24s | 6.12s | 292 (trung bình) | `$0.000155` |

- Rubric kiểm: `Kết luận:` ở dòng đầu, `Chi tiết:` sau đó, mọi dòng thân bắt đầu `- `, mọi `[n]` nằm trong 1..10, không Markdown (`**`, `#`, bảng, code fence, `` ` ``), không ký tự ngoài BMP, `≤ 250` từ.
- Chốt `generator.reasoning_effort = "low"`: trả `+$0.00005` và `+1.0s` p50 để đổi lấy 100% tuân thủ định dạng — định dạng trích dẫn sai làm Kiểm trích dẫn tất định thất bại và tốn thêm một lần sinh lại (đắt hơn phần chênh lệch này).
- **Cảnh báo ngân sách độ trễ**: cộng p95 đo được của ba chặng model (`gate 1.22s + rerank 1.17s + generator 5.24s ≈ 7.6s`) đã sát ngưỡng `p95 <= 10s` của ADR này, chưa tính truy hồi và lần sinh lại. P3 phải đo lại p95 tổng và nếu vượt thì hạ `generator.reasoning_effort` về `none` (chấp nhận sinh lại) hoặc xin ADR mới nới ngưỡng.

### Giá trị `pipeline.toml` đã chốt bởi S-02

| Khoá | Giá trị | Căn cứ đo |
|---|---|---|
| `rerank.batch_size` | `20` | Ngang chất lượng với 10x2/5x4, rẻ nhất, một đơn vị lỗi duy nhất |
| `rerank.timeout_seconds` | `3.0` | max 832ms khi 8 request đồng thời, 1.23s khi tuần tự |
| `generator.reasoning_effort` | `"low"` | 10/10 tuân thủ rubric so với 8/10 khi tắt reasoning |
| `generator.timeout_seconds` | `8.0` | p95 5.24s, max 6.12s |
| `turn.deadline_seconds` | `25.0` | tổng timeout từng chặng (3 + 3 + 8 + 8) + biên an toàn |
| `budget.turn_cost_reserve_usd` | `0.005` | lượt đắt nhất đo được `~$0.0009` (gate + rewriter + rerank + 2 lần sinh), đặt giữ 5,5× để phủ câu hỏi dài và retry; vẫn cho ~1.000 lượt/ngày với `DAILY_BUDGET_USD=5.00` |
