#!/usr/bin/env bash
# Kiểm chứng tải/SSE/degraded P9-02 trên stack Compose cô lập, qua nginx thật.
#
#   CORPUS_DIR_HOST=/duong-dan/corpus_v2 deploy/p9-stack-test.sh
#
# Tạo project Docker riêng `vn-tl-p9-load` (cổng 18088, subnet 172.31.249.0/24, volume
# riêng), build image với tag riêng, chạy PostgreSQL/pgvector + embedding-service ONNX +
# fixture mock-openrouter trong cùng mạng, rồi chạy deploy/p9-resilience-test.py và smoke-test.
# Không gọi OpenRouter thật, không dùng mạng/dữ liệu của stack khác. Tệp env sinh ngẫu nhiên
# nằm trong .dev-stack/p9-load (gitignored, quyền 600) và bị xoá cùng project khi dọn.
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

RUN_DIR="$ROOT/.dev-stack/p9-load"
ENV_FILE="$RUN_DIR/compose.env"
OVERRIDE="$RUN_DIR/compose.override.yml"
CONTROL_DIR="$RUN_DIR/control"
REPORT_FILE="${P9_REPORT:-$RUN_DIR/report.json}"
SMOKE_LOG="$RUN_DIR/smoke.log"
PROJECT="${P9_PROJECT:-vn-tl-p9-load}"
PORT="${P9_PORT:-18088}"
SUBNET="${P9_SUBNET:-172.31.249.0/24}"
NGINX_IP="${P9_NGINX_IP:-172.31.249.10}"
CLIENTS="${P9_CLIENTS:-8}"
TURNS="${P9_TURNS:-3}"
CORPUS_DIR_HOST="${CORPUS_DIR_HOST:-$ROOT/corpus_v2}"
EMBEDDING_MODEL_HOST_DIR="${EMBEDDING_MODEL_HOST_DIR:-$HOME/.cache/vn-traffic-law-assistant/vietnamese_embedding/onnx}"

die() { printf '[p9-stack] lỗi: %s\n' "$*" >&2; exit 1; }
log() { printf '[p9-stack] %s\n' "$*"; }

for tool in docker curl python3 sha256sum ss; do
  command -v "$tool" >/dev/null 2>&1 || die "thiếu công cụ '$tool'"
done
docker info >/dev/null 2>&1 || die "docker daemon chưa chạy"

[[ -f "$CORPUS_DIR_HOST/MANIFEST.sha256" ]] || die "không thấy $CORPUS_DIR_HOST/MANIFEST.sha256; đặt CORPUS_DIR_HOST trỏ bản corpus đủ 86 tệp (chỉ đọc)"
( cd "$CORPUS_DIR_HOST" && sha256sum -c MANIFEST.sha256 >/dev/null ) || die "corpus_v2 không khớp MANIFEST.sha256: $CORPUS_DIR_HOST"
for artifact in model.onnx model.onnx_data tokenizer.json; do
  [[ -f "$EMBEDDING_MODEL_HOST_DIR/$artifact" ]] || die "thiếu artifact ONNX '$artifact' trong $EMBEDDING_MODEL_HOST_DIR (đặt EMBEDDING_MODEL_HOST_DIR)"
done
if ss -ltn 2>/dev/null | awk '{print $4}' | grep -q ":$PORT\$"; then
  die "cổng $PORT đang bị chiếm; đổi P9_PORT"
fi

umask 077
mkdir -p "$RUN_DIR/control"
chmod 700 "$RUN_DIR"
printf 'normal\n' > "$CONTROL_DIR/mode"
chmod 644 "$CONTROL_DIR/mode"

# Sinh env ngẫu nhiên, không in ra terminal. Không đặt đường dẫn máy cá nhân vào git.
python3 - "$ENV_FILE" "$PROJECT" "$PORT" "$NGINX_IP" "$SUBNET" "$(cd "$CORPUS_DIR_HOST" && pwd)" "$(cd "$EMBEDDING_MODEL_HOST_DIR" && pwd)" <<'PY'
import base64
import secrets
import sys
from pathlib import Path

env_path = Path(sys.argv[1])
project, port, nginx_ip, subnet, corpus_dir, model_dir = sys.argv[2:8]
values = {
    "COMPOSE_PROJECT_NAME": project,
    "POSTGRES_USER": "traffic_law",
    "POSTGRES_PASSWORD": secrets.token_hex(24),
    "POSTGRES_DB": "traffic_law",
    "NGINX_PORT": port,
    "NGINX_IP": nginx_ip,
    "COMPOSE_SUBNET": subnet,
    "CORPUS_DIR_HOST": corpus_dir,
    "EMBEDDING_MODEL_HOST_DIR": model_dir,
    "EMBEDDING_MODEL": "AITeamVN/Vietnamese_Embedding",
    "ONNX_INTRA_OP_THREADS": "4",
    "ONNX_INTER_OP_THREADS": "1",
    "OPENROUTER_API_KEY": "mock-key-p9-not-used",
    "OPENROUTER_BASE_URL": "http://mock-openrouter:9101/api",
    "JEV_MODEL": "typesafe/jev-1.14",
    "JEV_ENABLED": "true",
    "REWRITER_MODEL": "deepseek/deepseek-v4.1-flash",
    "GENERATOR_MODEL": "deepseek/deepseek-v4.1-flash",
    "SETTINGS_KEY": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("="),
    "COOKIE_SECURE": "false",
    "ALLOWED_ORIGINS": f"http://127.0.0.1:{port}",
    "BOOTSTRAP_SUPER_ADMIN_EMAIL": "p9-admin@example.com",
    "BOOTSTRAP_SUPER_ADMIN_PASSWORD": secrets.token_hex(16),
    "APP_TIMEZONE": "Asia/Ho_Chi_Minh",
    "DAILY_BUDGET_USD": "100.00",
    "GUEST_HOURLY_QUOTA": "1000",
    "USER_DAILY_QUOTA": "100",
    "MAX_CONCURRENT_CHATS": "20",
    "MOCK_LLM_DELAY_MS": "1500",
    "API_IMAGE": "vn-tl-p9-load-api:local",
    "EMBEDDING_IMAGE": "vn-tl-p9-load-embedding:local",
    "WEB_CHAT_IMAGE": "vn-tl-p9-load-web-chat:local",
    "WEB_ADMIN_IMAGE": "vn-tl-p9-load-web-admin:local",
}
env_path.write_text("".join(f"{key}={value}\n" for key, value in values.items()), encoding="utf-8")
PY
chmod 600 "$ENV_FILE"

