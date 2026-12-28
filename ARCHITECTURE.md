# Kiến trúc hệ thống

Trợ lý AI tra cứu pháp luật chạy theo một đường ống truy hồi tăng cường (retrieval-augmented generation, RAG) chia thành hai làn theo vòng đời dữ liệu, nối với nhau bằng một kho chỉ mục dùng chung.

- **Làn ngoại tuyến (offline)** — chạy một lần khi dựng kho, biến văn bản pháp luật thành chỉ mục.
- **Kho chỉ mục dùng chung** — đầu ra của làn ngoại tuyến, đầu vào của làn trực tuyến.
- **Làn trực tuyến (online)** — chạy mỗi lượt hỏi, đi từ câu hỏi tới câu trả lời có trích dẫn.

Trong mỗi làn, dòng chảy đi từ trái sang phải ở hàng trên, rồi vòng ngược từ phải sang trái ở hàng dưới để trả kết quả về đầu làn trực tuyến. Ba chặng tô màu nhấn trong sơ đồ — cắt đoạn theo cây, bước cấu trúc pháp lý, kiểm trích dẫn — là phần riêng của kiến trúc này so với một pipeline RAG mặc định.

## 1. Tổng quan hai làn

| | Làn ngoại tuyến | Làn trực tuyến |
|---|---|---|
| Khi nào chạy | Một lần khi dựng chỉ mục, chạy lại khi kho luật đổi | Mỗi lượt hỏi |
| Đầu vào | Văn bản pháp luật thô | Câu hỏi người dùng và chỉ mục đã dựng |
| Đầu ra | Chỉ mục từ khoá và chỉ mục vector | Câu trả lời kèm trích dẫn, có nhật ký |
| Chi phí | Trả một lần, không vào chi phí mỗi câu | Tính theo từng lượt hỏi |

Ranh giới giữa hai làn là việc ghi và đọc chỉ mục: làn ngoại tuyến ghi, làn trực tuyến chỉ đọc. Nhờ vậy mỗi lượt hỏi không phải xử lý lại văn bản pháp luật, và độ trễ chỉ còn phụ thuộc vào truy hồi, xếp lại và sinh văn bản.

## 2. Làn ngoại tuyến

> **Triển khai hiện tại ([ADR-0014](docs/adr/0014-corpus-v3-qcvn41-annex-contract.md) kế thừa [ADR-0002](docs/adr/0002-consume-prebuilt-corpus-v2.md))**: Bản v1 hiện tiêu thụ trực tiếp các sản phẩm đóng băng đã dựng và kiểm chứng errata trong `corpus_v2/data/*.jsonl`, `corpus_v2/embeddings/*` và `corpus_v2/provenance/*.toml` (kiểm toàn vẹn `MANIFEST.sha256` và đóng dấu phiên bản dữ liệu đồng bộ giữa chỉ mục từ khoá và vector), hoãn xây lại bộ parse HTML/PDF thô từ `sources/`; hợp đồng phát hành `corpus_v3` mở rộng phụ lục QCVN 41 (`p5.pdf`, bảng thông số có cấu trúc và cờ `visual_only`) được khoá tại `ADR-0014`.

### 2.1. Chuẩn hoá và phân rã cây

Văn bản pháp luật được chuẩn hoá rồi phân rã thành cây cấu trúc: văn bản → Điều → Khoản → Điểm. Mỗi nút của cây là một dòng nút, mang nội dung, trạng thái hiệu lực, ghi chú sửa đổi và các quan hệ tham chiếu tới nút khác.

Đầu ra là **cây văn bản** — đơn vị trung gian cho chặng cắt đoạn. Mỗi nút giữ liên kết tới nút cha, nên các bước sau truy ngược được lên Điều và văn bản gốc. Văn bản thiếu bản text dùng được (chỉ có metadata) không sinh nút và không đi tiếp vào đường ống.

### 2.2. Cắt đoạn theo cây (provision-tree chunking)

