# Vận hành pháp lý: theo dõi vbpl.vn và cập nhật `corpus_v2`

Tài liệu này mô tả quy trình vận hành nội bộ để theo dõi thay đổi văn bản pháp luật và
phát hành phiên bản corpus mới. Đây là quy trình kỹ thuật/vận hành, **không** phải văn bản
cam kết pháp lý hay ý kiến luật sư; mọi thay đổi nội dung pháp lý phải được người chịu
trách nhiệm nội dung phê duyệt trước khi phát hành.

## 1. Tuyên bố miễn trừ trên giao diện (đã đối chiếu)

| Vị trí | Nội dung | Đối chiếu với luồng thật |
|---|---|---|
| `frontend/src/App.tsx:232-233` | “Chatbot là một AI và có thể mắc sai sót.” / “Thông tin chỉ mang tính tham khảo, không thay thế tư vấn pháp lý.” | Hiển thị ở trạng thái chưa có lượt hỏi (màn hình Home). Đúng với việc câu trả lời do LLM sinh và có thể có lỗi/thiếu căn cứ. |
| `frontend/src/components/Composer.tsx:48` | “Thông tin chỉ mang tính tham khảo, không thay thế tư vấn pháp lý.” | Hiển thị dưới ô hỏi trong hội thoại (`App.tsx:223` dùng `note` mặc định bật); màn hình Home tắt `note` (`App.tsx:230`) để dùng `home-note`. Không che luồng SSE/trả lời. |
| `frontend/src/components/GuideModal.tsx:41` | “Thông tin chỉ mang tính tham khảo … không thay thế tư vấn pháp lý … Câu hỏi của bạn được lưu để cải thiện chất lượng trả lời; với tài khoản, câu hỏi gắn với email của bạn.” | Khớp hành vi backend: khách có `traces.question` + `client_ip_hash` để hạn mức/phản hồi; tài khoản có `traces.account_id`/hội thoại gắn tài khoản (email hiển thị ở quản trị); lịch sử khách chỉ ở `localStorage`, không đồng bộ sang tài khoản (`App.tsx:51,130`). Lời miễn trừ không hứa xoá câu hỏi khi xoá tài khoản; tính năng xoá kèm `purge_questions` ghi rõ câu hỏi thô bị xoá. |

Kết luận rà soát P9-04: ba lời miễn trừ hiện tại đúng với luồng thật ở mức hợp đồng hiện
tại; **không cần sửa mã frontend** trong P9. Khi thay đổi luồng lưu dữ liệu/hạn mức, phải rà
soát lại ba vị trí trên trước khi phát hành.

## 2. Vai trò và trách nhiệm

- **Chủ sở hữu nội dung pháp lý (người chịu trách nhiệm nội dung):** xác nhận văn bản nguồn,
  tình trạng hiệu lực/sửa đổi/bãi bỏ, ngày hiệu lực và phê duyệt nội dung corpus mới. Không
  phải AI agent tự quyết.
- **Kỹ sư vận hành:** chuẩn bị thư mục corpus mới, chạy kiểm toàn vẹn/manifest, triển khai
  theo `deploy/README.md`, sao lưu và thực hiện rollback khi được duyệt.
- **Kiểm duyệt kỹ thuật:** rà soát thay đổi `corpus_v2`, chạy kiểm chứng backend/frontend/smoke,
  xác nhận không làm sai lệch hợp đồng HTTP/SSE.
- **Người phê duyệt phát hành (chủ dự án):** phê duyệt cuối cùng và chịu trách nhiệm công bố
  phiên bản. Không có phê duyệt bằng văn bản thì không nạp corpus mới lên môi trường phục vụ.
- **Người xử lý sự cố:** nhận báo lỗi người dùng (`citation_reports`/`feedback`), đánh giá mức
  độ, kích hoạt quy trình khẩn cấp và quyết định rollback cùng người phê duyệt phát hành.

## 3. Nguồn chính thức và lịch theo dõi đề xuất

- **Nguồn tra cứu:** cổng thông tin văn bản pháp luật `vbpl.vn` (bản hợp nhất và bản gốc),
  cùng công báo/trang cơ quan ban hành khi cần đối chiếu. Luôn ghi lại URL, ngày truy cập,
  số hiệu, ngày ban hành, ngày hiệu lực; không dựa vào bản tóm tắt không nguồn.
