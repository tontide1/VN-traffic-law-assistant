#!/usr/bin/env bash
# Sao lưu mã hóa PostgreSQL + COPILOT_EVIDENCE_DIR sang HDD và diễn tập khôi phục (Ticket 12).
# Không in giá trị .env, không set -x, không đưa DSN/mật khẩu vào argv của tiến trình con.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT"

ENV_FILE="$REPO_ROOT/.env"
BACKUP_ROOT=""
EVIDENCE_DIR=""
KEY_FILE=""
WORK_ROOT=""
STATE_DIR=""
OPS_LOCK=""
REPORT_DIR=""
RPO_HOURS=""
RTO_HOURS=""

STAGING_DIR=""
INCOMING_DIR=""
GNUPGHOME=""
TEMP_DB=""

log() { printf '[copilot-backup] %s\n' "$*"; }
die() { printf '[copilot-backup] lỗi: %s\n' "$*" >&2; exit 1; }

# Mở rộng '~' hoặc '~/...' thành $HOME; giữ nguyên '~user' của người dùng khác.
expand_tilde() {
  case "$1" in
    "~") printf '%s' "$HOME" ;;
    "~/"*) printf '%s' "$HOME/${1#\~/}" ;;
    *) printf '%s' "$1" ;;
  esac
}

usage() {
  cat <<'EOF'
Cách dùng: deploy/backup-copilot-hdd.sh <backup|list|check|verify|restore-rehearse|restore> [tuỳ chọn]

  backup                                  Dump PostgreSQL + đóng gói bằng chứng, mã hóa rồi ghi snapshot sang COPILOT_BACKUP_ROOT.
  list                                    Liệt kê snapshot đã có.
  check                                   Kiểm tra bản sao lưu mới nhất có quá RPO (mặc định 24 giờ) hay không.
  verify [snapshot|latest]                Kiểm SHA256SUMS của snapshot.
  restore-rehearse [snapshot|latest]      Giải mã vào DB/thư mục tạm, khôi phục và đối chiếu phiếu duyệt (mặc định latest).
  restore <snapshot> --confirm            Khôi phục thật vào TARGET_DATABASE_URL và TARGET_EVIDENCE_DIR.

Biến môi trường: DATABASE_URL/TARGET_DATABASE_URL, COPILOT_EVIDENCE_DIR/TARGET_EVIDENCE_DIR,
COPILOT_BACKUP_ROOT, COPILOT_BACKUP_KEY_FILE (0600, ngoài Git), COPILOT_BACKUP_WORK_DIR,
COPILOT_STATE_DIR, COPILOT_OPS_LOCK, COPILOT_BACKUP_RPO_HOURS, COPILOT_BACKUP_RTO_HOURS.
EOF
}

cleanup() {
  local rc=$?
  if [[ -n "${TEMP_DB:-}" ]]; then
    PGDATABASE="postgres" dropdb --if-exists --force "$TEMP_DB" >/dev/null 2>&1 || true
    TEMP_DB=""
  fi
  if [[ -n "${GNUPGHOME:-}" ]]; then
    gpgconf --homedir "$GNUPGHOME" --kill gpg-agent >/dev/null 2>&1 || true
  fi
  if [[ -n "${STAGING_DIR:-}" && -d "$STAGING_DIR" ]]; then
    rm -rf -- "$STAGING_DIR"
  fi
  if [[ -n "${INCOMING_DIR:-}" && -d "$INCOMING_DIR" ]]; then
    rm -rf -- "$INCOMING_DIR"
  fi
  return "$rc"
}
trap cleanup EXIT

require_tools() {
  local mode="$1" tool
  local tools="flock sha256sum tar python3"
  case "$mode" in
    backup) tools="$tools gpg pg_dump" ;;
    restore) tools="$tools gpg pg_restore psql createdb dropdb" ;;
  esac
  for tool in $tools; do
    command -v "$tool" >/dev/null 2>&1 || die "thiếu công cụ '$tool' trong PATH"
  done
}

