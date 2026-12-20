#!/usr/bin/env bash
# Nghiệm thu lõi MCP Chặng 1 (T07) qua Nginx TLS thật, tải hỗn hợp MCP + chat/auth.
#
#   CORPUS_DIR_HOST=/duong-dan/corpus_v2 deploy/t07-stack-test.sh
#
# Dựng project Compose cô lập theo từng lần chạy (project/cổng/subnet/image/thư mục riêng),
# Nginx thật nghe TLS tự ký cục bộ (chỉ publish loopback), MCP_AUTH_MODE=static_token (không
# bao giờ `none`), OpenRouter thay bằng fixture nội bộ để chat chạy offline, PostgreSQL/pgvector
# và embedding-service ONNX thật. Chạy client MCP độc lập rồi smoke /api/* qua cùng TLS proxy.
set -euo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

RUN_ROOT="$ROOT/.dev-stack/t07/runs"
KEEP_STACK="${T07_KEEP_STACK:-0}"
PREFLIGHT_ONLY="${T07_PREFLIGHT_ONLY:-0}"
RUN_SMOKE="${T07_RUN_SMOKE:-1}"
MOCK_LLM_DELAY_MS="${MOCK_LLM_DELAY_MS:-600}"
CORPUS_DIR_HOST="${CORPUS_DIR_HOST:-$ROOT/corpus_v2}"
EMBEDDING_MODEL_HOST_DIR="${EMBEDDING_MODEL_HOST_DIR:-$HOME/.cache/vn-traffic-law-assistant/vietnamese_embedding/onnx}"

die() { printf '[t07-stack] lỗi: %s\n' "$*" >&2; exit 1; }
log() { printf '[t07-stack] %s\n' "$*"; }

for tool in docker python3 sha256sum ss openssl; do
  command -v "$tool" >/dev/null 2>&1 || die "thiếu công cụ '$tool'"
done
DOCKER_BIN="$(command -v docker)"

# Môi trường sạch cho Docker/Compose để biến shell không đè lên env-file sinh riêng.
CLEAN_ENV=(PATH="$PATH" HOME="$HOME")
for var in DOCKER_HOST DOCKER_CONTEXT DOCKER_CONFIG DOCKER_TLS_VERIFY DOCKER_CERT_PATH XDG_RUNTIME_DIR TMPDIR; do
  if [[ -n "${!var:-}" ]]; then
    CLEAN_ENV+=("$var=${!var}")
  fi
done
clean_env() { env -i "${CLEAN_ENV[@]}" "$@"; }
docker_clean() { clean_env "$DOCKER_BIN" "$@"; }

docker info >/dev/null 2>&1 || die "docker daemon chưa chạy"

[[ -f "$CORPUS_DIR_HOST/MANIFEST.sha256" ]] || die "không thấy $CORPUS_DIR_HOST/MANIFEST.sha256; đặt CORPUS_DIR_HOST trỏ bản corpus đủ (chỉ đọc)"
( cd "$CORPUS_DIR_HOST" && sha256sum -c MANIFEST.sha256 >/dev/null ) || die "corpus_v2 không khớp MANIFEST.sha256: $CORPUS_DIR_HOST"
for artifact in model.onnx model.onnx_data tokenizer.json; do
  [[ -f "$EMBEDDING_MODEL_HOST_DIR/$artifact" ]] || die "thiếu artifact ONNX '$artifact' trong $EMBEDDING_MODEL_HOST_DIR (đặt EMBEDDING_MODEL_HOST_DIR)"
done

if [[ -n "${T07_RUN_ID:-}" ]]; then
  RUN_ID="$T07_RUN_ID"
else
  RUN_ID="$(date -u +%Y%m%d%H%M%S)-$(python3 -c 'import secrets; print(secrets.token_hex(4))')"
