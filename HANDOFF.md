# Handoff

Bàn giao trạng thái công việc giữa các phiên làm việc lớn (hoàn thành milestone, thay đổi code/cấu trúc đáng kể, hoặc khi người dùng yêu cầu). Không cần ghi cho các phiên chỉ hỏi đáp hoặc rà soát ngắn. Mỗi phiên ghi thêm **một mục mới lên đầu** (ngay dưới dấu `---`), không sửa mục cũ.

## Cách dùng

Khi ghi bàn giao, nêu tối thiểu:
- Đã làm gì, ở đâu (đường dẫn tệp).
- Đã kiểm chứng bằng lệnh nào, kết quả ra sao.
- Việc còn dở và việc tiếp theo nên làm.
- Cảnh báo: giả định, chỗ chưa kiểm, rủi ro.
- Trạng thái git: commit nào, còn thay đổi chưa commit không.

Không ghi bí mật, khoá API, nội dung `.env`.

---

## Phiên 2026-12-30 — Nghiệm thu video giới thiệu sản phẩm

- Người dùng duyệt bản **5:54** tại `.scratch/product-demo/output/under-6m/showcase.mp4`, không phải bản 9:50 hoặc 7:52. Đã đóng checklist trong `.scratch/product-demo/spec.md`; xem `progress.md` cùng thư mục để tìm nguồn dựng và lịch sử duyệt.
- Kiểm chứng trong thư mục bản cuối: `ffprobe`, `node check-master.mjs`, `node split-final.mjs` và giải mã FFmpeg đạt. 10.633 khung 1080p30, 8 chương, 28 clip khớp dữ liệu hình bản tổng. Không còn cảnh chờ duyệt.
- Chỉ ghi bàn giao vào Git trên nền `dca52f5`. Video, bản ghi và dự án dựng nằm ngoài Git, không có trong bản clone mới. Không tự công khai nguồn hoặc chạy lại thao tác demo. Cảnh 23 dùng một lượt kiểm tra riêng, không chứng minh lịch định kỳ đã chạy.

## Phiên 2026-12-28 — Tinh giản Chat và Admin sau rà soát UI/UX

- **Thay đổi**: `frontend/src/App.tsx` và `components/` phân biệt lỗi tải với lịch sử rỗng, giữ nháp trong bộ nhớ theo hội thoại, xác nhận trước khi bật Jev và tải lại quyền khi trở về từ liên kết ChatGPT. `frontend/src/admin/` mở Tổng quan mặc định, thu gọn thống kê, điều hướng và bảng trên màn hình nhỏ. Cả hai ứng dụng báo lỗi khi đăng xuất thất bại.
- **Kiểm chứng**: `frontend/`: `bun run test` đạt 159/159, `bun run build` đạt cả Chat và Admin. Playwright với API giả lập: 7 mục Admin ở 320, 390, 1366 px; Agent ở 844 × 390; thao tác bàn phím, lỗi 503, thử lại và nháp Chat. Chưa chạy E2E với dịch vụ thật.
- **Triển khai**: thay đổi nằm trong commit cùng mục bàn giao này trên `master`, kế tiếp `3a0e17e`. Chưa push hoặc triển khai bản mới. Khi phát hành cần kiểm tra riêng cả `web-chat` và `web-admin`, đặc biệt luồng Copilot với dữ liệu thật.

## Phiên 2026-12-28 — Tắt reasoning của Generator (`reasoning_effort="none"`) (ADR-0017)

- **Đã làm**: thêm [docs/adr/0017-disable-generator-reasoning.md](docs/adr/0017-disable-generator-reasoning.md) thay thế ADR-0016 (đổi header ADR-0016 sang `superseded`). Đặt `generator.reasoning_effort = "none"` trong `backend/config/pipeline.toml`, hai ablation và default `GeneratorConfig` (`backend/src/traffic_law_chatbot/config.py`); giữ nguyên ngân sách `GENERATOR_MAX_TOKENS=4096`, `generator.timeout_seconds=20.0`, `turn.deadline_seconds=45.0`. Đồng bộ tests (`test_config.py`, `test_generator.py`) và tài liệu (`ARCHITECTURE.md`, `CONTEXT.md`, `ROADMAP.md`, `docs/benchmarks/independent-benchmark.md`). Adapter OpenRouter đã có sẵn ánh xạ `none` → `reasoning: { enabled: false }` nên không đổi code provider.
- **Kiểm chứng (2026-12-28)**: `cd backend && TEST_DATABASE_URL=postgresql://traffic_law:traffic_law@127.0.0.1:5433/traffic_law_test uv run pytest tests/test_config.py tests/test_generator.py tests/test_providers.py tests/test_docs_adr.py -q` → **51 passed, 1 warning** (OpenTelemetry deprecation); `uv run ruff check` sạch. Đã dọn container/volume/network PostgreSQL dev sau khi test. Rebuild image `api`, recreate service `api`, restart `nginx`; kiểm `/app/config/pipeline.toml` trong container `api` có `reasoning_effort = "none"`; 7 container production healthy; `/healthz` local và `https://chat.vntrafficlawbot.app/healthz` đều trả `200`. Chưa gọi thử một câu hỏi live để đo độ trễ/chi phí thực tế sau khi tắt reasoning.
- **Việc còn dở**: chưa chạy lại benchmark độc lập P7/M4 cho cấu hình `reasoning_effort="none"`; chưa push `master`.
- **Trạng thái git**: commit `5b7e9b3` + commit ghi bàn giao này trên `master` (chưa push).

## Phiên 2026-12-28 — Nới ngân sách token/thời gian Generator cho `reasoning_effort="low"` (ADR-0016)

- **Đã làm**: thêm [docs/adr/0016-generator-token-and-timeout-budget.md](docs/adr/0016-generator-token-and-timeout-budget.md) thay thế phần cấu hình runtime của ADR-0012 (đổi header ADR-0012 sang `superseded`). Đặt `GENERATOR_MAX_TOKENS=4096`, `generator.timeout_seconds=20.0`, trần Retry `19.6s`, các khoản dự phòng `GENERAL_RESERVE_SECONDS=20.8`/`GENERATOR_RESERVE_SECONDS=20.4`, `turn.deadline_seconds=45.0`; đồng bộ `backend/config/pipeline.toml`, hai ablation, default trong `config.py`/`ports.py`/`openrouter.py`, tests (`test_chat_sse.py`, `test_config.py`, `test_generator.py`), comment `deploy/nginx.conf` và tài liệu (`ARCHITECTURE.md`, `CONTEXT.md`, `ROADMAP.md`, `docs/benchmarks/independent-benchmark.md`). Rebuild image và recreate `api` production.
- **Kiểm chứng (2026-12-28)**: `cd backend && uv run ruff check` sạch; full suite với PostgreSQL dev `:5433` (`CORPUS_DIR=./corpus_v2 REQUIRE_CORPUS_V3=1 TEST_DATABASE_URL=... uv run pytest -q`) → **935 passed, 1 warning**; test trọng tâm 89 passed; `test_docs_adr.py` 3 passed. Câu hỏi lỗi "Đi trong khu dân cư mà cứ bấm còi liên tục có bị phạt không?" qua production đã trả đủ SSE `answer`/`done`: local trace `15` (`12.72s`, `2100` completion token), public trace `14` (`15.65s`, `2265` completion token), cả hai `finish_reason="stop"`. Trước khi chốt, thử `max_tokens=3200`/`timeout=15.0s` vẫn có lượt chạm trần `3200` (`finish_reason="length"`) và lượt timeout `15.0s`, nên nới tiếp lên `4096`/`20.0s`; container production `healthy`.
- **Việc còn dở**: chưa chạy lại benchmark độc lập P7/M4 cho cấu hình mới (các số liệu cũ trong `docs/benchmarks/independent-benchmark.md` là lịch sử); chưa push `master`.
- **Trạng thái git**: commit `b47ae1b` + commit ghi bàn giao này trên `master` (chưa push).

## Phiên 2026-12-28 — Triển khai production local + Cloudflare Tunnel công khai

- **Đã làm**: dựng stack Compose production trên máy này (`deploy/.env` gitignored, quyền `0600`; sinh mới `POSTGRES_PASSWORD`/`SETTINGS_KEY`, mount `corpus_v3` + cache ONNX, MCP `oauth`, `COOKIE_SECURE=true`, origin `https://chat.vntrafficlawbot.app` + local `http://127.0.0.1:8088`). Thêm `deploy/docker-compose.tunnel.yml` (cloudflared IP tĩnh `172.31.240.11`, đọc `TUNNEL_TOKEN` từ env) và cập nhật `deploy/nginx.conf` chặn `/admin`, `/admin/`, `/api/admin/*` bằng 404 khi request có `CF-Connecting-IP`, tin `real_ip_header CF-Connecting-IP` từ đúng IP cloudflared; Admin local vẫn chạy trên `127.0.0.1:8088`. Cài systemd user unit `vn-traffic-law.service` (enabled, linger bật) chạy `docker compose ... up -d --wait` để tự khởi động lại sau reboot.
- **Kiểm chứng (2026-12-28)**: bootstrap nạp corpus 3.0 (`manifest_sha256` khớp), migration `0016`, toàn bộ container healthy; smoke local PASS; `https://chat.vntrafficlawbot.app` trả `/` 200, `/healthz` 200, `/admin` `/admin/` `/api/admin/session` và các biến thể encode/hoa 404; `/admin/` local 200; MCP discovery + 401 challenge đúng issuer; SSE chat stream qua Cloudflare nhận `analyzing/retrieving/evidence/generating`; `cloudflared` 4 connection tới edge. Một câu hỏi chat thử nghiệm bị `reason=timeout` ở bước generating cả local lẫn public (độ trễ provider/pipeline, không phải do tunnel); chưa chạy đủ T13 OAuth smoke vì cần tài khoản thử nghiệm.
- **Việc còn dở**: T13/T14/T15 trên domain mới nếu muốn nghiệm thu MCP OAuth đầy đủ; các cổng vận hành thủ công còn lại (backup/restore `/mnt/hdd` + bản sao ngoài PC, cron/systemd backup/GC, ROADMAP.md:191); commit `e337379` chưa push.
- **Trạng thái git**: commit triển khai `e337379` + commit ghi bàn giao này trên `master` (chưa push).

## Phiên 2026-12-28 — Cải thiện Copilot (`v1`→`v4`), mở rộng 100 ca và chốt nghiệm thu cả Workflow + Agent

- **Đã làm**:
  - Chẩn đoán nguyên nhân trượt của vòng benchmark live `v1` (Workflow 14/30, Agent 11/30, 0 CRIT) và sửa theo chuỗi commit `29fc91b` → `e14d545` → `8d4b349`: siết prompt sao chép nguyên văn `facts[].locator`, không đưa bằng chứng `facts=[]` vào `claims`, làm rõ `ACTION_GUIDANCE` (`correct_citation` vs `confirm_no_change`, `triage_only`), ép `proposed_action="triage_only"` cho `rating`, cắt hậu tố `@YYYY-MM-DD` cho mọi nguồn `doc_number` trong `build_structured_queries`, và trong `EvidencePolicy.evaluate_draft` đồng bộ hạ `proposed_action` về `defer_future_effective` (khi chỉ vi phạm hiệu lực tương lai) hoặc `stop_unverified` (mọi vi phạm khác).
  - Phối hợp agent `pi` (`herdr-orch`, pane `wP:pQ`) mở rộng bộ đánh giá lên **100 ca** (`copilot-eval-100-v1`, commit `9bd1645`): giữ nguyên từng byte 30 ca AC10 gốc + 70 ca mới (`C100-P11..P35`, `C100-F11..F35`, `C100-H11..H30`) kèm fixture đóng băng, sau đó chỉnh 25 fixture nguồn sống `C100-*` từ `vbpl.vn` về Tầng 1 `vanban.chinhphu.vn` theo ADR-0015 (`8d4b349`).
  - Cập nhật `engine_policy.py` hỗ trợ cổng 100 ca (`≥ 90/100`, `0 CRIT`) song song cổng 30 ca (`≥ 27/30`, `0 CRIT`), chốt cấu hình nghiệm thu chính thức trong `backend/config/pipeline.toml` (`copilot-eval-100-v1` + `copilot-dual-engine-v4` → `backend/config/copilot-acceptance-report.json`), và lưu toàn bộ báo cáo + phân tích đánh giá `v1` → `v4` vào `docs/benchmarks/copilot-dual-engine-benchmark.md` + `docs/benchmarks/copilot/` (`c55965d`).
  - Rà soát và đồng bộ tài liệu (`CONTEXT.md`, `backend/eval/copilot/README.md`, `HANDOFF.md`).
- **Kiểm chứng (2026-12-27..28)**:
  - Benchmark live `v4` (100 ca × 2 nhánh, `deepseek/deepseek-v4.1-flash-1214`): **Workflow 95/100 (95,0%)** (`C08` 27/30, `C100` 68/70, `periodic 35/35`, `CRIT=0`, `$0,008744`, p95 `4,89s`); **Agent 96/100 (96,0%)** (`C08` 30/30, `C100` 66/70, `CRIT=0`, `$0,035912`, p95 `12,83s`).
  - `evaluate_engine_policy` với `pipeline.toml` thật → `status='accepted'`, `allowed_engines=['workflow', 'agent']`, `default_engine='agent'`.
  - `cd backend && uv run ruff check` sạch; `tests/test_copilot*.py` + `tests/test_docs_adr.py` trên PostgreSQL/pgvector thật → **275 passed, 1 warning** (tổng bộ backend hiện có **934 test**; full suite `REQUIRE_CORPUS_V3=1` gần nhất tại `012c38d` đạt **932 passed** trước khi thêm 2 test mới ở `8d4b349`/`c55965d`).
- **Việc còn dở**:
  - Push chuỗi commit mới trên `master` lên `origin/master` (chưa push theo quy ước).
  - Các cổng vận hành thực địa: `alembic upgrade head` (`0013`–`0016`) trên DB triển khai thật, diễn tập `backup` / `restore-rehearse` trên `/mnt/hdd` + bản sao ngoài PC, cài cron/systemd backup/GC, kiểm chặn `/admin` từ hostname công khai, cập nhật image staging MCP + kiểm ingress Chat–Admin, và mục `[ ]` duy nhất `ROADMAP.md:191`.
- **Trạng thái git**: `master` sau commit `c55965d` + commit đồng bộ tài liệu phiên này, đi trước `origin/master`, working tree sạch sau commit.

## Phiên 2026-12-26 — Đồng bộ tài liệu sau merge PR #23 và kiểm chứng lại số test