cat > "$OVERRIDE" <<YAML
services:
  mock-openrouter:
    image: python:3.13-slim
    command: ["python", "/fixtures/mock-openrouter.py"]
    environment:
      MOCK_HOST: "0.0.0.0"
      MOCK_PORT: "9101"
      MOCK_LLM_DELAY_MS: "\${MOCK_LLM_DELAY_MS:-1500}"
      MOCK_CONTROL_FILE: "/control/mode"
    volumes:
      - "$ROOT/deploy/fixtures:/fixtures:ro"
      - "$CONTROL_DIR:/control"
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:9101/healthz', timeout=3)"]
      interval: 2s
      timeout: 3s
      retries: 30
    restart: "no"
    networks: [private]

  api:
    depends_on:
      mock-openrouter:
        condition: service_healthy
YAML

COMPOSE=(docker compose --env-file "$ENV_FILE" -f "$ROOT/deploy/docker-compose.yml" -f "$OVERRIDE" -p "$PROJECT")

cleanup() {
  local rc=$?
  if [[ "${P9_KEEP_STACK:-0}" == "1" ]]; then
    log "giữ stack $PROJECT (P9_KEEP_STACK=1); dọn bằng: ${COMPOSE[*]} down -v"
  else
    "${COMPOSE[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
  fi
  exit "$rc"
}
trap cleanup EXIT

log "build image cô lập của worktree hiện tại (tag vn-tl-p9-load-*)"
"${COMPOSE[@]}" build api embedding-service web-chat web-admin >"$RUN_DIR/build.log" 2>&1 || {
  tail -n 80 "$RUN_DIR/build.log" >&2 || true
  die "build image thất bại (xem $RUN_DIR/build.log)"
}

log "dựng stack $PROJECT (cổng 127.0.0.1:$PORT)"
if ! "${COMPOSE[@]}" up -d --wait --wait-timeout 480 >"$RUN_DIR/up.log" 2>&1; then
  tail -n 100 "$RUN_DIR/up.log" >&2 || true
  "${COMPOSE[@]}" ps >&2 || true
  "${COMPOSE[@]}" logs --tail=80 bootstrap api embedding-service >&2 || true
  die "stack không lên healthy (xem $RUN_DIR/up.log)"
fi

POSTGRES_CONTAINER="$("${COMPOSE[@]}" ps -q postgres)"
EMBEDDING_CONTAINER="$("${COMPOSE[@]}" ps -q embedding-service)"
[[ -n "$POSTGRES_CONTAINER" && -n "$EMBEDDING_CONTAINER" ]] || die "không lấy được container id postgres/embedding"

log "kiểm health qua nginx"
curl -fsS --max-time 10 "http://127.0.0.1:$PORT/healthz" | grep -q '"database":"ok"' || die "/healthz qua nginx chưa ok"
log "kiểm chứng tải/SSE/degraded (report: $REPORT_FILE)"
set +e
python3 "$ROOT/deploy/p9-resilience-test.py" \
  --base-url "http://127.0.0.1:$PORT" \
  --control-dir "$CONTROL_DIR" \
  --postgres-container "$POSTGRES_CONTAINER" \
  --embedding-container "$EMBEDDING_CONTAINER" \
  --clients "$CLIENTS" \
  --turns "$TURNS" \
  --report "$REPORT_FILE"
TEST_RC=$?
set -e

SMOKE_RC=0
if [[ "${P9_RUN_SMOKE:-1}" == "1" ]]; then
  log "chạy smoke-test qua nginx (chống buffer SSE với fixture trễ 1500ms)"
  set +e
  SMOKE_MIN_FRAME_GAP_MS=800 "$ROOT/deploy/smoke-test.sh" "http://127.0.0.1:$PORT" | tee "$SMOKE_LOG"
  SMOKE_RC=${PIPESTATUS[0]}
  set -e
fi

if (( TEST_RC != 0 || SMOKE_RC != 0 )); then
  die "kiểm chứng P9-02 thất bại (resilience=$TEST_RC smoke=$SMOKE_RC)"
fi
log "PASS: resilience + smoke qua nginx; report tại $REPORT_FILE"
