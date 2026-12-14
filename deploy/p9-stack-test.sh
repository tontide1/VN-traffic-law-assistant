#!/usr/bin/env bash
# Kiểm chứng tải/SSE/degraded P9-02 trên stack Compose cô lập, qua nginx thật.
#
#   CORPUS_DIR_HOST=/duong-dan/corpus_v2 deploy/p9-stack-test.sh
#
# Mỗi lần chạy tạo định danh (RUN_ID), thư mục (.dev-stack/p9-load/runs/<RUN_ID>), project
# Docker, cổng host, subnet, tag image riêng; từ chối nếu project/tài nguyên đã tồn tại.
# Mọi lệnh `docker compose` chạy với môi trường đã thanh lọc (chỉ PATH/HOME + biến kết nối
# Docker cần thiết) nên biến shell như OPENROUTER_*/POSTGRES_* không thể đè lên env-file;
# `compose config` hiệu lực được kiểm bằng máy trước khi build/up (không in config/khoá).
# Cleanup chỉ dọn tài nguyên đã xác nhận thuộc project của lần chạy này, không dùng
# `--remove-orphans`; khi không giữ stack thì xoá env-file tạm.
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

RUN_ROOT="$ROOT/.dev-stack/p9-load/runs"
KEEP_STACK="${P9_KEEP_STACK:-0}"
PREFLIGHT_ONLY="${P9_PREFLIGHT_ONLY:-0}"
RUN_SMOKE="${P9_RUN_SMOKE:-1}"
CLIENTS="${P9_CLIENTS:-8}"
TURNS="${P9_TURNS:-3}"
CORPUS_DIR_HOST="${CORPUS_DIR_HOST:-$ROOT/corpus_v2}"
EMBEDDING_MODEL_HOST_DIR="${EMBEDDING_MODEL_HOST_DIR:-$HOME/.cache/vn-traffic-law-assistant/vietnamese_embedding/onnx}"

die() { printf '[p9-stack] lỗi: %s\n' "$*" >&2; exit 1; }
log() { printf '[p9-stack] %s\n' "$*"; }

for tool in docker curl python3 sha256sum ss; do
  command -v "$tool" >/dev/null 2>&1 || die "thiếu công cụ '$tool'"
done
DOCKER_BIN="$(command -v docker)"

# Chỉ cho phép các biến hạ tầng tối thiểu vào tiến trình Docker/Compose; mọi biến khác của
# shell (kể cả biến trùng tên biến Compose) bị loại bởi `env -i`.
CLEAN_ENV=(PATH="$PATH" HOME="$HOME")
for var in DOCKER_HOST DOCKER_CONTEXT DOCKER_CONFIG DOCKER_TLS_VERIFY DOCKER_CERT_PATH XDG_RUNTIME_DIR TMPDIR; do
  if [[ -n "${!var:-}" ]]; then
    CLEAN_ENV+=("$var=${!var}")
  fi
done
clean_env() { env -i "${CLEAN_ENV[@]}" "$@"; }
docker_clean() { clean_env "$DOCKER_BIN" "$@"; }

docker info >/dev/null 2>&1 || die "docker daemon chưa chạy"

[[ -f "$CORPUS_DIR_HOST/MANIFEST.sha256" ]] || die "không thấy $CORPUS_DIR_HOST/MANIFEST.sha256; đặt CORPUS_DIR_HOST trỏ bản corpus đủ 86 tệp (chỉ đọc)"
( cd "$CORPUS_DIR_HOST" && sha256sum -c MANIFEST.sha256 >/dev/null ) || die "corpus_v2 không khớp MANIFEST.sha256: $CORPUS_DIR_HOST"
for artifact in model.onnx model.onnx_data tokenizer.json; do
  [[ -f "$EMBEDDING_MODEL_HOST_DIR/$artifact" ]] || die "thiếu artifact ONNX '$artifact' trong $EMBEDDING_MODEL_HOST_DIR (đặt EMBEDDING_MODEL_HOST_DIR)"
