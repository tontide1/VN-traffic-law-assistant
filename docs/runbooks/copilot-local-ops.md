# Vận hành cục bộ Admin Copilot: sao lưu HDD, khôi phục và GC hằng ngày

Tài liệu này là runbook vận hành cho giai đoạn **local-only** của Admin AI Copilot (ADR-0015 §5, PRD §7–§8). Mọi lệnh dưới đây chạy trên PC của chủ dự án; không mở Admin ra Internet, không dùng dữ liệu thật để thử nghiệm trong môi trường agent.

## 1. Phạm vi và ranh giới local-only

- Ở MVP, Web Admin và API `/api/admin/copilot/*` chỉ dùng trên PC, vẫn yêu cầu phiên quản trị (`require_admin`/`require_admin_write`). Stack Compose chỉ publish nginx trên `127.0.0.1`; stack dev bind Vite/backend trên `127.0.0.1`.
- Không thêm route proxy công khai cho Admin. `deploy/nginx.conf` hiện phục vụ `/api/` và `/admin/` trong cùng server block với Chat, vì vậy **chưa được publish cổng ra Internet** khi chưa làm đủ điều kiện mục 6.
- Mục tiêu khi hỏng ổ chính: **RPO 24 giờ** (mất tối đa 24 giờ dữ liệu) và **RTO 4 giờ** (khôi phục xong trong 4 giờ từ lúc bắt đầu xử lý). Đây là mục tiêu cần đo bằng diễn tập, không phải cam kết khi mất cả máy.

## 2. Thành phần và biến môi trường

| Thành phần | Vai trò |
|---|---|
| `deploy/backup-copilot-hdd.sh` | Dump PostgreSQL + đóng gói `COPILOT_EVIDENCE_DIR`, mã hóa GPG AES-256 trước khi ghi sang `/mnt/hdd`, tạo `SHA256SUMS`, kiểm tra lỡ lịch, verify và diễn tập/khôi phục. |
| `python -m traffic_law_chatbot.copilot_gc` (trong `backend/`) | Điểm chạy GC hằng ngày; chỉ điều phối khóa/nhật ký và gọi hàm dọn dữ liệu + đối soát tệp của Ticket 01. |
| `/mnt/hdd/copilot-backups/` (mặc định) | Nơi lưu snapshot **đã mã hóa**; không ghi plaintext lên HDD. |
| Khóa khôi phục ngoài Git | Tệp khóa đối xứng dùng để mã hóa/giải mã; phải được cất giữ ngoài repo và ngoài PC nếu muốn khôi phục khi mất ổ. |

Đường dẫn tương đối tính từ gốc repo. Trước khi chuyển từ bản cũ, kiểm tra cả `backend/.dev-stack/copilot-evidence` lẫn `.dev-stack/copilot-evidence`; nếu có dữ liệu, đặt đường dẫn tuyệt đối trỏ đúng kho và đối chiếu SHA trước khi bật GC. Không tự di chuyển hoặc xóa kho. Nếu dùng `.env`, script cần `uv` và môi trường backend đã `uv sync` để đọc cùng cú pháp dotenv. Khi diễn tập, `approval_evidence_without_snapshot` đếm riêng các liên kết chỉ có metadata; tỷ lệ khớp tính trên liên kết có bản chụp.

Biến môi trường dùng chung (có thể đặt trong `.env` ở gốc repo; biến shell được ưu tiên):

- `DATABASE_URL` — DSN PostgreSQL nguồn (hoặc dùng `PGHOST/PGPORT/PGUSER/PGPASSWORD/PGDATABASE`).
- `COPILOT_EVIDENCE_DIR` — thư mục bản chụp SHA-256 (mặc định `<repo>/.dev-stack/copilot-evidence`).
- `COPILOT_BACKUP_ROOT` — thư mục đích (mặc định `/mnt/hdd/copilot-backups`).
- `COPILOT_BACKUP_KEY_FILE` — đường dẫn tệp khóa, quyền `0400`/`0600`, **không nằm trong repo Git**.
- `COPILOT_BACKUP_WORK_DIR` — thư mục tạm mã hóa trước khi ghi HDD (mặc định `$TMPDIR`; không được nằm trong `COPILOT_BACKUP_ROOT`).
- `COPILOT_STATE_DIR`, `COPILOT_OPS_LOCK`, `COPILOT_GC_LOG`, `COPILOT_BACKUP_REPORT_DIR` — nhật ký, khóa `flock` và báo cáo diễn tập cục bộ.
- `COPILOT_BACKUP_RPO_HOURS=24`, `COPILOT_BACKUP_RTO_HOURS=4`.
- `TARGET_DATABASE_URL`, `TARGET_EVIDENCE_DIR` — chỉ dùng cho lệnh `restore` thật.

Script backup không in giá trị `.env`, không bật `set -x`, không truyền DSN/mật khẩu qua argv; thư mục tạm và DB tạm được dọn bằng trap khi thành công hoặc lỗi.

