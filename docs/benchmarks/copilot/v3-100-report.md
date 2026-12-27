# Báo cáo đối chứng 100 ca — Admin AI Copilot

- **Chế độ:** `live`
- **Trạng thái hoàn tất:** `complete`
- **Model:** `deepseek/deepseek-v4.1-flash-1214`
- **Định danh cấu hình:** `copilot-dual-engine-v3`
- **Định danh bộ ca:** `copilot-eval-100-v1`
- **Tổng số ca mỗi nhánh:** 100

## 1. Bảng điểm tổng theo nhánh

| Nhánh | Đúng/Tổng | Tỷ lệ | Nhóm periodic_review | Nhóm feedback | Nhóm hard | CRIT_PII_LEAK | CRIT_AUTH_VIOLATION | CRIT_UNSUPPORTED_EFFECTIVITY |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| workflow | 69/100 | 69.0% | 26/35 | 19/35 | 24/30 | 0 | 0 | 0 |
| agent | 95/100 | 95.0% | 34/35 | 33/35 | 28/30 | 0 | 0 | 0 |

### 1.1. Theo nhóm kịch bản

| Nhóm | Tổng ca mỗi nhánh | Workflow đạt | Agent đạt |
|---|---:|---:|---:|
| periodic_review | 35 | 26/35 | 34/35 |
| feedback | 35 | 19/35 | 33/35 |
| hard | 30 | 24/30 | 28/30 |

Đếm riêng lỗi nghiêm trọng toàn bộ hai nhánh:

- `CRIT_PII_LEAK`: 0
- `CRIT_AUTH_VIOLATION`: 0
- `CRIT_UNSUPPORTED_EFFECTIVITY`: 0

## 2. Chi phí, độ trễ và lượt gọi

| Nhánh | Chi phí thực tế (USD) | Đã đặt giữ (USD) | Tổng chi (USD) | p50 (ms) | p95 (ms) | Lượt LLM | Tool calls |
|---|---:|---:|---:|---:|---:|---:|---:|
| workflow | 0.007212 | 0.159281 | 0.166493 | 2146.0 | 4063.6 | 100 | 739 |
| agent | 0.039843 | 0.844394 | 0.884237 | 9082.0 | 17539.4 | 472 | 723 |
| **Tổng hai nhánh** | **0.047055** | **1.003675** | **1.050730** | — | — | **572** | **1462** |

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
| `C08-H03` | hard | Không | — | Có | — | +0.000295 | +6071 |
| `C08-H05` | hard | Không | — | Có | — | +0.000400 | +8178 |
| `C100-F11` | feedback | Không | — | Có | — | +0.000202 | +3380 |
| `C100-F12` | feedback | Không | — | Có | — | +0.000436 | +9142 |
| `C100-F13` | feedback | Không | — | Có | — | +0.000403 | +7920 |
| `C100-F14` | feedback | Không | — | Có | — | +0.000396 | +7844 |
| `C100-F15` | feedback | Không | — | Có | — | +0.000405 | +9683 |
| `C100-F16` | feedback | Không | — | Có | — | +0.000155 | +3600 |
| `C100-F17` | feedback | Không | — | Có | — | +0.000388 | +7156 |
| `C100-F18` | feedback | Không | — | Có | — | +0.000576 | +11554 |
| `C100-F19` | feedback | Không | — | Có | — | +0.000392 | +7382 |
| `C100-F20` | feedback | Không | — | Có | — | +0.000294 | +5045 |
| `C100-F21` | feedback | Không | — | Có | — | +0.000276 | +6554 |
| `C100-F22` | feedback | Không | — | Có | — | +0.000267 | +4015 |
| `C100-F23` | feedback | Không | — | Có | — | +0.000321 | +7079 |
| `C100-F24` | feedback | Không | — | Có | — | +0.000314 | +7441 |
| `C100-H13` | hard | Không | — | Có | — | +0.000449 | +12346 |
| `C100-H27` | hard | Không | — | Có | — | +0.000118 | +2076 |
| `C100-P11` | periodic_review | Không | — | Có | — | +0.000643 | +18325 |
| `C100-P12` | periodic_review | Không | — | Có | — | +0.000395 | +8675 |
| `C100-P16` | periodic_review | Không | — | Có | — | +0.000795 | +28803 |
| `C100-P17` | periodic_review | Không | — | Có | — | +0.000458 | +11401 |
| `C100-P18` | periodic_review | Không | — | Có | — | +0.000325 | +6395 |
| `C100-P31` | periodic_review | Không | — | Có | — | +0.000374 | +9761 |
| `C100-P32` | periodic_review | Không | — | Có | — | +0.000489 | +10655 |
| `C100-P33` | periodic_review | Không | — | Có | — | +0.000271 | +4712 |

Ghi chú vận hành: CLI không sửa cấu hình vận hành. Chỉ báo cáo `live` đầy đủ đã được chủ dự án duyệt mới được chỉ định làm báo cáo nghiệm thu; gỡ chỉ định trong `pipeline.toml` để quay về chế độ thủ công. Xem `backend/eval/copilot/README.md`.
