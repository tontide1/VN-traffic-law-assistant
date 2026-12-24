"""Đối chiếu hợp đồng endpoint frontend ↔ backend (P6-05, spec §2.4).

Trích (method, path) frontend gọi từ source production trong `frontend/src`,
đối chiếu hai chiều với route `/api/*` của `create_app().openapi()`:
(1) mọi route frontend gọi đều có trong backend;
(2) mọi route backend đều có frontend gọi hoặc nằm trong allowlist có lý do.
Test thuần tĩnh: không DB, không mạng — `create_app()` không chạy lifespan
nên pool không mở kết nối nào.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from traffic_law_chatbot.api import create_app
from traffic_law_chatbot.config import Settings

REPO_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_SRC = REPO_ROOT / "frontend" / "src"
FRONTEND_SUFFIXES = {".ts", ".tsx"}
HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
OPENAPI_METHODS = {method.lower() for method in HTTP_METHODS}

Route = tuple[str, str]

# Route backend `/api/*` không có frontend production nào gọi, kèm lý do từng mục.
# Hiện tại rỗng: cả 29 cặp (method, path) của backend đều được frontend dùng
# (kể cả `POST /api/auth/logout` qua `account.ts`). Thêm route backend mới mà
# frontend không gọi ⇒ thêm lời gọi ở frontend, hoặc thêm mục vào đây kèm lý do.
# Tạm thời cho các route Manual API của Admin AI Copilot (Ticket 02) chưa có UI gọi.
# Ticket 11 sẽ nối Web Admin UI và gỡ toàn bộ các mục dưới đây (không allowlist theo prefix).
BACKEND_ONLY_ALLOWLIST: set[Route] = {
    ("GET", "/api/admin/copilot/budget"),
    ("POST", "/api/admin/copilot/cases/{}/runs"),
    ("GET", "/api/admin/copilot/runs/{}/stream"),
    ("POST", "/api/admin/copilot/runs/{}/stop"),
    ("POST", "/api/admin/copilot/runs/{}/resume"),
    ("GET", "/api/admin/copilot/cases"),
    ("POST", "/api/admin/copilot/cases/from-feedback"),
    ("GET", "/api/admin/copilot/cases/{}"),
    ("POST", "/api/admin/copilot/cases/{}/excerpts"),
    ("POST", "/api/admin/copilot/cases/{}/excerpts/{}/revoke"),
    ("POST", "/api/admin/copilot/cases/{}/evidence"),
    ("POST", "/api/admin/copilot/cases/{}/approve"),
    ("POST", "/api/admin/copilot/feedback/{}/{}/close"),
    ("POST", "/api/admin/copilot/cases/{}/close"),
    ("POST", "/api/admin/copilot/schedule/sync"),
    ("GET", "/api/admin/copilot/export.csv"),
}

# Sanity chống pass rỗng: ngưỡng thấp hơn số route hiện tại (29/29) để thêm
# route thật không phải sửa hằng này, nhưng đủ cao để regex trích hỏng thì fail.
MIN_FRONTEND_ROUTES = 20
MIN_BACKEND_ROUTES = 20
KNOWN_FRONTEND_ROUTES: set[Route] = {
    ("POST", "/api/chat"),
    ("GET", "/api/admin/session"),
    ("POST", "/api/admin/session"),
    ("DELETE", "/api/admin/session"),
    ("GET", "/api/admin/stats/daily"),
    ("GET", "/api/admin/settings/openrouter-key"),
    ("PUT", "/api/admin/settings/openrouter-key"),
}

_CALL_SITE = re.compile(r"(?<![\w$.])(call|fetch)(?![\w$])")
_FETCH_METHOD = re.compile(r"""method\s*:\s*['"]([A-Za-z]+)['"]""")


@pytest.fixture(autouse=True)
def clean_app_tables() -> Iterator[None]:
    """Ghi đè fixture autouse cùng tên trong `conftest.py` (buộc DB test thật).

    Test này là test thuần tĩnh theo spec §2.4 nên không ngắt bảng nghiệp vụ;
    không ghi đè thì mọi test trong thư mục đều bị buộc tạo DB test."""
    yield


