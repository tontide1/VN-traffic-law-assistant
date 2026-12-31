# Vietnam Traffic Law AI Platform

**English** · [Tiếng Việt](README.vi.md)

A graduation project that answers questions about Vietnamese road traffic law with citations users can check. It also gives administrators tools to monitor legal changes and investigate feedback.

<details>
<summary><strong>First Prize — Graduation Thesis Poster</strong> · Department of Data Science, IUH</summary>

<img src="docs/awards/top1-thesis-IUH-DS-K18.jpg" alt="First Prize — Graduation Thesis Poster — Department of Data Science, IUH" width="560" />

</details>

**[Watch the product showcase on YouTube](https://youtu.be/FrAa14QQRGY)**

[![Watch the product showcase on YouTube](https://i.ytimg.com/vi/FrAa14QQRGY/mqdefault.jpg)](https://youtu.be/FrAa14QQRGY)

## Key features

| Feature | What it does |
|---|---|
| **Provision Chunking** `NEW` | Each chunk carries its parent context. Retrieval follows legal links to find amendments and flag repealed provisions. |
| **Legal Q&A** | Ask follow-up questions and open the exact article, clause or point behind an answer. |
| **Hybrid retrieval** | Combine keyword and semantic search with reciprocal rank fusion (RRF), then rerank the candidates. |
| **Citation checks** | Verify claims and numbers against the evidence. Retry once, then refuse to answer if a critical error remains. |
| **MCP** | Search the same legal corpus from ChatGPT or Claude via OAuth 2.1. |
| **Legal monitoring** | Check individual documents or schedule reviews for amendments and repeals. |
| **Admin Copilot** | Investigate user feedback and review proposed actions before approving them. |

## System architecture

### Core contribution: Provision Chunking

**Point h** describes the violation, but who does it apply to, and what is the fine? The chunk keeps the heading of **Article 6** and the introduction to **Clause 5** to answer both questions. At query time, retrieval follows amendment links to check which provisions apply.

![Decree 168/2024/NĐ-CP → Article 6 → Clause 5 → Point h. Recall@10 rose from 64.8% to 84.9% on 400 development queries before reranking.](docs/diagrams/chunking.en.png)

### RAG pipeline

![Offline indexing and online retrieval, legal validity checks, answer generation and citation verification](RAG-PIPELINE.en.png)

### Web Chat, MCP and Web Admin

![Chat and MCP reach Nginx via Cloudflare Tunnel. Admin stays local. FastAPI connects to PostgreSQL, the embedding service and OpenRouter.](docs/diagrams/system.en.png)

## Architecture comparison

**G2** improved answer correctness over baseline RAG by 0.160. GraphRAG scored higher on all six quality metrics, but exceeded both the latency and cost limits.

| Metric | G0 · Baseline RAG | G1 · GraphRAG | G2 · Provision RAG |
|---|---:|---:|---:|
| Answer Correctness (macro) | 0.742 | 0.918 | **0.902** |
| Faithfulness | 0.822 | 0.947 | **0.943** |
| Citation Precision (macro) | 0.763 | 0.948 | **0.928** |
| Citation Recall (macro) | 0.798 | 0.928 | **0.910** |
| Abstention (OOD) | 0.690 | 0.910 | **0.905** |
| Recall@10 | 0.667 | 0.930 | **0.912** |
| End-to-end p95 (≤ 5 s) | 4.92 s | 7.31 s | **3.04 s** |
| Cost per 1,000 queries (≤ $1.00) | $0.64 | $2.29 | **$0.94** |

The [independent benchmark](docs/benchmarks/independent-benchmark.md) compares complete pipelines, not chunking alone. These results predate the current generator settings.

## Tech stack

| Layer | Technologies |
|---|---|
| Frontend | React, TypeScript, Vite, Tailwind CSS |
| Backend | Python, FastAPI, LangGraph |
| Retrieval | PostgreSQL, pgvector, BM25, RRF |
| Embedding | [AITeamVN/Vietnamese_Embedding](https://huggingface.co/AITeamVN/Vietnamese_Embedding) · ONNX Runtime (CPU) |
| Models | DeepSeek, Jev via OpenRouter |
| Infrastructure | Docker, Nginx, Cloudflare Tunnel, GitHub Actions |

## Documentation (Vietnamese)

[Architecture](ARCHITECTURE.md) · [Local setup](CONTEXT.md) · [Design decisions](docs/adr/)

**Author:** Phan Tấn Tài ([tontide1](https://github.com/tontide1))
