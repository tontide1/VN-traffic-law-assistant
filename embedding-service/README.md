# embedding-service — ONNX CPU cho `AITeamVN/Vietnamese_Embedding`

Dịch vụ FastAPI độc lập phục vụ `/v1/embeddings` (chuẩn OpenAI) và `/healthz`, chạy model
ONNX FP32 trên CPU với **CLS pooling + chuẩn hoá L2**, ghim `CPUExecutionProvider`, `4/1` thread,
`truncation = 2048` ([ADR-0001](../docs/adr/0001-onnx-openai-embedding-service.md)).

## Tải model (ghim revision + kiểm SHA-256)

```bash
cd embedding-service
uv sync
uv run fetch-model --dest models/vietnamese_embedding   # artifact nằm ở models/vietnamese_embedding/onnx/
```

CLI tải `onnx/{model.onnx,model.onnx_data,tokenizer.json}` đúng revision
`dea33aa1ab339f38d66ae0a40e6c40e0a9249568` rồi đối chiếu SHA-256 đã ghim trong
`src/embedding_service/model_store.py`. Dịch vụ **không tự tải ngầm**: lúc khởi động chỉ đọc
`EMBEDDING_MODEL_DIR` (bố cục phẳng hoặc `onnx/`) hoặc HF cache cục bộ
(`local_files_only=True`), luôn kiểm SHA-256 trước khi phục vụ.

## Chạy dịch vụ

```bash
EMBEDDING_MODEL_DIR=$PWD/models/vietnamese_embedding/onnx \
  uv run uvicorn embedding_service.api:create_app --factory --host 127.0.0.1 --port 8002
```

`/healthz` trả `200` sau khi nạp model + 1 câu warmup, `503` khi chưa sẵn sàng. Cấu hình qua env
(`.env.example` gốc repo): `EMBEDDING_MODEL`, `EMBEDDING_MODEL_DIR`, `ONNX_INTRA_OP_THREADS=4`,
`ONNX_INTER_OP_THREADS=1`.

## Kiểm chứng

```bash
uv run ruff check
uv run pytest                 # mặc định: tokenizer/pooling/API với fake encoder, không cần model
uv run pytest -m model_gate   # cổng cosine >= 0.995 với model thật + corpus_v2 (chậm ~3 phút)
```

Cổng `model_gate` lấy `>= 300` chunk phân tầng từ `../corpus_v2/data/chunks.jsonl`, so vector ONNX với
`../corpus_v2/embeddings/chunks.npy` và yêu cầu `min >= 0.995`, `p01 >= 0.995`. Thiếu artifact là
**fail**, không skip. Đặt `EMBEDDING_MODEL_DIR` để trỏ bản artifact khác (env là nguồn duy nhất khi đã đặt).