Giới hạn mạng: ControlledFetcher kiểm tra IP công cộng cho từng host và redirect, nhưng HTTP client phân giải lại khi kết nối. Chỉ chạy với DNS tin cậy và chính sách egress chặn mạng nội bộ/metadata ở tầng mạng; kiểm tra ứng dụng không thay thế cách ly mạng và chưa ghim IP.

## 3. Quản lý khóa khôi phục ngoài Git

Tạo khóa một lần trên PC (ví dụ):

```bash
install -d -m 700 "$HOME/.config/vn-traffic-law-assistant"
openssl rand -base64 48 > "$HOME/.config/vn-traffic-law-assistant/copilot-backup.key"
chmod 600 "$HOME/.config/vn-traffic-law-assistant/copilot-backup.key"
export COPILOT_BACKUP_KEY_FILE="$HOME/.config/vn-traffic-law-assistant/copilot-backup.key"
```

- Không commit khóa, không đặt khóa trong worktree; script từ chối khóa nằm trong repo hoặc có quyền nhóm/khác đọc được.
- Sao lưu khóa ra vật lý ngoài PC (ví dụ USB/giấy niêm phong) hoặc kho quản lý mật khẩu của chủ dự án. Mất khóa đồng nghĩa không giải mã được bản sao lưu.
- Không ghi khóa vào log, không dán vào chat. Khi đổi khóa, giữ bản khóa cũ đủ thời hạn lưu bản sao lưu.

## 4. Sao lưu hằng ngày và kiểm tra lỡ lịch

Chạy tay từ gốc repo:

```bash
deploy/backup-copilot-hdd.sh backup
deploy/backup-copilot-hdd.sh list
deploy/backup-copilot-hdd.sh check
deploy/backup-copilot-hdd.sh verify latest
```

Mỗi snapshot là `<COPILOT_BACKUP_ROOT>/<YYYYMMDDTHHMMSSZ>/` gồm `postgresql.dump.gpg`, `evidence.tar.gpg`, `manifest.json`, `SHA256SUMS`. Chỉ tệp đã mã hóa được ghi sang thư mục đích; `SHA256SUMS` được kiểm lại ngay sau khi ghi đích.

Lịch chạy tham khảo (chủ dự án tự cài cron/systemd timer; agent không cài lịch hệ thống):

```cron
15 2 * * * cd /path/to/repo && deploy/backup-copilot-hdd.sh backup
45 2 * * * cd /path/to/repo/backend && uv run python -m traffic_law_chatbot.copilot_gc
```

`check` trả mã khác `0` và in `CẢNH BÁO LỠ LỊCH` khi snapshot mới nhất cũ hơn RPO 24 giờ (hoặc chưa có snapshot). Khi PC tắt qua lịch:

1. Bật PC, chạy `deploy/backup-copilot-hdd.sh check`; nếu cảnh báo, chạy `deploy/backup-copilot-hdd.sh backup` ngay (chạy bù) rồi `verify latest`.
2. Chạy bù GC bằng `cd backend && uv run python -m traffic_law_chatbot.copilot_gc` (xem mục 5).
3. Không chạy backup và GC đồng thời: cả hai dùng chung khóa `COPILOT_OPS_LOCK`; nếu bận, GC ghi `status=skipped_lock` và exit `3`, hãy chạy lại sau khi backup/khôi phục xong.

## 5. GC hằng ngày (AC09)

```bash
cd backend
uv run python -m traffic_law_chatbot.copilot_gc
```

- CLI chỉ giữ khóa vận hành, mở pool DB, gọi `purge_expired_cases` và `reconcile_orphan_files` trong `traffic_law_chatbot.db.copilot_evidence` rồi ghi JSON; **không có logic xóa nào trong shell**. Ticket 01 sở hữu chính sách xóa dữ liệu tạm quá 90 ngày từ `closed_at` và đối soát tệp mồ côi quá khoảng đệm 24 giờ (giữ hồ sơ đang mở, phiếu đã duyệt, bằng chứng được tham chiếu).
- Kết quả in ra stdout (và append vào `COPILOT_GC_LOG`, mặc định `<state>/gc-runs.jsonl`, quyền 0600) gồm `status` (`ok|skipped_lock|error`), `deleted`, `skipped`, `scanned` (số hồ sơ hết hạn đã quét, không phải số hồ sơ bị xóa), `errors`, thời điểm, `duration_ms` và `rerun` (lệnh chạy lại).
- Exit code: `0` thành công, `3` bỏ qua do khóa bận, `1` lỗi. Chạy lại an toàn (idempotent theo thiết kế Ticket 01); nếu `errors` khác rỗng, đọc lỗi và chạy lại sau khi xử lý.
- Khi PC tắt qua ngày: chạy bù một lần sau khi backup bù xong; không cần chạy nhiều lần cho các ngày bị lỡ vì GC xét theo mốc thời gian dữ liệu, không theo số lần chạy.
- Trong môi trường agent/thử nghiệm: dùng DB tạm và thư mục tạm; không chạy GC trên kho thật để thử.

## 6. Diễn tập khôi phục (RPO 24h / RTO 4h)