fi
[[ "$RUN_ID" =~ ^[a-z0-9][a-z0-9-]{5,40}$ ]] || die "RUN_ID không hợp lệ (chỉ chữ thường/số/gạch, 6-41 ký tự): $RUN_ID"
PROJECT="vn-tl-t07-$RUN_ID"
RUN_DIR="$RUN_ROOT/$RUN_ID"
ENV_FILE="$RUN_DIR/compose.env"
TOKEN_FILE="$RUN_DIR/mcp-token"
CONFIG_FILE="$RUN_DIR/t07-config.json"
OVERRIDE="$RUN_DIR/compose.override.yml"
TLS_DIR="$RUN_DIR/tls"
TLS_KEY="$TLS_DIR/server.key"
TLS_CERT="$TLS_DIR/server.crt"
TLS_NGINX_CONF="$RUN_DIR/nginx.tls.conf"
REPORT_FILE="${T07_REPORT:-$RUN_DIR/report.json}"
SMOKE_LOG="$RUN_DIR/smoke.log"
IMAGE_TAGS=(
  "vn-tl-t07-$RUN_ID-api:local"
  "vn-tl-t07-$RUN_ID-embedding:local"
  "vn-tl-t07-$RUN_ID-web-chat:local"
  "vn-tl-t07-$RUN_ID-web-admin:local"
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
    candidate = ipaddress.ip_network(f"10.232.{octet}.0/24")
    if any(candidate.overlaps(item) for item in existing):
        continue
    print(candidate, f"10.232.{octet}.10")
    raise SystemExit(0)
raise SystemExit("không còn subnet trống trong 10.232.0.0/16")
PY
) || die "không chọn được subnet cô lập"
[[ "$SUBNET" =~ ^10\.232\.[0-9]+\.0/24$ && "$NGINX_IP" =~ ^10\.232\.[0-9]+\.10$ ]] || die "subnet/IP nội bộ không hợp lệ"

umask 077
mkdir -p "$RUN_ROOT"
if ! mkdir "$RUN_DIR" 2>/dev/null; then
  die "không tạo được thư mục chạy riêng $RUN_DIR (bị chạy đè)"
fi
RUN_DIR_CREATED=1
cleanup_partial() {
  local rc=$?
  trap - EXIT
  rm -f "$ENV_FILE" "$OVERRIDE" "$TOKEN_FILE" "$TLS_KEY"
  rmdir "$TLS_DIR" 2>/dev/null || true
  rmdir "$RUN_DIR" 2>/dev/null || true
  exit "$rc"
}
trap cleanup_partial EXIT
chmod 700 "$RUN_DIR"
mkdir -p "$TLS_DIR"
chmod 700 "$TLS_DIR"

# Sinh env ngẫu nhiên, không in giá trị ra terminal. Token MCP chỉ nằm trong env-file 600
# và tệp token riêng 600; client đọc từ tệp, không truyền qua dòng lệnh.
python3 - "$ENV_FILE" "$TOKEN_FILE" "$PROJECT" "$PORT" "$NGINX_IP" "$SUBNET" \
  "$(cd "$CORPUS_DIR_HOST" && pwd)" "$(cd "$EMBEDDING_MODEL_HOST_DIR" && pwd)" "$RUN_ID" "$MOCK_LLM_DELAY_MS" <<'PY'
import base64
import secrets
import sys
from pathlib import Path

