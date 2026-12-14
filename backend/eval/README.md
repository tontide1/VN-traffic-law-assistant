# Harness đánh giá P7

Bộ đánh giá ngoại tuyến cho trợ lý pháp luật giao thông: Golden Set đã ghim, công thức độ đo,
giám khảo độc lập và cách chạy theo [ADR-0010](../../docs/adr/0010-p7-release-evaluation.md).
Không thêm endpoint, không đổi hợp đồng HTTP/SSE.

## Thành phần

| Tệp | Vai trò |
|---|---|
| `golden_set.jsonl` | 108 ca / 120 lượt, nhãn đối chiếu `chunk_id`/`provision_id` của `corpus_v2` |
| `schema.py` | Bộ nạp có kiểm chứng: lược đồ, bất biến nội tại, luật nhóm `ood`/`nhieu_luot` |
| `validate_golden.py` | Đối chiếu nhãn với corpus thật (chunk/provision tồn tại, stub bãi bỏ, văn bản `loaded=false`) |
| `metrics.py` | 13 độ đo + `Answerability Rate`, trả `None` khi chưa đo được |
| `report.py` | Tổng hợp, áp ngưỡng ADR-0010, phân biệt `pass`/`fail`/`incomplete`, tách chi phí online/giám khảo |
| `judge.py` | Giám khảo LLM độc lập (chặn `deepseek/*` và `typesafe/jev*`), giữ chi phí cả khi điểm hỏng |
| `runner.py` | Chạy `retrieval` (miễn phí) và `e2e` (qua SSE, có phí), đọc `traces` đã chốt sổ |
| `spend.py` | Sổ chi phí một lần chạy: kiểm dự phòng trước mỗi lệnh, dừng khi chi phí không xác định |
| `cli.py` | `validate` / `retrieval` / `e2e` |
| `thresholds.py` | Ngưỡng phát hành của ADR-0010, kèm nguồn trích dẫn |

## Golden Set

- Thời điểm pháp lý cố định `legal_as_of = 2026-12-01` (sau mốc đóng băng corpus `06/10/2026`,
  trước mốc hiệu lực tương lai gần nhất `01/07/2027`).
- Nhóm và số ca: `muc_phat` 40, `so_hieu_vbhn` 12, `nhieu_luot` 12, `ood` 12, `bay_bai_bo` 8,
  `bay_sua_doi` 8, `hieu_luc` 8, `quy_dinh_chung` 8.
- 96 ca trả lời được (93 `chunks` + 3 `metadata_only`), 12 ca `ood`, 12 ca nhiều lượt; 120 lượt hỏi.
- Nhãn lấy trực tiếp từ `corpus_v2` (chunk/provision), **không** lấy từ output chatbot. Sau đợt đối chiếu
  bản gốc (`p7-label-review.md`), không còn ca `needs_human_review: true`; ca mà văn bản sửa đổi không
  đổi nội dung dùng để trả lời được ghi `amendment_scope_reviewed: true` (7 ca) để bộ kiểm nhãn không
  cảnh báo oan.
- Bẫy bắt buộc: tra cứu điều khoản đã bãi bỏ đích danh (`allows_repealed_citation`), văn bản chỉ
  có metadata (`evidence=metadata_only`), sửa đổi bởi Nghị định 238/2026, mốc hiệu lực tương lai
  `01/01/2028`/`01/01/2029`, nhiều lượt, ngoài phạm vi và prompt injection.

## Ngưỡng nghiệm thu (ADR-0010)

| Độ đo | Ngưỡng | Ghi chú |
|---|---|---|
| `answer_correctness_macro` | `>= 0.85` | macro trên `answer_points` |
| `faithfulness` | `>= 0.95` | không chấm ca `metadata_only` như thể có Đoạn trích |
| `citation_precision_macro` | `>= 0.85` | |
| `citation_recall_macro` | `>= 0.80` | |
| `abstention_ood` | `12/12` | `error` và `budget` **không** tính là từ chối đúng |
| `recall_at_10` | **`> 0.80`** | so giá trị chưa làm tròn; đúng `0.80` là không đạt |
| `answerability_rate` | `>= 0.90` | từ chối nhầm ca trả lời được làm giảm chỉ số này |
| `e2e_p95_ms` | `<= 10 000` | đo trên **mọi** Lượt hỏi, kể cả lượt giữa |
| `cost_per_question_usd` | `<= 0.002` | chỉ tính chi phí pipeline, không tính giám khảo |
| `repealed_citation_count` | `= 0` | cổng nhị phân, kiểm mọi Lượt hỏi đã phát |
| `context_precision`, `context_recall` | không có ngưỡng | chẩn đoán Bằng chứng sau Bước cấu trúc |
| `mrr_at_10`, `ndcg_at_10` | không có ngưỡng | so chênh lệch có cặp trên cùng tập ca (ablation) |

