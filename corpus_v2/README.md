# Bộ dữ liệu pháp luật giao thông đường bộ Việt Nam — corpus v2.0

Bundle tự chứa cho một dự án trợ lý pháp luật: toàn văn nguồn, bản dựng có cấu trúc
(văn bản → provision → chunk), đồ thị quan hệ sửa đổi/bãi bỏ, và vector nhúng của chunk. Không kèm
mã nguồn, đường dẫn hay tên tệp của ứng dụng nào; số liệu chuẩn nằm ở `dataset.json`.

## 1. Phạm vi

Pháp luật Việt Nam về **trật tự, an toàn giao thông đường bộ** và **hoạt động đường bộ**:

- 3 luật (35/2024/QH15, 36/2024/QH15, 118/2025/QH15 — trong đó hai luật đầu chỉ còn là bản gốc,
  được index qua văn bản hợp nhất 49/VBHN-VPQH và 55/VBHN-VPQH);
- 14 nghị định (trong đó 168/2024/NĐ-CP về xử phạt VPHC, 336/2025/NĐ-CP về xử phạt trong hoạt động
  đường bộ, 151/2024/NĐ-CP, 158/2024/NĐ-CP, 165/2024/NĐ-CP và các nghị định sửa đổi chúng);
- 22 thông tư (Bộ Công an, Bộ Xây dựng, Bộ GTVT, Bộ Y tế) và 11 văn bản hợp nhất.

Tổng: **50 văn bản** trong `data/documents.jsonl`, **38** văn bản đã dựng provision, **28** văn bản
được đưa vào bộ truy hồi (`index = true`). Con số chính xác: `dataset.json`.

## 2. Nguồn và thời điểm

| Mục | Giá trị |
|---|---|
| Nguồn tải | vbpl.vn (ưu tiên, HTML toàn văn), congbao.chinhphu.vn, vanban.chinhphu.vn, CSDL Bộ Công an |
| Ngày tải | 06/10/2026 |
| Ngày đóng gói | xem `dataset.json` → `built_at` |
| Quy ước tên tệp | `<số-hiệu>.<nguồn>.<định-dạng>` — `vbpl.html`, `congbao.pdf`, `signed.pdf`, `vanban.pdf`, `bocongan.html/pdf/doc` |

Tên tệp không phải số hiệu chính thức: nhiều PDF Công báo/VBHN để trống ô số hiệu, số hiệu được
kiểm chứng từ trang nguồn + số trang + tiêu đề (xem `provenance/sources.md`).

## 3. Bố cục

```
corpus_v2/
├── dataset.json          # metadata + số liệu chuẩn của bộ dữ liệu
├── SCHEMA.md             # mô tả từng trường của 4 JSONL + embeddings
├── MANIFEST.sha256       # sha256 của mọi tệp (trừ chính nó)
├── sources/              # 65 tệp gốc tải về (HTML/PDF/DOC/GIF), tên gốc
├── extracted/            # bảng biểu trích tay bằng model, có kiểm số liệu (7 tệp)
├── data/
│   ├── documents.jsonl   # 50 văn bản + trạng thái hiệu lực
│   ├── provisions.jsonl  # 32.040 provision (Điều/Khoản/Điểm/Phụ lục…)
│   ├── chunks.jsonl      # 3.190 chunk dùng để truy hồi
│   └── relations.jsonl   # 4.947 quan hệ sửa đổi/bổ sung/thay thế/bãi bỏ/tham chiếu
├── embeddings/
│   ├── chunks.npy        # float32 (3190, 1024), đã chuẩn hoá (cosine)
│   └── chunks.jsonl      # hàng vector ↔ chunk_id + metadata
└── provenance/
    ├── sources.md        # nguồn tải, bảng 50 văn bản, văn bản không đưa vào, lưu ý kiểm chứng
    ├── units.toml        # ánh xạ đơn vị nội dung → văn bản + bộ lọc Điều
    ├── effectivity_future.toml  # thay đổi hiệu lực trong tương lai
    └── query_normalization.toml # chuẩn hoá truy vấn tiếng Việt → thuật ngữ pháp lý
```

## 4. Cách dùng

```python
import json, numpy as np

docs   = [json.loads(l) for l in open("corpus_v2/data/documents.jsonl", encoding="utf-8")]
provs  = [json.loads(l) for l in open("corpus_v2/data/provisions.jsonl", encoding="utf-8")]
chunks = [json.loads(l) for l in open("corpus_v2/data/chunks.jsonl", encoding="utf-8")]
rels   = [json.loads(l) for l in open("corpus_v2/data/relations.jsonl", encoding="utf-8")]
vecs   = np.load("corpus_v2/embeddings/chunks.npy")          # (3190, 1024) float32

# Đường dẫn nguồn trong documents.source là tương đối với gốc bundle:
#   "sources/168-2024-ND-CP.vbpl.html"

# chunk ↔ vector: embeddings/chunks.jsonl cùng thứ tự hàng với chunks.npy
emb = [json.loads(l) for l in open("corpus_v2/embeddings/chunks.jsonl", encoding="utf-8")]
assert [e["chunk_id"] for e in emb] == [c["chunk_id"] for c in chunks]

# Địa chỉ pháp lý dùng chung một dạng trong cả 4 tệp:
#   doc_id       "168/2024/NĐ-CP"
#   provision_id "168/2024/NĐ-CP:Điều6.Khoản5.Điểmi"
#   chunk_id     provision_id, hoặc "<provision_id>#tail" / "<provision_id>~n" khi bị tách
```