- **Lịch theo dõi đề xuất** (điều chỉnh theo nguồn lực, nhưng phải có người làm và ghi biên bản):
  - **Hằng tuần:** kiểm tra văn bản đang được chỉ mục (ưu tiên các văn bản về xử phạt giao
    thông đường bộ, giấy phép lái xe, đăng ký xe, đào tạo/sát hạch, vận tải) trên vbpl.vn để
    phát hiện văn bản sửa đổi/thay thế/bãi bỏ hoặc văn bản mới.
  - **Hằng tháng:** rà soát toàn bộ danh mục văn bản trong `corpus_v2/dataset.json` và các
    nguồn trong `provenance/sources.md`; đối chiếu `effectivity_future.toml` (hiệu lực tương lai).
  - **Hằng quý:** rà soát khoảng trống độ phủ (phụ lục/QCVN, backlog chưa chunk) và các văn
    bản gốc chỉ có metadata (`loaded=false`) để xếp ưu tiên. Không tự viết crawler hoặc tự
    thêm văn bản chưa qua phê duyệt.
  - **Sau mốc đóng băng `06/10/2026`:** rà soát định kỳ hiệu lực các văn bản nguồn (mục backlog
    trong `ROADMAP.md`) tối thiểu mỗi quý hoặc khi có văn bản mới.

### 3.1. Tạo sổ theo kỳ

Từ `backend/`, chạy `uv run python -m traffic_law_chatbot.corpus.offline review ../.scratch/legal-review`.
Công cụ kiểm tra corpus trước khi tạo hai sổ CSV cho ngày hiện tại ở `Asia/Ho_Chi_Minh`:

- `weekly-YYYY-MM-DD.csv`: lấy ngày thứ Hai làm tên kỳ, hạn Chủ nhật, 28 văn bản `index=true`.
- `monthly-YYYY-MM.csv`: hạn cuối tháng, đủ 50 văn bản, kể cả bản chỉ có metadata. Đối chiếu thêm
  `provenance/sources.md` và `provenance/effectivity_future.toml`; cuối quý rà thêm khoảng trống độ phủ.

Chạy lại không ghi đè sổ đã có. Dùng `--date 2026-10-07` để tạo kỳ cũ, không dùng ngày kỳ
thay cho ngày truy cập nguồn. Khi vận hành, lưu ở thư mục bền vững có phân quyền và sao lưu,
không dùng `.scratch/` làm kho biên bản chính thức. Ví dụ cron chạy hằng ngày để không bỏ lỡ
đầu tuần hoặc đầu tháng (thay đường dẫn, bảo đảm `uv` có trong PATH; chưa cài tự động):

```cron
0 8 * * * cd /path/to/repo/backend && uv run python -m traffic_law_chatbot.corpus.offline review /path/to/registers
```

`issued`, `effective`, `snapshot_status` là dữ liệu tại mốc `frozen_on`, **không phải kết quả tra cứu**.
Người phụ trách điền `reviewer`, `source_url`, `checked_on`, `observed_status`, bằng chứng `evidence`,
văn bản liên quan, ngày thay đổi và hướng xử lý. Nếu chưa xác minh được, ghi rõ và để trống phê duyệt.
Người duyệt ghi `approved_by`, `approved_on` sau đối chiếu. Lọc các dòng quá `due` chưa duyệt để
đôn đốc; xử lý dấu hiệu khẩn theo mục 4. Không có crawler, gửi thông báo hay cập nhật kho tự động.

### 3.2. Kiểm duyệt bản cắt QCVN 41

Từ `backend/`, chạy `uv run python -m traffic_law_chatbot.corpus.offline qcvn ../.scratch/qcvn41-review`
với thư mục đầu ra mới. Đọc `report.json` trước khi duyệt `qcvn41.jsonl`. Không nạp bản nháp vào
chỉ mục v1. Các ranh giới Công báo và bảng chỉ áp dụng cho manifest đã ghim.

