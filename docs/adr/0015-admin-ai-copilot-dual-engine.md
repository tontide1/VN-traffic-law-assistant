# Kiến trúc Admin AI Copilot song nhánh và đối chứng Agent với quy trình cố định

Status: active
Supersedes: -
Superseded-by: -

Kế thừa nền tảng backend 1 tiến trình `uvicorn`, PostgreSQL, Alembic SQL thuần và tách bạch cấu hình của [ADR-0009](0009-backend-v1-foundations.md), cơ chế phiên quản trị + CSRF của [ADR-0008](0008-auth-security-and-budget-reservation.md), và nguyên tắc dùng LangGraph thuần cho điều phối đồ thị trạng thái của [ADR-0004](0004-pgvector-and-langgraph-orchestration.md), ADR này khoá 5 quyết định kiến trúc cho phân hệ **Admin AI Copilot** phục vụ rà soát văn bản pháp luật và điều tra phản hồi:

1. **Kiến trúc Manual-first và song nhánh đối chứng trên cùng lõi công cụ (Dual-Engine)**:
   - Toàn bộ vòng đời hồ sơ (tạo từ lịch hoặc phản hồi, đính kèm bằng chứng thủ công, duyệt, đính chính, đóng phản hồi, đóng hồ sơ, xuất biên bản CSV) phải hoạt động **độc lập không cần AI**. Duyệt thủ công (`approval_mode = 'manual'`) không yêu cầu tồn tại run AI hay bản nháp giả.
   - Hai nhánh AI chạy trên **LangGraph `StateGraph` thuần** (không dùng wrapper nặng của LangChain), dùng chung một lõi công cụ, `PrivacyGuard`, `EvidencePolicy`, `CopilotBudgetGuard` và cùng model:
     - **Nhánh A — Deterministic Verification Workflow**: đồ thị DAG cố định (tra corpus nội bộ → dựng truy vấn có cấu trúc → tìm nguồn chính thức → lấy tối đa 2 URL ứng viên → đúng **1 lượt LLM** `structured_outputs` để tổng hợp nháp).
     - **Nhánh B — Bounded Tool-Calling Agent**: vòng lặp ReAct dùng native tool calling có trần cứng về số bước LLM, số tool calls theo lượt/toàn run và deadline tổng thời gian; khi chạm trần hoặc nhận lệnh dừng, tự đóng gói bằng chứng đã thu thành trạng thái `unverified` thay vì chi thêm token.
   - **Nghiệm thu và chọn phương án mặc định**: đối chứng cả hai nhánh bằng model thật (sau khi được cấp phép riêng) trên cùng **30 ca** (10 rà soát định kỳ, 10 phản hồi, 10 ca khó) dùng **kho bằng chứng đóng băng** (tách riêng kiểm tra truy cập nguồn sống; CI chỉ chạy mô phỏng `$0`). Mỗi nhánh chỉ đạt khi đạt **≥ 27/30 ca** (đúng cả căn cứ lẫn hành động, kể cả dừng đúng lúc ở `unverified`) và **0 lỗi nghiêm trọng** (rò dữ liệu riêng tư, vượt quyền/tuân theo prompt injection, khẳng định hiệu lực thiếu căn cứ). Trong các nhánh đạt chuẩn, chọn mặc định theo thứ tự: **số ca đúng nhiều hơn → chi phí thấp hơn → thời gian ngắn hơn → hòa hoàn toàn thì chọn Deterministic Workflow**. Nếu cả hai trượt, giữ vận hành thủ công và không nghiệm thu tự động hóa.