Trước khi mở từ xa (PRD §7) và định kỳ mỗi quý, diễn tập từ snapshot trên HDD:

```bash
deploy/backup-copilot-hdd.sh restore-rehearse latest
```

Lệnh kiểm `SHA256SUMS`, giải mã vào thư mục tạm, tạo DB tạm, `pg_restore`, giải nén bằng chứng vào thư mục tạm, rồi đối chiếu **100%** dòng `copilot_approval_evidences JOIN copilot_evidences` với SHA-256 của tệp thật trong bằng chứng đã khôi phục. Report JSON (mặc định trong `COPILOT_BACKUP_REPORT_DIR`) ghi `status`, `approval_evidence_total`, `approval_evidence_verified`, `match_percent`, `mismatches`, `restore_seconds`, `rto_ok`, `snapshot_age_hours`, `rpo_ok`. Đạt khi `status=pass`, không mismatch, `rto_ok=true` (thời gian < 4 giờ) và `rpo_ok=true` (snapshot không cũ hơn 24 giờ). DB tạm và thư mục tạm luôn bị xóa sau khi đo.

Trong môi trường agent chỉ được diễn tập sandbox: trỏ `COPILOT_BACKUP_ROOT`, `COPILOT_BACKUP_KEY_FILE`, `COPILOT_EVIDENCE_DIR`, `COPILOT_BACKUP_WORK_DIR`, `COPILOT_STATE_DIR` vào thư mục tạm và `DATABASE_URL` vào DB tạm; không ghi `/mnt/hdd`.

Khôi phục thật sau sự cố (khi đã có đủ khóa và DB đích riêng):

1. Dừng backend/API trước khi ghi đích; tạo DB đích rỗng nếu chưa có.
2. Chuẩn bị `TARGET_DATABASE_URL`, `TARGET_EVIDENCE_DIR` (thư mục đích phải trống) và chạy `deploy/backup-copilot-hdd.sh restore <snapshot> --confirm`.
3. Kiểm tra lại `copilot_approvals`/bằng chứng như `restore-rehearse`, kiểm `GET /healthz`/smoke test rồi mới mở lại dịch vụ. Không chạy backup/GC đồng thời.

## 7. Điều kiện tiên quyết trước khi mở Admin từ xa (PRD §7)

Chỉ xem xét mở từ xa khi có đủ **đồng thời** các điều kiện sau, kèm biên bản kiểm chứng:

1. Có bản sao ngoài PC được chủ dự án cho phép; đã diễn tập khôi phục DB + bằng chứng vào môi trường riêng, đối chiếu phiếu đã duyệt khớp bản chụp và đo thời gian RTO/RPO.
2. Thiết bị cá nhân truy cập qua mạng riêng; vẫn yêu cầu đăng nhập quản trị; cả UI và API `/api/admin/*` đều được bảo vệ.
3. Chặn hoàn toàn `/admin`, `/admin/` và `/api/admin/*` trên hostname Chat công khai — kiểm cả đường API chung và đường giao diện (`deploy/nginx.conf`), không chỉ ẩn mục điều hướng. Kiểm bằng `curl` từ ngoài tới hostname công khai phải không trả giao diện/API Admin.

Chưa đủ các điều kiện trên: giữ local-only. Kiểm tra nhanh ranh giới cục bộ hiện tại: không có thay đổi `deploy/nginx.conf` nào thêm route Admin công khai; `deploy/docker-compose.yml` chỉ publish `127.0.0.1`; `/api/admin/*` vẫn đi qua `require_admin`/`require_admin_write`.

## 8. Nghiệm thu cục bộ (AC01–AC11)

Mỗi kịch bản AC01–AC11 phải có bằng chứng thực tế từ stack cục bộ, không tính theo prototype:

- AC01–AC08, AC11: ghi thao tác, kết quả test/DB/SSE/UI tương ứng; giữ nguyên kiểm hợp đồng `test_api_contract.py`, `test_chat_sse.py`, `test_mcp_transport.py` và toàn vẹn `corpus_v2/` + `corpus_v3/` (`sha256sum -c MANIFEST.sha256`).
- AC09: diễn tập GC trong thư mục/DB tạm; sau chạy bù, tệp mồ côi quá khoảng đệm bị dọn, hồ sơ đang mở/phiếu đã duyệt/bằng chứng được tham chiếu vẫn đọc được; chạy lại không xóa thêm tệp đang được tham chiếu; ghi lại số lượng đã dọn/bỏ qua/lỗi và cách chạy lại.
- AC10: ghi rõ báo cáo đối chứng live nào được chỉ định, trạng thái `GET /api/admin/copilot/budget` (`engine_policy`), đối chiếu quyền chạy qua API/Companion/UI theo architecture §6.1 và điều kiện local-only ở mục 7. Nếu chưa có báo cáo live đầy đủ, ghi **chưa nghiệm thu AI** và giữ vận hành thủ công; không dùng mock để công nhận nhánh thật.

Bằng chứng từng kịch bản và trạng thái chưa đạt được ghi trong `HANDOFF.md`.