Đơn vị cắt đoạn (chunking) là một dòng nút cùng toàn bộ cây con của nó, không phải một cửa sổ ký tự cố định.

- Trần kích thước theo mã thông báo (token) chia hai mức: trần mềm cho thân đoạn trích và trần cứng chặn trên; cả hai đặt trong cấu hình.
- Nút vượt trần mềm thì tách theo Khoản, rồi theo ranh giới câu; phần dư thành đoạn trích riêng.
- Nút vượt trần cứng thì báo lỗi, không cắt cụt thầm lặng.
- **Mọi đoạn trích mang lời dẫn của các nút cha** — số hiệu văn bản, ngày hiệu lực, tiêu đề Điều, lời dẫn Khoản — nên đọc một đoạn trích độc lập vẫn hiểu đúng ngữ cảnh pháp lý.

Cách cắt này giữ được đơn vị hiệu lực của quy phạm: một điều khoản và các khoản của nó không bị chia sang hai đoạn trích khác nhau khi còn nằm trong trần.

### 2.3. Lập chỉ mục song song

Cùng một tập đoạn trích được đưa vào hai nhánh dựng song song:

| Nhánh | Vai trò | Yêu cầu riêng |
|---|---|---|
| Từ khoá — BM25 | Bắt đúng số hiệu, thuật ngữ, cụm từ pháp lý | Giữ số hiệu văn bản và địa chỉ pháp lý nguyên một token; không bỏ từ dừng vì hư từ tiếng Việt đổi nghĩa câu |
| Ngữ nghĩa — nhúng (embedding) | Bắt cách diễn đạt lại của người hỏi | Vector lưu trong cơ sở dữ liệu vector, độ đo cosine, cùng model dùng cho câu hỏi lúc truy hồi |

Hai nhánh phục vụ hai kiểu truy vấn khác nhau; giữ cả hai là điều kiện để bước gộp hạng có ý nghĩa. Hai nhánh phải gắn cùng một mã phiên bản dữ liệu: lệch mã thì từ chối chạy, tránh trộn chỉ mục của hai lần dựng khác nhau.

## 3. Kho chỉ mục dùng chung

Kho chỉ mục là điểm nối duy nhất giữa hai làn, gồm chỉ mục từ khoá và cơ sở dữ liệu vector đặt cạnh nhau. Trong bản triển khai CPU-first hiện tại ([ADR-0004](docs/adr/0004-pgvector-and-langgraph-orchestration.md), [ADR-0006](docs/adr/0006-custom-stdlib-bm25-engine.md)), dữ liệu văn bản, điều khoản, quan hệ pháp lý và vector 1.024 chiều lưu tập trung trong **PostgreSQL + `pgvector`** (quét cosine chính xác cho 3.190 đoạn trích), còn chỉ mục từ khoá **BM25 thuần Python** (tách chuẩn hoá độ dài unigram/bigram kèm nhánh phụ bỏ dấu kích hoạt có điều kiện) được dựng lại trong RAM lúc khởi động từ cùng một mã phiên bản dữ liệu.

Mỗi mục trong kho giữ tối thiểu: mã đoạn trích, nội dung, lời dẫn, địa chỉ pháp lý của dòng nút, trạng thái hiệu lực, vector (hoặc khoá tương ứng trong cơ sở dữ liệu vector), mã phiên bản dữ liệu. Làn trực tuyến chỉ đọc kho; muốn đổi nội dung phải chạy lại làn ngoại tuyến.

## 4. Làn trực tuyến

Làn trực tuyến bắt đầu từ người dùng đặt câu hỏi và kết thúc bằng câu trả lời trả về chính người dùng đó.

### 4.1. Cổng vào và phân tích

Câu hỏi đi qua cổng vào trước khi chạm chỉ mục. Cổng làm hai việc:

- **Phân loại**: nhận diện câu chào, câu ngoài chủ đề và ý định chèn lệnh (prompt injection) để chặn sớm. Câu chào khớp mẫu dựng sẵn thì trả lời ngay, bỏ qua truy hồi và sinh văn bản.
- **Phân tích truy vấn**: tách câu hỏi nhiều phần thành các phần truy hồi độc lập, chuẩn hoá cách gọi, và trích các địa chỉ pháp lý tường minh (Điều, Khoản, Điểm, số hiệu văn bản) để chuyển cho bước cấu trúc.

Đầu ra là truy vấn đã chuẩn hoá kèm danh sách địa chỉ pháp lý nếu người hỏi nêu ra.

### 4.2. Truy hồi lai và gộp hạng (RRF)

Hai nhánh chỉ mục được truy hồi **song song** cho cùng một truy vấn: từ khoá lấy theo thuật ngữ, nhúng lấy theo ngữ nghĩa. Hai danh sách hạng được gộp bằng phép gộp thứ hạng nghịch đảo (reciprocal rank fusion, RRF), hai nhánh cân bằng, không nhánh nào áp đảo.

Đầu ra là một nhóm ứng viên rộng hơn nhu cầu cuối cùng, để bước xếp lại có dư địa chọn. Kích thước nhóm đặt trong cấu hình.

### 4.3. Xếp lại (rerank)

Nhóm ứng viên được xếp lại bằng một model xếp hạng: chấm mức liên quan của từng ứng viên với câu hỏi, rồi cắt xuống đúng số đoạn trích bằng chứng mà bộ sinh được phép dùng.

Xếp lại quyết định thứ tự bằng chứng đưa vào prompt, nên cũng quyết định chất lượng trích dẫn ở bước kiểm trích dẫn. Model xếp hạng nên là model chấm quyết định, không sinh văn bản, để độ trễ và chi phí tách khỏi bộ sinh.

### 4.4. Bước cấu trúc pháp lý

Bước này dùng cấu trúc và đồ thị quan hệ của kho luật thay vì độ tương đồng văn bản ([ADR-0007](docs/adr/0007-legal-structure-and-effectivity-resolution.md)):

- **Tra địa chỉ (kèm bảng alias VBHN)**: chuẩn hoá số hiệu văn bản gốc sang văn bản hợp nhất đang index (`part_of` / `consolidates`), chuẩn hoá hậu tố `#pN`/`~n`/`#tail`, và ghim các dòng nút khớp địa chỉ lên đầu (tối đa 4 đoạn trích cho địa chỉ cấp Điều).
- **Tra hiệu lực & theo vết sửa đổi**: phân biệt *sửa đổi đã hợp nhất* (`consolidates`, chỉ giữ ghi chú provenance) với *sửa đổi hậu văn bản* (`via` trỏ tới văn bản `index=true`, tự động kéo đoạn trích sửa đổi qua ánh xạ 3 cấp exact/ancestor/descendant); chặn điều khoản/đoạn bị bãi bỏ (kể cả dấu hiệu `"(Được bãi bỏ)"` và đoạn rỗng thân) trừ trường hợp tra cứu lịch sử đích danh; gắn ghi chú mốc hiệu lực tương lai (`effectivity_future.toml`) lên cả điều khoản hiệu lực lẫn điều khoản nội dung bị chi phối theo ngày hiện tại (`Asia/Ho_Chi_Minh`).

Các phép tra này dùng chung một quỹ ô lấy từ số bằng chứng cuối cùng (trần cứng 10 đoạn trích), không cộng dồn. Nhờ vậy câu hỏi có địa chỉ rõ ràng không bị rơi vào trường hợp điều khoản đúng bị xếp hạng thấp do diễn đạt khác với văn bản luật.

### 4.5. Sinh câu trả lời

Bộ sinh nhận đúng số đoạn trích bằng chứng đã chốt, kèm rubric hướng dẫn trả lời, và sinh câu trả lời có đánh số trích dẫn `[n]` ứng với từng đoạn trích. Số đoạn trích là giới hạn cứng, không phải mục tiêu mềm: đó là toàn bộ ngữ cảnh mà bộ sinh được phép dùng.

### 4.6. Kiểm trích dẫn