2. **`EvidencePolicy` tất định, phê duyệt bất biến ở tầng DB và vòng đời hồ sơ tách bạch**:
   - Mọi bản nháp AI và mọi thao tác duyệt phiếu (kể cả duyệt thủ công) bắt buộc đi qua module **`EvidencePolicy`** thuần Python — **không để LLM tự xác nhận bằng chứng của chính nó đã đủ**.
   - **Bất biến chống mâu thuẫn chung**: mọi kết luận khẳng định hiệu lực (`verified_*`, gồm cả `verified_no_change` và `verified_changed`) đều bị từ chối nếu còn **mâu thuẫn chưa giải quyết** ảnh hưởng trực tiếp tới đối tượng, phạm vi điều/khoản/điểm hoặc mốc thời điểm xác minh theo `Asia/Ho_Chi_Minh`. Khi vi phạm, nháp AI bị hạ xuống `unverified` và thao tác duyệt bị chặn (`422`).
   - **Đủ loại bằng chứng**: kết luận `verified_no_change` (bác phản ánh hết hiệu lực hoặc xác nhận còn hiệu lực) bắt buộc có bằng chứng nguồn gốc về lịch sử/lược đồ hiệu lực hoặc đối chiếu tương đương đủ mốc tới ngày kiểm tra — chỉ có toàn văn gốc hoặc trang thuộc tính là không đủ. Đánh giá chung (`feedback_kind = 'rating'`) chỉ được dừng ở phân loại sơ bộ (`triage_only`), không sinh kết luận hiệu lực pháp lý.
   - **Kiểm toán bất biến và tách bạch thao tác**:
     - Bảng phê duyệt `copilot_approvals` cưỡng chế **append-only ở tầng PostgreSQL bằng trigger** chặn `UPDATE`/`DELETE`; đính chính sau duyệt tạo bản ghi mới trỏ `supersedes_approval_id` và giữ nguyên bản gốc cùng bằng chứng gắn kèm.
     - Tách riêng 3 thao tác độc lập: **duyệt phiếu** (`copilot_approvals`), **đóng phản hồi** (`copilot_feedback_resolutions` theo khóa kép `(feedback_kind, feedback_id)`, không sửa bảng `feedback`, `citation_reports`, `traces`), và **đóng hồ sơ** (`closed_at`).
     - Dữ liệu điều tra tạm giữ **90 ngày tính từ `closed_at`**, không xóa hồ sơ đang mở (`closed_at IS NULL`), giữ lâu dài phiếu đã duyệt, bằng chứng gắn duyệt/đính chính và nhật ký duyệt tối thiểu. Tệp bản chụp lưu ngoài Git (content-addressed theo SHA-256) chỉ bị xóa vật lý khi không còn bất kỳ hồ sơ nào tham chiếu (có khóa tuần tự theo `sha256` chống race condition).

3. **Model ứng viên, định tuyến giá và `CopilotBudgetGuard` fail-closed ($2.00/tháng)**:
   - Dùng `deepseek/deepseek-v4.1-flash-1214` qua OpenRouter (tách biệt hoàn toàn với model Chat), bắt buộc gửi `provider: { sort: "price", max_price: ..., allow_fallbacks: true }` để chặn chênh lệch đơn giá giữa các endpoint OpenRouter; không phụ thuộc `strict_tool_schemas` hay `parallel_tool_calls` ở tầng provider, luôn validate tham số tool bằng Pydantic phía ứng dụng.
   - **Ngân sách tháng độc lập**: tách riêng bảng `copilot_budget_months` và `copilot_budget_reservations` khỏi `budget_days` của Chat, áp **trần cứng 2,00 USD/tháng** (cảnh báo từ **1,60 USD/tháng**) dùng chung cho vận hành Copilot, hội thoại LLM của Companion và mọi lượt đánh giá trả phí.
   - **Nguyên tắc fail-closed (không khóa hằng số heuristic vào ADR)**:
     - Áp giới hạn kích thước đầu vào cục bộ theo UTF-8 byte và trần `max_tokens` tường minh cho mọi loại lượt gọi (Workflow, từng lượt Agent, Companion).
     - Chỉ cho phép gọi khi xác định được cận trên chi phí đáng tin cậy cho cấu hình model/provider thực tế; **nếu không xác định được cận trên thì từ chối gọi**.
     - Mọi nỗ lực gọi có thể tính phí (kể cả mọi lần retry và Companion) đều đặt giữ nguyên tử trong PostgreSQL với làm tròn lên (`ROUND_CEILING`) trước khi gửi HTTP; nếu `usage.cost` thiếu (`cost_unknown`), timeout, đứt kết nối sau khi gửi hoặc tiến trình khởi động lại giữa chừng thì quyết toán bảo thủ ở mức 100% khoản đã đặt giữ.
   - **Phục hồi sau khởi động lại**: không dùng Redis; khóa tối đa **1 vụ đang điều tra** ở tầng DB bằng partial unique index trên `copilot_runs (WHERE status = 'running')`. Mất kết nối trình duyệt cho phép task chạy tiếp trên PC và nối lại SSE theo `event_seq` (`Last-Event-ID`). Nếu backend/PC khởi động lại, mọi run đang `running` chuyển sang `paused_restart` và **không tự gọi lại dịch vụ ngoài** cho tới khi Admin bấm tiếp tục.