- Đối chiếu `doc_id`, `start`–`end` (`order` gồm cả hai đầu) với `data/provisions.jsonl` và
  `source_pdf` trong kho. `text` giữ nguyên dòng nguồn, nối bằng xuống dòng, tối đa 1.600 ký tự.
  Bỏ ba dòng “Xem tiếp Công báo” trong 3.421 dòng `annex`; giữ 878 dòng `preamble` tiếp trang.
- Đọc các đoạn cùng `item_start` theo thứ tự để xem trọn mục, kể cả ngoại lệ. `section`, `heading`,
  `sign_codes` và `marking_codes` là ngữ cảnh suy ra cho **cả mục**, không phải trích dẫn đã duyệt.
  Ví dụ B.7, B.7a và B.7b độc lập, nhưng D.1a dùng chung cho R.301a–h. Giữ cả cách viết `9.5.e`.
- `review_flags` có thể trùng nhau: `front_matter` (bìa, mục lục), `preamble` (tiếp trang),
  `table` (mất cấu trúc cột), `visual` (tham chiếu hình hoặc dãy số), `encoding` (lỗi font, có thể
  ảnh hưởng dấu so sánh). `figure_refs` không chứa ảnh. Không suy ra thông số từ dãy số rời hoặc
  tự sửa ký tự. Không có cờ cũng không có nghĩa là đã được phê duyệt.

**Đối chiếu bản `af5044ed1c11`** bằng `pdftotext -layout` trên từng phần, bỏ dòng đầu trang
chứa `CÔNG BÁO/Số` và khoảng trắng khi so khớp. Tìm thấy đủ 376 tiêu đề không rỗng; 7 dòng
không khớp liên tục trong lớp chữ PDF (`334`, `2964–2965`, `3165`, `3228`, `3239`, `3300`)
đều thuộc bảng hoặc hình. Kiểm tra ảnh trang PDF xác nhận Bảng 3 (phần 1, trang 18) có nhãn
ở nhiều cột; Hình G.41 (phần 3, trang 9) có chú thích bị lỗi font khi trích; G.73–74 (phần 3,
trang 27–28) có số đo gắn với từng mũi tên. Không thể dùng thứ tự dòng làm thứ tự cột hoặc
suy ra kích thước. Đây là kiểm tra kỹ thuật, không chứng nhận nội dung.

#### Bản đọc và bảng đối chiếu

Cả chunk lẫn bảng đều có `review_status=pending`. Công cụ không cập nhật chỉ mục, không tạo
bản đã phê duyệt. Khi duyệt, dùng `order` và trang PDF (đếm từ 1, khác số in trên Công báo):

- **Font:** 15 chunk có thêm `review_text` và `corrections`. Đối chiếu 6 dòng thay ký tự
  (`>`, `≤`, `≥`, `Ø`) và 11 dòng bỏ nhãn hình lỗi trùng với chữ đúng bên cạnh
  (`replacement=null`). Cờ `encoding` vẫn mô tả nguyên văn. Không dùng bản đọc để suy ra
  công thức (1) tại dòng 2881–2883: tử và mẫu bị tách, phải xem phần 2 trang 93.
- **Bảng:** tra `table_ids` trong `tables.json`, không đọc dãy số rời như hàng/cột.
  15 nhóm bảng trong phần chữ liên quan 17 chunk, cộng hai bảng nháp N và O từ ảnh.
  Mỗi hàng theo thứ tự `columns`; đọc cả `note` nếu có. Bảng 2 có ô cuối “1” dính với
  ghi chú tại dòng 297; `(**)` không phải hệ số. Bảng 3 chỉ ghi vị trí và nhãn biểu tượng.
  Với `visual_only`, luôn xem trang gốc. Bảng O tổng hợp 12 mẫu, không thay bản vẽ.
  Không tự đồng nhất các chỗ khác nhau trong nguồn, ví dụ IE.472 ở Bảng 5 và mục 46.8,
  hoặc “Chơn Thành” và “Nhơn Thành” trong cùng hàng CT.15 của N.

#### Tra cứu phụ lục dạng ảnh

`missing_annex_text` chỉ phần thiếu **trong provisions**. `annex_sections` định vị 190 trang
theo mục; nhãn tra cứu không phải nguyên văn. Hai khoảng ghi cùng mã là các phần tiếp nối.