# Nạp mặc định từ .env (không in giá trị); biến đã đặt trong shell được giữ ưu tiên.
load_env_defaults() {
  [[ -f "$ENV_FILE" ]] || return 0
  local entry
  local -a entries
  mapfile -d '' -t entries < <(uv run --offline --no-sync --project backend python - "$ENV_FILE" <<'PY'
import sys
from dotenv import dotenv_values

allowed = set("""
DATABASE_URL TARGET_DATABASE_URL TARGET_EVIDENCE_DIR COPILOT_EVIDENCE_DIR COPILOT_BACKUP_KEY_FILE
COPILOT_BACKUP_ROOT COPILOT_BACKUP_WORK_DIR COPILOT_OPS_LOCK COPILOT_STATE_DIR COPILOT_GC_LOG
COPILOT_BACKUP_REPORT_DIR COPILOT_BACKUP_RPO_HOURS COPILOT_BACKUP_RTO_HOURS
""".split())
for key, value in dotenv_values(sys.argv[1]).items():
    if key.upper() in allowed and value:
        print(f"{key.upper()}={value}", end="\0")
print("OK", end="\0")
PY
  )
  [[ "${entries[-1]:-}" == OK ]] || die "Không đọc được cấu hình; kiểm tra uv sync trong backend"
  for entry in "${entries[@]}"; do
    [[ "$entry" == OK ]] && continue
    local key="${entry%%=*}"
    [[ -n "${!key:-}" ]] || export "$entry"
  done
}

refresh_config() {
  BACKUP_ROOT="$(expand_tilde "${COPILOT_BACKUP_ROOT:-/mnt/hdd/copilot-backups}")"
  EVIDENCE_DIR="$(expand_tilde "${COPILOT_EVIDENCE_DIR:-$REPO_ROOT/.dev-stack/copilot-evidence}")"
  KEY_FILE="$(expand_tilde "${COPILOT_BACKUP_KEY_FILE:-}")"
  WORK_ROOT="$(expand_tilde "${COPILOT_BACKUP_WORK_DIR:-${TMPDIR:-/tmp}}")"
  STATE_DIR="$(expand_tilde "${COPILOT_STATE_DIR:-${XDG_STATE_HOME:-$HOME/.local/state}/vn-traffic-law-assistant}")"
  OPS_LOCK="$(expand_tilde "${COPILOT_OPS_LOCK:-$STATE_DIR/copilot-ops.lock}")"
  REPORT_DIR="$(expand_tilde "${COPILOT_BACKUP_REPORT_DIR:-$STATE_DIR/restore-rehearsals}")"
  RPO_HOURS="${COPILOT_BACKUP_RPO_HOURS:-24}"
  RTO_HOURS="${COPILOT_BACKUP_RTO_HOURS:-4}"
}

