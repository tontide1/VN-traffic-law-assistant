"""Bộ chạy E2E thật trên stack dev (P6): guest / tài khoản / quản trị, không mock.

Cách chạy: ``cd backend && uv run python ../deploy/e2e/run_e2e.py [--max-paid-turns N] [--keep-db] [--base-url URL]``

Bộ chạy tạo DB nháp ``traffic_law_e2e_p6`` (DROP + CREATE từ admin DSN suy ra từ
``DATABASE_URL``), migrate + nạp corpus, rồi khởi động backend riêng trên cổng E2E
với ``DATABASE_URL`` trỏ DB nháp và bootstrap ``super_admin`` qua env riêng của tiến
trình đó. Cuối cùng dừng backend và DROP DB nháp (trừ ``--keep-db``); DB dev không bị
đụng tới (đếm ``traces`` trước/sau). Trần chi phí mặc định 3 lượt gọi model: một lượt
được tính là trả phí khi trace có ``detail.analyzer`` hoặc ``detail.generations``
khác rỗng. Các bước không cần trích dẫn dùng câu hỏi > 500 ký tự (``refusal``, miễn
phí). Không in giá trị ``.env`` hay khoá. Report JSON ghi ``.dev-stack/e2e-report.json``.
Yêu cầu stack dev đã chạy (PostgreSQL + embedding-service thật): ``deploy/dev-stack.sh up``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import socket
import subprocess
import time
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

import httpx
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
STATE_DIR = REPO_ROOT / ".dev-stack"
LOG_DIR = STATE_DIR / "logs"
REPORT_PATH = STATE_DIR / "e2e-report.json"
SCRATCH_DB = "traffic_law_e2e_p6"
ORIGIN = "http://127.0.0.1:5173"
SETTINGS_KEY_NAME = "openrouter_api_key"

# Câu hỏi một thực tế trong bằng chứng (đã chạy thật thành công trên stack này ngày 2026-12-09);
# câu nồng độ cồn nhiều khoảng số dễ lỗi kiểm trích dẫn ở lần sinh lại nên không dùng cho bước bắt buộc trích dẫn.
GUEST_QUESTION = (
    "Mức phạt lỗi không đội mũ bảo hiểm khi điều khiển xe máy là bao nhiêu?"
)
ACCOUNT_QUESTION_1 = (
    "Khi điều khiển xe máy mà không đội mũ bảo hiểm thì bị xử phạt bao nhiêu tiền?"
)
_LONG_BASE = (
    "Tôi muốn hỏi thêm: nếu đã uống rượu bia thì có được điều khiển xe máy tham gia giao thông không, "
    "mức phạt trong hơi thở có nồng độ cồn là bao nhiêu, và còn bị xử lý thêm những hình thức nào khác không? "
)
ACCOUNT_QUESTION_2_LONG = _LONG_BASE * 6  # > 500 ký tự (refusal miễn phí), < 2000 ký tự
UNACCENTED_SEARCH = "khong doi mu bao hiem"

PASSWORD_OLD = "E2eP6!oldpass-2026"
PASSWORD_NEW = "E2eP6!newpass-2026"
ADMIN_PASSWORD = "E2eP6!adminpass-2026"
FAKE_OPENROUTER_KEY = (
    "sk-or-v1-p6e2e-fake000000000001"  # khoá giả, chỉ dùng để kiểm PUT settings
)
EXPECTED_FAKE_MASKED = f"{FAKE_OPENROUTER_KEY[:6]}…{FAKE_OPENROUTER_KEY[-4:]}"
TRACE_STATUSES = {"answer", "answer_warning", "refusal", "xa_giao", "error", "budget"}
FULL_ORDER = [
    "analyzing",
    "retrieving",
    "evidence",
    "generating",
    "checking",
    "answer",
    "done",
]


def parse_env_file(path: Path) -> dict[str, str]:
    """Đọc ``KEY=VALUE`` của ``.env`` (bỏ qua chú thích/dòng trống); không in giá trị."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def build_child_env(
    database_url: str, admin_email: str, allowed_origins: str
) -> dict[str, str]:
    """Env cho tiến trình con: kế thừa môi trường + ``.env``, ghi đè các biến của E2E."""
    env = dict(os.environ)
    for key, value in parse_env_file(REPO_ROOT / ".env").items():
        env.setdefault(key, value)
    env["DATABASE_URL"] = database_url
    env["BOOTSTRAP_SUPER_ADMIN_EMAIL"] = admin_email
    env["BOOTSTRAP_SUPER_ADMIN_PASSWORD"] = ADMIN_PASSWORD
    env["COOKIE_SECURE"] = (
        "false"  # E2E chạy HTTP cục bộ; cookie Secure sẽ không được gửi lại
    )
    origins = [item.strip() for item in allowed_origins.split(",") if item.strip()]
    for extra in (ORIGIN, "http://127.0.0.1:18020"):
        if extra not in origins:
            origins.append(extra)
    env["ALLOWED_ORIGINS"] = ",".join(origins)
    return env


def scrub(text: str, secrets: list[str]) -> str:
    """Thay mọi mật khẩu/DSN/khoá đã biết bằng ``***`` trước khi in hoặc ghi report."""
    cleaned = text
    for secret in sorted((item for item in secrets if item), key=len, reverse=True):
        cleaned = cleaned.replace(secret, "***")
    return cleaned[:1200]


