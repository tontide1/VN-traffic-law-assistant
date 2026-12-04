# Package AITeamVN/Vietnamese_Embedding as a CPU ONNX OpenAI-Compatible Service

We serve `AITeamVN/Vietnamese_Embedding` (XLM-RoBERTa / `bge-m3` architecture, 568M parameters, 1024-dim cosine, `max_seq_length = 2048`) on CPU via ONNX Runtime behind a standalone FastAPI service exposing the OpenAI-compatible `/v1/embeddings` endpoint, using the model's pre-published Hugging Face `/onnx` artifacts (pinned by revision and checksum) or an equivalent export. The service explicitly applies **CLS pooling** (`last_hidden_state[:, 0]`, matching `1_Pooling/config.json: pooling_mode_cls_token = true`) followed by **L2 normalization** so query vectors live in the exact vector space of `corpus_v2/embeddings/chunks.npy` without requiring a local GPU, while isolating the ~2.27 GB FP32 model memory and runtime from the main API workers.

## Considered Options

- **In-process PyTorch / `sentence-transformers` inside the main API**: Simpler deployment, but duplicates heavy PyTorch dependencies and ~2.3 GB RAM across API workers and increases CPU contention with FastAPI/Argon2id.
- **Re-embed the corpus with a hosted embedding API**: Eliminates local inference, but discards validated `corpus_v2` embeddings and adds external network latency, cost, and availability coupling to every retrieval call.

## Consequences

- Before deployment or after any quantization change (e.g. dynamic INT8), an automated verification gate must compare ONNX outputs against `corpus_v2/embeddings/chunks.npy` across the full 3,190 chunks (or stratified sample reporting min and p01) and assert `cosine >= 0.995`; using mean pooling or omitting L2 normalization is a fatal defect.
- The service must pin ONNX Runtime thread pools (`intra_op_num_threads` / `inter_op_num_threads`), enforce bounded request concurrency/micro-batching, warm up on startup, and expose a readiness health check.
- If `/v1/embeddings` fails or exceeds its query timeout, the online pipeline degrades gracefully to BM25-only (`Degraded Mode`, `degraded_reason = "dense_khong_kha_dung"`).