env_path = Path(sys.argv[1])
token_path = Path(sys.argv[2])
project, port, nginx_ip, subnet, corpus_dir, model_dir, run_id, delay_ms = sys.argv[3:11]
token = secrets.token_urlsafe(32)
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
    "OPENROUTER_API_KEY": "mock-key-t07-not-used",
    "OPENROUTER_BASE_URL": "http://mock-openrouter:9101/api",
    "JEV_MODEL": "typesafe/jev-1.14",
    "JEV_ENABLED": "true",
    "REWRITER_MODEL": "deepseek/deepseek-v4.1-flash",
    "GENERATOR_MODEL": "deepseek/deepseek-v4.1-flash",
    "SETTINGS_KEY": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("="),
    "COOKIE_SECURE": "false",
    "ALLOWED_ORIGINS": f"https://localhost:{port},https://127.0.0.1:{port}",
    "MCP_AUTH_MODE": "static_token",
    "MCP_STATIC_TOKEN": token,
    "MCP_ALLOWED_HOSTS": f"localhost:{port},127.0.0.1:{port}",
    "MCP_IP_HOURLY_QUOTA": "60",
    "MCP_ACCOUNT_DAILY_QUOTA": "120",
    "MAX_CONCURRENT_MCP": "10",
    "MCP_DAILY_BUDGET_USD": "1.00",
    "BOOTSTRAP_SUPER_ADMIN_EMAIL": "t07-admin@example.com",
    "BOOTSTRAP_SUPER_ADMIN_PASSWORD": secrets.token_hex(16),
    "APP_TIMEZONE": "Asia/Ho_Chi_Minh",
    "DAILY_BUDGET_USD": "100.00",
    "GUEST_HOURLY_QUOTA": "1000",
    "USER_DAILY_QUOTA": "100",
    "MAX_CONCURRENT_CHATS": "20",
    "MOCK_LLM_DELAY_MS": delay_ms,
    "API_IMAGE": f"vn-tl-t07-{run_id}-api:local",
    "EMBEDDING_IMAGE": f"vn-tl-t07-{run_id}-embedding:local",
    "WEB_CHAT_IMAGE": f"vn-tl-t07-{run_id}-web-chat:local",
    "WEB_ADMIN_IMAGE": f"vn-tl-t07-{run_id}-web-admin:local",
}
env_path.write_text("".join(f"{key}={value}\n" for key, value in values.items()), encoding="utf-8")
token_path.write_text(token + "\n", encoding="utf-8")
PY
chmod 600 "$ENV_FILE" "$TOKEN_FILE"

# Cấu hình không bí mật cho report nghiệm thu (lấy từ TOML hiệu lực + env-file).
python3 - "$CONFIG_FILE" "$ENV_FILE" "$ROOT/backend/config/pipeline.toml" <<'PY'
import json
import sys
import tomllib
from pathlib import Path

config_path = Path(sys.argv[1])
env = {}
for line in Path(sys.argv[2]).read_text(encoding="utf-8").splitlines():
    if line and "=" in line:
        key, value = line.split("=", 1)
        env[key] = value
pipeline = tomllib.loads(Path(sys.argv[3]).read_text(encoding="utf-8"))
mcp = pipeline.get("mcp", {})
config = {
    "mcp_auth_mode": env["MCP_AUTH_MODE"],
    "max_concurrent_mcp": int(env["MAX_CONCURRENT_MCP"]),
    "max_concurrent_mcp_per_principal": 3,
    "mcp_ip_hourly_quota": int(env["MCP_IP_HOURLY_QUOTA"]),
    "mcp_account_daily_quota": int(env["MCP_ACCOUNT_DAILY_QUOTA"]),
    "max_concurrent_chats": int(env["MAX_CONCURRENT_CHATS"]),
    "mcp_allow_rerank": bool(mcp.get("allow_rerank", False)),
    "mcp_default_rerank": bool(mcp.get("default_rerank", False)),
    "mcp_call_deadline_seconds": float(mcp.get("call_deadline_seconds", 0)),
    "mcp_slot_timeout_seconds": float(mcp.get("slot_timeout_seconds", 0)),
    "mcp_db_timeout_seconds": float(mcp.get("db_timeout_seconds", 0)),
    "turn_deadline_seconds": float(pipeline.get("turn", {}).get("deadline_seconds", 0)),
    "mock_llm_delay_ms": int(env["MOCK_LLM_DELAY_MS"]),
    "tls": "self-signed cục bộ (nginx nghe TLS, chỉ publish loopback)",
    "openrouter": "mock-openrouter nội bộ (không gọi mạng thật)",
    "mcp_static_token": "sinh ngẫu nhiên cho lần chạy (không ghi vào report)",
}
config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY

# Chứng chỉ tự ký chỉ tin cho localhost/127.0.0.1 của phiên thử nghiệm.
openssl req -x509 -newkey rsa:2048 -nodes -days 2 \
  -keyout "$TLS_KEY" -out "$TLS_CERT" \
  -subj "/CN=localhost" \
  -addext "subjectAltName=DNS:localhost,IP:127.0.0.1" >/dev/null 2>&1
chmod 600 "$TLS_KEY"
chmod 644 "$TLS_CERT"