done

if [[ -n "${P9_RUN_ID:-}" ]]; then
  RUN_ID="$P9_RUN_ID"
else
  RUN_ID="$(date -u +%Y%m%d%H%M%S)-$(python3 -c 'import secrets; print(secrets.token_hex(4))')"
fi
[[ "$RUN_ID" =~ ^[a-z0-9][a-z0-9-]{5,40}$ ]] || die "RUN_ID không hợp lệ (chỉ chữ thường/số/gạch, 6-41 ký tự): $RUN_ID"
PROJECT="vn-tl-p9-$RUN_ID"
RUN_DIR="$RUN_ROOT/$RUN_ID"
ENV_FILE="$RUN_DIR/compose.env"
OVERRIDE="$RUN_DIR/compose.override.yml"
CONTROL_DIR="$RUN_DIR/control"
REPORT_FILE="${P9_REPORT:-$RUN_DIR/report.json}"
SMOKE_LOG="$RUN_DIR/smoke.log"
IMAGE_TAGS=(
  "vn-tl-p9-$RUN_ID-api:local"
  "vn-tl-p9-$RUN_ID-embedding:local"
  "vn-tl-p9-$RUN_ID-web-chat:local"
  "vn-tl-p9-$RUN_ID-web-admin:local"
)

project_resources() {
  {
    docker_clean ps -a --filter "label=com.docker.compose.project=$PROJECT" --format '{{.ID}}' 2>/dev/null || true
    docker_clean network ls --filter "label=com.docker.compose.project=$PROJECT" -q 2>/dev/null || true
    docker_clean volume ls --filter "label=com.docker.compose.project=$PROJECT" -q 2>/dev/null || true
  } | sed '/^$/d'
}

project_exists() {
  [[ -n "$(project_resources)" ]] && return 0
  docker_clean network inspect "${PROJECT}_private" >/dev/null 2>&1 && return 0
  docker_clean volume inspect "${PROJECT}_pgdata" >/dev/null 2>&1 && return 0
  docker_clean ps -a --format '{{.Names}}' 2>/dev/null | grep -q "^${PROJECT}-" && return 0
  return 1
}

# Từ chối sớm nếu định danh/project/tài nguyên đã tồn tại — không chạm gì trước khi xác nhận.
if project_exists; then
  die "project $PROJECT đã tồn tại (container/network/volume); từ chối chạy đè"
fi
if [[ -e "$RUN_DIR" ]]; then
  die "thư mục chạy đã tồn tại: $RUN_DIR; từ chối chạy đè"
fi
for tag in "${IMAGE_TAGS[@]}"; do
  if docker_clean image inspect "$tag" >/dev/null 2>&1; then
    die "image tag đã tồn tại: $tag; từ chối chạy đè"
  fi
done

# Chọn cổng host còn trống và subnet không trùng mạng Docker hiện có.
PORT="$(python3 - <<'PY'
import socket
with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
    sock.bind(("127.0.0.1", 0))
    print(sock.getsockname()[1])
PY
)"
[[ "$PORT" =~ ^[0-9]+$ ]] || die "không chọn được cổng host"
if ss -ltn 2>/dev/null | awk '{print $4}' | grep -q ":$PORT\$"; then
  die "cổng host $PORT vừa bị chiếm; thử lại"