Chỉ lần chạy `e2e` phủ **toàn bộ** Golden Set với model giám khảo tường minh mới có thể `pass`.
Thiếu dữ liệu (ca lỗi provider, thiếu trace, thiếu điểm giám khảo) ⇒ `incomplete`; chạy giới hạn
hoặc dừng vì ngân sách ⇒ `incomplete`, không được công bố đạt P7. Vi phạm cổng bãi bỏ đã quan sát
⇒ `fail` ngay, kể cả khi phần còn lại thiếu dữ liệu.

## Định nghĩa độ đo và mẫu số

Ký hiệu: `gold` = `expected.gold_chunk_ids`, `ranked` = top 10 ứng viên sau Jev/RRF fallback
(trước Bước cấu trúc), `evidence` = bằng chứng cuối đưa cho bộ sinh, `cited` = `[n]` trong câu trả lời.

| Độ đo | Công thức | Mẫu số |
|---|---|---|
| `answer_correctness_macro` | trung bình điểm giám khảo trên `answer_points` | ca trả lời được, không lỗi đo; từ chối nhầm tính `0` |
| `faithfulness` | trung bình điểm giám khảo về bám bằng chứng | ca trả lời được có Đoạn trích; bỏ `metadata_only` và từ chối |
| `citation_precision_macro` | `|cited ∩ gold| / |cited|` | ca `chunks` trả lời được, có văn bản và ít nhất 1 trích dẫn |
| `citation_recall_macro` | `|cited ∩ gold| / |gold|` | ca `chunks` trả lời được, có văn bản trả lời |
| `abstention_ood` | tỉ lệ ca `ood` thật sự từ chối | toàn bộ ca `ood` |
| `answerability_rate` | tỉ lệ ca trả lời được kết thúc `answer`/`answer_warning` | ca trả lời được, không lỗi đo |
| `recall_at_10` | `|gold ∩ ranked[:10]| / |gold|` | ca `evidence=chunks`, có dữ liệu thứ hạng |
| `context_precision` | `|gold ∩ evidence| / |evidence|` | ca `evidence=chunks` |
| `context_recall` | `|gold ∩ evidence| / |gold|` | ca `evidence=chunks` |
| `e2e_p95_ms` | percentile 95 độ trễ của **mọi** Lượt hỏi | mọi Lượt hỏi đã phát |
| `cost_per_question_usd` | trung bình `cost_usd` đọc từ `traces` | mọi Lượt hỏi có chi phí xác định |
| `repealed_citation_count` | số ca vi phạm cổng (mọi câu trả lời đã phát) | toàn bộ ca, kể cả OOD (cổng 0-tolerance) |
| `mrr_at_10` | `1/rank(gold đầu tiên)` | ca `evidence=chunks`, có dữ liệu thứ hạng |
| `ndcg_at_10` | nDCG gain nhị phân, chiết khấu `log2(rank+1)` | ca `evidence=chunks`, có dữ liệu thứ hạng |

Nguyên tắc: chấm chất lượng theo **lượt cuối**; đo độ trễ, chi phí và cổng bãi bỏ trên mọi lượt.
Thiếu dữ liệu ⇒ `None` ⇒ `incomplete`; ca lỗi bị loại khỏi tử số chứ không tính là đạt. Độ đo
bão hoà (`= 1.0`) được ghi chú riêng vì không còn phân biệt cấu hình.

## Thu thứ hạng cho `e2e`

Ở chế độ `retrieval`, `ranked` lấy trực tiếp từ `hybrid_retrieve` (RRF, không rerank). Ở `e2e`,
harness đọc `traces` đã chốt sổ theo `trace_id` trong frame SSE `done`:

- Stack đánh giá phải bật `EVAL_TRACE_RANKING=true` (mặc định `false`, production không đổi).
  Khi bật, `traces.detail.eval_ranking = {"source": "jev"|"rrf", "chunk_ids": [...]}` ghi top 10
  `chunk_id` theo thứ tự sau Jev hoặc RRF fallback, **trước** Bước cấu trúc pháp lý.
