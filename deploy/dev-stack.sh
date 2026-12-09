#!/usr/bin/env bash
# Khởi động stack dev gồm 5 thành phần: PostgreSQL (docker compose), embedding-service,
# backend, Vite chat và Vite admin. PID + log nằm trong .dev-stack/ ở gốc repo.
# Chi tiết lệnh/cổng/reset DB: deploy/README.md. Không in giá trị .env, không set -x.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"
cd "$REPO_ROOT"

STATE_DIR="$REPO_ROOT/.dev-stack"
PID_DIR="$STATE_DIR/pids"
LOG_DIR="$STATE_DIR/logs"
ENV_FILE="$REPO_ROOT/.env"
COMPOSE_FILE="$REPO_ROOT/deploy/docker-compose.dev.yml"

# Cổng mặc định khớp frontend/vite.config.ts và .env.example; đổi bằng biến môi trường
# (xem mục "Đổi cổng" trong deploy/README.md).
BACKEND_PORT="${BACKEND_PORT:-8000}"
EMBEDDING_PORT="${EMBEDDING_PORT:-8002}"
CHAT_PORT="${CHAT_PORT:-5173}"
ADMIN_PORT="${ADMIN_PORT:-58081}"

PG_PORT=5433
PG_USER="traffic_law"
PG_DB="traffic_law"

# Các tiến trình đã khởi động trong lần `up` hiện tại (để Ctrl-C dọn đúng phần của mình).
STARTED_SERVICES=()

log() { printf '[dev-stack] %s\n' "$*"; }
die() { printf '[dev-stack] lỗi: %s\n' "$*" >&2; exit 1; }

usage() {
  cat <<'EOF'
Cách dùng: deploy/dev-stack.sh <up|down|status|logs|restart> [tuỳ chọn]

  up                  Khởi động PostgreSQL + migrate + embedding + backend + 2 Vite,
                      chờ tới khi cả 5 thành phần healthy.
  down [--with-db]    Dừng các tiến trình host của stack. Mặc định giữ PostgreSQL chạy;
                      --with-db dừng luôn PostgreSQL (không xoá volume dữ liệu).
  status              Bảng 5 hàng: service, PID, địa chỉ, health (ok/down).
  logs [service]      tail -f log trong .dev-stack/logs/ (service:
                      postgres|embedding|backend|chat|admin; bỏ trống = mọi log host).
  restart [--with-db] Chạy down rồi up.

Chạy được từ bất kỳ thư mục nào. Xem deploy/README.md để biết cổng, cách đổi cổng
và cách reset DB dev.
EOF
}

# Chỉ nạp .env khi tồn tại; strict=true thì thiếu .env là dừng ngay (không đoán giá trị).
# Không echo biến nào, không set -x.
load_env() {
  local strict="${1:-lenient}"
  if [[ -f "$ENV_FILE" ]]; then
    set -a
    # shellcheck disable=SC1091
    . "$ENV_FILE"
    set +a
  elif [[ "$strict" == "strict" ]]; then
    die "thiếu .env ở gốc repo; sao chép .env.example thành .env và điền giá trị thật"
  fi
}

# Lấy cổng/user/DB cho PostgreSQL từ DATABASE_URL (không đọc/ra mật khẩu).
parse_pg_connection() {
  local url="${DATABASE_URL:-}"
  PG_PORT="${POSTGRES_PORT:-5433}"
  [[ -n "$url" ]] || { export POSTGRES_PORT="$PG_PORT"; return 0; }
  local authority="${url#*://}"
  local user_part="${authority%%[:@]*}"
  [[ -n "$user_part" ]] && PG_USER="$user_part"
  local db_part="${url##*/}"
  db_part="${db_part%%\?*}"
  [[ -n "$db_part" ]] && PG_DB="$db_part"
  local host_part="${authority#*@}"
  host_part="${host_part%%/*}"
  if [[ "$host_part" == *:* ]]; then
    PG_PORT="${host_part##*:}"
  fi
  # Đồng bộ cổng cho mọi lệnh docker compose (up/down/ps/exec/logs): đổi cổng
  # PostgreSQL chỉ cần sửa cổng trong DATABASE_URL, không cần đặt POSTGRES_PORT riêng.
  export POSTGRES_PORT="$PG_PORT"
}