Câu trả lời nháp được đối chiếu **tất định** (deterministic) với chỉ mục, không dùng một mô hình thứ hai để phán đoán ([ADR-0013](docs/adr/0013-citation-check-length-units-and-formulas.md), kế thừa [ADR-0003](docs/adr/0003-tiered-citation-check-policy.md)):

- Mỗi câu khẳng định pháp lý phải có chỉ số trích dẫn `[n]` hợp lệ, trỏ đúng đoạn trích có trong ngữ cảnh (không bịa chỉ số, không trích điều khoản đã bãi bỏ ngoài tra cứu lịch sử).
- Số tiền và con số pháp lý phải khớp điều khoản được trích (có chuẩn hoá số học có kiểm soát như số 0 đứng đầu, dấu phân cách nghìn/thập phân và đơn vị tiền tệ tường minh).
- Trích dẫn không được sửa, không được bịa thêm.

Nếu sai ở lần đầu, hệ thống sinh lại đúng một lần kèm vị trí lỗi cụ thể. Nếu sau lần sinh lại vẫn còn lỗi, áp dụng **chính sách phân tầng**: lỗi nghiêm trọng (bịa chỉ số trích dẫn, câu khẳng định không có căn cứ, hoặc trích điều khoản đã bãi bỏ) → **bắt buộc từ chối trả lời (`refusal`)**; còn lỗi lệch/thiếu trích dẫn con số cục bộ → trả lời kèm **cảnh báo (`answer_warning`)** và đánh dấu đúng vị trí ký tự `start`/`end` để người đọc đối chiếu trực tiếp với nguyên văn đoạn trích.

### 4.7. Trả lời và ghi nhật ký

Câu trả lời trả về kèm nguyên văn đoạn trích đã dùng để người đọc đối chiếu với văn bản luật. Mỗi lượt hỏi ghi nhật ký (trace) gồm các chặng đã đi qua, đoạn trích đã chọn và chi phí, phục vụ truy vết khi cần giải thích vì sao hệ thống trả lời như vậy.

## 5. Hợp đồng dữ liệu giữa các chặng

| Sản phẩm | Sinh ra ở | Được dùng ở | Bắt buộc chứa |
|---|---|---|---|
| Cây văn bản | Chuẩn hoá và phân rã | Cắt đoạn | Nội dung nút, nút cha, trạng thái hiệu lực, quan hệ tham chiếu |
| Đoạn trích | Cắt đoạn | Lập chỉ mục | Nội dung, lời dẫn, địa chỉ pháp lý, mã phiên bản dữ liệu |
| Chỉ mục | Lập chỉ mục | Truy hồi | Posting từ khoá, vector, metadata của đoạn trích |
| Danh sách ứng viên | Truy hồi và xếp lại | Bước cấu trúc, sinh câu trả lời | Mã đoạn trích, điểm số, thứ hạng |
| Câu trả lời nháp | Sinh câu trả lời | Kiểm trích dẫn | Văn bản trả lời, chỉ số trích dẫn từng câu |
| Bản ghi lượt hỏi | Trả lời và ghi nhật ký | Giám sát, chi phí | Truy vấn, bằng chứng, kết luận kiểm trích dẫn, chi phí |

## 6. Tham số cấu hình

Các tham số dưới đây là điểm chỉnh chất lượng và chi phí; giá trị cụ thể do từng bản triển khai chọn, không cố định trong kiến trúc. Bản triển khai hiện tại đặt giá trị trong `backend/config/pipeline.toml`; các trần gắn với hợp đồng là hằng số trong code ([ADR-0009](docs/adr/0009-backend-v1-foundations.md)).

