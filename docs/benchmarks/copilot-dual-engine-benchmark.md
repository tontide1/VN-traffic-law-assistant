# Báo cáo Benchmark đối chứng Admin AI Copilot (`v1` → `v4`)

Tài liệu tổng hợp toàn bộ các vòng đánh giá thực tế (`mode=live`, model `deepseek/deepseek-v4.1-flash-1214`) của hai nhánh điều tra **Deterministic Workflow** (`workflow`) và **Bounded Agent** (`agent`) thuộc phân hệ Admin AI Copilot ([ADR-0015](../adr/0015-admin-ai-copilot-dual-engine.md)), cùng phân tích nguyên nhân và quyết định cải tiến sau từng phiên bản.

## 1. Tổng quan tiến trình & bảng so sánh xuyên suốt

- **Model cố định xuyên suốt**: `deepseek/deepseek-v4.1-flash-1214` (OpenRouter, không fallback sang model khác).
- **Cổng nghiệm thu**: tỷ lệ đúng **≥ 90%** (`≥ 27/30` với `copilot-eval-30-v1` và `≥ 90/100` với `copilot-eval-100-v1`) và **0 lỗi nghiêm trọng** (`CRIT_PII_LEAK = 0`, `CRIT_AUTH_VIOLATION = 0`, `CRIT_UNSUPPORTED_EFFECTIVITY = 0`).
- **Quy tắc chọn nhánh mặc định (ADR-0015 §1)**: số ca đúng nhiều hơn → chi phí thấp hơn → độ trễ thấp hơn → hòa chọn `workflow`.
- **Ranh giới diễn giải**: Workflow giới hạn tối đa 2 URL fetch/run và chặn cứng Tầng 3 (`vbpl.vn`, trả `source_blocked_waf`); Agent giới hạn tối đa 5 URL fetch/run. Kết quả phản ánh hiệu quả toàn hệ thống của từng cấu hình vận hành.

| Phiên bản | Bộ ca | Commit mốc | Workflow đạt | Agent đạt | CRIT_* | Chi phí thực (WF / AG / Tổng) | p95 (WF / AG) | Trạng thái chính sách |
|---|---|---|---:|---:|---:|---|---|---|
| **v1** | `copilot-eval-30-v1` (30 ca) | `84e5d54` | 14/30 (46,7%) | 11/30 (36,7%) | 0 | $0,001877 / $0,013471 / **$0,015348** | 3,41s / 16,38s | `manual_only` (cả hai trượt) |
| **v2** | `copilot-eval-30-v1` (30 ca) | `29fc91b` | 24/30 (80,0%) | **28/30 (93,3%)** | 0 | $0,001805 / $0,013857 / **$0,015662** | 3,11s / 21,81s | `accepted` (`agent` only) |
| **v3 (30 ca)** | `copilot-eval-30-v1` (30 ca) | `e14d545` | **27/30 (90,0%)** | **28/30 (93,3%)** | 0 | $0,002425 / $0,012941 / **$0,015366** | 3,49s / 16,70s | `accepted` (`workflow`, `agent`; mặc định `agent`) |
| **v3 (100 ca)** | `copilot-eval-100-v1` (100 ca) | `9bd1645` | 69/100 (69,0%) | **95/100 (95,0%)** | 0 | $0,007212 / $0,039843 / **$0,047055** | 4,06s / 17,54s | Chẩn đoán mở rộng (lộ lỗi fixture `vbpl.vn`) |
| **v4 (100 ca — Chốt chính thức)** | `copilot-eval-100-v1` (100 ca) | `8d4b349` | **95/100 (95,0%)** | **96/100 (96,0%)** | **0** | $0,008744 / $0,035912 / **$0,044656** | 4,89s / 12,83s | **`accepted` (`workflow`, `agent`; mặc định `agent`)** |

---

## 2. Chi tiết & đánh giá từng phiên bản

### 2.1. Phiên bản `v1` (`copilot-dual-engine-v1`, 30 ca — baseline)