require_tools() {
  local tool
  for tool in uv bun docker curl ss setsid; do
    command -v "$tool" >/dev/null 2>&1 || die "thiếu công cụ '$tool' trong PATH"
  done
}

# starttime (field 22) của tiến trình từ /proc/<pid>/stat. `comm` có thể chứa
# khoảng trắng/ngoặc nên cắt tới dấu ')' cuối cùng rồi mới đếm field.
proc_starttime() {
  local pid="$1" stat rest
  stat="$(cat "/proc/$pid/stat" 2>/dev/null)" || return 1
  rest="${stat##*) }"
  local -a fields
  read -ra fields <<<"$rest"
  [[ -n "${fields[19]:-}" ]] || return 1
  printf '%s\n' "${fields[19]}"
}

# PID trong pidfile chỉ được tin khi kèm starttime khớp tiến trình đang sống.
# Pidfile cũ (chỉ có số), lệch starttime hay tiến trình đã chết đều là stale:
# xoá pidfile, cảnh báo ngắn và trả 1 — tuyệt đối không gửi tín hiệu.
service_running() {
  local name="$1" pidfile="$PID_DIR/$1.pid" raw="" pid="" saved="" current=""
  [[ -f "$pidfile" ]] || return 1
  raw="$(cat "$pidfile" 2>/dev/null || true)"
  read -r pid saved _ <<<"$raw"
  if [[ ! "$pid" =~ ^[0-9]+$ || ! "$saved" =~ ^[0-9]+$ ]]; then
    rm -f "$pidfile"
    printf '[dev-stack] cảnh báo: pidfile của %s không kèm starttime hợp lệ, đã bỏ qua\n' "$name" >&2
    return 1
  fi
  current="$(proc_starttime "$pid" 2>/dev/null || true)"
  if [[ -z "$current" ]]; then
    rm -f "$pidfile"
    return 1
  fi
  if [[ "$current" != "$saved" ]]; then
    rm -f "$pidfile"
    printf '[dev-stack] cảnh báo: pidfile của %s lệch starttime của tiến trình, đã bỏ qua\n' "$name" >&2
    return 1
  fi
  return 0
}

pid_of() {
  local pid=""
  if service_running "$1"; then
    read -r pid _ <<<"$(cat "$PID_DIR/$1.pid" 2>/dev/null || true)"
    printf '%s' "${pid:--}"
  else
    printf '-'
  fi
}

port_listening() {
  ss -ltn 2>/dev/null | awk '{print $4}' | grep -q ":$1\$"
}

check_port_free() {
  if port_listening "$1"; then
    die "cổng $1 ($2) đang bị tiến trình ngoài stack chiếm; hãy dừng tiến trình đó hoặc đổi cổng (xem deploy/README.md)"
  fi
}

pg_container_running() {
  docker compose -f "$COMPOSE_FILE" ps --status running -q postgres 2>/dev/null | grep -q .
}

pg_isready_ok() {
  docker compose -f "$COMPOSE_FILE" exec -T postgres \
    pg_isready -U "$PG_USER" -d "$PG_DB" >/dev/null 2>&1
}

http_ok() {
  curl -sf -o /dev/null --max-time 3 "$1"
}