| Tham số | Ảnh hưởng |
|---|---|
| Trần kích thước đoạn trích (mềm và cứng) | Độ chi tiết của bằng chứng; quá nhỏ thì mất ngữ cảnh, quá lớn thì loãng truy hồi |
| Tham số BM25 (k1, b) | Mức bão hoà tần suất và mức chuẩn hoá theo độ dài văn bản |
| Số chiều vector và model nhúng | Chất lượng truy hồi ngữ nghĩa và chi phí lưu trữ |
| Hệ số RRF | Mức làm phẳng thứ hạng khi gộp hai nhánh |
| Kích thước nhóm ứng viên sau gộp hạng | Dư địa cho bước xếp lại, đổi lấy độ trễ |
| Số đoạn trích bằng chứng cuối cùng | Trần ngữ cảnh của bộ sinh, cũng là trần quỹ ô cấu trúc |
| Ngưỡng phân loại ở cổng vào | Mức chặn câu ngoài chủ đề và chèn lệnh, đánh đổi với tỉ lệ từ chối nhầm |
| Số lần sinh lại khi trích dẫn sai | Độ kiên nhẫn trước khi từ chối trả lời |

## 7. Bất biến của kiến trúc

Các ràng buộc dưới đây giữ cho hai làn khớp nhau; vi phạm một trong số đó là lỗi cấu hình, không phải khác biệt về chất lượng.

- **Không truy hồi khi chưa qua cổng vào**: câu hỏi bị chặn ở cổng vào không chạm chỉ mục.
- **Làn trực tuyến chỉ đọc chỉ mục**: muốn đổi nội dung phải chạy lại làn ngoại tuyến.
- **Không trộn hai lần dựng chỉ mục**: mã phiên bản dữ liệu của chỉ mục từ khoá và chỉ mục vector phải trùng nhau.
- **Kiểm trích dẫn không phụ thuộc mô hình**: cùng đầu vào luôn cho cùng kết luận.
- **Trần bằng chứng là cứng**: bộ sinh không nhận quá số đoạn trích đã chốt, kể cả khi bước cấu trúc trả về nhiều ứng viên.
- **Không bao giờ trả lời dựa trên trích dẫn bịa hoặc điều khoản đã bãi bỏ**: hết số lần sinh lại mà còn trích dẫn ngoài bằng chứng, câu khẳng định không căn cứ hoặc điều khoản bị bãi bỏ thì bắt buộc chặn (`refusal`); chỉ các sai lệch con số cục bộ còn sót mới được phép phát dưới dạng `answer_warning` kèm đánh dấu vị trí để người đọc đối chiếu nguyên văn ([ADR-0013](docs/adr/0013-citation-check-length-units-and-formulas.md), kế thừa [ADR-0003](docs/adr/0003-tiered-citation-check-policy.md)).

## 8. Điểm cắm để thay thế

Bốn thành phần có thể thay mà không đổi phần còn lại của đường ống, miễn giữ nguyên hợp đồng dữ liệu ở mục 5:

| Thành phần | Hợp đồng |
|---|---|
| Bộ cắt đoạn | Nhận cây văn bản, trả danh sách đoạn trích kèm lời dẫn |
| Bộ truy hồi | Nhận truy vấn, trả danh sách ứng viên có điểm và hạng |
| Bộ xếp hạng | Nhận danh sách ứng viên, trả danh sách đã xếp lại |
| Bộ sinh văn bản | Nhận bằng chứng và rubric, trả văn bản có chỉ số trích dẫn |

Cơ sở dữ liệu vector và bộ nhúng đi theo cặp: đổi model nhúng thì phải dựng lại chỉ mục vector từ đầu.

## 9. Từ điển miền và Quyết định kiến trúc (ADRs)

Mỗi ADR khai trạng thái trong header (`Status: active | superseded | withdrawn`); **chỉ `active` mới là ràng buộc**, `superseded` chỉ còn giá trị lịch sử và trỏ tới ADR thay thế nó (`rg -n '^Status: active' docs/adr`). Quy tắc thay thế ở `docs/agents/domain.md`.