## 5. Trạng thái hiệu lực

- `documents.status`: `in-force` 34, `in-force-amended` 15, `repealed` 1 (160/2024/NĐ-CP đã bị
  94/2026/NĐ-CP bãi bỏ). `status_note` ghi văn bản nào sửa đổi.
- `provisions.status`: `con_hieu_luc` 31.181, `bi_sua_doi` 821, `bi_bai_bo` 38; `status_via` chỉ ra
  provision của văn bản sửa đổi làm thay đổi trạng thái đó.
- `relations.jsonl` là đồ thị hai chiều ở mức provision (4.894) và văn bản (53). Bundle **không**
  dựng sẵn chiều ngược: chiều ngược = đảo `source_*`/`target_*` của cùng một hàng.
- `provenance/effectivity_future.toml` ghi các thay đổi đã ban hành nhưng chưa có hiệu lực tại
  thời điểm đóng gói — cần áp theo ngày khi trả lời người dùng.

## 6. Cảnh báo trước khi dùng

1. **Bản dữ liệu là ảnh chụp 06/10/2026**, không tự cập nhật. Trước khi trả lời người dùng thật,
   đối chiếu lại văn bản còn hiệu lực trên vbpl.vn.
2. **Văn bản đã bãi bỏ vẫn nằm trong bộ**: `160/2024/NĐ-CP` (`status: repealed`, bị 94/2026/NĐ-CP
   bãi bỏ từ 01/07/2026) giữ để tra cứu lịch sử; `100/2019/NĐ-CP` (`in-force-amended`, bị
   336/2025/NĐ-CP bãi bỏ một số điều) chỉ có metadata, không có provision
   (`loaded = false`) và chỉ dùng làm đích của quan hệ. Lọc theo
   `documents.status`/`provisions.status` khi trả lời.
3. **3 PDF scan không có text layer** (`236-2026-ND-CP.vanban.pdf`, `238-2026-ND-CP.signed.pdf`,
   `94-2026-ND-CP.vanban.pdf`) — bản dựng dùng HTML vbpl tương ứng. Đừng parse lại từ PDF scan khi
   chưa OCR.
4. **Errata HTML vbpl của NĐ 168/2024**: 3 chỗ gõ sai ký hiệu điểm (Điều 16 khoản 2, Điều 40 khoản
   3) làm trùng ID provision. Bản dựng đã sửa theo ảnh trang PDF Bộ Công an; nếu parse lại từ HTML
   gốc phải áp lại errata (xem `provenance/sources.md`, mục "Lưu ý kiểm chứng").
5. **VBHN 14/18/19-BCA (26/04/2025) không có tệp VBHN**: nội dung lấy bằng toàn văn các văn bản
   thành phần (65/2024 + 13/2025; 72/2024 + 13/2025; 73/2024 + 13/2025).
6. **`provenance/units.toml` là ánh xạ dùng để dựng bộ dữ liệu**, kèm `status_note` giải thích cách
   đọc ngày ban hành/hiệu lực từ từng tệp (có văn bản phải đọc bằng ảnh trang ký vì text layer hỏng
   dòng ngày). Số liệu chuẩn của bộ dữ liệu chỉ ở `dataset.json` và trong `data/`.
7. **Chunk mang Lời dẫn của provision cha**: `header` lặp lại tiêu đề
   Điều + lời dẫn của cha, nên chữ trong `text` không trùng khít `body`; nếu bạn tự chunk lại thì
   dùng `data/provisions.jsonl` (có cây `parent`) chứ đừng cắt lại `chunks.jsonl`.
8. **Vector nhúng gắn với một model**: `AITeamVN/Vietnamese_Embedding` (1024 chiều, cosine,
   `max_seq_length = 2048`, encode chữ thô, đã chuẩn hoá). Dùng model khác thì bỏ
   `embeddings/` và nhúng lại từ `data/chunks.jsonl`.
9. **Bản quyền/trích dẫn**: văn bản pháp luật là dữ liệu công, nhưng bản dựng này là sản phẩm trích
   xuất (parse, sửa errata, gán trạng thái). Khi công bố, ghi rõ nguồn vbpl.vn/congbao và ngày tải;
   không dùng thay cho văn bản gốc có chứng thực.

## 7. Kiểm tra tính toàn vẹn

```bash
sha256sum -c MANIFEST.sha256
```