# Tiền kiểm model ONNX: EMBEDDING_MODEL_DIR (phẳng hoặc onnx/), HF cache tại revision ghim,
# rồi cache mặc định của repo.
# Có/không theo đúng cách embedding-service tự tìm (model_store._layouts), nhưng chỉ kiểm tồn tại;
# dịch vụ vẫn tự kiểm SHA-256 lúc khởi động.
check_model_available() {
  local dir="${EMBEDDING_MODEL_DIR:-}" f ok=1
  if [[ -n "$dir" ]]; then
    dir="${dir/#\~/$HOME}"
    for f in model.onnx model.onnx_data tokenizer.json; do
      [[ -f "$dir/$f" || -f "$dir/onnx/$f" ]] || ok=0
    done
    if (( ! ok )); then
      die "thiếu artifact ONNX trong EMBEDDING_MODEL_DIR; tải bằng: (cd embedding-service && uv run fetch-model --dest <dir>) rồi đặt EMBEDDING_MODEL_DIR=<dir> trong .env (xem deploy/README.md)"
    fi
    return 0
  fi
  local hf_root="${HF_HOME:-$HOME/.cache/huggingface}/hub/models--AITeamVN--Vietnamese_Embedding/snapshots"
  if compgen -G "$hf_root/*/onnx/model.onnx" >/dev/null; then
    return 0
  fi
  # Nhánh cuối: cache mặc định của repo; đủ artifact thì gắn vào EMBEDDING_MODEL_DIR cho lần chạy này.
  local repo_cache="${XDG_CACHE_HOME:-$HOME/.cache}/vn-traffic-law-assistant/vietnamese_embedding"
  local cache_ok=1
  for f in model.onnx model.onnx_data tokenizer.json; do
    [[ -f "$repo_cache/$f" || -f "$repo_cache/onnx/$f" ]] || cache_ok=0
  done
  if (( cache_ok )); then
    export EMBEDDING_MODEL_DIR="$repo_cache"
    log "dùng ONNX model từ cache mặc định của repo: $repo_cache"
    return 0
  fi
  die "chưa có ONNX model (EMBEDDING_MODEL_DIR rỗng, HF cache thiếu artifact onnx/ và cache mặc định của repo không có artifact); chạy (cd embedding-service && uv run fetch-model --dest \"\$HOME/.cache/vn-traffic-law-assistant/vietnamese_embedding\") rồi đặt EMBEDDING_MODEL_DIR=<dir> trong .env nếu tải ra nơi khác (xem deploy/README.md)"
}

start_service() {
  local name="$1" workdir="$2"
  shift 2
  local pidfile="$PID_DIR/$name.pid" logfile="$LOG_DIR/$name.log" started_pid="" started_at="" attempt=0
  if service_running "$name"; then
    log "$name đã chạy (PID $(pid_of "$name")), bỏ qua"
    return 0
  fi
  [[ -d "$workdir" ]] || die "thư mục dịch vụ không tồn tại: $workdir"
  rm -f "$pidfile"
  : >>"$logfile"
  # setsid: mỗi service một process group riêng để `down` chỉ giết đúng cây tiến trình của stack.
  (cd -- "$workdir" && exec setsid "$@") </dev/null >>"$logfile" 2>&1 &
  started_pid=$!
  # Ghi kèm starttime để down/status xác minh đúng tiến trình, tránh PID bị tái sử dụng.
  while (( attempt < 50 )); do
    started_at="$(proc_starttime "$started_pid" 2>/dev/null || true)"
    [[ -n "$started_at" ]] && break
    sleep 0.1
    attempt=$((attempt + 1))
  done
  if [[ -n "$started_at" ]]; then
    printf '%s %s\n' "$started_pid" "$started_at" >"$pidfile"
  else
    printf '%s\n' "$started_pid" >"$pidfile"
  fi
  STARTED_SERVICES+=("$name")
  log "đã khởi động $name (PID $started_pid, log: .dev-stack/logs/$name.log)"
}

stop_service() {
  # Dùng $1 (không phải $name) cho pidfile: $name ở đây sẽ đọc biến ngoài theo
  # dynamic scoping (vd vòng lặp dọn bằng chỉ số trong trap EXIT không có `name`).
  local name="$1" pidfile="$PID_DIR/$1.pid" pid="" saved="" current="" tries=0
  [[ -f "$pidfile" ]] || return 0
  read -r pid saved _ <<<"$(cat "$pidfile" 2>/dev/null || true)"
  rm -f "$pidfile"
  # Pidfile cũ (không có starttime) hoặc lệch starttime: coi là stale, xoá file,
  # tuyệt đối không gửi tín hiệu cho tiến trình lạ có thể đã tái sử dụng PID.
  if [[ ! "$pid" =~ ^[0-9]+$ || ! "$saved" =~ ^[0-9]+$ ]]; then
    printf '[dev-stack] cảnh báo: pidfile của %s không kèm starttime hợp lệ, không gửi tín hiệu\n' "$name" >&2
    return 0
  fi
  current="$(proc_starttime "$pid" 2>/dev/null || true)"
  if [[ -z "$current" || "$current" != "$saved" ]]; then
    printf '[dev-stack] cảnh báo: %s (PID %s) không khớp starttime trong pidfile, không gửi tín hiệu\n' "$name" "$pid" >&2
    return 0
  fi
  kill -0 -- "-$pid" 2>/dev/null || kill -0 "$pid" 2>/dev/null || return 0
  kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
  while (( tries < 10 )); do
    kill -0 -- "-$pid" 2>/dev/null || break
    sleep 1
    tries=$((tries + 1))
  done
  if kill -0 -- "-$pid" 2>/dev/null; then
    # Trước KILL cũng xác minh lại starttime, tránh PID bị tái sử dụng trong lúc chờ.
    current="$(proc_starttime "$pid" 2>/dev/null || true)"
    if [[ "$current" == "$saved" ]]; then
      kill -KILL -- "-$pid" 2>/dev/null || kill -KILL "$pid" 2>/dev/null || true
    fi
  fi
  log "đã dừng $name (PID $pid)"
}

