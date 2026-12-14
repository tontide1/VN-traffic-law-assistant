#!/usr/bin/env python3
"""Kiểm chứng tải/SSE/degraded cho P9-02 trên stack Compose cô lập qua nginx.

Script chạy sau khi stack đã sẵn sàng (xem ``deploy/p9-stack-test.sh``). Toàn bộ lưu lượng đi
qua nginx thật; OpenRouter được thay bằng fixture ``deploy/fixtures/mock-openrouter.py`` trong
mạng Compose, PostgreSQL/pgvector và embedding-service là container thật. Fixture chỉ giả lập
provider và tiêm lỗi có kiểm soát qua tệp điều khiển; mọi frame SSE do API thật phát.

Kịch bản:
1. Tải đồng thời có giới hạn: N client × T lượt hội thoại, kiểm thứ tự frame, có `checking`,
   chốt trace và đặt giữ ngân sách.
2. Ngắt 3 kết nối SSE cùng lúc khi đang `generating` (đủ 3 slot principal), chờ chốt sổ, rồi
   gửi 3 lượt bình thường song song để chứng minh không rò lease/slot; kiểm trace
   `error`/`client_cancelled`, không `quota_exempt`, đặt giữ đã quyết toán.
3. Mất embedding: dừng container embedding-service, kiểm degraded `dense_khong_kha_dung` +
   fallback BM25, bật lại và kiểm lượt khôi phục không degraded.
4. Mất Jev khi xếp hạng: tiêm lỗi score, kiểm degraded `rerank_khong_kha_dung` + cổng vào Jev
   vẫn chạy, chờ circuit breaker (45s) khôi phục rồi kiểm lượt bình thường.
5. Phân biệt lỗi cổng vào: Jev gate lỗi còn fallback LLM chạy (analyzer.fallback_used=true,
   vẫn trả lời, rerank bị degraded do breaker dùng chung) và gate lỗi + LLM lỗi (SSE `error`
   `loi_phan_tich`, trace `error` + `quota_exempt`, không phải câu trả lời degraded).
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

EXPECTED_OK_EVENTS = ["analyzing", "retrieving", "evidence", "generating", "checking", "answer", "done"]
DEGRADED_EMBEDDING = "dense_khong_kha_dung"
DEGRADED_RERANK = "rerank_khong_kha_dung"


class Failure(RuntimeError):
    pass


def check(condition: bool, message: str) -> None:
    if not condition:
        raise Failure(message)


@dataclass
class TurnResult:
    client: int
    turn: int
    question: str
    http_status: int | None = None
    frames: list[dict[str, Any]] = field(default_factory=list)
    latency_ms: float | None = None
    first_frame_ms: float | None = None
    content_type: str | None = None
    error: str | None = None
    trace_id: int | None = None
    conversation_id: int | None = None
    trace: dict[str, Any] | None = None

    def events(self) -> list[str]:
        return [str(frame["event"]) for frame in self.frames]


class ApiClient:
    def __init__(self, base_url: str, token: str | None = None, timeout: float = 90.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.origin = self.base_url
        self.token = token
        self.timeout = timeout
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {"Origin": self.origin, "Content-Type": "application/json"}
        if self.token:
            headers["Cookie"] = f"tlc_session={self.token}"
        if extra:
            headers.update(extra)
        return headers

    def request_json(self, method: str, path: str, payload: dict[str, Any] | None = None) -> tuple[int, Any]:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            f"{self.base_url}{path}", data=data, headers=self._headers(), method=method
        )
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                body = response.read()
                return response.status, json.loads(body) if body else None
        except urllib.error.HTTPError as exc:
            body = exc.read()
            try:
                parsed = json.loads(body) if body else None
            except ValueError:
                parsed = body.decode("utf-8", errors="replace")
            return exc.code, parsed

    def register(self, email: str, password: str) -> str:
        request = urllib.request.Request(
            f"{self.base_url}/api/auth/register",
            data=json.dumps({"email": email, "password": password}).encode("utf-8"),
            headers={"Origin": self.origin, "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with self.opener.open(request, timeout=self.timeout) as response:
                set_cookie = response.headers.get("Set-Cookie") or ""
                response.read()
        except urllib.error.HTTPError as exc:
            raise Failure(f"đăng ký {email} thất bại HTTP {exc.code}: {exc.read()[:200]!r}") from exc
        check("tlc_session=" in set_cookie, "đăng ký không trả cookie tlc_session")
        return set_cookie.split("tlc_session=", 1)[1].split(";", 1)[0]

    def stream_chat(
        self,
        question: str,
        *,
        conversation_id: int | None = None,
        stop_after_event: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"question": question}
        if conversation_id is not None:
            payload["conversation_id"] = conversation_id
        request = urllib.request.Request(
            f"{self.base_url}/api/chat",
            data=json.dumps(payload).encode("utf-8"),
            headers=self._headers({"Accept": "text/event-stream"}),
            method="POST",
        )
        started = time.perf_counter()
        result: dict[str, Any] = {
            "http_status": None,
            "frames": [],
            "latency_ms": None,
            "first_frame_ms": None,
            "content_type": None,
            "stopped_early": False,
        }
        try:
            response = self.opener.open(request, timeout=self.timeout)
        except urllib.error.HTTPError as exc:
            result["http_status"] = exc.code
            result["body"] = exc.read().decode("utf-8", errors="replace")
            return result
        result["http_status"] = response.status
        result["content_type"] = response.headers.get("Content-Type")
        event_name: str | None = None
        data_lines: list[str] = []
        try:
            while True:
                raw = response.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if line == "":
                    if event_name is not None:
                        try:
                            data = json.loads("\n".join(data_lines)) if data_lines else {}
                        except ValueError:
                            data = {"_raw": "\n".join(data_lines)}
                        if result["first_frame_ms"] is None:
                            result["first_frame_ms"] = round((time.perf_counter() - started) * 1000, 1)
                        result["frames"].append({"event": event_name, "data": data})
                        if stop_after_event and event_name == stop_after_event:
                            result["stopped_early"] = True
                            result["latency_ms"] = round((time.perf_counter() - started) * 1000, 1)
                            break
                    event_name = None
                    data_lines = []
                elif line.startswith("event:"):
                    event_name = line.split(":", 1)[1].strip()
                elif line.startswith("data:"):
                    data_lines.append(line.split(":", 1)[1].strip())
        finally:
            try:
                response.close()
            except Exception:
                pass
        if result["latency_ms"] is None:
            result["latency_ms"] = round((time.perf_counter() - started) * 1000, 1)
        return result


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

    def trace_by_id(self, trace_id: int) -> dict[str, Any] | None:
        value = self.json_value(
            "SELECT json_build_object("
            "'status', t.status, 'intent', t.intent, 'degraded', t.degraded, "
            "'cost_usd', t.cost_usd, 'latency_ms', t.latency_ms, 'detail', t.detail, "
            "'reservation', (SELECT json_build_object('amount', r.amount_usd, 'actual', r.actual_usd, "
            "'settled', r.settled_at IS NOT NULL) FROM budget_reservations r WHERE r.trace_id = t.id)"
            f") FROM traces t WHERE t.id = {int(trace_id)}"
        )
        return value if isinstance(value, dict) else None

    def trace_id_for_question(self, question: str) -> int | None:
        safe = question.replace("'", "''")
        text = self.query(f"SELECT id FROM traces WHERE question = '{safe}' ORDER BY id DESC LIMIT 1")
        if not text:
            return None
        return int(text)

    def wait_trace(self, *, trace_id: int | None = None, question: str | None = None, timeout: float = 20.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        last: dict[str, Any] | None = None
        while time.monotonic() < deadline:
            resolved_id = trace_id
            if resolved_id is None and question is not None:
                resolved_id = self.trace_id_for_question(question)
            if resolved_id is not None:
                last = self.trace_by_id(resolved_id)
                if last is not None:
                    detail = last.get("detail") or {}
                    finalized = "reason" in detail or ("ms" in detail and "total" in detail.get("ms", {}))
                    reservation = last.get("reservation")
                    settled = reservation is None or bool(reservation.get("settled"))
                    if finalized and settled:
                        last["id"] = resolved_id
                        return last
            time.sleep(0.2)
        raise Failure(f"trace chưa chốt sổ sau {timeout}s: trace_id={trace_id} question={question} last={last}")

    def open_reservations(self) -> int:
        return int(self.query("SELECT count(*) FROM budget_reservations WHERE settled_at IS NULL OR actual_usd IS NULL"))

    def total_reserved_usd(self) -> float:
        return float(self.query("SELECT coalesce(sum(reserved_usd), 0) FROM budget_days"))


class Harness:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.db = DockerPsql(args.postgres_container, args.postgres_user, args.postgres_db)
        self.control_file = Path(args.control_dir) / "mode"
        self.run_id = uuid.uuid4().hex[:8]
        self.checks: list[str] = []
        self.failures: list[str] = []
        self.report: dict[str, Any] = {
            "run_id": self.run_id,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "base_url": args.base_url,
            "environment": {
                "docker_version": self._docker_version(),
                "proxy": "nginx container (deploy/nginx.conf), cổng host tới 127.0.0.1",
                "upstream_llm": "mock-openrouter (fixture, không gọi OpenRouter thật)",
                "database": "PostgreSQL/pgvector thật trong Compose",
                "embedding": "embedding-service ONNX CPU thật trong Compose",
                "corpus": "corpus_v2 mount read-only",
            },
            "checks": self.checks,
            "failures": self.failures,
        }

    @staticmethod
    def _docker_version() -> str:
        completed = subprocess.run(
            ["docker", "version", "--format", "{{.Server.Version}}"], capture_output=True, text=True, check=False
        )
        return completed.stdout.strip() or "unknown"

    def set_mode(self, mode: str) -> None:
        self.control_file.write_text(mode + "\n", encoding="utf-8")

    def note(self, name: str, **data: Any) -> None:
        self.report[name] = data
        self.checks.append(name)
        print(f"PASS  {name}: {json.dumps(data, ensure_ascii=False)}", flush=True)

    def fail(self, name: str, exc: BaseException) -> None:
        message = f"{name}: {exc}"
        self.failures.append(message)
        print(f"FAIL  {message}", file=sys.stderr, flush=True)

    # -- assertions -----------------------------------------------------------

    @staticmethod
    def assert_success_frames(
        result: TurnResult,
        *,
        degraded: bool = False,
        degraded_reason: str | None = None,
        label: str = "",
    ) -> dict[str, Any]:
        check(result.http_status == 200, f"{label}: HTTP {result.http_status} thay vì 200")
        check("text/event-stream" in str(result.content_type or ""), f"{label}: content-type không phải SSE")
        check(result.frames, f"{label}: không có frame SSE")
        events = [frame["event"] for frame in result.frames]
        check(events == EXPECTED_OK_EVENTS, f"{label}: thứ tự frame {events} khác {EXPECTED_OK_EVENTS}")
        by_event = {frame["event"]: frame["data"] for frame in result.frames}
        evidence = by_event["evidence"]
        answer = by_event["answer"]
        done = by_event["done"]
        check(bool(evidence.get("chunks")), f"{label}: evidence rỗng")
        check(bool(evidence.get("degraded")) is degraded, f"{label}: evidence.degraded={evidence.get('degraded')}")
        check(evidence.get("degraded_reason") == degraded_reason, f"{label}: degraded_reason={evidence.get('degraded_reason')}")
        check(answer.get("status") in {"answer", "answer_warning"}, f"{label}: answer.status={answer.get('status')}")
        check(bool(answer.get("degraded")) is degraded, f"{label}: answer.degraded={answer.get('degraded')}")
        check(isinstance(answer.get("loi"), list), f"{label}: answer.loi không phải list")
        check(answer.get("text", "").strip(), f"{label}: answer rỗng")
        check(done.get("status") == answer.get("status"), f"{label}: done.status khác answer.status")
        check(isinstance(done.get("trace_id"), int), f"{label}: thiếu trace_id trong done")
        return done

    def assert_trace(
        self,
        trace: dict[str, Any],
        *,
        status: str,
        degraded: bool,
        label: str,
        expected_reason: str | None = None,
        expected_reasons: list[str] | None = None,
        analyzer_fallback: bool | None = None,
        jev_present: bool | None = None,
        quota_exempt: bool | None = None,
    ) -> None:
        check(trace["status"] == status, f"{label}: trace.status={trace['status']} khác {status}")
        check(bool(trace["degraded"]) is degraded, f"{label}: trace.degraded={trace['degraded']}")
        detail = trace.get("detail") or {}
        check(isinstance(detail.get("ms", {}).get("total"), int), f"{label}: thiếu detail.ms.total")
        check("chi_phi" in detail, f"{label}: thiếu detail.chi_phi")
        if expected_reason is not None:
            check(detail.get("reason") == expected_reason, f"{label}: detail.reason={detail.get('reason')}")
        if expected_reasons is not None:
            check(detail.get("degraded_reasons") == expected_reasons, f"{label}: degraded_reasons={detail.get('degraded_reasons')}")
        reservation = trace.get("reservation")
        if reservation is not None:
            check(bool(reservation.get("settled")), f"{label}: đặt giữ chưa quyết toán")
            check(reservation.get("actual") is not None, f"{label}: thiếu actual_usd")
        if analyzer_fallback is not None:
            analyzer = detail.get("analyzer") or {}
            check(bool(analyzer.get("fallback_used")) is analyzer_fallback, f"{label}: analyzer.fallback_used lệch")
        if jev_present is not None:
            check(("jev" in detail) is jev_present, f"{label}: hiện diện detail.jev={('jev' in detail)} khác {jev_present}")
        if quota_exempt is not None:
            check(bool(detail.get("quota_exempt")) is quota_exempt, f"{label}: quota_exempt lệch")

    # -- scenarios ------------------------------------------------------------

    def run_load(self) -> list[dict[str, Any]]:
        args = self.args
        password = "p9-load-password-123"
        clients: list[dict[str, Any]] = []
        for index in range(args.clients):
            email = f"p9-{self.run_id}-c{index}@example.com"
            token = ApiClient(args.base_url).register(email, password)
            clients.append({"index": index, "email": email, "token": token})

        def run_client(client: dict[str, Any]) -> list[TurnResult]:
            results: list[TurnResult] = []
            api = ApiClient(args.base_url, token=client["token"])
            conversation_id: int | None = None
            for turn_index in range(args.turns):
                question = f"p9-{self.run_id}-load-{client['index']}-{turn_index}: uống rượu bia lái xe ô tô bị xử phạt thế nào?"
                raw = api.stream_chat(question, conversation_id=conversation_id)
                result = TurnResult(
                    client=client["index"],
                    turn=turn_index,
                    question=question,
                    http_status=raw["http_status"],
                    frames=raw["frames"],
                    latency_ms=raw["latency_ms"],
                    first_frame_ms=raw["first_frame_ms"],
                    content_type=raw["content_type"],
                )
                if raw["http_status"] == 200 and raw["frames"]:
                    done = raw["frames"][-1]
                    if done["event"] == "done" and isinstance(done["data"].get("trace_id"), int):
                        result.trace_id = done["data"]["trace_id"]
                    result.conversation_id = done["data"].get("conversation_id") if done["event"] == "done" else None
                    if result.conversation_id is not None:
                        conversation_id = int(result.conversation_id)
                results.append(result)
            return results

        started = time.perf_counter()
        all_results: list[TurnResult] = []
        with ThreadPoolExecutor(max_workers=args.clients) as pool:
            futures = [pool.submit(run_client, client) for client in clients]
            for future in futures:
                all_results.extend(future.result())
        elapsed = time.perf_counter() - started
        all_results.sort(key=lambda item: (item.client, item.turn))

        errors: list[dict[str, Any]] = []
        latencies: list[float] = []
        for result in all_results:
            try:
                done = self.assert_success_frames(result, degraded=False, degraded_reason=None, label=f"load c{result.client}t{result.turn}")
                check(result.trace_id == done["trace_id"], f"load c{result.client}t{result.turn}: trace_id lệch")
                trace = self.db.wait_trace(trace_id=result.trace_id)
                self.assert_trace(
                    trace,
                    status=done["status"],
                    degraded=False,
                    label=f"load c{result.client}t{result.turn}",
                    expected_reasons=[],
                    analyzer_fallback=False,
                    jev_present=True,
                )
                result.trace = trace
                latencies.append(float(result.latency_ms or 0))
            except Failure as exc:
                errors.append({"client": result.client, "turn": result.turn, "error": str(exc)})

        latencies_sorted = sorted(latencies)
        p95 = latencies_sorted[max(0, math.ceil(0.95 * len(latencies_sorted)) - 1)] if latencies_sorted else None
        # p95 theo phương pháp nearest-rank; ghi rõ trong report.
        summary = {
            "clients": args.clients,
            "turns_per_client": args.turns,
            "total_turns": args.clients * args.turns,
            "concurrency": args.clients,
            "elapsed_seconds": round(elapsed, 2),
            "success_count": len(all_results) - len(errors),
            "failure_count": len(errors),
            "success_rate": round((len(all_results) - len(errors)) / len(all_results), 4) if all_results else 0,
            "errors": errors,
            "latency_ms": {
                "min": round(min(latencies), 1) if latencies else None,
                "median": round(statistics.median(latencies), 1) if latencies else None,
                "p95_nearest_rank": round(p95, 1) if p95 is not None else None,
                "max": round(max(latencies), 1) if latencies else None,
            },
            "events_checked": "chuỗi analyzing>retrieving>evidence>generating>checking>answer>done; checking luôn có",
        }
        self.report["load"] = summary
        self.checks.append("load")
        print(f"PASS  load: {json.dumps(summary, ensure_ascii=False)}", flush=True)
        if errors:
            self.failures.append(f"load có {len(errors)} lượt lỗi")
        return [client for client in clients]

    def run_cancel(self, client: dict[str, Any]) -> None:
        token = client["token"]

        def cancel_one(index: int) -> str:
            api = ApiClient(self.args.base_url, token=token)
            question = f"p9-{self.run_id}-cancel-{index}: quy định tốc độ xe máy trong khu dân cư?"
            raw = api.stream_chat(question, stop_after_event="generating")
            check(raw["http_status"] == 200, f"cancel {index}: HTTP {raw['http_status']}")
            check(raw["stopped_early"], f"cancel {index}: không nhận được frame generating trước khi đóng")
            return question

        questions: list[str] = []
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(cancel_one, index) for index in range(3)]
            for future in futures:
                questions.append(future.result())

        cancelled_traces: list[dict[str, Any]] = []
        for index, question in enumerate(questions):
            trace = self.db.wait_trace(question=question, timeout=20.0)
            check(trace["status"] == "error", f"cancel {index}: trace.status={trace['status']}")
            detail = trace.get("detail") or {}
            check(detail.get("reason") == "client_cancelled", f"cancel {index}: reason={detail.get('reason')}")
            check("quota_exempt" not in detail or detail.get("quota_exempt") is False, f"cancel {index}: quota_exempt bị đặt")
            reservation = trace.get("reservation")
            check(reservation is not None and reservation.get("settled") is True, f"cancel {index}: reservation chưa settle")
            check(float(reservation.get("actual")) == 0.005, f"cancel {index}: actual_usd={reservation.get('actual')} khác 0.005")
            cancelled_traces.append(trace)

        # Ngay sau huỷ: 3 lượt bình thường song song cùng principal phải vào được hết (không rò slot).
        def normal_one(index: int) -> TurnResult:
            api = ApiClient(self.args.base_url, token=token)
            question = f"p9-{self.run_id}-after-cancel-{index}: quy định đội mũ bảo hiểm khi đi xe máy?"
            raw = api.stream_chat(question)
            result = TurnResult(
                client=-1,
                turn=index,
                question=question,
                http_status=raw["http_status"],
                frames=raw["frames"],
                latency_ms=raw["latency_ms"],
                content_type=raw["content_type"],
            )
            done = self.assert_success_frames(result, degraded=False, degraded_reason=None, label=f"after-cancel {index}")
            result.trace_id = int(done["trace_id"])
            result.trace = self.db.wait_trace(trace_id=result.trace_id)
            self.assert_trace(
                result.trace,
                status=done["status"],
                degraded=False,
                label=f"after-cancel {index}",
                expected_reasons=[],
                analyzer_fallback=False,
                jev_present=True,
            )
            return result

        followups: list[TurnResult] = []
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(normal_one, index) for index in range(3)]
            for future in futures:
                followups.append(future.result())

        check(self.db.open_reservations() == 0, "còn đặt giữ chưa quyết toán sau huỷ")
        check(self.db.total_reserved_usd() == 0.0, "budget_days.reserved_usd còn khác 0 sau huỷ")
        self.note(
            "cancel_and_recovery",
            cancelled=len(cancelled_traces),
            cancel_trace_ids=[trace["id"] for trace in cancelled_traces],
            cancel_reason="client_cancelled",
            quota_exempt=False,
            reservation_settled_actual_usd=0.005,
            followup_turns=len(followups),
            followup_successes=len([item for item in followups if item.http_status == 200]),
            open_reservations=self.db.open_reservations(),
            reserved_usd=self.db.total_reserved_usd(),
        )

    def _wait_embedding_healthy(self, timeout: float = 240.0) -> None:
        deadline = time.monotonic() + timeout
        last = ""
        while time.monotonic() < deadline:
            completed = subprocess.run(
                ["docker", "inspect", "--format", "{{.State.Running}} {{if .State.Health}}{{.State.Health.Status}}{{end}}", self.args.embedding_container],
                capture_output=True, text=True, check=False,
            )
            last = completed.stdout.strip()
            if completed.returncode == 0 and last.startswith("true healthy"):
                return
            time.sleep(2.0)
        raise Failure(f"embedding-service chưa healthy sau {timeout}s (trạng thái: {last!r})")

    def run_degraded(self, client: dict[str, Any]) -> None:
        token = client["token"]

        # --- Mất embedding ---
        subprocess.run(["docker", "stop", self.args.embedding_container], capture_output=True, text=True, check=True)
        try:
            api = ApiClient(self.args.base_url, token=token, timeout=60.0)
            question = f"p9-{self.run_id}-embed-loss: mức phạt vượt đèn đỏ xe máy?"
            raw = api.stream_chat(question)
            result = TurnResult(
                client=-1,
                turn=0,
                question=question,
                http_status=raw["http_status"],
                frames=raw["frames"],
                latency_ms=raw["latency_ms"],
                content_type=raw["content_type"],
            )
            done = self.assert_success_frames(result, degraded=True, degraded_reason=DEGRADED_EMBEDDING, label="embedding-loss")
            trace = self.db.wait_trace(trace_id=int(done["trace_id"]))
            self.assert_trace(
                trace,
                status=done["status"],
                degraded=True,
                label="embedding-loss",
                expected_reasons=[DEGRADED_EMBEDDING],
                analyzer_fallback=False,
                jev_present=True,
            )
            embedding_loss = {
                "http_status": raw["http_status"],
                "events": [frame["event"] for frame in raw["frames"]],
                "evidence_degraded": True,
                "evidence_degraded_reason": DEGRADED_EMBEDDING,
                "status": done["status"],
                "trace_degraded": trace["degraded"],
                "degraded_reasons": trace["detail"]["degraded_reasons"],
                "fallback": "BM25 (bỏ dense, vẫn xếp hạng Jev)",
            }
        finally:
            subprocess.run(["docker", "start", self.args.embedding_container], capture_output=True, text=True, check=True)
        self._wait_embedding_healthy()

        api = ApiClient(self.args.base_url, token=token, timeout=60.0)
        recovery_question = f"p9-{self.run_id}-embed-recovery: mức phạt vượt đèn đỏ xe máy?"
        raw = api.stream_chat(recovery_question)
        result = TurnResult(
            client=-1,
            turn=1,
            question=recovery_question,
            http_status=raw["http_status"],
            frames=raw["frames"],
            latency_ms=raw["latency_ms"],
            content_type=raw["content_type"],
        )
        done = self.assert_success_frames(result, degraded=False, degraded_reason=None, label="embedding-recovery")
        trace = self.db.wait_trace(trace_id=int(done["trace_id"]))
        self.assert_trace(
            trace,
            status=done["status"],
            degraded=False,
            label="embedding-recovery",
            expected_reasons=[],
            analyzer_fallback=False,
            jev_present=True,
        )
        self.note(
            "embedding_loss_and_recovery",
            loss=embedding_loss,
            recovery={"degraded": False, "degraded_reasons": trace["detail"]["degraded_reasons"], "status": done["status"]},
            embedding_restarted=True,
        )

        # --- Mất Jev khi xếp hạng ---
        self.set_mode("fail_rerank")
        try:
            question = f"p9-{self.run_id}-rerank-loss: mức phạt không đội mũ bảo hiểm?"
            api = ApiClient(self.args.base_url, token=token, timeout=60.0)
            raw = api.stream_chat(question)
            result = TurnResult(
                client=-1,
                turn=2,
                question=question,
                http_status=raw["http_status"],
                frames=raw["frames"],
                latency_ms=raw["latency_ms"],
                content_type=raw["content_type"],
            )
            done = self.assert_success_frames(result, degraded=True, degraded_reason=DEGRADED_RERANK, label="rerank-loss")
            trace = self.db.wait_trace(trace_id=int(done["trace_id"]))
            self.assert_trace(
                trace,
                status=done["status"],
                degraded=True,
                label="rerank-loss",
                expected_reasons=[DEGRADED_RERANK],
                analyzer_fallback=False,
                jev_present=False,
            )
            rerank_loss = {
                "http_status": raw["http_status"],
                "events": [frame["event"] for frame in raw["frames"]],
                "status": done["status"],
                "trace_degraded": trace["degraded"],
                "degraded_reasons": trace["detail"]["degraded_reasons"],
                "analyzer_fallback_used": trace["detail"]["analyzer"]["fallback_used"],
                "jev_present": "jev" in trace["detail"],
                "fallback": "xếp hạng RRF (giữ thứ tự ứng viên gốc, không xếp lại bằng Jev)",
            }
        finally:
            self.set_mode("normal")
        # Circuit breaker dùng chung cho Gate/Rerank có thời gian 45s (pipeline.toml).
        wait_seconds = 47.0
        time.sleep(wait_seconds)
        recovery_question = f"p9-{self.run_id}-rerank-recovery: mức phạt không đội mũ bảo hiểm?"
        api = ApiClient(self.args.base_url, token=token, timeout=60.0)
        raw = api.stream_chat(recovery_question)
        result = TurnResult(
            client=-1,
            turn=3,
            question=recovery_question,
            http_status=raw["http_status"],
            frames=raw["frames"],
            latency_ms=raw["latency_ms"],
            content_type=raw["content_type"],
        )
        done = self.assert_success_frames(result, degraded=False, degraded_reason=None, label="rerank-recovery")
        trace = self.db.wait_trace(trace_id=int(done["trace_id"]))
        self.assert_trace(
            trace,
            status=done["status"],
            degraded=False,
            label="rerank-recovery",
            expected_reasons=[],
            analyzer_fallback=False,
            jev_present=True,
        )
        self.note(
            "rerank_loss_and_recovery",
            loss=rerank_loss,
            recovery_wait_seconds=wait_seconds,
            recovery={"degraded": False, "degraded_reasons": trace["detail"]["degraded_reasons"], "status": done["status"], "jev_present": True},
        )

        # --- Phân biệt lỗi cổng vào ---
        self.set_mode("fail_gate")
        try:
            api = ApiClient(self.args.base_url, token=token, timeout=60.0)
            question = f"p9-{self.run_id}-gate-fallback: quy định giấy phép lái xe hạng B1?"
            raw = api.stream_chat(question)
            result = TurnResult(
                client=-1,
                turn=4,
                question=question,
                http_status=raw["http_status"],
                frames=raw["frames"],
                latency_ms=raw["latency_ms"],
                content_type=raw["content_type"],
            )
            done = self.assert_success_frames(result, degraded=True, degraded_reason=DEGRADED_RERANK, label="gate-fallback")
            trace = self.db.wait_trace(trace_id=int(done["trace_id"]))
            self.assert_trace(
                trace,
                status=done["status"],
                degraded=True,
                label="gate-fallback",
                expected_reasons=[DEGRADED_RERANK],
                analyzer_fallback=True,
                jev_present=False,
            )
            gate_fallback = {
                "http_status": raw["http_status"],
                "status": done["status"],
                "analyzer_fallback_used": True,
                "intent": trace["intent"],
                "degraded_reasons": trace["detail"]["degraded_reasons"],
                "note": "Jev gate lỗi -> fallback LLM thành công nhưng breaker dùng chung mở nên rerank degraded; phân biệt với rerank-only nhờ analyzer.fallback_used=true",
            }
        finally:
            self.set_mode("normal")

        # Cần chờ breaker mở lại? fail_gate vừa trip breaker; chuyển sang fail_all để gate fallback fail.
        self.set_mode("fail_all")
        try:
            api = ApiClient(self.args.base_url, token=token, timeout=60.0)
            question = f"p9-{self.run_id}-gate-error: quy định giấy phép lái xe hạng B1?"
            raw = api.stream_chat(question)
            events = [frame["event"] for frame in raw["frames"]]
            check(raw["http_status"] == 200, f"gate-error: HTTP {raw['http_status']}")
            check(events == ["analyzing", "error", "done"], f"gate-error: events={events}")
            error_frame = raw["frames"][1]["data"]
            done_frame = raw["frames"][2]["data"]
            check(error_frame.get("reason") == "loi_phan_tich", f"gate-error: reason={error_frame.get('reason')}")
            check(done_frame.get("status") == "error", f"gate-error: done.status={done_frame.get('status')}")
            trace = self.db.wait_trace(trace_id=int(done_frame["trace_id"]))
            self.assert_trace(
                trace,
                status="error",
                degraded=False,
                label="gate-error",
                expected_reason="loi_phan_tich",
                expected_reasons=[],
                quota_exempt=True,
            )
            gate_error = {
                "http_status": raw["http_status"],
                "events": events,
                "error_reason": error_frame.get("reason"),
                "done_status": done_frame.get("status"),
                "trace_status": trace["status"],
                "trace_reason": trace["detail"]["reason"],
                "quota_exempt": trace["detail"].get("quota_exempt"),
                "note": "gate + fallback LLM lỗi -> SSE error/done error, không phải câu trả lời degraded",
            }
        finally:
            self.set_mode("normal")

        # Khôi phục sau lỗi cổng vào/Jev: chờ breaker hết hạn rồi kiểm lượt bình thường.
        time.sleep(wait_seconds)
        api = ApiClient(self.args.base_url, token=token, timeout=60.0)
        recovery_question = f"p9-{self.run_id}-gate-recovery: quy định giấy phép lái xe hạng B1?"
        raw = api.stream_chat(recovery_question)
        result = TurnResult(
            client=-1,
            turn=5,
            question=recovery_question,
            http_status=raw["http_status"],
            frames=raw["frames"],
            latency_ms=raw["latency_ms"],
            content_type=raw["content_type"],
        )
        done = self.assert_success_frames(result, degraded=False, degraded_reason=None, label="gate-recovery")
        trace = self.db.wait_trace(trace_id=int(done["trace_id"]))
        self.assert_trace(
            trace,
            status=done["status"],
            degraded=False,
            label="gate-recovery",
            expected_reasons=[],
            analyzer_fallback=False,
            jev_present=True,
        )
        self.note(
            "gate_failure_distinction",
            fallback_success=gate_fallback,
            gate_error=gate_error,
            recovery_wait_seconds=wait_seconds,
            recovery={"degraded": False, "status": done["status"], "jev_present": True, "analyzer_fallback_used": False},
        )

    def finish(self) -> int:
        self.set_mode("normal")
        try:
            check(self.db.open_reservations() == 0, "còn đặt giữ chưa quyết toán cuối kịch bản")
            check(self.db.total_reserved_usd() == 0.0, "budget_days.reserved_usd khác 0 cuối kịch bản")
            self.checks.append("budget_clean")
        except Failure as exc:
            self.failures.append(str(exc))
        self.report["finished_at"] = datetime.now(timezone.utc).isoformat()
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
        print("Tất cả kiểm tra P9-02 PASS", flush=True)
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--control-dir", required=True)
    parser.add_argument("--postgres-container", required=True)
    parser.add_argument("--postgres-user", default="traffic_law")
    parser.add_argument("--postgres-db", default="traffic_law")
    parser.add_argument("--embedding-container", required=True)
    parser.add_argument("--clients", type=int, default=8)
    parser.add_argument("--turns", type=int, default=3)
    parser.add_argument("--report", required=True)
    args = parser.parse_args(argv)
    if args.clients > 9:
        parser.error("clients > 9 vượt hạn mức đăng ký theo IP (10/giờ) của stack thử nghiệm")
    harness = Harness(args)
    harness.set_mode("normal")
    try:
        clients = harness.run_load()
        harness.run_cancel(clients[0])
        harness.run_degraded(clients[1])
    except BaseException as exc:
        harness.fail("unexpected", exc)
        try:
            harness.set_mode("normal")
            subprocess.run(["docker", "start", args.embedding_container], capture_output=True, text=True, check=False)
        except Exception:
            pass
    return harness.finish()


if __name__ == "__main__":
    raise SystemExit(main())
