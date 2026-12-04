# Áp dụng chính sách Kiểm trích dẫn phân tầng thay vì từ chối toàn bộ

Khi bước Kiểm trích dẫn tất định phát hiện lỗi ở bản nháp đầu tiên, đường ống cho phép sinh lại tối đa 1 lần kèm các vị trí lỗi cụ thể đưa ngược vào prompt. Nếu sau lần sinh lại vẫn còn lỗi, hệ thống phân tầng xử lý: các vi phạm nghiêm trọng — bịa chỉ số trích dẫn (`trich_dan_ngoai_bang_chung`), câu khẳng định pháp lý thiếu `[n]` (`cau_khong_trich_dan`), câu trả lời không có trích dẫn hợp lệ nào, hoặc trích điều khoản đã bãi bỏ ngoài tra cứu lịch sử tường minh — bắt buộc trả về Từ chối trả lời (`Refusal`, `reason = "khong_dat_cong"`); còn các sai lệch hoặc thiếu trích dẫn con số cục bộ còn sót (`con_so_khong_khop`, `con_so_khong_trich_dan`) được trả về dưới dạng Trả lời có cảnh báo (`answer_warning`) kèm vị trí ký tự `start`/`end` chính xác để người dùng tự đối chiếu với Bằng chứng nguyên văn.

## Các phương án đã cân nhắc

- **Từ chối toàn bộ mọi lỗi sau sinh lại (`ARCHITECTURE.md` §4.6 / Bất biến #6 bản gốc)**: Chặt chẽ tối đa, nhưng làm mất các câu trả lời đúng về mặt pháp lý chỉ vì lỗi định dạng số liệu cục bộ, đồng thời bỏ phí cơ chế `answer_warning` và highlight vị trí lỗi mà frontend đã xây dựng sẵn.

## Hệ quả và ràng buộc

- Kiểm trích dẫn tất định chỉ kiểm tra tính có căn cứ về mặt cấu trúc và con số (không kiểm suy diễn ngữ nghĩa — phần đó được đánh giá ngoại tuyến qua `Faithfulness`).
- Chuẩn hoá số học có kiểm soát loại trừ số hiệu văn bản (`168/2024/NĐ-CP`), địa chỉ cấu trúc (`Điều 6`, `Khoản 5`) và ký hiệu đầu dòng khỏi bước so khớp giá trị; đồng thời chuẩn hoá số 0 đứng đầu (`04` = `4`), dấu phân cách hàng nghìn (`4.000.000` = `4000000`), số thập phân Việt/Anh (`0,25` = `0.25`), đơn vị tiền (`triệu`, `nghìn`/`ngàn`) và khoảng mở (`từ 4 đến 6 triệu đồng`).
- Văn bản nháp phải được chuẩn hoá `\r\n` → `\n` và loại bỏ ký tự ngoài BMP trước khi tính chỉ số `start`/`end` của `CheckError`, bảo đảm offset ký tự Python khớp 100% với chỉ số UTF-16 của JavaScript trong `frontend/src/lib/answerText.ts`.
- `ARCHITECTURE.md` §4.6 và Bất biến #6 đã được cập nhật đồng bộ theo chính sách phân tầng này.