validate_key() {
  [[ -n "$KEY_FILE" ]] || die "thiếu COPILOT_BACKUP_KEY_FILE (khóa khôi phục ngoài Git)"
  KEY_FILE="$(expand_tilde "$KEY_FILE")"
  [[ -f "$KEY_FILE" ]] || die "không tìm thấy tệp khóa $KEY_FILE"
  [[ -s "$KEY_FILE" ]] || die "tệp khóa rỗng"
  local perms
  perms="$(stat -c '%a' "$KEY_FILE")"
  case "$perms" in
    400|600) ;;
    *) die "quyền tệp khóa phải là 0400 hoặc 0600 (hiện $perms)" ;;
  esac
  local key_real repo_real
  key_real="$(realpath -m "$KEY_FILE")"
  repo_real="$(realpath -m "$REPO_ROOT")"
  if [[ "$key_real" == "$repo_real"/* ]]; then
    die "không đặt tệp khóa khôi phục trong repo Git; hãy để ngoài worktree (ví dụ ~/.config/...)"
  fi
}

# Tách DSN từ stdin thành các trường NUL; không để lộ mật khẩu qua argv.
_parse_pg_url() {
  python3 -c '
import sys, urllib.parse
u = sys.stdin.read().strip()
p = urllib.parse.urlsplit(u)
q = urllib.parse.parse_qs(p.query)
vals = [
    (q.get("host") or [p.hostname or ""])[0],
    str(p.port or ""),
    urllib.parse.unquote(p.username or ""),
    urllib.parse.unquote(p.password or ""),
    urllib.parse.unquote((p.path or "").lstrip("/")),
    (q.get("sslmode") or [""])[0],
]
sys.stdout.write("\0".join(vals) + "\0")
'
}

load_pg_connection() {
  local url="${DATABASE_URL:-}"
  if [[ -n "$url" ]]; then
    local -a parts=()
    mapfile -d '' -t parts < <(printf '%s' "$url" | _parse_pg_url)
    [[ -n "${parts[0]:-}" ]] && export PGHOST="${parts[0]}"
    [[ -n "${parts[1]:-}" ]] && export PGPORT="${parts[1]}"
    [[ -n "${parts[2]:-}" ]] && export PGUSER="${parts[2]}"
    [[ -n "${parts[3]:-}" ]] && export PGPASSWORD="${parts[3]}"
    [[ -n "${parts[4]:-}" ]] && export PGDATABASE="${parts[4]}"
    local sslmode="${parts[5]:-}"
    if [[ -n "$sslmode" ]]; then export PGSSLMODE="$sslmode"; fi
  fi
  [[ -n "${PGDATABASE:-}" ]] || die "thiếu DATABASE_URL hoặc PGDATABASE cho PostgreSQL"
}

parse_target_pg() {
  [[ -n "${TARGET_DATABASE_URL:-}" ]] || die "thiếu TARGET_DATABASE_URL cho lệnh restore"
  local -a parts=()
  mapfile -d '' -t parts < <(printf '%s' "$TARGET_DATABASE_URL" | _parse_pg_url)
  TGT_HOST="${parts[0]:-}"
  TGT_PORT="${parts[1]:-5432}"
  TGT_USER="${parts[2]:-}"
  TGT_PASSWORD="${parts[3]:-}"
  TGT_DB="${parts[4]:-}"
  TGT_SSLMODE="${parts[5]:-}"
  [[ -n "$TGT_DB" ]] || die "TARGET_DATABASE_URL thiếu tên database"
}

with_target_pg() {
  (
    [[ -n "$TGT_HOST" ]] && export PGHOST="$TGT_HOST"
    [[ -n "$TGT_PORT" ]] && export PGPORT="$TGT_PORT"
    [[ -n "$TGT_USER" ]] && export PGUSER="$TGT_USER"
    [[ -n "$TGT_PASSWORD" ]] && export PGPASSWORD="$TGT_PASSWORD"
    export PGDATABASE="$TGT_DB"
    if [[ -n "${TGT_SSLMODE:-}" ]]; then export PGSSLMODE="$TGT_SSLMODE"; fi
    "$@"
  )
}

acquire_ops_lock() {
  local lock_dir
  lock_dir="$(dirname -- "$OPS_LOCK")"
  mkdir -p "$lock_dir"
  chmod 700 "$lock_dir" 2>/dev/null || true
  exec 9>>"$OPS_LOCK"
  chmod 600 "$OPS_LOCK" 2>/dev/null || true
  if ! flock -n 9; then
    die "đang có sao lưu/khôi phục hoặc GC khác giữ khóa ($OPS_LOCK); thử lại sau"
  fi
}

make_work_root() {
  mkdir -p "$WORK_ROOT"
  local work_abs backup_abs
  work_abs="$(realpath -m "$WORK_ROOT")"
  backup_abs="$(realpath -m "$BACKUP_ROOT")"
  if [[ "$work_abs" == "$backup_abs" || "$work_abs" == "$backup_abs"/* ]]; then
    die "COPILOT_BACKUP_WORK_DIR không được nằm trong COPILOT_BACKUP_ROOT: plaintext chỉ được ở ổ chính"
  fi
}

prepare_staging() {
  make_work_root
  STAGING_DIR="$(mktemp -d "$WORK_ROOT/copilot-backup-${1}.XXXXXX")"
  chmod 700 "$STAGING_DIR"
  GNUPGHOME="$STAGING_DIR/gnupg"
  mkdir -m 700 "$GNUPGHOME"
}

encrypt_file() {
  local src="$1" dest="$2"
  ( umask 077
    gpg --homedir "$GNUPGHOME" --batch --no-tty --quiet --yes --no-symkey-cache \
      --pinentry-mode loopback --passphrase-file "$KEY_FILE" \
      --symmetric --cipher-algo AES256 --compress-algo none \
      --s2k-mode 3 --s2k-digest-algo SHA512 --s2k-count 65011712 \
      --output "$dest" "$src" ) || die "mã hóa tệp thất bại"
}

decrypt_file() {
  local src="$1" dest="$2"
  ( umask 077
    gpg --homedir "$GNUPGHOME" --batch --no-tty --quiet --yes --no-symkey-cache \
      --pinentry-mode loopback --passphrase-file "$KEY_FILE" \
      --output "$dest" --decrypt "$src" ) || die "giải mã tệp thất bại"
}

snapshot_ids() {
  [[ -d "$BACKUP_ROOT" ]] || return 0
  find "$BACKUP_ROOT" -mindepth 1 -maxdepth 1 -type d \
    -name '[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]T[0-9][0-9][0-9][0-9][0-9][0-9]Z*' \
    -printf '%f\n' | LC_ALL=C sort
}

resolve_snapshot() {
  local arg="${1:-latest}"
  if [[ "$arg" == "latest" ]]; then
    local latest
    latest="$(snapshot_ids | tail -n 1)"
    [[ -n "$latest" ]] || die "chưa có bản sao lưu nào trong $BACKUP_ROOT"
    printf '%s' "$latest"
  else
    [[ "$arg" =~ ^[0-9]{8}T[0-9]{6}Z(-[0-9]+)?$ ]] || die "mã snapshot không hợp lệ: $arg"
    [[ -d "$BACKUP_ROOT/$arg" ]] || die "không tìm thấy snapshot $arg trong $BACKUP_ROOT"
    printf '%s' "$arg"
  fi
}

verify_snapshot() {
  local id="$1" dir="$BACKUP_ROOT/$1"
  [[ -f "$dir/SHA256SUMS" ]] || die "snapshot $id thiếu SHA256SUMS"
  ( cd "$dir" && sha256sum -c SHA256SUMS --quiet ) || die "SHA256SUMS của snapshot $id không khớp"
}

cmd_backup() {
  load_env_defaults
  refresh_config
  require_tools backup
  validate_key
  [[ -d "$EVIDENCE_DIR" ]] || die "không tìm thấy COPILOT_EVIDENCE_DIR: $EVIDENCE_DIR"
  load_pg_connection
  make_work_root
  acquire_ops_lock

  mkdir -p "$BACKUP_ROOT"
  chmod 700 "$BACKUP_ROOT" 2>/dev/null || true
  local base_id id suffix=1
  base_id="$(date -u +%Y%m%dT%H%M%SZ)"
  id="$base_id"
  while [[ -e "$BACKUP_ROOT/$id" || -e "$BACKUP_ROOT/.incoming-$id" ]]; do
    id="$(printf '%s-%02d' "$base_id" "$suffix")"
    suffix=$((suffix + 1))
  done

  prepare_staging "$id"
  local plain="$STAGING_DIR/plain"
  local out="$STAGING_DIR/out"
  mkdir -m 700 "$plain" "$out"

  log "dump PostgreSQL và đóng gói bằng chứng"
  pg_dump -Fc --no-owner --no-privileges -f "$plain/postgresql.dump" "$PGDATABASE" \
    || die "pg_dump thất bại"
  ( cd "$EVIDENCE_DIR" && find . -type f -print0 | LC_ALL=C sort -z \
      | tar --null --no-recursion -T - -cf "$plain/evidence.tar" ) \
    || die "đóng gói thư mục bằng chứng thất bại"

  local evidence_count evidence_bytes dump_bytes tar_bytes
  evidence_count="$(cd "$EVIDENCE_DIR" && find . -type f | wc -l | tr -d ' ')"
  evidence_bytes="$( (cd "$EVIDENCE_DIR" && find . -type f -printf '%s\n') | awk '{s+=$1} END {print s+0}')"
  dump_bytes="$(stat -c '%s' "$plain/postgresql.dump")"
  tar_bytes="$(stat -c '%s' "$plain/evidence.tar")"

  encrypt_file "$plain/postgresql.dump" "$out/postgresql.dump.gpg"
  encrypt_file "$plain/evidence.tar" "$out/evidence.tar.gpg"
  rm -rf -- "$plain"
  chmod 600 "$out/postgresql.dump.gpg" "$out/evidence.tar.gpg"

  python3 - "$out/manifest.json" "$id" "$PGDATABASE" "$evidence_count" "$evidence_bytes" \
    "$dump_bytes" "$tar_bytes" "$RPO_HOURS" <<'PY'
import json, sys, time
from datetime import datetime, timezone
(path, snapshot_id, database, ev_count, ev_bytes, dump_bytes, tar_bytes, rpo_hours) = sys.argv[1:9]
now = time.time()
manifest = {
    "format_version": 1,
    "snapshot_id": snapshot_id,
    "created_at": datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "created_at_epoch": int(now),
    "database": database,
    "evidence_file_count": int(ev_count),
    "evidence_bytes": int(ev_bytes),
    "postgresql_dump_bytes": int(dump_bytes),
    "evidence_tar_bytes": int(tar_bytes),
    "encryption": "gpg-symmetric-aes256",
    "rpo_target_hours": float(rpo_hours),
}
with open(path, "w", encoding="utf-8") as handle:
    json.dump(manifest, handle, ensure_ascii=False, indent=2, sort_keys=True)
    handle.write("\n")
PY
  chmod 600 "$out/manifest.json"
  ( cd "$out" && sha256sum postgresql.dump.gpg evidence.tar.gpg manifest.json > SHA256SUMS )
  chmod 600 "$out/SHA256SUMS"

  INCOMING_DIR="$BACKUP_ROOT/.incoming-$id-$$"
  mkdir -m 700 "$INCOMING_DIR"
  cp -- "$out/postgresql.dump.gpg" "$out/evidence.tar.gpg" "$out/manifest.json" "$out/SHA256SUMS" "$INCOMING_DIR/"
  chmod 600 "$INCOMING_DIR"/*
  sync -- "$INCOMING_DIR/postgresql.dump.gpg" "$INCOMING_DIR/evidence.tar.gpg" \
    "$INCOMING_DIR/manifest.json" "$INCOMING_DIR/SHA256SUMS" 2>/dev/null || true
  ( cd "$INCOMING_DIR" && sha256sum -c SHA256SUMS --quiet ) || die "kiểm SHA256SUMS sau khi ghi đích thất bại"
  mv -- "$INCOMING_DIR" "$BACKUP_ROOT/$id"
  INCOMING_DIR=""
  log "đã tạo snapshot $id tại $BACKUP_ROOT/$id (bằng chứng: $evidence_count tệp)"
}

cmd_list() {
  load_env_defaults
  refresh_config
  if [[ ! -d "$BACKUP_ROOT" ]]; then
    log "chưa có thư mục sao lưu: $BACKUP_ROOT"
    return 0
  fi
  local id found=0 manifest created count
  while IFS= read -r id; do
    found=1
    manifest="$BACKUP_ROOT/$id/manifest.json"
    if [[ -f "$manifest" ]]; then
      created="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("created_at",""))' "$manifest" 2>/dev/null || true)"
      count="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("evidence_file_count",""))' "$manifest" 2>/dev/null || true)"
      printf '%s\t%s\tbằng_chứng=%s\n' "$id" "${created:-?}" "${count:-?}"
    else
      printf '%s\t(thiếu manifest.json)\n' "$id"
    fi
  done < <(snapshot_ids)
  if (( found == 0 )); then
    log "chưa có snapshot nào trong $BACKUP_ROOT"
  fi
}

cmd_check() {
  load_env_defaults
  refresh_config
  python3 - "$BACKUP_ROOT" "$RPO_HOURS" <<'PY'
import json, re, sys, time
from pathlib import Path
root = Path(sys.argv[1])
rpo_hours = float(sys.argv[2])
if not root.is_dir():
    print(f"CHƯA CÓ BACKUP: thư mục {root} chưa tồn tại (lỡ lịch sao lưu)")
    raise SystemExit(1)
pattern = re.compile(r"^\d{8}T\d{6}Z(-\d+)?$")
snapshots = sorted(p for p in root.iterdir() if p.is_dir() and pattern.match(p.name))
if not snapshots:
    print(f"CHƯA CÓ BACKUP: không có snapshot hợp lệ trong {root} (lỡ lịch sao lưu)")
    raise SystemExit(1)
latest = snapshots[-1]
manifest_path = latest / "manifest.json"
created_epoch = None
if manifest_path.is_file():
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        created_epoch = float(manifest.get("created_at_epoch"))
    except (OSError, ValueError, TypeError):
        created_epoch = None
if created_epoch is None:
    created_epoch = latest.stat().st_mtime
age_hours = max(0.0, (time.time() - created_epoch) / 3600.0)
if age_hours > rpo_hours:
    print(f"CẢNH BÁO LỠ LỊCH: snapshot mới nhất {latest.name} đã {age_hours:.2f} giờ (> RPO {rpo_hours:g} giờ); chạy chạy bù backup ngay")
    raise SystemExit(1)
print(f"OK: snapshot mới nhất {latest.name}, tuổi {age_hours:.2f} giờ (RPO {rpo_hours:g} giờ)")
PY
}

cmd_verify() {
  load_env_defaults
  refresh_config
  local requested="${1:-latest}" id
  id="$(resolve_snapshot "$requested")"
  verify_snapshot "$id"
  log "verify OK: $id"
}

# shellcheck disable=SC2016
cmd_restore_rehearse() {
  local requested="latest" report_path=""
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --report)
        [[ $# -ge 2 ]] || die "--report thiếu đường dẫn"
        report_path="$(expand_tilde "$2")"
        shift 2
        ;;
      *)
        requested="$1"
        shift
        ;;
    esac
  done
  load_env_defaults
  refresh_config
  require_tools restore
  validate_key
  load_pg_connection
  make_work_root

  local id
  id="$(resolve_snapshot "$requested")"
  acquire_ops_lock
  verify_snapshot "$id"

  local started_epoch started_mono
  started_epoch="$(date +%s)"
  started_mono="$(date +%s%N)"
  prepare_staging "restore-$id"
  local plain="$STAGING_DIR/plain"
  local evidence_restored="$STAGING_DIR/evidence"
  mkdir -m 700 "$plain" "$evidence_restored"

  log "giải mã snapshot $id vào môi trường tạm"
  decrypt_file "$BACKUP_ROOT/$id/postgresql.dump.gpg" "$plain/postgresql.dump"
  decrypt_file "$BACKUP_ROOT/$id/evidence.tar.gpg" "$plain/evidence.tar"

  TEMP_DB="copilot_restore_check_$(date -u +%Y%m%dT%H%M%SZ)_$$"
  PGDATABASE="postgres" createdb "$TEMP_DB" || die "không tạo được DB tạm (cần quyền CREATEDB)"
  PGDATABASE="$TEMP_DB" pg_restore --no-owner --no-privileges --exit-on-error \
    -d "$TEMP_DB" "$plain/postgresql.dump" || die "pg_restore vào DB tạm thất bại"
  tar --no-same-owner --no-overwrite-dir -C "$evidence_restored" -xf "$plain/evidence.tar" \
    || die "giải nén bằng chứng thất bại"

  local rows_file="$STAGING_DIR/approval_rows.tsv"
  local approvals_count
  PGDATABASE="$TEMP_DB" psql -X -v ON_ERROR_STOP=1 -q -t -A -F $'\t' \
    -c "SELECT ae.approval_id, e.id, e.sha256, e.storage_relpath
        FROM copilot_approval_evidences AS ae
        JOIN copilot_evidences AS e ON e.id = ae.evidence_id
        ORDER BY ae.approval_id, e.id" > "$rows_file" \
    || die "không đối chiếu được copilot_approval_evidences/copilot_evidences trong DB tạm"
  approvals_count="$(PGDATABASE="$TEMP_DB" psql -X -v ON_ERROR_STOP=1 -q -t -A \
    -c "SELECT count(*) FROM copilot_approvals")" \
    || die "không đọc được copilot_approvals trong DB tạm"

  if [[ -z "$report_path" ]]; then
    mkdir -p "$REPORT_DIR"
    chmod 700 "$REPORT_DIR" 2>/dev/null || true
    report_path="$REPORT_DIR/restore-$id-$(date -u +%Y%m%dT%H%M%SZ).json"
  fi
  local manifest_path="$BACKUP_ROOT/$id/manifest.json"
  python3 - "$report_path" "$manifest_path" "$evidence_restored" "$rows_file" \
    "$id" "$started_epoch" "$started_mono" "$approvals_count" "$RPO_HOURS" "$RTO_HOURS" <<'PY'
import hashlib, json, os, sys, time
from datetime import datetime, timezone
from pathlib import Path

(report_path, manifest_path, evidence_dir, rows_file, snapshot_id,
 started_epoch, started_mono, approvals_count, rpo_hours, rto_hours) = sys.argv[1:11]
evidence_root = Path(evidence_dir).resolve()
try:
    manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
except (OSError, ValueError):
    manifest = {}
created_epoch = float(manifest.get("created_at_epoch") or 0)
now = time.time()
elapsed_seconds = now - float(started_epoch)
elapsed_wall_ms = int(elapsed_seconds * 1000)
snapshot_age_hours = max(0.0, (now - created_epoch) / 3600.0) if created_epoch else None

rows = []
verified = 0
without_snapshot = 0
mismatches = []
for line in Path(rows_file).read_text(encoding="utf-8").splitlines():
    if not line.strip():
        continue
    parts = line.split("\t")
    while len(parts) < 4:
        parts.append("")
    approval_id, evidence_id, expected_sha, relpath = parts[:4]
    rows.append((approval_id, evidence_id, expected_sha, relpath))
    if not expected_sha and not relpath:
        without_snapshot += 1
        continue
    reason = None
    actual_sha = None
    candidate = None
    if not expected_sha or len(expected_sha) != 64:
        reason = "sha256 không hợp lệ trong DB"
    elif not relpath or Path(relpath).name != relpath or (evidence_root / relpath).is_symlink():
        reason = "storage_relpath không phải đường dẫn tương đối"
    else:
        candidate = (evidence_root / relpath).resolve()
        try:
            candidate.relative_to(evidence_root)
        except ValueError:
            reason = "storage_relpath vượt thư mục bằng chứng"
        else:
            if not candidate.is_file() or candidate.is_symlink():
                reason = "thiếu tệp bằng chứng hoặc là symlink"
            else:
                digest = hashlib.sha256()
                with candidate.open("rb") as handle:
                    for block in iter(lambda: handle.read(1024 * 1024), b""):
                        digest.update(block)
                actual_sha = digest.hexdigest()
                if actual_sha.lower() != expected_sha.lower():
                    reason = "SHA-256 tệp khác bản ghi DB"
    if reason is None:
        verified += 1
    else:
        mismatches.append({
            "approval_id": approval_id,
            "evidence_id": evidence_id,
            "storage_relpath": relpath,
            "expected_sha256": expected_sha,
            "actual_sha256": actual_sha,
            "reason": reason,
        })

total = len(rows)
canonical = "\n".join("\t".join(row) for row in sorted(rows, key=lambda r: (r[0], r[1], r[2])))
aggregate_sha256 = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
snapshots = total - without_snapshot
match_percent = 100.0 if not snapshots else round(100.0 * verified / snapshots, 2)
rto_ok = elapsed_seconds <= float(rto_hours) * 3600.0
rpo_ok = snapshot_age_hours is not None and snapshot_age_hours <= float(rpo_hours)
status = "pass" if not mismatches and rto_ok and rpo_ok else "fail"
report = {
    "status": status,
    "snapshot_id": snapshot_id,
    "executed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "snapshot_created_at_epoch": int(created_epoch) if created_epoch else None,
    "snapshot_age_hours": None if snapshot_age_hours is None else round(snapshot_age_hours, 3),
    "approval_rows": int(approvals_count or 0),
    "approval_evidence_total": total,
    "approval_evidence_verified": verified,
    "approval_evidence_without_snapshot": without_snapshot,
    "match_percent": match_percent,
    "approval_evidence_aggregate_sha256": aggregate_sha256,
    "mismatches": mismatches,
    "restore_seconds": round(elapsed_seconds, 3),
    "restore_wall_ms": elapsed_wall_ms,
    "rpo_target_hours": float(rpo_hours),
    "rto_target_hours": float(rto_hours),
    "rpo_ok": rpo_ok,
    "rto_ok": rto_ok,
}
report_parent = Path(report_path).parent
if not report_parent.exists():
    report_parent.mkdir(parents=True, mode=0o700)
fd = os.open(report_path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w", encoding="utf-8") as handle:
    json.dump(report, handle, ensure_ascii=False, indent=2, sort_keys=True)
    handle.write("\n")
print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
if status != "pass":
    raise SystemExit(1)
PY

  TEMP_DB_SAVED="$TEMP_DB"
  TEMP_DB=""
  PGDATABASE="postgres" dropdb --if-exists --force "$TEMP_DB_SAVED" >/dev/null 2>&1 || true
  log "diễn tập khôi phục xong; report: $report_path"
}

cmd_restore() {
  local requested="" confirmed=0
  while [[ $# -gt 0 ]]; do
    case "$1" in
      --confirm) confirmed=1; shift ;;
      -*) die "tùy chọn không hợp lệ: $1" ;;
      *)
        [[ -z "$requested" ]] || die "restore chỉ nhận một snapshot"
        requested="$1"; shift ;;
    esac
  done
  [[ "$confirmed" == 1 ]] || die "restore thật yêu cầu --confirm"
  [[ -n "$requested" ]] || die "thiếu snapshot cần khôi phục"
  load_env_defaults
  refresh_config
  require_tools restore
  validate_key
  if [[ -n "${DATABASE_URL:-}" || -n "${PGDATABASE:-}" ]]; then
    load_pg_connection
  fi
  parse_target_pg
  [[ -n "${TARGET_EVIDENCE_DIR:-}" ]] || die "thiếu TARGET_EVIDENCE_DIR cho lệnh restore"
  local target_evidence
  target_evidence="$(expand_tilde "$TARGET_EVIDENCE_DIR")"
  if [[ -e "$target_evidence" ]]; then
    [[ -d "$target_evidence" ]] || die "TARGET_EVIDENCE_DIR tồn tại nhưng không phải thư mục"
    if [[ -n "$(find "$target_evidence" -mindepth 1 -maxdepth 1 -print -quit)" ]]; then
      die "TARGET_EVIDENCE_DIR phải trống trước khi khôi phục (từ chối ghi đè)"
    fi
  fi
  if [[ -n "${PGDATABASE:-}" && "$TGT_HOST" == "${PGHOST:-}" && "$TGT_PORT" == "${PGPORT:-5432}" && "$TGT_DB" == "${PGDATABASE:-}" ]]; then
    die "đích khôi phục trùng database nguồn; hãy trỏ TARGET_DATABASE_URL sang DB đích riêng"
  fi
  make_work_root
  local id
  id="$(resolve_snapshot "$requested")"
  acquire_ops_lock
  verify_snapshot "$id"
  prepare_staging "restore-real-$id"
  local plain="$STAGING_DIR/plain" evidence_restored="$STAGING_DIR/evidence"
  mkdir -m 700 "$plain" "$evidence_restored"
  decrypt_file "$BACKUP_ROOT/$id/postgresql.dump.gpg" "$plain/postgresql.dump"
  decrypt_file "$BACKUP_ROOT/$id/evidence.tar.gpg" "$plain/evidence.tar"

  with_target_pg pg_restore --clean --if-exists --no-owner --no-privileges --exit-on-error \
    -d "$TGT_DB" "$plain/postgresql.dump" || die "pg_restore vào DB đích thất bại"
  tar --no-same-owner --no-overwrite-dir -C "$evidence_restored" -xf "$plain/evidence.tar" \
    || die "giải nén bằng chứng vào thư mục tạm thất bại"
  mkdir -p "$target_evidence"
  chmod 700 "$target_evidence" 2>/dev/null || true
  if [[ -n "$(find "$evidence_restored" -mindepth 1 -maxdepth 1 -print -quit)" ]]; then
    find "$evidence_restored" -mindepth 1 -maxdepth 1 -exec mv -t "$target_evidence" -- {} +
  fi
  log "đã khôi phục snapshot $id vào DB đích và $target_evidence; chạy verify/đối chiếu trước khi mở lại dịch vụ"
}

main() {
  local command="${1:-}"
  [[ -n "$command" ]] || { usage; exit 2; }
  shift || true
  case "$command" in
    backup) cmd_backup ;;
    list) cmd_list ;;
    check) cmd_check ;;
    verify) cmd_verify "${1:-latest}" ;;
    restore-rehearse) cmd_restore_rehearse "$@" ;;
    restore) cmd_restore "$@" ;;
    -h|--help|help) usage ;;
    *) usage >&2; die "lệnh không hợp lệ: $command" ;;
  esac
}

main "$@"