# Kiểm bất biến /mcp trong deploy/nginx.conf rồi sinh bản TLS cục bộ đúng từ tệp đó.
python3 - "$ROOT/deploy/nginx.conf" "$TLS_NGINX_CONF" <<'PY'
import re
import sys
from pathlib import Path

source = Path(sys.argv[1]).read_text(encoding="utf-8")
match = re.search(r"location = /mcp \{(.*?)\n        \}", source, re.DOTALL)
if match is None:
    raise SystemExit("nginx.conf thiếu location = /mcp")
block = match.group(1)
required = [
    "set $api_backend api:8000;",
    "proxy_pass http://$api_backend;",
    "proxy_buffering off;",
    "proxy_cache off;",
    'add_header X-Accel-Buffering "no" always;',
    "include /etc/nginx/snippets/security-headers.conf;",
]
for item in required:
    if item not in block:
        raise SystemExit(f"location /mcp thiếu: {item}")
if "return 30" in block or "rewrite " in block:
    raise SystemExit("location /mcp không được chuyển hướng/rewrite gây 307")
for item in (
    "resolver 127.0.0.11 valid=10s ipv6=off;",
    "proxy_set_header X-Real-IP $remote_addr;",
):
    if item not in source:
        raise SystemExit(f"nginx.conf thiếu: {item}")

tls = source.replace(
    "listen 80 default_server;",
    "listen 80 ssl default_server;\n"
    "        ssl_certificate /etc/nginx/tls/server.crt;\n"
    "        ssl_certificate_key /etc/nginx/tls/server.key;\n"
    "        ssl_protocols TLSv1.2 TLSv1.3;",
    1,
)
if tls == source:
    raise SystemExit("không thay được listen 80 thành TLS")
# Healthcheck nội bộ dùng HTTP riêng (busybox wget không có cờ bỏ qua chứng chỉ).
health = (
    "    server {\n"
    "        listen 8081;\n"
    "        server_name localhost;\n"
    "        location = /nginx-health {\n"
    "            access_log off;\n"
    '            return 200 "ok\\n";\n'
    "        }\n"
    "    }\n"
)
head, sep, tail = tls.rpartition("}")
if not sep:
    raise SystemExit("nginx.conf không đóng khối http")
Path(sys.argv[2]).write_text(head + health + sep + tail, encoding="utf-8")
PY
chmod 600 "$TLS_NGINX_CONF"

cat > "$OVERRIDE" <<YAML
services:
  mock-openrouter:
    image: python:3.13-slim
    command: ["python", "/fixtures/mock-openrouter.py"]
    environment:
      MOCK_HOST: "0.0.0.0"
      MOCK_PORT: "9101"
      MOCK_LLM_DELAY_MS: "\${MOCK_LLM_DELAY_MS:-600}"
    volumes:
      - "$ROOT/deploy/fixtures:/fixtures:ro"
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

  nginx:
    volumes:
      - "$TLS_NGINX_CONF:/etc/nginx/nginx.conf:ro"
      - "$ROOT/deploy/security-headers.conf:/etc/nginx/snippets/security-headers.conf:ro"
      - "$TLS_DIR:/etc/nginx/tls:ro"
    healthcheck:
      test: ["CMD", "wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8081/nginx-health"]
      interval: 5s
      timeout: 5s
      retries: 12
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

env_path, project, port, subnet, nginx_ip, run_id, tls_conf, tls_dir, root = sys.argv[1:10]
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
token = env.get("MCP_STATIC_TOKEN", "")

if env.get("OPENROUTER_BASE_URL") != "http://mock-openrouter:9101/api" or api_env.get("OPENROUTER_BASE_URL") != "http://mock-openrouter:9101/api":
    fail("OPENROUTER_BASE_URL (phải chỉ tới mock)")
if api_env.get("OPENROUTER_API_KEY") != "mock-key-t07-not-used":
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
if api.get("image") != env.get("API_IMAGE") or not str(env.get("API_IMAGE", "")).startswith(f"vn-tl-t07-{run_id}-"):
    fail("image api không thuộc lần chạy")
if services["embedding-service"].get("image") != env.get("EMBEDDING_IMAGE"):
    fail("image embedding không thuộc lần chạy")
