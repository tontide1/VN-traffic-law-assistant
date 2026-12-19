#!/usr/bin/env python3
"""Nghiệm thu lõi MCP Chặng 1 (T07) qua Nginx TLS thật và tải hỗn hợp MCP + chat/auth.

Chạy sau ``deploy/t07-stack-test.sh``. Client MCP độc lập dùng thư viện chuẩn (TLS tin chứng
chỉ tự ký cục bộ), thực hiện đúng Streamable HTTP stateless: initialize → notification 202 →
tools/list → tools/call. Sau đó chạy tải đồng thời MCP với chat/auth, đối chiếu PostgreSQL thật
để chứng minh slot không rò, MCP mặc định không gọi model/không ghi ``traces`` và ``/api/*``
vẫn còn chỗ phục vụ.
"""

from __future__ import annotations

import argparse
import http.client
import itertools
import json
import ssl
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

EXPECTED_TOOLS = {"list_documents", "get_document", "lookup_legal_address", "search_traffic_law"}
REPEALED_ADDRESS = "55/VBHN-VPQH@2026-03-23 Điều 62 Khoản 7"
REPEALED_DOC_NUMBER = "55/VBHN-VPQH"
REPEALED_CHUNK = "55/VBHN-VPQH@2026-03-23:Điều62.Khoản7"
NORMAL_SEARCH_QUERY = "mức phạt không đội mũ bảo hiểm xe máy"
ARTICLE_SAMPLE_DOC = "168/2024/NĐ-CP"
CHAT_QUESTION = "Không đội mũ bảo hiểm khi đi xe máy bị xử phạt thế nào?"
MCP_CALLS_PER_PRINCIPAL = 3
SCORE_WARNING = "QCVN 41"
CITATION_WARNING = "nguyên văn"
SECURITY_HEADERS = (
    "x-content-type-options",
    "x-frame-options",
    "referrer-policy",
)


class Failure(RuntimeError):
    pass


def check(condition: bool, message: str) -> None:
    if not condition:
        raise Failure(message)


@dataclass
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))

    def header(self, name: str) -> str | None:
        return self.headers.get(name.lower())


class HttpsClient:
    """Client HTTPS tối giản trên thư viện chuẩn: không tự redirect, tin đúng CA cục bộ."""

    def __init__(self, base_url: str, ca_cert: Path) -> None:
        parts = urlsplit(base_url)
        check(parts.scheme == "https", f"base_url phải là https: {base_url}")
        self.host = parts.hostname or ""
        self.port = parts.port or 443
        self.base_url = base_url.rstrip("/")
        self.origin = self.base_url
        self.ca_cert = ca_cert
        self.context = ssl.create_default_context(cafile=str(ca_cert))

    def request(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: Any = None,
        body: bytes | None = None,
        timeout: float = 30.0,
    ) -> HttpResponse:
        request_headers = dict(headers or {})
        payload = body
        if json_body is not None:
            payload = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
            request_headers.setdefault("Content-Type", "application/json")
        connection = http.client.HTTPSConnection(self.host, self.port, context=self.context, timeout=timeout)
        try:
            connection.request(method, path, body=payload, headers=request_headers)
            response = connection.getresponse()
            data = response.read()
            response_headers = {key.lower(): value for key, value in response.getheaders()}
            return HttpResponse(response.status, response_headers, data)
        finally:
            connection.close()

    def stream_chat(
        self,
        *,
        cookie: str,
        question: str,
        timeout: float = 60.0,
    ) -> dict[str, Any]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "Origin": self.origin,
            "Cookie": cookie,
        }
        body = json.dumps({"question": question}, ensure_ascii=False).encode("utf-8")
        connection = http.client.HTTPSConnection(self.host, self.port, context=self.context, timeout=timeout)
        frames: list[dict[str, Any]] = []
        event_name: str | None = None
        data_lines: list[str] = []
        try:
            connection.request("POST", "/api/chat", body=body, headers=headers)
            response = connection.getresponse()
            status = response.status
            content_type = response.getheader("Content-Type")
            if status != 200:
                payload = response.read().decode("utf-8", errors="replace")
                return {"status": status, "content_type": content_type, "frames": [], "body": payload}
            while True:
                raw = response.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if line == "":
                    if event_name is not None:
                        data: Any = {}
                        if data_lines:
                            try:
                                data = json.loads("\n".join(data_lines))
                            except ValueError:
                                data = {"_raw": "\n".join(data_lines)}
                        frames.append({"event": event_name, "data": data})
                    event_name = None
                    data_lines = []
                elif line.startswith("event:"):
                    event_name = line.split(":", 1)[1].strip()
                elif line.startswith("data:"):
                    data_lines.append(line.split(":", 1)[1].strip())
            return {"status": status, "content_type": content_type, "frames": frames}
        finally:
            connection.close()


