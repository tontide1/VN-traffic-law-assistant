# Mở rộng kiểm trích dẫn phân tầng cho đơn vị chiều dài, số dính đơn vị và hệ số thập phân công thức

Status: active
Supersedes: ADR-0003
Superseded-by: -

Kế thừa nguyên vẹn chính sách kiểm trích dẫn phân tầng của [ADR-0003](0003-tiered-citation-check-policy.md) (sinh lại tối đa 1 lần; phân tầng `refusal` với lỗi nặng vs `answer_warning` với lỗi mềm kèm offset UTF-16 khớp `frontend/src/lib/answerText.ts`; miễn kiểm `metadata_only` nhưng cấm `[n]`), đồng thời bịt 3 lỗ hổng tái hiện trên dữ liệu QCVN 41:2024/BGTVT:

1. **Ba nhóm đơn vị chiều dài tách biệt (`length_mm`, `length_cm`, `length_m`)**:
   - `UnitGroup` mở rộng thành `money | points | month | day | year | age | speed | alcohol | percent | length_mm | length_cm | length_m`.
   - `length_mm` nhận `mm`/`milimét`; `length_cm` nhận `cm`/`xentimét`; `length_m` nhận `m`/`mét` (chỉ khớp khoảng trắng ngang `[ \t]*` để không ghép chữ rời qua dòng mới OCR kiểu `50\nm\na\nt`, và ranh giới `(?![\w/]|[ \t]*/)` để loại `mg`, `ml`, `miligam`, `m2`, `mA`, `mm/s`, `mm / s`).
   - **Không tự quy đổi** giữa `mm`, `cm`, `m`: so khớp đòi hỏi cùng `group` và bằng giá trị (`candidate.group == answer.group`, so sánh float với `math.isclose` dung sai `1e-9`). Nhờ đó `"33 cm [1]"` không khớp `"33 mm"` và `"100 cm [1]"` không khớp `"1 m"`.
2. **Số dính đơn vị chiều dài và tiền tố trị số**:
   - Bộ trích `extract_legal_numbers` nhận cả số viết liền trước đơn vị chiều dài (`30cm`, `10cm`, `50mm`, `3m`) lẫn số cách bởi khoảng trắng ngang (`30 cm`, `10 mm`, `3 m`), bảo đảm không bỏ lọt `con_so_khong_khop` (ví dụ trả lời `"B ≤ 31cm"` trên nguồn `"B ≤ 30cm"`).
   - Loại trừ tiền tố mã vạch `Vạch` / `Vạch số` (`Vạch 3.1a`, `Vạch 3.1b`, `Vạch 9.5a..d`) để không tạo bằng chứng số giả; đồng thời thu hẹp loại trừ `số` để giữ trị số sau `hệ số`, `thông số`, `chỉ số`, `tỷ số`, `tỉ số`.
3. **Số thập phân có `0.` đứng đầu, hàng nghìn đệm `0`, đề mục đa cấp và hệ số công thức**:
   - Chuỗi khớp `\d{1,3}(?:\.\d{3})+` chỉ đọc là thập phân khi có **đúng 1 dấu chấm và bắt đầu bằng `0.`** (`"0.625"` → `0.625`, `"0.500"` → `0.5`); các trường hợp còn lại giữ nguyên quy ước hàng nghìn có đệm số 0 (`"04.000.000"` → `4_000_000.0`, `"04.000"` → `4_000.0`, `"4.000.000"` → `4_000_000.0`, `"1.500"` → `1_500.0`).
   - Chuỗi có `≥ 2` dấu chấm mà không phải hàng nghìn (đề mục đa cấp kiểu `4.1.1`, `13.1.10`, `1.2.3`) trả `None` và bị bỏ qua, không ném `ValueError`.
   - `extract_legal_numbers` nhận số thập phân **đúng 1 dấu phân cách** (`\d+[.,]\d+`) đứng ngay trước biến chữ ASCII của công thức (`0.625V.W`, `0.999V.W`, `0.625V`, `0.5a`, `1.25x`). Các dạng không có biến tách rõ như `0.625VW` hoặc `0.625V²W` chưa thuộc phạm vi hỗ trợ.

## Các phương án đã cân nhắc

- **Quy đổi tất định `mm`/`cm`/`m` về chung `mm`**: Giảm cảnh báo khi diễn giải quy đổi đúng, nhưng dễ che giấu sai lệch đơn vị in trong nguồn QCVN 41 (đặc biệt Phụ lục P nơi cùng một bảng/mục có khi in `cm` và `mm` xen kẽ như `IE.459a`/`IE.459b`, hoặc cảnh báo nguồn ở `IE.463b`/`IE.463c`/`IE.472d`). Chính sách an toàn là giữ nguyên đơn vị nguồn và đòi hỏi khớp đúng nhóm.
- **Loại công thức kiểu `0.625V.W` khỏi phạm vi trả lời tự động ngay ở ADR này**: Có thể giảm rủi ro sai số công thức, nhưng không giải quyết gốc lỗi của bộ trích số (`_parse_number("0.625") == 625.0` và `30cm -> []`). Vá trực tiếp bộ trích + test hồi quy xử lý được cả dữ liệu QCVN 41 lẫn câu trả lời số thập phân bất kỳ.
- **Sửa thân `ADR-0003`**: Vi phạm quy tắc bất biến lịch sử của `docs/agents/domain.md` (được kiểm đối chiếu bằng diff/băm; `backend/tests/test_docs_adr.py` kiểm header, chuỗi thay thế và sự tồn tại của tham chiếu).

## Hệ quả và ràng buộc

- Mọi bất biến phân tầng và offset UTF-16 từ ADR-0003 giữ nguyên hiệu lực:
  - Chuẩn hoá `\r\n` → `\n`, loại ký tự ngoài BMP và gỡ Markdown thừa trước khi tính `start`/`end`.
  - Lỗi nặng (`trich_dan_ngoai_bang_chung`, `trich_dan_dieu_khoan_bai_bo`, `cau_khong_trich_dan`) và lỗi mềm (`con_so_khong_trich_dan`, `con_so_khong_khop`) giữ nguyên định nghĩa; vị trí `error.text` trên số dính đơn vị (`31cm`) trỏ đúng chuỗi số (`"31"`).
  - Nhánh `metadata_only` vẫn miễn kiểm trích dẫn nhưng cấm chứa `[n]`.
  - Trong `_matches`, so khớp chặt đòi hỏi `candidate.group == answer.group` (số không xác định nhóm chỉ khớp số không nhóm), phản ánh đúng hành vi hiện tại của `citation_check.py`.
- Giới hạn còn giữ nguyên: chưa kiểm suy diễn ngữ nghĩa (đánh giá ngoại tuyến qua `Faithfulness`), chưa hỗ trợ đơn vị diện tích (`m2`/`m²`), đơn vị ghép (`mm/s`/`mm / s`), hay dạng công thức ghép nhiều chữ cái không phân cách (`0.625VW`, `0.625V²W`). Với bảng thô mất cấu trúc cột (vd chữ rời OCR trong QCVN 41), vẫn cần dữ liệu bảng chuẩn hoá trước khi nạp Chặng D.
- Tài liệu và mã mới dẫn chiếu ràng buộc kiểm trích dẫn theo `ADR-0013` (hoặc giữ nguyên trích dẫn lịch sử tới `ADR-0003` ở `ROADMAP.md`/`HANDOFF.md`).
