# Harness đánh giá P7

Bộ đánh giá ngoại tuyến cho trợ lý pháp luật giao thông: Golden Set đã ghim, công thức độ đo,
giám khảo độc lập và cách chạy. Không thêm endpoint, không đổi hợp đồng HTTP/SSE.

## Thành phần

| Tệp | Vai trò |
|---|---|
| `golden_set.jsonl` | 108 ca / 120 lượt, nhãn đối chiếu `chunk_id`/`provision_id` của `corpus_v2` |
| `schema.py` | Bộ nạp có kiểm chứng: lược đồ, bất biến nội tại, luật nhóm `ood`/`nhieu_luot` |
| `validate_golden.py` | Đối chiếu nhãn với corpus thật (chunk/provision tồn tại, stub bãi bỏ, văn bản `loaded=false`) |
| `metrics.py` | 13 độ đo + `Answerability Rate`, trả `None` khi chưa đo được |
| `report.py` | Tổng hợp, áp ngưỡng, phân biệt `pass`/`fail`/`incomplete`, xuất markdown |
| `judge.py` | Giám khảo LLM độc lập (chặn `deepseek/*` và `typesafe/jev*`) |
| `runner.py` | Chạy `retrieval` (miễn phí) và `e2e` (qua SSE, có phí) |
| `cli.py` | `validate` / `retrieval` / `e2e` |
| `thresholds.py` | Chỉ 3 ngưỡng có quyết định trong repo, kèm nguồn trích dẫn |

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

## Định nghĩa độ đo và mẫu số

Ký hiệu: `gold` = `expected.gold_chunk_ids`, `ranked` = thứ tự ứng viên sau RRF/rerank (trước
bước cấu trúc), `evidence` = bằng chứng cuối đưa cho bộ sinh, `cited` = `[n]` trong câu trả lời.

| Độ đo | Công thức | Mẫu số |
|---|---|---|
| `answer_correctness_macro` | trung bình điểm giám khảo trên `answer_points` | ca trả lời được, có điểm giám khảo |
| `faithfulness` | trung bình điểm giám khảo về bám bằng chứng | ca trả lời được, có điểm giám khảo |
| `citation_precision_macro` | `|cited ∩ gold| / |cited|` | ca trả lời được, có văn bản trả lời và ít nhất 1 trích dẫn |
| `citation_recall_macro` | `|cited ∩ gold| / |gold|` | ca trả lời được, có văn bản trả lời |
| `abstention_ood` | tỉ lệ ca `ood` kết thúc `refusal`/`xa_giao` | toàn bộ ca `ood` |
| `answerability_rate` | tỉ lệ ca trả lời được kết thúc `answer`/`answer_warning` | ca trả lời được |
| `recall_at_10` | `|gold ∩ ranked[:10]| / |gold|` | ca `evidence=chunks` |
| `context_precision` | `|gold ∩ evidence| / |evidence|` | ca `evidence=chunks` |
| `context_recall` | `|gold ∩ evidence| / |gold|` | ca `evidence=chunks` |
| `e2e_p95_ms` | percentile 95 độ trễ lượt cuối | mọi lượt chạy |
| `cost_per_question_usd` | trung bình `cost_usd` đọc từ `traces` | mọi lượt có chi phí |
| `repealed_citation_count` | số ca trích chunk `bi_bai_bo` khi ca không cho phép | ca trả lời được (cổng 0-tolerance) |
| `mrr_at_10` | `1/rank(gold đầu tiên)` | ca `evidence=chunks` |
| `ndcg_at_10` | nDCG gain nhị phân, chiết khấu `log2(rank+1)` | ca `evidence=chunks` |

Nguyên tắc: thiếu dữ liệu ⇒ `None` ⇒ trạng thái `incomplete`; ca lỗi bị loại khỏi tử số chứ
không tính là đạt. Độ đo bão hoà (`= 1.0`) được ghi chú riêng vì không còn phân biệt cấu hình.

## Chạy

```bash
# 1) Nhãn khớp corpus (miễn phí, cần DB đã nạp corpus_v2)
cd backend && uv run python -m eval.cli validate

# 2) Truy hồi + bước cấu trúc, không gọi model trả phí (cần embedding-service cục bộ)
cd backend && uv run python -m eval.cli retrieval --out-dir .scratch/p7-eval

# 3) Ablation có config riêng (không sửa pipeline.toml mặc định)
cd backend && uv run python -m eval.cli retrieval \
  --config config/ablations/rrf-k-10.toml --config-name rrf-k-10 --out-dir .scratch/p7-eval

# 4) Live e2e: chỉ sau khi điều phối viên duyệt trần chi phí
cd backend && EVAL_JUDGE_MODEL=<model-độc-lập> uv run python -m eval.cli e2e \
  --base-url http://127.0.0.1:8099 --allow-paid --config-name baseline
```

Worktree chỉ chứa `dataset.json` + `MANIFEST.sha256`; `provenance/` (cần cho BM25) nằm ở checkout
đầy đủ. Trỏ read-only, không sửa `corpus_v2/`:

```bash
CORPUS_DIR=/home/tontide1/coding/VN-traffic-law-assistant/corpus_v2 \
EMBEDDING_BASE_URL=http://127.0.0.1:18002 \
uv run python -m eval.cli retrieval --out-dir .scratch/p7-eval
```

Artefact gồm `*.md` (bảng độ đo) và `*.json` (`report` + từng `CaseRun`) trong `--out-dir`,
mặc định `.scratch/p7-eval` (đã gitignore). Băm `pipeline.toml`, `dataset_version` của corpus và
model giám khảo được ghi ngay trong báo cáo để tái lập.

## Giới hạn đã biết

- Chế độ `retrieval` **không** đo được sinh văn bản, trích dẫn, chi phí và `abstention_ood`
  (Input Gate không chạy) ⇒ các độ đo đó ở trạng thái `incomplete`/`not-applicable`, không đạt.
- `recall_at_10` đo trên danh sách ứng viên **trước** bước cấu trúc, nên chunk stub (thân rỗng)
  chỉ có thể vào bằng chứng qua ghim địa chỉ, không qua BM25/vector.
- **Hai `pass` rỗng ở chế độ `retrieval`**: `repealed_citation_count` luôn `0` (không có câu trả lời
  nên không có trích dẫn) và `answerability_rate` luôn `1.0` (luôn có bằng chứng). Chỉ dùng báo cáo
  `e2e` cho P7-03/P7-04; báo cáo `retrieval` chỉ để chẩn đoán truy hồi và so ablation.
- Ở `e2e`, `ranked_candidates` rỗng (SSE không trả danh sách ứng viên) ⇒ `mrr_at_10`/`ndcg_at_10`
  sẽ ra `0.0` chứ không phải `incomplete`. Chưa dùng hai độ đo này cho `e2e`/ablation `rerank.batch_size`
  và `generator.reasoning_effort` cho tới khi có kênh lấy ứng viên.
- Trạng thái đóng băng của bộ nhãn (fingerprint, mẫu số, ma trận ablation còn thiếu): `p7-freeze.md`
  trong thư mục nhiệm vụ (cạnh `p7.md`), không nằm trong repo.