class McpClient:
    """Client JSON-RPC Streamable HTTP stateless độc lập, dùng Bearer token từ tệp."""

    def __init__(self, client: HttpsClient, token: str) -> None:
        self.client = client
        self.token = token
        self._ids = itertools.count(1)
        self._id_lock = threading.Lock()

    def _next_id(self) -> int:
        with self._id_lock:
            return next(self._ids)

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.token}",
        }
        if extra:
            headers.update(extra)
        return headers

    def rpc(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        notification: bool = False,
        extra_headers: dict[str, str] | None = None,
    ) -> HttpResponse:
        body: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if not notification:
            body["id"] = self._next_id()
        if params is not None:
            body["params"] = params
        return self.client.request("POST", "/mcp", headers=self._headers(extra_headers), json_body=body)

    def initialize(self) -> HttpResponse:
        return self.rpc(
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "t07-independent-client", "version": "1.0"},
            },
        )

    def initialized_notification(self) -> HttpResponse:
        return self.rpc("notifications/initialized", notification=True)

    def list_tools(self) -> HttpResponse:
        return self.rpc("tools/list")

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        response = self.rpc(
            "tools/call",
            {"name": name, "arguments": arguments or {}},
            extra_headers=extra_headers,
        )
        check(response.status == 200, f"tools/call {name}: HTTP {response.status}")
        payload = response.json()
        check("result" in payload, f"tools/call {name}: thiếu result: {payload}")
        return payload["result"]