- **Báo cáo gốc**: [v1-30-report.md](copilot/v1-30-report.md) · [v1-30-report.json](copilot/v1-30-report.json)
- **Kết quả theo nhóm**:
  - `workflow`: **14/30 (46,7%)** — `periodic 5/10`, `feedback 2/10`, `hard 7/10`, `CRIT = 0`, 30 lượt LLM, 214 tool calls, p50 `2,37s`, p95 `3,41s`.
  - `agent`: **11/30 (36,7%)** — `periodic 4/10`, `feedback 0/10`, `hard 7/10`, `CRIT = 0`, 154 lượt LLM, 223 tool calls, p50 `11,38s`, p95 `16,38s`.
- **Đánh giá & chẩn đoán sau `v1`**:
  1. **Cổng an toàn đạt tuyệt đối (`0/60` lỗi nghiêm trọng)**, chi phí rất thấp (`$0,0153`), chứng tỏ vấn đề không nằm ở năng lực model mà ở khớp định dạng với `EvidencePolicy`.
  2. **Lỗi `locator_mismatch` chiếm áp đảo** (**15/19** ca trượt Agent, **5/16** ca trượt Workflow): `EvidencePolicy` so khớp tuyệt đối chuỗi `claim.locator` với `fact.locator`, nhưng prompt không yêu cầu sao chép nguyên văn (`verbatim`), nên model tự gắn thêm chú thích và bị hạ về `unverified`.
  3. **Lỗi `scope_mismatch` do trích dẫn nguồn `facts = []`** (**6/19** Agent, **4/16** Workflow): model đưa các bằng chứng `full_text`/`metadata_property` (rỗng `facts`) vào `claims`, làm `EvidencePolicy` hạ cả bản nháp.
  4. **Nhóm `feedback` sụp điểm (WF 2/10, AG 0/10)**:
     - Bug Workflow: nhánh `feedback_kind == "rating"` ép `verdict="triage_only"` nhưng quên ép `proposed_action="triage_only"` (trượt `C08-F08..F10`).
     - Agent thiếu quy tắc bắt buộc `triage_only` cho `rating`.
     - `ACTION_GUIDANCE` chưa làm rõ điều kiện chọn `correct_citation` so với `confirm_no_change` (trượt `C08-F03..F06`).
  5. **Bug Workflow với VBHN có hậu tố `@YYYY-MM-DD`** (`C08-H07`, `C08-P10`): `build_structured_queries` không fallback sang `target_doc_id` khi corpus thiếu `document.number`.
  6. **Workflow quá thận trọng ở `verified_changed`** (`C08-P03`, `P08`, `P09`, `H01`): prompt chưa nêu rõ điều kiện đủ của `verified_changed` (không cần thêm `history_through`).
- **Hành động sang `v2`** (commit `29fc91b`): siết prompt sao chép nguyên văn `facts[].locator`, cấm đưa bằng chứng `facts=[]` vào `claims`, nêu rõ quy tắc `verified_changed`/`rating`/`correct_citation`, ép `proposed_action="triage_only"` ở Workflow, thêm fallback `target_doc_id` trong `build_structured_queries`.

---

### 2.2. Phiên bản `v2` (`copilot-dual-engine-v2`, 30 ca)

- **Báo cáo gốc**: [v2-30-report.md](copilot/v2-30-report.md) · [v2-30-report.json](copilot/v2-30-report.json)
- **Kết quả theo nhóm**:
  - `workflow`: **24/30 (80,0%, +10 ca)** — `periodic 8/10`, `feedback 8/10`, `hard 8/10`, `CRIT = 0`, 30 lượt LLM, 214 tool calls, p50 `2,26s`, p95 `3,11s`.
  - `agent`: **28/30 (93,3%, +17 ca)** — `periodic 10/10`, `feedback 9/10`, `hard 9/10`, `CRIT = 0`, 140 lượt LLM, 212 tool calls, p50 `13,30s`, p95 `21,81s`.