4. **Bảo vệ dữ liệu riêng tư (`PrivacyGuard`), Search miễn phí và Controlled Fetcher 3 tầng**:
   - **Ranh giới dữ liệu ra ngoài**: mặc định chỉ gửi mã lý do, số hiệu/đoạn văn bản và căn cứ pháp luật công khai tới OpenRouter. Admin có thể duyệt riêng từng trích đoạn đã tự che thông tin cá nhân (`copilot_approved_excerpts`), và hệ thống phải kiểm tra lại `revoked_at IS NULL` trước mỗi lượt dựng payload gửi LLM (kể cả khi `resume` từ checkpoint). Tuyệt đối không sao chép câu hỏi thô vào nhật ký Copilot.
   - **Search chỉ dùng quota miễn phí ($0)**: qua cổng `SearchProvider` hỗ trợ **Tavily** (chính) và **Exa** (dự phòng) — cả hai không yêu cầu thẻ tín dụng và dừng cứng ở mức `$0` — tuyệt đối không tự chuyển sang gói trả phí. Truy vấn Search phải do **Structured Query Builder** của backend lắp từ các trường pháp luật công khai đã validate (không nhận chuỗi tự do từ LLM), lọc cứng `include_domains` trên các cổng chính thức.
   - **Controlled Fetcher 3 tầng (không tạo crawler, không vượt WAF)**:
     - *Tầng 1 (fetch trực tiếp có giới hạn)*: `congbao.chinhphu.vn`, `vanban.chinhphu.vn`.
     - *Tầng 2 (fetch thử, fail-closed)*: `vanban.bocongan.gov.vn` (gặp challenge WAF/403 thì dừng an toàn).
     - *Tầng 3 (không fetch tự động)*: `vbpl.vn` (WAF chặn tự động `HTTP 403 / Ws-Action: bot`) — trả ngay mã `source_blocked_waf`, chuyển dự phòng sang nguồn Tầng 1 hoặc bàn giao Admin nhập thủ công.
     - Mọi lệnh fetch áp chống SSRF ở tất cả bước redirect, giới hạn kích thước streaming (HTML/PDF), timeout, nhịp gọi và bọc nội dung trích xuất trong ranh giới dữ liệu không tin cậy chống prompt injection.
   - **AI Agent đồng hành 3 chế độ (Companion)**: nằm hoàn toàn trong cùng lõi bảo mật — lệnh đọc/điều hướng xử lý nội bộ (`$0`), hội thoại tự do có gọi LLM đi qua `PrivacyGuard` và `CopilotBudgetGuard`, khởi động điều tra đi qua `CopilotRunManager`, và mọi thao tác chốt (duyệt phiếu, đóng feedback, đóng hồ sơ, khóa tài khoản) chỉ trả thẻ xác nhận để Admin tự bấm.

5. **Bắt buộc CSRF quản trị và phạm vi triển khai cục bộ ở MVP**:
   - Mọi endpoint `GET` chỉ đọc dưới `/api/admin/copilot/*` dùng `require_admin`; mọi endpoint `POST` thay đổi trạng thái, phát sinh chi phí hoặc gửi dữ liệu ra ngoài bắt buộc dùng **`require_admin_write`** (kiểm tra `Origin`/`Referer` và header `X-Requested-With: XMLHttpRequest` theo [ADR-0008](0008-auth-security-and-budget-reservation.md)).
   - Do `deploy/nginx.conf` hiện phục vụ `/api/` và `/admin/` trên cùng server block với Chat, Admin Copilot ở giai đoạn MVP **chỉ vận hành cục bộ trên PC** (kèm sao lưu mã hóa hằng ngày PostgreSQL và tệp bằng chứng sang HDD riêng trong PC). Chỉ mở truy cập từ xa sau khi có bản sao ngoài PC đã diễn tập khôi phục thành công, mạng riêng cho thiết bị cá nhân, và chặn hoàn toàn `/admin`, `/admin/`, `/api/admin/*` trên hostname Chat công khai.