- Từ điển miền: [GLOSSARY.md](GLOSSARY.md)
- [ADR-0001](docs/adr/0001-onnx-openai-embedding-service.md) — Dịch vụ Embedding ONNX CPU chuẩn OpenAI `/v1/embeddings` (`AITeamVN/Vietnamese_Embedding`, CLS pooling + L2 normalize)
- [ADR-0002](docs/adr/0002-consume-prebuilt-corpus-v2.md) — *(superseded bởi ADR-0014)* Tiêu thụ trực tiếp bộ dữ liệu dựng sẵn `corpus_v2` và giới hạn độ phủ phụ lục QCVN 41
- [ADR-0014](docs/adr/0014-corpus-v3-qcvn41-annex-contract.md) — Hợp đồng phát hành và tiêu thụ `corpus_v3` mở rộng phụ lục QCVN 41:2024/BGTVT (`p5.pdf`, 471 đoạn trích chữ, bảng thông số có cấu trúc, cờ `visual_only` và rollback đồng bộ về `corpus_v2`)
- [ADR-0003](docs/adr/0003-tiered-citation-check-policy.md) — *(superseded bởi ADR-0013)* Chính sách Kiểm trích dẫn phân tầng (`refusal` vs `answer_warning`)
- [ADR-0013](docs/adr/0013-citation-check-length-units-and-formulas.md) — Mở rộng Kiểm trích dẫn phân tầng cho đơn vị chiều dài (`mm`/`cm`/`m`), số dính đơn vị, hàng nghìn đệm `0` và hệ số thập phân công thức
- [ADR-0004](docs/adr/0004-pgvector-and-langgraph-orchestration.md) — `PostgreSQL + pgvector` (exact scan) và điều phối `LangGraph` không dùng wrapper nặng của LangChain
- [ADR-0005](docs/adr/0005-jev-decision-model-and-analyzer-split.md) — Phân vai model quyết định `typesafe/jev-1.14` (`/api/alpha/decisions`) với `deepseek/deepseek-v4.1-flash` và cơ chế fallback Input Gate
- [ADR-0006](docs/adr/0006-custom-stdlib-bm25-engine.md) — Engine BM25 Python thuần (tách unigram/bigram, nhánh phụ không dấu có điều kiện)
- [ADR-0007](docs/adr/0007-legal-structure-and-effectivity-resolution.md) — Phân giải sửa đổi VBHN/hậu-VBHN, bãi bỏ, hiệu lực tương lai và alias địa chỉ pháp lý lúc nạp kho
- [ADR-0008](docs/adr/0008-auth-security-and-budget-reservation.md) — Bảo mật phiên tách biệt, CSRF, mã hoá `SETTINGS_KEY` và đặt giữ ngân sách nguyên tử (`Budget Guard`)
- [ADR-0009](docs/adr/0009-backend-v1-foundations.md) — Nền tảng backend v1: Python 3.13, Alembic SQL thuần, chiến lược test, ranh giới env/`pipeline.toml`, `traces`/`turns`, Budget Guard theo lượt, 1 process không Redis, phụ thuộc spike
- [ADR-0010](docs/adr/0010-p7-release-evaluation.md) — *(superseded bởi ADR-0012)* Nghiệm thu P7 bằng Golden Set và truy vết ngoại tuyến
- [ADR-0012](docs/adr/0012-p7-independent-benchmark-acceptance.md) — *(superseded bởi ADR-0016)* Nghiệm thu P7 / M4 theo bộ benchmark độc lập
- [ADR-0016](docs/adr/0016-generator-token-and-timeout-budget.md) — *(superseded bởi ADR-0017)* Nới ngân sách token và thời gian của Generator cho `reasoning_effort="low"` (`max_tokens=4096`, `timeout=20s`, `turn.deadline=45s`)
- [ADR-0017](docs/adr/0017-disable-generator-reasoning.md) — Tắt reasoning của Generator (`reasoning_effort="none"`), giữ ngân sách `max_tokens=4096`, `timeout=20s`, `turn.deadline=45s`
- [ADR-0011](docs/adr/0011-remote-mcp-server-and-oauth.md) — Remote MCP Server (Streamable HTTP) và Xác thực OAuth 2.1 cho trợ lý AI bên ngoài