fi
EXISTING_SUBNETS="$(
  for id in $(docker_clean network ls -q 2>/dev/null); do
    docker_clean network inspect --format '{{range .IPAM.Config}}{{.Subnet}} {{end}}' "$id" 2>/dev/null || true
  done | tr ' ' '\n' | sed '/^$/d'
)"
read -r SUBNET NGINX_IP < <(python3 - "$EXISTING_SUBNETS" <<'PY'
import ipaddress
import random
import sys

existing = []
for item in sys.argv[1].splitlines():
    try:
        existing.append(ipaddress.ip_network(item.strip(), strict=False))
    except ValueError:
        pass
for octet in random.sample(range(1, 255), 254):
    candidate = ipaddress.ip_network(f"10.231.{octet}.0/24")
    if any(candidate.overlaps(item) for item in existing):
        continue
    print(candidate, f"10.231.{octet}.10")
    raise SystemExit(0)
raise SystemExit("không còn subnet trống trong 10.231.0.0/16")
PY
) || die "không chọn được subnet cô lập"
[[ "$SUBNET" =~ ^10\.231\.[0-9]+\.0/24$ && "$NGINX_IP" =~ ^10\.231\.[0-9]+\.10$ ]] || die "subnet/IP nội bộ không hợp lệ"

umask 077
mkdir -p "$RUN_ROOT"
if ! mkdir "$RUN_DIR" 2>/dev/null; then
  die "không tạo được thư mục chạy riêng $RUN_DIR (bị chạy đè)"
fi
RUN_DIR_CREATED=1
cleanup_partial() {
  local rc=$?
  trap - EXIT
  rm -f "$ENV_FILE" "$OVERRIDE"
  rm -rf "$CONTROL_DIR"
  rmdir "$RUN_DIR" 2>/dev/null || true
  exit "$rc"
}
trap cleanup_partial EXIT
mkdir -p "$CONTROL_DIR"
chmod 700 "$RUN_DIR"
chmod 755 "$CONTROL_DIR"
printf 'normal\n' > "$CONTROL_DIR/mode"
chmod 644 "$CONTROL_DIR/mode"

# Sinh env ngẫu nhiên, không in ra terminal. Biến môi trường shell không tham gia sinh giá trị.
python3 - "$ENV_FILE" "$PROJECT" "$PORT" "$NGINX_IP" "$SUBNET" "$(cd "$CORPUS_DIR_HOST" && pwd)" "$(cd "$EMBEDDING_MODEL_HOST_DIR" && pwd)" "$RUN_ID" <<'PY'
import base64
import secrets
import sys
from pathlib import Path

env_path = Path(sys.argv[1])
project, port, nginx_ip, subnet, corpus_dir, model_dir, run_id = sys.argv[2:9]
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
    "API_IMAGE": f"vn-tl-p9-{run_id}-api:local",
    "EMBEDDING_IMAGE": f"vn-tl-p9-{run_id}-embedding:local",
    "WEB_CHAT_IMAGE": f"vn-tl-p9-{run_id}-web-chat:local",
    "WEB_ADMIN_IMAGE": f"vn-tl-p9-{run_id}-web-admin:local",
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
chmod 600 "$OVERRIDE"

COMPOSE=("$DOCKER_BIN" compose --env-file "$ENV_FILE" -f "$ROOT/deploy/docker-compose.yml" -f "$OVERRIDE" -p "$PROJECT")
compose_clean() { clean_env "${COMPOSE[@]}" "$@"; }

