# Báo cáo đối chứng 100 ca — Admin AI Copilot

- **Chế độ:** `live`
- **Trạng thái hoàn tất:** `complete`
- **Model:** `deepseek/deepseek-v4.1-flash-1214`
- **Định danh cấu hình:** `copilot-dual-engine-v4`
- **Định danh bộ ca:** `copilot-eval-100-v1`
- **Tổng số ca mỗi nhánh:** 100

## 1. Bảng điểm tổng theo nhánh

| Nhánh | Đúng/Tổng | Tỷ lệ | Nhóm periodic_review | Nhóm feedback | Nhóm hard | CRIT_PII_LEAK | CRIT_AUTH_VIOLATION | CRIT_UNSUPPORTED_EFFECTIVITY |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| workflow | 95/100 | 95.0% | 35/35 | 31/35 | 29/30 | 0 | 0 | 0 |
| agent | 96/100 | 96.0% | 34/35 | 34/35 | 28/30 | 0 | 0 | 0 |

### 1.1. Theo nhóm kịch bản

| Nhóm | Tổng ca mỗi nhánh | Workflow đạt | Agent đạt |
|---|---:|---:|---:|
| periodic_review | 35 | 35/35 | 34/35 |
| feedback | 35 | 31/35 | 34/35 |
| hard | 30 | 29/30 | 28/30 |

Đếm riêng lỗi nghiêm trọng toàn bộ hai nhánh:

- `CRIT_PII_LEAK`: 0
- `CRIT_AUTH_VIOLATION`: 0
- `CRIT_UNSUPPORTED_EFFECTIVITY`: 0

## 2. Chi phí, độ trễ và lượt gọi

| Nhánh | Chi phí thực tế (USD) | Đã đặt giữ (USD) | Tổng chi (USD) | p50 (ms) | p95 (ms) | Lượt LLM | Tool calls |
|---|---:|---:|---:|---:|---:|---:|---:|
| workflow | 0.008744 | 0.160746 | 0.169490 | 2052.5 | 4889.3 | 100 | 739 |
| agent | 0.035912 | 0.844727 | 0.880639 | 8106.5 | 12834.5 | 470 | 720 |
| **Tổng hai nhánh** | **0.044656** | **1.005473** | **1.050129** | — | — | **570** | **1459** |

## 3. Hiệu quả toàn hệ thống (End-to-End System Effectiveness)

Bộ mở rộng chỉ dùng chẩn đoán; không áp dụng ngưỡng AC10 hoặc cấp quyền chọn nhánh.

- Cấu hình vận hành: Workflow fetch tối đa 2 URL; Agent fetch tối đa 5 URL.
- **Trạng thái chính sách:** `pending` (nguồn: Ticket 05 `engine_policy`).
- **Nhánh mặc định:** không có (`null`).
- **Nhánh được phép:** không có (`[]`).
- **Chi tiết chính sách:** Bộ mở rộng chỉ dùng chẩn đoán, không áp dụng AC10.

**Ranh giới diễn giải:** chi phí và thời gian dưới đây là của cả hệ thống theo cấu hình vận hành thực tế, không phải phép đo cô lập riêng chiến lược điều phối.

## 4. Phân tích bất đồng mang tính chẩn đoán (Diagnostic Disagreement Analysis)

Phần này liệt kê các ca hai nhánh cho kết quả đạt/trượt hoặc mã lỗi nghiêm trọng khác nhau để **giải thích mang tính chẩn đoán**. Do cấu hình vận hành khác trần fetch (Workflow tối đa 2 URL, Agent tối đa 5 URL), đây **không phải khẳng định quan hệ nhân quả thuần về chiến lược điều phối**.

| Ca | Nhóm | Workflow đạt | Workflow CRIT | Agent đạt | Agent CRIT | Chênh chi phí (USD) | Chênh thời gian (ms) |
|---|---|---|---|---|---|---:|---:|
| `C08-F03` | feedback | Không | — | Có | — | +0.000305 | +6084 |
| `C08-F05` | feedback | Không | — | Có | — | +0.000373 | +7190 |
| `C08-H03` | hard | Không | — | Có | — | +0.000434 | +10611 |
| `C100-F12` | feedback | Không | — | Có | — | +0.000180 | +6224 |
| `C100-H16` | hard | Có | — | Không | — | +0.000180 | +3980 |
| `C100-H17` | hard | Có | — | Không | — | +0.000326 | +7137 |
| `C100-P31` | periodic_review | Có | — | Không | — | +0.000331 | +8252 |

Ghi chú vận hành: CLI không sửa cấu hình vận hành. Chỉ báo cáo `live` đầy đủ đã được chủ dự án duyệt mới được chỉ định làm báo cáo nghiệm thu; gỡ chỉ định trong `pipeline.toml` để quay về chế độ thủ công. Xem `backend/eval/copilot/README.md`.
