# Phân giải sửa đổi, bãi bỏ, hiệu lực tương lai và alias văn bản lúc nạp kho

Status: active
Supersedes: -
Superseded-by: -

Vì `corpus_v2/data/chunks.jsonl` trộn lẫn Sửa đổi đã hợp nhất với Sửa đổi hậu văn bản, không chứa chunk `bi_bai_bo` nhưng vẫn giữ dấu hiệu bãi bỏ trong 20 chunk, gắn `effectivity_future.toml` lên điều khoản hiệu lực thay vì điều khoản nội dung, và lập chỉ mục 8 văn bản gốc cốt lõi hoàn toàn dưới mã Văn bản hợp nhất (VBHN), bộ nạp ngoại tuyến sẽ tính trước 4 bảng tra cứu chuẩn hoá trong PostgreSQL để Bước cấu trúc pháp lý trực tuyến chạy tất định trong trần cứng 10 chunk Bằng chứng.

## Các phương án đã cân nhắc

- **Tra cứu trực tiếp lúc chạy trên `chunk.status`, `chunk.via` và `chunk.provision_id`**: Thất bại trên 53,1% cạnh `via` (287/540 trỏ tới văn bản đã hợp nhất có `index=false`), bỏ sót 33,6% đích `via` còn hiệu lực (85/253 nằm ở chunk cha hoặc chunk con), bỏ sót 5/6 quy tắc `effectivity_future.toml` khi hỏi điều khoản nội dung, và trượt các câu hỏi nêu tên văn bản gốc như `36/2024/QH15` hay `158/2024/NĐ-CP`.

## Hệ quả và ràng buộc

- **Phân biệt Sửa đổi đã hợp nhất và Sửa đổi hậu văn bản**: Mỗi cạnh `via` được phân loại theo `documents[chunk.doc_id].consolidates`. Các cạnh `Consolidated Amendment` (`287/540`) chỉ giữ làm ghi chú xuất xứ (nếu toàn bộ `via` của một chunk đều đã hợp nhất, trạng thái hiệu lực thực thi là `con_hieu_luc` và không kéo thêm chunk). Các cạnh `Active Amendment` (`253/540`, `index=true`) phân giải qua bảng ánh xạ 3 cấp tính sẵn (`provision_id` khớp chính xác → leo lên nút cha có chunk → các chunk con), tự động kéo chunk sửa đổi vào trần 10 ô (đẩy chunk hạng thấp nhất ra ngoài) kèm `ghi_chu`.
- **Phát hiện bãi bỏ & tra cứu lịch sử**: Lúc nạp kho tính `repeal_flags` / `repeal_spans` từ `provisions.status = 'bi_bai_bo'`, `relations.kind IN ('bai_bo', 'thay_the')` và dấu hiệu `"(Được bãi bỏ)"`, loại các chunk stub rỗng thân (`49/VBHN-VPQH:Điều83`, `58/VBHN-BXD:Điều68`, `Điều72`) khỏi truy hồi thường và gắn ghi chú thiếu mục cho chunk có `repealed_payload`. Khi người dùng hỏi đích danh văn bản/điều khoản đã bãi bỏ hoặc chỉ có metadata (`160/2024/NĐ-CP`, `100/2019/NĐ-CP`), đường ống truy vấn `documents`/`provisions`/`relations` và trả lời qua sự kiện `answer` (tuyệt đối không dùng `refusal` vì frontend bỏ qua `refusal.text`), nêu rõ trạng thái bãi bỏ/chỉ-có-metadata và văn bản thay thế.
- **Ánh xạ Hiệu lực tương lai**: Bộ nạp ngoại tuyến phân giải `effectivity_future.toml` qua `relations.jsonl` (`kind = 'tham_chieu'`) cùng các đích nội dung tường minh để cảnh báo gắn lên cả chunk điều khoản hiệu lực (qua ánh xạ cha) lẫn mọi chunk điều khoản nội dung bị chi phối, đánh giá động theo `today(Asia/Ho_Chi_Minh)`.
- **Phân giải alias Địa chỉ pháp lý**: Bộ nạp ngoại tuyến dựng chỉ mục alias từ `documents.{part_of, consolidates, number, title}` ánh xạ văn bản gốc và cách gọi tắt (`36/2024/QH15`, `158/2024/NĐ-CP`, `NĐ 168`) sang `doc_id` đang được index, chuẩn hoá `(doc_id, dieu, khoan, diem)` qua `#pN`, `Khoản 2a`, `Điểm đ`, `~n` và `#tail`, đồng thời ghim tối đa 4 chunk hạng cao nhất cho địa chỉ cấp Điều.
