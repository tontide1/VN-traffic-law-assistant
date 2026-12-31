# Vietnam Traffic Law AI Platform

[English](README.md) · **Tiếng Việt**

Đồ án tốt nghiệp về trợ lý tra cứu luật giao thông đường bộ Việt Nam. Người dùng có thể đối chiếu câu trả lời với văn bản gốc. Quản trị viên có thể theo dõi thay đổi pháp luật và điều tra phản hồi.

<details>
<summary><strong>Giải Nhất Poster Luận văn tốt nghiệp</strong> · Bộ môn Khoa học Dữ liệu, IUH</summary>

<img src="docs/awards/top1-thesis-IUH-DS-K18.jpg" alt="Giải Nhất Poster Luận văn tốt nghiệp — Bộ môn Khoa học Dữ liệu, IUH" width="560" />

</details>

**[Xem video giới thiệu trên YouTube](https://youtu.be/FrAa14QQRGY)**

[![Xem video giới thiệu trên YouTube](https://i.ytimg.com/vi/FrAa14QQRGY/mqdefault.jpg)](https://youtu.be/FrAa14QQRGY)

## Tính năng chính

| Tính năng | Chức năng |
|---|---|
| **Provision Chunking** `NEW` | Mỗi đoạn giữ ngữ cảnh của cấp cha. Khi truy hồi, hệ thống theo liên kết pháp lý để tìm sửa đổi và nhận diện điều khoản bị bãi bỏ. |
| **Hỏi đáp pháp luật** | Hỏi tiếp trong cùng hội thoại và mở nguyên văn Điều, Khoản, Điểm làm căn cứ. |
| **Truy hồi lai** | Gộp thứ hạng tìm kiếm từ khóa và ngữ nghĩa bằng RRF, sau đó xếp hạng lại. |
| **Kiểm tra trích dẫn** | Đối chiếu nhận định và số liệu với căn cứ. Sinh lại một lần, rồi từ chối nếu vẫn còn lỗi nghiêm trọng. |
| **MCP** | Tra cứu cùng kho luật từ ChatGPT hoặc Claude qua OAuth 2.1. |
| **Theo dõi hiệu lực** | Kiểm tra từng văn bản hoặc đặt lịch rà soát sửa đổi, bãi bỏ. |
| **Admin Copilot** | Điều tra phản hồi người dùng và xem xét tác vụ trước khi phê duyệt. |

## Kiến trúc hệ thống

### Đóng góp chính: Provision Chunking

Đọc riêng **điểm h**, ta biết hành vi vi phạm nhưng chưa biết ai bị phạt và mức phạt bao nhiêu. Đoạn trích giữ lời dẫn của **Điều 6** và **Khoản 5** để trả lời cả hai câu hỏi. Khi truy hồi, hệ thống lần theo quan hệ sửa đổi để đối chiếu hiệu lực.

![Nghị định 168/2024/NĐ-CP → Điều 6 → Khoản 5 → Điểm h. Recall@10 tăng từ 64,8% lên 84,9% trên 400 câu hỏi trước khi xếp hạng lại.](docs/diagrams/chunking.vi.png)

### Quy trình RAG

![Lập chỉ mục ngoại tuyến, truy hồi, đối chiếu hiệu lực, sinh câu trả lời và kiểm trích dẫn](RAG-PIPELINE.png)

### Web Chat, MCP và Web Admin

![Chat và MCP qua Cloudflare Tunnel đến Nginx. Admin chỉ truy cập cục bộ. FastAPI kết nối PostgreSQL, dịch vụ embedding và OpenRouter.](docs/diagrams/system.vi.png)

## So sánh kiến trúc

**G2** tăng 0,160 điểm Answer Correctness so với RAG mặc định. GraphRAG đạt điểm cao hơn ở cả sáu chỉ số chất lượng nhưng vượt cả giới hạn độ trễ lẫn chi phí.

| Độ đo | G0 · RAG mặc định | G1 · GraphRAG | G2 · Provision RAG |
|---|---:|---:|---:|
| Answer Correctness (macro) | 0,742 | 0,918 | **0,902** |
| Faithfulness | 0,822 | 0,947 | **0,943** |
| Citation Precision (macro) | 0,763 | 0,948 | **0,928** |
| Citation Recall (macro) | 0,798 | 0,928 | **0,910** |
| Abstention (OOD) | 0,690 | 0,910 | **0,905** |
| Recall@10 | 0,667 | 0,930 | **0,912** |
| End-to-end p95 (≤ 5 s) | 4,92 s | 7,31 s | **3,04 s** |
| Chi phí / 1.000 câu (≤ $1,00) | $0,64 | $2,29 | **$0,94** |

[Báo cáo độc lập](docs/benchmarks/independent-benchmark.md) so sánh toàn bộ hệ thống, không đo riêng tác động của cách cắt đoạn. Kết quả được ghi nhận trước khi thay đổi cấu hình mô hình sinh câu trả lời.

## Công nghệ

| Thành phần | Công nghệ |
|---|---|
| Frontend | React, TypeScript, Vite, Tailwind CSS |
| Backend | Python, FastAPI, LangGraph |
| Truy hồi | PostgreSQL, pgvector, BM25, RRF |
| Embedding | [AITeamVN/Vietnamese_Embedding](https://huggingface.co/AITeamVN/Vietnamese_Embedding) · ONNX Runtime (CPU) |
| Mô hình | DeepSeek, Jev qua OpenRouter |
| Hạ tầng | Docker, Nginx, Cloudflare Tunnel, GitHub Actions |

## Tài liệu

[Kiến trúc](ARCHITECTURE.md) · [Khởi chạy cục bộ](CONTEXT.md) · [Quyết định kiến trúc](docs/adr/)

**Tác giả:** Phan Tấn Tài ([tontide1](https://github.com/tontide1))
