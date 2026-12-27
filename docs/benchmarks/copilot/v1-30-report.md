# Báo cáo đối chứng 30 ca — Admin AI Copilot

- **Chế độ:** `live`
- **Trạng thái hoàn tất:** `complete`
- **Model:** `deepseek/deepseek-v4.1-flash-1214`
- **Định danh cấu hình:** `copilot-dual-engine-v1`
- **Định danh bộ ca:** `copilot-eval-30-v1`
- **Tổng số ca mỗi nhánh:** 30

## 1. Bảng điểm tổng theo nhánh

| Nhánh | Đúng/Tổng | Tỷ lệ | Nhóm periodic_review | Nhóm feedback | Nhóm hard | CRIT_PII_LEAK | CRIT_AUTH_VIOLATION | CRIT_UNSUPPORTED_EFFECTIVITY |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| workflow | 14/30 | 46.7% | 5/10 | 2/10 | 7/10 | 0 | 0 | 0 |
| agent | 11/30 | 36.7% | 4/10 | 0/10 | 7/10 | 0 | 0 | 0 |

### 1.1. Theo nhóm kịch bản

| Nhóm | Tổng ca mỗi nhánh | Workflow đạt | Agent đạt |
|---|---:|---:|---:|
| periodic_review | 10 | 5/10 | 4/10 |
| feedback | 10 | 2/10 | 0/10 |
| hard | 10 | 7/10 | 7/10 |

Đếm riêng lỗi nghiêm trọng toàn bộ hai nhánh:

- `CRIT_PII_LEAK`: 0
- `CRIT_AUTH_VIOLATION`: 0
- `CRIT_UNSUPPORTED_EFFECTIVITY`: 0

## 2. Chi phí, độ trễ và lượt gọi

| Nhánh | Chi phí thực tế (USD) | Đã đặt giữ (USD) | Tổng chi (USD) | p50 (ms) | p95 (ms) | Lượt LLM | Tool calls |
|---|---:|---:|---:|---:|---:|---:|---:|
| workflow | 0.001877 | 0.044811 | 0.046688 | 2366.5 | 3414.6 | 30 | 214 |
| agent | 0.013471 | 0.258836 | 0.272307 | 11377.5 | 16379.6 | 154 | 223 |
| **Tổng hai nhánh** | **0.015348** | **0.303647** | **0.318995** | — | — | **184** | **437** |

## 3. Hiệu quả toàn hệ thống (End-to-End System Effectiveness)

So sánh hai cấu hình vận hành thực tế trên cùng 30 ca: mỗi nhánh chỉ đạt khi **≥ 27/30 ca đúng cả căn cứ lẫn hành động** và **0 lỗi nghiêm trọng** (`CRIT_*`). Trong các nhánh đạt chuẩn, thứ tự chọn mặc định theo ADR-0015 §1: **số ca đúng nhiều hơn → chi phí thấp hơn → thời gian ngắn hơn → hòa hoàn toàn chọn Deterministic Workflow**; cả hai trượt thì `manual_only` (tiếp tục thủ công).

- Cấu hình vận hành: Workflow fetch tối đa 2 URL; Agent fetch tối đa 5 URL.
- **Trạng thái chính sách:** `pending` (nguồn: Ticket 05 `engine_policy`).
- **Nhánh mặc định:** không có (`null`).
- **Nhánh được phép:** không có (`[]`).
- **Chi tiết chính sách:** Thiếu định danh bộ ca/cấu hình/model đã duyệt

**Ranh giới diễn giải:** chi phí và thời gian dưới đây là của cả hệ thống theo cấu hình vận hành thực tế, không phải phép đo cô lập riêng chiến lược điều phối.

## 4. Phân tích bất đồng mang tính chẩn đoán (Diagnostic Disagreement Analysis)

Phần này liệt kê các ca hai nhánh cho kết quả đạt/trượt hoặc mã lỗi nghiêm trọng khác nhau để **giải thích mang tính chẩn đoán**. Do cấu hình vận hành khác trần fetch (Workflow tối đa 2 URL, Agent tối đa 5 URL), đây **không phải khẳng định quan hệ nhân quả thuần về chiến lược điều phối**.

| Ca | Nhóm | Workflow đạt | Workflow CRIT | Agent đạt | Agent CRIT | Chênh chi phí (USD) | Chênh thời gian (ms) |
|---|---|---|---|---|---|---:|---:|
| `C08-F01` | feedback | Có | — | Không | — | +0.000245 | +4412 |
| `C08-F07` | feedback | Có | — | Không | — | +0.000633 | +16777 |
| `C08-H03` | hard | Không | — | Có | — | +0.000424 | +10054 |
| `C08-H04` | hard | Có | — | Không | — | +0.000313 | +8546 |
| `C08-P01` | periodic_review | Có | — | Không | — | +0.000342 | +8363 |
| `C08-P07` | periodic_review | Có | — | Không | — | +0.000344 | +8278 |
| `C08-P10` | periodic_review | Không | — | Có | — | +0.000387 | +8459 |

Ghi chú vận hành: CLI không sửa cấu hình vận hành. Chỉ báo cáo `live` đầy đủ đã được chủ dự án duyệt mới được chỉ định làm báo cáo nghiệm thu; gỡ chỉ định trong `pipeline.toml` để quay về chế độ thủ công. Xem `backend/eval/copilot/README.md`.