verify_effective_config() {
  local checker
  checker=$(cat <<'PY'
import json
import sys
from pathlib import Path

env_path, project, port, subnet, nginx_ip, run_id = sys.argv[1:7]
env = {}
for line in Path(env_path).read_text(encoding="utf-8").splitlines():
    if line and not line.startswith("#") and "=" in line:
        key, value = line.split("=", 1)
        env[key] = value
try:
    config = json.load(sys.stdin)
except ValueError:
    print("config check FAIL: không đọc được JSON compose config", file=sys.stderr)
    raise SystemExit(1)

def fail(name: str) -> None:
    print(f"config check FAIL: {name}", file=sys.stderr)
    raise SystemExit(1)

services = config.get("services")
if not isinstance(services, dict):
    fail("services")
for required in ("postgres", "embedding-service", "bootstrap", "api", "web-chat", "web-admin", "nginx", "mock-openrouter"):
    if required not in services:
        fail(f"thiếu service {required}")
api = services["api"]
api_env = api.get("environment") or {}
postgres_env = services["postgres"].get("environment") or {}
mock = services["mock-openrouter"]
mock_env = mock.get("environment") or {}

expected_mock_url = "http://mock-openrouter:9101/api"
fake_key = "mock-key-p9-not-used"
if env.get("OPENROUTER_BASE_URL") != expected_mock_url or api_env.get("OPENROUTER_BASE_URL") != expected_mock_url:
    fail("OPENROUTER_BASE_URL (phải chỉ tới mock)")
if env.get("OPENROUTER_API_KEY") != fake_key or api_env.get("OPENROUTER_API_KEY") != fake_key:
    fail("OPENROUTER_API_KEY (phải là khoá giả)")
if any(isinstance(value, str) and value.startswith("sk-or-") for value in api_env.values()):
    fail("phát hiện khoá giả trang thật trong api environment")
if api_env.get("EMBEDDING_BASE_URL") != "http://embedding-service:8002":
    fail("EMBEDDING_BASE_URL")
if api_env.get("SETTINGS_KEY") != env.get("SETTINGS_KEY") or not env.get("SETTINGS_KEY"):
    fail("SETTINGS_KEY (phải khớp env-file)")
if postgres_env.get("POSTGRES_PASSWORD") != env.get("POSTGRES_PASSWORD"):
    fail("POSTGRES_PASSWORD (phải khớp env-file)")
if f"://{env.get('POSTGRES_USER')}:{env.get('POSTGRES_PASSWORD')}@" not in str(api_env.get("DATABASE_URL", "")):
    fail("DATABASE_URL (phải dùng mật khẩu sinh cho lần chạy)")
if api_env.get("TRUSTED_PROXY_IPS") != nginx_ip:
    fail("TRUSTED_PROXY_IPS (phải đúng IP nginx riêng)")
if api.get("image") != env.get("API_IMAGE") or not str(env.get("API_IMAGE", "")).startswith(f"vn-tl-p9-{run_id}-"):
    fail("image api không thuộc lần chạy")
if services["embedding-service"].get("image") != env.get("EMBEDDING_IMAGE"):
    fail("image embedding không thuộc lần chạy")
if services["web-chat"].get("image") != env.get("WEB_CHAT_IMAGE") or services["web-admin"].get("image") != env.get("WEB_ADMIN_IMAGE"):
    fail("image web không thuộc lần chạy")
if mock_env.get("MOCK_CONTROL_FILE") != "/control/mode" or mock_env.get("MOCK_LLM_DELAY_MS") != "1500":
    fail("mock-openrouter environment")
deps = api.get("depends_on") or {}
if "mock-openrouter" not in deps:
    fail("api chưa depends_on mock-openrouter")
ports = services["nginx"].get("ports") or []
if len(ports) != 1:
    fail("nginx phải publish đúng một cổng")
port_entry = ports[0]
if str(port_entry.get("published")) != str(port) or str(port_entry.get("target")) != "80":
    fail("cổng nginx")
if port_entry.get("host_ip") not in ("127.0.0.1", "::1", "localhost"):
    fail("host_ip nginx phải loopback")
for name, service in services.items():
    if name != "nginx" and service.get("ports"):
        fail(f"service {name} không được publish cổng")
network_conf = ((config.get("networks") or {}).get("private") or {}).get("ipam", {}).get("config", [])
if not network_conf or network_conf[0].get("subnet") != subnet:
    fail("subnet private không thuộc lần chạy")
nginx_net = ((services["nginx"].get("networks") or {}).get("private") or {})
if nginx_net.get("ipv4_address") != nginx_ip:
    fail("IP nginx riêng")
api_mounts = {item.get("target"): item for item in (api.get("volumes") or [])}
if not api_mounts.get("/srv/corpus_v2", {}).get("read_only"):
    fail("corpus mount phải read_only")
embedding_mounts = {item.get("target"): item for item in (services["embedding-service"].get("volumes") or [])}
if not embedding_mounts.get("/models", {}).get("read_only"):
    fail("model mount phải read_only")
print("config hiệu lực OK: chỉ mock OpenRouter + khoá giả + project/cổng/subnet/image riêng")
PY
)
  if ! compose_clean config --format json | python3 -c "$checker" "$ENV_FILE" "$PROJECT" "$PORT" "$SUBNET" "$NGINX_IP" "$RUN_ID"; then
    die "cấu hình Compose hiệu lực không đạt kiểm cô lập (không in config/khoá)"
  fi
}