if services["web-chat"].get("image") != env.get("WEB_CHAT_IMAGE") or services["web-admin"].get("image") != env.get("WEB_ADMIN_IMAGE"):
    fail("image web không thuộc lần chạy")
if mock_env.get("MOCK_CONTROL_FILE") is not None:
    fail("mock-openrouter không cần control file")
if "mock-openrouter" not in (api.get("depends_on") or {}):
    fail("api chưa depends_on mock-openrouter")

if api_env.get("MCP_AUTH_MODE") != "static_token":
    fail("MCP_AUTH_MODE phải là static_token cho thử nghiệm TLS")
if any(value == "none" for value in api_env.values()):
    fail("không được publish MCP_AUTH_MODE=none")
if api_env.get("MCP_STATIC_TOKEN") != token or len(token) < 32 or any(char.isspace() for char in token) or len(set(token)) < 8:
    fail("MCP_STATIC_TOKEN (phải sinh cho lần chạy, đủ mạnh)")
expected_hosts = f"localhost:{port},127.0.0.1:{port}"
if api_env.get("MCP_ALLOWED_HOSTS") != expected_hosts:
    fail("MCP_ALLOWED_HOSTS (phải kèm cổng tường minh)")
if api_env.get("MCP_IP_HOURLY_QUOTA") != "60" or api_env.get("MAX_CONCURRENT_MCP") != "10":
    fail("quota/trần đồng thời MCP")
if api_env.get("MCP_DAILY_BUDGET_USD") != "1.00" or api_env.get("COOKIE_SECURE") != "false":
    fail("MCP_DAILY_BUDGET_USD/COOKIE_SECURE")
expected_origins = f"https://localhost:{port},https://127.0.0.1:{port}"
if api_env.get("ALLOWED_ORIGINS") != expected_origins:
    fail("ALLOWED_ORIGINS (phải đúng HTTPS origin của lần chạy)")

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

nginx_volumes = {item.get("target"): item for item in (services["nginx"].get("volumes") or [])}
conf_mount = nginx_volumes.get("/etc/nginx/nginx.conf") or {}
if Path(str(conf_mount.get("source", ""))).resolve() != Path(tls_conf).resolve():
    fail("nginx phải mount cấu hình TLS cục bộ")
tls_mount = nginx_volumes.get("/etc/nginx/tls") or {}
if Path(str(tls_mount.get("source", ""))).resolve() != Path(tls_dir).resolve():
    fail("nginx phải mount thư mục chứng chỉ TLS")
headers_mount = nginx_volumes.get("/etc/nginx/snippets/security-headers.conf") or {}
if Path(str(headers_mount.get("source", ""))).resolve() != (Path(root) / "deploy" / "security-headers.conf").resolve():
    fail("nginx phải mount security-headers.conf")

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
print("config hiệu lực OK: static_token + TLS cục bộ + mock OpenRouter + project/cổng/subnet/image riêng")
PY
)
  if ! compose_clean config --format json | python3 -c "$checker" "$ENV_FILE" "$PROJECT" "$PORT" "$SUBNET" "$NGINX_IP" "$RUN_ID" "$TLS_NGINX_CONF" "$TLS_DIR" "$ROOT"; then
    die "cấu hình Compose hiệu lực không đạt kiểm cô lập (không in config/khoá)"
  fi
}

