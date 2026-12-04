# Ngữ cảnh dự án

Tài liệu định hướng cho AI agent và người mới: đọc file này trước, rồi mở tài liệu chuyên sâu khi cần. Cập nhật lần cuối: 2026-12-05.

## 1. Dự án là gì

Trợ lý AI tra cứu pháp luật Việt Nam về **trật tự, an toàn giao thông đường bộ** và **hoạt động đường bộ**. Hệ thống trả lời câu hỏi dựa trên một kho văn bản luật đã được cấu trúc, bắt buộc trích dẫn đến đúng điều/khoản/điểm, và kiểm tra trích dẫn một cách tất định trước khi trả lời.

Điểm khác biệt so với một pipeline RAG mặc định:
- Cắt đoạn theo **cây quy phạm** (provision-tree), mỗi đoạn mang lời dẫn của nút cha.
- Có **bước cấu trúc pháp lý** tra hiệu lực, sửa đổi, bãi bỏ, địa chỉ pháp lý.
- **Kiểm trích dẫn tất định** phân tầng: lỗi nặng → `refusal`, lỗi số liệu cục bộ → `answer_warning`.

## 2. Trạng thái repo

| Phần | Trạng thái |
|---|---|
| Tài liệu kiến trúc, ADR, glossary | Có |
| Corpus v2 | Có, đã kiểm toàn vẹn bằng `MANIFEST.sha256` |
| Frontend chat (React + Vite) | Có, test và build pass |
| Frontend quản trị | Có, test và build pass |
| Backend FastAPI + PostgreSQL/pgvector + LangGraph | **Chưa có trong repo** |
| Dịch vụ embedding ONNX CPU | **Chưa có** |
| Docker compose / nginx / CI | **Chưa có** (chỉ có `frontend/Dockerfile`) |
| Golden set và báo cáo đánh giá | **Chưa có** |

Frontend đang được thiết kế để chạy với backend thật qua proxy `/api` (mặc định `http://127.0.0.1:8000`), và có thể chạy độc lập bằng mock SSE (`frontend/dev/mock-sse.mjs`).

## 3. Kiến trúc trong một hình dung

Hai làn nối nhau bằng một kho chỉ mục dùng chung (xem `RAG-PIPELINE.svg`):

**Làn ngoại tuyến** — chạy một lần khi dựng kho:
1. Chuẩn hoá và phân rã văn bản thành cây: văn bản → Điều → Khoản → Điểm.
2. Cắt đoạn theo cây, trần token mềm/cứng, luôn kèm lời dẫn nút cha.
3. Lập chỉ mục song song: BM25 (Python thuần) và vector 1024 chiều (pgvector).

**Kho chỉ mục dùng chung**: PostgreSQL + `pgvector` (quét cosine chính xác vì chỉ 3.190 chunk), BM25 dựng lại trong RAM lúc khởi động, cùng một `dataset_version`.

**Làn trực tuyến** — mỗi lượt hỏi:
4. Cổng vào (Input Gate): phân loại Jev, chặn injection/ngoài chủ đề/quá dài, trả lời xã giao, chuẩn hoá và trích địa chỉ pháp lý.
5. Truy hồi lai BM25 + dense, gộp RRF, lấy nhóm ứng viên rộng.
6. Rerank bằng Jev, cắt còn 10 đoạn trích bằng chứng.
7. Bước cấu trúc pháp lý: ghim địa chỉ, kéo sửa đổi hậu văn bản, chặn điều bị bãi bỏ, gắn cảnh báo hiệu lực tương lai — trong cùng trần 10.
8. Sinh câu trả lời có trích dẫn `[n]`.
9. Kiểm trích dẫn tất định; sai thì sinh lại tối đa 1 lần; sau đó `refusal` hoặc `answer_warning` theo mức lỗi.
10. Trả lời kèm nguyên văn bằng chứng và ghi trace.

Chi tiết đầy đủ: [ARCHITECTURE.md](ARCHITECTURE.md). Quyết định: [docs/adr/](docs/adr/).

## 4. Bản đồ thư mục