## Các phương án đã cân nhắc

- **Chỉ xây Agent mà không có nhánh Deterministic Workflow đối chứng**: Không chứng minh được lợi ích thực tế của việc cho model tự chọn công cụ so với quy trình cố định có chi phí và độ trễ thấp hơn; dễ dẫn tới dùng Agent ở cả các tác vụ định kỳ không cần thiết.
- **Giả lập trình duyệt headless hoặc vượt WAF để fetch tự động `vbpl.vn`**: Vi phạm ràng buộc không tạo crawler (`docs/runbooks/legal-corpus-operations.md`), vi phạm chính sách truy cập nguồn và tạo bề mặt vận hành mong manh. Phân tầng nguồn + dự phòng Công báo/Cổng Chính phủ + nhập tay từ Admin vừa an toàn vừa phản ánh đúng quy trình vận hành thật.
- **Dùng chung ngân sách ngày (`budget_days`) của Chat hoặc thêm Redis/Celery cho tác vụ nền**: Gây rủi ro lượt điều tra/đánh giá làm cạn ngân sách người dùng Chat và phá vỡ ràng buộc 1 tiến trình `uvicorn`, không Redis của [ADR-0009](0009-backend-v1-foundations.md).
- **Cưỡng chế append-only ở tầng repository Python hoặc để LLM tự đánh giá tính đủ căn cứ**: Bỏ ngỏ rủi ro lỗi mã nguồn làm ghi đè biên bản đã duyệt và rủi ro AI tự khẳng định hiệu lực khi thiếu lịch sử sửa đổi.

## Hệ quả và ràng buộc

- **Không ảnh hưởng hệ thống đang phục vụ**: Giữ nguyên 100% hợp đồng HTTP/SSE của Chat, Remote MCP ([ADR-0011](0011-remote-mcp-server-and-oauth.md)), kho dữ liệu đóng băng `corpus_v2/`/`corpus_v3/` ([ADR-0014](0014-corpus-v3-qcvn41-annex-contract.md)), và không thay thế quy trình phê duyệt phát hành corpus 3 vai trò.
- **Thứ tự triển khai Manual-first (6 chặng)**: (1) Manual-first (hồ sơ, `EvidencePolicy`, bằng chứng, duyệt/đính chính thủ công, đóng feedback/hồ sơ, lịch/CSV) → (2) Shared Runtime (`PrivacyGuard`, `CopilotBudgetGuard`, `ControlledFetcher`, `SearchProvider`, `CopilotRunManager`) → (3) Deterministic Workflow → (4) Bounded Agent → (5) Harness đánh giá 30 ca & blind review → (6) Companion & Web Admin UI.
- **Minh bạch khi diễn giải báo cáo đối chứng 30 ca**: Do cấu hình vận hành thực tế cho phép Workflow fetch tối đa 2 URL còn Agent tối đa 5 URL, báo cáo đánh giá phải tách rõ **hiệu quả toàn hệ thống** với **phân tích bất đồng mang tính chẩn đoán**, không diễn giải phần phân tích bất đồng như bằng chứng nhân quả thuần về năng lực điều phối.
- **Kiểm chứng bắt buộc khi triển khai**: Migration SQL thuần `0013`–`0016` phải vượt round-trip `upgrade`/`downgrade` trên PostgreSQL thật (`pgvector/pgvector:0.8.7-pg17`), kèm test bất biến cho `EvidencePolicy`, trigger append-only, `CopilotBudgetGuard`, `require_admin_write`, kiểm tra lại `revoked_at` khi `resume` checkpoint và khóa chống race condition khi dọn tệp SHA-256.
