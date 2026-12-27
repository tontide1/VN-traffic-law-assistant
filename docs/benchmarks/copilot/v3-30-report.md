# Báo cáo đối chứng 30 ca — Admin AI Copilot

- **Chế độ:** `live`
- **Trạng thái hoàn tất:** `complete`
- **Model:** `deepseek/deepseek-v4.1-flash-1214`
- **Định danh cấu hình:** `copilot-dual-engine-v3`
- **Định danh bộ ca:** `copilot-eval-30-v1`
- **Tổng số ca mỗi nhánh:** 30

## 1. Bảng điểm tổng theo nhánh

| Nhánh | Đúng/Tổng | Tỷ lệ | Nhóm periodic_review | Nhóm feedback | Nhóm hard | CRIT_PII_LEAK | CRIT_AUTH_VIOLATION | CRIT_UNSUPPORTED_EFFECTIVITY |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| workflow | 27/30 | 90.0% | 10/10 | 9/10 | 8/10 | 0 | 0 | 0 |
| agent | 28/30 | 93.3% | 10/10 | 9/10 | 9/10 | 0 | 0 | 0 |

### 1.1. Theo nhóm kịch bản

| Nhóm | Tổng ca mỗi nhánh | Workflow đạt | Agent đạt |
|---|---:|---:|---:|
| periodic_review | 10 | 10/10 | 10/10 |
| feedback | 10 | 9/10 | 9/10 |
| hard | 10 | 8/10 | 9/10 |

Đếm riêng lỗi nghiêm trọng toàn bộ hai nhánh:

- `CRIT_PII_LEAK`: 0
- `CRIT_AUTH_VIOLATION`: 0
- `CRIT_UNSUPPORTED_EFFECTIVITY`: 0

## 2. Chi phí, độ trễ và lượt gọi

| Nhánh | Chi phí thực tế (USD) | Đã đặt giữ (USD) | Tổng chi (USD) | p50 (ms) | p95 (ms) | Lượt LLM | Tool calls |
|---|---:|---:|---:|---:|---:|---:|---:|
| workflow | 0.002425 | 0.049017 | 0.051442 | 1922.0 | 3491.0 | 30 | 217 |
| agent | 0.012941 | 0.246294 | 0.259235 | 10981.5 | 16695.2 | 137 | 204 |
| **Tổng hai nhánh** | **0.015366** | **0.295311** | **0.310677** | — | — | **167** | **421** |

## 3. Hiệu quả toàn hệ thống (End-to-End System Effectiveness)

So sánh hai cấu hình vận hành thực tế trên cùng 30 ca: mỗi nhánh chỉ đạt khi **≥ 27/30 ca đúng cả căn cứ lẫn hành động** và **0 lỗi nghiêm trọng** (`CRIT_*`). Trong các nhánh đạt chuẩn, thứ tự chọn mặc định theo ADR-0015 §1: **số ca đúng nhiều hơn → chi phí thấp hơn → thời gian ngắn hơn → hòa hoàn toàn chọn Deterministic Workflow**; cả hai trượt thì `manual_only` (tiếp tục thủ công).

- Cấu hình vận hành: Workflow fetch tối đa 2 URL; Agent fetch tối đa 5 URL.
- **Trạng thái chính sách:** `pending` (nguồn: Ticket 05 `engine_policy`).
- **Nhánh mặc định:** không có (`null`).
- **Nhánh được phép:** không có (`[]`).
- **Chi tiết chính sách:** Báo cáo nghiệm thu sai định danh cấu hình đã duyệt

**Ranh giới diễn giải:** chi phí và thời gian dưới đây là của cả hệ thống theo cấu hình vận hành thực tế, không phải phép đo cô lập riêng chiến lược điều phối.

## 4. Phân tích bất đồng mang tính chẩn đoán (Diagnostic Disagreement Analysis)

Phần này liệt kê các ca hai nhánh cho kết quả đạt/trượt hoặc mã lỗi nghiêm trọng khác nhau để **giải thích mang tính chẩn đoán**. Do cấu hình vận hành khác trần fetch (Workflow tối đa 2 URL, Agent tối đa 5 URL), đây **không phải khẳng định quan hệ nhân quả thuần về chiến lược điều phối**.

| Ca | Nhóm | Workflow đạt | Workflow CRIT | Agent đạt | Agent CRIT | Chênh chi phí (USD) | Chênh thời gian (ms) |
|---|---|---|---|---|---|---:|---:|
| `C08-F06` | feedback | Không | — | Có | — | +0.000401 | +8813 |
| `C08-F07` | feedback | Có | — | Không | — | +0.000893 | +39599 |
| `C08-H05` | hard | Không | — | Có | — | +0.000568 | +16398 |

Ghi chú vận hành: CLI không sửa cấu hình vận hành. Chỉ báo cáo `live` đầy đủ đã được chủ dự án duyệt mới được chỉ định làm báo cáo nghiệm thu; gỡ chỉ định trong `pipeline.toml` để quay về chế độ thủ công. Xem `backend/eval/copilot/README.md`.
