# Tắt reasoning của Generator (`reasoning_effort="none"`)

Status: active
Supersedes: ADR-0016
Superseded-by: -

Đặt `generator.reasoning_effort = "none"` để Generator gửi OpenRouter `reasoning: { enabled: false }` thay vì `reasoning: { effort: "low" }`; đồng thời giữ nguyên ngân sách token và thời gian đã chốt ở [ADR-0016](0016-generator-token-and-timeout-budget.md): `GENERATOR_MAX_TOKENS = 4096`, `generator.timeout_seconds = 20.0`, trần Retry `19.6s` và `turn.deadline_seconds = 45.0` (với các khoản dự phòng tương ứng trong `pipeline/graph.py`). Quyết định này thay thế phần giữ `reasoning_effort = "low"` của ADR-0016; các quyết định còn lại của ADR-0016 về ngân sách token/thời gian và việc giữ các ngưỡng chất lượng P7/M4 của [ADR-0012](0012-p7-independent-benchmark-acceptance.md) vẫn áp dụng.

## Bối cảnh và nguyên nhân

- ADR-0016 chọn giữ `reasoning_effort = "low"` để bảo toàn chất lượng định dạng (S-02: `low` đạt 10/10 tuân thủ rubric so với 8/10 khi tắt reasoning), đổi lại mỗi lượt Generator tiêu thêm thời gian và reasoning token dùng chung ngân sách `max_tokens`.
- Ngày 2026-12-28 chủ dự án yêu cầu tắt reasoning của Generator để tránh tiêu token vào suy luận nội bộ và giảm độ trễ; chấp nhận rủi ro định dạng thấp hơn theo bằng chứng S-02.
- Adapter `providers/openrouter.py` đã hỗ trợ sẵn `reasoning_effort="none"` → `reasoning: { enabled: false }`; Analyzer và Rewriter cũng đang tắt reasoning theo cùng cơ chế.

## Các phương án đã cân nhắc

- **Giữ `reasoning_effort = "low"` (ADR-0016)**: giữ 10/10 tuân thủ định dạng theo S-02 nhưng không đáp ứng yêu cầu tắt reasoning và tiếp tục tốn reasoning token/độ trễ mỗi lượt. Không chọn.
- **Tắt reasoning và thu ngân sách token/thời gian về mức cũ (`1400`/`8.0s`/`25.0s`)**: giảm trần độ trễ xấu nhất nhưng chưa có bằng chứng đo trên cấu hình `none` cho toàn bộ câu hỏi; giữ nguyên ngân sách hiện hành an toàn hơn và tránh thay đổi thứ cấp ngoài yêu cầu. Không chọn.
- **Tắt reasoning (`generator.reasoning_effort = "none"`, đã chọn)**: bỏ hoàn toàn reasoning token ở Generator, giảm độ trễ dự kiến (tái hiện trên một câu hỏi ở ADR-0016 cho kết quả `2.25s`, `reasoning_tokens = 0`), đồng thời vẫn giữ Kiểm trích dẫn tất định và tối đa 1 lần sinh lại ([ADR-0013](0013-citation-check-length-units-and-formulas.md)) để bắt lỗi định dạng/trích dẫn.

## Hệ quả và ràng buộc

- **Payload Generator**: mọi lời gọi Generator gửi `reasoning: { enabled: false }`; không còn `reasoning_tokens` từ bước sinh câu trả lời.
- **Chất lượng và an toàn**: theo S-02, tỉ lệ tuân thủ định dạng ban đầu giảm từ 10/10 xuống 8/10, nên có thể tăng số lần sinh lại khi Kiểm trích dẫn thất bại. Kiểm trích dẫn tất định và giới hạn `max_regenerations = 1` vẫn giữ nguyên; nếu `max_tokens = 4096` vẫn hết token với `content` rỗng, adapter tiếp tục fail-closed bằng `ProviderError("loi_sinh")`.
- **Không ẩn lời gọi model**: không thêm fallback gọi lại model khi `finish_reason = "length"`/rỗng (giữ quyết định loại phương án C của ADR-0016).
- **Kỳ vọng độ trễ/chi phí**: độ trễ Generator và chi phí completion dự kiến giảm; trần thời gian của lượt (`20.0s` Generator, Retry `19.6s`, `turn.deadline_seconds = 45.0`) giữ nguyên nên hợp đồng thời gian và `deploy/nginx.conf` không đổi.
- **Cấu hình bake vào image**: `backend/config/pipeline.toml` được copy vào image backend (ADR-0009), nên phải rebuild và recreate service `api` để có hiệu lực trên production.
- **Chưa nghiệm thu lại benchmark độc lập**: kết quả benchmark P7/M4 hiện có được đo trên cấu hình cũ (`reasoning_effort = "low"`); cần chạy lại bộ benchmark độc lập trước khi công bố số liệu mới cho cấu hình tắt reasoning.
