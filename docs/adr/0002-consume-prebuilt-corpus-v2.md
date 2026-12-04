# Consume Pre-Built Corpus v2 Artifacts Directly in the Offline Lane

The offline indexing pipeline consumes the pre-built structured artifacts in `corpus_v2/data/*.jsonl`, `corpus_v2/embeddings/*`, and `corpus_v2/provenance/*.toml` directly — verifying `MANIFEST.sha256`, pinning a shared dataset version across indexes, and asserting known errata invariants (the 3 Decree 168/2024 HTML errata fixes) — rather than re-parsing raw HTML/PDF files from `corpus_v2/sources/`. Those pre-built artifacts already incorporate manual errata fixes and vision-extracted tables, so rebuilding raw parsers upfront would delay online RAG delivery while introducing fragile PDF/HTML edge cases.

## Considered Options

- **Build the full HTML/PDF parser and provision-tree chunker from `sources/` upfront**: Enables self-service ingestion of newly issued laws immediately, but carries high parsing fragility (scanned PDFs, multi-part Cong Bao PDFs, source errata) before the online product is validated.

## Consequences

- **Known coverage gap (QCVN 41:2024 / `51/2024/TT-BGTVT`)**: Because `corpus_v2` does not chunk `annex` nodes (15,573 nodes across the corpus), `51/2024/TT-BGTVT` has only 2 chunks out of 4,337 provisions. Detailed traffic-sign/road-marking questions from QCVN 41 are out of current chunk coverage and must be accounted for in the golden set and product messaging until a dedicated annex chunker is built.
- Both keyword (BM25) and vector (`pgvector`) indexes must stamp and verify the exact same dataset version identifier from `corpus_v2/dataset.json` + manifest checksum before serving traffic.
- Updating the corpus with new laws requires either shipping a new `corpus_vX` bundle or building the raw-source parser/chunker as a separate future pipeline.
