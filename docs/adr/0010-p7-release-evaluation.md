# Nghiệm thu P7 bằng Golden Set và truy vết ngoại tuyến

Status: superseded
Supersedes: ADR-0005
Superseded-by: ADR-0012

P7 dùng Golden Set đóng băng gồm 108 ca / 120 Lượt hỏi tại `legal_as_of = 2026-12-01` để nghiệm thu cấu hình phát hành. Chỉ lần chạy e2e đầy đủ trên đúng phiên bản Kho văn bản mới được dùng để nghiệm thu; chế độ `retrieval` không gọi Jev hay bộ sinh, chỉ dùng để chẩn đoán và sàng lọc ablation.

## Các quyết định runtime được giữ lại

- Jev (`typesafe/jev-1.14`, OpenRouter Decisions API) phụ trách phân loại ý định và phát hiện tiêm lệnh ở Cổng vào (`Choice` / `Noul`), và xếp lại ứng viên (`Score`). Regex và bảng alias trích Địa chỉ pháp lý. DeepSeek (`deepseek/deepseek-v4.1-flash`) sinh câu trả lời và chỉ viết lại truy vấn khi nhiều lượt hoặc nhiều vế, tối đa 3 truy vấn con.
- Kiểm tra schema và giữ circuit breaker. Cổng vào dự phòng sang rewriter khi Jev không dùng được; cả hai lỗi thì kết thúc `error`, không bỏ qua Cổng vào. Xếp lại lỗi thì giữ thứ tự RRF và ghi `rerank_khong_kha_dung`. Mặc định vẫn lấy 20 ứng viên, tối đa 10 Đoạn trích làm Bằng chứng; `rerank.batch_size = 20`. Khi điểm Jev bằng nhau giữ thứ tự RRF, không lọc bằng ngưỡng điểm Jev tuyệt đối.
- Rewriter tắt reasoning, generator đặt `reasoning_effort = "low"` tường minh. Các giá trị timeout, deadline, circuit breaker và khoản đặt giữ đang có giữ nguyên. Chi phí Cổng vào và rewriter cộng vào `detail.analyzer.usage`; chi phí xếp lại ghi ở `detail.jev.cost_usd`, không đổi hợp đồng Admin SPA. Bằng chứng và giá trị khởi điểm của Spike S-02 nằm ở [ADR-0005](0005-jev-decision-model-and-analyzer-split.md).

## Ngưỡng và phạm vi nghiệm thu

| Độ đo | Quy tắc |
|---|---|
| Answer Correctness (macro) | `>= 0.85` |
| Faithfulness | `>= 0.95` |
| Citation Precision (macro) | `>= 0.85` |
| Citation Recall (macro) | `>= 0.80` |
| Abstention (OOD) | `12/12` ca; `error` và `budget` không tính là từ chối đúng |
| Recall@10 | **`> 0.80`**; so giá trị chưa làm tròn, đúng `0.80` không đạt |
| Answerability Rate | `>= 0.90` |
| Context Precision, Context Recall | Bắt buộc đo; chẩn đoán Bằng chứng sau Bước cấu trúc pháp lý bằng đối chiếu `chunk_id` với nhãn gold, không có ngưỡng phát hành tuyệt đối |
| End-to-End p95 | `<= 10 giây` |
| Chi phí online trung bình mỗi Lượt hỏi | `<= $0.002`; chỉ tính pipeline, không tính giám khảo |
| Trích Điều khoản đã bãi bỏ ngoài tra cứu lịch sử tường minh | `= 0` theo [ADR-0003](0003-tiered-citation-check-policy.md) |
| MRR@10, nDCG@10 | Bắt buộc đo; so chênh lệch có cặp trên cùng tập ca, không có ngưỡng phát hành tuyệt đối |

- Chấm chất lượng theo lượt cuối mỗi ca; đo độ trễ SSE và chi phí online trên cả 120 lượt. Kiểm cổng bãi bỏ trên mọi câu trả lời đã phát, kể cả lượt giữa. Vi phạm đã quan sát làm trượt cổng ngay, kể cả khi lần chạy thiếu dữ liệu ở ca khác.
- Từ chối nhầm ca trả lời được làm giảm Answerability và tính `0` cho Answer Correctness. Lỗi provider, thiếu trace hoặc thiếu điểm giám khảo ở ca cần chấm là `incomplete`, không đổi thành 0 hoặc `pass`. Ca chỉ có metadata kiểm theo nhánh riêng, không chấm Faithfulness như thể đã có Đoạn trích. Chạy mẫu giới hạn hoặc dừng vì ngân sách không được dùng để công bố đạt P7.
- Recall@10, MRR@10 và nDCG@10 đo thứ hạng trước Bước cấu trúc pháp lý; Context Precision/Recall đo danh sách Bằng chứng cuối. Không dùng kết quả Context để suy diễn chất lượng ngữ nghĩa. Ngưỡng Recall@10 là mục tiêu phát hành; baseline RRF `0.7670` trong [ROADMAP, mục P7](../../ROADMAP.md) không phải kết quả e2e.

