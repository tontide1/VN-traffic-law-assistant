"""Tích hợp P4 cho `POST /api/chat`: phiên, hội thoại, hạn mức, ngân sách, huỷ stream (T05).

Mọi kịch bản kiểm ở ranh giới thật HTTP/ASGI + PostgreSQL với provider là Fake (ADR-0009).
Test chỉ chạm hợp đồng quan sát được: mã HTTP, khung SSE, dòng trong `traces`/`turns`/
`budget_*`; không gọi thẳng `TurnLease`/`stream_turn` nội bộ để còn đúng sau khi lane graph
và api tái cấu trúc.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable, Sequence
from datetime import date
from typing import Any

import httpx
import psycopg
import pytest
from argon2 import PasswordHasher as Argon2PasswordHasher
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
from starlette.types import Message as ASGIMessage
from starlette.types import Scope

from tests.fakes import FakeDecisionClient, FakeEmbeddingClient, FakeLLMClient
from tests.support import DOC_WITH_TITLE, DOC_WITHOUT_TITLE
from traffic_law_chatbot.api import create_app
from traffic_law_chatbot.config import Settings
from traffic_law_chatbot.db.budget import DuplicateBudgetReservation
from traffic_law_chatbot.db.traces import TraceRepository
from traffic_law_chatbot.db.vector import VectorHit
from traffic_law_chatbot.pipeline.legal_address import build_alias_map
from traffic_law_chatbot.providers.ports import DecisionClient, GateResult, LLMClient, LLMResult, Message, Usage
from traffic_law_chatbot.retrieval.ports import LookupHit
from traffic_law_chatbot.security.passwords import PasswordHasher

ORIGIN = "http://localhost:5173"
EMAIL_A = "a@example.com"
EMAIL_B = "b@example.com"
PASSWORD = "matkhau123"

LEGAL_Q = "Mức phạt nồng độ cồn với xe máy là bao nhiêu?"
FOLLOW_UP_Q = "Vậy mức phạt nồng độ cồn với ô tô thì sao?"
CLIENT_HISTORY_Q = "câu hỏi khách gửi kèm"
CLIENT_HISTORY_A = "câu trả lời khách gửi kèm"
CHUNK_ID = f"{DOC_WITH_TITLE}:Điều6.Khoản5.Điểmi"
ANSWER = "Kết luận: Có quy định về nồng độ cồn [1].\nChi tiết:\n- Nội dung [1]."
ALIASES = build_alias_map([(DOC_WITH_TITLE, DOC_WITH_TITLE), (DOC_WITHOUT_TITLE, DOC_WITHOUT_TITLE)])

QUOTA_REFUSED = {"detail": "vuot_han_muc", "code": "vuot_han_muc"}
BUSY_REFUSED = {"detail": "he_thong_ban", "code": "he_thong_ban"}
DATABASE_DOWN = {"detail": "database_khong_kha_dung"}

# ---------------------------------------------------------------------------
# Provider Fake và app
# ---------------------------------------------------------------------------


class _StaticSearch:
    """BM25 giả: trả đúng đoạn đã gieo trong `conftest.seeded_database`."""

    async def search(self, query: str, *, limit: int = 20) -> Sequence[LookupHit]:
        return []

    async def rank_chunks(self, query: str, *, limit: int) -> Sequence[tuple[str, float]]:
        return [(CHUNK_ID, 5.0)]


class _StaticVectors:
    async def search(self, vectors: Sequence[Sequence[float]], *, limit: int) -> Sequence[VectorHit]:
        return [VectorHit(query_index=0, chunk_id=CHUNK_ID, score=0.9)]


class _CountingDecision(FakeDecisionClient):
    """Gate đếm số lần gọi model để chứng minh lượt bị chặn không gọi provider."""

    def __init__(self) -> None:
        super().__init__()
        self.gate_calls = 0

    async def classify_gate(self, question: str) -> GateResult:
        self.gate_calls += 1
        return await super().classify_gate(question)


class _HoldingLLM:
    """Generator bị giữ tới khi test mở cổng, dựng cảnh stream đang chạy dở."""

    def __init__(self, *, expected: int = 1, text: str = ANSWER) -> None:
        self._expected = expected
        self._text = text
        self.calls = 0
        self.cancelled = False
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def complete(
        self,
        messages: Sequence[Message],
        *,
        model: str | None = None,
        reasoning_effort: str = "none",
        max_tokens: int = 1400,
        response_schema: dict[str, object] | None = None,
        timeout_seconds: float | None = None,
    ) -> LLMResult:
        self.calls += 1
        if self.calls >= self._expected:
            self.entered.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        return LLMResult(
            text=self._text,
            usage=Usage(prompt_tokens=1, completion_tokens=1),
            cost_usd=0.0,
            latency_ms=0,
            finish_reason="stop",
        )


def make_app(
    database_url: str,
    *,
    llm: LLMClient | None = None,
    decision: DecisionClient | None = None,
    **settings_overrides: int | float,
) -> FastAPI:
    """App thật trên PostgreSQL thật; chỉ provider và tham số hành vi được thay."""
    return create_app(
        settings=Settings(database_url=database_url, **settings_overrides),
        document_search=_StaticSearch(),
        vector_store=_StaticVectors(),
        decision_client=decision or FakeDecisionClient(),
        llm_client=llm or FakeLLMClient(responses=[ANSWER]),
        embedding_client=FakeEmbeddingClient(),
        alias_map=ALIASES,
        password_hasher=PasswordHasher(Argon2PasswordHasher(time_cost=1, memory_cost=8192, parallelism=1)),
    )


def _client(app: FastAPI) -> TestClient:
    """TestClient gửi Origin như trình duyệt thật (dependency CSRF của `/api/chat`)."""
    return TestClient(app, client=("127.0.0.1", 50000), headers={"Origin": ORIGIN})


def _register(client: TestClient, email: str = EMAIL_A) -> str:
    client.cookies.clear()
    response = client.post("/api/auth/register", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return response.cookies["tlc_session"]


def _act_as(client: TestClient, token: str) -> None:
    client.cookies.clear()
    client.cookies.set("tlc_session", token)


def parse_sse(text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in text.split("\n\n"):
        if not block.strip():
            continue
        event = ""
        data = ""
        for line in block.splitlines():
            if line.startswith("event: "):
                event = line[len("event: ") :]
            elif line.startswith("data: "):
                data = line[len("data: ") :]
        events.append((event, json.loads(data)))
    return events


def data_of(events: Sequence[tuple[str, dict[str, Any]]], name: str) -> list[dict[str, Any]]:
    return [data for event, data in events if event == name]


def _events(response: httpx.Response) -> list[tuple[str, dict[str, Any]]]:
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    return parse_sse(response.text)


# ---------------------------------------------------------------------------
# Truy vấn PostgreSQL + chờ finalizer nền
# ---------------------------------------------------------------------------


def _wait[T](
    fetch: Callable[[], T],
    ready: Callable[[T], bool] = lambda value: value is not None,
    *,
    label: str,
    timeout: float = 5.0,
) -> T:
    deadline = time.monotonic() + timeout
    value = fetch()
    while not ready(value):
        if time.monotonic() > deadline:
            raise AssertionError(f"hết thời gian chờ {label}: {value!r}")
        time.sleep(0.02)
        value = fetch()
    return value


def _scalar(database_url: str, sql: str, params: tuple[Any, ...] = ()) -> Any:
    with psycopg.connect(database_url) as conn:
        row = conn.execute(sql, params).fetchone()
    assert row is not None
    return row[0]


def _trace_row(database_url: str, trace_id: int) -> dict[str, Any] | None:
    with psycopg.connect(database_url, row_factory=dict_row) as conn:
        return conn.execute(
            """
            SELECT id, account_id, conversation_id, client_ip_hash, status, intent, cost_usd, detail
            FROM traces
            WHERE id = %s
            """,
            (trace_id,),
        ).fetchone()


def _wait_trace(database_url: str, trace_id: int, *, status: str | None = None) -> dict[str, Any]:
    def ready(row: dict[str, Any] | None) -> bool:
        if row is None:
            return False
        return row["status"] == status if status is not None else bool(row["detail"])

    return _wait(lambda: _trace_row(database_url, trace_id), ready, label=f"trace {trace_id}")


def _wait_trace_reason(database_url: str, trace_id: int, reason: str) -> dict[str, Any]:
    return _wait(
        lambda: _trace_row(database_url, trace_id),
        lambda row: row is not None and row["detail"].get("reason") == reason,
        label=f"trace {trace_id} kết thúc với reason={reason}",
    )


def _turn_row(database_url: str, trace_id: int) -> dict[str, Any] | None:
    with psycopg.connect(database_url, row_factory=dict_row) as conn:
        return conn.execute(
            "SELECT conversation_id, question, payload, answer_text FROM turns WHERE trace_id = %s",
            (trace_id,),
        ).fetchone()


def _wait_turn(database_url: str, trace_id: int) -> dict[str, Any]:
    """`turns` được ghi sau `finalize_trace`, nên có dòng này là finalizer đã xong."""
    return _wait(lambda: _turn_row(database_url, trace_id), label=f"turn của trace {trace_id}")


def _reservation(database_url: str, trace_id: int) -> dict[str, Any] | None:
    with psycopg.connect(database_url, row_factory=dict_row) as conn:
        return conn.execute(
            "SELECT day, amount_usd, actual_usd FROM budget_reservations WHERE trace_id = %s",
            (trace_id,),
        ).fetchone()


def _wait_settled(database_url: str, trace_id: int) -> dict[str, Any]:
    return _wait(
        lambda: _reservation(database_url, trace_id),
        lambda row: row is not None and row["actual_usd"] is not None,
        label=f"quyết toán trace {trace_id}",
    )


def _budget_state(database_url: str) -> tuple[float, float, int]:
    with psycopg.connect(database_url) as conn:
        spent, reserved = conn.execute(
            "SELECT coalesce(sum(spent_usd), 0), coalesce(sum(reserved_usd), 0) FROM budget_days"
        ).fetchone()
        reservations = conn.execute("SELECT count(*) FROM budget_reservations").fetchone()[0]
    return float(spent), float(reserved), int(reservations)


# ---------------------------------------------------------------------------
# Kênh ASGI thật cho ngắt kết nối / lỗi gửi header
# ---------------------------------------------------------------------------


def _chat_scope(body: bytes, *, cookie: str | None = None) -> Scope:
    headers = [
        (b"host", b"testserver"),
        (b"origin", ORIGIN.encode()),
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode()),
    ]
    if cookie is not None:
        headers.append((b"cookie", f"tlc_session={cookie}".encode()))
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/chat",
        "raw_path": b"/api/chat",
        "query_string": b"",
        "root_path": "",
        "headers": headers,
        "client": ("127.0.0.1", 50000),
        "server": ("testserver", 80),
    }


class _Receiver:
    """`receive` ASGI: trả body một lần, sau đó treo tới khi test bật cờ ngắt kết nối."""

    def __init__(self, body: bytes) -> None:
        self._body = body
        self._served = False
        self.disconnect = asyncio.Event()

    async def __call__(self) -> ASGIMessage:
        if not self._served:
            self._served = True
            return {"type": "http.request", "body": self._body, "more_body": False}
        await self.disconnect.wait()
        return {"type": "http.disconnect"}


class _Recorder:
    """`send` ASGI: gom các khối body SSE đã thực sự gửi cho client."""

    def __init__(self) -> None:
        self.chunks: list[str] = []
        self.started = False

    async def __call__(self, message: ASGIMessage) -> None:
        if message["type"] == "http.response.start":
            self.started = True
        elif message["type"] == "http.response.body" and message.get("body"):
            self.chunks.append(message["body"].decode())

    @property
    def text(self) -> str:
        return "".join(self.chunks)


def _chat_body(question: str = LEGAL_Q) -> bytes:
    return json.dumps({"question": question, "history": []}).encode()


# ---------------------------------------------------------------------------
# Auth, hội thoại, replay
# ---------------------------------------------------------------------------


def test_first_turn_creates_conversation_and_persists_replay(seeded_database: str) -> None:
    app = make_app(seeded_database)
    with _client(app) as client:
        _register(client)
        events = _events(client.post("/api/chat", json={"question": LEGAL_Q, "history": []}))
        done = data_of(events, "done")[0]
        assert done["status"] == "answer", events
        conversation_id = done.get("conversation_id")
        assert isinstance(conversation_id, int), done

        turn = _wait_turn(seeded_database, done["trace_id"])
        listing = client.get("/api/conversations")
        replay = client.get(f"/api/conversations/{conversation_id}")

    assert listing.status_code == 200
    assert [row["id"] for row in listing.json()] == [conversation_id]
    assert replay.status_code == 200
    turns = replay.json()
    assert [item["question"] for item in turns] == [LEGAL_Q]
    # Replay tất định: đúng chuỗi frame đã phát, gồm cả `done`.
    assert turns[0]["payload"]["events"] == [[name, data] for name, data in events]
    assert turn["payload"]["events"] == [[name, data] for name, data in events]
    assert turn["answer_text"] == data_of(events, "answer")[0]["text"]

    trace = _wait_trace(seeded_database, done["trace_id"])
    assert trace["status"] == "answer"
    assert trace["intent"] == "phap_luat"
    assert trace["account_id"] is not None
    assert trace["conversation_id"] == conversation_id
    assert isinstance(trace["client_ip_hash"], str) and trace["client_ip_hash"].startswith("v1:")


def test_second_turn_reuses_conversation_and_history_comes_from_database(seeded_database: str) -> None:
    llm = FakeLLMClient(responses=[ANSWER])
    app = make_app(seeded_database, llm=llm)
    with _client(app) as client:
        _register(client)
        first = _events(client.post("/api/chat", json={"question": LEGAL_Q, "history": []}))
        conversation_id = data_of(first, "done")[0]["conversation_id"]
        _wait_turn(seeded_database, data_of(first, "done")[0]["trace_id"])

        llm.calls.clear()
        second = _events(
            client.post(
                "/api/chat",
                json={
                    "question": FOLLOW_UP_Q,
                    "history": [[CLIENT_HISTORY_Q, CLIENT_HISTORY_A]],
                    "conversation_id": conversation_id,
                },
            )
        )
        done = data_of(second, "done")[0]
        assert done["conversation_id"] == conversation_id, second
        _wait_turn(seeded_database, done["trace_id"])
        prompt = "\n".join(message.content for message in llm.calls[0])

    # Lịch sử lấy từ `turns` của hội thoại; `history` client bị bỏ qua hoàn toàn.
    assert LEGAL_Q in prompt
    assert ANSWER in prompt
    assert CLIENT_HISTORY_Q not in prompt
    assert CLIENT_HISTORY_A not in prompt
    assert _scalar(seeded_database, "SELECT count(*) FROM conversations") == 1
    assert _scalar(seeded_database, "SELECT count(*) FROM turns") == 2


def test_conversation_of_another_account_is_never_reused(seeded_database: str) -> None:
    app = make_app(seeded_database)
    with _client(app) as client:
        token_a = _register(client, EMAIL_A)
        first = _events(client.post("/api/chat", json={"question": LEGAL_Q, "history": []}))
        conversation_a = data_of(first, "done")[0]["conversation_id"]
        _wait_turn(seeded_database, data_of(first, "done")[0]["trace_id"])

        _register(client, EMAIL_B)
        second = _events(
            client.post(
                "/api/chat",
                json={"question": FOLLOW_UP_Q, "history": [], "conversation_id": conversation_a},
            )
        )
        done = data_of(second, "done")[0]
        conversation_b = done.get("conversation_id")
        assert isinstance(conversation_b, int), second
        assert conversation_b != conversation_a
        assert client.get(f"/api/conversations/{conversation_a}").status_code == 404

        _wait_turn(seeded_database, done["trace_id"])
        own = client.get(f"/api/conversations/{conversation_b}").json()
        _act_as(client, token_a)
        original = client.get(f"/api/conversations/{conversation_a}").json()

    assert [item["question"] for item in own] == [FOLLOW_UP_Q]
    assert [item["question"] for item in original] == [LEGAL_Q]
    assert _scalar(seeded_database, "SELECT count(*) FROM conversations") == 2


def test_guest_ignores_client_conversation_and_keeps_client_history(seeded_database: str) -> None:
    llm = FakeLLMClient(responses=[ANSWER])
    app = make_app(seeded_database, llm=llm)
    with _client(app) as client:
        _register(client)
        owner = _events(client.post("/api/chat", json={"question": LEGAL_Q, "history": []}))
        conversation_owner = data_of(owner, "done")[0]["conversation_id"]
        _wait_turn(seeded_database, data_of(owner, "done")[0]["trace_id"])

        client.cookies.clear()
        llm.calls.clear()
        guest = _events(
            client.post(
                "/api/chat",
                json={
                    "question": FOLLOW_UP_Q,
                    "history": [[CLIENT_HISTORY_Q, CLIENT_HISTORY_A]],
                    "conversation_id": conversation_owner,
                },
            )
        )
        guest_done = data_of(guest, "done")[0]
        guest_prompt = "\n".join(message.content for message in llm.calls[0])

        # Cookie rác: coi như khách, không 401, và xoá cookie trên response.
        client.cookies.set("tlc_session", "khong-hop-le")
        stale = client.post("/api/chat", json={"question": FOLLOW_UP_Q, "history": []})
        stale_events = _events(stale)
        stale_cookie = stale.headers.get("set-cookie", "")

    assert "conversation_id" not in guest_done, guest
    assert CLIENT_HISTORY_Q in guest_prompt
    assert CLIENT_HISTORY_A in guest_prompt

    guest_trace = _wait_trace(seeded_database, guest_done["trace_id"])
    assert guest_trace["account_id"] is None
    assert guest_trace["conversation_id"] is None
    assert guest_trace["client_ip_hash"].startswith("v1:")

    assert "tlc_session=" in stale_cookie and "Max-Age=0" in stale_cookie
    assert "conversation_id" not in data_of(stale_events, "done")[0]
    stale_trace = _wait_trace(seeded_database, data_of(stale_events, "done")[0]["trace_id"])
    assert stale_trace["account_id"] is None
    # Cùng IP → cùng HMAC, nhờ đó hạn mức guest và quyền sở hữu feedback ổn định.
    assert stale_trace["client_ip_hash"] == guest_trace["client_ip_hash"]
    # Khách không tạo hội thoại/lượt nào.
    assert _scalar(seeded_database, "SELECT count(*) FROM conversations") == 1
    assert _scalar(seeded_database, "SELECT count(*) FROM turns") == 1


def test_chat_write_preflight_rejects_locked_account_and_foreign_origin(seeded_database: str) -> None:
    app = make_app(seeded_database)
    with _client(app) as client:
        _register(client)
        with psycopg.connect(seeded_database) as conn:
            conn.execute("UPDATE accounts SET locked = true")
        locked = client.post("/api/chat", json={"question": LEGAL_Q, "history": []})
        with psycopg.connect(seeded_database) as conn:
            conn.execute("UPDATE accounts SET locked = false")
        foreign = client.post(
            "/api/chat",
            json={"question": LEGAL_Q, "history": []},
            headers={"Origin": "http://evil.example"},
        )

    assert locked.status_code == 403
    assert locked.json() == {"detail": "Tài khoản đã bị khoá"}
    assert foreign.status_code == 403
    assert foreign.json() == {"detail": "origin_khong_hop_le"}
    # Preflight từ chối trước `begin_trace`: không để lại trace rác.
    assert _scalar(seeded_database, "SELECT count(*) FROM traces") == 0


# ---------------------------------------------------------------------------
# Hạn mức và trần đồng thời
# ---------------------------------------------------------------------------


def test_guest_and_user_quota_refuse_before_opening_a_stream(seeded_database: str) -> None:
    app = make_app(seeded_database, guest_hourly_quota=1, user_daily_quota=1)
    with _client(app) as client:
        guest_ok = _events(client.post("/api/chat", json={"question": LEGAL_Q, "history": []}))
        assert data_of(guest_ok, "done")[0]["status"] == "answer"
        guest_refused = client.post("/api/chat", json={"question": LEGAL_Q, "history": []})

        _register(client)
        user_ok = _events(client.post("/api/chat", json={"question": LEGAL_Q, "history": []}))
        assert data_of(user_ok, "done")[0]["status"] == "answer"
        user_refused = client.post("/api/chat", json={"question": LEGAL_Q, "history": []})

    assert guest_refused.status_code == 429
    assert guest_refused.json() == QUOTA_REFUSED
    assert user_refused.status_code == 429
    assert user_refused.json() == QUOTA_REFUSED
    # Lượt bị chặn ở preflight không tạo trace.
    assert _scalar(seeded_database, "SELECT count(*) FROM traces") == 2


def test_two_concurrent_turns_for_one_principal_use_the_last_quota_slot_once(seeded_database: str) -> None:
    async def run() -> list[httpx.Response]:
        app = make_app(seeded_database, user_daily_quota=1)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver", headers={"Origin": ORIGIN}
            ) as client:
                registered = await client.post("/api/auth/register", json={"email": EMAIL_A, "password": PASSWORD})
                assert registered.status_code == 200, registered.text
                return list(
                    await asyncio.gather(
                        client.post("/api/chat", json={"question": LEGAL_Q, "history": []}),
                        client.post("/api/chat", json={"question": FOLLOW_UP_Q, "history": []}),
                    )
                )

    responses = asyncio.run(run())
    statuses = sorted(response.status_code for response in responses)
    assert statuses == [200, 429], [response.text for response in responses]
    refused = next(response for response in responses if response.status_code == 429)
    assert refused.json() == QUOTA_REFUSED
    assert _scalar(seeded_database, "SELECT count(*) FROM traces") == 1


def test_global_admission_limit_returns_429_and_releases_the_permit(seeded_database: str) -> None:
    async def run() -> tuple[httpx.Response, httpx.Response, httpx.Response, _HoldingLLM]:
        llm = _HoldingLLM()
        app = make_app(seeded_database, llm=llm, max_concurrent_chats=1)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver", headers={"Origin": ORIGIN}
            ) as client:
                first = asyncio.create_task(client.post("/api/chat", json={"question": LEGAL_Q, "history": []}))
                await asyncio.wait_for(llm.entered.wait(), timeout=10.0)
                busy = await client.post("/api/chat", json={"question": FOLLOW_UP_Q, "history": []})
                llm.release.set()
                finished = await asyncio.wait_for(first, timeout=15.0)
                after = await client.post("/api/chat", json={"question": LEGAL_Q, "history": []})
        return busy, finished, after, llm

    busy, finished, after, _ = asyncio.run(run())
    assert busy.status_code == 429
    assert busy.json() == BUSY_REFUSED
    assert finished.status_code == 200
    assert "event: done" in finished.text
    # `TurnLease.close()` trong `finally` của response phải trả permit.
    assert after.status_code == 200


def test_one_principal_cannot_hold_more_than_three_turns(seeded_database: str) -> None:
    async def run() -> tuple[httpx.Response, list[httpx.Response]]:
        llm = _HoldingLLM(expected=3)
        app = make_app(seeded_database, llm=llm, max_concurrent_chats=10)
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver", headers={"Origin": ORIGIN}
            ) as client:
                held = [
                    asyncio.create_task(client.post("/api/chat", json={"question": LEGAL_Q, "history": []}))
                    for _ in range(3)
                ]
                await asyncio.wait_for(llm.entered.wait(), timeout=10.0)
                fourth = await client.post("/api/chat", json={"question": FOLLOW_UP_Q, "history": []})
                llm.release.set()
                finished = list(await asyncio.wait_for(asyncio.gather(*held), timeout=15.0))
        return fourth, finished

    fourth, finished = asyncio.run(run())
    assert fourth.status_code == 429
    assert fourth.json() == BUSY_REFUSED
    assert [response.status_code for response in finished] == [200, 200, 200]


# ---------------------------------------------------------------------------
# Ngân sách
# ---------------------------------------------------------------------------


def test_budget_refusal_streams_refusal_and_done_before_any_model_call(seeded_database: str) -> None:
    llm = FakeLLMClient(responses=[ANSWER])
    decision = _CountingDecision()
    # Trần ngân sách thấp hơn `pipeline.budget.turn_cost_reserve_usd` (0.005).
    app = make_app(seeded_database, llm=llm, decision=decision, daily_budget_usd=0.001)
    with _client(app) as client:
        _register(client)
        first = _events(client.post("/api/chat", json={"question": LEGAL_Q, "history": []}))
        conversation_id = data_of(first, "done")[0]["conversation_id"]
        second = _events(
            client.post(
                "/api/chat",
                json={"question": FOLLOW_UP_Q, "history": [], "conversation_id": conversation_id},
            )
        )
        second_done = data_of(second, "done")[0]
        turn = _wait_turn(seeded_database, data_of(first, "done")[0]["trace_id"])
        _wait_turn(seeded_database, second_done["trace_id"])

    for events, conversation in ((first, conversation_id), (second, conversation_id)):
        assert [name for name, _ in events] == ["refusal", "done"], events
        assert data_of(events, "refusal")[0]["status"] == "budget"
        done = data_of(events, "done")[0]
        assert done["status"] == "budget"
        assert isinstance(done["trace_id"], int)
        assert done["conversation_id"] == conversation

    # Budget Guard chặn trước mọi lệnh gọi model.
    assert llm.calls == []
    assert decision.gate_calls == 0

    trace = _wait_trace(seeded_database, data_of(first, "done")[0]["trace_id"], status="budget")
    assert trace["cost_usd"] == 0
    assert [name for name, _ in turn["payload"]["events"]] == ["refusal", "done"]
    assert turn["answer_text"] is None
    # Không bịa reservation để quyết toán: reserve trả False thì không có dòng nào.
    assert _budget_state(seeded_database) == (0.0, 0.0, 0)
    assert _scalar(seeded_database, "SELECT count(*) FROM turns") == 2


# ---------------------------------------------------------------------------
# Huỷ/timeout và hạ tầng response
# ---------------------------------------------------------------------------


def test_client_disconnect_settles_reserved_cost_and_saves_delivered_prefix(seeded_database: str) -> None:
    async def drive() -> tuple[list[tuple[str, dict[str, Any]]], bool]:
        llm = _HoldingLLM()
        app = make_app(seeded_database, llm=llm)
        body = _chat_body()
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver", headers={"Origin": ORIGIN}
            ) as client:
                registered = await client.post("/api/auth/register", json={"email": EMAIL_A, "password": PASSWORD})
                assert registered.status_code == 200, registered.text
                token = client.cookies["tlc_session"]
            receive = _Receiver(body)
            recorder = _Recorder()
            call = asyncio.create_task(app(_chat_scope(body, cookie=token), receive, recorder))
            await asyncio.wait_for(llm.entered.wait(), timeout=10.0)
            receive.disconnect.set()
            await asyncio.wait_for(call, timeout=10.0)
        assert recorder.started
        return parse_sse(recorder.text), llm.cancelled

    delivered, cancelled = asyncio.run(drive())
    delivered_names = [name for name, _ in delivered]
    assert cancelled is True
    assert delivered_names, "client phải nhận được phần đầu của stream"
    assert "done" not in delivered_names

    trace_id = _scalar(seeded_database, "SELECT id FROM traces ORDER BY id LIMIT 1")
    trace = _wait_trace_reason(seeded_database, trace_id, "client_cancelled")
    turn = _wait_turn(seeded_database, trace_id)
    assert trace["status"] == "error"
    assert not trace["detail"].get("quota_exempt")
    assert trace["account_id"] is not None

    reservation = _wait_settled(seeded_database, trace_id)
    # Còn lệnh gọi model chưa trả cost: quyết toán `max(recorded, reserved)`.
    assert float(reservation["actual_usd"]) == pytest.approx(float(reservation["amount_usd"]))

    # Lượt lưu phần đã phát, không có `done`; frontend tự `abortTurn`. Frame đã đẩy vào
    # hàng đợi nhưng chưa kịp gửi không được lọt vào replay (sai lệch tối đa một frame).
    recorded_names = [name for name, _ in turn["payload"]["events"]]
    assert recorded_names[: len(delivered_names)] == delivered_names
    assert len(recorded_names) - len(delivered_names) <= 1
    assert turn["answer_text"] is None
    spent, reserved, _ = _budget_state(seeded_database)
    assert reserved == 0.0
    assert spent == pytest.approx(float(reservation["actual_usd"]))


def test_generation_timeout_settles_and_exempts_quota(seeded_database: str) -> None:
    app = make_app(
        seeded_database,
        llm=FakeLLMClient(error=TimeoutError("slow")),
        user_daily_quota=1,
    )
    with _client(app) as client:
        _register(client)
        first = _events(client.post("/api/chat", json={"question": LEGAL_Q, "history": []}))
        assert data_of(first, "error")[0]["reason"] == "timeout"
        done = data_of(first, "done")[0]
        assert done["status"] == "error"
        trace = _wait_trace_reason(seeded_database, done["trace_id"], "timeout")
        reservation = _wait_settled(seeded_database, done["trace_id"])
        spent, reserved, _ = _budget_state(seeded_database)

        # Trace timeout có `quota_exempt` nên không ăn suất hạn mức (limit = 1).
        second = client.post("/api/chat", json={"question": FOLLOW_UP_Q, "history": []})

    assert second.status_code == 200, second.text
    assert trace["detail"]["quota_exempt"] is True
    # Còn lệnh gọi model chưa trả cost: quyết toán `max(recorded, reserved)`.
    assert float(reservation["actual_usd"]) == pytest.approx(float(reservation["amount_usd"]))
    assert reserved == 0.0
    assert spent == pytest.approx(float(reservation["actual_usd"]))


def test_response_start_failure_releases_admission_and_settles_zero(seeded_database: str) -> None:
    async def run() -> tuple[int, str, int]:
        llm = _HoldingLLM()
        app = make_app(seeded_database, llm=llm, max_concurrent_chats=1)
        body = _chat_body()

        async def failing_send(message: ASGIMessage) -> None:
            if message["type"] == "http.response.start":
                raise OSError("client đã đóng kết nối")

        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver", headers={"Origin": ORIGIN}
            ) as client:
                registered = await client.post("/api/auth/register", json={"email": EMAIL_A, "password": PASSWORD})
                assert registered.status_code == 200, registered.text
                token = client.cookies["tlc_session"]
                with pytest.raises(OSError):
                    await app(_chat_scope(body, cookie=token), _Receiver(body), failing_send)
                # Pipeline chưa chạy nên không có lệnh gọi model cho lượt đã huỷ.
                assert llm.calls == 0
                llm.release.set()
                follow = await client.post("/api/chat", json={"question": LEGAL_Q, "history": []})
        return follow.status_code, follow.text, llm.calls

    status, text, calls = asyncio.run(run())
    # Permit/slot được trả đúng một lần: trần đồng thời = 1 vẫn nhận lượt kế tiếp.
    assert status == 200, text
    assert calls == 1

    follow_trace_id = data_of(parse_sse(text), "done")[0]["trace_id"]
    aborted_trace_id = _scalar(seeded_database, "SELECT id FROM traces ORDER BY id LIMIT 1")
    assert aborted_trace_id != follow_trace_id
    # Đã giữ chỗ ngân sách nhưng chưa có lệnh gọi model nào: quyết toán 0.
    aborted = _wait_settled(seeded_database, aborted_trace_id)
    assert float(aborted["actual_usd"]) == 0.0

    _wait_turn(seeded_database, follow_trace_id)
    _wait_settled(seeded_database, follow_trace_id)
    spent, reserved, _ = _budget_state(seeded_database)
    assert (spent, reserved) == (0.0, 0.0)


def test_begin_trace_failure_returns_503_and_removes_the_new_conversation(
    seeded_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = make_app(seeded_database, max_concurrent_chats=1)

    async def boom(self: TraceRepository, *args: object, **kwargs: object) -> int:
        raise psycopg.OperationalError("database không khả dụng")

    with _client(app) as client:
        token = _register(client)
        monkeypatch.setattr(TraceRepository, "begin_trace", boom)
        failed = client.post("/api/chat", json={"question": LEGAL_Q, "history": []})
        assert failed.status_code == 503
        assert failed.json() == DATABASE_DOWN

        _act_as(client, "invalid-session")
        stale = client.post("/api/chat", json={"question": LEGAL_Q, "history": []})
        assert stale.status_code == 503
        assert "Max-Age=0" in stale.headers["set-cookie"]
        _act_as(client, token)

        # Hội thoại tạo ở bước 5 phải được xoá cùng trace lỗi.
        assert _scalar(seeded_database, "SELECT count(*) FROM conversations") == 0
        assert _scalar(seeded_database, "SELECT count(*) FROM traces") == 0

        monkeypatch.undo()
        # Permit/slot đã trả nên lượt sau vẫn được nhận dù trần đồng thời = 1.
        retried = _events(client.post("/api/chat", json={"question": LEGAL_Q, "history": []}))

    assert data_of(retried, "done")[0]["status"] == "answer"
    assert _scalar(seeded_database, "SELECT count(*) FROM conversations") == 1


# ---------------------------------------------------------------------------
# Preflight fail-closed và vòng đời dọn khoản đặt giữ mồ côi
# --------------------------------------------------------------------------

ORPHAN_DAY = date(2026, 12, 6)


def _seed_orphan_reservation(database_url: str, *, age_hours: int) -> int:
    """Gieo trace + ngày ngân sách + khoản đặt giữ; `age_hours=1` là quá hạn dọn mồ côi."""
    with psycopg.connect(database_url) as conn:
        conn.execute(
            """
            INSERT INTO budget_days (day, reserved_usd)
            VALUES (%s, 0.005)
            ON CONFLICT (day) DO UPDATE SET reserved_usd = budget_days.reserved_usd + 0.005
            """,
            (ORPHAN_DAY,),
        )
        row = conn.execute(
            "INSERT INTO traces (question, status) VALUES ('khoản mồ côi', 'error') RETURNING id"
        ).fetchone()
        assert row is not None
        trace_id = int(row[0])
        conn.execute(
            """
            INSERT INTO budget_reservations (trace_id, day, amount_usd, created_at)
            VALUES (%s, %s, 0.005, now() - make_interval(hours => %s))
            """,
            (trace_id, ORPHAN_DAY, age_hours),
        )
    return trace_id


def _released(database_url: str, trace_id: int) -> bool | None:
    with psycopg.connect(database_url) as conn:
        row = conn.execute(
            """
            SELECT settled_at IS NOT NULL OR actual_usd IS NOT NULL
            FROM budget_reservations WHERE trace_id = %s
            """,
            (trace_id,),
        ).fetchone()
    return None if row is None else bool(row[0])


def _reserved_usd(database_url: str) -> float:
    return float(_scalar(database_url, "SELECT reserved_usd FROM budget_days WHERE day = %s", (ORPHAN_DAY,)))


@pytest.mark.parametrize(
    "boom",
    [psycopg.OperationalError("database không khả dụng"), DuplicateBudgetReservation()],
    ids=["db-error", "duplicate-reservation"],
)
def test_budget_reserve_failure_is_fail_closed_before_any_model_call(
    seeded_database: str, monkeypatch: pytest.MonkeyPatch, boom: Exception
) -> None:
    llm = FakeLLMClient(responses=[ANSWER])
    decision = _CountingDecision()
    app = make_app(seeded_database, llm=llm, decision=decision, max_concurrent_chats=1)

    async def failing_reserve(*args: object, **kwargs: object) -> bool:
        raise boom

    with _client(app) as client:
        _register(client)
        monkeypatch.setattr("traffic_law_chatbot.api.chat.reserve", failing_reserve)
        failed = client.post("/api/chat", json={"question": LEGAL_Q, "history": []})
        assert failed.status_code == 503
        assert failed.json() == DATABASE_DOWN

        # Không giữ được ngân sách thì không gọi model, không có khoản nào để quyết toán.
        assert llm.calls == []
        assert decision.gate_calls == 0
        assert _budget_state(seeded_database) == (0.0, 0.0, 0)
        assert _scalar(seeded_database, "SELECT count(*) FROM conversations") == 0

        trace = _wait_trace(seeded_database, _scalar(seeded_database, "SELECT max(id) FROM traces"), status="error")
        assert trace["detail"]["reason"] == "loi_he_thong"
        assert trace["detail"]["quota_exempt"] is True

        monkeypatch.undo()
        # Permit/slot đã trả nên lượt sau vẫn được nhận dù trần đồng thời = 1.
        retried = _events(client.post("/api/chat", json={"question": LEGAL_Q, "history": []}))
        _wait_turn(seeded_database, data_of(retried, "done")[0]["trace_id"])

    assert data_of(retried, "done")[0]["status"] == "answer"


def test_orphan_cleanup_runs_at_startup_and_stops_on_shutdown(
    seeded_database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Rút ngắn chu kỳ để vòng lặp định kỳ kịp chạy trong thời gian test.
    monkeypatch.setattr("traffic_law_chatbot.api.app.BUDGET_CLEANUP_INTERVAL_SECONDS", 0.05)
    stale = _seed_orphan_reservation(seeded_database, age_hours=1)
    fresh = _seed_orphan_reservation(seeded_database, age_hours=0)
    app = make_app(seeded_database)

    with _client(app):
        # Dọn ngay lúc khởi động: khoản quá hạn được trả, khoản còn hạn giữ nguyên.
        assert _released(seeded_database, stale) is True
        assert _released(seeded_database, fresh) is False
        assert _reserved_usd(seeded_database) == 0.005

        cleanup_task = app.state.orphan_cleanup_task
        assert cleanup_task is not None and not cleanup_task.done()

        # Vòng lặp định kỳ dọn khoản mồ côi phát sinh sau khi app đã chạy.
        later = _seed_orphan_reservation(seeded_database, age_hours=1)
        _wait(lambda: _released(seeded_database, later), lambda released: released is True, label="dọn mồ côi định kỳ")
        assert _reserved_usd(seeded_database) == 0.005

    # Shutdown phải chờ task dọn dẹp dừng hẳn trước khi đóng pool.
    assert app.state.orphan_cleanup_task is None
