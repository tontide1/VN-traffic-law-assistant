# Tách Cổng vào và Rerank quanh mô hình quyết định không sinh văn bản Jev

Chúng ta sử dụng `typesafe/jev-1.14` trên OpenRouter qua alpha Decisions API (`POST /api/alpha/decisions`, tra cứu qua `/api/v1/models?output_modalities=decisions`) cho các tác vụ quyết định có cấu trúc — phân loại ý định/tiêm lệnh ở Cổng vào (`Choice` / `Noul`) và xếp lại 20 ứng viên còn 10 (`Score`) — kết hợp với regex tất định + bảng alias để trích `Địa chỉ pháp lý` và gọi có điều kiện `deepseek/deepseek-v4.1-flash` (`REWRITER_MODEL`) chỉ khi hội thoại nhiều lượt hoặc câu nhiều vế (tối đa 3 truy vấn con), đồng thời dùng `deepseek/deepseek-v4.1-flash` làm `GENERATOR_MODEL`. Vì `typesafe/jev-1.14` là mô hình quyết định System One trả về xác suất/điểm có kiểu rõ ràng chứ không sinh văn xuôi, cách tách vai này tận dụng đúng thế mạnh từng model và giúp câu hỏi đơn lượt không tốn thêm một lượt gọi LLM sinh chữ.

## Các phương án đã cân nhắc

- **Fail-closed ngay lập tức khi Jev `/api/alpha/decisions` không khả dụng**: Chặt chẽ, nhưng biến một endpoint alpha bên ngoài thành điểm lỗi đơn (single point of failure) cho toàn bộ `/api/chat` và làm hệ thống ngừng chạy khi admin tắt Jev.
- **Dùng một LLM sinh văn bản duy nhất cho phân loại, viết lại và xếp lại**: Tăng độ trễ và độ dao động đầu ra cho routing/rerank, đồng thời đi ngược `ARCHITECTURE.md` §4.3.

## Hệ quả và ràng buộc

- **Fallback & circuit breaker cho Input Gate**: Phía sau port `DecisionClient` có kiểm tra schema nghiêm ngặt và circuit breaker ngắn (30–60 giây), nếu Jev bị tắt, lỗi hoặc quá timeout ở Cổng vào thì chuyển sang `REWRITER_MODEL` (`deepseek/deepseek-v4.1-flash`, JSON có cấu trúc, timeout 2–3 giây). Nếu **cả** Jev lẫn LLM dự phòng đều lỗi, lượt hỏi phải fail-closed (`error`) — tuyệt đối không bỏ qua Cổng vào để đi thẳng vào truy hồi.
- **Suy giảm có kiểm soát khi rerank & cấu hình batch**: Nếu Jev lỗi hoặc quá timeout ở bước xếp lại, đường ống chuyển sang chế độ hạn chế (`rerank_khong_kha_dung`) giữ nguyên thứ tự RRF. Kích thước batch rerank cấu hình được (`JEV_RERANK_BATCH_SIZE`, ví dụ 20-trong-1 hoặc 4x5 song song) và tinh chỉnh qua ablation ở Phase 1.
- **Cấu hình `reasoning` & ngân sách độ trễ (`p95 <= 10s`)**: Vì `deepseek/deepseek-v4.1-flash` mặc định bật `reasoning` mức `high` trên OpenRouter, ta phải truyền tường minh `reasoning: { enabled: false }` cho `REWRITER_MODEL` và benchmark `non-reasoning` với `effort: "low"` cho `GENERATOR_MODEL`, áp timeout từng chặng và deadline tổng cho mỗi lượt hỏi.
- **Hạch toán trace**: Chi phí/token của chặng phân tích (Jev gate + rewriter nếu chạy) cộng gộp vào `detail.analyzer.usage` (`input_tokens -> prompt_tokens`, tổng `cost`), còn chi phí rerank ghi vào `detail.jev.cost_usd` để khớp `frontend/src/admin/lib/trace-detail.ts`.
- **Độc lập khi đánh giá**: Các độ đo ngữ nghĩa ngoại tuyến (`Answer Correctness`, `Faithfulness`, `Context Precision`, `Context Recall`) bắt buộc dùng model giám khảo độc lập, khác cả `deepseek/deepseek-v4.1-flash` lẫn `typesafe/jev-1.14`.
