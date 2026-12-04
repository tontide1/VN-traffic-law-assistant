# Split Input Gate and Reranking Around Non-Generative Decision Model Jev

We use `typesafe/jev-1.14` on OpenRouter via its alpha Decisions API (`POST /api/alpha/decisions`, discovered via `/api/v1/models?output_modalities=decisions`) for structured decision primitives — Input Gate intent/injection classification (`Choice` / `Noul`) and candidate reranking from 20 to 10 (`Score`) — paired with a deterministic regex + alias resolver for `LegalAddress` extraction and conditional `deepseek/deepseek-v4.1-flash` (`REWRITER_MODEL`) invocation only for multi-turn follow-ups or multi-part queries (capped at 3 sub-queries), while `deepseek/deepseek-v4.1-flash` also serves as `GENERATOR_MODEL`. Because `typesafe/jev-1.14` is a System One decision model that returns typed probabilities/scores rather than prose, this split uses each model strictly for what it excels at while keeping single-turn queries free of an extra generative LLM hop.

## Considered Options

- **Fail-closed immediately when Jev `/api/alpha/decisions` is unavailable**: Strict, but turns an alpha external endpoint into a single point of failure for the entire `/api/chat` service and breaks when admins disable Jev.
- **Single generative LLM for classification, rewriting, and reranking**: Adds generative variance and latency to routing/reranking and violates `ARCHITECTURE.md` §4.3.

## Consequences

- **Input Gate fallback & circuit breaker**: Behind a `DecisionClient` port with strict response validation and a short circuit breaker (30–60s), if Jev is disabled, errors, or times out at Input Gate, classification falls back to `REWRITER_MODEL` (`deepseek/deepseek-v4.1-flash`, structured JSON, 2–3s timeout). If **both** Jev and the fallback LLM fail, the turn fails closed (`error`) — never bypassing Input Gate into retrieval.
- **Rerank degradation & batching**: If Jev fails or times out during reranking, the pipeline degrades gracefully (`rerank_khong_kha_dung`) using RRF order. Rerank batching is configurable (`JEV_RERANK_BATCH_SIZE`, e.g. 20-in-1 vs 4x5 parallel) and tuned via Phase 1 ablation.
- **Reasoning & latency budget (`p95 <= 10s`)**: Because `deepseek/deepseek-v4.1-flash` defaults to `reasoning` enabled (`high`) on OpenRouter, we explicitly pass `reasoning: { enabled: false }` for `REWRITER_MODEL` and benchmark `non-reasoning` vs `effort: "low"` for `GENERATOR_MODEL`, enforcing per-stage timeouts and an overall turn deadline.
- **Trace accounting**: Analyzer step costs/tokens (Jev gate + conditional rewriter) aggregate into `detail.analyzer.usage` (`input_tokens -> prompt_tokens`, summed `cost`), while rerank cost records under `detail.jev.cost_usd` to match `frontend/src/admin/lib/trace-detail.ts`.
- **Eval independence**: Offline semantic metrics (`Answer Correctness`, `Faithfulness`, `Context Precision`, `Context Recall`) must use an independent judge model distinct from both `deepseek/deepseek-v4.1-flash` and `typesafe/jev-1.14`.
