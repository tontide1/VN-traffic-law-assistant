# Schema bộ dữ liệu (corpus v3.0)

Mọi tệp là JSONL (một đối tượng JSON một dòng, UTF-8, không BOM). Số liệu dưới đây đo trên bộ dữ
liệu đang có; nguồn chuẩn là `dataset.json`.

## 0. Định danh

| Dạng | Ví dụ | Ghi chú |
|---|---|---|
| `doc_id` | `168/2024/NĐ-CP` | số hiệu văn bản; văn bản hợp nhất kèm ngày: `49/VBHN-VPQH@2026-03-17` |
| `provision_id` | `168/2024/NĐ-CP:Điều6.Khoản5.Điểmi` | địa chỉ pháp lý trong văn bản, dựng từ cấu trúc |
| `chunk_id` | `168/2024/NĐ-CP:Điều6.Khoản5.Điểmi` hoặc `…#tail` / `…#~2` | thêm hậu tố khi provision bị tách thành nhiều chunk |

`provision_id` là duy nhất trên toàn bộ bộ dữ liệu: 11.879 id, **0 id trùng**. 20.161 node không có
`id` vì không định danh được theo cấu trúc (`annex`, `preamble`, `content`, `footnote`, đoạn không
đánh số) — chúng vẫn có `doc_id` + `order` để định vị.

Văn bản nằm trong nhiều part PDF Công báo thì `doc_id` của từng part thêm hậu tố `#pN`
(vd `58/VBHN-BXD@2026-07-02#p1`); `data/documents.jsonl` giữ một dòng cho cả văn bản và liệt kê
các part ở `sources`.

## 1. `data/documents.jsonl` — 50 dòng

| Trường | Kiểu | Ý nghĩa |
|---|---|---|
| `doc_id` | str | định danh văn bản |
| `number` | str | số hiệu (trùng `doc_id` khi văn bản không hợp nhất) |
| `type` | str | `luat` (3) · `nghi-dinh` (14) · `thong-tu` (22) · `vbhn` (11) |
| `kind` | str | nhãn người đọc: "Luật", "Nghị định", "Thông tư", "Văn bản hợp nhất" |
| `label` | str | nhãn hiển thị kèm nội dung gốc khi là VBHN, vd "Thông tư 65/2024/TT-BCA (VBHN 14/VBHN-BCA, 26/04/2025)" |
| `title` | str hoặc null | tiêu đề |
| `issued`, `effective` | date `YYYY-MM-DD` hoặc null | ngày ban hành, ngày hiệu lực |
| `status` | str | `in-force` (34) · `in-force-amended` (15) · `repealed` (1) |
| `status_note` | str | văn bản nào sửa đổi/bãi bỏ, hoặc ghi chú nguồn của VBHN |
| `index` | bool | `true` nếu văn bản vào bộ truy hồi (28 văn bản) |
| `loaded` | bool | `true` nếu đã dựng provision (38 văn bản). `false` = chỉ có metadata (bản gốc đã được thay bằng VBHN, hoặc chưa có tệp nguồn) |
| `source` | str hoặc null | tệp nguồn chính, đường dẫn tương đối với gốc bundle (`sources/…`) |
| `sources` | list[str] | các part khi một văn bản nằm trong nhiều PDF (2 văn bản: `51/2024/TT-BGTVT` 5 part, `58/VBHN-BXD` 2 part) |
| `parser` | str hoặc null | bộ parse đã dùng: `vbpl_html`, `congbao_pdf`, `signed_pdf`, `doc_html`… |
| `units` | list[str] | mã "đơn vị index" (`provenance/units.toml`) — nhóm văn bản theo chủ đề/nguồn |
| `part_of` | str hoặc null | văn bản này chỉ là thành phần của một văn bản khác đang được index (vd `35/2024/QH15` → `49/VBHN-VPQH@2026-03-17`) |
| `part_of_loaded` | bool | văn bản cha đã dựng provision chưa (tiện cho truy vấn, suy ra được) |
| `consolidates` | list[str] | các văn bản được hợp nhất vào văn bản này |
| `filter` | object hoặc null | bộ lọc theo Điều với văn bản sửa đổi nhiều văn bản (giữ đúng phần liên quan); `null` = giữ toàn văn |
| `articles_total`, `articles_kept` | int | số Điều trước/sau lọc |
| `nodes_total`, `nodes_kept` | int | số node cấu trúc trước/sau lọc |

## 2. `data/provisions.jsonl` — 32.040 dòng

Một dòng = một node trong cây cấu trúc của văn bản (không phải một câu).

