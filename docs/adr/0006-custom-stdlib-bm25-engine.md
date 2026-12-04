# Hand-Roll a Pure-Python Legal BM25 Engine Instead of Off-the-Shelf Libraries

We implement the BM25 keyword engine in pure Python (`stdlib` only) with a strict responsibility boundary: the engine accepts pre-tokenized lists and never re-tokenizes text, while a single legal tokenizer handles Unicode NFC normalization, lowercasing, keeping document numbers (`168/2024/nđ-cp`, normalizing `nd-cp` -> `nđ-cp`) and legal addresses (`Điều`, `Khoản`, `Điểm`) as atomic tokens, and retaining Vietnamese function words (no stopword removal). Unigram and bigram length normalization are separated (`BM25_unigram(k1=1.5, b=0.75) + w_bi * BM25_bigram(k1=1.5, b=0.75)`) so bigrams do not distort syllable-length normalization, and a secondary accent-stripped index is built in memory at startup and queried as a penalized fallback (e.g. weight `0.85`) whenever a query has a high unaccented/OOV token ratio (>= 30%) or zero primary hits — handling both fully unaccented and mixed accented/unaccented Vietnamese queries.

## Considered Options

- **Third-party BM25 libraries (`bm25s`, `rank-bm25`, `BM25X`) or PostgreSQL `tsvector`**: Off-the-shelf tokenizers split legal document numbers on slashes/hyphens, drop Vietnamese function words that invert legal meaning (`không đội mũ` vs `đội mũ`), and complicate custom unigram/bigram separation.
- **Stripping `repealed_payload` lines inside BM25**: Verified unnecessary on `corpus_v2` (0/12 `repealed_payload` texts remain in `chunk.text`) and risky via heuristic line regexes; replaced by a startup integrity assertion plus exclusion of repealed stub chunks (see ADR-0007).

## Consequences

- The in-memory primary and secondary indexes rebuild at startup over ~3,190 chunks in under a second with zero external dependencies and are reused for hybrid retrieval, within-Article chunk ranking, and `/api/documents/search`.
- `query_normalization.toml` expansion loads only `status == "đã duyệt"` entries, enforces negative lookahead `\bxe máy\b(?!\s+chuyên dùng)`, splits comma-separated targets (`xe mô tô, xe gắn máy`), and appends `ambiguous = true` terms at lower weight without replacing the original query terms.
- Accent folding (`đ` -> `d`) in the secondary index must be covered by dedicated unit tests ensuring ASCII queries (`diem`) match `điểm` without conflating `Điểm d` and `Điểm đ` on accented queries.
- `w_bi` and `w_header` (`header` vs `body` weighting) are configurable for ablation tuning against `MRR@10` and `nDCG@10` on the 100-question golden set.