wait_for_http() {
  local name="$1" url="$2" timeout="$3" waited=0
  while (( waited < timeout )); do
    if http_ok "$url"; then
      log "$name sẵn sàng: $url"
      return 0
    fi
    if ! service_running "$name"; then
      echo "[dev-stack] $name đã dừng sớm; đoạn cuối log:" >&2
      tail -n 30 "$LOG_DIR/$name.log" >&2 2>/dev/null || true
      die "$name khởi động thất bại"
    fi
    sleep 1
    waited=$((waited + 1))
  done
  echo "[dev-stack] đoạn cuối log của $name:" >&2
  tail -n 30 "$LOG_DIR/$name.log" >&2 2>/dev/null || true
  die "$name chưa sẵn sàng sau ${timeout}s (xem .dev-stack/logs/$name.log)"
}

wait_pg_ready() {
  local waited=0
  while (( waited < 180 )); do
    if pg_isready_ok; then
      log "PostgreSQL sẵn sàng: 127.0.0.1:$PG_PORT"
      return 0
    fi
    sleep 2
    waited=$((waited + 2))
  done
  die "PostgreSQL chưa sẵn sàng sau ~180s; xem: docker compose -f deploy/docker-compose.dev.yml logs postgres"
}

# Chỉ cảnh báo, không tự nạp corpus (xem README mục reset DB dev).
warn_corpus_meta() {
  local count=""
  count="$(docker compose -f "$COMPOSE_FILE" exec -T postgres psql -U "$PG_USER" -d "$PG_DB" \
    -tAc "SELECT count(*) FROM corpus_meta" 2>/dev/null || true)"
  count="$(printf '%s' "$count" | tr -d '[:space:]')"
  if [[ "$count" == "0" ]]; then
    echo "[dev-stack] cảnh báo: corpus_meta trống — backend sẽ chạy với chỉ mục từ khoá rỗng." >&2
    echo "[dev-stack] nạp dữ liệu bằng: (cd backend && uv run load-corpus) rồi restart." >&2
  fi
}

ensure_frontend_deps() {
  if [[ ! -x "$REPO_ROOT/frontend/node_modules/.bin/vite" ]]; then
    log "cài phụ thuộc frontend bằng bun install (log: .dev-stack/logs/frontend-install.log)"
    if ! (cd -- frontend && bun install) >"$LOG_DIR/frontend-install.log" 2>&1; then
      tail -n 30 "$LOG_DIR/frontend-install.log" >&2 2>/dev/null || true
      die "bun install thất bại"
    fi
  fi
}

