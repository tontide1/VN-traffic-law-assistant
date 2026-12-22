# Hợp đồng phát hành và tiêu thụ `corpus_v3` mở rộng phụ lục QCVN 41:2024/BGTVT

Status: active
Supersedes: ADR-0002
Superseded-by: -

Kế thừa nguyên tắc làn ngoại tuyến của [ADR-0002](0002-consume-prebuilt-corpus-v2.md) (tiêu thụ trực tiếp gói **Kho văn bản** dựng sẵn đã kiểm toàn vẹn `MANIFEST.sha256`, đóng dấu đồng bộ `dataset_version` giữa `pgvector` và chỉ mục từ khoá BM25, giữ nguyên 3 bản sửa lỗi HTML của Nghị định `168/2024/NĐ-CP` và bất biến `repealed_payload`), đồng thời khoá hợp đồng phát hành và tiêu thụ gói **`corpus_v3`** để đưa phụ lục **QCVN 41:2024/BGTVT** (`51/2024/TT-BGTVT`) vào truy hồi mà không sửa đổi `corpus_v2/`:

1. **Phát hành gói đóng băng `corpus_v3/`, giữ `corpus_v2/` chỉ đọc để rollback**:
   - `corpus_v2/` (`dataset_version = "2.0"`, `MANIFEST.sha256` `af5044ed1c11a0e125d26995b02b7bcf7eee8020d699b557cb054c4eaf54bc39`) tuyệt đối không bị chỉnh sửa tại chỗ.
   - `corpus_v3/` (`dataset_version = "3.0"`) được dựng ở làn ngoại tuyến từ bản chụp `corpus_v2/` cộng phần QCVN 41 đã duyệt ở Chặng C, đóng gói kèm `dataset.json`, `MANIFEST.sha256`, `provenance/` và ảnh chụp `embeddings/` tính lại bằng cùng mô hình nhúng khoá ở [ADR-0001](0001-onnx-openai-embedding-service.md) (`AITeamVN/Vietnamese_Embedding`, 1024 chiều float32 L2-normalized, `tokenizer.json` SHA-256 `8bf8afbfd11306bd872018c53bfdf2e160a56f8edbcf49933324404791c148d3`).
   - Tại thời điểm ban hành ADR này, runtime v1 (`backend/src/traffic_law_chatbot/corpus/integrity.py`) vẫn khoá `EXPECTED_DATASET_VERSION = "2.0"` và phục vụ `corpus_v2/`; chuyển sang `corpus_v3/` chỉ thực hiện ở Chặng D sau khi dựng, kiểm toàn vẹn và nghiệm thu đầy đủ gói mới.
2. **Bổ sung chính thức nguồn Công báo phần 5 (`p5.pdf`)**:
   - Công nhận `p5.pdf` (Công báo số `1367 + 1368` ngày 19-12-2024, SHA-256 `dbcbc88a366ca522ddd40b414df1adf191cfb047407275344e03a780177a1c8e`) là tệp nguồn bổ sung hợp lệ cùng `p1..p4` trong `corpus_v3/sources/` và `corpus_v3/provenance/` để phủ trọn Phụ lục P (`p5:1–45`).
3. **Hợp đồng đoạn trích phần chữ QCVN 41 (471 đoạn trích sau lọc)**:
   - Loại `3` đoạn trích `front_matter` (bìa, mục lục) khỏi chỉ mục truy hồi.
   - Áp dụng `review_text` đã duyệt cho `15` đoạn trích lỗi font (`encoding`, gồm 6 dòng sửa ký tự `>`, `≤`, `≥`, `Ø` và 11 dòng bỏ nhãn hình lỗi trùng) và bổ sung thủ công có ký duyệt biểu thức `L = V²W / 155` cho công thức `(1)` (`order 2881–2883`, đối chiếu ảnh gốc `p2:93`), vẫn giữ truy xuất nguồn gốc về văn bản in.
   - Với ngưỡng `512` token soft / `768` token hard theo `tokenizer.json` ONNX: giữ nguyên `7` đoạn trích trong khoảng `524–645` token (đều `≤ 768`); bắt buộc tách nhỏ riêng `2` đoạn trích `Phụ lục K` (`K.1` = 756, `K.2` = 731 khi có ngữ cảnh) trước khi đưa vào `corpus_v3/` để không nằm sát trần cứng `768`.