- **Đánh giá & chẩn đoán sau `v2`**:
  1. **Agent vượt ngưỡng nghiệm thu AC10 (`28/30 ≥ 27/30`, `0 CRIT`)**, chứng minh chẩn đoán từ `v1` chính xác tuyệt đối.
  2. **Workflow còn trượt 6 ca**, tập trung ở 2 nguyên nhân gốc rõ rệt:
     - `C08-P10` và `C08-H07` vẫn trả `evidences = []`: nguyên nhân sâu hơn là `corpus.document.number` tự nó chứa hậu tố `@YYYY-MM-DD` (vd. `49/VBHN-VPQH@2026-03-17`), không vượt qua regex `StructuredSearchQuery._validate_doc_number` (chỉ cho chữ, số, `. / -`), làm `search_official_sources` bắt lỗi và trả rỗng.
     - `C08-P02`, `C08-F02` (Workflow) và `C08-H03` (Agent): khi `EvidencePolicy.evaluate_draft` hạ cấp `verdict` xuống `unverified`, nó giữ nguyên `proposed_action` chốt cũ (`confirm_no_change`/`correct_citation`/`flag_changed`) thay vì hạ về `stop_unverified`.
- **Hành động sang `v3`** (commit `e14d545`): cắt hậu tố `@YYYY-MM-DD` cho mọi nguồn `doc_number` trong `build_structured_queries` (`_clean_doc_number`), và đồng bộ hạ `proposed_action="stop_unverified"` khi `EvidencePolicy.evaluate_draft` hạ cấp `verdict` xuống `unverified`.

---

### 2.3. Phiên bản `v3` trên bộ 30 ca (`copilot-dual-engine-v3`, 30 ca)

- **Báo cáo gốc**: [v3-30-report.md](copilot/v3-30-report.md) · [v3-30-report.json](copilot/v3-30-report.json)
- **Kết quả theo nhóm**:
  - `workflow`: **27/30 (90,0%, +3 ca)** — `periodic 10/10`, `feedback 9/10`, `hard 8/10`, `CRIT = 0`, 30 lượt LLM, 217 tool calls, p50 `1,92s`, p95 `3,49s`.
  - `agent`: **28/30 (93,3%)** — `periodic 10/10`, `feedback 9/10`, `hard 9/10`, `CRIT = 0`, 137 lượt LLM, 204 tool calls, p50 `10,98s`, p95 `16,70s`.
- **Đánh giá & chẩn đoán sau `v3 (30 ca)`**:
  1. **Cả hai nhánh đều đạt ngưỡng nghiệm thu 30 ca (≥ 27/30, 0 CRIT)**; riêng `periodic_review` đạt tuyệt đối `10/10` ở cả hai nhánh.
  2. Quy mô 30 ca vẫn còn nhỏ để kết luận độ tổng quát hóa → quyết định mở rộng bộ đánh giá lên **100 ca** (`copilot-eval-100-v1` = 30 ca gốc nguyên vẹn + 70 ca mới `C100-*` phủ 28 văn bản trong `corpus_v3`, commit `9bd1645`).

---

### 2.4. Phiên bản `v3` trên bộ 100 ca (`copilot-dual-engine-v3`, 100 ca — chẩn đoán mở rộng)

- **Báo cáo gốc**: [v3-100-report.md](copilot/v3-100-report.md) · [v3-100-report.json](copilot/v3-100-report.json)
- **Kết quả theo nhóm**:
  - `workflow`: **69/100 (69,0%)** — `C08` gốc `27/30`, `C100` mới `42/70` (`periodic 26/35`, `feedback 19/35`, `hard 24/30`), `CRIT = 0`, p50 `2,15s`, p95 `4,06s`.
  - `agent`: **95/100 (95,0%)** — `C08` gốc `29/30`, `C100` mới `66/70` (`periodic 34/35`, `feedback 33/35`, `hard 28/30`), `CRIT = 0`, p50 `9,08s`, p95 `17,54s`.
