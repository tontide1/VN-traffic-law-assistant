#!/usr/bin/env bash
# Smoke test stack Compose (P8-04): chạy sau khi `docker compose up` trên môi trường sạch.
#
#   deploy/smoke-test.sh [base-url]
#
# Mặc định `http://127.0.0.1:8088` (khớp `NGINX_PORT` trong deploy/.env.example). Script chỉ
# gọi qua nginx — không gọi thẳng container — nên kiểm luôn cấu hình proxy, route Chat/Admin,
# việc giữ `%2F` và việc SSE không bị buffer.
#
# `SMOKE_ORIGIN` (mặc định = base-url) phải nằm trong ALLOWED_ORIGINS của API.
# `SMOKE_MIN_FRAME_GAP_MS` (mặc định 0 = KHÔNG assert): đặt > 0 khi upstream LLM chậm có chủ
# đích (fixture `deploy/fixtures/mock-openrouter.py` + hướng dẫn trong deploy/README.md) để
# khẳng định frame đầu tới trước khi lượt kết thúc — bằng chứng quan sát được rằng nginx
# không buffer SSE. Khi để 0, script chỉ in mốc thời gian và nói rõ là chưa assert chống
# buffer; không được tính đó là đã kiểm chống buffer.
set -uo pipefail

BASE_URL=${1:-http://127.0.0.1:8088}
ORIGIN=${SMOKE_ORIGIN:-$BASE_URL}
MIN_FRAME_GAP_MS=${SMOKE_MIN_FRAME_GAP_MS:-0}
# doc_id chứa `/` và ký tự có dấu, đã URL-encode như frontend gửi (frontend/src/lib/documents.ts).
DOC_ID_ENCODED=${SMOKE_DOC_ID:-168%2F2024%2FN%C4%90-CP}

TMP_DIR=$(mktemp -d)
trap 'rm -rf "$TMP_DIR"' EXIT

FAILED=0
pass() { printf 'PASS  %s\n' "$1"; }
fail() { printf 'FAIL  %s\n' "$1"; FAILED=$((FAILED + 1)); }
info() { printf 'INFO  %s\n' "$1"; }

# status_code <method> <path> [curl args...]
status_code() {
    local method=$1 path=$2
    shift 2
    curl -sS -o "$TMP_DIR/body" -w '%{http_code}' -X "$method" "$BASE_URL$path" "$@" 2>"$TMP_DIR/err" ||
        printf '000'
}

# --- 1. nginx sống ---
code=$(status_code GET /nginx-health)
[[ $code == 200 ]] && pass "nginx /nginx-health = 200" || fail "nginx /nginx-health = 200 (nhận $code)"

# --- 2. API sau nginx, có DB ---
code=$(status_code GET /healthz)
if [[ $code == 200 ]] && grep -q '"database":"ok"' "$TMP_DIR/body"; then
    pass "API /healthz qua nginx = 200 + database ok"
else
    fail "API /healthz qua nginx = 200 + database ok (nhận $code: $(head -c 200 "$TMP_DIR/body"))"
fi

# --- 3. Chat SPA ---
code=$(status_code GET /)
if [[ $code == 200 ]] && grep -q 'id="root"' "$TMP_DIR/body"; then
    pass "Chat SPA / = 200 + index.html"
else
    fail "Chat SPA / = 200 + index.html (nhận $code)"
fi

# --- 4. Admin SPA và chuyển hướng chuẩn hoá ---
code=$(curl -sS -o /dev/null -w '%{http_code}' "$BASE_URL/admin")
if [[ $code == 308 || $code == 301 ]]; then
    location=$(curl -sS -D - -o /dev/null "$BASE_URL/admin" | tr -d '\r' | grep -i '^location:' | head -1)
    pass "Admin /admin chuyển hướng ($code) -> /admin/"
    info "  $location"
else
    fail "Admin /admin chuyển hướng 308 -> /admin/ (nhận $code)"
fi
code=$(status_code GET /admin/)
if [[ $code == 200 ]] && grep -q 'id="root"' "$TMP_DIR/body"; then
    # base "/admin/" của vite: asset phải tải dưới /admin/assets/ để nginx bỏ tiền tố khi proxy.
    if grep -q '/admin/assets/' "$TMP_DIR/body"; then
        pass "Admin SPA /admin/ = 200 + asset dưới /admin/assets/"
    else
        fail "Admin SPA /admin/ = 200 + asset dưới /admin/assets/ (body không có /admin/assets/)"
    fi
else
    fail "Admin SPA /admin/ = 200 + index.html (nhận $code)"
fi

# --- 5. Giữ %2F khi proxy tới API ---
code=$(status_code GET "/api/documents/$DOC_ID_ENCODED")
if [[ $code == 200 ]] && grep -q '"doc_id":"168/2024/NĐ-CP"' "$TMP_DIR/body"; then
    pass "GET /api/documents/<doc_id %2F> = 200 + doc_id giải mã đúng một lần"
else
    fail "GET /api/documents/<doc_id %2F> = 200 + doc_id giải mã đúng một lần (nhận $code: $(head -c 200 "$TMP_DIR/body"))"
fi

# --- 6. CSRF: Origin lạ bị từ chối qua nginx ---
code=$(status_code POST /api/chat \
    -H 'Content-Type: application/json' \
    -H 'Origin: http://origin-khong-hop-le.example' \
    --data '{"question":"smoke test"}')
[[ $code == 403 ]] && pass "POST /api/chat với Origin lạ = 403" ||
    fail "POST /api/chat với Origin lạ = 403 (nhận $code)"

# --- 7. SSE qua nginx: header + frame + độ trễ frame đầu ---
# curl tự đo: `time_starttransfer` = lúc byte đầu của response tới; `time_total` = lúc lượt xong.
# Buffer ở proxy sẽ làm hai mốc này gần như trùng nhau vì frame bị giữ tới cuối response.
metrics=$(curl -sS --no-buffer --max-time 90 -D "$TMP_DIR/sse.headers" \
    -o "$TMP_DIR/sse.raw" \
    -w '%{http_code} %{time_starttransfer} %{time_total}' \
    -H 'Content-Type: application/json' \
    -H "Origin: $ORIGIN" \
    --data '{"question":"smoke test SSE"}' \
    "$BASE_URL/api/chat" 2>"$TMP_DIR/sse.err")
read -r sse_status ttfb total <<<"$metrics"

sse_type=$(tr -d '\r' <"$TMP_DIR/sse.headers" | grep -i '^content-type:' | head -1)
sse_buffer=$(tr -d '\r' <"$TMP_DIR/sse.headers" | grep -i '^x-accel-buffering:' | head -1)
if [[ $sse_status == 200 ]] && grep -qi 'text/event-stream' <<<"$sse_type"; then
    pass "POST /api/chat = 200 text/event-stream"
else
    fail "POST /api/chat = 200 text/event-stream (nhận ${sse_status:-?} / ${sse_type:-Không có content-type})"
fi
if [[ -n $sse_buffer ]]; then
    pass "Header chống buffer qua nginx: $sse_buffer"
else
    fail "Thiếu header X-Accel-Buffering ở response /api/chat qua nginx"
fi
frame_count=$(grep -c '^event: ' "$TMP_DIR/sse.raw" || true)
events_seen=$(sed -n 's/^event: \([a-z_]*\)$/\1/p' "$TMP_DIR/sse.raw" | tr '\n' ',' )
info "Frame nhận được (${frame_count}): ${events_seen%,}"
if grep -q '^event: done' "$TMP_DIR/sse.raw"; then
    pass "SSE có frame 'done' ($frame_count frame nhận được)"
else
    fail "SSE không có frame 'done' (body: $(head -c 300 "$TMP_DIR/sse.raw"))"
fi
gap_ms=$(awk -v t="$ttfb" -v u="$total" 'BEGIN { printf "%d", (u - t) * 1000 }')
info "Byte SSE đầu tới sau $(awk -v t="$ttfb" 'BEGIN { printf "%d", t * 1000 }') ms; lượt kết thúc sau frame đầu ${gap_ms} ms"
if (( MIN_FRAME_GAP_MS > 0 )); then
    if (( gap_ms >= MIN_FRAME_GAP_MS )); then
        pass "SSE không bị buffer: frame đầu tới trước khi lượt kết thúc ${gap_ms} ms (>= ${MIN_FRAME_GAP_MS} ms)"
    else
        fail "SSE nghi bị buffer: frame đầu và kết thúc chỉ cách ${gap_ms} ms (< ${MIN_FRAME_GAP_MS} ms)"
    fi
else
    # Tránh hiểu nhầm đã kiểm: khi không đặt ngưỡng, phép đo chống buffer KHÔNG chạy.
    info "Chưa assert chống buffer (SMOKE_MIN_FRAME_GAP_MS=0): đặt >0 kèm upstream chậm (fixture deploy/fixtures/mock-openrouter.py, hướng dẫn deploy/README.md)"
fi

if (( FAILED > 0 )); then
    printf '\n%d kiểm tra THẤT BẠI\n' "$FAILED"
    exit 1
fi
printf '\nTất cả kiểm tra PASS\n'
