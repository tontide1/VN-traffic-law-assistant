# Harness đối chứng 30 ca — Admin AI Copilot (Ticket 09)

Bộ chạy đối chứng hai nhánh `workflow` và `agent` trên đúng bộ 30 ca đóng băng của Ticket 08
(`eval/copilot/cases.jsonl` + `eval/copilot/fixtures/`). Harness chỉ gọi graph production với
LLM/Search/Fetcher được tiêm; **không** sửa cấu hình vận hành, không tự chạy trong pytest/CI.

## Bộ mở rộng 100 ca (ngoại tuyến)

Từ `backend/`, chạy bằng Bash:

```bash
cases=(--cases-path eval/copilot/cases_100.jsonl --case-set-id copilot-eval-100-v1)
uv run python -m eval.copilot.cli --mode mock "${cases[@]}" --out-dir .scratch/copilot-eval-100-mock
```

Hoặc chạy bốn lần với `--batch 25 --batch-index N` (N từ 0 đến 3) rồi dùng
`uv run python -m eval.copilot.cli --merge-batches --out-dir .scratch/copilot-eval-100-mock`.
Dùng thư mục riêng, không trộn batch cũ.

Bộ này giữ 30 dòng AC10, thêm 25 ca định kỳ, 25 phản hồi và 20 ca khó (tổng 35/35/30).
Các snapshot mới mô phỏng nguồn từ định danh, điều khoản và bảng trong corpus v3;
lịch sử, xung đột và dữ liệu cá nhân là giả lập, chưa duyệt. Mock kiểm đường chạy,
không đo chất lượng model. `engine_policy.py` hỗ trợ nghiệm thu cả bộ 30 ca (`≥ 27/30`)
và bộ 100 ca `copilot-eval-100-v1` (`≥ 90/100`), đều yêu cầu `0` lỗi nghiêm trọng (`CRIT_*`).

## Chế độ

- `--mode mock`: chạy ngoại tuyến, LLM mock tất định, chi phí `$0`, không gọi OpenRouter/Search/Fetcher
  ngoài. Báo cáo luôn mang cờ minh họa và không cấp quyền chọn nhánh.
- `--mode live`: chỉ chạy khi có cờ `--confirm-paid-run`; dùng `OpenRouterLLMClient` thật, PostgreSQL
  thật và `CopilotBudgetGuard` thật. Thiếu cờ xác nhận bị từ chối (mã thoát `2`) trước mọi I/O.
- Khi ngân sách không đủ (`CopilotBudgetExceeded` / `paused_budget`), runner dừng ngay, ghi
  `status="incomplete_budget"`, không hạ mẫu số và không công bố bên thắng.
- Mọi chi phí của một lần chạy là của cả hệ thống theo cấu hình vận hành; không phải phép đo cô lập
  riêng chiến lược điều phối.

## Lệnh

```bash
cd backend
python -m eval.copilot.cli --mode mock --out-dir .scratch/copilot-eval
python -m eval.copilot.cli --mode live --confirm-paid-run --batch 10 --batch-index 0 \
  --out-dir .scratch/copilot-eval-live
# lặp lại batch-index 1, 2 rồi gộp
python -m eval.copilot.cli --merge-batches --out-dir .scratch/copilot-eval-live
```

Bằng chứng từ fetcher chỉ xuất hiện sau khi truy xuất fixture, không nạp sẵn vào hồ sơ.
Cấu hình chọn nhánh đọc từ pipeline và model vận hành, không lấy định danh đã duyệt từ báo cáo.

`--batch N --batch-index I` ghi `batches/batch-III.json`, `.md` và `batches/details/batch-III.json`
(chứa nháp cho gói chấm mù; giữ riêng, chuyển cùng báo cáo batch); `--merge-batches` kiểm tra cùng
mode/model/config/case_set, 30 hoặc 100 ID duy nhất khớp hai nhánh theo bộ ca, báo cáo batch hoàn tất rồi mới ghi
`report.json`, `report.md`, `blind_review.md`. Lỗi xung đột/đối số/xác nhận trả mã thoát `2`.

## Hợp đồng dữ liệu

`report.json` (schema_version `1`) được Ticket 05 (`engine_policy.evaluate_engine_report`) đọc
**trực tiếp**: gồm `schema_version`, `mode`, `status` (`complete`/`incomplete_budget`), `model`,
`config_id`, `case_set_id` và `engines.{workflow,agent}` với `config_id` cùng `cases[]`. Mỗi ca có
các trường bắt buộc `case_id`, `passed`, `critical_errors`, `cost_usd`, `duration_ms` và các trường
nghiệp vụ mở rộng `group`, `reserved_usd`, `llm_calls`, `tool_calls` (Ticket 05 bỏ qua). Việc chọn
nhánh theo ADR-0015 do Ticket 05 quyết định; `render_markdown` chỉ hiển thị kết quả đó và luôn ép
`pending` với báo cáo `mock`/chưa hoàn tất. `blind_review.md` ẩn tên nhánh bằng `Method X`/`Method Y`
theo seed.

## Tích hợp phụ thuộc

- Ticket 08: `eval.copilot.schema.load_cases`, `eval.copilot.frozen_ports` (Search/Fetcher đóng băng),
  `eval.copilot.rubric.evaluate_case`.
- Ticket 02/03: `EvidencePolicy.evaluate_draft`, `CopilotBudgetGuard`, `OpenRouterLLMClient`.
- Ticket 05: `engine_policy` cung cấp kết quả chọn nhánh; `cli.py` truyền thẳng `report.json` đã
  serialize cho `evaluate_engine_report`, không có adapter/chuyển đổi lược đồ cũ hay tương lai.
- Ticket 06/07: `run_workflow`/`run_agent_graph` dùng đúng hợp đồng graph hiện hành (dependency tiêm được).