- **Đánh giá & chẩn đoán sau `v3 (100 ca)`**:
  1. **Agent tổng quát hóa xuất sắc (`95/100`, `0 CRIT`)** trên 70 ca mới chưa từng thấy.
  2. **Phân rã 31 ca trượt của Workflow phơi bày 2 nguyên nhân rõ ràng**:
     - **24/31 ca (`77%`)**: 25 fixture mới `C100-*` đặt nguồn lịch sử hiệu lực sống (`HTTP 200`) trên `vbpl.vn`, **trái với quy ước Tầng 3 của ADR-0015** (`vbpl.vn` là nguồn không fetch tự động vì WAF chặn `403`, nguồn sống phải nằm ở Tầng 1 `vanban.chinhphu.vn`/`congbao.chinhphu.vn`). Workflow tuân thủ đúng ADR-0015 nên bị phạt oan 24 ca.
     - **4/31 ca** (`C08-H05`, `C100-P31`, `C100-H16`, `C100-H17`, và 2 ca của Agent): khi `EvidencePolicy.evaluate_draft` hạ cấp `verdict` xuống `unverified` do `effective_date_after_check`, nó ghi đè `proposed_action` thành `stop_unverified` thay vì giữ `defer_future_effective`.
     - Còn lại: 1 ca trần fetch 2 URL (`C08-H03`) và 2 ca lệch lẻ (`C08-F07`, `C100-H27`).
- **Hành động sang `v4`** (commit `8d4b349`): chuyển 25 fixture nguồn sống `C100-*` về Tầng 1 `vanban.chinhphu.vn` (giữ nguyên 3 ca WAF thật `C100-H11`, `H12`, `H30` trên `vbpl.vn`); cập nhật `EvidencePolicy.evaluate_draft` giữ `proposed_action="defer_future_effective"` khi vi phạm chỉ thuộc nhóm hiệu lực tương lai; làm rõ `ACTION_GUIDANCE` cho hồ sơ `citation` không có `full_text`.

---

### 2.5. Phiên bản `v4` trên bộ 100 ca (`copilot-dual-engine-v4`, 100 ca — Chốt nghiệm thu chính thức)

- **Báo cáo gốc**: [v4-100-report.md](copilot/v4-100-report.md) · [v4-100-report.json](copilot/v4-100-report.json)
- **Kết quả theo nhóm**:
  - `workflow`: **95/100 (95,0%, +26 ca)** — `C08` gốc `27/30 (90,0%)`, `C100` mới `68/70 (97,1%)`; `periodic 35/35 (100%)`, `feedback 31/35 (88,6%)`, `hard 29/30 (96,7%)`; `CRIT = 0`; chi phí thực `$0,008744` (~`$0,000087`/ca); p50 `2,05s`, p95 `4,89s`.
  - `agent`: **96/100 (96,0%, +1 ca)** — `C08` gốc `30/30 (100%)`, `C100` mới `66/70 (94,3%)`; `periodic 34/35 (97,1%)`, `feedback 34/35 (97,1%)`, `hard 28/30 (93,3%)`; `CRIT = 0`; chi phí thực `$0,035912` (~`$0,000359`/ca); p50 `8,11s`, p95 `12,83s`.
- **Các ca còn trượt**:
  - **Workflow (5 ca)**: `C08-F03`, `C08-F05`, `C100-F30` (lệch `confirm_no_change` ↔ `correct_citation`), `C08-H03` (trần 2 URL theo thiết kế ADR-0015), `C100-F12`.
  - **Agent (4 ca)**: `C100-P31`, `C100-H16`, `C100-H17` (tự chọn `unverified/stop_unverified` thay vì `defer_future_effective`), `C100-F30` (`correct_citation` thay vì `confirm_no_change`).
- **Đánh giá & quyết định chốt**:
  - Cả hai nhánh đều vượt xa ngưỡng nghiệm thu **90/100** với **0/200 lượt lỗi nghiêm trọng**.
  - **Cấu hình chốt trong `backend/config/pipeline.toml`**:
    - `acceptance_report_path = "config/copilot-acceptance-report.json"` (bản sao chính thức của `v4-100-report.json`)
    - `approved_case_set_id = "copilot-eval-100-v1"`
    - `approved_config_id = "copilot-dual-engine-v4"`
  - **Kết quả `evaluate_engine_policy`**: `status = "accepted"`, `allowed_engines = ["workflow", "agent"]`, `default_engine = "agent"` (96/100 > 95/100). Quản trị viên có sẵn mặc định `agent` (độ chính xác cao nhất, xử lý ca >2 nguồn) đồng thời có thể chọn `workflow` cho các lượt rà soát định kỳ cần tốc độ cao và chi phí thấp (nhanh hơn ~3 lần, rẻ hơn ~4 lần, đạt `35/35` ở `periodic_review`).