class Runner:
    """Gom kết quả từng bước, in ``PASS/FAIL <kịch bản>/<bước>`` và giữ report JSON."""

    def __init__(self, secrets: list[str]) -> None:
        self.steps: list[dict[str, object]] = []
        self.secrets = secrets

    def record(self, scenario: str, step: str, ok: bool, detail: str = "") -> bool:
        cleaned = scrub(detail, self.secrets)
        status = "PASS" if ok else "FAIL"
        print(
            f"{status} {scenario}/{step}" + (f" — {cleaned}" if cleaned else ""),
            flush=True,
        )
        self.steps.append(
            {"scenario": scenario, "step": step, "status": status, "detail": cleaned}
        )
        return ok

    def check(
        self, scenario: str, step: str, condition: bool, detail: str = ""
    ) -> bool:
        return self.record(scenario, step, condition, detail)


def is_subsequence(names: list[str], expected: list[str]) -> bool:
    """True khi mọi mốc ``expected`` xuất hiện theo đúng thứ tự (cho phép lặp của retry)."""
    index = 0
    for name in names:
        if index < len(expected) and name == expected[index]:
            index += 1
    return index == len(expected)


def parse_sse(lines: list[str]) -> list[tuple[str, dict]]:
    frames: list[tuple[str, dict]] = []
    event = ""
    for line in lines:
        if line.startswith("event:"):
            event = line.removeprefix("event:").strip()
        elif line.startswith("data:") and event:
            try:
                data = json.loads(line.removeprefix("data:").strip())
            except json.JSONDecodeError:
                data = {}
            frames.append((event, data if isinstance(data, dict) else {}))
            event = ""
    return frames


def frame_of(frames: list[tuple[str, dict]], name: str) -> dict | None:
    for event, data in frames:
        if event == name:
            return data
    return None


def citations_valid(answer_text: str, chunks: list) -> bool:
    """Câu trả lời phải có ít nhất một trích dẫn ``[n]`` trỏ đúng vào bằng chứng."""
    cited = {int(match) for match in re.findall(r"\[(\d+)\]", answer_text)}
    return bool(cited) and bool(cited <= set(range(1, len(chunks) + 1)))