BUILD_ATTEMPTED=0
UP_ATTEMPTED=0
BLOCKER_NAME=""
cleanup() {
  local rc=$?
  trap - EXIT
  if [[ -n "$BLOCKER_NAME" ]]; then
    docker_clean rm -f "$BLOCKER_NAME" >/dev/null 2>&1 || true
  fi
  if [[ "$KEEP_STACK" == "1" ]]; then
    log "giữ stack $PROJECT (T07_KEEP_STACK=1); env tạm: $ENV_FILE (quyền 600); token: $TOKEN_FILE; dọn bằng:"
    printf '  env -i PATH=%q HOME=%q %q compose --env-file %q -f %q -f %q -p %q down -v\n' \
      "$PATH" "$HOME" "$DOCKER_BIN" "$ENV_FILE" "$ROOT/deploy/docker-compose.yml" "$OVERRIDE" "$PROJECT"
    exit "$rc"
  fi
  if [[ "$UP_ATTEMPTED" == "1" ]]; then
    local resources
    resources="$(project_resources || true)"
    if [[ -n "$resources" ]]; then
      if ! compose_clean down -v >/dev/null 2>&1; then
        printf '[t07-stack] cảnh báo: không dọn được project %s; không ép xoá tài nguyên khác\n' "$PROJECT" >&2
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
    rm -f "$ENV_FILE" "$OVERRIDE" "$TOKEN_FILE" "$TLS_KEY" "$TLS_NGINX_CONF"
    if [[ "$PREFLIGHT_ONLY" == "1" ]]; then
      rm -f "$TLS_CERT" "$CONFIG_FILE"
    fi
    rmdir "$TLS_DIR" 2>/dev/null || true
    if [[ "$PREFLIGHT_ONLY" == "1" ]]; then
      rmdir "$RUN_DIR" 2>/dev/null || true
    fi
  fi
  exit "$rc"
}
trap cleanup EXIT

verify_effective_config
if [[ "$PREFLIGHT_ONLY" == "1" ]]; then
  log "T07_PREFLIGHT_ONLY=1: đã kiểm cô lập + TLS config, không build/up; RUN_ID=$RUN_ID"
  exit 0
fi

log "RUN_ID=$RUN_ID project=$PROJECT dir=${RUN_DIR#$ROOT/} port=$PORT subnet=$SUBNET (TLS cục bộ)"
log "build image cô lập của worktree hiện tại (tag vn-tl-t07-$RUN_ID-*)"
BUILD_ATTEMPTED=1
if ! compose_clean build api embedding-service web-chat web-admin >"$RUN_DIR/build.log" 2>&1; then
  tail -n 80 "$RUN_DIR/build.log" >&2 || true
  die "build image thất bại (xem $RUN_DIR/build.log); chưa chạm project/volume"
fi

log "dựng stack $PROJECT (https://localhost:$PORT, chỉ loopback)"
UP_ATTEMPTED=1
if ! compose_clean up -d --wait --wait-timeout 600 >"$RUN_DIR/up.log" 2>&1; then
  tail -n 100 "$RUN_DIR/up.log" >&2 || true
  compose_clean ps >&2 || true
  compose_clean logs --tail=80 bootstrap api embedding-service nginx >&2 || true
  die "stack không lên healthy (xem $RUN_DIR/up.log)"
fi

POSTGRES_CONTAINER="$(compose_clean ps -q postgres)"
[[ -n "$POSTGRES_CONTAINER" ]] || die "không lấy được container id postgres"

log "kiểm health TLS qua nginx"
curl -fsS --max-time 10 --cacert "$TLS_CERT" "https://localhost:$PORT/nginx-health" >/dev/null ||
  die "/nginx-health qua TLS chưa ok"
curl -fsS --max-time 10 --cacert "$TLS_CERT" "https://localhost:$PORT/healthz" | grep -q '"database":"ok"' ||
  die "/healthz qua TLS chưa ok"

log "chạy client MCP độc lập + tải hỗn hợp (report: $REPORT_FILE)"
set +e
python3 "$ROOT/deploy/t07-core-gate.py" \
  --base-url "https://localhost:$PORT" \
  --origin "https://localhost:$PORT" \
  --ca-cert "$TLS_CERT" \
  --token-file "$TOKEN_FILE" \
  --postgres-container "$POSTGRES_CONTAINER" \
  --postgres-user traffic_law \
  --postgres-db traffic_law \
  --config "$CONFIG_FILE" \
  --report "$REPORT_FILE"
CORE_RC=$?
set -e

log "kiểm DNS động của /mcp sau khi recreate api (không reload nginx)"
OLD_API_IP="$(docker_clean inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$(compose_clean ps -q api)")"
# Gỡ container api cũ để nhả IP, giữ tạm IP đó bằng container trung tính buộc api mới nhận IP
# khác — chứng minh nginx tự tái phân giải theo DNS thay vì trúng cache IP cũ.
if ! compose_clean rm -sf api >"$RUN_DIR/api-remove.log" 2>&1; then
  tail -n 40 "$RUN_DIR/api-remove.log" >&2 || true
  die "không gỡ được container api cũ"