| Trường | Kiểu | Ý nghĩa |
|---|---|---|
| `doc_id` | str | văn bản chứa node |
| `order` | int | thứ tự node trong văn bản (0 là preamble) |
| `id` | str hoặc null | `provision_id`; `null` cho node không định danh được (preamble, đoạn không đánh số) |
| `kind` | str | `annex` (15.573) · `item` (5.948) · `clause` (4.692) · `content` (2.447) · `preamble` (1.323) · `article` (1.239) · `footnote` (565) · `chapter` (141) · `section` (97) · `table` (15) |
| `address` | str hoặc null | nhãn cấu trúc gốc, vd "Chương I", "Điều 6", "Khoản 5", "Điểm i" |
| `parent` | str hoặc null | `provision_id` của node cha (cây Điều › Khoản › Điểm) |
| `title` | str hoặc null | tiêu đề (Điều/Chương/Mục) |
| `text` | str | toàn văn node |
| `chapter`, `chapter_title`, `section`, `section_title` | str hoặc null | ngữ cảnh cấu trúc của node |
| `annex_note` | str hoặc null | ghi chú phụ lục (khi node là phụ lục/biểu mẫu) |
| `index` | bool | node có vào bộ truy hồi không (26.439 `true`) |
| `status` | str | `con_hieu_luc` (31.181) · `bi_sua_doi` (821) · `bi_bai_bo` (38) |
| `status_via` | list[str] | các provision của văn bản sửa đổi làm thay đổi trạng thái này |
| `status_inherited_from` | str hoặc null | provision cha quyết định trạng thái (khi trạng thái kế thừa từ cấp trên) |

## 3. `data/relations.jsonl` — 4.947 dòng

Một dòng = một quan hệ có hướng, **chỉ một chiều**. Chiều ngược suy ra bằng cách đảo
`source_doc`/`source_id` ↔ `target_doc`/`target_id`.

| Trường | Kiểu | Ý nghĩa |
|---|---|---|
| `level` | str | `provision` (4.894) · `document` (53) |
| `kind` | str | mức provision: `tham_chieu` (3.835) · `thay_the` (472) · `sua_doi` (463) · `bo_sung` (66) · `bai_bo` (58); mức document: `consolidate` (25) · `amend` (24) · `repeal` (2) · `guide` (2) |
| `source_doc`, `target_doc` | str | số hiệu văn bản nguồn/đích (`target_doc` rỗng khi đích ngoài corpus và không xác định được) |
| `source_id`, `target_id` | str hoặc null | `provision_id`; `null` ở mức document, hoặc khi đích không xác minh được trong corpus (khi đó `span` giữ đoạn gốc) |
| `span` | str hoặc null | đoạn địa chỉ nguyên văn trong văn bản nguồn, vd "điểm a" |
| `start`, `end` | int hoặc null | vị trí ký tự của `span` trong text chứa nó (xem `origin`) |
| `detail` | str hoặc null | mức tác động: `toan_van` (517: cả provision) · `cum_tu` (409: một cụm từ) · `phu_luc` (83) · `ten` · `moi_vao_sau:<cụm>` · `model:a` … ; `null` với `tham_chieu` |
| `origin` | str hoặc null | `span` nằm ở đâu: `binh_thuong` (3.454) · `chi_thi` (956: câu chỉ thị "Sửa đổi…/Bãi bỏ…") · `noi_dung_sua_doi` (381) · `tieu_de` (98: tiêu đề Điều chỉ-thị) · `noi_dung` (5) |
| `resolution` | str hoặc null | cách phân giải địa chỉ đích: `cung_van_ban` (2.664) · `tuong_doi` (1.551) · `tuong_minh` (331) · `ten_thuong_goi` (210) · `khong_phan_giai` (138) |
| `note` | str | giải thích ngoại lệ (đích mới chưa tồn tại, đích ngoài corpus…) |

## 4. `data/chunks.jsonl` — 4.132 dòng

Một dòng = một đơn vị truy hồi. Ngoài §7, mỗi dòng sinh từ đúng một provision (kèm toàn bộ provision con nếu vừa trần
512 token). Chỉ sinh từ văn bản `index = true`.