```
/
├── AGENTS.md                  # Quy ước cho agent trong repo
├── ARCHITECTURE.md            # Kiến trúc hệ thống (nguồn sự thật)
├── GLOSSARY.md                # Từ điển miền
├── ROADMAP.md                 # Lộ trình hoàn thiện
├── TODO.md                    # Việc cần làm
├── HANDOFF.md                 # Bàn giao cuối phiên
├── CONTEXT.md                 # File này
├── RAG-PIPELINE.svg/.png      # Sơ đồ pipeline
├── docs/
│   ├── adr/                   # 8 quyết định kiến trúc
│   └── agents/                # Cấu hình issue tracker / triage / domain docs
├── corpus_v2/                 # Bộ dữ liệu đóng băng (xem mục 5)
└── frontend/                  # React + Vite: chat và quản trị
```

## 5. Corpus v2 (dữ liệu đóng băng)

Nguồn số liệu chuẩn: `corpus_v2/dataset.json`; mô tả trường: `corpus_v2/SCHEMA.md`.

| Số liệu | Giá trị |
|---|---|
| Văn bản | 50 (38 đã dựng provision, 28 được index) |
| Provision | 32.040 |
| Chunk | 3.190 |
| Quan hệ pháp lý | 4.947 |
| Vector | 3.190 × 1024, float32, cosine, đã chuẩn hoá |
| Model nhúng | `AITeamVN/Vietnamese_Embedding`, `max_seq_length=2048` |
| Ngày tải nguồn | 06/10/2026 |
| Ngày đóng gói | 2026-12-04 |

Tệp chính:
- `corpus_v2/data/{documents,provisions,chunks,relations}.jsonl`
- `corpus_v2/embeddings/chunks.npy` + `chunks.jsonl` (cùng thứ tự hàng)
- `corpus_v2/provenance/{sources.md,units.toml,effectivity_future.toml,query_normalization.toml}`
- `corpus_v2/MANIFEST.sha256` (kiểm bằng `sha256sum -c MANIFEST.sha256`)

Lưu ý bắt buộc:
- Văn bản đã bãi bỏ vẫn nằm trong bộ để tra cứu lịch sử (`160/2024/NĐ-CP`).
- `100/2019/NĐ-CP` chỉ có metadata, không có provision.
- 3 PDF scan không có text layer; bản dựng dùng HTML vbpl.
- Chunk đã mang lời dẫn; **không cắt lại** `chunks.jsonl`, muốn chunk lại thì dùng `provisions.jsonl` (có cây `parent`).
- Phụ lục chưa được chunk: QCVN 41 (`51/2024/TT-BGTVT`) chỉ có 2 chunk trên 4.337 provision → câu hỏi biển báo/vạch kẻ nằm ngoài độ phủ.

## 6. Hợp đồng frontend ↔ backend

Frontend gọi các endpoint sau; backend phải khớp đúng đường dẫn, mã lỗi và payload.

**Chat và nội dung**
- `POST /api/chat` → SSE (xem mục 7)
- `POST /api/feedback` `{ trace_id, rating: 1|-1, note? }`
- `POST /api/citation-reports` `{ trace_id, chunk_id, reason, note? }`; `409` nếu đã báo
- `GET /api/documents`, `GET /api/documents/search?q=`, `GET /api/documents/{docId}`

**Tài khoản và hội thoại**
- `GET/PATCH /api/auth/me`, `POST /api/auth/{login,register,logout,password}`
- `GET /api/conversations`, `GET /api/conversations?q=`, `GET /api/conversations/{id}`, `DELETE /api/conversations/{id}`

**Quản trị** (cookie riêng `path=/api/admin`)
- `POST/GET/DELETE /api/admin/session`
- `GET /api/admin/accounts`; `POST /api/admin/accounts/{id}/{lock,password,admin}`; `DELETE /api/admin/accounts/{id}?purge_questions=`
- `GET /api/admin/traces`, `GET /api/admin/traces/{id}`, `GET /api/admin/feedback`
- `GET /api/admin/usage`
- `GET/PUT /api/admin/settings/openrouter-key`
- `GET /api/admin/stats/daily?days=30`