# Dọn các service đã khởi động trong lần `up` này khi thoát lỗi (die ở bước sau,
# hết thời gian chờ, Ctrl-C...): ngược thứ tự khởi động, chỉ phần của lần up này,
# giữ nguyên mã thoát gốc (die = 1, tín hiệu = 130).
cleanup_started_on_exit() {
  local rc=$?
  trap - EXIT INT TERM
  if (( rc != 0 )) && (( ${#STARTED_SERVICES[@]} > 0 )); then
    echo "[dev-stack] up chưa thành công (exit $rc), dọn các tiến trình đã khởi động trong lần này..." >&2
    local i
    for (( i=${#STARTED_SERVICES[@]} - 1; i >= 0; i-- )); do
      stop_service "${STARTED_SERVICES[i]}" || true
    done
    STARTED_SERVICES=()
  fi
  exit "$rc"
}

# Ctrl-C/SIGTERM giữa lúc `up`: thoát 130 để trap EXIT dọn theo thứ tự ngược ở trên.
on_interrupt_up() {
  trap - INT TERM
  echo "[dev-stack] nhận tín hiệu dừng, dọn các tiến trình đã khởi động trong lần up này..." >&2
  exit 130
}

print_status() {
  printf '%-12s %-10s %-28s %s\n' "SERVICE" "PID" "ADDRESS" "HEALTH"
  local pg_pid="-" pg_health="down"
  if pg_container_running; then
    pg_pid="$(docker compose -f "$COMPOSE_FILE" ps -q postgres 2>/dev/null | cut -c1-12)"
    [[ -n "$pg_pid" ]] || pg_pid="-"
  fi
  if pg_isready_ok; then pg_health="ok"; fi
  printf '%-12s %-10s %-28s %s\n' "postgres" "$pg_pid" "127.0.0.1:$PG_PORT" "$pg_health"

  local emb_health="down" back_health="down" chat_health="down" admin_health="down"
  if http_ok "http://127.0.0.1:$EMBEDDING_PORT/healthz"; then emb_health="ok"; fi
  if http_ok "http://127.0.0.1:$BACKEND_PORT/healthz"; then back_health="ok"; fi
  if http_ok "http://127.0.0.1:$CHAT_PORT/"; then chat_health="ok"; fi
  if http_ok "http://127.0.0.1:$ADMIN_PORT/"; then admin_health="ok"; fi
  printf '%-12s %-10s %-28s %s\n' "embedding" "$(pid_of embedding)" "127.0.0.1:$EMBEDDING_PORT/healthz" "$emb_health"
  printf '%-12s %-10s %-28s %s\n' "backend" "$(pid_of backend)" "127.0.0.1:$BACKEND_PORT/healthz" "$back_health"
  printf '%-12s %-10s %-28s %s\n' "chat" "$(pid_of chat)" "127.0.0.1:$CHAT_PORT/" "$chat_health"
  printf '%-12s %-10s %-28s %s\n' "admin" "$(pid_of admin)" "127.0.0.1:$ADMIN_PORT/" "$admin_health"
}

cmd_up() {
  load_env strict
  parse_pg_connection
  require_tools
  docker info >/dev/null 2>&1 || die "docker daemon chưa chạy hoặc không truy cập được"
  check_model_available
  mkdir -p "$PID_DIR" "$LOG_DIR"

  # Cổng đã bị tiến trình ngoài stack chiếm thì dừng sớm; cổng của stack đang chạy thì bỏ qua.
  service_running embedding || check_port_free "$EMBEDDING_PORT" "embedding-service"
  service_running backend || check_port_free "$BACKEND_PORT" "backend"
  service_running chat || check_port_free "$CHAT_PORT" "frontend chat"
  service_running admin || check_port_free "$ADMIN_PORT" "frontend admin"
  if ! pg_container_running; then
    check_port_free "$PG_PORT" "PostgreSQL"
  fi

  STARTED_SERVICES=()
  trap cleanup_started_on_exit EXIT
  trap on_interrupt_up INT TERM

  log "khởi động PostgreSQL bằng docker compose (lần đầu có thể tải image)..."
  if ! docker compose -f "$COMPOSE_FILE" up -d >"$LOG_DIR/postgres.log" 2>&1; then
    tail -n 30 "$LOG_DIR/postgres.log" >&2 2>/dev/null || true
    die "không khởi động được PostgreSQL"
  fi
  wait_pg_ready
  warn_corpus_meta

  log "chạy migration alembic (log: .dev-stack/logs/migrate.log)"
  if ! (cd -- backend && uv run alembic upgrade head) >"$LOG_DIR/migrate.log" 2>&1; then
    tail -n 50 "$LOG_DIR/migrate.log" >&2 2>/dev/null || true
    die "migration thất bại"
  fi
  ensure_frontend_deps

  if ! service_running embedding; then
    start_service embedding "$REPO_ROOT/embedding-service" \
      uv run uvicorn embedding_service.api:create_app --factory \
      --host 127.0.0.1 --port "$EMBEDDING_PORT"
  fi
  wait_for_http embedding "http://127.0.0.1:$EMBEDDING_PORT/healthz" 180

  if ! service_running backend; then
    start_service backend "$REPO_ROOT/backend" \
      uv run uvicorn --factory traffic_law_chatbot.api:create_app \
      --host 127.0.0.1 --port "$BACKEND_PORT"
  fi
  wait_for_http backend "http://127.0.0.1:$BACKEND_PORT/healthz" 180

  # Vite proxy /api tới API_TARGET; mặc định suy ra từ cổng backend đã chọn.
  export API_TARGET="http://127.0.0.1:$BACKEND_PORT"
  if ! service_running chat; then
    # --host 127.0.0.1: mặc định vite bind "localhost" có thể thành ::1 tuỳ máy, health-check sẽ trượt.
    start_service chat "$REPO_ROOT/frontend" \
      bun run dev -- --host 127.0.0.1 --port "$CHAT_PORT" --strictPort
  fi
  wait_for_http chat "http://127.0.0.1:$CHAT_PORT/" 90

  if ! service_running admin; then
    start_service admin "$REPO_ROOT/frontend" \
      bunx vite --mode admin --host 127.0.0.1 --port "$ADMIN_PORT" --strictPort
  fi
  wait_for_http admin "http://127.0.0.1:$ADMIN_PORT/" 90

  trap - EXIT INT TERM
  log "stack dev đã sẵn sàng:"
  print_status
  log "chat: http://localhost:$CHAT_PORT/ — admin: http://localhost:$ADMIN_PORT/"
}

cmd_down() {
  local with_db="${1:-}"
  load_env lenient
  parse_pg_connection
  local name
  for name in admin chat backend embedding; do
    stop_service "$name"
  done
  if [[ "$with_db" == "--with-db" ]]; then
    if ! docker compose -f "$COMPOSE_FILE" down >"$STATE_DIR/compose-down.log" 2>&1; then
      tail -n 30 "$STATE_DIR/compose-down.log" >&2 2>/dev/null || true
      die "docker compose down thất bại"
    fi
    log "PostgreSQL đã dừng (--with-db); volume dữ liệu vẫn giữ nguyên"
  else
    log "PostgreSQL giữ nguyên trạng thái (thêm --with-db để dừng luôn)"
  fi
}

cmd_logs() {
  local service="${1:-}"
  case "$service" in
    postgres)
      exec docker compose -f "$COMPOSE_FILE" logs -f --tail=200 postgres
      ;;
    embedding|backend|chat|admin)
      mkdir -p "$LOG_DIR"
      : >>"$LOG_DIR/$service.log"
      exec tail -f "$LOG_DIR/$service.log"
      ;;
    "")
      mkdir -p "$LOG_DIR"
      local f
      for f in embedding backend chat admin; do
        : >>"$LOG_DIR/$f.log"
      done
      exec tail -f "$LOG_DIR/embedding.log" "$LOG_DIR/backend.log" "$LOG_DIR/chat.log" "$LOG_DIR/admin.log"
      ;;
    *)
      echo "[dev-stack] service không hợp lệ: $service" >&2
      usage >&2
      exit 2
      ;;
  esac
}

main() {
  local cmd="${1:-}"
  case "$cmd" in
    -h|--help)
      usage
      ;;
    up)
      cmd_up
      ;;
    down)
      case "${2:-}" in
        ""|--with-db) cmd_down "${2:-}" ;;
        *) usage >&2; exit 2 ;;
      esac
      ;;
    restart)
      case "${2:-}" in
        ""|--with-db) ;;
        *) usage >&2; exit 2 ;;
      esac
      cmd_down "${2:-}"
      cmd_up
      ;;
    status)
      load_env lenient
      parse_pg_connection
      print_status
      ;;
    logs)
      load_env lenient
      parse_pg_connection
      cmd_logs "${2:-}"
      ;;
    *)
      usage >&2
      exit 2
      ;;
  esac
}

main "$@"
