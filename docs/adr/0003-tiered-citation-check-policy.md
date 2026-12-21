# Áp dụng chính sách Kiểm trích dẫn phân tầng thay vì từ chối toàn bộ

Status: superseded
Supersedes: -
Superseded-by: ADR-0013

Khi bước Kiểm trích dẫn tất định phát hiện lỗi ở bản nháp đầu tiên, đường ống cho phép sinh lại tối đa 1 lần kèm các vị trí lỗi cụ thể đưa ngược vào prompt. Nếu sau lần sinh lại vẫn còn lỗi, hệ thống phân tầng xử lý: các vi phạm nghiêm trọng — bịa chỉ số trích dẫn (`trich_dan_ngoai_bang_chung`), câu khẳng định pháp lý thiếu `[n]` (`cau_khong_trich_dan`), câu trả lời không có trích dẫn hợp lệ nào, hoặc trích điều khoản đã bãi bỏ ngoài tra cứu lịch sử tường minh — bắt buộc trả về Từ chối trả lời (`Refusal`, `reason = "khong_dat_cong"`); còn các sai lệch hoặc thiếu trích dẫn con số cục bộ còn sót (`con_so_khong_khop`, `con_so_khong_trich_dan`) được trả về dưới dạng Trả lời có cảnh báo (`answer_warning`) kèm vị trí ký tự `start`/`end` chính xác để người dùng tự đối chiếu với Bằng chứng nguyên văn.

## Các phương án đã cân nhắc

- **Từ chối toàn bộ mọi lỗi sau sinh lại (`ARCHITECTURE.md` §4.6 / Bất biến #6 bản gốc)**: Chặt chẽ tối đa, nhưng làm mất các câu trả lời đúng về mặt pháp lý chỉ vì lỗi định dạng số liệu cục bộ, đồng thời bỏ phí cơ chế `answer_warning` và highlight vị trí lỗi mà frontend đã xây dựng sẵn.

## Hệ quả và ràng buộc

- Kiểm trích dẫn tất định chỉ kiểm tra tính có căn cứ về mặt cấu trúc và con số (không kiểm suy diễn ngữ nghĩa — phần đó được đánh giá ngoại tuyến qua `Faithfulness`).
- Chuẩn hoá số học có kiểm soát loại trừ số hiệu văn bản (`168/2024/NĐ-CP`), địa chỉ cấu trúc (`Điều 6`, `Khoản 5`) và ký hiệu đầu dòng khỏi bước so khớp giá trị; đồng thời chuẩn hoá số 0 đứng đầu (`04` = `4`), dấu phân cách hàng nghìn (`4.000.000` = `4000000`), số thập phân Việt/Anh (`0,25` = `0.25`), đơn vị tiền (`triệu`, `nghìn`/`ngàn`) và khoảng mở (`từ 4 đến 6 triệu đồng`).
- Văn bản nháp phải được chuẩn hoá `\r\n` → `\n` và loại bỏ ký tự ngoài BMP trước khi tính chỉ số `start`/`end` của `CheckError`, bảo đảm offset ký tự Python khớp 100% với chỉ số UTF-16 của JavaScript trong `frontend/src/lib/answerText.ts`.
- `ARCHITECTURE.md` §4.6 và Bất biến #6 đã được cập nhật đồng bộ theo chính sách phân tầng này.

## Vị ngữ tất định của phân tầng (khoá ở P3)

Phân tầng chỉ có giá trị khi `hard_errors`/`soft_errors` được định nghĩa tất định và kiểm được bằng pytest. Từ P3 áp dụng vị ngữ sau (bổ sung cho phần "Hệ quả và ràng buộc" ở trên):

- **Phạm vi kiểm theo dòng**: chỉ dòng nội dung — câu trong block `Kết luận:` và từng bullet `Chi tiết`; bỏ qua header `Chi tiết:`, dòng trống và dòng chỉ có `[n]`.
- **`[n]` hợp lệ**: số nguyên `1 <= n <= len(evidence.chunks)`; `[0]`, `[99]` với 10 chunk, hay `[n]` ngoài bảng đều không tính.
- **Lỗi nặng**:
  - `trich_dan_ngoai_bang_chung`: `[n]` không thuộc bảng bằng chứng của lượt.
  - `trich_dan_dieu_khoan_bai_bo`: `[n]` trỏ chunk bãi bỏ nằm ngoài `allowed_repealed_chunk_ids`.
  - `cau_khong_trich_dan`: dòng không có `[n]` hợp lệ nào, **hoặc** còn một câu không chứa số nằm sau `[n]` cuối cùng của dòng, **hoặc** toàn bài không có `[n]` hợp lệ.
- **Lỗi mềm**:
  - `con_so_khong_trich_dan`: còn con số pháp lý nằm sau `[n]` cuối cùng của dòng **và thuộc một câu khác** với câu chứa `[n]` ấy (trừ dòng đơn câu mở đầu bằng `[n]`). Số nằm sau `[n]` cuối nhưng vẫn trong chính câu chứa `[n]` đó thì quy về `[n]` đó: khớp `check_text` thì không tính lỗi, lệch mới là `con_so_khong_khop` — đúng nguyên tắc "không từ chối oan câu hợp lệ" bên dưới. Lý do: `errorCiteN` trong `frontend/src/lib/answerText.ts` quy lỗi về `[n]` đầu tiên sau vị trí lỗi trong cùng dòng, rồi mới fallback về `[n]` cuối dòng, nên vị trí này vẫn tô vàng được.
  - `con_so_khong_khop`: số đã có `[n]` nhưng không xuất hiện trong `check_text` của chunk đó.
- **Không từ chối oan câu hợp lệ**: `"Căn cứ [1], mức phạt 400.000-600.000 đồng."` chỉ được coi là lỗi mềm khi con số không khớp `check_text`; bản thân việc `[n]` đứng trước con số không phải lỗi.
- **So khớp theo nhóm đơn vị**: mỗi con số được chuẩn hoá thành cặp `(giá trị, nhóm)` với nhóm `money | points | month | day | year | age | speed | alcohol | percent`; số không xác định được nhóm chỉ khớp với số cùng nhóm hoặc số không nhóm. Nhờ đó "24 tháng [1]" không được coi là có căn cứ khi chunk `[1]` chỉ có "24 giờ".
- **Nhánh metadata-only** (`documents.loaded = false` không có con trỏ cấp điều, xem ADR-0007): câu trả lời tất định với `chunks = []` được miễn kiểm trích dẫn (`check_mode = "metadata_only"`), nhưng **bắt buộc không chứa `[n]`** — assert trước khi phát SSE — để giao diện không render chip trích dẫn trỏ vào bảng rỗng.