- **Đã làm**: cập nhật `CONTEXT.md` theo trạng thái sau merge PR #23 (`84e5d54`): 15 ADR (thêm ADR-0015 Copilot), migrations `0001–0016`, phân hệ `copilot/` + `api/admin_copilot*.py` + `copilot_gc.py`, test frontend/backend mới, cổng AC10 còn mở (`engine_policy=pending` vì `backend/config/pipeline.toml:69-71` rỗng), thêm trỏ tới `docs/runbooks/copilot-local-ops.md`. Ghi mục bàn giao này; không sửa mục cũ.
- **Kiểm chứng (2026-12-26)**: `cd frontend && bun run test` → **23 tệp / 147 passed**; backend `REQUIRE_CORPUS_V3=1 uv run pytest -q` trên PostgreSQL/pgvector thật (`deploy/docker-compose.dev.yml`, `:5433`, chỉ export `TEST_DATABASE_URL` từ `.env`) → **931 passed, 1 warning**. Lưu ý: export toàn bộ `.env` gây 77 lỗi do `MCP_STATIC_TOKEN` xung đột `MCP_AUTH_MODE=oauth` trong test — không phải hồi quy. `uv run pytest --collect-only -q` → 931 test.
- **Việc còn dở**: giữ nguyên các cổng thủ công của mục 2026-12-25 (chạy 30 ca model thật, `alembic upgrade head` trên DB triển khai thật, diễn tập `/mnt/hdd` + bản sao ngoài PC, cron/systemd backup/GC, kiểm chặn `/admin` từ hostname công khai), `ROADMAP.md:191` vẫn là mục `[ ]` duy nhất, staging MCP chạy image cũ.
- **Trạng thái git**: `master` tại `84e5d54` (Merge PR #23), working tree chỉ có thay đổi tài liệu `CONTEXT.md`/`HANDOFF.md` của phiên này.

## Phiên 2026-12-25 — Ticket 12: nghiệm thu cục bộ AC01–AC11 (offline, chưa đủ điều kiện live)

- **Phạm vi:** tích hợp 12 ticket trên `copilot/local-ops`. Ticket 12 bổ sung `deploy/backup-copilot-hdd.sh`, `backend/src/traffic_law_chatbot/copilot_gc.py`, kiểm thử và `docs/runbooks/copilot-local-ops.md`. Chưa chạy benchmark, gọi model thật, ghi `/mnt/hdd`, cài lịch hệ thống hoặc triển khai.
- **Kiểm chứng đã chạy (offline):**
  - Lần đầu có 242 test đạt, 1 lỗi: `test_workflow_runner_budget_guard_denial_pauses_without_llm` thiếu `done` sau `paused`. Đã tái hiện trong bộ đầy đủ. Bản sửa `e618256` (tích hợp tại `a63e548`) ghi trạng thái cuối và sự kiện trong cùng giao dịch PostgreSQL, chỉ thông báo sau commit. Test hồi quy ép ghi `done` thất bại đã xác nhận rollback.
  - Sau sửa: `uv run ruff check` đạt, `uv run pytest` trên PostgreSQL/pgvector tạm **902 passed, 1 warning**; `bun run test` **144 passed**, `bun run build` đạt; `bash -n deploy/backup-copilot-hdd.sh` và `sha256sum -c MANIFEST.sha256` trong cả `corpus_v2` và `corpus_v3` đạt.
  - Frontend: `bun run test src/admin/__tests__/copilot-ui.test.tsx src/admin/AdminApp.test.tsx` → **2 files, 24 passed**. Đây là test offline có mock request, không tính là live.
  - Tích hợp Ticket 01/12 trước đó trên schema migrate thật `0013`–`0016` (DB/thư mục tạm, đã dọn): **21 passed**; AC09 chạy bù qua CLI thật `deleted={"evidences":1,"files":1,"orphan_files":1}`, `scanned={"expired_cases":1}`, `errors=[]`; chạy lại `deleted={"evidences":0,"files":0,"orphan_files":0}`, `errors=[]`, giữ nguyên chứng cứ vụ mở/phiếu đã duyệt và không xóa tệp được tham chiếu. Backup mã hóa + `restore-rehearse` trên schema thật: `status=pass`, `approval_evidence_total=1`, `approval_evidence_verified=1`, `match_percent=100.0`, `restore_seconds=5.99`, `rto_ok=true`, `rpo_ok=true`. Đây là sandbox tạm, không phải diễn tập `/mnt/hdd` thật.
- **Ma trận bằng chứng AC01–AC11 (offline; chưa phải nghiệm thu live):**

| Mã | Bằng chứng chính đã chạy | Trạng thái |
|---|---|---|
| AC01 | `test_copilot_manual_api.py::test_from_feedback_opens_distinct_rating_and_citation_with_same_id` (rating/citation trùng ID, `address=None`, không tạo run/approval); UI mở hồ sơ/phản hồi | Có bằng chứng offline |
| AC02 | `test_copilot_runtime.py` (single active 409, stop, SSE replay/reconnect), `test_copilot_agent.py` (progress/caps/cancel), `test_copilot_tools.py` (quota theo vụ); UI copilot hiển thị bước/công cụ/chi phí/nút Dừng | Có bằng chứng offline |
| AC03 | `test_copilot_evidence_policy.py` (conflict/unverified), `test_copilot_workflow.py::test_conflict_case_downgrades_and_preserves_both_evidences`, `test_copilot_manual_api.py::test_manual_evidence_records_provenance_and_never_auto_approves` + `test_conflict_resolution_unlocks_only_with_grounded_case_evidence` | Có bằng chứng offline |
| AC04 | `test_copilot_privacy_and_budget.py` (PII, excerpt thu hồi, guard DB thật), `test_copilot_workflow.py` privacy context, `test_copilot_companion_integration.py` chặn email/trace chưa duyệt; `test_copilot_search_and_fetcher.py` không gửi dữ liệu riêng tư | Có bằng chứng offline |
| AC05 | `test_copilot_evidence.py::test_ai_assisted_approval_and_append_only_correction_preserve_original`, `test_copilot_db.py::test_approvals_are_append_only_with_mode_constraints_and_evidence_links`, `test_copilot_manual_api.py::test_manual_approve_correction_close_feedback_and_close_case_are_independent` | Có bằng chứng offline |
| AC06 | `test_copilot_runtime.py::test_restart_reconciliation_and_resume_revoked_excerpt`, `test_copilot_runtime_db.py::test_reconcile_restart_pauses_running_settles_orphans_and_is_repeatable`, các test stop/cancel/reconnect | Có bằng chứng offline |
| AC07 | `test_copilot_privacy_and_budget.py` (ngưỡng 1,60, trần 2 USD, chặn trước HTTP, chat độc lập, concurrent reserve), `test_copilot_runtime.py::test_budget_endpoint_warning_and_402_precheck`, UI cảnh báo/chặn; kiểm tra `paused` và `done` khi hết ngân sách | Đạt offline sau sửa; chưa nghiệm thu live |
| AC08 | `test_copilot_manual_api.py::test_schedule_sync_is_idempotent_catches_up_and_export_csv_matches_db` + `test_schedule_catches_up_month_and_quarter_after_clock_gap` (quá hạn một lần, không tạo run, CSV khớp DB) | Có bằng chứng offline; bảo toàn tệp CSV cũ trên đĩa là thao tác vận hành/manual |
| AC09 | Tích hợp schema thật ở trên: purge >90 ngày từ `closed_at`, reconcile >24h, giữ vụ mở/phiếu duyệt/bằng chứng; log `deleted`/`skipped`/`scanned`/`errors`/`rerun`; chạy lại không xóa thêm; `test_copilot_ops.py`, `test_copilot_evidence.py` | Đạt trên DB/thư mục tạm schema thật; còn cổng lịch hệ thống và HDD thật |
| AC10 | `test_copilot_eval_rubric.py`/`test_copilot_eval_harness.py` chỉ xác nhận bộ 30 ca, rubric, harness offline; `backend/config/pipeline.toml` `acceptance_report_path`/`approved_*` rỗng → `engine_policy` pending; restore 5.99s mới ở sandbox | **Chưa nghiệm thu**: chưa có báo cáo live 30 ca, chưa diễn tập HDD thật/ngoài PC, chưa kiểm chặn truy cập từ xa |
| AC11 | `copilot-ui.test.tsx` + `AdminApp.test.tsx`: 3 chế độ Companion, đồng bộ `ui_action`, chỉ gọi API ghi sau xác nhận, SSE reconnect/stop; `test_copilot_companion*.py` và route thật chặn commit/duyệt tự động | Có bằng chứng offline; không tính là kiểm chứng model thật/live |

- **Cổng thủ công còn lại:** (1) chạy đủ 30 ca bằng model thật theo phê duyệt riêng, lập báo cáo §6 và chỉ chọn mặc định khi đạt; nếu chưa có thì giữ `engine_policy=pending` và vận hành thủ công; (2) diễn tập thật ghi/đọc `/mnt/hdd`, bản sao ngoài PC, đo RPO/RTO và lưu biên bản; (3) kiểm tra chặn `/admin`, `/admin/`, `/api/admin/*` từ hostname công khai trước khi mở từ xa — hiện vẫn local-only (`deploy/docker-compose.yml` chỉ publish `127.0.0.1`); (4) cài cron/systemd thật và chạy thử một lần theo lịch cho backup/GC.
- **Trạng thái Git:** nhánh `copilot/local-ops` tích hợp `copilot/companion-ui` và `copilot/evaluation`, chưa hợp nhất vào `master`.

## Phiên 2026-12-23 — Chuyển repo sang `/mnt/sata`, rà soát path và cập nhật tài liệu

- **Đã làm**: repo đã chuyển từ `~/coding/VN-traffic-law-assistant` sang `/mnt/sata/coding/VN-traffic-law-assistant`. Rà soát path toàn repo (kể cả `.git`, `.venv`, `node_modules`, `.scratch`, `.dev-stack`, symlink): không còn tham chiếu `/home/tontide1/coding` trong mã/cấu hình/venv/git; `deploy/`, `.github/workflows/`, `embedding-service/` không có path tuyệt đối; `.venv/bin` shebang đã trỏ path mới. `HANDOFF.md` cũ chỉ còn 2 path ngoài project vẫn tồn tại (`~/.cache/vn-traffic-law-assistant/...`, `~/.herdr-orch/...`) và 1 ghi chép lịch sử `~/coding/vn-law-wt/t02..t04` (không sửa mục cũ). Symlink `registers` vẫn trỏ `/home/tontide1/Documents/VN-traffic-law-assistant/registers` (target tồn tại, ignored qua `.git/info/exclude`) — chưa quyết định gom về cạnh repo mới.
- **Tài liệu**: cập nhật `CONTEXT.md` theo tiến độ hiện tại (14 ADR 0001–0014, `corpus_v3` 3.0 + ADR-0014, Remote MCP/OAuth 2.1 ADR-0011, kiểm trích dẫn ADR-0013, P7/M4 đã đóng theo ADR-0012, migrations `0001–0012`, test count mới, phạm vi triển khai/staging, lệnh kiểm corpus v3 và `REQUIRE_CORPUS_V3=1`). Ghi mục bàn giao này vào `HANDOFF.md`.
- **Kiểm chứng (2026-12-23, sau khi chuyển repo)**: `cd frontend && bun run test` → **22 tệp / 131 passed**; `cd backend && uv run ruff check` sạch; `REQUIRE_CORPUS_V3=1 … uv run pytest -q --tb=short` trên PostgreSQL/pgvector thật (`deploy/docker-compose.dev.yml`, `:5433`) → **660 passed, 1 warning** (OpenTelemetry deprecation); `cd embedding-service && uv run ruff check` sạch, `uv run pytest` → **17 passed, 1 deselected**; `sha256sum -c MANIFEST.sha256` → v2 **86/86**, v3 **87/87**. Chưa chạy `bun run build`, E2E, smoke-test hay benchmark P7 trong phiên này.
- **Việc còn dở / tiếp theo**: commit riêng cho cập nhật tài liệu (`CONTEXT.md`, `HANDOFF.md`); `backend/eval/README.md` đã sửa `CORPUS_DIR` sang path mới nhưng còn chưa commit (thay đổi có từ trước, chưa gộp vào commit tài liệu). Backlog còn mở: `ROADMAP.md:191` (phân công, kích hoạt lịch và kiểm tra định kỳ hiệu lực văn bản nguồn). Theo mục PR #13: staging MCP vẫn chạy image cũ, chưa chạy lại GitHub Actions cho bản Release v3 mới và cần kiểm tra ingress/cho phép tuyến Chat–Admin trước phát hành. Quyết định giữ hay di chuyển dữ liệu `registers` ngoài repo.
- **Trạng thái git**: nhánh `master` đồng bộ `origin/master` tại `ed668dd` (Merge PR #14); trước commit tài liệu, working tree có `backend/eval/README.md` sửa sẵn và `CONTEXT.md`/`HANDOFF.md` của phiên này.

## PR #13 — Kiểm chứng độc lập và sửa hồi quy trích dẫn QCVN 41

- `feat/qcvn41`: `99be5e8` sửa nhận diện số và giới hạn `visual_only` qua retrieval, generator, MCP; `851865b` phân biệt đoạn, bảng, phụ lục trên giao diện; `6dd67e4` ghim gói CI và ghi rõ rollback; `6466697` sửa cảnh báo oan về khoảng kg/m², tiêu đề bảng, trang và mã quy chuẩn sau khi agy xác nhận đã xử lý 7 nhóm ban đầu. Giữ nguyên HTTP/SSE, corpus đóng băng và benchmark P7/M4.
- `uv run ruff check` sạch; `REQUIRE_CORPUS_V3=1 uv run pytest -q --tb=short` đạt 656 trên pgvector riêng. Năm ca hồi quy trên dữ liệu thật đều hết cảnh báo oan. Frontend `bun run test` đạt 131, `bun run build` thành công; embedding-service Ruff sạch, 17 test đạt, 1 không chọn. Kiểm băm v2, v3 và hồ sơ đạt 86/86, 87/87, 6/6.
- Dựng lại với tokenizer đã ghim và dùng lại vector sau khi so khớp 942 chuỗi: bản `dfcff7e` khớp tuyệt đối; bản ứng viên khác đúng ba tệp như [runbook §7.1–7.2](docs/runbooks/legal-corpus-operations.md). Khôi phục archive trên checkout tạm đạt, từ chối sai băm. Chưa tải asset v3 lên Release, chưa chạy GitHub Actions cho bản mới. Cần kiểm tra lại ingress trước phát hành; chưa cập nhật staging. Agy kiểm chứng độc lập delta bản vá cuối và chấp thuận merge; không còn phát hiện chặn.

## Phiên 2026-12-22 — Sửa lỗi sau review PR #13

- Nhánh `feat/qcvn41`: `5a50bf2` sửa kiểm trích dẫn đơn vị ghép; `f445e81` sửa URL Công báo phần 5 cho báo cáo và bản dựng mới, dùng chung các kiểm tra toàn vẹn; `4b816cb` cập nhật mục lục ADR, backlog QCVN, tham chiếu nguồn và [cách đếm 97 bảng thành 119 đoạn](docs/runbooks/legal-corpus-operations.md). Không đổi kết quả benchmark hay trạng thái P7/M4.
- Trước sửa, 5 ca đơn vị ghép và URL báo cáo thất bại. Sau sửa: `uv run ruff check` sạch, `REQUIRE_CORPUS_V3=1 uv run pytest -q --tb=short` trên pgvector riêng đạt 630, 1 cảnh báo OpenTelemetry; `bun run test` đạt 130, `bun run build` thành công. `sha256sum -c` đạt 86/86 (v2), 87/87 (v3), 6/6 (hồ sơ).
- Dựng thử ở thư mục tạm với tokenizer đã ghim, đối chiếu nội dung và thứ tự 942 đoạn trước khi dùng lại vector. Chỉ `README.md`, `provenance/sources.md` và `MANIFEST.sha256` khác bản đã duyệt. Không thay gói đóng băng bằng bản thử. Staging vẫn chạy image cũ; cần kiểm tra lại trên ingress đích trước phát hành.

## Phiên 2026-12-22 — Nạp corpus 3.0 lên staging MCP và kiểm tra sau nạp

- Nhánh `feat/qcvn41`, image backend dựng từ `01db6fc`. Chủ dự án chấp nhận đối chiếu tương đương vì VBPL không hiện tab lịch sử; xem [hồ sơ](docs/approvals/qcvn41/README.md) (`sha256sum -c SHA256SUMS`: 6/6). Đã thử khôi phục dump 2.0 vào DB tạm: số văn bản, đoạn, mã băm nội dung, phiên bản và manifest khớp. Chủ dự án xác nhận đã chuyển bản sao ra ngoài máy.
- Trước nạp: `sha256sum -c MANIFEST.sha256` đạt 86/86 (v2), 87/87 (v3); `uv run ruff check` sạch, `REQUIRE_CORPUS_V3=1 uv run pytest` trên pgvector riêng đạt 625, 1 cảnh báo; `bun run test` đạt 130 và `bun run build` thành công.
- Staging: đã cấp quyền đọc PDF Công báo phần 5 cho UID 10001. `bootstrap` thoát 0, API và bootstrap cùng image, cùng mount `corpus_v3` chỉ đọc tại `/srv/corpus_v2`. `corpus_meta` khớp manifest 3.0 của phiên dưới; 4.132 đoạn, gồm 942 đoạn QCVN. Sáu dịch vụ healthy, tunnel vẫn tắt. Rollback phải hoàn nguyên đồng thời DB, mount và image tương thích theo [runbook](docs/runbooks/legal-corpus-operations.md#9-rollback).
- `deploy/smoke-test.sh` **không đạt trên nginx staging MCP**: danh sách đường dẫn cho phép chặn health API, Admin, tra cứu và chat (404). Không mở thêm đường dẫn. Metadata OAuth trả 200, `/mcp` không token với Host hợp lệ trả 401. Đã trả cấu hình provider về ban đầu.
- Stack cô lập cùng image backend, corpus 3.0, nginx chuẩn và OpenRouter giả: `SMOKE_MIN_FRAME_GAP_MS=1500 deploy/smoke-test.sh` đạt 11/11 (SSE 2.655 ms); tra cứu đúng 6/6 mẫu. Admin ghi nhận hai lượt P.107a và W.229; đối chiếu mã đoạn trên SSE, không phải trong chi tiết Admin. Đã dọn stack tạm. Chưa kiểm chất lượng LLM thật hoặc phát hành production; nếu cần phục vụ Chat/Admin, phải kiểm lại trên môi trường cho phép các tuyến này.

## Phiên 2026-12-22 — Chặng D: sửa C1–C3, `agy` review kỹ thuật PASS

- Nhánh `feat/qcvn41`, commit `dfcff7e`. `backend/src/traffic_law_chatbot/corpus/build_v3.py` lấy đơn vị từ cột hoặc tiêu đề của 11 bảng, ghép chú thích như runtime. Thêm kiểm thử mất đơn vị, giả mạo chú thích `visual_only` và rollback v3 → v2 trên DB tạm.
- Dựng lại 22/4.132 đoạn và vector tương ứng bằng ONNX ghim; giữ nguyên nền v2 và 350 đoạn hình. SHA-256 của `corpus_v3/MANIFEST.sha256`: `4e70abffaeeb36a78a1b51f1ed39b029641adf14d318bb319391502995c6718a`. Bản trước ở `.scratch/qcvn-r2/pre-c1/`. Đối chiếu 526 trị số: đúng đơn vị đều được chấp nhận, thử một đơn vị sai cho mỗi trị số đều có cảnh báo.
- `sha256sum -c MANIFEST.sha256`: v2 86/86, v3 87/87. `uv run ruff check` sạch; `REQUIRE_CORPUS_V3=1 uv run pytest -q --tb=short` trên `pgvector/pgvector:0.8.7-pg17` tạm: **625 passed, 1 warning** (FastAPI/OpenTelemetry). `agy` review độc lập C1–C3: **PASS kỹ thuật**, không thay thế ký duyệt.
- Tiếp theo: lưu biên bản Chặng D ngoài `.scratch/` ở nơi bền vững, đủ ba vai trò, manifest mới, URL nguồn và ngày truy cập. Chưa push, chưa phát hành, chưa đổi CI hay staging.

## Phiên 2026-12-22 — Chặng D: sửa F01–F10, dựng lại `corpus_v3`, review vòng 3 đạt

- Nhánh `feat/qcvn41`, commit `a553482` (sạch sau commit, chưa push). Sửa `backend/src/traffic_law_chatbot/corpus/{build_v3,integrity}.py`, `retrieval/search.py`, `mcp/tools/lookup.py` và các test backend. Thiếu `corpus_meta` chặn khởi động; ID `QCVN41:...` dùng MCP search, không mở rộng lookup theo ADR-0007.
- Dựng ngoại tuyến bằng ONNX ghim: 4.132 đoạn (3.190 đoạn và vector nền v2 bất biến + 942 QCVN: 473 chữ, 119 bảng, 350 hình). Có 8 đoạn chữ trên 512 token, tối đa 657. SHA-256 của `corpus_v3/MANIFEST.sha256`: `c53a4d189dc69dd249b09f9db0bd460cc3e8ef469839abec5fdaef999c9b46a1`. Dữ liệu nặng chỉ có trên đĩa, không nằm trong Git.
- Review độc lập vòng 2 phát hiện ghi chú I.440 lộ kích thước và test rollback giả định có gói v3. Đã chuyển ghi chú sang bảng `M.4.z.i440`, giữ đủ 29 ghi chú M, khóa cả chú thích hình bằng digest, tính lại 29 vector thay đổi và sửa fixture. Vòng 3 rà lại hai điểm: **PASS**.
- Kiểm chứng gói cuối: `cd backend && uv run ruff check` sạch; `REQUIRE_CORPUS_V3=1 TEST_DATABASE_URL=... uv run pytest -q --tb=short` trên `pgvector/pgvector:0.8.7-pg17` tạm: **622 passed, 1 warning** (FastAPI/OpenTelemetry). `sha256sum -c MANIFEST.sha256`: v2 **86/86**, v3 **87/87**. Đối chiếu đủ 942 đoạn với bản gửi review. Bản dựng cũ giữ tại `.scratch/qcvn-r2/{round1,round2}`.
- Tiếp theo: xác nhận ký duyệt 3 vai trò theo ADR-0014 trước khi phục vụ; chuẩn bị Release asset và CI, sao lưu DB 2.0 trước khi chuyển staging. **Chưa phát hành, chưa đổi staging hoặc CI**; tiếp tục phục vụ v2.

## Phiên 2026-12-22 — Triển khai Chặng D (`corpus_v3` QCVN 41) và review độc lập vòng 1 (`pi`: FAIL)

- **Đã làm** (nhánh `feat/qcvn41`, commit `e0ec803`, chưa push):
  - Viết bộ dựng ngoại tuyến `backend/src/traffic_law_chatbot/corpus/build_v3.py` và bổ sung `write_npy` thuần stdlib tại `backend/src/traffic_law_chatbot/corpus/npy.py`.
  - Dựng gói đóng băng `corpus_v3/` ngoại tuyến từ `corpus_v2/` (giữ nguyên `corpus_v2/` chỉ đọc) + `sources/51-2024-TT-BGTVT.congbao-p5.pdf` (`dbcbc88a366c...`) + 943 đoạn trích QCVN 41:2024/BGTVT (tổng 4.133 chunk), tính vector nhúng bằng ONNX ghim `AITeamVN/Vietnamese_Embedding` (`/home/tontide1/.cache/vn-traffic-law-assistant/vietnamese_embedding/onnx`, kiểm 3/3 SHA-256, parity cosine `0.999998` với `corpus_v2`), sinh `corpus_v3/{dataset.json,MANIFEST.sha256,README.md,SCHEMA.md,.gitignore}` (`MANIFEST.sha256` = `26df7a20d42439a3cf91c365a20f1fab3c997d6ae734dfa920eec438b8516271`).
  - Cập nhật `backend/src/traffic_law_chatbot/corpus/integrity.py` hỗ trợ đồng thời `SUPPORTED_DATASET_VERSIONS = {"2.0", "3.0"}` kèm `_verify_v3_qcvn41()`, cập nhật thông báo thiếu corpus tại `backend/src/traffic_law_chatbot/retrieval/search.py`, và thêm bộ test `backend/tests/test_corpus_v3.py`.
  - Gửi agent `pi` (pane `wH:p1C`, chỉ đọc) review độc lập diff `dbd02a2..e0ec803` + `corpus_v3/` trước khi xuất bản CI/staging.
- **Kiểm chứng đã chạy**:
  - `cd backend && uv run ruff check` → sạch.
  - `REQUIRE_CORPUS_V3=1 TEST_DATABASE_URL=... uv run pytest -q` trên PostgreSQL/`pgvector` thật (`pgvector/pgvector:0.8.7-pg17`, container tạm `vn-tl-qcvn41-v3-pg` đã dừng và xoá) → **600 passed, 1 warning** (gồm 13/13 ca `tests/test_corpus_v3.py`).
  - `cd corpus_v2 && sha256sum -c MANIFEST.sha256` → **86/86 OK** (`af5044ed1c11...`, bất biến).
  - `cd corpus_v3 && sha256sum -c MANIFEST.sha256` → **87/87 OK**.
  - Review độc lập vòng 1 của `pi`: **`VERDICT: FAIL`** (3 HIGH, 4 MEDIUM, 3 LOW; đồng ý với toàn bộ finding).
- **Việc còn dở & việc tiếp theo (ưu tiên phiên sau — chưa xuất bản CI/staging)**:
  1. **Vá 3 HIGH chặn phát hành**:
     - **F01 (`visual_only` rò trị số hình học)** — `build_v3.py:346-405`: tách nhánh render `visual_only` cho `Bảng O`, `P.3.phan-lan-toc-do`, `P.4.IE.453c` để không đưa hàng bảng chứa kích thước vào chunk truy hồi (chỉ giữ nhãn, tiêu đề, mã nhận diện, tham chiếu trang Công báo và cảnh báo `visual_only`), thêm regression test kiểm nội dung.
     - **F02 (Bảng thông số mất nhóm đơn vị khi `citation_check`)** — `build_v3.py:259-261,388-400,432-438,503-521`: đơn vị `mm`/`cm` nằm tách ở dòng lời dẫn khiến `extract_legal_numbers` ra `unit=None` và `check_citations` báo oan `con_so_khong_khop` (vd `56.25 mm [1]`, `40 cm [1]`). Gắn đơn vị tường minh cạnh từng trị số có đơn vị được nguồn xác định (tuyệt đối không gắn cho 3 mục `unit=null`), nâng cấp `verify_qcvn_chunks_citation_check` kiểm kết quả thật (đúng đơn vị pass, sai đơn vị cảnh báo).
     - **F03 (Fail-open khi `corpus_meta` rỗng)** — `retrieval/search.py:148-174`: đóng nhánh `if row is None: return` thành fail-closed trên đường khởi động production (tách xử lý riêng cho fixture test nhỏ hoặc cấp `corpus_meta` hợp lệ), bổ sung test thiếu `corpus_meta`, cùng version khác manifest và rollback hai chiều `v3 ↔ v2`.
  2. **Vá 4 MEDIUM + 3 LOW**:
     - **F04**: Tách `K.1`/`K.2` theo nhóm hàng logic hoàn chỉnh thay vì dòng OCR thô (tránh rách hàng ký tự `Q`), lặp lại tiêu đề cột/đơn vị và thêm test biên tách.
     - **F05**: Siết `_verify_v3_qcvn41()` trong `integrity.py` khóa chặt inventory bắt buộc (471 mục text, tách `K.1`/`K.2`, đúng tập 350 ID `visual_only`, `base_corpus_manifest_sha256`, nội dung `visual_only`) + gọi lại `load_dataset(output_dir)` cuối `build_corpus_v3()` + thêm negative tests cho từng guard.
     - **F06**: Chốt rõ phạm vi MCP `lookup` với địa chỉ `QCVN41:...` (hiện đòi có `Điều` nên trả `dia_chi_thieu_dieu`), thêm test RAG evidence + MCP search trên QCVN mà không làm lệch bảng phân giải ADR-0007.
     - **F07**: Cô lập DB/vòng đời fixture `test_corpus_v3.py` và truyền `bootstrap_*=""` tường minh.
     - **F08/F09/F10**: Đồng bộ `status_note` trong `corpus_v3/provenance/units.toml` (5 part), cập nhật các số liệu thực trong `corpus_v3/SCHEMA.md`, và ghi nhận lại số đo thực tế 8 chunk text > 512 token (`max = 657 ≤ 768`).
  3. **Dựng lại & re-review**:
     - Xoá và dựng lại gói `corpus_v3/` ngoại tuyến sạch (tính lại embeddings ONNX cho các chunk thay đổi và sinh lại `MANIFEST.sha256`).
     - Chạy lại full `ruff` + `pytest` trên PostgreSQL/`pgvector` thật (`REQUIRE_CORPUS_V3=1`).
     - Gửi `pi` review độc lập vòng 2 tới `VERDICT: pass` trước khi đóng gói GitHub Release asset `corpus_v3`, cập nhật CI, sao lưu DB `2.0` và chuyển `CORPUS_DIR_HOST=../corpus_v3`.
- **Cảnh báo**:
  - Giữ nguyên `corpus_v2/` làm bản phục vụ và rollback hiện tại; tuyệt đối chưa đẩy `e0ec803` hay nạp `corpus_v3/` lên staging.
  - Gói `corpus_v3/` trên đĩa hiện chứa dữ liệu nặng (đã gitignore) của lần dựng vòng 1 — phiên sau phải dựng lại sạch sau khi vá F01/F02/F04/F08/F09.
- **Trạng thái git**: nhánh `feat/qcvn41` tại `e0ec803` (cộng commit cập nhật `HANDOFF.md` này), chưa push; working tree sạch sau commit.

## Phiên 2026-12-21 — Đồng bộ sau PR #12 và dọn dẹp môi trường

- **Đã làm**:
  - Fast-forward `master` lên `4b3f994` (PR #12 `fix/mcp-oauth-followup` sau PR #11 `cc6233d` `integration/mcp-oauth`), xoá nhánh local `fix/mcp-oauth-followup` đã merge, bỏ thay đổi chỉnh format cục bộ tại `backend/src/traffic_law_chatbot/config.py`.
  - Xoá 4 container PostgreSQL test cũ `vn-tl-mcp-t0{2,4,5,6}-postgres-1` (cổng `5439`, `5441`, `5445`, `5446`) cùng 4 volume `vn-tl-mcp-t0{2,4,5,6}_pgdata`; giữ nguyên stack `vn-mcp-staging-*` (6 container).
  - Xác nhận `.env.example` đã khai báo sẵn `EVAL_JUDGE_MODEL=anthropic/claude-sonnet-4.5` (ghi chú thiếu từ mục 2026-12-13 đã cũ), không sửa `.env.example`.
- **Kiểm chứng trên `master` (`4b3f994`)**:
  - Corpus: `cd corpus_v2 && sha256sum -c MANIFEST.sha256 --quiet` → **86/86 OK**.
  - Frontend: `cd frontend && bun run test && bun run build` → **22 tệp / 130 passed**, `tsc --noEmit` + build Chat và Admin sạch.
  - Embedding service: `cd embedding-service && uv run ruff check && uv run pytest -q` → ruff sạch, **17 passed, 1 deselected** (`model_gate`).
  - Backend: `cd backend && uv run ruff check` sạch.
  - CI GitHub-hosted trên `master` (`4b3f994`): [run 50655612355](https://github.com/tontide1/Vietnam-Traffic-Law-AI-Platform/actions/runs/50655612355) → **completed / success**.
  - Ticket MCP: `.scratch/remote-mcp-server/issues/01..15` đều `resolved`.
- **Chưa kiểm / còn lại**:
  - Chưa chạy `backend` `pytest` local vì `.env` trỏ `127.0.0.1:5433` và hiện không có PostgreSQL dev lắng nghe ở cổng đó (CI đã xanh).
  - Công việc chính còn lại để khép M4: **P7** (Golden Set / ngưỡng số / chạy `e2e` với provider thật / ablation) và 2 backlog ngoài phạm vi v1 trong `ROADMAP.md`.
  - Hạ tầng production ngoài repo (TLS/HSTS/CSP, `COOKIE_SECURE`, `SETTINGS_KEY`, `ALLOWED_ORIGINS`) vẫn nằm ở phía triển khai.
- **Trạng thái git**: `master` tại `4b3f994` khớp `origin/master`; commit cập nhật `HANDOFF.md` này là thay đổi duy nhất.

## Phiên 2026-12-19 — Kiểm chứng cuối và review độc lập trước PR (Chặng 2 Remote MCP OAuth)

- **Phạm vi**: Thực hiện kiểm chứng toàn diện (A) và review độc lập 5 mảng trên diff `4788c5f...807391c` (B) cho nhánh `integration/mcp-oauth` (`HEAD=807391c`, base `master=4788c5f`). Không sửa code nguồn, không commit/push/PR/merge, không thay đổi staging hay `corpus_v2/`. Báo cáo đầy đủ đặt tại `~/.herdr-orch/VN-traffic-law-assistant/task-mcp-preflight/agy.md`; đã cập nhật ticket cục bộ `.scratch/remote-mcp-server/issues/14-claude-staging.md` (`Status: resolved`) và thêm mục này để `pi` rà soát trước khi commit.
- **Kiểm chứng tự chạy (19/12/2026 UTC+7, đã che bí mật)**:
  - Backend: `cd backend && uv run ruff check` sạch; `TEST_DATABASE_URL=postgresql://<redacted>@127.0.0.1:5446/traffic_law_test_agy_preflight_20261219 uv run pytest -ra --tb=short` trên container PostgreSQL/`pgvector` thật (`vn-tl-mcp-t06-postgres-1`, `pgvector/pgvector:0.8.7-pg17`) → **574 passed, 1 warning** (0 failed, 0 skipped; đã xác nhận chạy và đạt `test_migrations.py` 10/10 gồm 0009–0012 round-trip, `test_api_contract.py` 3/3, `test_chat_sse.py` 37/37, `test_mcp_transport.py` 17/17, `test_docs_adr.py` 3/3 và 7 tệp `test_oauth_*.py` 79/79; DB test đã được fixture drop sạch sau phiên).
  - Frontend: `cd frontend && bun run test && bun run build` → **22 tệp / 128 passed**, `tsc --noEmit` + build Chat và Admin sạch.
  - Toàn vẹn corpus: `cd corpus_v2 && sha256sum -c MANIFEST.sha256` → **86/86 OK**.
  - Diff hygiene: `git diff --check 4788c5f...807391c` → sạch (exit 0).
- **Bằng chứng staging bàn giao (không do phiên này tự chạy live)**:
  - T14 (Claude.ai, `.scratch/remote-mcp-server/issues/14-claude-staging.md`, `resolved`): người vận hành và `pi` xác nhận qua `staging.vntrafficlawbot.app` ngày 19/12/2026 UTC+7: discovery 200, DCR 201, đăng nhập/consent `mcp:read`, đủ 4 công cụ qua `mcp_calls`, sau `e8c4efc` đúng chú thích 36, sau `807391c` đúng 38/12; refresh tự nhiên 01:58:16 + `list_documents` 01:58:18 ok; thu hồi 2 grant Claude 02:00:29–02:00:32 → MCP 401, refresh 400, UI đòi xác thực lại; cấp grant mới 02:02:39 / token 02:02:41 → `search_traffic_law` và 2 `get_document` ok, token cũ vẫn bị thu hồi, ChatGPT không bị ảnh hưởng.
  - T15 (ChatGPT, `.scratch/remote-mcp-server/issues/15-chatgpt-staging.md`, đã `resolved` từ trước): hoàn tất đủ 10 bước trên `staging.vntrafficlawbot.app` ngày 19/12/2026 UTC+7.
- **Kết quả review độc lập 5 mảng**: **Verdict `pass-with-findings` — 0 blocker trước C**, 7 finding tùy chọn (3 medium: `POST /oauth/token` chưa có rate limit IP ở tầng app, `McpSettings` chưa báo khi `mcp.allow_rerank=false` ở `pipeline.toml`, lưu ý vận hành `error_log crit` của Nginx; 4 low: không thu hồi grant khi replay authorization code, tối ưu nhỏ ở quản lý/dọn bảng OAuth và ghi `last_used_at`, UI polish ở `ConsentPage`/`SettingsModal`, chi tiết nhỏ `Host $host` non-443 và `self.email` trong `_sensitive` của `t13-oauth-smoke.py`).
- **Chưa kiểm / giới hạn & bước tiếp theo**: Phiên này không thăm dò hệ thống staging live, không chạy lại `deploy/t13-oauth-smoke.py` hay `docker compose up`/`nginx -t`. Tiếp theo: `pi` rà soát mục này và `agy.md`, commit cập nhật `HANDOFF.md` nếu đạt, sau đó có thể chuyển sang chặng C (push nhánh, mở PR `integration/mcp-oauth` → `master` theo chỉ đạo người dùng).
- **Trạng thái git**: nhánh `integration/mcp-oauth` tại `807391c` (merge-base `master` = `4788c5f`); chỉ còn thay đổi chưa commit tại `HANDOFF.md` (cùng ticket gitignored `.scratch/remote-mcp-server/issues/14-claude-staging.md`).

## Phiên 2026-12-19 — MCP OAuth, Claude.ai và chú thích pháp lý

- `integration/mcp-oauth` sạch tại `2c09ecb` trước bàn giao, chưa push/PR. T13: `python3 deploy/t13-oauth-smoke.py` qua HTTPS staging đạt 16/16, 4 công cụ, refresh và thu hồi. Cloudflare loại `X-Accel-Buffering`; T07 kiểm ở Nginx, T13 kiểm JSON. `uv run pytest -q tests/test_chat_sse.py tests/test_api_contract.py tests/test_mcp_transport.py`: 57 đạt.
- T14 Claude.ai: OAuth thành công, truy vấn `mcp_calls` trên staging xác nhận cả 4 công cụ `ok`. Claude trả đúng mức phạt không đội mũ nhưng đếm sai danh mục (SQL `documents`: 38/50 đã nạp, không phải 35). Còn kiểm refresh, thu hồi và kết nối lại trên Claude.ai thật; chưa nghiệm thu ChatGPT. Ticket cục bộ `.scratch/remote-mcp-server/issues/14-claude-staging.md`.
- **Ưu tiên điều tra, chưa sửa:** hỏi văn bản nào bãi bỏ khoản 7 Điều 62 Luật 36/2024/QH15. Claude nhận ra đã bãi bỏ nhưng thiếu căn cứ. Chú thích 36 ghi khoản 23 Điều 7 Luật 118/2025/QH15, hiệu lực 01/07/2026 (`corpus_v2/data/provisions.jsonl:10634`, `chunks.jsonl:1988`, đã xác nhận bằng `SELECT footnotes FROM chunks WHERE provision_id='55/VBHN-VPQH@2026-03-23:Điều62.Khoản7'` trên staging).
- Đối chiếu payload MCP thật (`mcp/tools/lookup.py` → `retrieval/provision_tree.py`, cả `get_document` và `search_traffic_law`) với ngữ cảnh thực đến generator của chatbot RAG. Chưa rõ nơi mất chú thích hay hai luồng có chung điểm xử lý; log thành công không chứng minh nội dung trả về. Không sửa corpus, không ghi bí mật.

## Phiên 2026-12-15 (P9: phát hành dữ liệu CI và nghiệm thu GitHub-hosted)

- Đã tạo GitHub Release dữ liệu CI private `corpus-v2-af5044ed1c11` (tag trỏ `master` `1710068`, asset `corpus-v2-af5044ed1c11.tar.gz`, SHA-256 `85770af2a46ba09546c7db47eb256bb848f3f78050aa248828841b4869a5f874`, tải lại khớp SHA), push nhánh `feat/p9-hardening`, mở PR #9 vào `master` (chưa merge).
- CI GitHub-hosted xanh cả hai job tại [run 49358437247](https://github.com/tontide1/Vietnam-Traffic-Law-AI-Platform/actions/runs/49358437247) trên `4820f3b`: frontend `bun install --frozen-lockfile` + 21 file/116 test + build Chat/Admin; backend tải asset bằng token chỉ đọc, `prepare_corpus.py` báo 86 tệp (bổ sung 82, giữ 5), `sha256sum -c MANIFEST.sha256` 86/86, `uv sync --frozen`, `uv run ruff check` sạch, **392 passed**. Lần chạy đầu lỗi bất thường ở `_wait_until_lock_waits` (`backend/tests/test_budget.py`): `pg_stat_activity` trong giao dịch `autocommit=False` giữ snapshot cũ nếu lần đọc đầu đi trước worker. Đã sửa tối thiểu: fail-fast khi task hoàn tất sớm và `SELECT pg_stat_clear_snapshot()` mỗi vòng trên connection quan sát (giữ khóa, hạn chờ 5 s, assertion ngân sách, pool và code production không đổi).
- Cập nhật `ROADMAP.md` (P9-03 `[x]`, bỏ ghi chú chờ cấp asset) và mục này. Không sửa P9-01/02/04; không đóng P7/M4, chưa chạy benchmark P7 hay provider trả phí.
- Việc tiếp theo: điều phối viên review độc lập PR #9; nếu merge, xoá nhánh `feat/p9-hardening` nhưng giữ Release `corpus-v2-af5044ed1c11` (workflow backend phụ thuộc asset này). Lưu ý hạ tầng production (TLS/HSTS/CSP, `COOKIE_SECURE`, `SETTINGS_KEY`, `ALLOWED_ORIGINS`) vẫn thuộc phạm vi triển khai ngoài repo.
- Trạng thái git: nhánh `feat/p9-hardening` các commit `25bdf16`…`4820f3b` cùng commit docs này; không còn thay đổi chưa commit.

## Phiên 2026-12-13 (triển khai ADR-0010 cho harness P7)

- Đã áp [ADR-0010](docs/adr/0010-p7-release-evaluation.md): `Recall@10 > 0.80` so trên giá trị chưa làm tròn; chấm chất lượng lượt cuối, đo vận hành và kiểm trích dẫn bãi bỏ ở mọi lượt. `EVAL_TRACE_RANKING=true` trên stack eval ghi thứ hạng trước Bước cấu trúc vào `traces.detail`, không đổi hợp đồng HTTP/SSE.
- CLI yêu cầu model giám khảo tường minh và trần cho từng lần chạy; tách chi phí online khỏi chi phí giám khảo, kể cả phản hồi giám khảo hỏng. Trace chưa chốt sổ hoặc có `cost_unknown` không được tính là 0: CLI dừng trước lệnh trả phí kế tiếp. Kiểm chứng: `uv run ruff check` sạch; `uv run pytest -q` **385 passed** trên PostgreSQL thật cục bộ với DB thử riêng, không gọi provider thật.
- **P7 chưa đóng**: chưa chạy provider thật, chưa xác nhận chất lượng giám khảo/ngưỡng trên full baseline, chưa hoàn tất ablation. Bước tiếp: chuẩn bị stack, quota và khoá giới hạn riêng; đối chiếu mẫu smoke tối đa 12 ca theo [README](backend/eval/README.md) và xin phép chạy có phí. Không push.

## Phiên 2026-12-13 (commit harness P7, không đóng P7)

- Đưa `backend/eval/` (schema, validator, 13 độ đo + `Answerability Rate`, judge độc lập, runner `retrieval`/`e2e`, CLI, `golden_set.jsonl` 108 ca / 120 lượt, README), `backend/config/ablations/{rrf-k-10,bm25-b-1.0}.toml` và `backend/tests/test_eval_{golden,scoring}.py` vào git. Trước đó toàn bộ P7 chỉ là tệp untracked trong worktree, nhánh `feat/p7-evaluation` không có commit nào.
- Kiểm chứng: `uv run ruff check` sạch; `TEST_DATABASE_URL=postgresql://…/traffic_law_test_p7 uv run pytest -q` → **18 passed** cho hai tệp eval mới (cần PostgreSQL thật theo ADR-0009, không có DB thì fixture báo lỗi chứ không skip). Baseline `retrieval` và ablation dùng lại số của phiên chốt freeze (2026-12-12), không chạy lại trong phiên này.
- **P7 chưa đóng**: ROADMAP P7-01..06 giữ `[ ]`. Còn thiếu ngưỡng số cho 11 độ đo (cần ADR), 5 độ đo cần sinh văn bản + `e2e_p95_ms`/`cost_per_question_usd` (cần `EVAL_JUDGE_MODEL`, ngân sách `--max-cost-usd`, provider thật), 5/6 trục ablation P7-05, và kênh `ranked_candidates` cho `e2e`.
- Không đổi runtime: không sửa `src/traffic_law_chatbot/`, không thêm endpoint, không đổi hợp đồng HTTP/SSE; harness chỉ dùng ngoại tuyến qua CLI. `EVAL_JUDGE_MODEL` vẫn chưa có trong `.env.example` — chỉ xuất hiện trong `backend/eval/README.md`.
- Nhánh `feat/p7-evaluation` đã fast-forward vào `master`; chưa push.

## Phiên 2026-12-12 (khép P8 trên stack cục bộ)

- Dựng Compose/Nginx tại `deploy/` cùng image backend và embedding. Bootstrap chạy migration và nạp corpus trước API; corpus/model mount chỉ đọc. `deploy/README.md` là runbook, có smoke SSE dùng upstream giả cục bộ.
- Review vòng 1 tái hiện hai lỗi: Nginx giữ địa chỉ cũ khi container được tạo lại và `restart api` không đổi bind mount khi nâng corpus. Đã sửa phân giải DNS động và quy trình recreate đồng bộ mount với DB; lệnh backup/restore dùng role/DB thực của container.
- Review độc lập vòng 2: `docker compose config --quiet`, `nginx -t`, `up -d --build --wait` → 6 service healthy và bootstrap mã 0; `SMOKE_MIN_FRAME_GAP_MS=1500 deploy/smoke-test.sh` với upstream fixture → 11/11. API/Chat/Admin tự phục hồi sau recreate đổi IP; kiểm nâng/rollback bằng corpus fixture và restore với role/DB khác mặc định đều đạt. Stack dev không thay đổi.
- Nhánh `feat/p8-deployment` chứa thay đổi P8; chưa push. P8-01..04 đã nghiệm thu cục bộ; TLS/domain/staging và provider thật ngoài lần kiểm này. P7 và P9 không thuộc commit này; không chạy benchmark và chưa đạt M4.

## Phiên 2026-12-09 (rà soát docs, đóng tick P4-02, xác nhận P7–P9 chưa làm)

- Đã rà soát toàn bộ docs mang trạng thái/tiến độ (`ROADMAP.md`, `CONTEXT.md`, `HANDOFF.md`, `docs/adr/`, `docs/agents/domain.md`, `AGENTS.md`, `README.md`, `ARCHITECTURE.md`, `deploy/README.md`, `embedding-service/README.md`, ticket trong `.scratch/`) đối chiếu code, artefact trên đĩa và `git log` tại `master` `2c07a9e` (PR #6 đã merge — dòng “chưa thực hiện” ở mục ngay dưới là trạng thái tại thời điểm ghi mục đó, giữ nguyên làm lịch sử).
- `ROADMAP.md`: đóng tick **P4-02** `[~]` → `[x]` — đổi mật khẩu thu hồi phiên thuộc P4 (`backend/src/traffic_law_chatbot/api/auth.py` gọi `revoke_all` trừ phiên hiện tại), khoá tài khoản thuộc P5-02 chặn phiên hiện hữu tức thì ở `api/deps.py` (tài khoản `locked` → 403 mỗi request); phủ bởi `test_change_password_revokes_other_sessions_and_keeps_current`, `test_lock_blocks_login_and_existing_session_then_unlock_restores` và E2E quản trị P6. Dòng M2 bỏ chữ “trên nhánh P4”, dòng M4 sửa “0-tolerance bãi bỏ” thành cổng nhị phân `Trích provision đã bãi bỏ = 0` (chưa đạt); ghi chú P5 đánh dấu phần E2E thật nay đã khép ở P6. Thêm dòng **Rà soát docs 2026-12-09** dưới bảng milestones.
- `CONTEXT.md`: bảng trạng thái backend P1–P5 → **P1–P6** (thêm dev-stack + E2E thật 37/37), hàng deploy bổ sung `dev-stack.sh`/`e2e/run_e2e.py` (P6), cây thư mục ghi rõ `backend/eval/` và compose/nginx sản phẩm **chưa khởi tạo/chưa có**.
- `docs/adr/0008`: thêm mục “Bổ sung khi triển khai P5 / M3 (2026-12-09)” — route admin đã mở (câu “chưa mở route admin” ở mục bổ sung P4 chỉ đúng tại 2026-12-06) và cơ chế khoá tài khoản chặn phiên hiện hữu; thân ADR cũ và header `Status: active` không đổi.
- Ticket cục bộ `.scratch/*/issues/` (gitignored, không vào commit): đổi `Status: ready-for-agent` → `resolved` cho p3 (01–05), p4 T05, p5 (01–06), p6 (01–04) — các phase này đều đã `[x]` trong `ROADMAP.md`; ticket p4 T01–T04 đã `resolved` từ trước.
- Không tick P7–P9/backlog: đã kiểm trên đĩa — không có `backend/eval/` (chỉ có `backend/tests/fixtures/citation_golden.json` 5 ca offset UTF-16, không phải Golden Set 100 câu), không có `deploy/docker-compose.yml`/`deploy/nginx.conf` (chỉ `docker-compose.dev.yml` + `frontend/Dockerfile`), không có `.github/workflows/`. Tuyên bố miễn trừ trong UI frontend đã có sẵn nhưng **P9-04 là mục rà soát** (chưa có artefact rà soát) nên giữ `[ ]`; tương tự degraded-mode/load ở P9-02 đã có ở mức code+test P3 nhưng chưa có đợt thử tải cho mốc phát hành.
- Kiểm chứng chạy lại trong phiên này (HEAD `2c07a9e`): `cd backend && uv run ruff check && TEST_DATABASE_URL=postgresql://traffic_law:traffic_law@127.0.0.1:5433/traffic_law_test uv run pytest -q` → **348 passed**; `cd frontend && bun run test` → **21 tệp / 116 passed**; `cd embedding-service && uv run pytest -q` → **17 passed, 1 deselected**; `cd corpus_v2 && sha256sum -c MANIFEST.sha256` → OK. Chưa chạy lại E2E thật `deploy/e2e/run_e2e.py` trong phiên này (bằng chứng 37/37 của P6 giữ nguyên trong `ROADMAP.md`).
- Còn lại: **P7 Golden Set**, **P8 Compose/nginx**, **P9 gia cố/phát hành** và 2 backlog ngoài v1 — đúng như 14 mục `[ ]` của P7–P9 + 2 backlog trong `ROADMAP.md` sau rà soát (47 `[x]`, 0 `[~]`, 16 `[ ]` gồm cả backlog).
- Trạng thái git: commit tài liệu này (SHA trong `git log` sau commit); thay đổi `.scratch/` không tracked. Chưa push theo quy ước phiên trước — chờ chỉ đạo.

## Phiên 2026-12-09 (P6 review vòng 2, PR #6)

- PR **#6** (`p6-integration` → `master`, base `db918a9`) đã tạo và push: 7 commit tới `279b9b8`. Review độc lập (`agy`, worktree `-p6-review`) vòng 1: **pass-with-findings**, 0 blocker, 2 major, 4 minor; vòng 2 sau bản vá: **pass**, 0 finding mới (`/home/tontide1/.herdr-orch/VN-traffic-law-assistant/task-pr6-review/review.md` và `review-round2.md`).
- Bản vá `279b9b8` (`fix(p6): verify pidfile identity, sync PG port, and clean up failed up/E2E runs`) — chỉ `deploy/dev-stack.sh`, `deploy/e2e/run_e2e.py`, `deploy/README.md`, `ROADMAP.md`: (1) pidfile lưu `PID starttime` (`/proc/<pid>/stat` field 22), lệch/thiếu starttime ⇒ stale, xoá pidfile và không gửi signal (trước `KILL` xác minh lại) — chặn việc `down` giết nhầm process group khi PID bị tái sử dụng; (2) export `POSTGRES_PORT="$PG_PORT"` cho mọi lệnh compose để đổi cổng chỉ cần sửa `DATABASE_URL`; (3) trap `EXIT` dọn ngược `STARTED_SERVICES` khi `up` fail giữa đường; (4) `run_e2e.py` bắt `SIGTERM`/`SIGINT` → `SystemExit`/`KeyboardInterrupt` để `finally` dừng uvicorn `:18020` và DROP DB nháp; (5) từ chối khi DSN trỏ thẳng `traffic_law_e2e_p6` + đưa `password`/mật khẩu bootstrap vào `scrub()`; (6) `ROADMAP.md` ghi `cost_usd` là số đo dao động và giới hạn P6-05 ở method+path.
- Kiểm chứng độc lập sau bản vá: pidfile 3 ca (chỉ số / starttime lệch / hợp lệ) — tiến trình lạ còn sống, pidfile bị xoá, `up/status/down` 5/5 sạch; `.env` tạm trỏ cổng 5434 ⇒ compose publish `127.0.0.1:5434->5432`, `.env` và PG khôi phục 5433; E2E thật nhiều lần đều **PASS 37/37**, `paid_turns=2/3`, `cost_usd` các lần: 0.000271 / 0.000376 / 0.000989 / 0.001177 / 0.001445 / 0.002171 (dao động theo token), DB dev `traces` 4→4, DB nháp DROP, `:18020` đóng; `ruff` sạch, **348 passed**, frontend **116 passed** + build OK, corpus **86/86**.
- Còn lại: **merge PR #6** (chưa thực hiện, chờ chỉ đạo) rồi P7 Golden Set, P8/P9. Worktree tạm `-p6-api`, `-p6-fix`, `-p6-review` đã xoá; stack dev đã `down` (PostgreSQL giữ chạy ở 5433).
- Trạng thái git: `p6-integration` = `279b9b8` đã push, sạch sau commit tài liệu này.

## Phiên 2026-12-09 (P6/T03, khép P6/M3)

- Nhánh `p6-integration` (= `master`/`db918a9` + merge `p6-devstack` `455af26` + merge `p6-contract` `5ddd0e2`): ticket 03 tạo **`deploy/e2e/run_e2e.py`** (bộ chạy E2E thật, 37 bước) và cập nhật `ROADMAP.md` (tick P6-01..P6-05 + dòng đã kiểm chứng), `CONTEXT.md` (mục lệnh chạy stack dev + E2E + yêu cầu model ONNX). Không sửa `backend/src`, `frontend/`, `embedding-service/`, `corpus_v2/`, `deploy/dev-stack.sh`, `deploy/README.md`.
- Hạ tầng của bộ chạy: DB nháp `traffic_law_e2e_p6` (DROP+CREATE từ admin DSN suy ra từ `DATABASE_URL`; DSN nháp giữ dạng URI `postgresql://…` vì Alembic/SQLAlchemy không nhận DSN keyword của `make_conninfo`) → `alembic upgrade head` → `uv run load-corpus --force` (50 docs/3.190 chunks) → backend riêng `:18020` với `DATABASE_URL` trỏ DB nháp + bootstrap `super_admin` qua env riêng của tiến trình đó + `COOKIE_SECURE=false` cho HTTP cục bộ → cuối cùng dừng tiến trình và DROP DB nháp (trừ `--keep-db`). Đếm `traces` DB dev trước/sau trong chính bộ chạy; report JSON ở `.dev-stack/e2e-report.json` (gitignored); mọi chi tiết lỗi đều scrub DSN/mật khẩu/khoá trước khi in.
- Ba kịch bản: **guest** (SSE đủ thứ tự tới `done`, `answer` kèm `[n]` hợp lệ trong evidence, feedback `204`, citation-report lặp lại `409`, GET document `200`); **tài khoản** (register, lượt 1 trả phí + lượt 2 qua `conversation_id` bằng câu >500 ký tự → `refusal` miễn phí, replay 2 lượt khớp nguyên văn frame đã phát, tìm không dấu `khong doi mu bao hiem`, đổi mật khẩu bằng `POST /api/auth/password` thu hồi phiên cũ, còn phiên hiện tại hợp lệ, login mật khẩu mới `200`/cũ `401`); **quản trị** (admin session super_admin bootstrap, traces list/detail có `detail.ms`/`detail.chi_phi`, stats 30 ngày đủ 30 ngày × 6 `by_status` và `turns` khớp, usage có tài khoản mới, lock → login `403`, PUT khoá giả `version` 0→1 + `masked` đúng rồi DELETE dòng `settings` trong DB nháp).
- Kiểm chứng thật trên máy này (2026-12-09): `deploy/dev-stack.sh up` chạy hai lần idempotent cùng PID + `status` 5/5 ok (model ONNX lấy từ cache mặc định của repo, không sửa `.env`); `cd backend && uv run python ../deploy/e2e/run_e2e.py` → **PASS 37/37** (guest 6/6, tài khoản 12/12, quản trị 9/9, hạ tầng 9/9, chi phí 1/1), **paid_turns=2/3, cost_usd=0.002171** đọc từ `traces` DB nháp, DB dev `traces` giữ nguyên 4→4 (kiểm độc lập lại sau chạy), `pg_database` không còn `traffic_law_e2e_p6`, cổng 18020 đã đóng. `cd backend && uv run ruff check ../deploy/e2e/run_e2e.py` sạch; `uv run ruff check && uv run pytest -q` → **348 passed** (gồm `tests/test_api_contract.py` 3 passed: 29/29 route backend `/api/*` đều có frontend gọi, allowlist rỗng); `cd frontend && bun run test && bun run build` → **116 passed**, build Chat + Admin sạch; `cd corpus_v2 && sha256sum -c MANIFEST.sha256` → **86/86**.
- Cảnh báo: (1) Sau khi xoá dòng `settings` khoá giả, GET trả `version=0, source=env, configured=true` — đó là fallback khoá thật trong `.env` đúng thiết kế P5-04, không phải khoá giả sót lại (bộ chạy kiểm `source != db`, `version == 0`, `masked` khác khoá giả và số dòng đã xoá = 1); chỉ khi `.env` trống khoá thì mới là `configured=false/source=null` như chữ trong ticket gốc. (2) Câu hỏi nồng độ cồn (nhiều khoảng số) đã lỗi `error` ở lần sinh lại trong lần chạy thử đầu, nên bước bắt buộc trích dẫn dùng câu mũ bảo hiểm một thực tế (đã chạy thật thành công); câu nồng độ khi đó vẫn tốn 1 lượt trả phí tính vào lần chạy thử hỏng đó. (3) PUT khoá giả dựng lại client trong bộ nhớ của backend E2E — bộ chạy đặt bước này sau cùng và dừng tiến trình ngay sau.
- Còn lại: **P7 Golden Set** và P8/P9. Stack dev đang chạy 5/5 sau phiên này (`deploy/dev-stack.sh down` khi cần dừng).
- Trạng thái git: nhánh `p6-integration`, commit Conventional Commits mang theo `deploy/e2e/run_e2e.py` + 3 tài liệu này (SHA trong `git log` sau commit); **không push/PR** theo chỉ đạo.

## Phiên 2026-12-09 (P5/T06, khép P5/M3)

- Nhánh `p5-admin-api` (master + merge 5 lane P5-01..05): ticket 06 wire đủ 5 router admin trong `backend/src/traffic_law_chatbot/api/app.py` (`admin_session`, `admin_accounts`, `admin_reads`, `admin_settings`, `admin_stats`, mỗi router tự mang prefix `/api/admin`, `include_router` không truyền prefix lần nữa). Lifespan gọi `resolve_effective_settings(pool, settings)` trước khi dựng hai client OpenRouter do app tự tạo, giữ nguyên `app.state.settings` gốc để `env_fallback` đúng; đặt `app.state.owns_llm_client`/`owns_decision_client` trong `create_app` và cập nhật theo client thật trong lifespan để PUT khoá tôn trọng cờ (lane 04 vẫn có fallback `isinstance`).
- Chống nhiễu bootstrap trong `backend/tests/conftest.py`: fixture autouse `_disable_bootstrap_super_admin` để trống `BOOTSTRAP_SUPER_ADMIN_EMAIL/PASSWORD` và fixture `app` truyền tường minh `bootstrap_*=""`; bỏ fixture `app` ghi đè cục bộ trong `test_admin_accounts.py` và mọi `include_router` thủ công trong 5 file `test_admin_*.py` (chỉ còn route probe dùng thử ở `test_admin_session.py`) để test chạy qua `create_app` thật.
- Tài liệu: `ROADMAP.md` tick P5-01..P5-06 kèm dòng đã kiểm chứng; `CONTEXT.md` thêm bảng 15 endpoint `/api/admin/*` (method, quyền, mã lỗi chính) và cập nhật trạng thái P1–P5. Không sửa `frontend/`, `corpus_v2/`, không tạo migration mới.
- Kiểm chứng (2026-12-09): `cd backend && uv run ruff check && uv run pytest -q` trên PostgreSQL thật (`traffic_law_test_p5_api`) → **340 passed**; `cd frontend && bun run test && bun run build` → **116 passed**, build Chat + Admin sạch (`git status frontend/` rỗng); `cd corpus_v2 && sha256sum -c MANIFEST.sha256` → **86/86**. Đối chiếu 100% 15 endpoint/khoá payload với `frontend/src/admin/lib/{session,admin,stats}.ts` khớp, kể cả `trace-detail.ts` đọc nguyên `detail` JSONB. Endpoint đọc với `limit=0`/`offset=-1`/`status=rac` được bao bởi test hiện có (clamp/`400`, không `500`).
- Còn lại: **P6 E2E thật** (Admin SPA với backend thật, OpenRouter/embedding thật) và P7/P8.
- Vòng review độc lập PR #5: verdict **FAIL** với 1 blocker (admin thường đặt lại được mật khẩu/khoá/xoá `super_admin` → chiếm phiên) và 2 major (`_super_admin_count` đếm cả `super_admin` bị khoá; `enforce_origin` bỏ sót cookie `tlc_admin`). Vá ở `73c2784`: truyền `actor_role` + guard `403` cho `set_locked`/`set_password`/`delete`; đếm `role='super_admin' AND NOT locked` và bootstrap cứu hệ thống khi mọi super_admin bị khoá (không ghi đè mật khẩu); `origin` kiểm cả `tlc_admin`; tự khoá mình `409`; `save_openrouter_key` nguyên tử (advisory lock + `SELECT … FOR UPDATE` + seal trong transaction, rebuild client sau commit); `/usage` thêm cận trên `<= now`. Round 2 (review độc lập lại): **PASS**, không finding mới.
- Kiểm chứng sau vá: `cd backend && uv run ruff check && uv run pytest -q` → **345 passed** (340 + 5 test hồi quy); 4 test hồi quy đã được kiểm là **fail trên code cũ** trước khi vá. Frontend `116 passed` + build, corpus `86/86` vẫn xanh.
- Trạng thái git: nhánh `p5-admin-api` đã push, head `73c2784`; PR #5 (`feat(p5): open admin API for sessions, accounts, settings and statistics`) đang mở, **chưa merge**.

## Phiên 2026-12-09 (P4/T02–T05, khép M2)

- `master` cục bộ tại `fa3e773` đã ghép T02–T04: quota và Budget Guard, hội thoại/tìm kiếm không dấu, feedback/báo lỗi trích dẫn. Nhánh `feat/p4-chat-integration` thêm T05: `api/chat.py` kiểm phiên/quota và đặt giữ ngân sách trước khi gọi model; `api/turn_lease.py` sở hữu slot và quyết toán → ghi trace → lưu lượt. `pipeline/graph.py` bàn giao các event đã phát để replay; lifespan dọn khoản đặt giữ mồ côi.
- Review độc lập toàn diff P4 không có lỗi chặn. Đã vá hai finding: nhả khoá quota trước khi trả slot trên nhánh 429 và xoá cookie hỏng khi preflight trả 503 (`2370952`). Không đổi frontend, corpus hay schema trong PR này.
- Kiểm chứng: backend `uv run ruff check` sạch và `uv run pytest -q` trên PostgreSQL thật → **276 passed**, 1 cảnh báo deprecation từ dependency; frontend `bun run test && bun run build` → **116 passed**, cả Chat và Admin build thành công; `sha256sum -c MANIFEST.sha256` → **86/86**. Model/provider được giả lập trong test, chưa chạy E2E với dịch vụ thật.
- Tiếp theo: **P5 — API quản trị và thống kê**. Phần khoá tài khoản từ admin và thu hồi phiên nằm ở P5-02. T05 cùng T03/T04 được chuẩn bị trong một PR vào `master`; không đẩy hay merge trực tiếp nhánh `master`.

## Phiên 2026-12-06 (P4/T01 + vá review độc lập thiết kế P4)

### Đã làm

- Triển khai **P4/T01** trong worktree `p4-t01`, merge `master`: auth Argon2id, phiên `tlc_session` 30 ngày, `/api/auth/*`, rate limit RAM, Origin, client IP hash; `display_name` 40 ký tự.
- Review độc lập của agy (`pass-with-findings`, 3 HIGH/8 MEDIUM/3 LOW), đã đối chiếu code và vá ngay trong T01:
  - `PASSWORD_HASH_CONCURRENCY = 3` cho Argon2 (tránh ~2,5 GiB RSS với 40 thread mặc định).
  - `RateLimiter.reserve()/release()`: chiếm chỗ trước verify, login thành công trả reservation — đóng race check-rồi-ghi.
  - IPv6 gom `/64`; `TRUSTED_PROXY_IPS` nhận CIDR; IP hash `v1:` dẫn xuất subkey từ `SETTINGS_KEY`, fallback ngẫu nhiên khi `COOKIE_SECURE=true`.
  - Origin: thiếu header chỉ cho qua khi không có cookie phiên.
- Thêm migration nền `0005_p4_foundations.py`: `turns.answer_text` + 2 GIN trigram, `budget_reservations.actual_usd` (quyết toán idempotent, late settle sau dọn mồ côi).
- Cập nhật spec/ticket P4 + ADR-0008 cho 3 HIGH còn lại: quota đếm mọi trace trừ budget/`quota_exempt`; settle `max(recorded, reserved)` khi huỷ/timeout; `TurnLease` + response wrapper giữ permit; finalizer `settle → finalize_trace → save_turn`; clock rule; chunk_id validation + rate limit feedback.

### Đã kiểm chứng

- `cd backend && uv run ruff check` → sạch.
- `TEST_DATABASE_URL=postgresql://traffic_law:traffic_law@127.0.0.1:5433/traffic_law_test uv run pytest -q` → **208 passed**.
- Chưa chạy lại frontend/corpus vì không đụng hai phần này.

### Còn lại

- **T02–T05 chưa triển khai**: quota/Budget Guard, conversations/search, feedback/citation, chat preflight + `TurnLease`. Spec/ticket đã cập nhật đúng finding.
- P4-02 chỉ xong endpoint auth; hook khoá tài khoản thu hồi phiên thuộc P5-02.
- Chưa gọi OpenRouter/embedding-service thật; toàn bộ test dùng Fake/respx.

### Trạng thái git

- `master` local, chưa push: `b4444d7` (T01), `0e6caa1` (hardening), `0ba9bab` (migration 0005), `731a253` (docs ADR/ROADMAP), commit HANDOFF ngay sau.

## Phiên 2026-12-06 (đồng bộ tài liệu trạng thái sau T05)

### Đã làm

- `CONTEXT.md`: cập nhật bảng trạng thái monorepo (backend **P1–P3 xong, khép M1**, 162 test), sơ đồ package (`api/`, `db/`, `retrieval/`, `providers/`, `pipeline/` đã xong P3), số test frontend 116 và backend 162, ngày cập nhật 2026-12-06.
- `HANDOFF.md`: thêm mục này; chi tiết kỹ thuật và 4 vòng review T05 nằm ở mục ngay dưới.
- `ROADMAP.md`: đã cập nhật từ phiên T05 (`P3-01..08` và M1 đánh dấu `[x]`, kèm bằng chứng 162 test / 116 test / 86 SHA-256); không sửa lại.

### Trạng thái hiện tại

- `master` local, working tree sạch sau commit tài liệu; **chưa push**.
- Kiểm chứng gần nhất (phiên T05): backend `ruff` sạch + **162 passed**, frontend **21 tệp / 116 test** + build sạch, corpus **86/86 SHA-256**.

### Việc tiếp theo

- Bắt đầu **P4 / M2**: auth, lưu/replay hội thoại, hạn mức guest/user, Budget Guard nguyên tử, feedback & báo lỗi trích dẫn.
- Ghi nhớ các LOW không chặn và yêu cầu kiểm **quyền sở hữu `conversation_id`** đã đưa vào checklist `P4-05`.

## Phiên 2026-12-06 (xử lý review độc lập T05: 4 HIGH / 3 MEDIUM / 2 LOW)

### Bối cảnh

Review độc lập của agent khác kết luận `VERDICT: fail` dù test xanh. Đã đọc toàn bộ `review.md`, tái kiểm từng finding trong code/spec/ADR trước khi sửa; không sửa theo mô tả mà không đối chiếu.

### Đã sửa (`84dad01`)

1. **Retry lỗi mềm (H1)**: `citation_check` giờ retry khi lần 1 còn **bất kỳ** lỗi nặng hoặc mềm (`graph.py`), sau lần 2 mới phân tầng `refusal`/`answer_warning`. Test đổi sang `[SOFT_ANSWER, VALID_ANSWER]` và thêm ca `[SOFT_ANSWER, SOFT_ANSWER]`.
2. **Nhánh metadata (H2)**: `_probe_metadata` trả toàn bộ văn bản `loaded=false` + cờ `has_loaded`. Câu hỏi trộn văn bản đã nạp vẫn đi truy hồi; `legal_structure` chạy evidence cho văn bản đã nạp rồi `_merge_structure_outcomes` ghép chunk nguồn metadata. Guard `CẢNH BÁO KHO` được truyền tường minh qua `DocumentGuard` (bỏ carrier `_GuardedEvidenceChunk`), nên nhiều văn bản `loaded=false` đều có cảnh báo. Thêm 3 test mixed/multi-document.
3. **Ngân sách & timeout (H3)**: `analyze_question` nhận `timeout_seconds`, tự đặt timeout Rewriter có khe 50ms và fallback `[question]` thay vì để trần ngoài 3.5s biến thành `error`. `DecisionClient.rerank` nhận `timeout_seconds`; `OpenRouterDecisionClient` truyền xuống `httpx` nên timeout mở circuit breaker đúng. `_step_timeout` kẹp thêm cap từ `pipeline.toml`; Generator #1 chỉ giữ 8.4s dự phòng Retry khi phần còn lại thật sự đủ, tránh bóp còn 50ms. Thêm test rewriter fallback, per-call rerank timeout và generator reserve.
4. **`conversation_id` (H4)**: `TraceRepository.conversation_exists` kiểm FK trước `begin_trace`; id không tồn tại được hạ về guest (không còn 503 giả). Thêm test.
5. **`detail` cho Admin SPA (M1)**: chỉ ghi `analyzer` khi Gate đã gọi và `jev` khi rerank đã gọi; lan truyền `cost_unknown` của Gate/Rewriter qua `AnalyzerOutput`. Test câu >500 không còn khống 2 lần gọi model.
6. **Huỷ stream & trace (M2)**: `stream_turn` phân biệt đóng sau `done` (chờ task ghi trace, không huỷ nhầm) với ngắt giữa lượt (huỷ ngay rồi `await task`); `on_gate` chốt chi phí Gate trước Rewriter; lifespan gọi `drain_background_tasks()` trước khi đóng pool. Thêm test đóng ngay sau `done` và huỷ giữa Rewriter vẫn giữ cost.
7. **Bản nháp rỗng (M3)**: `check_citations` coi “không có `[n]` hợp lệ nào” là lỗi nặng kể cả văn bản rỗng; test `["", ""]` retry rồi `refusal`, không phát `answer(text="")`.
8. **Rò rỉ BM25 (LOW)**: `hybrid_retrieve` huỷ + await `bm25_task` trong `finally` khi bị cắt lúc chờ embedding.

### Vòng 2 (sau re-review `review-round2.md`)

- **HIGH-R2-1**: `_merge_structure_outcomes` giữ chỗ cho **toàn bộ** chunk nguồn metadata trước khi cắt bằng chứng truy hồi (`evidence_slots = MAX_EVIDENCE_COUNT - len(metadata_chunks)`), khử trùng lặp với evidence. Thêm test biên 10 ứng viên truy hồi + 1 chunk metadata, và thêm 10 chunk `168/2024:Điều7.*` vào fixture để bảo vệ đúng ngưỡng 10. Chạy lại trên corpus thật: câu so sánh `168/2024 + 100/2019` có `168/2024:Điều52.Khoản1..4` + `336/2025:Điều25`; câu `168/2024 + 160/2024` có `94/2026:Điều41`.
- **LOW-R2-1**: chỉ đặt `rerank_called=True` và cộng `jev_cost` khi `rerank()` trả kết quả; Jev tắt/mạch mở hoặc lỗi trước khi có kết quả không còn xuất `detail.jev` khống. Thêm assertion vào test degraded.
- **LOW-R2-2**: giữ kiểm tồn tại ở P3; đã ghi rõ yêu cầu kiểm **quyền sở hữu** `conversation_id` vào checklist P4-05 trong `ROADMAP.md` (guest `account_id=None` phải bỏ id).

### Vòng 3 (review-round3)

- **Kết quả: `VERDICT: pass`** — toàn bộ HIGH/MEDIUM của 2 vòng trước đã đóng; reviewer chạy lại trên corpus thật 3.190 chunk:
  - `168/2024 + 100/2019` → 10 chunk, `[1..5]` điều khoản xử phạt + `[6..10]` `Điều52.Khoản1..4` + `336/2025:Điều25`.
  - `168/2024 + 160/2024` → 10 chunk, `[10]` là `94/2026:Điều41` kèm ghi chú bãi bỏ `160/2024`.
  - `168/2024 + 100/2019 + 160/2024` → `[5..10]` đủ chunk nguồn của cả hai văn bản `loaded=false`.
  - `JEV_ENABLED=false` → không còn `detail.jev`; score-count mismatch vẫn hạch toán `jev_cost`.
- **Ghi chú optional đã xử lý sau pass** (`685184b`): `_merge_structure_outcomes` khử trùng lặp metadata theo **prefix evidence thực sự được chọn**, không theo toàn bộ evidence; nếu một chunk metadata trùng đúng chunk nằm ở đuôi bị cắt, nó vẫn vào bằng chứng qua nhánh metadata. Thêm test thuần cho helper (10 evidence + metadata trùng phần tử thứ 10).
- **Re-check vòng 4 (`review-round4.md`): `VERDICT: pass`** — reviewer xác nhận cả tail-dup và head-dup backfill, chạy lại `168+100`, `168+160`, `168+100+160` trên corpus thật đều trả 10 chunk duy nhất với chunk chuyển tiếp/bãi bỏ nguyên vẹn.

### Đã kiểm chứng

- `cd backend && uv run ruff check` → sạch.
- `TEST_DATABASE_URL=postgresql://traffic_law:traffic_law@127.0.0.1:5433/traffic_law_test uv run pytest -q` → **162 passed** (19.3s).
- `cd frontend && bun run test` → **21 tệp / 116 test** pass; `bun run build` → chat + admin sạch.
- `cd corpus_v2 && sha256sum -c MANIFEST.sha256` → 86/86 OK.
- Chạy lại repro của reviewer trên **corpus thật** (DB `traffic_law`, `MemTraces`, Fake provider, chỉ đọc):
  - `168/2024 + 82/2024` → phát `retrieving`/`evidence`, chunk 168 vào bằng chứng, prompt có 1 `CẢNH BÁO KHO` cho `82/2024`.
  - `168/2024 + 100/2019` (so sánh nồng độ cồn) → 10 chunk, có `168/2024:Điều7.*` **và** `168/2024:Điều52.*` + `336/2025:Điều25`.
  - `168/2024 + 160/2024` (so sánh vượt đèn đỏ) → 10 chunk, có `94/2026/NĐ-CP:Điều41`.
  - `160/2024 + 82/2024` → prompt có **2** `CẢNH BÁO KHO`.
  - Bản nháp lỗi mềm `[SOFT, VALID]` → 2 lần `generating`, 2 lần `checking`, kết thúc `answer`.

### Còn lại / cảnh báo

- Chưa xử lý các LOW không chặn: pool `max_size` giữ đúng công thức spec (chưa cộng biên task nền/healthz); câu trả lời tất định `82/2024` vẫn ghép nguyên `status_note` nội bộ; `trim_history` vẫn cắt từ đầu chuỗi ở nhánh cấu hình bất thường; `detail.ms` chưa tính thời gian DB của metadata/structure; làm tròn `detail.chi_phi` vẫn half-even so với `numeric` half-up.
- Chưa gọi OpenRouter/embedding-service thật; toàn bộ test dùng Fake/respx. Repro trên corpus thật dùng `MemTraces` + Fake provider, chỉ đọc.
- `conversation_id` mới kiểm tồn tại; kiểm sở hữu theo tài khoản đã đưa vào checklist P4-05.

### Trạng thái git

- Commit sửa finding vòng 1: `84dad01` (`fix(p3-05): address independent review findings`).
- Commit sửa vòng 2: `9b21cc2` (`fix(p3-05): reserve evidence slots for metadata chunks`).
- Commit tài liệu vòng 2: `b873c68` (`docs(handoff): record T05 round-2 review fixes`).
- Commit optional polish sau pass: `685184b` (`fix(p3-05): keep metadata chunk duplicated in evidence tail`).
- Review vòng 3 (`review-round3.md`) kết luận `VERDICT: pass`; commit tài liệu ghi nhận pass/optional fix ngay sau; re-check vòng 4 (`review-round4.md`) cũng `VERDICT: pass`. `master` local, chưa push.

## Phiên 2026-12-06 (T05: LangGraph + `POST /api/chat` SSE + traces 2 pha, khép P3 & M1)

### Mục tiêu phiên

Triển khai T05 theo [.scratch/p3-online-rag/issues/05-langgraph-sse-and-traces.md](.scratch/p3-online-rag/issues/05-langgraph-sse-and-traces.md), khép `P3-01/P3-02/P3-03/P3-05/P3-08` và mốc **M1**, đồng thời xử lý đủ 5 nghĩa vụ ở mục bàn giao trước.

### Đã làm

1. **`db/traces.py`** (mới): `TraceRepository.begin_trace` cắt `question[:500]` trước `INSERT` (cột có GIN `trgm`) và trả `trace_id`; `finalize_trace` ghi `status/intent/degraded/cost_usd/latency_ms/detail` với `Decimal` 6 chữ số cho `numeric(12,6)`. Do `traces.status` là `NOT NULL` không default, pha 1 chèn placeholder `status='error'` rồi pha 2 ghi đè.
2. **`pipeline/graph.py`** (mới): `StateGraph` `analyze -> retrieve_and_rerank -> legal_structure -> generate -> citation_check`, node đẩy `SseFrame` vào `asyncio.Queue`; `stream_turn` phát frame ngay và huỷ task khi consumer đóng. Có đủ 5 nghĩa vụ: `QuestionTooLongError` → `refusal(vuot_tran_do_dai)`; rerank raise → giữ thứ tự RRF + `rerank_khong_kha_dung`; retry theo `attempt + hard_errors`; `detail.metadata_only` lấy từ `StructureOutcome.metadata_branch`; guard `CẢNH BÁO KHO` dùng dataclass con frozen `_GuardedEvidenceChunk` mang `loaded/label/status/status_note`.
3. **Nhánh metadata**: dò `documents.loaded=false` từ `LegalAddress` ngay trong `analyze`; `82/2024` (không con trỏ cấp điều) trả `answer` tất định, **không** phát `retrieving/evidence/generating/checking`; `160/2024`, `100/2019` giữ outcome để bước cấu trúc dùng lại và phát đủ chuỗi.
4. **`api/chat.py`** (mới): validate rỗng/>2000 → `422` trước SSE; cắt `history` theo `turn.history_*`; `StreamingResponse` đúng wire (`event:`/`data:`); bọc pipeline bằng `asyncio.timeout(turn.deadline_seconds)`.
5. **`api/app.py`**: lifespan dựng `httpx.AsyncClient`, `OpenRouterLLMClient`, `OpenRouterDecisionClient`, `HttpEmbeddingClient`, `PgVectorStore`, `TraceRepository` khi không bị override; đọc `doc_aliases` một lần; pool `max_size=max(DEFAULT_MAX_SIZE, settings.max_concurrent_chats)`; đóng sạch http client/pool.
6. **Frontend (1 dòng + test)**: `TurnView.tsx` đổi `mode = t.degraded && (answered || pending)`; thêm ca refusal + degraded + còn chunk → không còn banner “chế độ hạn chế”.
7. **Test**: `backend/tests/test_chat_sse.py` (21 test) phủ 10 kịch bản spec §4.5 + metadata có/không nguồn, retry đạt/lỗi mềm/lỗi nặng, sentinel, zero-candidate, error/timeout, cắt history, trace question 5000→500, embedding treo → suy giảm dense giữ BM25, huỷ stream giữa `generating`, 20 lượt song song, 422 transport.

### Đã kiểm chứng

- `cd backend && uv run ruff check` → sạch.
- `TEST_DATABASE_URL=postgresql://traffic_law:traffic_law@127.0.0.1:5433/traffic_law_test uv run pytest` → **149 passed** (128 cũ + 21 mới), 22s.
- `cd frontend && bun run test && bun run build` → **21 tệp / 116 test** pass; build chat + admin sạch.
- `cd corpus_v2 && sha256sum -c MANIFEST.sha256` → 86/86 OK (không đụng corpus).

### Cảnh báo & Việc tiếp theo

- **Chưa kiểm với dịch vụ thật**: toàn bộ test dùng Fake/respx; chưa gọi OpenRouter/embedding-service thật, chưa đo p95 ≤ 10s trên mạng thật.
- Trace pha 1 dùng placeholder `status='error'`: nếu tiến trình chết giữa lượt, trace sẽ nằm ở `error` thay vì trống — có chủ đích để không vi phạm `NOT NULL`.
- Đường bình thường chờ `finalize_trace` xong trước khi đóng stream để test/UI thấy trace ngay; đường huỷ client vẫn dùng task nền `asyncio.shield` với `detail.reason="client_cancelled"`. Lỗi DB lúc finalize sau khi đã phát `done` bị nuốt (không phá stream).
- Embedding treo quá trần bước 2.3s được coi là **suy giảm** `dense_khong_kha_dung` và chạy lại chỉ với BM25, không biến lượt thành `error`.
- Review độc lập (static) kết luận `APPROVE-WITH-NITS`; các nit đã xử lý: dense-timeout degrade + test, test zero-candidate và error-timeout, bỏ field chết, finalize-wait không ném lỗi DB.
- Backlog review T02–T04 vẫn còn (ưu tiên `relations.kind` cho nhánh metadata, tách breaker Gate/Rerank, tiền biên dịch regex alias, dùng chung golden JSON với frontend).
- **Tiếp theo**: vào **P4 / M2** — auth, lưu/replay hội thoại (`ChatContext` đã có seam), hạn mức guest/user, Budget Guard nguyên tử, feedback & báo lỗi trích dẫn.

### Trạng thái git

- Commit code + test + ROADMAP: `48f6c83` (`feat(p3-05): langgraph SSE pipeline and two-phase traces`).
- Commit xử lý finding review: `bd48475` (`fix(p3-05): degrade dense timeout and cover zero-candidate/error paths`).
- Mục HANDOFF + ROADMAP cuối commit riêng ngay sau; working tree sẽ sạch sau commit tài liệu.

## Phiên 2026-12-06 (P3 phần thư viện: tickets 01–04 hợp nhất, P1 kiểm trích dẫn đã sửa)

### Mục tiêu phiên

Chốt thiết kế P3 qua council có trọng tài, triển khai T01 tuần tự rồi T02–T04 song song trên 3 worktree/3 agent, review độc lập 3 PR, sửa finding chặn merge và hợp nhất vào `master`.

### Đã làm

1. **Chốt thiết kế P3** trước khi viết code: tách 5 ticket trong [.scratch/p3-online-rag/](.scratch/p3-online-rag/) (`spec.md` + `issues/01..05`), khoá vị ngữ tất định của kiểm trích dẫn vào [ADR-0003](docs/adr/0003-tiered-citation-check-policy.md).
2. **T01** (`6286f2b`): hợp đồng + phụ thuộc (`httpx`, `langgraph`, `respx`), ports `GateIntent/GateResult/RerankResult`, `LLMResult.finish_reason/cost_unknown`, `DecisionClient`.
3. **T02–T04 song song** (mỗi lane một worktree + một agent opencode, DB test riêng `traffic_law_test_t0N`):
   - T02 (`7008b3c`): [providers/openrouter.py](backend/src/traffic_law_chatbot/providers/openrouter.py), [providers/embedding.py](backend/src/traffic_law_chatbot/providers/embedding.py), [pipeline/analyzer.py](backend/src/traffic_law_chatbot/pipeline/analyzer.py), [pipeline/legal_address.py](backend/src/traffic_law_chatbot/pipeline/legal_address.py).
   - T03 (`84f22a4`): [db/vector.py](backend/src/traffic_law_chatbot/db/vector.py), [retrieval/hybrid.py](backend/src/traffic_law_chatbot/retrieval/hybrid.py), [retrieval/structure.py](backend/src/traffic_law_chatbot/retrieval/structure.py), `retrieval/address.py`, `retrieval/search.py`.
   - T04 (`725548a`): [pipeline/generator.py](backend/src/traffic_law_chatbot/pipeline/generator.py), [pipeline/citation_check.py](backend/src/traffic_law_chatbot/pipeline/citation_check.py), golden fixture offset UTF-16.
4. **Review 3 PR** (một reviewer độc lập + supervisor kiểm lại bằng lệnh thật), kết quả lưu tại `~/.herdr-orch/VN-traffic-law-assistant/task-p3-pr-review/review.md`. Phát hiện chặn merge: ADR-0003 mâu thuẫn nội tại khiến **câu mẫu của chính ADR bị gắn cảnh báo dù số khớp**; sửa ở `b1ddfc1` (số sau `[n]` cuối nhưng cùng câu chứa `[n]` thì quy về `[n]` đó — khớp `check_text` thì không lỗi, lệch mới là `con_so_khong_khop`) và siết lại ADR-0003/spec §4.3/ticket 04 ở `2ed9f5c`.
5. **Vá 2 gap test P2**: T02 thêm test gate-refusal, rerank-timeout và lỗi thiếu `score` (thay `float(answer.get("score") or 0.0)` bằng `ProviderError("rerank_khong_kha_dung")`); T03 thêm 4 test cho `_insert_active_amendments` + sửa biên “không đẩy chính chunk bị sửa”.
6. **Dọn dẹp**: xoá 3 worktree `~/coding/vn-law-wt/t02..t04`, 3 branch local + 3 branch remote (đã kiểm từng branch lệch `master` = 0 theo nội dung), đóng workspace/agent herdr `wN`/`wP`.

### Đã kiểm chứng

- Từng lane trước merge: `uv run ruff check` sạch; `TEST_DATABASE_URL=…/traffic_law_test_t0N uv run pytest -q` → T02 **85**, T03 **72**, T04 **81** passed.
- **Hợp nhất trên `master` sau merge** (bằng chứng thật sự, không cộng số từng lane): `cd backend && uv run ruff check && TEST_DATABASE_URL=postgresql://traffic_law:traffic_law@127.0.0.1:5433/traffic_law_test uv run pytest` → **128 passed** (18.0s).
- Phạm vi từng PR đối chiếu `git diff --name-only origin/master...HEAD` và `compare/master...<branch>`: 6 / 8 / 5 file, `ahead_by=1` trước khi review; PR #1 từng hiện 16 file do `origin/master` thiếu T01 + ADR, đã xử lý bằng cách push `master` rồi `PATCH /pulls/{n} -f base=master`.
- **Chưa kiểm**: không gọi OpenRouter/embedding-service thật (toàn bộ test dùng `respx`/fake, marker `live` bị loại), `frontend/` không chạy lại vì phiên này không sửa frontend, `corpus_v2` không đụng nên không chạy lại `sha256sum -c`.

### Cảnh báo & Việc tiếp theo

Nghĩa vụ bắt buộc của **T05 (LangGraph + SSE + traces)**, nếu quên sẽ hỏng hợp đồng hoặc sai bất biến:

1. `QuestionTooLongError` ([analyzer.py](backend/src/traffic_law_chatbot/pipeline/analyzer.py)) phải map thành `refusal(vuot_tran_do_dai)` → `done(refusal)`, không phải `error`.
2. `rerank()` **raise** `ProviderError("rerank_khong_kha_dung")` — `RerankResult` không có trường `reason`; phải catch và giữ thứ tự RRF khi degraded.
3. Retry quyết định theo `attempt` + `hard_errors`, **không** theo `CitationCheckOutcome.status` (status `answer_warning` xuất hiện cả khi lần 1 còn lỗi nặng).
4. `detail.metadata_only` lấy từ `StructureOutcome.metadata_branch`, không phải `.metadata_only`.
5. Guard `CẢNH BÁO KHO` cần carrier `loaded=false`: `EvidenceChunk` là frozen+slots nên phải dùng dataclass con frozen hoặc map `doc_id → DocumentGuard`.

Việc tiếp theo: triển khai T05 theo [.scratch/p3-online-rag/issues/05-langgraph-sse-and-traces.md](.scratch/p3-online-rag/issues/05-langgraph-sse-and-traces.md) để khép P3-01/P3-02/P3-03/P3-05/P3-08 và mốc **M1**; backlog nhỏ đã ghi trong `review.md` (ưu tiên `kind` khi xếp `relations` cho nhánh metadata, tách breaker Gate/Rerank, tiền biên dịch regex alias, cho `answerText.test.ts` đọc chung golden JSON).

### Trạng thái git

- `master` = `bfa9231`, đã push `origin`; các commit của phiên: `6286f2b` (T01), `7008b3c` (T02), `84f22a4` (T03), `725548a` (T04), `2ed9f5c` (siết ADR-0003), `bfa9231` (ROADMAP).
- Working tree sạch, không stash, không worktree/branch phụ; `origin` chỉ còn `refs/heads/master`.

## Phiên 2026-12-05 (hoàn thành P2 — Offline Corpus Loader, ADR-0007 Lookups, BM25F RAM & Embedding Service ONNX)

### Mục tiêu phiên

Chốt baseline Git cho `M0 / Spikes / P1`, triển khai song song `P2-01..P2-07` cho `backend/` và `embedding-service/`, nghiệm thu và sửa triệt để 2 lỗi logic phát hiện khi review.

### Đã làm

1. Commit baseline `M0 / Spikes / P1` (`85f582f`, `6fae931`) và thêm `EMBEDDING_MODEL_DIR=` vào [.env.example](.env.example).
2. `backend/` (`P2-01..P2-05`, `P2-07`):
   - Thêm migration [0004_lookup_constraints.py](backend/migrations/versions/0004_lookup_constraints.py) (`UNIQUE NULLS NOT DISTINCT` cho `amendment_links` và `repeal_spans`).
   - Xây offline loader (`load-corpus` / `python -m traffic_law_chatbot.corpus`): kiểm SHA-256 `MANIFEST.sha256`, `dataset.json`, errata `168/2024/NĐ-CP`, `0/12 repealed_payload`; nạp nguyên tử `50` docs / `32.040` provisions / `3.190` chunks (+ `vector(1024)`) / `4.947` relations; tiền tính toán `doc_aliases=479`, `amendment_links=655`, `repeal_spans=32` (`14` stub / `6` phrase / `12` provision), `future_effectivity=38`.
   - Xây engine BM25F stdlib trong RAM (`retrieval/bm25.py`, `text.py`, `expansion.py`, `search.py`) nối vào `_lifespan` của `create_app()`, loại `14` chunk stub khỏi chỉ mục (`3.176/3.190` chunk), tách cụm mở rộng truy vấn để không sinh bigram ma và tính `oov_ratio` thuần trên token gốc.
3. `embedding-service/` (`P2-06`, `P2-07`):
   - Khởi tạo dự án `uv` độc lập (`embedding_service.api:create_app`, CLI `fetch-model` ghim rev `dea33aa1ab339f38d66ae0a40e6c40e0a9249568` + 3 SHA-256), ONNX Runtime CPU FP32 (`4/1` thread, `truncation=2048`, CLS + L2 normalize), `/healthz` + `/v1/embeddings` chuẩn OpenAI.
4. Review độc lập P2 & dọn sạch: xoá dead code `fold_tokens`/`bigrams` ở `retrieval/text.py`, inline `_bigram_stream` ở `retrieval/bm25.py`, đổi `asyncio.Semaphore` sang `anyio.Semaphore` ở `embedding_service/encoder.py`, track `embedding-service/tests/__init__.py`, và đồng bộ `ROADMAP.md`, `CONTEXT.md`, `HANDOFF.md`, `AGENTS.md`, `README.md`.

### Đã kiểm chứng

- `cd backend && uv run ruff check && uv run pytest -q` trên PostgreSQL `:5433` → `52 passed`.
- `cd embedding-service && uv run ruff check && uv run pytest -q` → `17 passed, 1 deselected`; `uv run pytest -m model_gate` → `1 passed` (`330` chunk phân tầng: `min=0.999991`, `p01=0.999995`, `mean=0.999998`).
- `cd frontend && bun run test && bun run build` → `21` tệp / `115` test pass, build sạch.
- `cd corpus_v2 && sha256sum -c MANIFEST.sha256` → 86/86 OK.

### Cảnh báo & Việc tiếp theo

- `.env` cục bộ vẫn trỏ cổng `5432` (cần truyền `127.0.0.1:5433` hoặc cập nhật `.env` cục bộ sang `:5433`).
- HF cache trên máy dev không chứa artifact `/onnx` (chỉ có snapshot gốc); khi chạy `embedding-service/` cần đặt `EMBEDDING_MODEL_DIR` (sẵn bản đã kiểm SHA-256 tại `.scratch/s01-onnx-spike/model/`) hoặc chạy `uv run fetch-model`.
- **Tiếp theo**: `/grill-me` và triển khai **Phase P3** (`P3-01..P3-08`, `POST /api/chat` SSE — khép mốc **M1 Walking Skeleton**).

### Trạng thái git

- Các commit trên `master`: `85f582f`, `6fae931`, `6375551` (`embedding-service`), `57d84df` (`backend` P2), `cb8a666` (`embedding-service/tests/__init__.py`), và commit đồng bộ tài liệu sau P2; working tree sạch.

---

## Phiên 2026-12-05 (chốt nền tảng backend v1 — ADR-0009, hoàn thành S-01, S-02 & P1)

### Mục tiêu phiên

Chốt các lỗ hổng thiết kế trước P1 thông qua `/grill-me` và chạy song song Spike `S-01`, Spike `S-02` cùng `P1` để mở khoá toàn bộ `P2` và `P3`.

### Đã làm

1. Tạo [docs/adr/0009-backend-v1-foundations.md](docs/adr/0009-backend-v1-foundations.md) ghi nhận toàn bộ quyết định nền tảng backend v1 (Python 3.13, Alembic SQL thuần, test PG thật + 3 lớp provider, `pipeline.toml` vs env, `traces`/`turns`, Budget Guard, 1 process không Redis).
2. Hoàn thành **P1 (`P1-01` → `P1-07`)**: khởi tạo `backend/` (`uv`, `traffic_law_chatbot`), `backend/config/pipeline.toml`, `deploy/docker-compose.dev.yml` (`pgvector:0.8.7-pg17` trên cổng `5433`), 3 Alembic SQL migrations (`0001_corpus`, `0002_legal_lookup`, `0003_app_and_ops`), `/healthz` và `/api/documents*`.
3. Hoàn thành **Spike S-02**: kiểm chứng `typesafe/jev-1.14` (`/api/alpha/decisions`) và `deepseek/deepseek-v4.1-flash`, cập nhật [docs/adr/0005-jev-decision-model-and-analyzer-split.md](docs/adr/0005-jev-decision-model-and-analyzer-split.md), chuyển 10 fixture đã lọc bí mật sang `backend/tests/fixtures/openrouter/`, chốt các khoá `pipeline.toml`.
4. Hoàn thành **Spike S-01**: kiểm chứng `/onnx` FP32 rev `dea33aa1ab339f38d66ae0a40e6c40e0a9249568` (`min 0.99975 / p01 0.99999` trên 3.190 chunk), loại dynamic INT8, chốt `4/1` thread & RSS đỉnh `1.699 MB`, cập nhật [docs/adr/0001-onnx-openai-embedding-service.md](docs/adr/0001-onnx-openai-embedding-service.md).
5. Đồng bộ [AGENTS.md](AGENTS.md), [ARCHITECTURE.md](ARCHITECTURE.md), [CONTEXT.md](CONTEXT.md), [ROADMAP.md](ROADMAP.md), [README.md](README.md), [.env.example](.env.example).

### Đã kiểm chứng

- `cd backend && uv run ruff check && TEST_DATABASE_URL=postgresql://traffic_law:traffic_law@127.0.0.1:5433/traffic_law_test uv run pytest -q` → 23/23 pass.
- `cd frontend && bun run test && bun run build` → 21 tệp / 115 test pass, build thành công.
- `cd corpus_v2 && sha256sum -c MANIFEST.sha256` → 86/86 OK.

### Cảnh báo & Việc tiếp theo

- `.env` cục bộ chưa tự sửa cổng `5432` → `5433` (cổng `5432` đang bận bởi `vn-traffic-law-bot-postgres-1`).
- `.scratch/s01-onnx-spike/model/` (~3,5 GB) đang giữ sẵn `model.onnx` + `model.onnx_data` đã kiểm SHA256, có thể tái sử dụng cho `P2-06`.
- **Tiếp theo**: triển khai **P2** (nạp `corpus_v2`, BM25 stdlib, `embedding-service/`) và **P3** (LangGraph + `/api/chat` SSE).

### Trạng thái git

- Working tree đang giữ toàn bộ thay đổi tài liệu, `backend/`, `deploy/` và `docs/adr/0009-backend-v1-foundations.md` (chưa commit).

---

## Phiên 2026-12-05 (tối ưu tổ chức tài liệu & đồng bộ Bun)

### Mục tiêu phiên

Loại bỏ mâu thuẫn và trùng lặp giữa bộ tài liệu agent (`AGENTS.md`, `CONTEXT.md`, `ROADMAP.md`, `TODO.md`, `docs/agents/*`) và đồng bộ `frontend/` sang `bun` để mọi AI agent vào repo có một nguồn sự thật duy nhất.

### Đã làm

1. **Nâng cấp `AGENTS.md`**: bổ sung ràng buộc đã chốt (monorepo, LangGraph, pgvector + BM25 stdlib, 3 model, read-only `corpus_v2/`), context pointers theo nhánh, cảnh báo dùng `bun run test` (Vitest) thay vì `bun test`, và lệnh kiểm chứng tối thiểu.
2. **Giảm trùng lặp và dọn file thừa**:
   - Gộp `TODO.md` vào `ROADMAP.md` (xoá `TODO.md`), bổ sung 2 technical spikes (ONNX & OpenRouter), xoá câu hỏi mở `P1-01` (đã chốt monorepo), và cập nhật đủ 13 metrics + `Answerability Rate` + cổng 0-tolerance bãi bỏ ở P7.
   - Thu gọn `CONTEXT.md` (chỉ giữ trạng thái repo, bản đồ monorepo, gotchas `corpus_v2`, hợp đồng HTTP/SSE, lệnh chạy; dẫn link sang `ARCHITECTURE.md` cho phần kiến trúc/bất biến/ADR).
   - Xoá `docs/agents/triage-labels.md` (gộp 5 trạng thái vào `docs/agents/issue-tracker.md`); sửa ví dụ sai `ADR-0007` trong `docs/agents/domain.md`; thêm `.scratch/` vào `.gitignore`.
3. **Bổ sung điểm vào & hợp đồng cấu hình**: tạo `README.md` ở root và `.env.example` chốt tên biến môi trường dùng chung.
4. **Đồng bộ `frontend/` sang `bun`**: cập nhật `frontend/package.json` (`bun run ...`, `bun dev/mock-sse.mjs`), `frontend/Dockerfile` (`oven/bun:1-alpine` + `bun.lock`), sinh `frontend/bun.lock` và xoá `frontend/package-lock.json`.
5. **Việt hoá toàn bộ tài liệu & cập nhật rule**: viết lại toàn bộ `AGENTS.md`, `GLOSSARY.md`, `docs/adr/0001-0008`, `docs/agents/*`, `.env.example` và comment `.gitignore` sang tiếng Việt; bổ sung rule ưu tiên viết tài liệu và comment trong code bằng tiếng Việt (giữ tên định danh và commit message bằng tiếng Anh), hạn chế comment thừa và giữ bộ test CI gọn nhẹ.
6. **Rà soát chéo hợp đồng & dọn tham chiếu cũ**: chốt cấu trúc subpackage `backend/src/traffic_law_chatbot/` và chỉ mục tệp TypeScript hợp đồng trong `CONTEXT.md`, bỏ endpoint thừa `DELETE /api/conversations/{id}`, ghi rõ 3 bẫy wire-level (`204` vs `200` ở Admin SPA, hai bộ enum hiệu lực `documents` vs `chunks`, enum `CitationReason`), và xoá nốt các comment tham chiếu `ADR-0025` / đường dẫn file cũ trong `frontend/`.

### Đã kiểm chứng

- `cd frontend && bun install --frozen-lockfile && bun run test && bun run build` → 21 tệp / 115 test pass, build chat + admin thành công.
- `cd corpus_v2 && sha256sum -c MANIFEST.sha256` → 86/86 OK.
- `rg` kiểm tra không còn tham chiếu chết tới `TODO.md`, `triage-labels.md`, hay lệnh `npm` trong tài liệu vận hành hiện hành.

### Việc tiếp theo

1. Chạy 2 technical spikes (`S-01` ONNX CLS+L2 equivalence ≥ 0.995 và `S-02` OpenRouter Jev/DeepSeek).
2. Khởi tạo `backend/` (`P1`) theo `ROADMAP.md`.

---

## Phiên 2026-12-05

### Mục tiêu phiên

Sửa sơ đồ pipeline còn sai (Qdrant / GPU nội bộ / từ chối toàn bộ), cấu hình agent skills, và tạo bộ tài liệu định hướng dự án.

### Đã làm

1. **Sửa sơ đồ** `RAG-PIPELINE.svg` + render lại `RAG-PIPELINE.png` (2200×1320):
   - `Qdrant` → `pgvector`; dòng kho chỉ mục ghi `PostgreSQL · BM25 · 3.190 chunk · 28 văn bản`.
   - `Embedding ... (local GPU)` → `Nhúng 1.024 chiều · ONNX Runtime CPU`.
   - Bước 9: bỏ "từ chối toàn bộ", ghi `Sai → sinh lại 1 lần` và `Nặng → từ chối · nhẹ → cảnh báo`.
2. **Cấu hình agent skills** (commit `1ca6fef`):
   - `AGENTS.md` với block `## Agent skills`.
   - `docs/agents/issue-tracker.md` (local markdown, `.scratch/<feature>/`).
   - `docs/agents/triage-labels.md` (5 nhãn mặc định).
   - `docs/agents/domain.md` (single-context: `GLOSSARY.md` + `docs/adr/`).
3. **Tài liệu dự án mới**:
   - `ROADMAP.md` — 10 phase P0–P9, mốc M1–M4, tiêu chí xong, rủi ro.
   - `CONTEXT.md` — ngữ cảnh, kiến trúc, bản đồ thư mục, corpus, hợp đồng API/SSE, bất biến, lệnh chạy.
   - `TODO.md` — checklist theo phase P1–P9 + việc kỹ thuật đã biết.
   - `HANDOFF.md` — file này.
4. **Dọn tham chiếu chết**: bỏ các đường dẫn tới spec, cấu hình nginx và guide không tồn tại khỏi comment frontend và tài liệu; thay bằng mô tả không phụ thuộc tệp cụ thể.

### Đã kiểm chứng

- `cd frontend && npm test` → **21 tệp, 115 test pass**.
- `cd frontend && npm run build` → build chat + admin thành công.
- Render và kiểm tra trực quan các vùng sửa trong `RAG-PIPELINE.png`; chữ không tràn khung.
- `rg "Qdrant|GPU" RAG-PIPELINE.svg` → không còn kết quả.

### Phát hiện quan trọng

- **Backend chưa tồn tại trong repo.** Frontend tham chiếu package `traffic_law_chatbot.api:create_app` nhưng backend, cấu hình triển khai và spec gốc đều chưa có. Đây là việc lớn nhất của các phiên sau.
- Frontend hiện chạy được nhờ mock SSE (`frontend/dev/mock-sse.mjs`), không phải backend thật.
- Corpus đóng băng 06/10/2026; phụ lục QCVN 41 chưa được chunk.

### Việc tiếp theo

1. Chốt backend nằm trong repo này hay repo riêng (P1-01).
2. Dựng khung FastAPI + Postgres/pgvector + health check (P1).
3. Nạp corpus và dựng BM25/vector (P2).
4. Giữ `TODO.md` cập nhật khi làm.

### Trạng thái git

- Commit `8ee5f52`: khởi tạo repo (tài liệu, ADR, corpus metadata, frontend, sơ đồ đã sửa).
- Commit `1ca6fef`: cấu hình agent skills.
- Phiên này thêm `ROADMAP.md`, `CONTEXT.md`, `TODO.md`, `HANDOFF.md` và cập nhật `AGENTS.md` (commit riêng sau khi ghi file).