## Giám khảo và ngân sách e2e

- Dùng `anthropic/claude-sonnet-4.5` làm giám khảo độc lập cho Answer Correctness và Faithfulness, không dùng họ DeepSeek hay Jev. Cấu hình `EVAL_JUDGE_MODEL` tường minh cho lần nghiệm thu, ghi model vào artefact và không dùng mặc định ngầm. Chạy smoke với mẫu đã đối chiếu thủ công để kiểm rubric tiếng Việt, kết quả có cấu trúc và hạch toán chi phí trước khi duyệt full run.
- Mức tối đa để duyệt từng lần chạy là **$0.50 cho smoke tối đa 12 ca**, **$5.00 cho một full e2e**. Mỗi cấu hình ablation trả phí là một lần chạy riêng; ADR này không tự cấp phép gọi provider. Ngân sách eval cộng mọi lượt chat và mọi lệnh chấm phát sinh phí, kể cả khi không lấy được điểm chấm hợp lệ.
- Dùng khóa OpenRouter riêng có giới hạn chi tiêu cho stack eval và giám khảo. CLI kiểm chi tiêu và khoản dự phòng trước khi bắt đầu lượt chat hoặc lượt chấm tiếp theo; không đủ ngân sách hoặc không xác định được chi phí thì dừng và đối soát, không coi chi phí là 0. Giới hạn khóa là lớp chặn yêu cầu mới, không bảo đảm chi phí lệnh đang chạy. Không sửa Budget Guard theo ngày của [ADR-0008](0008-auth-security-and-budget-reservation.md) và [ADR-0009](0009-backend-v1-foundations.md).

## Thu thứ hạng và so ablation

- Chỉ bật ghi thứ hạng trên stack eval: lưu top 10 `chunk_id` có thứ tự sau Jev hoặc RRF fallback, trước Bước cấu trúc pháp lý, kèm nguồn xếp hạng vào `traces.detail`. CLI đọc trace đã chốt sổ theo `trace_id` có sẵn trong SSE `done`. Phân biệt thiếu dữ liệu với danh sách rỗng đã quan sát. Không ghi thêm câu hỏi hoặc nội dung Đoạn trích, không thêm endpoint và không đổi HTTP/SSE.
- So ablation với cùng bộ nhãn và cấu hình nền; mỗi nhánh chỉ đổi tham số đang khảo sát. Dùng MRR/nDCG và tỉ lệ RRF fallback để đánh giá `rerank.batch_size`. Với `generator.reasoning_effort`, MRR/nDCG chỉ là đối chứng vì bộ sinh chạy sau xếp lại; ưu tiên chất lượng câu trả lời, trích dẫn, độ trễ và chi phí. Giữ mặc định runtime cho tới khi có bằng chứng trước/sau và cấu hình đề xuất đạt các cổng nghiệm thu.

## Các phương án đã cân nhắc

- **Dùng giám khảo ngữ nghĩa cho cả Context Precision/Recall như ADR-0005**: Không chọn vì P7 cần hai chỉ số chẩn đoán có thể tính lại từ nhãn đóng băng, kể cả khi chạy truy hồi không gọi model trả phí. Giám khảo độc lập vẫn bắt buộc với hai độ đo chất lượng câu trả lời.
- **Đặt ngưỡng tuyệt đối cho cả bốn độ đo chẩn đoán và ablation**: Không chọn vì các độ đo này nhằm giải thích và so cấu hình, không thay thế các cổng phát hành. Vẫn phải báo cáo đủ giá trị trước/sau và độ phủ.
- **Thêm trường vào SSE hoặc endpoint để lấy thứ hạng**: Không chọn vì harness đã đọc Nhật ký truy vết theo `trace_id`; không cần mở thêm dữ liệu nội bộ trên hợp đồng frontend.