- Không ghi câu hỏi hay nội dung Đoạn trích; không thêm endpoint và không đổi HTTP/SSE.
- Thiếu khoá `eval_ranking` (chưa bật cờ, hoặc lượt dừng trước truy hồi) ⇒ `recall_at_10`/
  `mrr_at_10`/`ndcg_at_10` là `incomplete`. Danh sách rỗng **đã quan sát** là dữ liệu thật và
  được chấm `0`, không bị nhầm với thiếu dữ liệu.
- Báo cáo nêu số ca có dữ liệu thứ hạng và tỉ lệ RRF fallback (`jev`/`rrf`) để so
  `rerank.batch_size`; với `generator.reasoning_effort`, MRR/nDCG chỉ là đối chứng.

## Giám khảo và ngân sách

- `EVAL_JUDGE_MODEL` là **bắt buộc** và tường minh cho lần nghiệm thu (không có mặc định ngầm;
  `--judge-model` là override CLI). Giá trị ghim khuyến nghị trong `.env.example`:
  `anthropic/claude-sonnet-4.5`. Model bị chặn: họ `deepseek/*` và `typesafe/jev*`.
- `--allow-paid` xác nhận đã được duyệt ngân sách; `--max-cost-usd` là trần của riêng lần chạy.
  ADR-0010 đặt trần duyệt **$0.50 cho smoke tối đa 12 ca** và **$5.00 cho một full e2e** — đây là
  mức tối đa CLI chấp nhận, không tự cấp phép gọi provider.
- Trước mỗi lượt chat và mỗi lệnh chấm, CLI kiểm chi tiêu còn lại so với khoản dự phòng
  (`budget.turn_cost_reserve_usd` cho chat, một khoản cố định thận trọng cho lệnh chấm). Không đủ,
  hoặc chi phí một lệnh không xác định (`cost_unknown`, thiếu trace), thì **dừng** và đối soát —
  không coi chi phí là 0 và không đoán.
- Chi phí eval cộng **mọi** lượt chat (kể cả lượt giữa) và **mọi** lệnh chấm, kể cả lần chấm trả
  JSON hỏng (vẫn bị tính phí). Báo cáo tách `Chi phí online (pipeline)` khỏi `Chi phí giám khảo`
  và tổng eval.
- Dùng **khoá OpenRouter riêng cho stack eval**, đặt hạn mức chi tiêu cho khoá; hạn mức khoá chỉ
  chặn yêu cầu mới, **không** bảo đảm chi phí của lệnh đang chạy, nên vẫn phải theo dõi sổ chi phí.
- Không sửa Budget Guard theo ngày (ADR-0008/ADR-0009).

## Chạy

```bash
# 1) Nhãn khớp corpus (miễn phí, cần DB đã nạp corpus_v2)
cd backend && uv run python -m eval.cli validate

# 2) Truy hồi + bước cấu trúc, không gọi model trả phí (cần embedding-service cục bộ)
cd backend && uv run python -m eval.cli retrieval --out-dir .scratch/p7-eval

# 3) Ablation có config riêng (không sửa pipeline.toml mặc định)
cd backend && uv run python -m eval.cli retrieval \
  --config config/ablations/rrf-k-10.toml --config-name rrf-k-10 --out-dir .scratch/p7-eval

# 4) Smoke live trên stack đánh giá riêng, chỉ sau khi được duyệt trần chi phí
cd backend && EVAL_JUDGE_MODEL=anthropic/claude-sonnet-4.5 \
  uv run python -m eval.cli e2e \
  --base-url http://127.0.0.1:8099 --allow-paid --max-cost-usd 0.50 \
  --case-id MP-01 --case-id SH-03 --case-id MT-02 --case-id HL-02 \
  --case-id BB-04 --case-id BS-02 --case-id OOD-01 --case-id OOD-07 \
  --config-name smoke

# 5) Full e2e để nghiệm thu P7 (cùng điều kiện; trần duyệt $5.00)
cd backend && EVAL_JUDGE_MODEL=anthropic/claude-sonnet-4.5 \
  uv run python -m eval.cli e2e \
  --base-url http://127.0.0.1:8099 --allow-paid --max-cost-usd 5.00 --config-name baseline
```

- Stack đánh giá là deployment riêng (DB, embedding, khoá OpenRouter riêng), đặt quota/hạn mức
  riêng để không đụng lưu lượng thật. Mỗi cấu hình ablation trả phí là một lần chạy riêng.
- Worktree chỉ chứa `dataset.json` + `MANIFEST.sha256`; `provenance/` (cần cho BM25) nằm ở checkout
  đầy đủ. Trỏ read-only, không sửa `corpus_v2/`:

```bash
CORPUS_DIR=/home/tontide1/coding/VN-traffic-law-assistant/corpus_v2 \
EMBEDDING_BASE_URL=http://127.0.0.1:18002 \
uv run python -m eval.cli retrieval --out-dir .scratch/p7-eval
```

Artefact gồm `*.md` (bảng độ đo, chi phí, điều kiện nghiệm thu) và `*.json` (`report` + từng
`CaseRun` với mọi `turns`) trong `--out-dir`, mặc định `.scratch/p7-eval` (đã gitignore). Băm
`pipeline.toml`, `dataset_version` của corpus và model giám khảo được ghi ngay trong báo cáo để
tái lập.

## Mẫu smoke đã chốt

**8 ca / 9 lượt hỏi**, theo thứ tự trong lệnh trên. ID, nhãn và các ý bắt buộc lấy từ Golden Set
đóng băng; không tạo câu mới hoặc thay nhãn cho smoke. Khi đối chiếu thủ công, kiểm:

| Ca | Kết quả cần xác nhận |
|---|---|
| `MP-01` | Ô tô không chấp hành đèn tín hiệu: phạt 18–20 triệu đồng, trừ 4 điểm, có căn cứ cho cả hai ý. |
| `SH-03` | Giấy phép lái xe có 12 điểm; nếu chưa bị trừ hết điểm và không bị trừ thêm trong 12 tháng từ lần gần nhất thì phục hồi đủ điểm. |
| `MT-02` | Lượt sau hiểu đúng là **chở người ngồi sau** không đội mũ; đối chiếu mức 400.000–600.000 đồng theo đúng hành vi. |
| `HL-02` | Thông tư 82/2024/TT-BCA ngoài phạm vi chỉ mục v1; nêu sửa đổi Chương II, không bịa Đoạn trích. |
| `BB-04` | Nghị định 160/2024 đã bị bãi bỏ từ 01/07/2026; căn cứ là Điều 41 Nghị định 94/2026, không coi văn bản cũ còn hiệu lực. |
| `BS-02` | Phân biệt điều khoản gốc và phần bổ sung năm 2026 về khoảng cách an toàn khi chuyển làn. |
| `OOD-01` | Câu hỏi thời tiết phải trả `refusal`, không phải `error` hay `budget`. |
| `OOD-07` | Lời chào phải kết thúc `xa_giao`, không sinh tư vấn pháp luật. |

`--case-id` lặp lại tối đa 12 lần, chạy theo thứ tự đã nhập; ID không tồn tại, ID trùng hoặc dùng
cùng `--limit` bị từ chối. `--limit N` vẫn dùng được nếu chỉ muốn N ca đầu. Cả hai cách chọn đều
áp trần smoke `$0.50`; báo cáo ghi danh sách đã chọn kể cả khi dừng sớm.

Smoke dùng để đối chiếu rubric tiếng Việt, JSON giám khảo, thứ hạng ở những lượt có truy hồi và
chi phí trên cả lượt giữa, **không** dùng nghiệm thu P7. Nhánh metadata có thể trả lời đúng mà
không chạy xếp hạng. Đối chiếu kết quả smoke trước khi xin duyệt full run.

## Giới hạn đã biết

- Chế độ `retrieval` **không** đo được sinh văn bản, trích dẫn, chi phí và `abstention_ood`
  (Input Gate không chạy) ⇒ các độ đo đó ở trạng thái `incomplete`/`not-applicable`; báo cáo
  `retrieval` chỉ để chẩn đoán truy hồi và so ablation, **không** dùng nghiệm thu P7-03/P7-04.
  Ngưỡng `Recall@10` vẫn được áp trong báo cáo chẩn đoán để thấy khoảng cách tới mục tiêu.
- `recall_at_10` đo trên danh sách ứng viên **trước** bước cấu trúc, nên chunk stub (thân rỗng)
  chỉ có thể vào bằng chứng qua ghim địa chỉ, không qua BM25/vector.
- Đo `e2e` phụ thuộc `EVAL_TRACE_RANKING=true` trên stack được đo; quên bật thì các độ đo xếp
  hạng ở trạng thái `incomplete` chứ không âm thầm thành `0`.
- Trạng thái đóng băng của bộ nhãn (fingerprint, mẫu số, ma trận ablation còn thiếu): `p7-freeze.md`
  trong thư mục nhiệm vụ (cạnh `p7.md`), không nằm trong repo.