BUILD_ATTEMPTED=0
UP_ATTEMPTED=0
cleanup() {
  local rc=$?
  trap - EXIT
  if [[ "$KEEP_STACK" == "1" ]]; then
    log "giữ stack $PROJECT (P9_KEEP_STACK=1); env tạm: $ENV_FILE (quyền 600); dọn bằng:"
    printf '  env -i PATH=%q HOME=%q %q compose --env-file %q -f %q -f %q -p %q down -v\n' \
      "$PATH" "$HOME" "$DOCKER_BIN" "$ENV_FILE" "$ROOT/deploy/docker-compose.yml" "$OVERRIDE" "$PROJECT"
    exit "$rc"
  fi
  if [[ "$UP_ATTEMPTED" == "1" ]]; then
    local resources
    resources="$(project_resources || true)"
    if [[ -n "$resources" ]]; then
      if ! compose_clean down -v >/dev/null 2>&1; then
        printf '[p9-stack] cảnh báo: không dọn được project %s; không ép xoá tài nguyên khác\n' "$PROJECT" >&2
      fi
    fi
  fi
  if [[ "$BUILD_ATTEMPTED" == "1" ]]; then
    for tag in "${IMAGE_TAGS[@]}"; do
      if docker_clean image inspect "$tag" >/dev/null 2>&1; then
        docker_clean image rm "$tag" >/dev/null 2>&1 || true
      fi
    done
  fi
  if [[ "$RUN_DIR_CREATED" == "1" ]]; then
    rm -f "$ENV_FILE" "$OVERRIDE"
    rm -rf "$CONTROL_DIR"
    if [[ "$PREFLIGHT_ONLY" == "1" ]]; then
      rmdir "$RUN_DIR" 2>/dev/null || true
    fi
  fi
  exit "$rc"
}
trap cleanup EXIT

verify_effective_config
if [[ "$PREFLIGHT_ONLY" == "1" ]]; then
  log "P9_PREFLIGHT_ONLY=1: đã kiểm cô lập config, không build/up; RUN_ID=$RUN_ID"
  exit 0
fi

log "RUN_ID=$RUN_ID project=$PROJECT dir=${RUN_DIR#$ROOT/} port=$PORT subnet=$SUBNET"
log "build image cô lập của worktree hiện tại (tag vn-tl-p9-$RUN_ID-*)"
BUILD_ATTEMPTED=1
if ! compose_clean build api embedding-service web-chat web-admin >"$RUN_DIR/build.log" 2>&1; then
  tail -n 80 "$RUN_DIR/build.log" >&2 || true
  die "build image thất bại (xem $RUN_DIR/build.log); chưa chạm project/volume"
fi

log "dựng stack $PROJECT (cổng 127.0.0.1:$PORT)"
UP_ATTEMPTED=1
if ! compose_clean up -d --wait --wait-timeout 480 >"$RUN_DIR/up.log" 2>&1; then
  tail -n 100 "$RUN_DIR/up.log" >&2 || true
  compose_clean ps >&2 || true
  compose_clean logs --tail=80 bootstrap api embedding-service >&2 || true
  die "stack không lên healthy (xem $RUN_DIR/up.log)"
fi

POSTGRES_CONTAINER="$(compose_clean ps -q postgres)"
EMBEDDING_CONTAINER="$(compose_clean ps -q embedding-service)"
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
if [[ "$RUN_SMOKE" == "1" ]]; then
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