@pytest.fixture(scope="module")
def frontend_routes() -> set[Route]:
    routes: set[Route] = set()
    for path in _frontend_source_files():
        routes |= _extract_routes(path.read_text(encoding="utf-8"))
    return routes


@pytest.fixture(scope="module")
def backend_routes() -> set[Route]:
    # `_env_file=None`: không đọc `.env` máy dev, route không phụ thuộc môi trường.
    # Chỉ đọc `openapi()` — FastAPI hiện tại giữ route của router con trong
    # `_IncludedRouter` nên `app.routes` không lộ path; openapi là bề mặt công khai.
    app = create_app(settings=Settings(_env_file=None))
    routes: set[Route] = set()
    for path, operations in app.openapi()["paths"].items():
        if not path.startswith("/api"):
            continue
        normalized = re.sub(r"\{[^}]+\}", "{}", path)
        for method in operations:
            if method in OPENAPI_METHODS:
                routes.add((method.upper(), normalized))
    return routes


def test_extraction_sanity(frontend_routes: set[Route], backend_routes: set[Route]) -> None:
    """Số lượng tối thiểu + route đã biết: regex trích hỏng phải fail tại đây."""
    assert len(frontend_routes) >= MIN_FRONTEND_ROUTES, (
        f"Chỉ trích được {len(frontend_routes)} route frontend "
        f"(ngưỡng {MIN_FRONTEND_ROUTES}) — regex trích route có thể đã hỏng"
    )
    assert len(backend_routes) >= MIN_BACKEND_ROUTES, (
        f"Chỉ thấy {len(backend_routes)} route backend /api "
        f"(ngưỡng {MIN_BACKEND_ROUTES}) — openapi() rỗng hay sai đường?"
    )
    missing_known = KNOWN_FRONTEND_ROUTES - frontend_routes
    assert not missing_known, "Thiếu route frontend đã biết (regex trích hỏng?):\n" + _format_routes(missing_known)


def test_every_frontend_route_exists_in_backend(frontend_routes: set[Route], backend_routes: set[Route]) -> None:
    missing = frontend_routes - backend_routes
    assert not missing, "Frontend gọi route backend không có:\n" + _format_routes(missing)


def test_every_backend_route_is_used_or_allowlisted(frontend_routes: set[Route], backend_routes: set[Route]) -> None:
    stale = BACKEND_ONLY_ALLOWLIST - backend_routes
    assert not stale, "Allowlist chứa route backend không còn tồn tại:\n" + _format_routes(stale)
    redundant = BACKEND_ONLY_ALLOWLIST & frontend_routes
    assert not redundant, "Allowlist chứa route frontend đã gọi — bỏ khỏi allowlist:\n" + _format_routes(redundant)
    uncovered = backend_routes - frontend_routes - BACKEND_ONLY_ALLOWLIST
    assert not uncovered, (
        "Backend có route không frontend nào gọi "
        "(gọi từ frontend, hoặc thêm vào BACKEND_ONLY_ALLOWLIST kèm lý do):\n" + _format_routes(uncovered)
    )


def _format_routes(routes: set[Route]) -> str:
    return "\n".join(f"  {method} {path}" for method, path in sorted(routes))


def _frontend_source_files() -> list[Path]:
    # Chỉ source production: file `*.test.*` dùng stub cố ý gọi route không tồn
    # tại để kiểm lỗi (vd `AdminApp.test.tsx`) — không thuộc hợp đồng chạy thật.
    return sorted(
        path
        for path in FRONTEND_SRC.rglob("*")
        if path.is_file() and path.suffix in FRONTEND_SUFFIXES and ".test." not in path.name
    )