fi
BLOCKER_NAME="vn-tl-t07-blocker-$RUN_ID"
if ! docker_clean run -d --name "$BLOCKER_NAME" --network "${PROJECT}_private" --ip "$OLD_API_IP" alpine:3.20 sleep 180 >"$RUN_DIR/blocker.log" 2>&1; then
  tail -n 20 "$RUN_DIR/blocker.log" >&2 || true
  die "không giữ được IP cũ của api để kiểm DNS động"
fi
if ! compose_clean up -d --no-deps --force-recreate --wait --wait-timeout 120 api >"$RUN_DIR/api-recreate.log" 2>&1; then
  tail -n 60 "$RUN_DIR/api-recreate.log" >&2 || true
  die "recreate api thất bại (xem $RUN_DIR/api-recreate.log)"
fi
NEW_API_IP="$(docker_clean inspect --format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}' "$(compose_clean ps -q api)")"
python3 - "$TOKEN_FILE" "$TLS_CERT" "https://localhost:$PORT" "$OLD_API_IP" "$NEW_API_IP" "$RUN_DIR/dns-check.json" <<'PY'
import http.client
import json
import ssl
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

token = Path(sys.argv[1]).read_text(encoding="utf-8").strip()
ca_cert, base_url, old_ip, new_ip, output = sys.argv[2:7]
parts = urlsplit(base_url)
context = ssl.create_default_context(cafile=ca_cert)
body = json.dumps(
    {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "t07-dns-check", "version": "1.0"},
        },
    }
).encode("utf-8")
headers = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    "Authorization": f"Bearer {token}",
}
started = time.monotonic()
attempts = 0
last_status = None
while time.monotonic() - started < 30.0:
    attempts += 1
    conn = http.client.HTTPSConnection(parts.hostname or "localhost", parts.port or 443, context=context, timeout=5)
    try:
        conn.request("POST", "/mcp", body=body, headers=headers)
        response = conn.getresponse()
        payload = response.read()
        last_status = response.status
        if response.status == 200 and json.loads(payload.decode("utf-8"))["result"]["protocolVersion"] == "2025-11-25":
            if old_ip == new_ip:
                raise SystemExit("api nhận lại IP cũ; không chứng minh được DNS động")
            break
    except OSError as exc:
        last_status = str(exc)
    finally:
        conn.close()
    time.sleep(0.5)
else:
    raise SystemExit(f"DNS động /mcp không tự phục hồi sau recreate api (lần cuối: {last_status})")
result = {
    "old_api_ip": old_ip,
    "new_api_ip": new_ip,
    "api_ip_changed": old_ip != new_ip,
    "recovered_without_nginx_reload": True,
    "attempts": attempts,
    "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
}
Path(output).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print("PASS  dns_dynamic: " + json.dumps(result, ensure_ascii=False))
PY
docker_clean rm -f "$BLOCKER_NAME" >/dev/null 2>&1 || true
BLOCKER_NAME=""

SMOKE_RC=0
if [[ "$RUN_SMOKE" == "1" ]]; then
  log "chạy lại smoke-test /api/* qua cùng TLS proxy (chống buffer SSE với fixture trễ ${MOCK_LLM_DELAY_MS}ms)"
  set +e
  CURL_CA_BUNDLE="$TLS_CERT" SMOKE_ORIGIN="https://localhost:$PORT" SMOKE_MIN_FRAME_GAP_MS=350 \
    "$ROOT/deploy/smoke-test.sh" "https://localhost:$PORT" | tee "$SMOKE_LOG"
  SMOKE_RC=${PIPESTATUS[0]}
  set -e
fi

if (( CORE_RC != 0 || SMOKE_RC != 0 )); then
  die "kiểm chứng T07 thất bại (core=$CORE_RC smoke=$SMOKE_RC)"
fi
log "PASS T07: MCP qua Nginx TLS + tải hỗn hợp + smoke /api/*; report tại $REPORT_FILE"
