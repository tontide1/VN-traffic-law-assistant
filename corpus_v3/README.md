# Bộ dữ liệu pháp luật giao thông đường bộ Việt Nam — corpus v3.0

Bản phát hành đóng băng `corpus_v3` theo `docs/adr/0014-corpus-v3-qcvn41-annex-contract.md`:
giữ nguyên toàn bộ nền `corpus_v2` (50 văn bản, 32.040 provision, 4.947 quan hệ, 3.190 chunk gốc,
3 bản sửa lỗi HTML của Nghị định `168/2024/NĐ-CP`, bất biến `repealed_payload`), đồng thời bổ sung
nguồn Công báo phần 5 (`sources/51-2024-TT-BGTVT.congbao-p5.pdf`, SHA-256 `dbcbc88a366ca522ddd40b414df1adf191cfb047407275344e03a780177a1c8e`) và
đưa **QCVN 41:2024/BGTVT** (`51/2024/TT-BGTVT`) vào truy hồi.

## 1. Số liệu tổng hợp (`dataset.json`)

- **Tổng văn bản**: 50 (`38` `loaded=true`, `28` `index=true`)
- **Tổng tệp nguồn (`sources/`)**: 66 (65 tệp của `corpus_v2` + `51-2024-TT-BGTVT.congbao-p5.pdf`)
- **Tổng đoạn trích (`data/chunks.jsonl`)**: 4132
  - `3.190` đoạn trích nền `corpus_v2` (giữ nguyên thứ tự hàng `0..3189` và vector nhúng)
  - `942` đoạn trích QCVN 41:2024/BGTVT mới:
    - `473` đoạn trích phần chữ (`kind = "qcvn_text"`, loại 3 `front_matter`,
      áp `review_text` cho 15 đoạn lỗi font, bổ sung công thức `(1)` `L = V²W / 155`,
      tách nhỏ riêng `Phụ lục K` `K.1`/`K.2`). Sau khi ghép ngữ cảnh, `8` đoạn chữ
      vượt ngưỡng mềm `512` token; dài nhất `657` token
      (trần cứng `768`).
    - `119` đoạn trích bảng thông số có cấu trúc (`kind = "qcvn_table"`:
      14 bảng phần chữ + Bảng `N` + 66 bảng Phụ lục P + 16 bảng `z(mm)` Phụ lục M,
      giữ nguyên 3 mục `unit = null` và toàn bộ ghi chú mâu thuẫn nguồn)
    - `350` đoạn trích hình vẽ/biểu tượng `visual_only = true`
      (`kind = "qcvn_visual"`: Bảng `3` + Bảng `O` + 2 bản vẽ Phụ lục P + 346 mục hình biển Phụ lục M)
- **Embeddings**: `AITeamVN/Vietnamese_Embedding` (ONNX CPU, 1024 chiều float32 L2-normalized,
  `chunks.npy` shape `(4132, 1024)`).

## 2. Toàn vẹn và Rollback

- Kiểm toàn vẹn: `cd corpus_v3 && sha256sum -c MANIFEST.sha256`.
- `corpus_v2/` được giữ nguyên chỉ đọc để rollback đồng bộ
  (`CORPUS_DIR_HOST=../corpus_v2` + bản sao lưu DB `2.0` + backend tương thích `2.0`).