class DockerPsql:
    def __init__(self, container: str, user: str, database: str) -> None:
        self.container = container
        self.user = user
        self.database = database

    def query(self, sql: str) -> str:
        completed = subprocess.run(
            [
                "docker",
                "exec",
                self.container,
                "psql",
                "-U",
                self.user,
                "-d",
                self.database,
                "-v",
                "ON_ERROR_STOP=1",
                "-tAc",
                sql,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if completed.returncode != 0:
            raise Failure(f"psql thất bại ({completed.returncode}): {completed.stderr.strip()}")
        return completed.stdout.strip()

    def json_value(self, sql: str) -> Any:
        text = self.query(sql)
        check(bool(text), f"psql trả rỗng cho: {sql[:120]}")
        return json.loads(text)


class Harness:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.client = HttpsClient(args.base_url, Path(args.ca_cert))
        check(args.origin.startswith("https://"), f"origin phải là https: {args.origin}")
        self.client.origin = args.origin
        self.token = Path(args.token_file).read_text(encoding="utf-8").strip()
        check(len(self.token) >= 32, "token MCP từ tệp quá ngắn")
        self.mcp = McpClient(self.client, self.token)
        self.db = DockerPsql(args.postgres_container, args.postgres_user, args.postgres_db)
        self.config = json.loads(Path(args.config).read_text(encoding="utf-8"))
        self.run_id = uuid.uuid4().hex[:8]
        self.checks: list[str] = []
        self.failures: list[str] = []
        self.report: dict[str, Any] = {
            "run_id": self.run_id,
            "started_at": datetime.now(UTC).isoformat(),
            "base_url": args.base_url,
            "environment": {
                "proxy": "nginx container (deploy/nginx.conf + TLS tự ký cục bộ), chỉ publish loopback",
                "upstream_llm": "mock-openrouter (fixture, không gọi OpenRouter thật)",
                "database": "PostgreSQL/pgvector thật trong Compose",
                "embedding": "embedding-service ONNX CPU thật trong Compose",
                "corpus": "corpus_v2 mount read-only",
                "mcp_auth": "static_token qua TLS (không dùng none)",
            },
            "config": self.config,
            "checks": self.checks,
            "failures": self.failures,
        }
        self._db_expected_ok_calls = 0
        self._chat_turns = 0

    def note(self, name: str, **data: Any) -> None:
        self.report[name] = data
        self.checks.append(name)
        print(f"PASS  {name}: {json.dumps(data, ensure_ascii=False)}", flush=True)

    def fail(self, name: str, exc: BaseException) -> None:
        message = f"{name}: {exc}"
        self.failures.append(message)
        print(f"FAIL  {message}", file=sys.stderr, flush=True)

    # -- kiểm chung chung ----------------------------------------------------

    @staticmethod
    def structured(result: dict[str, Any]) -> dict[str, Any]:
        return result["structuredContent"]

    @staticmethod
    def text_content(result: dict[str, Any]) -> str:
        return result["content"][0]["text"]

    def call_tool(
        self,
        name: str,
        arguments: dict[str, Any] | None = None,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        result = self.mcp.call_tool(name, arguments, extra_headers=extra_headers)
        if result.get("isError") is False:
            self._db_expected_ok_calls += 1
        return result

    def assert_envelope(self, result: dict[str, Any], *, label: str) -> dict[str, Any]:
        check(result.get("isError") is False, f"{label}: isError=True")
        payload = self.structured(result)
        text = self.text_content(result)
        scope = payload.get("corpus_scope") or {}
        check(scope.get("document_count") == 50, f"{label}: corpus_scope.document_count={scope.get('document_count')}")
        check(scope.get("data_as_of") == "06/10/2026", f"{label}: corpus_scope.data_as_of lệch")
        check(SCORE_WARNING in str(scope.get("coverage_gap", "")), f"{label}: corpus_scope thiếu QCVN 41")
        warnings = payload.get("warnings") or []
        check(any(SCORE_WARNING in str(item) for item in warnings), f"{label}: warnings thiếu phạm vi QCVN 41")
        guidance = str(payload.get("citation_guidance", ""))
        check(CITATION_WARNING in guidance, f"{label}: thiếu hướng dẫn trích dẫn nguyên văn")
        check(
            SCORE_WARNING in text and CITATION_WARNING in text, f"{label}: footer cảnh báo/phạm vi thiếu trong content"
        )
        return payload

    # -- 1. biên HTTP + bắt tay + bốn công cụ --------------------------------

    def run_smoke(self) -> None:
        config = self.config
        check(config.get("mcp_auth_mode") == "static_token", "config không phải static_token")
        check(
            config.get("mcp_allow_rerank") is False and config.get("mcp_default_rerank") is False,
            "MCP rerank phải mặc định tắt",
        )

        # Chưa xác thực → 401; GET /mcp → 405 (không 307) kèm header chống buffer + bảo mật.
        unauth = self.client.request(
            "POST",
            "/mcp",
            headers={"Accept": "application/json, text/event-stream", "Content-Type": "application/json"},
            json_body={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        )
        check(unauth.status == 401, f"POST /mcp thiếu token phải 401, nhận {unauth.status}")
        check((unauth.header("www-authenticate") or "").startswith("Bearer"), "401 thiếu WWW-Authenticate Bearer")

        auth_headers = {
            "Accept": "text/event-stream",
            "Authorization": f"Bearer {self.token}",
        }
        get_response = self.client.request("GET", "/mcp", headers=auth_headers)
        check(get_response.status == 405, f"GET /mcp phải 405, nhận {get_response.status}")
        check(get_response.status not in {301, 302, 303, 307, 308}, "GET /mcp bị chuyển hướng")
        check(get_response.header("location") is None, "GET /mcp trả Location (307?)")
        check((get_response.header("allow") or "").upper() == "POST", "GET /mcp thiếu Allow: POST")
        check(get_response.header("x-accel-buffering") == "no", "GET /mcp thiếu X-Accel-Buffering: no")
        for name in SECURITY_HEADERS:
            check(bool(get_response.header(name)), f"GET /mcp thiếu security header {name}")

        bad_origin = self.client.request(
            "POST",
            "/mcp",
            headers={**auth_headers, "Content-Type": "application/json", "Origin": "https://evil.example"},
            json_body={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
        )
        check(bad_origin.status == 403, f"Origin lạ phải 403, nhận {bad_origin.status}")
        wrong_port = self.client.port + 1 if self.client.port < 65535 else self.client.port - 1
        for rejected_host, label in (
            ("evil.example", "Host lạ"),
            (f"{self.client.host}:{wrong_port}", "Host sai cổng"),
            (self.client.host, "Host thiếu cổng"),
        ):
            rejected = self.client.request(
                "POST",
                "/mcp",
                headers={
                    **auth_headers,
                    "Content-Type": "application/json",
                    "Host": rejected_host,
                },
                json_body={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
            )
            check(rejected.status == 403, f"{label} ({rejected_host}) phải 403, nhận {rejected.status}")

        initialized = self.mcp.initialize()
        check(initialized.status == 200, f"initialize HTTP {initialized.status}")
        check(initialized.header("mcp-session-id") is None, "stateless không được trả mcp-session-id")
        check(initialized.header("x-accel-buffering") == "no", "POST /mcp thiếu X-Accel-Buffering: no")
        for name in SECURITY_HEADERS:
            check(bool(initialized.header(name)), f"POST /mcp thiếu security header {name}")
        init_payload = initialized.json()
        check(init_payload["result"]["protocolVersion"] == "2025-11-25", "protocolVersion lệch")
        check(bool(init_payload["result"]["serverInfo"]["name"]), "thiếu serverInfo.name")

        acknowledged = self.mcp.initialized_notification()
        check(acknowledged.status == 202 and acknowledged.body == b"", "notification phải 202 rỗng")

        listed = self.mcp.list_tools()
        check(listed.status == 200, f"tools/list HTTP {listed.status}")
        tools = {tool["name"]: tool for tool in listed.json()["result"]["tools"]}
        check(set(tools) == EXPECTED_TOOLS, f"tools/list phải đúng 4 tool, nhận {sorted(tools)}")
        for name, tool in tools.items():
            annotations = tool.get("annotations") or {}
            check(annotations.get("readOnlyHint") is True, f"{name} phải readOnlyHint=true")
            check(annotations.get("destructiveHint") is False, f"{name} phải destructiveHint=false")
            description = str(tool.get("description", ""))
            check(
                "50" in description and SCORE_WARNING in description and CITATION_WARNING in description,
                f"{name}: mô tả thiếu phạm vi/trích dẫn",
            )

        # list_documents: 50 metadata, không thân bài.
        listed_docs = self.call_tool("list_documents", {})
        listed_payload = self.assert_envelope(listed_docs, label="list_documents")
        documents = listed_payload.get("documents") or []
        check(listed_payload.get("count") == 50 and len(documents) == 50, "list_documents phải trả 50 văn bản")
        check(
            all(set(item) == {"doc_id", "so_hieu", "ten", "trang_thai", "loaded", "ghi_chu"} for item in documents),
            "list_documents trả trường thừa/thiếu",
        )
        check(
            any(item["loaded"] is False and item["ghi_chu"] for item in documents),
            "thiếu văn bản metadata-only có ghi chú",
        )

        # get_document: lọc Điều, phân trang SQL.
        document = self.call_tool(
            "get_document",
            {"doc_id": ARTICLE_SAMPLE_DOC, "article": "Điều 6", "limit": 2},
        )
        document_payload = self.assert_envelope(document, label="get_document")
        check(
            document_payload.get("found") is True and document_payload.get("loaded") is True,
            "get_document không tìm thấy văn bản mẫu",
        )
        check(document_payload.get("article") == "Điều6", f"get_document article={document_payload.get('article')}")
        check(1 <= int(document_payload.get("returned", 0)) <= 2, "get_document số dòng trả về lệch")
        check(
            int(document_payload.get("total", 0)) >= int(document_payload.get("returned", 0)), "get_document total lệch"
        )

        # lookup_legal_address cùng địa chỉ bãi bỏ với search.
        lookup = self.call_tool("lookup_legal_address", {"address": REPEALED_ADDRESS})
        lookup_payload = self.assert_envelope(lookup, label="lookup_legal_address")
        check(lookup_payload.get("status") == "found", f"lookup status={lookup_payload.get('status')}")
        check(lookup_payload.get("doc_id") == REPEALED_ADDRESS.split(" ", 1)[0], "lookup doc_id lệch")
        check(lookup_payload.get("hieu_luc") == "bi_bai_bo", f"lookup hieu_luc={lookup_payload.get('hieu_luc')}")
        repeal = lookup_payload.get("bi_bai_bo") or {}
        check(repeal.get("toan_phan") is True, "lookup phải báo bãi bỏ toàn phần")
        lookup_chunks = [item.get("chunk_id") for item in (lookup_payload.get("doan_trich") or [])]
        check(lookup_chunks == [REPEALED_CHUNK], f"lookup chunk bãi bỏ lệch: {lookup_chunks}")
        lookup_text = self.text_content(lookup)
        check("bãi bỏ" in lookup_text.lower(), "lookup content thiếu cảnh báo bãi bỏ")
        check(
            any("bãi bỏ" in str(item).lower() for item in lookup_payload.get("warnings", [])),
            "lookup warnings thiếu bãi bỏ",
        )

        # search_traffic_law: truy vấn bình thường + truy vấn nêu đích danh địa chỉ đã bãi bỏ.
        search = self.call_tool("search_traffic_law", {"query": NORMAL_SEARCH_QUERY, "limit": 4})
        search_payload = self.assert_envelope(search, label="search_traffic_law")
        evidence = search_payload.get("evidence") or []
        check(len(evidence) >= 1, "search_traffic_law không trả đoạn trích nào cho truy vấn hợp lệ")
        check(all(entry.get("hieu_luc") != "bi_bai_bo" for entry in evidence), "search trả đoạn trích bị bãi bỏ")
        check(
            search_payload.get("degraded") is False,
            f"search degraded mặc định: {search_payload.get('degraded_reasons')}",
        )

        repealed_search = self.call_tool(
            "search_traffic_law", {"query": f"{REPEALED_DOC_NUMBER} Điều 62 Khoản 7", "limit": 4}
        )
        repealed_payload = self.assert_envelope(repealed_search, label="search_traffic_law (bãi bỏ)")
        repealed_ids = [entry.get("chunk_id") for entry in (repealed_payload.get("evidence") or [])]
        check(REPEALED_CHUNK not in repealed_ids, "search vẫn trả chunk đã bãi bỏ khi ghim đích danh")
        check(
            all(entry.get("hieu_luc") != "bi_bai_bo" for entry in (repealed_payload.get("evidence") or [])),
            "search còn đoạn trích bi_bai_bo sau khi kiểm tập cuối",
        )

        # X-Real-IP: client giả hai giá trị khác nhau, nginx phải ghi đè thành IP kết nối thật.
        self.call_tool("list_documents", {}, extra_headers={"X-Real-IP": "203.0.113.9"})
        self.call_tool("list_documents", {}, extra_headers={"X-Real-IP": "198.51.100.7"})

        rows = self._mcp_rows()
        hashes = {str(row["client_ip_hash"]) for row in rows}
        check(
            len(rows) == self._db_expected_ok_calls,
            f"mcp_calls={len(rows)} khác số lượt gọi thành công {self._db_expected_ok_calls}",
        )
        check(len(hashes) == 1, "client_ip_hash khác nhau: X-Real-IP giả có thể đã lọt qua")
        check(next(iter(hashes)).startswith("v1:"), "client_ip_hash thiếu tiền tố v1:")
        check(
            all(
                value not in json.dumps(rows, default=str, ensure_ascii=False)
                for value in ("203.0.113.9", "198.51.100.7", self.token)
            ),
            "mcp_calls lộ IP giả hoặc token",
        )
        serialized_rows = json.dumps(rows, default=str, ensure_ascii=False)
        for query in (NORMAL_SEARCH_QUERY, REPEALED_ADDRESS, f"{REPEALED_DOC_NUMBER} Điều 62 Khoản 7"):
            check(query not in serialized_rows, "mcp_calls lưu nội dung truy vấn/địa chỉ")
        check(self._scalar("SELECT count(*) FROM traces") == 0, "smoke MCP tạo traces")
        check(
            self._scalar("SELECT count(*) FROM budget_reservations WHERE mcp_call_id IS NOT NULL") == 0,
            "MCP mặc định đặt giữ ngân sách",
        )

        self.note(
            "http_boundary",
            get_mcp=405,
            no_redirect=True,
            x_accel_buffering="no",
            security_headers=list(SECURITY_HEADERS),
            x_real_ip_overridden=True,
            gateway_ip_hash_shared=True,
        )
        self.note(
            "mcp_tools",
            listed_tools=sorted(tools),
            list_documents_count=listed_payload.get("count"),
            get_document_returned=document_payload.get("returned"),
            lookup_repealed_status=lookup_payload.get("hieu_luc"),
            lookup_repealed_full=repeal.get("toan_phan"),
            lookup_repealed_chunk_matches_search_exclusion=lookup_chunks == [REPEALED_CHUNK],
            search_evidence_count=len(evidence),
            search_repealed_excluded=REPEALED_CHUNK not in repealed_ids,
            envelope_scope_and_citation=True,
            traces_created=0,
            mcp_calls_logged=len(rows),
        )

    # -- 2. tải hỗn hợp MCP + chat/auth --------------------------------------

    def run_mixed_load(self) -> None:
        password = "T07-load-password-123"
        accounts = [
            {
                "email": f"t07-{self.run_id}-a@example.com",
                "password": password,
            },
            {
                "email": f"t07-{self.run_id}-b@example.com",
                "password": password,
            },
        ]
        for account in accounts:
            account["cookie"] = self._register(account["email"], password)

        # Xác nhận auth hoạt động trước tải.
        me_before = self._whoami(accounts[1]["cookie"])
        check(me_before.get("email") == accounts[1]["email"], "auth /api/auth/me trả sai email")

        burst_count = 6
        with ThreadPoolExecutor(max_workers=burst_count + 4) as pool:
            mcp_futures = [pool.submit(self._timed_search, index) for index in range(burst_count)]
            chat_futures = [
                pool.submit(self._timed_chat, accounts[0]["cookie"], CHAT_QUESTION),
                pool.submit(self._timed_chat, accounts[1]["cookie"], CHAT_QUESTION),
            ]
            auth_futures = [
                pool.submit(self._timed_login, accounts[0]["email"], password),
                pool.submit(self._timed_me, accounts[1]["cookie"], accounts[1]["email"]),
            ]
            mcp_results = [future.result() for future in mcp_futures]
            chat_results = [future.result() for future in chat_futures]
            auth_results = [future.result() for future in auth_futures]

        mcp_ok = [item for item in mcp_results if item["ok"]]
        mcp_busy = [item for item in mcp_results if not item["ok"]]
        self._db_expected_ok_calls += len(mcp_ok)
        check(len(mcp_ok) >= 1, "burst MCP không có lượt nào thành công")
        check(len(mcp_busy) >= 1, "burst MCP không kích hoạt được trần 3 slot/principal")
        for item in mcp_busy:
            check(item["error_code"] == "rate_limited", f"busy phải rate_limited, nhận {item['error_code']}")
            check("bận" in item["message"].lower(), f"busy message lạ: {item['message']}")
        check(len(mcp_ok) <= MCP_CALLS_PER_PRINCIPAL, f"có {len(mcp_ok)} lượt MCP đồng thời vượt trần 3/principal")

        overlap = self._max_overlap(mcp_ok)
        check(overlap <= MCP_CALLS_PER_PRINCIPAL, f"quan sát {overlap} lượt MCP chồng nhau > 3")

        for result in chat_results:
            check(
                result["status"] == 200, f"chat trong tải MCP HTTP {result['status']}: {result.get('body', '')[:200]}"
            )
            check("text/event-stream" in str(result.get("content_type", "")), "chat không trả SSE")
            done = [frame for frame in result["frames"] if frame["event"] == "done"]
            check(bool(done), "chat thiếu frame done")
            check(not any(frame["event"] == "error" for frame in result["frames"]), "chat có frame error khi tải MCP")
            check(
                done[-1]["data"].get("status") in {"answer", "answer_warning"},
                f"chat status={done[-1]['data'].get('status')}",
            )
            check(isinstance(done[-1]["data"].get("trace_id"), int), "chat done thiếu trace_id")

        login_result, me_result = auth_results
        check(login_result["status"] == 200 and login_result["cookie"], "login trong tải MCP thất bại")
        check(
            me_result["status"] == 200 and me_result["email"] == accounts[1]["email"], "auth/me trong tải MCP thất bại"
        )

        # Sau burst: 3 slot/principal phải được giải phóng, gọi lại 3 lượt song song đều đỗ.
        with ThreadPoolExecutor(max_workers=3) as pool:
            followups = [future.result() for future in [pool.submit(self._timed_search, 100 + i) for i in range(3)]]
        check(
            all(item["ok"] for item in followups),
            f"sau burst còn rò slot: {[item['error_code'] for item in followups]}",
        )
        self._db_expected_ok_calls += len(followups)
        self._chat_turns += len(chat_results)

        self._wait_terminal_state(expected_chats=self._chat_turns)

        rows = self._mcp_rows()
        check(
            len(rows) == self._db_expected_ok_calls,
            f"mcp_calls={len(rows)} khác số lượt thành công {self._db_expected_ok_calls}",
        )
        check(
            all(row["status"] == "ok" for row in rows),
            f"còn mcp_calls chưa chốt ok: {[row['status'] for row in rows if row['status'] != 'ok']}",
        )
        check(all(row["cost_usd"] == 0 for row in rows), "mcp_calls cost_usd khác 0 mặc định")
        check(all(row["rerank_used"] is False for row in rows), "mcp_calls rerank_used=true mặc định")
        check(all(row["degraded"] is False for row in rows), "mcp_calls degraded=true bất thường")
        check(all(row["principal_kind"] == "static_token" for row in rows), "principal_kind lạ")
        check(all(row["error_code"] is None for row in rows), "mcp_calls ok nhưng có error_code")
        check(all(int(row["latency_ms"]) >= 0 for row in rows), "latency_ms âm")

        traces = self.db.json_value(
            "SELECT coalesce(json_agg(json_build_object('id', id, 'question', question, "
            "'status', status) ORDER BY id), '[]') FROM traces"
        )
        check(len(traces) == self._chat_turns, f"traces={len(traces)} khác số lượt chat {self._chat_turns}")
        check(all(trace["question"] == CHAT_QUESTION for trace in traces), "traces chứa câu hỏi không phải chat")
        check(
            all(trace["status"] in {"answer", "answer_warning"} for trace in traces),
            f"trace status lạ: {[trace['status'] for trace in traces]}",
        )
        check(
            all(
                query not in json.dumps(traces, ensure_ascii=False)
                for query in (NORMAL_SEARCH_QUERY, REPEALED_ADDRESS, f"{REPEALED_DOC_NUMBER} Điều 62 Khoản 7")
            ),
            "traces bị nhiễu nội dung MCP",
        )
        check(
            self._scalar("SELECT count(*) FROM budget_reservations WHERE mcp_call_id IS NOT NULL") == 0,
            "MCP mặc định có khoản giữ ngân sách",
        )
        check(
            self._scalar("SELECT count(*) FROM budget_reservations WHERE settled_at IS NULL") == 0,
            "còn khoản giữ chưa quyết toán",
        )
        check(
            self._scalar("SELECT count(*) FROM mcp_calls WHERE status = 'running'") == 0,
            "còn mcp_calls running (rò slot)",
        )

        corpus = self.db.json_value(
            "SELECT json_build_object('dataset_version', (SELECT dataset_version FROM corpus_meta), "
            "'documents', (SELECT count(*) FROM documents), 'chunks', (SELECT count(*) FROM chunks))"
        )
        check(corpus["documents"] == 50, f"corpus documents={corpus['documents']}")
        check(int(corpus["chunks"]) > 0, "corpus chunks rỗng")

        self.note(
            "mixed_load",
            burst_mcp_requests=burst_count,
            burst_mcp_ok=len(mcp_ok),
            burst_mcp_busy_rate_limited=len(mcp_busy),
            observed_max_overlap=overlap,
            followup_mcp_ok=sum(1 for item in followups if item["ok"]),
            chat_turns=len(chat_results),
            chat_statuses=[result["frames"][-1]["data"].get("status") for result in chat_results],
            auth_login_status=login_result["status"],
            auth_me_status=me_result["status"],
            slot_leak=False,
            mcp_rerank_used=False,
            mcp_cost_usd=0,
            traces_created=len(traces),
            budget_mcp_reservations=0,
            open_budget_reservations=0,
        )
        self.note(
            "corpus_runtime",
            dataset_version=corpus["dataset_version"],
            documents=corpus["documents"],
            chunks=corpus["chunks"],
        )

    # -- HTTP + DB helpers ---------------------------------------------------

    def _timed_search(self, index: int) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            result = self.mcp.call_tool("search_traffic_law", {"query": NORMAL_SEARCH_QUERY, "limit": 4})
        except Exception as exc:  # pragma: no cover - lỗi mạng là FAIL có bằng chứng
            return {
                "index": index,
                "ok": False,
                "error_code": "network_error",
                "message": str(exc),
                "started": started,
                "ended": time.perf_counter(),
                "latency_ms": 0.0,
            }
        ended = time.perf_counter()
        is_error = bool(result.get("isError"))
        payload = result.get("structuredContent") or {}
        return {
            "index": index,
            "ok": not is_error,
            "error_code": payload.get("error_code"),
            "message": str(payload.get("message", "")),
            "started": started,
            "ended": ended,
            "latency_ms": round((ended - started) * 1000, 1),
        }

    def _timed_chat(self, cookie: str, question: str) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            result = self.client.stream_chat(cookie=cookie, question=question)
            result["latency_ms"] = round((time.perf_counter() - started) * 1000, 1)
            return result
        except Exception as exc:
            return {"status": 0, "frames": [], "body": str(exc), "content_type": None, "latency_ms": 0.0}

    def _timed_login(self, email: str, password: str) -> dict[str, Any]:
        started = time.perf_counter()
        response = self.client.request(
            "POST",
            "/api/auth/login",
            headers={"Origin": self.client.origin},
            json_body={"email": email, "password": password},
        )
        cookie = self._extract_cookie(response.header("set-cookie") or "")
        return {
            "status": response.status,
            "cookie": cookie,
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
        }

    def _timed_me(self, cookie: str, expected_email: str) -> dict[str, Any]:
        started = time.perf_counter()
        response = self.client.request(
            "GET",
            "/api/auth/me",
            headers={"Origin": self.client.origin, "Cookie": cookie},
        )
        payload = response.json() if response.status == 200 else {}
        return {
            "status": response.status,
            "email": payload.get("email"),
            "expected_email": expected_email,
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
        }

    def _register(self, email: str, password: str) -> str:
        response = self.client.request(
            "POST",
            "/api/auth/register",
            headers={"Origin": self.client.origin},
            json_body={"email": email, "password": password},
        )
        check(response.status == 200, f"đăng ký {email} HTTP {response.status}: {response.body[:200]!r}")
        cookie = self._extract_cookie(response.header("set-cookie") or "")
        check(bool(cookie), "đăng ký không trả cookie tlc_session")
        return cookie

    def _whoami(self, cookie: str) -> dict[str, Any]:
        response = self.client.request(
            "GET",
            "/api/auth/me",
            headers={"Origin": self.client.origin, "Cookie": cookie},
        )
        check(response.status == 200, f"GET /api/auth/me HTTP {response.status}")
        return response.json()

    @staticmethod
    def _extract_cookie(header: str) -> str:
        if "tlc_session=" not in header:
            return ""
        value = header.split("tlc_session=", 1)[1].split(";", 1)[0].strip()
        return f"tlc_session={value}" if value else ""

    @staticmethod
    def _max_overlap(results: list[dict[str, Any]]) -> int:
        events: list[tuple[float, int]] = []
        for item in results:
            events.append((item["started"], 1))
            events.append((item["ended"], -1))
        events.sort(key=lambda pair: (pair[0], pair[1]))
        active = 0
        peak = 0
        for _, delta in events:
            active += delta
            peak = max(peak, active)
        return peak

    def _mcp_rows(self) -> list[dict[str, Any]]:
        return self.db.json_value(
            "SELECT coalesce(json_agg(json_build_object("
            "'id', id, 'principal_kind', principal_kind, 'account_id', account_id, "
            "'client_ip_hash', client_ip_hash, 'tool_name', tool_name, 'rerank_used', rerank_used, "
            "'degraded', degraded, 'cost_usd', cost_usd, 'latency_ms', latency_ms, "
            "'status', status, 'error_code', error_code) ORDER BY id), '[]') FROM mcp_calls"
        )

    def _scalar(self, sql: str) -> int:
        text = self.db.query(sql)
        return int(text) if text else 0

    def _wait_terminal_state(self, *, expected_chats: int, timeout: float = 20.0) -> None:
        deadline = time.monotonic() + timeout
        last: tuple[int, int, int] | None = None
        while time.monotonic() < deadline:
            traces = self._scalar("SELECT count(*) FROM traces")
            running_mcp = self._scalar("SELECT count(*) FROM mcp_calls WHERE status = 'running'")
            open_reservations = self._scalar("SELECT count(*) FROM budget_reservations WHERE settled_at IS NULL")
            last = (traces, running_mcp, open_reservations)
            if traces == expected_chats and running_mcp == 0 and open_reservations == 0:
                return
            time.sleep(0.2)
        raise Failure(f"chưa chốt sổ sau {timeout}s (traces, running_mcp, open_reservations)={last}")

    def finish(self) -> int:
        self.report["finished_at"] = datetime.now(UTC).isoformat()
        self.report["passed"] = not self.failures
        report_path = Path(self.args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(self.report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"REPORT {report_path}", flush=True)
        if self.failures:
            print(f"{len(self.failures)} kiểm tra THẤT BẠI:", file=sys.stderr)
            for failure in self.failures:
                print(f"  - {failure}", file=sys.stderr)
            return 1
        print("Tất cả kiểm tra T07 core gate PASS", flush=True)
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--ca-cert", required=True)
    parser.add_argument("--token-file", required=True)
    parser.add_argument("--postgres-container", required=True)
    parser.add_argument("--postgres-user", default="traffic_law")
    parser.add_argument("--postgres-db", default="traffic_law")
    parser.add_argument("--config", required=True)
    parser.add_argument("--report", required=True)
    args = parser.parse_args(argv)
    harness = Harness(args)
    try:
        harness.run_smoke()
        harness.run_mixed_load()
    except BaseException as exc:
        harness.fail("unexpected", exc)
    return harness.finish()


if __name__ == "__main__":
    raise SystemExit(main())