| Phụ lục | Phần và trang PDF | Mức đã khôi phục |
|---|---|---|
| M | 3: 44–94; 4: 1–74 | 16 bảng `z(mm)` và 346 mục hình `visual_only` trong `annex_m.json`; M.2 tiếp ở W.247 phần 4 |
| N | 4: 75–76 | Bảng nháp CT.01–CT.22, có ghi chú |
| O | 4: 77–80 | Mẫu cao tốc, quốc lộ, đường tỉnh, đường huyện; cần xem hình |
| P | 4: 81–94; 5: 1–45 | 68 mục trong `annex_p.json` (66 bảng thông số + 2 bản vẽ `visual_only`; 185 hàng gồm 3 hàng tóm tắt bản vẽ), P.7 nối từ phần 4 sang phần 5 |

Phần 5 **ngoài** `corpus_v2`. Trên [trang Công báo phần 5 của Thông tư 51/2024/TT-BGTVT](https://congbao.chinhphu.vn/van-ban/thong-tu-so-51-2024-tt-bgtvt-43387/53161.htm),
chọn PDF số **1367 + 1368** ngày 19/12/2024 (tệp 45 trang, đối chiếu ngày 21/12/2026).
Lưu riêng và chạy từ `backend/`:

```bash
uv run python -m traffic_law_chatbot.corpus.offline qcvn ../.scratch/qcvn41-source-review \
  --part5 ../.scratch/qcvn-sources/p5.pdf
```

`--part5` chỉ kiểm SHA-256 với bản đã xem, không tải mạng hay nhập PDF. Sai băm thì dừng;
nếu bỏ qua, `part5.verified=false` và `source_pdf=null` ở các mục phần 5. Băm khớp không
chứng nhận nội dung. P đã có bảng nháp `pending` (`annex_p_tables=68` trong `report.json` đếm cả
2 bản vẽ `visual_only`; cần người duyệt kiểm tra các sai lệch đã đánh dấu như `P.9.3`,
`P.13.9`, `P.15.IE.463b`, `P.15.IE.463c`, `P.16.IE.464a`, `P.24.IE.472d`); M có 16 bảng
`z(mm)` và 346 mục hình `visual_only` trong `annex_m.json` (giữ các điểm cần duyệt như
`M.1.DP.127c`, `M.2.W.201c-phai`, `M.2.W.229`, `M.3.R.404e`, `M.3.R.404f`, `M.4.419b`,
`M.4.z.i440`, `M.5.SH.3a`–`c`; không đo pixel hay suy kích thước từ bản vẽ lưới). Công thức (1) dòng `2881–2883`
đối chiếu ảnh phần 2 trang 93 là $L = V^2 W / 155$ khi $V \le 60$ km/h (và công thức (2)
$L = 0.625 V \cdot W$ khi $V > 60$ km/h).

#### Đối chiếu số bảng với số đoạn trích đã phát hành

Trong [corpus 3.0 đã duyệt](../approvals/qcvn41/stage-d-signoff.md), đếm bảng theo
`provision_id` và đoạn trích theo `chunk_id` trong `data/chunks.jsonl`:

- Trong 15 bảng phần chữ, Bảng 3 chỉ ghi nhãn biểu tượng. Còn **97 bảng cấu trúc**:
  14 bảng phần chữ + Bảng N + 66 bảng P + 16 bảng M.
- Khi vượt ngưỡng mềm 512 token, bảng được tách theo hàng, giữ nguyên `provision_id`.
  Có 89 bảng nguyên, 4 bảng tách đôi, 2 bảng tách 5 và 2 bảng tách 6. Tổng cộng
  **119 đoạn** `qcvn_table` (89 + 4 × 2 + 2 × 5 + 2 × 6), tăng 22 đoạn, không thêm bảng.
- Bảng 3, Bảng O, 2 bản vẽ P và 346 hình biển M thuộc **350 mục** `qcvn_visual`,
  không cộng vào số bảng cấu trúc. Cờ `visual_only` nằm trong gói dữ liệu; xem trang
  Công báo gốc, không suy kích thước từ nhãn.

Với MCP, dùng `search_traffic_law` cho nội dung quy chuẩn (kể cả các Điều).
`QCVN41:48` là mã đoạn, **không** phải Điều 48. Dùng lời dẫn `loi_dan` để nhận diện
mục. `lookup_legal_address` chỉ tra Điều 1 và Điều 2 của **Thông tư ban hành**
51/2024/TT-BGTVT, không có bí danh QCVN 41 cho Thông tư. Nếu mảng `ghi_chu`
chứa phần tử đúng bằng `visual_only`, chỉ dùng nhãn, tiêu đề và tham chiếu trang;
tìm bảng hoặc đoạn chữ riêng để xác nhận số đo. Không dùng số trong ghi chú hình
(ví dụ “300 m” ở I.448) làm kích thước. Chat dùng cờ nội bộ từ `chunks.kind`,
không thêm trường HTTP/SSE.

#### Đo token trước khi chấp nhận bản cắt

Trần ký tự không thay cho trần token. Từ `embedding-service/`, dùng `tokenizer.json` ONNX đã ghim,
không cần khởi động model hay gọi mạng. Đo cả `text` nguyên văn và phương án thêm ngữ cảnh cho
đoạn tiếp nối. Xem lại các mục vượt trần mềm 512, dừng nếu vượt 768 (`corpus_v2/SCHEMA.md` §4).

```bash
uv run python - /path/to/onnx/tokenizer.json ../.scratch/qcvn41-review/qcvn41.jsonl <<'PY'
import json, sys
from pathlib import Path
from embedding_service.encoder import build_tokenizer
from embedding_service.model_store import PINNED_SHA256, sha256_file

path = Path(sys.argv[1])
if sha256_file(path) != PINNED_SHA256['tokenizer.json']:
    raise SystemExit('Sai tokenizer')
tokenizer = build_tokenizer(path)
for context in (False, True):
    counts = {}
    with Path(sys.argv[2]).open(encoding='utf-8') as file:
        for row in map(json.loads, file):
            header = [row['standard'], row['section']]
            if row['start'] != row['item_start']:
                header.append(row['heading'])
            text = row.get('review_text', row['text'])  # Dùng row['text'] để đo nguyên văn.
            if context:
                text = '\n'.join([*header, text])
            counts[row['start']] = len(tokenizer.encode_batch([text])[0].ids)
    print('context:', context, 'chunks:', len(counts), 'max:', max(counts.values()),
          'over 512:', [k for k, v in counts.items() if v > 512])
    if max(counts.values()) > 768:
        raise SystemExit('Vượt trần token')
PY
```

## 4. Sự kiện kích hoạt khẩn

Kích hoạt kiểm tra và xử lý ngay trong ngày làm việc (hoặc ngay lập tức nếu đang có sự cố
phát hành) khi có một trong các dấu hiệu:

1. vbpl.vn/công báo có văn bản sửa đổi, thay thế hoặc bãi bỏ một phần/toàn phần văn bản đang
   được trích dẫn, hoặc văn bản mới về trật tự an toàn giao thông đường bộ có hiệu lực.
2. Thay đổi mức phạt, hình thức xử lý, số điểm trừ giấy phép lái xe, thẩm quyền/thủ tục.
3. Người dùng báo `het_hieu_luc`, `sai_so_hieu`, `sai_dieu_khoan`, `noi_dung_lech` hoặc khiếu
   nại về câu trả lời; hoặc phát hiện câu trả lời trích dẫn văn bản đã bị bãi bỏ/sửa đổi.
4. Văn bản trong `provenance/effectivity_future.toml` đến ngày hiệu lực; hoặc phát hiện sai
   lệch giữa `documents.status`, `provisions.status`, `chunks.status` và nguồn.
5. Hết hạn/hỏng nguồn dữ liệu CI (release asset corpus) khiến không thể tái lập kiểm chứng.

Người nhận tín hiệu ghi nhận vào kênh xử lý nội bộ (kèm URL/ngày/trace_id/người báo), đánh
dấu mức độ ảnh hưởng: câu trả lời sai về hiệu lực/mức phạt = khẩn; thiếu văn bản chưa tới hạn
= theo lịch. Trong lúc chờ sửa, xem xét tạm dừng công bố hoặc cảnh báo người dùng nếu có rủi ro
pháp lý đáng kể; quyết định này thuộc người phê duyệt phát hành.

## 5. Ghi nguồn, ngày hiệu lực và đối chiếu sửa đổi/bãi bỏ

Trước khi tạo corpus mới, người chịu trách nhiệm nội dung lập bản đối chiếu cho từng văn bản
bị ảnh hưởng (dùng làm biên bản phê duyệt):

- **Nhận diện:** `doc_id`, `so_hieu`, tên văn bản, loại văn bản, cơ quan ban hành.
- **Nguồn:** URL vbpl.vn (bản gốc và bản hợp nhất nếu có), ngày truy cập, tệp nguồn lưu trong
  `corpus_v2/sources/` (PDF/HTML) và dòng tương ứng trong `provenance/sources.md`.
- **Hiệu lực:** ngày ban hành, ngày hiệu lực (ghi rõ ngày/tháng/năm; múi giờ `Asia/Ho_Chi_Minh`
  khi so sánh), trạng thái theo đúng mã của corpus (`in-force`, `in-force-amended`, `repealed`,
  `superseded`) và mã `hieu_luc` của chunk (`con_hieu_luc`, `bi_sua_doi`, `bi_bai_bo`). Không
  trộn hai bộ mã (xem `CONTEXT.md` §2-§3).
- **Sửa đổi/bãi bỏ:** đối chiếu điều/khoản/điểm bị sửa, văn bản sửa đổi, cạnh `via`, phạm vi
  bãi bỏ (`repeal_spans`: stub/phrase/provision) và `amendment_links` (consolidated/active)
  theo [ADR-0007](../adr/0007-legal-structure-and-effectivity-resolution.md). Nếu nguồn chưa
  đủ rõ, **không đoán**: ghi chú điều kiện còn thiếu và chặn phát hành cho đến khi có xác nhận.
- **Hiệu lực tương lai:** ghi vào `provenance/effectivity_future.toml` nếu văn bản đã ban hành
  nhưng chưa có hiệu lực; đánh dấu để lịch theo dõi kiểm tra lại đúng ngày.
- **Thay đổi metadata-only:** giữ đúng `documents.loaded` và `status_note`; văn bản không có
  điều khoản trong kho vẫn phải trả cảnh báo hiệu lực như hiện tại.

Mọi thay đổi phải cập nhật đồng bộ `documents`, `provisions`, `chunks`, `relations`, `data/`,
`embeddings/` và `provenance/` theo quy trình ngoại tuyến hiện có; **không sửa tay cơ sở dữ liệu
đang chạy** và không viết crawler tự động trong v1.

## 6. Phê duyệt trước khi tạo phiên bản corpus

Bản đối chiếu ở mục 5 phải được tối thiểu hai vai trò xác nhận: người chịu trách nhiệm nội
dung pháp lý ký duyệt nội dung, kiểm duyệt kỹ thuật xác nhận kiểm chứng; người phê duyệt phát
hành ghi quyết định công bố. Biên bản ghi:
phạm vi thay đổi, URL/ngày nguồn, người duyệt, ngày duyệt, phiên bản corpus cũ/mới và phương
án rollback. Không đưa ra cam kết pháp lý mới hoặc tuyên bố “đã được luật sư xác nhận” nếu
chưa có văn bản được duyệt; giữ nguyên lời miễn trừ hiện tại trên giao diện.

Lưu biên bản trong `docs/approvals/` của repo riêng tư, kho ngoài Git có phân quyền và sao lưu
hoặc hệ thống ticket nội bộ. Khi lưu trong Git, chỉ đưa vào thông tin cần thiết để xác định
người duyệt, quyết định, bằng chứng, URL và mã băm. Không commit bí mật, dữ liệu cá nhân
không cần thiết hoặc tệp corpus nặng. Giữ nguyên bản đã duyệt; ghi đính chính, bằng chứng mới
và thay đổi quyết định bằng phụ lục riêng. Kiểm tra lại quyền truy cập trước khi công khai repo.
Xem [hồ sơ QCVN 41](../approvals/qcvn41/README.md).

## 7. Tạo phiên bản corpus mới

Thực hiện trên thư mục riêng, **không sửa trực tiếp** `corpus_v2` đang phục vụ:

1. Sao chép/chỉnh sửa ngoại tuyến vào thư mục `corpus_vX/` trên host (chỉ đọc với mọi tiến
   trình phục vụ). Cập nhật `dataset.json` (chỉ tăng `version` khi backend hỗ trợ; thay đổi
   nội dung thuần giữ `version=2.0`, `sha256(MANIFEST)` sẽ đổi), `MANIFEST.sha256` và
   `provenance/`; `README.md`/`SCHEMA.md`/`dataset.json` phải khớp thực tế.
2. Kiểm toàn vẹn và số liệu: `cd corpus_vX && sha256sum -c MANIFEST.sha256` phải đủ 86/86
   (hoặc số mục mới theo manifest); đối chiếu `dataset.json` (số văn bản/provision/chunk/vector)
   và kiểm `corpus_vX/provenance/` không thiếu tệp.
3. Tạo bản sao lưu DB theo `deploy/README.md` mục “Backup và restore” trước khi nạp.
4. Nếu thay đổi được phép phát hành lên CI: cập nhật asset Release mới (tag/tên/digest) trong
   `.github/workflows/ci.yml`; không đưa đường dẫn máy cá nhân hay URL ký riêng vào workflow.
   Việc tạo/upload Release thuộc chủ dự án, không tự động trong PR.
5. Áp dụng đúng mục “Nâng `corpus_vX`” trong `deploy/README.md`: đặt `CORPUS_DIR_HOST` mới
   trong `deploy/.env`, dừng `api` trong cửa sổ bảo trì, `$DC up -d --wait` để bootstrap + api
   recreate cùng mount (không `restart api` đơn lẻ), rồi kiểm `corpus_meta` khớp manifest mới.

### 7.1. Tái lập và phân biệt hai bản dựng 3.0

`dataset.version` mô tả định dạng, **không** định danh bản đã duyệt. Chỉ phát hành
cặp phiên bản và SHA-256 của `MANIFEST.sha256` trong [biên bản Chặng D](../approvals/qcvn41/stage-d-signoff.md).

- **Đã duyệt**: bộ dựng tại commit `dfcff7e80aeef7b8636135dd006d0ecde4e024bc`,
  `built_at=2026-12-22`, manifest `4e70abffaeeb36a78a1b51f1ed39b029641adf14d318bb319391502995c6718a`.
  Để tái lập, lấy `backend/src` từ commit này bằng `git archive` vào thư mục tạm,
  đặt nó đầu `PYTHONPATH`, gọi `build_corpus_v3` với ngày trên, v2 đã ghim,
  PDF phần 5 và tokenizer đã ghim. Chỉ dùng lại vector nếu cả 942 chuỗi đầu vào
  và thứ tự khớp tuyệt đối. Đối chiếu cả manifest và từng tệp.
- **Ứng viên, chưa duyệt**: bộ dựng sau đính chính với cùng đầu vào và ngày cho
  manifest `7f9e50ff0dff5ec7f6118b85f752e80d5ae9b3b3326ba7d03efc4d5b229cd2da`.
  Ngoài manifest, chỉ `README.md` (97 bảng thành 119 đoạn) và `provenance/sources.md`
  (phần 5: `53161.htm` thay cho URL phần 2 `53152.htm`) khác bản đã duyệt.
  Xem [phụ lục nguồn](../approvals/qcvn41/legal-verification.md) khi tra bản cũ.
  Không chép đè, nạp hoặc phát hành bản dựng mới dưới phê duyệt cũ.

### 7.2. Kiểm soát CI cho 3.0

CI luôn kiểm băm hồ sơ, manifest đã duyệt và các tệp v3 trong Git. Nếu chưa có
asset v3, CI thường **không chứng minh** đã chạy các test cần dữ liệu nặng.
Phải chạy mục 8 trên máy có cả hai gói và lưu kết quả theo commit trước phát hành.

Để bật cả bộ test trên CI, chủ dự án tạo archive ngoài kho từ gói đã duyệt
(GNU tar, gzip; chạy trong Bash, từ gốc repo, thư mục đầu ra mới):

```bash
set -euo pipefail
export LC_ALL=C
out=$(mktemp -d)/corpus-v3-4e70abffaeeb.tar.gz
(
  cd corpus_v3
  sha256sum -c MANIFEST.sha256
  comm -23 <(cut -c67- MANIFEST.sha256 | sort) <(git ls-files | sort) |
    tar --format=gnu --mtime=@0 --owner=0 --group=0 --numeric-owner --mode=0644 -cf - -T - |
    gzip -n -1 > "$out"
)
sha256sum "$out"
```

So sánh với `CORPUS_V3_ARCHIVE_SHA256` trong `.github/workflows/ci.yml` trước khi
đưa asset cùng tên lên Release riêng tư `corpus-v3-4e70abffaeeb`. Không tự đổi digest
khi lệch. Đặt biến kho `REQUIRE_CORPUS_V3=1` để bắt buộc trên mọi PR và push.
Chạy CI thủ công (`workflow_dispatch`) luôn bắt buộc cả hai gói: thiếu asset,
sai digest hoặc thiếu dữ liệu v3 đều phải thất bại, không được bỏ qua test.

## 8. Kiểm tra trước phát hành

- `cd corpus_vX && sha256sum -c MANIFEST.sha256` → toàn bộ mục `OK`.
- Với 3.0: đối chiếu manifest theo mục 7.1, chạy `(cd docs/approvals/qcvn41 && sha256sum -c SHA256SUMS)`
  và đặt `export REQUIRE_CORPUS_V3=1` trước khi chạy pytest. Giữ `CORPUS_DIR` trỏ v2;
  fixture v3 đọc `corpus_v3/` cạnh v2 ở gốc repo.
- `cd backend && uv run ruff check && uv run pytest` (PostgreSQL/pgvector thật, `TEST_DATABASE_URL`
  riêng; không chạy `-m live` nếu chưa có phê duyệt chi phí).
- `cd frontend && bun run test && bun run build`.
- Kiểm hợp đồng sau nạp: `corpus_meta.dataset_version` và `manifest_sha256` khớp thư mục mới;
  `docker inspect` mount `/srv/corpus_v2` trỏ đúng thư mục; `deploy/smoke-test.sh` qua nginx
  PASS (health, `%2F`, Admin, SSE); đối chiếu mẫu câu hỏi pháp lý bị ảnh hưởng qua quản trị.
- Không chạy Golden Set/ablation P7 hoặc gọi OpenRouter thật trong bước phát hành corpus nếu
  chưa có ngân sách/phê duyệt riêng; nếu thay đổi làm lệch nhãn Golden Set `legal_as_of`, ghi
  blocker và xử lý theo quy trình đánh giá riêng, không sửa ngưỡng P7 tuỳ ý.

## 9. Rollback

**Không đổi mount rồi chạy `compose up` để thử.** Khác với API từ chối khởi động
khi DB lệch gói, `bootstrap` chạy `load-corpus`: nếu phiên bản hoặc manifest khác,
nó tự `TRUNCATE` các bảng corpus và nạp gói đang mount, kể cả khi không có `--force`.
Thao tác này không khôi phục DB từ dump.

Rollback phải trả lại **đồng thời** DB và mount corpus cũ (API kiểm tra khớp cặp
`dataset_version` + `sha256(MANIFEST)` lúc khởi động):

1. `$DC stop api` (chấp nhận nginx trả 502/504 tạm thời trong cửa sổ bảo trì).
2. Restore dump trước khi nạp vào DB chính: `pg_restore --clean --if-exists` theo lệnh trong
   `deploy/README.md` mục “Backup và restore” (role/DB lấy từ biến trong container).
3. Trả `CORPUS_DIR_HOST` về thư mục corpus cũ trong `deploy/.env`.
4. `$DC up -d --wait` để bootstrap + api recreate đồng bộ; kiểm `$DC ps` (`api` healthy,
   `bootstrap` `Exited (0)`), `corpus_meta` khớp manifest cũ, mount đúng thư mục và chạy lại
   `deploy/smoke-test.sh`.
5. Ghi biên bản sự cố/rollback (thời điểm, người thực hiện, lý do, phiên bản quay lại) và mở
   lại đối chiếu nguồn ở mục 5 trước khi thử phát hành lại. Không rollback chỉ một trong hai
   phía DB hoặc mount — API sẽ từ chối khởi động.
