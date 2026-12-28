# Nới ngân sách token và thời gian của Generator cho `reasoning_effort="low"`

Status: superseded
Supersedes: ADR-0012
Superseded-by: ADR-0017

Giữ nguyên `generator.reasoning_effort = "low"` (10/10 tuân thủ định dạng ở Spike S-02, xem lịch sử [ADR-0005](0005-jev-decision-model-and-analyzer-split.md) và [ADR-0012](0012-p7-independent-benchmark-acceptance.md)), nhưng nới ngân sách token và thời gian của Generator vì reasoning token dùng chung ngân sách `max_tokens`: đặt `GENERATOR_MAX_TOKENS = 4096`, `generator.timeout_seconds = 20.0`, trần thử lại (Retry) `19.6s` và `turn.deadline_seconds = 45.0` (các khoản dự phòng tương ứng trong `pipeline/graph.py`: `GENERAL_RESERVE_SECONDS = 20.8`, `GENERATOR_RESERVE_SECONDS = 20.4`, `RETRY_RESERVE_SECONDS = 0.8`). Các tham số này thay thế các giá trị `1400`/`8.0`/`25.0` đã ghi trong ADR-0012 và bảng cấu hình khởi điểm của [ADR-0009](0009-backend-v1-foundations.md); ADR-0009 vẫn giữ nguyên hiệu lực cho phần nền tảng backend.

## Bối cảnh và nguyên nhân

Ngày 2026-12-28, một câu hỏi hợp lệ có nhiều bằng chứng trả SSE `error` với `reason = "loi_sinh"`/`timeout` thay vì câu trả lời. Tái hiện trực tiếp OpenRouter với đúng prompt và bằng chứng của câu hỏi (10 đoạn trích, `deepseek/deepseek-v4.1-flash`, `reasoning.effort = "low"`, `max_tokens = 1400`, `temperature = 0`) cho thấy:

- HTTP `200`, thời gian `8.04s`, `finish_reason = "length"`, `content = null`.
- `completion_tokens = 1400`, trong đó `reasoning_tokens = 1400`: model tiêu hết ngân sách token cho suy luận nên không còn token để viết câu trả lời.
- Adapter `openrouter.py` coi `content` rỗng + `finish_reason = "length"` là `ProviderError("loi_sinh")`, trong khi timeout `8.0s` cũng sát với độ trễ thực tế của câu hỏi dài.
- Cùng prompt với `reasoning.effort = "low"` và `max_tokens = 3000` trả `finish_reason = "stop"`, `content = 1771 ký tự`, `completion_tokens = 2748` (`reasoning_tokens = 1977`), hoàn tất sau `11.96s`.
- Khi kiểm lại trên stack production, cùng câu hỏi dùng `completion_tokens` từ `2562` đến `3200` (`reasoning_tokens` từ `2117` đến `2752`) trong `8.0–11.0s`; có lượt chạm đúng trần `3200` với `finish_reason = "length"` và có lượt vượt timeout `15.0s`. Vì vậy chốt `max_tokens = 4096`, `timeout_seconds = 20.0s` và `turn.deadline_seconds = 45.0s` để chừa biên cho cả độ dài reasoning lẫn độ trễ provider.

## Các phương án đã cân nhắc

- **Phương án A — tắt reasoning của Generator (`reasoning_effort = "none"`)**: cùng câu hỏi trả lời trong `2.25s` với `reasoning_tokens = 0`, nhưng hạ độ tuân thủ định dạng từ 10/10 xuống 8/10 theo S-02, làm tăng nguy cơ phải sinh lại khi Kiểm trích dẫn thất bại. Không chọn vì ưu tiên giữ chất lượng định dạng và trích dẫn.
- **Phương án B — giữ reasoning `low`, nới `max_tokens` lên `4096` và timeout Generator lên `20.0s` (đã chọn)**: xử lý đúng nguyên nhân gốc (thiếu ngân sách token cho reasoning và thiếu thời gian cho câu trả lời dài), giữ nguyên chất lượng của Generator; đổi lại tăng ngân sách độ trễ xấu nhất của một lượt từ `25s` lên `45s`.
- **Phương án C — fallback trong adapter khi `finish_reason = "length"` và `content` rỗng**: gọi lại một lần với reasoning tắt thay vì báo lỗi. Không chọn ngay vì thêm một lời gọi model ẩn, tăng chi phí và độ trễ khó lường (khoảng `8s + 2s`) và làm phức tạp hợp đồng của `LLMClient`; có thể cân nhắc bằng ADR mới nếu sau này vẫn tái diễn.
- **Sửa thân ADR-0012/ADR-0009**: vi phạm quy tắc bất biến lịch sử ADR trong `docs/agents/domain.md`. ADR-0016 thay thế phần quyết định cấu hình runtime của ADR-0012; lịch sử nghiệm thu và số liệu benchmark cũ vẫn giữ nguyên để đối chiếu.

## Hệ quả và ràng buộc

- **Giữ nguyên chất lượng định dạng**: `generator.reasoning_effort` vẫn là `"low"`; mọi câu trả lời vẫn qua Kiểm trích dẫn tất định và tối đa 1 lần sinh lại như [ADR-0013](0013-citation-check-length-units-and-formulas.md).
- **Ngân sách thời gian nhất quán**: `analyzer 3.5s + embedding 5.0s (trần tĩnh 2.3s) + rerank 3.0s (trần tĩnh 2.0s) + generator 20.0s` bằng `31.5s` theo kiểm tra hợp đồng cấu hình, nên `turn.deadline_seconds = 45.0` chứa Generator lần 1 (`20.0s`), Retry (`19.6s`) cùng biên an toàn. `deploy/nginx.conf` giữ `proxy_read_timeout 75s`, vẫn lớn hơn hạn lượt mới.
- **Ngân sách token không bị cắt cụt**: reasoning token vẫn tiêu chung `max_tokens`; nếu vì lý do nào đó `max_tokens = 4096` vẫn hết token và `content` rỗng, adapter tiếp tục fail-closed bằng `ProviderError("loi_sinh")` thay vì trả câu trả lời rỗng hoặc bỏ qua Kiểm trích dẫn.
- **Khoản đặt giữ ngân sách theo lượt không đổi**: `budget.turn_cost_reserve_usd = 0.005` vẫn đủ theo mức giá hiện hành cho tối đa hai lần sinh; nếu chi phí thực vượt khoản đặt giữ, Budget Guard vẫn quyết toán theo chi phí thật theo ADR-0008/ADR-0009.
- **Chưa nghiệm thu lại benchmark độc lập**: kết quả P7/M4 (`p95 3.04s`, `$0.00094/câu`, các ngưỡng chất lượng của ADR-0012) được đo trên cấu hình cũ. ADR này giữ nguyên các ngưỡng chất lượng đó và yêu cầu chạy lại bộ benchmark độc lập trước khi công bố P7/M4 cho cấu hình mới; chưa có số liệu benchmark mới tại thời điểm ban hành ADR.
- **Kiểm chứng cục bộ và production đã chạy**: tái hiện trực tiếp OpenRouter như trên; bộ kiểm `backend` xác nhận `GENERATOR_MAX_TOKENS == 4096`, `generator.timeout_seconds == 20.0`, `turn.deadline_seconds == 45.0`, hợp đồng cấu hình hợp lệ và ngân sách thời gian Generator/Retry dùng đúng trần mới. Sau khi rebuild/recreate API production, câu hỏi lỗi trả đủ chuỗi SSE `answer`/`done` qua cả local (`12.72s`, `2100` completion token) và domain công khai (`15.65s`, `2265` completion token), đều có `finish_reason = "stop"`.
