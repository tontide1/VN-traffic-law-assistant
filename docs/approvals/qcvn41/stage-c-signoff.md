# Biên bản ký duyệt gói QCVN 41:2024/BGTVT (Chặng C)

> Bản lưu ngoài gói bất biến `.scratch/qcvn41-review-package/` (không chỉnh sửa bất kỳ tệp nào trong gói).

## Định danh gói và đầu vào đã đối chiếu

- **Thời điểm lập biên bản**: `2026-12-22T00:41:00+07:00`
- **Thời điểm tạo gói gốc**: `2026-12-21T16:48:31+07:00`
- **Nhánh / Commit gói gốc**: `feat/qcvn41` @ `f0b1e69` (`f0b1e693f1fa68d307a6b95f9cabab0434caa375`)
- **Commit kiểm chứng `ADR-0013` & full `pytest`**: `feat/qcvn41` @ `9db8b1b` (`9db8b1be945b859be4e4ddb7a2073c00cd209d22`)
- **Gói kiểm duyệt**: `.scratch/qcvn41-review-package/`
- **SHA-256 `MANIFEST.sha256` của gói**: `6824641d5f0180ababccc6b269e4f0df76ed58513db066ded71572328429d5d2`
- **SHA-256 `corpus_v2/MANIFEST.sha256`**: `af5044ed1c11a0e125d26995b02b7bcf7eee8020d699b557cb054c4eaf54bc39`
- **SHA-256 `p5.pdf`**: `dbcbc88a366ca522ddd40b414df1adf191cfb047407275344e03a780177a1c8e`
- **SHA-256 `tokenizer.json`**: `8bf8afbfd11306bd872018c53bfdf2e160a56f8edbcf49933324404791c148d3`
- **SHA-256 `report.json`**: `84604f11c08782e128efee1291b3f7d41e441f6d281d97f14695be03a0d884b7`
- **SHA-256 `qcvn41.jsonl`**: `6968a2c564e2921fffe31c84f987e58b04a7286069957ad9d768702695694e25`
- **SHA-256 `tables.json`**: `dcaf98c2c856bbfa1d0a21dc7ca3b6f4fcf9b95549f5a6fa2448a9528258d0fe`
- **SHA-256 `annex_p.json`**: `e9b11b1b6b64e928edbd872a4e01cf6356c909a2510676a0100670a451487c6b`
- **SHA-256 `annex_m.json`**: `e4310ac7ff57b2d8f9acd65382ddd2c5eada1ba59c1c981d6b70219728ac7e97`

## Hạng mục xác nhận

- [x] Đã duyệt toàn bộ **474** chunk `qcvn41.jsonl` (gồm **162** chunk không cờ, `front_matter=3`, `preamble=79`, `table=17`, `visual=283`, `encoding=15`).
- [x] Đã duyệt 15 chunk lỗi font (`encoding_and_formulas.json`) và 17 dòng chỉnh sửa: áp dụng `review_text` cho 15 chunk này.
- [x] Đã đối chiếu công thức `(1)` (`order 2881–2883`), `(2)` (`order 2884`) và chú thích (`order 2885`) với `.scratch/qcvn-hq/extra/p2-93.png`: phê duyệt bổ sung thủ công biểu thức `L = V²W / 155` cho công thức `(1)` khi phát hành `corpus_v3`.
- [x] Đã duyệt 17 bảng nháp cũ (`legacy_tables_summary.json`), nhất là `Bảng 2`, `Bảng 3` (`visual_only`), `N` (`CT.15` giữ nguyên nguồn), `O` (`visual_only`).
- [x] Đã duyệt Phụ lục P (`annex_p_summary.json`): 16 mục nổi bật tuyển chọn (gồm `P.9.3`, `P.13.9`, `P.15.IE.463b/c`, `P.16.IE.464a`, `P.20.IE.468`, `P.22.IE.470`, `P.23.IE.471`, `P.24.IE.472a/d`, `P.7.IE.456b`) và đủ 50 `note` (giữ nguyên số/cảnh báo nguồn, không tự suy đơn vị cho 3 mục `unit=null`).
- [x] Đã duyệt Phụ lục M (`annex_m_summary.json`): 16 bảng `z(mm)`, 346 mục hình `visual_only`, 2 ghi chú bảng, 29 ghi chú biển.
- [x] Đã duyệt bảng đếm token ONNX (`token_counts.json`): giữ nguyên 7 chunk `524–645` token; tách nhỏ riêng `K.1` (`756`) và `K.2` (`731`) khi nạp; loại 3 chunk `front_matter` khỏi chỉ mục truy hồi.
- [x] Đã chốt `ADR-0013` thay thế `ADR-0003` cho đơn vị chiều dài, số dính đơn vị, thập phân/công thức trong `citation_check.py` (`pi` vòng 8 `VERDICT: pass-with-findings` @ `9db8b1b`).
- [x] Đã chạy đầy đủ `cd backend && uv run ruff check && uv run pytest` trên PostgreSQL/`pgvector` thật (`pgvector/pgvector:0.8.7-pg17`, DB cô lập `vn-tl-qcvn41-pytest-pg`): **587 passed, 1 warning**.
- [x] Đã ban hành `ADR-0014` hợp đồng nạp `corpus_v3` / `p5.pdf` / bảng thông số có cấu trúc & `visual_only` (`Supersedes: ADR-0002`, commit `b65b1e9` + làm rõ `CORPUS_DIR_HOST` tại `dbd02a2`, `pi` `VERDICT: pass-with-findings`).