class E2E:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.base_url = args.base_url.rstrip("/")
        parts = urlsplit(self.base_url)
        self.host = parts.hostname or "127.0.0.1"
        self.port = parts.port or 18020
        self.suffix = datetime.now().strftime("%Y%m%d%H%M%S") + f"-{os.getpid()}"
        self.account_email = f"e2e-p6-{self.suffix}@example.com"
        self.admin_email = f"e2e-admin-p6-{self.suffix}@example.com"

        merged = dict(os.environ)
        for key, value in parse_env_file(REPO_ROOT / ".env").items():
            merged.setdefault(key, value)
        self.merged_env = merged
        self.original_url = merged.get("DATABASE_URL", "").strip()
        self.allowed_origins = merged.get("ALLOWED_ORIGINS", "")
        self.embedding_base_url = merged.get(
            "EMBEDDING_BASE_URL", "http://127.0.0.1:8002"
        ).rstrip("/")

        secrets = [
            self.original_url,
            PASSWORD_OLD,
            PASSWORD_NEW,
            ADMIN_PASSWORD,
            FAKE_OPENROUTER_KEY,
        ]
        for key, value in merged.items():
            upper = key.upper()
            if value and any(
                marker in upper for marker in ("KEY", "PASSWORD", "SECRET", "TOKEN")
            ):
                secrets.append(value)
        self.secret_values = secrets
        self.runner = Runner(secrets)
        self.scratch_url = ""
        self.admin_dsn = ""
        self.child_env: dict[str, str] = {}
        self.backend_proc: subprocess.Popen | None = None
        self.backend_log = None
        self.dev_traces_before: int | None = None
        self.dev_traces_after: int | None = None
        self.paid_turns = 0
        self.cost_usd = 0.0
        self.trace_rows = 0
        self.paid_exceeded = False
        # Dữ liệu chia sẻ giữa các kịch bản.
        self.guest_trace_id: int | None = None
        self.account_conversation_id: int | None = None
        self.account_id: int | None = None

    # -- Hạ tầng -------------------------------------------------------------

    def derive_dsns(self) -> bool:
        if not self.original_url:
            return self.runner.check(
                "ha_tang",
                "DATABASE_URL có trong .env/môi trường",
                False,
                "thiếu DATABASE_URL; sao chép .env.example thành .env và điền giá trị thật",
            )
        info = conninfo_to_dict(self.original_url)
        if not info.get("dbname"):
            return self.runner.check(
                "ha_tang",
                "DATABASE_URL có tên database",
                False,
                "DATABASE_URL thiếu dbname",
            )
        if SCRATCH_DB != "traffic_law_e2e_p6":
            return self.runner.check(
                "ha_tang",
                "SCRATCH_DB đúng hằng số traffic_law_e2e_p6",
                False,
                "SCRATCH_DB không đúng hằng số; từ chối chạy để không chạm nhầm DB dev",
            )
        if info.get("dbname") == SCRATCH_DB:
            return self.runner.check(
                "ha_tang",
                "DATABASE_URL không trỏ thẳng vào DB nháp",
                False,
                "DATABASE_URL đã trỏ vào traffic_law_e2e_p6; hãy trỏ về DB dev "
                "(bộ chạy sẽ DROP DB nháp ở cuối lần chạy)",
            )
        admin = dict(info)
        admin["dbname"] = "postgres"
        self.admin_dsn = make_conninfo(**admin)
        if "://" in self.original_url:
            # Giữ dạng URI postgresql:// cho Alembic/SQLAlchemy (env.py chỉ chuyển tiền tố này);
            # DSN keyword của make_conninfo khiến alembic không nhận được dialect.
            parts = urlsplit(self.original_url)
            self.scratch_url = urlunsplit(parts._replace(path="/" + SCRATCH_DB))
        else:
            scratch = dict(info)
            scratch["dbname"] = SCRATCH_DB
            self.scratch_url = make_conninfo(**scratch)
        # Runner giữ cùng một list (self.runner.secrets is self.secret_values):
        # chỉ thêm vào secret_values một lần, kể cả mật khẩu trong DSN và mật
        # khẩu bootstrap super_admin, để scrub() che trước khi in/ghi report.
        for secret in (
            info.get("password"),
            ADMIN_PASSWORD,
            self.scratch_url,
            self.admin_dsn,
        ):
            if secret and secret not in self.secret_values:
                self.secret_values.append(secret)
        self.child_env = build_child_env(
            self.scratch_url, self.admin_email, self.allowed_origins
        )
        return self.runner.check(
            "ha_tang",
            "suy admin DSN + scratch DSN từ DATABASE_URL",
            True,
            f"scratch_db={SCRATCH_DB}",
        )

    def dev_trace_count(self) -> int:
        with psycopg.connect(self.original_url) as conn:
            row = conn.execute("SELECT count(*) FROM traces").fetchone()
        return int(row[0])

    def recreate_scratch_db(self) -> bool:
        try:
            with psycopg.connect(self.admin_dsn, autocommit=True) as conn:
                conn.execute(
                    sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                        sql.Identifier(SCRATCH_DB)
                    )
                )
                conn.execute(
                    sql.SQL("CREATE DATABASE {}").format(sql.Identifier(SCRATCH_DB))
                )
        except Exception as exc:
            return self.runner.check(
                "ha_tang", "tạo DB nháp", False, f"{type(exc).__name__}: {exc}"
            )
        return self.runner.check(
            "ha_tang", "tạo DB nháp (DROP+CREATE)", True, SCRATCH_DB
        )

    def drop_scratch_db(self) -> bool:
        if self.args.keep_db:
            return self.runner.record(
                "ha_tang",
                "DROP DB nháp sau khi chạy",
                True,
                "--keep-db: giữ lại để soi",
            )
        try:
            with psycopg.connect(self.admin_dsn, autocommit=True) as conn:
                conn.execute(
                    sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                        sql.Identifier(SCRATCH_DB)
                    )
                )
                remaining = conn.execute(
                    "SELECT 1 FROM pg_database WHERE datname = %s", (SCRATCH_DB,)
                ).fetchone()
        except Exception as exc:
            return self.runner.check(
                "ha_tang",
                "DROP DB nháp sau khi chạy",
                False,
                f"{type(exc).__name__}: {exc}",
            )
        ok = remaining is None
        return self.runner.check(
            "ha_tang",
            "DROP DB nháp sau khi chạy",
            ok,
            "pg_database không còn traffic_law_e2e_p6" if ok else "DB nháp vẫn còn",
        )

    def run_step_command(
        self, scenario: str, step: str, argv: list[str], timeout: int = 600
    ) -> bool:
        try:
            proc = subprocess.run(
                argv,
                cwd=BACKEND_DIR,
                env=self.child_env,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except Exception as exc:
            return self.runner.check(
                scenario, step, False, f"{type(exc).__name__}: {exc}"
            )
        tail = scrub((proc.stdout or "") + (proc.stderr or ""), self.secret_values)
        if proc.returncode != 0:
            return self.runner.check(
                scenario, step, False, f"exit={proc.returncode}; {tail[-1000:]}"
            )
        detail = ""
        try:
            parsed = json.loads(proc.stdout)
            if isinstance(parsed, dict):
                detail = ", ".join(f"{key}={parsed[key]}" for key in sorted(parsed)[:8])
        except (json.JSONDecodeError, TypeError):
            detail = tail.strip().splitlines()[-1] if tail.strip() else ""
        return self.runner.check(scenario, step, True, detail)

    def port_in_use(self) -> bool:
        with socket.socket() as sock:
            sock.settimeout(1)
            return sock.connect_ex((self.host, self.port)) == 0

    def start_backend(self) -> bool:
        if self.port_in_use():
            return self.runner.check(
                "ha_tang",
                "cổng E2E còn trống trước khi khởi động backend",
                False,
                f"{self.host}:{self.port} đang bị tiến trình ngoài E2E chiếm",
            )
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        self.backend_log = (LOG_DIR / "e2e-backend.log").open("ab")
        argv = [
            "uv",
            "run",
            "uvicorn",
            "--factory",
            "traffic_law_chatbot.api:create_app",
            "--host",
            self.host,
            "--port",
            str(self.port),
        ]
        try:
            self.backend_proc = subprocess.Popen(
                argv,
                cwd=BACKEND_DIR,
                env=self.child_env,
                stdout=self.backend_log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except Exception as exc:
            return self.runner.check(
                "ha_tang",
                "khởi động backend E2E",
                False,
                f"{type(exc).__name__}: {exc}",
            )
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            if self.backend_proc.poll() is not None:
                return self.runner.check(
                    "ha_tang",
                    "backend E2E sẵn sàng (/healthz)",
                    False,
                    f"tiến trình đã dừng sớm, exit={self.backend_proc.returncode}; xem .dev-stack/logs/e2e-backend.log",
                )
            try:
                resp = httpx.get(f"{self.base_url}/healthz", timeout=3)
                if resp.status_code == 200:
                    return self.runner.check(
                        "ha_tang",
                        "backend E2E sẵn sàng (/healthz)",
                        True,
                        f"base_url={self.base_url} db={SCRATCH_DB}",
                    )
            except httpx.HTTPError:
                pass
            time.sleep(1)
        return self.runner.check(
            "ha_tang",
            "backend E2E sẵn sàng (/healthz)",
            False,
            "chờ 180s vẫn chưa 200; xem .dev-stack/logs/e2e-backend.log",
        )

    def stop_backend(self) -> None:
        proc = self.backend_proc
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                proc.terminate()
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    proc.kill()
                proc.wait(timeout=10)
        self.backend_proc = None
        if self.backend_log is not None:
            self.backend_log.close()
            self.backend_log = None

    def check_embedding(self) -> bool:
        try:
            resp = httpx.get(f"{self.embedding_base_url}/healthz", timeout=5)
            ok = resp.status_code == 200
            detail = f"GET {self.embedding_base_url}/healthz -> {resp.status_code}"
        except httpx.HTTPError as exc:
            ok, detail = (
                False,
                f"{type(exc).__name__}; hãy chạy deploy/dev-stack.sh up trước",
            )
        return self.runner.check(
            "ha_tang", "embedding-service thật sẵn sàng", ok, detail
        )

    # -- DB nháp: truy vấn dùng cho đếm lượt trả phí & chi phí ----------------

    def scratch_traces(self) -> list[tuple[int, dict, float]]:
        rows: list[tuple[int, dict, float]] = []
        with psycopg.connect(self.scratch_url) as conn:
            fetched = conn.execute(
                "SELECT id, detail, cost_usd FROM traces ORDER BY id"
            ).fetchall()
        for trace_id, detail, cost in fetched:
            parsed = detail if isinstance(detail, dict) else {}
            if isinstance(detail, str):
                try:
                    loaded = json.loads(detail)
                    parsed = loaded if isinstance(loaded, dict) else {}
                except json.JSONDecodeError:
                    parsed = {}
            rows.append((int(trace_id), parsed, float(cost or 0)))
        return rows

    @staticmethod
    def is_paid(detail: dict) -> bool:
        return bool(detail.get("analyzer")) or bool(detail.get("generations"))

    def wait_trace_detail(self, trace_id: int | None, timeout: float = 15.0) -> dict:
        if trace_id is None:
            return {}
        deadline = time.monotonic() + timeout
        detail: dict = {}
        while time.monotonic() < deadline:
            for row_id, row_detail, _cost in self.scratch_traces():
                if row_id == trace_id:
                    detail = row_detail
                    break
            if detail:
                return detail
            time.sleep(0.5)
        return detail

    def refresh_cost(self) -> None:
        rows = self.scratch_traces()
        self.trace_rows = len(rows)
        self.paid_turns = sum(1 for _id, detail, _cost in rows if self.is_paid(detail))
        self.cost_usd = sum(cost for _id, _detail, cost in rows)

    def paid_gate(self, scenario: str, step: str) -> bool:
        """Đếm lại lượt trả phí từ DB nháp; vượt trần thì FAIL và chặn lượt trả phí sau."""
        try:
            self.refresh_cost()
        except Exception as exc:
            return self.runner.check(
                scenario,
                step,
                False,
                f"không đọc được traces nháp: {type(exc).__name__}",
            )
        ok = self.paid_turns <= self.args.max_paid_turns
        if not ok:
            self.paid_exceeded = True
        return self.runner.check(
            scenario,
            step,
            ok,
            f"paid_turns={self.paid_turns}/{self.args.max_paid_turns} cost_usd={self.cost_usd:.6f}",
        )

    # -- HTTP dùng chung ------------------------------------------------------

    @staticmethod
    def make_client(
        base_url: str, extra_headers: dict[str, str] | None = None
    ) -> httpx.Client:
        headers = {"Origin": ORIGIN}
        if extra_headers:
            headers.update(extra_headers)
        return httpx.Client(
            base_url=base_url, headers=headers, timeout=httpx.Timeout(120, connect=10)
        )

    def stream_chat(
        self, client: httpx.Client, payload: dict
    ) -> tuple[int, list[tuple[str, dict]], str]:
        lines: list[str] = []
        body_tail = ""
        with client.stream("POST", "/api/chat", json=payload) as resp:
            status = resp.status_code
            if status != 200:
                body_tail = resp.read().decode("utf-8", "replace")
                return status, [], body_tail
            for line in resp.iter_lines():
                lines.append(line)
        return status, parse_sse(lines), body_tail

    def short_body(self, resp: httpx.Response) -> str:
        return scrub(resp.text, self.secret_values)[:300]

    # -- Kịch bản guest --------------------------------------------------------

    def scenario_guest(self) -> None:
        scenario = "guest"
        client = self.make_client(self.base_url)
        trace_id: int | None = None
        chunk_id: str | None = None
        doc_id: str | None = None
        try:
            status, frames, body = self.stream_chat(
                client, {"question": GUEST_QUESTION, "history": []}
            )
            names = [event for event, _data in frames]
            evidence = frame_of(frames, "evidence") or {}
            answer = frame_of(frames, "answer")
            done = frame_of(frames, "done") or {}
            chunks = (
                evidence.get("chunks")
                if isinstance(evidence.get("chunks"), list)
                else []
            )
            raw_trace = done.get("trace_id")
            trace_id = int(raw_trace) if isinstance(raw_trace, int) else None
            self.guest_trace_id = trace_id

            order_ok = (
                is_subsequence(names, FULL_ORDER)
                and bool(names)
                and names[0] == "analyzing"
                and names[-1] == "done"
            )
            self.runner.check(
                scenario,
                "SSE đầy đủ theo thứ tự tới done",
                status == 200 and order_ok,
                f"http={status} frames={','.join(names) or body[:200]}",
            )
            answer_text = str(answer.get("text", "")) if answer else ""
            cites_ok = bool(answer) and citations_valid(answer_text, chunks)
            error_frame = frame_of(frames, "error") or {}
            generating_frame = frame_of(frames, "generating") or {}
            self.runner.check(
                scenario,
                "evidence/answer kèm trích dẫn [n]",
                bool(chunks) and cites_ok,
                f"status={done.get('status')} chunks={len(chunks)} trace_id={trace_id} "
                f"error={error_frame.get('reason')} generating_loi={generating_frame.get('loi')}",
            )
            self.paid_gate(scenario, "trần chi phí sau lượt guest")
            if chunks and isinstance(chunks[0], dict):
                chunk_id = str(chunks[0].get("chunk_id") or "") or None
                doc_id = str(chunks[0].get("doc_id") or "") or None

            if trace_id is None:
                self.runner.check(
                    scenario, "feedback 200/204", False, "thiếu trace_id từ done"
                )
            else:
                resp = client.post(
                    "/api/feedback", json={"trace_id": trace_id, "rating": 1}
                )
                self.runner.check(
                    scenario,
                    "feedback 200/204",
                    resp.status_code in (200, 204),
                    f"http={resp.status_code} {self.short_body(resp)}",
                )

            if trace_id is None or chunk_id is None:
                self.runner.check(
                    scenario,
                    "citation report lần 2 -> 409",
                    False,
                    "thiếu trace_id/chunk_id từ bằng chứng",
                )
            else:
                payload = {
                    "trace_id": trace_id,
                    "chunk_id": chunk_id,
                    "reason": "sai_dieu_khoan",
                }
                first = client.post("/api/citation-reports", json=payload)
                second = client.post("/api/citation-reports", json=payload)
                self.runner.check(
                    scenario,
                    "citation report lần 2 -> 409",
                    first.status_code in (200, 204) and second.status_code == 409,
                    f"first={first.status_code} second={second.status_code}",
                )

            if doc_id is None:
                self.runner.check(
                    scenario,
                    "GET /api/documents/{doc_id}",
                    False,
                    "evidence không có doc_id",
                )
            else:
                resp = client.get(f"/api/documents/{quote(doc_id, safe='')}")
                got_id = ""
                if resp.status_code == 200:
                    try:
                        got_id = str(resp.json().get("document", {}).get("doc_id", ""))
                    except (ValueError, AttributeError):
                        got_id = ""
                self.runner.check(
                    scenario,
                    "GET /api/documents/{doc_id}",
                    resp.status_code == 200 and got_id == doc_id,
                    f"http={resp.status_code} doc_id={doc_id}",
                )
        except Exception as exc:
            self.runner.record(
                scenario,
                "kịch bản guest chạy trọn",
                False,
                f"{type(exc).__name__}: {exc}",
            )
        finally:
            client.close()

    # -- Kịch bản tài khoản ----------------------------------------------------

    def scenario_account(self) -> None:
        scenario = "tai_khoan"
        client = self.make_client(self.base_url)
        old_session_client = self.make_client(self.base_url)
        frames_1: list[tuple[str, dict]] = []
        frames_2: list[tuple[str, dict]] = []
        conversation_id: int | None = None
        try:
            resp = client.post(
                "/api/auth/register",
                json={"email": self.account_email, "password": PASSWORD_OLD},
            )
            me = client.get("/api/auth/me")
            self.runner.check(
                scenario,
                "đăng ký + có phiên (GET /me)",
                resp.status_code == 200 and me.status_code == 200,
                f"register={resp.status_code} me={me.status_code} email={self.account_email}",
            )

            resp_old = old_session_client.post(
                "/api/auth/login",
                json={"email": self.account_email, "password": PASSWORD_OLD},
            )
            self.runner.check(
                scenario,
                "đăng nhập phiên cũ (để kiểm thu hồi)",
                resp_old.status_code == 200,
                f"http={resp_old.status_code}",
            )

            def run_turn(payload: dict) -> tuple[int, list[tuple[str, dict]], str]:
                return self.stream_chat(client, payload)

            if self.paid_exceeded:
                self.runner.check(
                    scenario,
                    "lượt 1 (trả phí) hỏi/đáp",
                    False,
                    "đã vượt trần paid turns",
                )
            else:
                status, frames_1, body = run_turn(
                    {"question": ACCOUNT_QUESTION_1, "history": []}
                )
                done = frame_of(frames_1, "done") or {}
                answer = frame_of(frames_1, "answer")
                raw_conv = done.get("conversation_id")
                conversation_id = int(raw_conv) if isinstance(raw_conv, int) else None
                self.account_conversation_id = conversation_id
                answer_text = str(answer.get("text", "")) if answer else ""
                evidence = frame_of(frames_1, "evidence") or {}
                chunks = (
                    evidence.get("chunks")
                    if isinstance(evidence.get("chunks"), list)
                    else []
                )
                ok = (
                    status == 200
                    and done.get("status") in ("answer", "answer_warning")
                    and conversation_id is not None
                    and bool(answer)
                    and citations_valid(answer_text, chunks)
                )
                self.runner.check(
                    scenario,
                    "lượt 1 (trả phí) hỏi/đáp + conversation_id",
                    ok,
                    f"http={status} done={done.get('status')} conv={conversation_id} {body[:150]}",
                )
                self.paid_gate(scenario, "trần chi phí sau lượt 1")

            if conversation_id is None:
                self.runner.check(
                    scenario,
                    "lượt 2 dài >500 -> refusal miễn phí",
                    False,
                    "thiếu conversation_id từ lượt 1",
                )
                frames_2 = []
            else:
                status, frames_2, body = run_turn(
                    {
                        "question": ACCOUNT_QUESTION_2_LONG,
                        "history": [],
                        "conversation_id": conversation_id,
                    }
                )
                names = [event for event, _data in frames_2]
                refusal = frame_of(frames_2, "refusal") or {}
                done = frame_of(frames_2, "done") or {}
                ok = (
                    status == 200
                    and names == ["refusal", "done"]
                    and refusal.get("reason") == "vuot_tran_do_dai"
                    and done.get("status") == "refusal"
                    and done.get("conversation_id") == conversation_id
                )
                self.runner.check(
                    scenario,
                    "lượt 2 dài >500 -> refusal miễn phí",
                    ok,
                    f"http={status} frames={','.join(names)} reason={refusal.get('reason')} {body[:150]}",
                )

            if conversation_id is None:
                self.runner.check(
                    scenario,
                    "GET /api/conversations có hội thoại",
                    False,
                    "thiếu conversation_id",
                )
            else:
                resp_list = client.get("/api/conversations")
                ids = (
                    [row.get("id") for row in resp_list.json()]
                    if resp_list.status_code == 200
                    else []
                )
                self.runner.check(
                    scenario,
                    "GET /api/conversations có hội thoại",
                    resp_list.status_code == 200 and conversation_id in ids,
                    f"http={resp_list.status_code} ids={ids}",
                )

                resp_detail = client.get(f"/api/conversations/{conversation_id}")
                turns = resp_detail.json() if resp_detail.status_code == 200 else []
                questions = (
                    [turn.get("question") for turn in turns]
                    if isinstance(turns, list)
                    else []
                )
                replay_ok = (
                    isinstance(turns, list)
                    and len(turns) == 2
                    and questions == [ACCOUNT_QUESTION_1, ACCOUNT_QUESTION_2_LONG]
                )
                if replay_ok:

                    def replay_events(turn: dict) -> list[tuple[str, dict]]:
                        events = turn.get("payload", {}).get("events", [])
                        return [(str(event), data) for event, data in events]

                    replay_ok = (
                        replay_events(turns[0]) == frames_1
                        and replay_events(turns[1]) == frames_2
                    )
                self.runner.check(
                    scenario,
                    "GET /api/conversations/{id} replay khớp 2 lượt",
                    replay_ok,
                    f"http={resp_detail.status_code} turns={len(turns) if isinstance(turns, list) else 'n/a'}",
                )

                resp_search = client.get(
                    "/api/conversations", params={"q": UNACCENTED_SEARCH}
                )
                hit_ids = (
                    [row.get("id") for row in resp_search.json()]
                    if resp_search.status_code == 200
                    else []
                )
                self.runner.check(
                    scenario,
                    "tìm không dấu (khong doi mu bao hiem)",
                    conversation_id in hit_ids,
                    f"http={resp_search.status_code} hits={hit_ids}",
                )

            resp_pw = client.post(
                "/api/auth/password",
                json={"old_password": PASSWORD_OLD, "new_password": PASSWORD_NEW},
            )
            self.runner.check(
                scenario,
                "đổi mật khẩu POST /api/auth/password",
                resp_pw.status_code == 204,
                f"http={resp_pw.status_code} {self.short_body(resp_pw)}",
            )

            revoked = old_session_client.get("/api/auth/me")
            self.runner.check(
                scenario,
                "phiên cũ bị thu hồi",
                revoked.status_code == 401,
                f"GET /me phiên cũ -> {revoked.status_code}",
            )

            current = client.get("/api/auth/me")
            self.runner.check(
                scenario,
                "phiên hiện tại vẫn hợp lệ sau đổi mật khẩu",
                current.status_code == 200,
                f"http={current.status_code}",
            )

            fresh = self.make_client(self.base_url)
            try:
                login_old = fresh.post(
                    "/api/auth/login",
                    json={"email": self.account_email, "password": PASSWORD_OLD},
                )
                login_new = fresh.post(
                    "/api/auth/login",
                    json={"email": self.account_email, "password": PASSWORD_NEW},
                )
                self.runner.check(
                    scenario,
                    "login mật khẩu mới OK, mật khẩu cũ 401",
                    login_old.status_code == 401 and login_new.status_code == 200,
                    f"old={login_old.status_code} new={login_new.status_code}",
                )
            finally:
                fresh.close()
        except Exception as exc:
            self.runner.record(
                scenario,
                "kịch bản tài khoản chạy trọn",
                False,
                f"{type(exc).__name__}: {exc}",
            )
        finally:
            client.close()
            old_session_client.close()

    # -- Kịch bản quản trị -------------------------------------------------------

    def scenario_admin(self) -> None:
        scenario = "quan_tri"
        write_headers = {"X-Requested-With": "XMLHttpRequest"}
        client = self.make_client(self.base_url)
        try:
            resp = client.post(
                "/api/admin/session",
                json={"email": self.admin_email, "password": ADMIN_PASSWORD},
            )
            body = resp.json() if resp.status_code == 200 else {}
            self.runner.check(
                scenario,
                "POST /api/admin/session (super_admin bootstrap)",
                resp.status_code == 200
                and body.get("is_admin") is True
                and body.get("role") == "super_admin",
                f"http={resp.status_code} role={body.get('role')}",
            )

            resp_traces = client.get(
                "/api/admin/traces", params={"limit": 50, "offset": 0}
            )
            trace_ids = (
                [row.get("id") for row in resp_traces.json()]
                if resp_traces.status_code == 200
                else []
            )
            self.runner.check(
                scenario,
                "GET /api/admin/traces chứa trace vừa sinh",
                resp_traces.status_code == 200 and self.guest_trace_id in trace_ids,
                f"http={resp_traces.status_code} trace_id={self.guest_trace_id} count={len(trace_ids)}",
            )

            target_trace = self.guest_trace_id
            if target_trace is None:
                self.runner.check(
                    scenario,
                    "GET /api/admin/traces/{id} có detail.ms/detail.chi_phi",
                    False,
                    "thiếu trace_id của guest",
                )
            else:
                self.wait_trace_detail(target_trace)
                resp_detail = client.get(f"/api/admin/traces/{target_trace}")
                detail = (
                    resp_detail.json().get("detail")
                    if resp_detail.status_code == 200
                    else None
                )
                ok = (
                    isinstance(detail, dict)
                    and "ms" in detail
                    and "chi_phi" in detail
                    and isinstance(detail.get("ms"), dict)
                    and "total" in detail["ms"]
                    and isinstance(detail.get("chi_phi"), dict)
                )
                self.runner.check(
                    scenario,
                    "GET /api/admin/traces/{id} có detail.ms/detail.chi_phi",
                    ok,
                    f"http={resp_detail.status_code} keys={sorted(detail) if isinstance(detail, dict) else 'n/a'}",
                )

            resp_stats = client.get("/api/admin/stats/daily", params={"days": 30})
            stats = resp_stats.json() if resp_stats.status_code == 200 else {}
            days = stats.get("days") if isinstance(stats.get("days"), list) else []
            totals = (
                stats.get("totals") if isinstance(stats.get("totals"), dict) else {}
            )
            keys_ok = all(
                isinstance(day.get("by_status"), dict)
                and set(day["by_status"]) == TRACE_STATUSES
                for day in days
            )
            sum_days = sum(int(day.get("turns", 0)) for day in days)
            by_status_sum = (
                sum((totals.get("by_status") or {}).values())
                if isinstance(totals.get("by_status"), dict)
                else -1
            )
            self.runner.check(
                scenario,
                "stats/daily 30 ngày đủ 6 status + turns khớp",
                resp_stats.status_code == 200
                and len(days) == 30
                and keys_ok
                and int(totals.get("turns", -1)) == sum_days
                and by_status_sum == sum_days,
                f"http={resp_stats.status_code} days={len(days)} "
                f"totals_turns={totals.get('turns')} sum_days={sum_days}",
            )

            resp_usage = client.get("/api/admin/usage")
            usage_rows = resp_usage.json() if resp_usage.status_code == 200 else []
            account_row = next(
                (row for row in usage_rows if row.get("email") == self.account_email),
                None,
            )
            if account_row is not None and isinstance(
                account_row.get("account_id"), int
            ):
                self.account_id = int(account_row["account_id"])
            self.runner.check(
                scenario,
                "GET /api/admin/usage có dòng cho tài khoản vừa tạo",
                resp_usage.status_code == 200 and account_row is not None,
                f"http={resp_usage.status_code} turns={account_row.get('turns') if account_row else 'n/a'}",
            )

            if self.account_id is None:
                self.runner.check(
                    scenario,
                    "khoá tài khoản -> login 403",
                    False,
                    "không tìm được account_id từ usage",
                )
            else:
                resp_lock = client.post(
                    f"/api/admin/accounts/{self.account_id}/lock",
                    json={"locked": True},
                    headers=write_headers,
                )
                anon = self.make_client(self.base_url)
                try:
                    login_locked = anon.post(
                        "/api/auth/login",
                        json={"email": self.account_email, "password": PASSWORD_NEW},
                    )
                finally:
                    anon.close()
                self.runner.check(
                    scenario,
                    "khoá tài khoản -> login 403",
                    resp_lock.status_code == 200 and login_locked.status_code == 403,
                    f"lock={resp_lock.status_code} login={login_locked.status_code}",
                )

            resp_before = client.get("/api/admin/settings/openrouter-key")
            before = resp_before.json() if resp_before.status_code == 200 else {}
            version_before = (
                int(before.get("version", 0))
                if isinstance(before.get("version"), int)
                else 0
            )
            resp_put = client.put(
                "/api/admin/settings/openrouter-key",
                json={"key": FAKE_OPENROUTER_KEY},
                headers=write_headers,
            )
            put_body = resp_put.json() if resp_put.status_code == 200 else {}
            self.runner.check(
                scenario,
                "PUT settings khoá giả -> version tăng + masked đúng",
                resp_put.status_code == 200
                and put_body.get("configured") is True
                and put_body.get("masked") == EXPECTED_FAKE_MASKED
                and isinstance(put_body.get("version"), int)
                and int(put_body.get("version", 0)) == version_before + 1,
                f"http={resp_put.status_code} version={put_body.get('version')} masked={put_body.get('masked')}",
            )

            deleted = -1
            try:
                with psycopg.connect(self.scratch_url) as conn:
                    cursor = conn.execute(
                        "DELETE FROM settings WHERE key = %s", (SETTINGS_KEY_NAME,)
                    )
                    deleted = cursor.rowcount
                    conn.commit()
            except Exception as exc:
                self.runner.check(
                    scenario,
                    "xoá dòng settings khoá giả trong DB nháp",
                    False,
                    f"{type(exc).__name__}: {exc}",
                )
            else:
                self.runner.check(
                    scenario,
                    "xoá dòng settings khoá giả trong DB nháp",
                    deleted == 1,
                    f"deleted_rows={deleted}",
                )

            resp_after = client.get("/api/admin/settings/openrouter-key")
            after = resp_after.json() if resp_after.status_code == 200 else {}
            # Sau khi xoá dòng DB, khoá giả phải biến mất: version về 0 và nguồn không còn là "db".
            # ``source="env"``/``configured=true`` là fallback khoá thật trong .env (đúng thiết kế P5-04),
            # không phải khoá giả; chỉ khi .env trống khoá thì mới là configured=false/source=null.
            self.runner.check(
                scenario,
                "GET settings sau xoá: version=0, không còn nguồn db",
                resp_after.status_code == 200
                and after.get("version") == 0
                and after.get("source") != "db"
                and after.get("masked") != EXPECTED_FAKE_MASKED,
                f"http={resp_after.status_code} configured={after.get('configured')} "
                f"source={after.get('source')} version={after.get('version')}",
            )
        except Exception as exc:
            self.runner.record(
                scenario,
                "kịch bản quản trị chạy trọn",
                False,
                f"{type(exc).__name__}: {exc}",
            )
        finally:
            client.close()

    # -- Điều phối ---------------------------------------------------------------

    def run(self) -> int:
        runner = self.runner
        infra_ok = True
        try:
            if not (REPO_ROOT / ".env").is_file() and "DATABASE_URL" not in os.environ:
                runner.check(
                    "ha_tang",
                    ".env tồn tại ở gốc repo",
                    False,
                    "thiếu .env; sao chép .env.example thành .env và điền giá trị thật",
                )
                infra_ok = False
            if infra_ok:
                infra_ok = self.derive_dsns()
            if infra_ok:
                try:
                    self.dev_traces_before = self.dev_trace_count()
                    infra_ok = runner.check(
                        "ha_tang",
                        "đếm traces DB dev trước khi chạy",
                        True,
                        f"dev_traces_before={self.dev_traces_before}",
                    )
                except Exception as exc:
                    infra_ok = runner.check(
                        "ha_tang",
                        "đếm traces DB dev trước khi chạy",
                        False,
                        f"{type(exc).__name__}: {exc}",
                    )
            if infra_ok:
                infra_ok = self.recreate_scratch_db()
            if infra_ok:
                infra_ok = self.run_step_command(
                    "ha_tang",
                    "alembic upgrade head trên DB nháp",
                    ["uv", "run", "alembic", "upgrade", "head"],
                )
            if infra_ok:
                infra_ok = self.run_step_command(
                    "ha_tang",
                    "uv run load-corpus --force vào DB nháp",
                    ["uv", "run", "load-corpus", "--force"],
                )
            if infra_ok:
                self.check_embedding()
                infra_ok = self.start_backend()
            if infra_ok:
                self.scenario_guest()
                self.scenario_account()
                self.scenario_admin()
                self.paid_gate("chi_phi", "tổng lượt trả phí + cost_usd từ traces nháp")
            else:
                runner.record(
                    "ha_tang",
                    "bỏ qua 3 kịch bản do hạ tầng lỗi",
                    False,
                    "xem các bước hạ tầng phía trên",
                )
        except Exception as exc:
            runner.record(
                "ha_tang", "ngoại lệ không xử lý", False, f"{type(exc).__name__}: {exc}"
            )
        finally:
            # Chi phí đọc từ DB nháp phải lấy trước khi dừng backend/DROP DB.
            if self.scratch_url and infra_ok:
                with suppress(Exception):
                    self.refresh_cost()
            self.stop_backend()
            if self.dev_traces_before is not None and self.original_url:
                try:
                    self.dev_traces_after = self.dev_trace_count()
                    runner.check(
                        "ha_tang",
                        "DB dev không đổi (count traces trước/sau)",
                        self.dev_traces_after == self.dev_traces_before,
                        f"before={self.dev_traces_before} after={self.dev_traces_after}",
                    )
                except Exception as exc:
                    runner.check(
                        "ha_tang",
                        "DB dev không đổi (count traces trước/sau)",
                        False,
                        f"{type(exc).__name__}: {exc}",
                    )
            if self.scratch_url:
                self.drop_scratch_db()

        all_ok = all(step["status"] == "PASS" for step in runner.steps) and bool(
            runner.steps
        )
        verdict = "PASS" if all_ok else "FAIL"
        report = {
            "verdict": verdict,
            "started_at": datetime.now().isoformat(timespec="seconds"),
            "base_url": self.base_url,
            "scratch_db": SCRATCH_DB,
            "keep_db": bool(self.args.keep_db),
            "max_paid_turns": self.args.max_paid_turns,
            "paid_turns": self.paid_turns,
            "cost_usd": round(self.cost_usd, 6),
            "trace_rows": self.trace_rows,
            "dev_traces_before": self.dev_traces_before,
            "dev_traces_after": self.dev_traces_after,
            "steps": runner.steps,
        }
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        REPORT_PATH.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

        print("\n== Tóm tắt ==")
        scenarios = sorted({str(step["scenario"]) for step in runner.steps})
        for scenario in scenarios:
            rows = [step for step in runner.steps if step["scenario"] == scenario]
            passed = sum(1 for step in rows if step["status"] == "PASS")
            print(f"{scenario}: {passed}/{len(rows)} PASS")
        print(
            f"paid_turns={self.paid_turns}/{self.args.max_paid_turns} cost_usd={self.cost_usd:.6f} "
            f"traces={self.trace_rows} dev_traces={self.dev_traces_before}->{self.dev_traces_after}"
        )
        print(f"report={REPORT_PATH.relative_to(REPO_ROOT)} verdict={verdict}")
        return 0 if all_ok else 1


def _handle_signal(signum: int, _frame: object) -> None:
    """Chuyển SIGTERM/SIGINT thành ngoại lệ để khối ``finally`` dọn backend + DB nháp.

    Không có handler này, SIGTERM (vd CI timeout) thoát ngay và để sót uvicorn
    trên cổng E2E cùng DB nháp ``traffic_law_e2e_p6``.
    """
    if signum == signal.SIGINT:
        raise KeyboardInterrupt
    raise SystemExit(128 + signum)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="E2E thật P6 trên DB nháp traffic_law_e2e_p6 (không mock)"
    )
    parser.add_argument(
        "--max-paid-turns",
        type=int,
        default=3,
        help="trần số lượt gọi model trả phí (mặc định 3)",
    )
    parser.add_argument(
        "--keep-db", action="store_true", help="giữ DB nháp sau khi chạy để soi"
    )
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:18020",
        help="địa chỉ backend E2E (mặc định http://127.0.0.1:18020)",
    )
    args = parser.parse_args(argv)
    if not 500 < len(ACCOUNT_QUESTION_2_LONG) <= 2000:
        parser.error("ACCOUNT_QUESTION_2_LONG phải dài 501-2000 ký tự")
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)
    return E2E(args).run()


if __name__ == "__main__":
    raise SystemExit(main())