4. **Hợp đồng bảng thông số có cấu trúc và mục `visual_only`**:
   - Nạp vào `corpus_v3/` dưới dạng **Đoạn trích** có cấu trúc (kèm **Lời dẫn** và đơn vị tường minh theo nguồn) cho: **66** bảng thông số Phụ lục P (`annex_p.json`), **16** bảng `z(mm)` Phụ lục M (`annex_m.json`), **15** bảng phần chữ (`tables.json`), và **Bảng `N`** (`p4:75–76`).
   - Giữ nguyên tính trung thực nguồn đã kiểm duyệt: không tự suy hay điền đơn vị cho `3` mục `unit = null` ở Phụ lục P (`P.3.phan-lan-toc-do`, `P.4.IE.453c`, `P.24.IE.472d`), không tự sửa trị số hoặc tên địa danh mâu thuẫn trong bản in Công báo (`P.9.3`, `P.13.9`, `P.15.IE.463b/c`, `P.16.IE.464a`, `P.20.IE.468`, `P.24.IE.472a`, `Bảng N` `CT.15`, `M.4.z.i440`, 29 ghi chú biển Phụ lục M); lưu nguyên cảnh báo nguồn trong siêu dữ liệu/ghi chú để người dùng đối chiếu.
   - Đánh dấu tường minh `visual_only = true` cho **Bảng `3`**, **Bảng `O`**, **2** bản vẽ Phụ lục P (`P.3.phan-lan-toc-do`, `P.4.IE.453c`) và **346** mục hình biển Phụ lục M. Các mục `visual_only` chỉ mang nhãn, tiêu đề nhận diện và tham chiếu trang Công báo; không được suy kích thước, tọa độ hay tỷ lệ hình học từ văn bản thô.

## Các phương án đã cân nhắc

- **Giữ nguyên `ADR-0002` và ghi đè trực tiếp vào `corpus_v2/`**: Phá vỡ tính đóng băng của `corpus_v2/MANIFEST.sha256`, làm mất khả năng rollback nguyên tử và không quy định rõ hợp đồng tiêu thụ `p5.pdf`, bảng thông số có cấu trúc cùng cờ `visual_only`.
- **Chỉ nạp 471 đoạn trích phần chữ, trì hoãn bảng thông số Phụ lục P/M/N**: An toàn hơn về khối lượng dữ liệu nhưng bỏ lại phần lớn câu hỏi kỹ thuật có giá trị nhất về kích thước biển báo/mã cao tốc, trong khi Phụ lục P và M đã qua kiểm chứng ảnh gốc và phản biện độc lập (`pi` pass vòng 3 và vòng 2).
- **Chạy parser PDF/OCR động ở lúc khởi động backend thay vì đóng băng trong `corpus_v3/`**: Lặp lại rủi ro mong manh của PDF Công báo nhiều phần, tăng thời gian khởi động và làm mất tính lặp lại giữa các môi trường.
- **Sửa thân `ADR-0002`**: Vi phạm quy tắc bất biến lịch sử của `docs/agents/domain.md` (mọi thay đổi hợp đồng phải tạo ADR mới thay thế, chỉ cập nhật 2 dòng header ở ADR cũ).

## Hệ quả và ràng buộc

- **Tương thích Kiểm trích dẫn ([ADR-0013](0013-citation-check-length-units-and-formulas.md))**: Mọi đoạn trích QCVN 41 mới trong `corpus_v3/` (cả phần chữ, công thức `(1)`/`(2)` lẫn bảng thông số có cấu trúc) phải đi qua bước quét `extract_legal_numbers` / `check_citations` với `0` ngoại lệ và giữ đúng nhóm đơn vị `length_mm | length_cm | length_m` trước khi đóng gói `MANIFEST.sha256`.
- **Đồng bộ phiên bản và rollback**: Cả `pgvector` lẫn chỉ mục BM25 phải xác thực khớp tuyệt đối cùng một `dataset_version` và `MANIFEST.sha256` từ thư mục corpus được mount. Rollback về `corpus_v2/` bắt buộc thực hiện đồng bộ giữa nguồn mount host (`CORPUS_DIR_HOST=../corpus_v2` trong `deploy/docker-compose.yml`, container đọc qua `CORPUS_DIR`), bản sao lưu DB của `dataset_version = "2.0"` và phiên bản backend tương thích `2.0`.
- **Điều kiện xuất bản Chặng D**: Bộ nạp `backend/src/traffic_law_chatbot/corpus/integrity.py` cần được cập nhật hỗ trợ `corpus_v3` (cùng kiểm toàn vẹn mới và test trên PostgreSQL thật `pgvector/pgvector:0.8.7-pg17`), và biên bản ký duyệt 3 vai trò theo `docs/runbooks/legal-corpus-operations.md` §6 phải đủ chữ ký trước khi đưa `corpus_v3/` ra môi trường phục vụ.
- **Bất biến giữ nguyên**: Không thay đổi hợp đồng HTTP/SSE mà `frontend/` đang tiêu thụ; giữ nguyên bảng phân giải cấu trúc và hiệu lực pháp lý của [ADR-0007](0007-legal-structure-and-effectivity-resolution.md).