## Quyết định phát hành & rollback

- **Phiên bản corpus cũ / mới**: `corpus_v2` → `corpus_v3` (sao chép ngoại tuyến, giữ nguyên `corpus_v2/` chỉ đọc).
- **Phạm vi nạp QCVN 41 vào `corpus_v3`**:
  - Phần chữ: 471 chunk nội dung (loại 3 chunk `front_matter`), áp dụng `review_text` cho 15 chunk `encoding`, bổ sung thủ công có ký duyệt `L = V²W / 155` cho công thức `(1)` (`order 2881–2883`).
  - Bảng thông số có cấu trúc: nạp Phụ lục P (66 bảng thông số, giữ nguyên 3 mục `unit=null`), 16 bảng `z(mm)` Phụ lục M, 15 bảng phần chữ (`tables.json`), và Bảng `N` (`p4:75–76`).
  - Mục `visual_only`: gắn cờ tường minh cho `Bảng 3`, `Bảng O`, 2 bản vẽ Phụ lục P (`P.3.phan-lan-toc-do`, `P.4.IE.453c`) và 346 hình biển Phụ lục M — không suy kích thước từ văn bản.
- **Quyết định đối với 9 chunk > 512 token**: giữ nguyên 7 chunk trong khoảng `524–645` token (đều `≤ 768` hard); tách nhỏ riêng 2 chunk `Phụ lục K` (`K.1` = 756, `K.2` = 731 khi có context) trước khi nạp vào chỉ mục.
- **URL nguồn và ngày truy cập**: Công báo Chính phủ số `1359+1360` đến `1367+1368` (ngày 19-12-2024, Thông tư `51/2024/TT-BGTVT`, `p1..p4` trong `corpus_v2/sources/` và `p5.pdf` SHA-256 `dbcbc88a366c...`).
- **Phương án rollback (DB + mount đồng bộ)**: giữ nguyên thư mục `corpus_v2/` (`MANIFEST.sha256` `af5044ed1c11...`) và bản sao lưu DB trước khi nạp `corpus_v3`; nếu cần rollback, chuyển đồng bộ nguồn mount host `CORPUS_DIR_HOST=../corpus_v2` (Compose), bản sao lưu DB `dataset_version = "2.0"`, phiên bản backend đọc được `2.0`, dựng lại chỉ mục BM25/`pgvector` khớp `2.0` và khởi động lại dịch vụ.

## Ký xác nhận (3 vai trò theo runbook §6)

- Kiểm duyệt kỹ thuật: Đã duyệt và xác nhận ký (chủ dự án / tontide1)  Ngày: 22/12/2026
- Người chịu trách nhiệm nội dung pháp lý: Đã duyệt và xác nhận ký (chủ dự án / tontide1)  Ngày: 22/12/2026
- Người phê duyệt phát hành: Đã duyệt và xác nhận ký (chủ dự án / tontide1)  Ngày: 22/12/2026