Mã lỗi quan trọng:
- `401` hết phiên; `403` thiếu quyền / thiếu CSRF; `409` báo trùng; `422` dữ liệu sai.
- `429` với `code=vuot_han_muc` (hết hạn mức) hoặc `he_thong_ban` (quá tải) — phân biệt rõ.
- Câu hỏi quá 500 ký tự trả SSE `refusal` với `reason=vuot_tran_do_dai`, không trả HTTP 4xx.
- Lệnh ghi `/api/admin/*` bắt buộc header `X-Requested-With: XMLHttpRequest` + kiểm Origin/Referer.

## 7. Hợp đồng SSE của `POST /api/chat`

Thứ tự và payload (định nghĩa kiểu tại `frontend/src/lib/types.ts`):

| Event | Payload chính |
|---|---|
| `analyzing` | `{}` |
| `retrieving` | `{}` |
| `evidence` | `{ chunks, ghi_chu, degraded, degraded_reason }` |
| `generating` | `{ lan, retry, loi: CheckError[] }` |
| `checking` | `{ lan }` |
| `answer` | `{ text, status, degraded, loi }` |
| `refusal` | `{ text, status, reason }` |
| `error` | `{ message, reason }` |
| `done` | `{ status, trace_id, conversation_id? }` |

Trạng thái kết thúc: `answer`, `answer_warning`, `refusal`, `xa_giao`, `error`, `budget`.

`Chunk`: `n, chunk_id, dia_chi, noi_dung, doc_id, so_hieu, loai_van_ban, nhan, dieu, khoan, diem, hieu_luc, ngay_hieu_luc, ghi_chu`.

`CheckError`: `kind`, `sentence`, `start`, `end`, `text` — `start`/`end` là offset ký tự của Python, frontend dùng để highlight.

## 8. Bất biến không được vi phạm

1. Câu hỏi chưa qua Input Gate thì không chạm chỉ mục.
2. Làn trực tuyến chỉ đọc chỉ mục; đổi nội dung phải chạy lại làn ngoại tuyến.
3. BM25 và vector phải cùng `dataset_version`; lệch thì từ chối chạy.
4. Kiểm trích dẫn không phụ thuộc model; cùng đầu vào cho cùng kết luận.
5. Trần bằng chứng là cứng 10 chunk.
6. Không trả lời dựa trên trích dẫn bịa hoặc điều khoản đã bãi bỏ; lỗi số liệu cục bộ còn sót → `answer_warning` kèm vị trí.

## 9. ADR

| ADR | Nội dung |
|---|---|
| 0001 | Embedding ONNX CPU, OpenAI-compatible `/v1/embeddings`, CLS + L2 |
| 0002 | Tiêu thụ trực tiếp `corpus_v2`, chấp nhận thiếu phủ phụ lục QCVN 41 |
| 0003 | Kiểm trích dẫn phân tầng thay vì từ chối toàn bộ |
| 0004 | PostgreSQL + pgvector (quét chính xác), LangGraph không wrapper nặng |
| 0005 | Jev `typesafe/jev-1.14` cho Input Gate + rerank; DeepSeek cho rewriter/generator |
| 0006 | BM25 Python thuần, unigram/bigram tách biệt, nhánh bỏ dấu |
| 0007 | Phân giải sửa đổi/bãi bỏ/hiệu lực tương lai/alias lúc nạp kho |
| 0008 | Auth hai phiên, mã hoá settings, đặt giữ ngân sách nguyên tử |

## 10. Lệnh thường dùng

```bash
# Frontend
cd frontend
npm install
npm test                 # 21 tệp, 115 test
npm run build            # tsc --noEmit + build chat + admin
npm run mock             # mock SSE server cho phát triển giao diện
npm run dev              # chat, proxy /api → 127.0.0.1:8000
npm run dev -- --mode admin   # cổng 58081

# Corpus
sha256sum -c corpus_v2/MANIFEST.sha256
```

Backend (khi có) dự kiến chạy bằng `uvicorn --factory traffic_law_chatbot.api:create_app`.

## 11. Quy ước

- Tài liệu và giao diện tiếng Việt; mã nguồn, tên biến, commit message, ADR bằng tiếng Anh.
- Thuật ngữ miền dùng theo `GLOSSARY.md`, không dùng từ đồng nghĩa bị liệt kê trong "Avoid".
- Thay đổi kiến trúc phải có ADR mới; không sửa lịch sử ADR cũ.
- Việc cần làm ghi vào `TODO.md`; bàn giao ghi vào `HANDOFF.md`.
