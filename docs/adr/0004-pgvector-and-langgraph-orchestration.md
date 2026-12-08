# Dùng PostgreSQL + pgvector và LangGraph không kèm wrapper nặng của LangChain

Status: active
Supersedes: -
Superseded-by: -

Chúng ta lưu trữ văn bản, điều khoản, chunk, vector 1024 chiều, quan hệ pháp lý, hội thoại (kèm `payload.events` để replay), tài khoản, cấu hình mã hoá và `traces` JSONB trong một instance PostgreSQL duy nhất có `pgvector` (qua pool async `psycopg`), đồng thời điều phối đường ống trực tuyến bằng `LangGraph` nhưng giữ nguyên lời gọi `httpx`, `psycopg` và BM25 thuần Python bên trong các node thay cho các wrapper `LangChain` (`BaseRetriever`, `LCEL`, `ChatOpenAI`). Với 3.190 chunk (~13 MB float32), `pgvector` thực hiện **quét cosine chính xác** mà không cần tạo sớm chỉ mục HNSW/IVFFlat (< 5 ms trên CPU với recall 100%), trong khi `LangGraph` vẫn giữ được đồ thị trạng thái chuẩn để mở rộng agentic về sau mà không đánh mất quyền kiểm soát chi tiết trường billing của OpenRouter hay API `typesafe/jev-1.14`.

## Các phương án đã cân nhắc

- **Qdrant độc lập (như bản vẽ cũ trong `RAG-PIPELINE.svg`)**: Tách biệt tốt ở quy mô lớn, nhưng tăng thêm container và RAM trên máy chủ CPU-first chỉ cho 13 MB vector.
- **Async Python generator thuần thay cho `LangGraph`**: Nhẹ hơn một chút cho pipeline gần như tuyến tính với 1 vòng lặp retry, nhưng mất khả năng trực quan hoá state-graph và mở rộng tool-calling đa bước sau này.
- **Full stack `LangChain` (`BaseRetriever`, `LCEL`, `ChatOpenAI`)**: Che khuất các trường usage/cost đặc thù của OpenRouter, cơ chế nạp API key động theo từng lượt từ DB, và lời gọi Decisions API của `typesafe/jev-1.14`.

## Hệ quả và ràng buộc

- Bọc `pgvector` sau một port `VectorStore` để có thể chuyển sang HNSW hoặc Qdrant nếu quy mô kho vượt ~50.000 chunk trong tương lai.
- Các node của `LangGraph` phải ánh xạ tường minh sang cả sự kiện SSE của frontend (`analyzing`, `retrieving`, `evidence`, `generating`, `checking`) và key `detail.ms` của trace quản trị (`analyzer`, `retrieval`, `jev`, `generator`, `check`, `generator_retry`, `check_retry`).
- Vì `LangGraph` nằm giữa FastAPI SSE và các lời gọi `httpx`, bắt buộc phải có integration test kiểm chứng việc hủy task ngay lập tức và ngắt request OpenRouter khi client đóng kết nối hoặc bấm "Dừng tạo".
- Phục vụ tìm kiếm hội thoại không dấu (`/api/conversations?q=`), định nghĩa hàm SQL `IMMUTABLE` `replace(unaccent(lower(s)), 'đ', 'd')` đánh index `pg_trgm` để kết quả phía server khớp với hàm `foldVietnamese` trong `frontend/src/lib/search.ts`.