def _extract_routes(text: str) -> set[Route]:
    """(method, path) từ mọi `call<...>("METHOD", path)` và `fetch(path, {method})`."""
    routes: set[Route] = set()
    for match in _CALL_SITE.finditer(text):
        kind = match.group(1)
        pos = _skip_whitespace(text, match.end())
        if kind == "call" and pos < len(text) and text[pos] == "<":
            pos = _skip_whitespace(text, _skip_generics(text, pos))
        if pos >= len(text) or text[pos] != "(":
            continue
        first = _read_literal(text, pos + 1)
        if first is None:
            # Định nghĩa `call`/`fetch(url, ...)` dùng biến — bỏ qua.
            continue
        head, pos = first
        if kind == "call":
            method = head.strip().upper()
            if method not in HTTP_METHODS:
                continue
            pos = _skip_whitespace(text, pos)
            if pos >= len(text) or text[pos] != ",":
                continue
            second = _read_literal(text, pos + 1)
            if second is None:
                continue
            raw_path = second[0]
        else:
            raw_path = head
            end = _call_arguments_end(text, pos)
            method_match = _FETCH_METHOD.search(text[pos:end])
            method = method_match.group(1).upper() if method_match else "GET"
            if method not in HTTP_METHODS:
                method = "GET"
        path = _normalize_frontend_path(raw_path)
        if path.startswith("/api"):
            routes.add((method, path))
    return routes


def _skip_whitespace(text: str, i: int) -> int:
    while i < len(text) and text[i] in " \t\r\n":
        i += 1
    return i


def _read_literal(text: str, i: int) -> tuple[str, int] | None:
    i = _skip_whitespace(text, i)
    if i >= len(text) or text[i] not in "\"'`":
        return None
    return _scan_string(text, i)


def _scan_string(text: str, start: int) -> tuple[str, int]:
    """Đọc chuỗi `'...'` / `"..."` / `` `...` ``; trả (nội dung thô, index sau dấu đóng).

    Template literal: phần `${...}` được quét cân bằng ngoặc nên backtick đóng
    chỉ tính ở tầng ngoài cùng."""
    quote = text[start]
    i = start + 1
    while i < len(text):
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if quote == "`" and ch == "$" and text[i + 1 : i + 2] == "{":
            i = _scan_expression(text, i + 2)
            continue
        if ch == quote:
            return text[start + 1 : i], i + 1
        i += 1
    return text[start + 1 :], len(text)


def _scan_expression(text: str, i: int) -> int:
    """Từ ngay sau `${`: trả index sau dấu `}` đóng biểu thức (lồng `{}` và chuỗi con)."""
    depth = 1
    while i < len(text):
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch in "\"'`":
            _, i = _scan_string(text, i)
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return i


def _skip_generics(text: str, start: int) -> int:
    """Bỏ qua `<...>` của `call<T>(...)` bằng cân bằng `<`/`>` (generic lồng nhau)."""
    depth = 0
    i = start
    while i < len(text):
        ch = text[i]
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return i


def _call_arguments_end(text: str, i: int) -> int:
    """Sau literal đầu: index của `)` đóng lời gọi (cân bằng ngoặc, bỏ qua chuỗi)."""
    depth = 1
    while i < len(text):
        ch = text[i]
        if ch in "\"'`":
            _, i = _scan_string(text, i)
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return i


def _normalize_frontend_path(raw: str) -> str:
    """Chuẩn hoá template: cắt từ `?` literal đầu tiên, `${...}` → `{}`.

    Interpolation chỉ sinh query (mọi literal trong biểu thức đều rỗng hoặc
    bắt đầu bằng `?`, vd `${cond ? "?purge_questions=true" : ""}`) bị bỏ hẳn.
    """
    parts: list[str] = []
    i = 0
    while i < len(raw):
        if raw[i] == "$" and raw[i + 1 : i + 2] == "{":
            end = _scan_expression(raw, i + 2)
            if not _is_query_only_expression(raw[i + 2 : end - 1]):
                parts.append("{}")
            i = end
            continue
        if raw[i] == "?":
            break
        parts.append(raw[i])
        i += 1
    return "".join(parts)


_STRING_LITERAL = re.compile(r"""(['"`])((?:\\.|(?!\1).)*)\1""")


def _is_query_only_expression(expression: str) -> bool:
    literals = [match.group(2) for match in _STRING_LITERAL.finditer(expression)]
    remainder = _STRING_LITERAL.sub("", expression)
    return "?" in remainder and bool(literals) and all(literal == "" or literal.startswith("?") for literal in literals)