| Trường | Kiểu | Ý nghĩa |
|---|---|---|
| `chunk_id` | str | định danh chunk (xem §0) |
| `provision_id` | str | provision gốc |
| `doc_id` | str | văn bản chứa chunk |
| `kind` | str | `clause` (1.851) · `item` (755) · `article` (584) · `qcvn_text` (473) · `qcvn_table` (119) · `qcvn_visual` (350) |
| `part` | str hoặc null | `null` = chunk trọn provision; `tail` = đoạn kết của provision bị tách; `split` = lá quá dài bị tách (`~n`) |
| `clause_id` | str hoặc null | Khoản chứa chunk (khi chunk là Điểm hoặc phần của Khoản) |
| `chapter`, `chapter_title`, `section`, `section_title` | str hoặc null | ngữ cảnh cấu trúc |
| `header` | str | nhãn văn bản + tiêu đề Điều + Lời dẫn của mọi provision cha |
| `body` | str | phần thân (text của chunk gốc, hoặc chỉ cây con nếu gốc là Điều/Khoản) |
| `text` | str | `header` + "\n" + `body` — đây là chữ đem đi nhúng/tìm kiếm |
| `footnotes` | list[object] | chú thích của văn bản hợp nhất (`anchor`, `text`), tách khỏi chữ |
| `n_tokens` | int | số token của `text` theo tokenizer của model nhúng (trần mềm 512, lá tối đa 768) |
| `status` | str | `con_hieu_luc` (3.714) · `bi_sua_doi` (418) — trạng thái provision gốc |
| `via` | list[str] | provision sửa đổi dẫn tới trạng thái đó |
| `repealed_payload` | list[str] | provision con bị bãi bỏ nhưng chữ vẫn nằm trong chunk (để trích dẫn đúng) |

## 5. `embeddings/`

| Tệp | Nội dung |
|---|---|
| `chunks.npy` | `numpy.ndarray` float32, shape `(4132, 1024)`, mỗi hàng là vector của chunk cùng thứ tự ở `data/chunks.jsonl` (hàng `i` ↔ dòng `i`), đã chuẩn hoá L2 nên `dot` = cosine |
| `chunks.jsonl` | 4.132 dòng cùng thứ tự: `vector_row`, `chunk_id`, `doc_id`, `provision_id`, `clause_id`, `kind`, `part`, `status` |

Model: `AITeamVN/Vietnamese_Embedding` — 1024 chiều, cosine, `max_seq_length = 2048`, encode **chữ
thô** của `chunks.text` (không tách từ, không tiền tố, `normalize_embeddings=True`).

## 6. `sources/`, `extracted/`, `provenance/`

- `sources/` — 66 tệp gốc, giữ nguyên tên và byte: 25 HTML toàn văn vbpl, 34 PDF (Công báo, văn bản
  ký số, CSDL Bộ Công an), 2 DOC + 5 GIF của 41/VBHN-BCA (biểu mẫu đính kèm). Tên tệp theo
  `<số-hiệu>.<nguồn>.<định-dạng>`.
- `extracted/` — bảng biểu trích từ PDF bằng model vision, mỗi tệp có kiểm tự động số liệu với text
  layer; chỉ những bảng `auto_check: pass` mới vào chunk (dưới dạng node `table`).
- `provenance/` — nguồn tải và bảng 50 văn bản (`sources.md`), ánh xạ đơn vị nội dung + bộ lọc
  Điều dùng khi dựng (`units.toml`), thay đổi hiệu lực trong tương lai
  (`effectivity_future.toml`), chuẩn hoá truy vấn tiếng Việt → thuật ngữ pháp lý
  (`query_normalization.toml`).


## 7. Mở rộng `corpus v3.0` — QCVN 41:2024/BGTVT (ADR-0014)

- `data/chunks.jsonl` bổ sung `942` đoạn trích của `51/2024/TT-BGTVT`
  ngay sau 3.190 đoạn trích nền `corpus_v2`:
  - `kind`: bổ sung 3 giá trị `qcvn_text`, `qcvn_table`, `qcvn_visual` (cột `chunks.kind` không giới hạn enum).
  - `visual_only` (bool, mặc định `false` ở các đoạn cũ): đặt `true` tường minh cho đúng `350` mục
    `visual_only` (Bảng `3`, Bảng `O`, 2 bản vẽ Phụ lục P và 346 hình biển Phụ lục M).
  - `n_tokens`: đo theo `tokenizer.json` ONNX ghim
    (`8bf8afbfd11306bd872018c53bfdf2e160a56f8edbcf49933324404791c148d3`), mọi đoạn trích QCVN 41 đều `≤ 768`.
- `sources/` bổ sung `sources/51-2024-TT-BGTVT.congbao-p5.pdf` (SHA-256 `dbcbc88a366ca522ddd40b414df1adf191cfb047407275344e03a780177a1c8e`).
