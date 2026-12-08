"""Hợp đồng `/api/conversations*` và repository hội thoại (P4-03 / ADR-0008).

Kiểm ở ranh giới thật: HTTP + PostgreSQL. Lượt được gieo trực tiếp vào `turns`/`traces` vì
T05 mới là nơi ghi lượt từ stream; repository được kiểm riêng ở các hợp đồng ghi/đọc.
"""

from __future__ import annotations

import unicodedata
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from tests.support import run_with_pool
from traffic_law_chatbot.db.conversations import ConversationRepository, TurnReplay

CONVERSATIONS = "/api/conversations"
EMAIL_A = "a@example.com"
EMAIL_B = "b@example.com"
PASSWORD = "matkhau123"
NOW = datetime(2026, 12, 6, 9, 0, tzinfo=UTC)
SESSION_EXPIRED = {"detail": "Phiên đã hết hạn"}
NOT_FOUND = {"detail": "Không tìm thấy hội thoại"}


def _register(client: TestClient, database_url: str, email: str) -> tuple[int, str]:
    response = client.post("/api/auth/register", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.text
    with psycopg.connect(database_url) as conn:
        row = conn.execute("SELECT id FROM accounts WHERE email = %s", (email,)).fetchone()
    assert row is not None
    return int(row[0]), response.cookies["tlc_session"]


def _only_account(database_url: str, email: str = EMAIL_A) -> int:
    with psycopg.connect(database_url) as conn:
        row = conn.execute(
            "INSERT INTO accounts (email, password_hash) VALUES (%s, 'x') RETURNING id",
            (email,),
        ).fetchone()
    assert row is not None
    return int(row[0])


def _act_as(client: TestClient, token: str) -> None:
    client.cookies.clear()
    client.cookies.set("tlc_session", token)


def _conversation(
    database_url: str,
    account_id: int,
    *,
    title: str | None = None,
    updated_at: datetime = NOW,
) -> int:
    with psycopg.connect(database_url) as conn:
        row = conn.execute(
            """
            INSERT INTO conversations (account_id, title, created_at, updated_at)
            VALUES (%s, %s, %s, %s)
            RETURNING id
            """,
            (account_id, title, updated_at, updated_at),
        ).fetchone()
    assert row is not None
    return int(row[0])


def _trace(database_url: str, conversation_id: int, question: str) -> int:
    with psycopg.connect(database_url) as conn:
        row = conn.execute(
            """
            INSERT INTO traces (account_id, conversation_id, question, status)
            SELECT account_id, id, %s, 'answer' FROM conversations WHERE id = %s
            RETURNING id
            """,
            (question, conversation_id),
        ).fetchone()
    assert row is not None
    return int(row[0])


def _turn(
    database_url: str,
    conversation_id: int,
    *,
    question: str,
    answer: str | None = None,
    events: tuple[tuple[str, Any], ...] = (),
    created_at: datetime = NOW,
) -> int:
    """Gieo một lượt như finalizer T05 sẽ ghi; trả `trace_id` của lượt."""
    trace_id = _trace(database_url, conversation_id, question)
    payload = {"events": [[event, data] for event, data in events]}
    with psycopg.connect(database_url) as conn:
        conn.execute(
            """
            INSERT INTO turns (conversation_id, trace_id, question, payload, answer_text, created_at)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (conversation_id, trace_id, question, Jsonb(payload), answer, created_at),
        )
    return trace_id


def _ids(response) -> list[int]:
    assert response.status_code == 200, response.text
    return [hit["id"] for hit in response.json()]


def test_guest_gets_401_on_every_conversation_endpoint(client: TestClient) -> None:
    for url in (CONVERSATIONS, f"{CONVERSATIONS}?q=nong", f"{CONVERSATIONS}/1"):
        response = client.get(url)
        assert response.status_code == 401
        assert response.json() == SESSION_EXPIRED
        assert "tlc_session=" in response.headers["set-cookie"]


def test_list_uses_title_fallback_and_hides_other_accounts(client: TestClient, test_database_url: str) -> None:
    account_a, token_a = _register(client, test_database_url, EMAIL_A)
    account_b, _ = _register(client, test_database_url, EMAIL_B)
    long_question = "Tôi muốn hỏi mức phạt khi điều khiển xe máy mà trong hơi thở có nồng độ cồn?"
    assert len(long_question) > 48

    titled = _conversation(test_database_url, account_a, title="Tiêu đề có sẵn", updated_at=NOW - timedelta(minutes=3))
    fallback = _conversation(test_database_url, account_a, updated_at=NOW - timedelta(minutes=2))
    untitled = _conversation(test_database_url, account_a, updated_at=NOW - timedelta(minutes=1))
    other = _conversation(test_database_url, account_b, title="Hội thoại người khác", updated_at=NOW)
    _turn(test_database_url, fallback, question=long_question, answer="Trả lời")

    _act_as(client, token_a)
    response = client.get(CONVERSATIONS)
    assert response.status_code == 200, response.text
    body = response.json()
    assert [item["id"] for item in body] == [untitled, fallback, titled]
    assert other not in {item["id"] for item in body}
    assert body[0]["title"] == "Hội thoại"
    assert body[1]["title"] == long_question[:48]
    assert body[2]["title"] == "Tiêu đề có sẵn"
    assert set(body[2]) == {"id", "title", "updated_at"}


def test_detail_replays_events_in_emission_order(client: TestClient, test_database_url: str) -> None:
    account_a, token_a = _register(client, test_database_url, EMAIL_A)
    account_b, _ = _register(client, test_database_url, EMAIL_B)
    conversation = _conversation(test_database_url, account_a, title="A")
    _turn(
        test_database_url,
        conversation,
        question="Câu hỏi 1",
        answer="Trả lời 1",
        events=(("meta", {"trace_id": 1}), ("answer", {"text": "Trả lời 1"}), ("done", {"status": "answer"})),
        created_at=NOW - timedelta(minutes=2),
    )
    _turn(
        test_database_url,
        conversation,
        question="Câu hỏi 2",
        events=(("refusal", {"status": "budget"}), ("done", {"status": "budget"})),
        created_at=NOW - timedelta(minutes=1),
    )
    other = _conversation(test_database_url, account_b, title="B")

    _act_as(client, token_a)
    response = client.get(f"{CONVERSATIONS}/{conversation}")
    assert response.status_code == 200, response.text
    assert response.json() == [
        {
            "question": "Câu hỏi 1",
            "payload": {
                "events": [
                    ["meta", {"trace_id": 1}],
                    ["answer", {"text": "Trả lời 1"}],
                    ["done", {"status": "answer"}],
                ]
            },
        },
        {
            "question": "Câu hỏi 2",
            "payload": {"events": [["refusal", {"status": "budget"}], ["done", {"status": "budget"}]]},
        },
    ]
    for url in (f"{CONVERSATIONS}/{other}", f"{CONVERSATIONS}/999999"):
        denied = client.get(url)
        assert denied.status_code == 404
        assert denied.json() == NOT_FOUND


def test_history_returns_latest_six_answered_turns_oldest_first(test_database_url: str) -> None:
    account_id = _only_account(test_database_url)
    conversation = _conversation(test_database_url, account_id)
    for index in range(8):
        _turn(
            test_database_url,
            conversation,
            question=f"câu {index}",
            # Lượt không có `answer_text` (refusal/budget/error) không được đưa vào lịch sử.
            answer=None if index == 2 else f"đáp {index}",
            created_at=NOW + timedelta(minutes=index),
        )

    history = run_with_pool(
        test_database_url,
        lambda pool: ConversationRepository(pool).load_history(conversation),
    )
    assert history == [(f"câu {index}", f"đáp {index}") for index in (1, 3, 4, 5, 6, 7)]


def test_save_turn_preserves_event_order_and_normalizes_question(test_database_url: str) -> None:
    account_id = _only_account(test_database_url)
    conversation = _conversation(test_database_url, account_id)
    question_nfd = unicodedata.normalize("NFD", "Nồng độ cồn")
    trace_id = _trace(test_database_url, conversation, question_nfd)
    events = [("meta", {"trace_id": trace_id}), ("answer", {"text": "Trả lời"}), ("done", {"status": "answer"})]

    async def scenario(pool):
        repository = ConversationRepository(pool)
        await repository.save_turn(conversation, trace_id, question_nfd, events, "Trả lời")
        return await repository.load_replay(conversation)

    turns = run_with_pool(test_database_url, scenario)
    assert turns == [
        TurnReplay(
            question="Nồng độ cồn",
            payload={
                "events": [
                    ["meta", {"trace_id": trace_id}],
                    ["answer", {"text": "Trả lời"}],
                    ["done", {"status": "answer"}],
                ]
            },
        )
    ]
    assert turns[0].question != question_nfd


def test_search_folds_accents_and_prefers_title_over_question_over_answer(
    client: TestClient, test_database_url: str
) -> None:
    account_id, token = _register(client, test_database_url, EMAIL_A)
    title_conv = _conversation(
        test_database_url, account_id, title="Nồng độ cồn", updated_at=NOW - timedelta(minutes=3)
    )
    _turn(test_database_url, title_conv, question="Lượt cũ", answer="…", created_at=NOW - timedelta(minutes=3))
    latest = _turn(
        test_database_url,
        title_conv,
        question="Nồng độ cồn quy định thế nào?",
        answer="…",
        created_at=NOW - timedelta(minutes=2),
    )
    question_conv = _conversation(
        test_database_url, account_id, title="Mức phạt", updated_at=NOW - timedelta(minutes=2)
    )
    matched = _turn(
        test_database_url,
        question_conv,
        question="Nồng độ cồn bao nhiêu thì bị phạt?",
        answer="…",
        created_at=NOW - timedelta(minutes=2),
    )
    _turn(
        test_database_url,
        question_conv,
        question="Câu không liên quan",
        answer="…",
        created_at=NOW - timedelta(minutes=1),
    )
    answer_conv = _conversation(test_database_url, account_id, title="Khác", updated_at=NOW)
    answered = _turn(
        test_database_url,
        answer_conv,
        question="Câu hỏi",
        answer="Mức phạt khi nồng độ cồn vượt quá quy định.",
        created_at=NOW,
    )
    road_conv = _conversation(test_database_url, account_id, title="Đường cao tốc", updated_at=NOW - timedelta(hours=1))

    _act_as(client, token)
    for query in ("nồng độ cồn", unicodedata.normalize("NFD", "nồng độ cồn"), "nong do con"):
        response = client.get(CONVERSATIONS, params={"q": query})
        assert response.status_code == 200, response.text
        body = response.json()
        assert [hit["id"] for hit in body] == [answer_conv, question_conv, title_conv]
        assert body[0]["match"] == {
            "field": "answer",
            "content": "Mức phạt khi nồng độ cồn vượt quá quy định.",
            "trace_id": answered,
        }
        assert body[1]["match"]["field"] == "question"
        assert body[1]["match"]["trace_id"] == matched
        assert body[2]["match"]["field"] == "title"
        # Khớp title lấy trace_id của lượt mới nhất, không phải lượt khớp câu hỏi.
        assert body[2]["match"]["trace_id"] == latest

    road = client.get(CONVERSATIONS, params={"q": "duong cao toc"}).json()
    assert [hit["id"] for hit in road] == [road_conv]
    assert road[0]["match"] == {"field": "title", "content": "Đường cao tốc", "trace_id": None}


def test_search_treats_wildcards_literally(client: TestClient, test_database_url: str) -> None:
    account_id, token = _register(client, test_database_url, EMAIL_A)
    percent = _conversation(test_database_url, account_id, title="Giảm 50% phí trước bạ", updated_at=NOW)
    _conversation(test_database_url, account_id, title="Giảm 500 phí trước bạ", updated_at=NOW)
    underscore = _conversation(test_database_url, account_id, title="Mẫu a_b", updated_at=NOW)
    _conversation(test_database_url, account_id, title="Mẫu axb", updated_at=NOW)
    backslash = _conversation(test_database_url, account_id, title="Đường \\ dốc", updated_at=NOW)
    _conversation(test_database_url, account_id, title="Đường dốc", updated_at=NOW)

    _act_as(client, token)
    assert _ids(client.get(CONVERSATIONS, params={"q": "50%"})) == [percent]
    assert _ids(client.get(CONVERSATIONS, params={"q": "a_b"})) == [underscore]
    # Không escape thì `\ ` bị coi là escape cho ký tự thường và nuốt mất dấu gạch chéo.
    assert _ids(client.get(CONVERSATIONS, params={"q": "\\ dốc"})) == [backslash]


def test_search_snippet_keeps_diacritics_and_does_not_split_clusters(
    client: TestClient, test_database_url: str
) -> None:
    account_id, token = _register(client, test_database_url, EMAIL_A)
    conversation = _conversation(test_database_url, account_id, title="Trả lời", updated_at=NOW)
    # Model có thể trả NFD: snippet vẫn phải cắt trên chữ NFC và không lìa dấu khỏi ký tự gốc.
    answer = unicodedata.normalize("NFD", ("A" * 300) + " Nồng độ cồn vượt quá " + ("B" * 300))
    _turn(test_database_url, conversation, question="Câu hỏi", answer=answer)

    _act_as(client, token)
    hits = client.get(CONVERSATIONS, params={"q": "nong do con"}).json()
    assert len(hits) == 1
    match = hits[0]["match"]
    assert match["field"] == "answer"
    content = match["content"]
    assert content.startswith("…") and content.endswith("…")
    assert "Nồng độ cồn" in content
    assert not any(unicodedata.combining(char) for char in content)
    assert len(content) <= 2 * 100 + len("Nồng độ cồn") + 2


def test_search_needs_two_characters_and_stays_inside_the_account(
    client: TestClient, test_database_url: str
) -> None:
    account_a, token_a = _register(client, test_database_url, EMAIL_A)
    account_b, _ = _register(client, test_database_url, EMAIL_B)
    mine = _conversation(test_database_url, account_a, title="Nồng độ cồn", updated_at=NOW)
    _conversation(test_database_url, account_b, title="Nồng độ cồn của người khác", updated_at=NOW)

    _act_as(client, token_a)
    assert _ids(client.get(CONVERSATIONS, params={"q": "a"})) == []
    assert _ids(client.get(CONVERSATIONS, params={"q": "\u0301\u0301"})) == []
    assert _ids(client.get(CONVERSATIONS, params={"q": "  nong  "})) == [mine]
    # `q` rỗng hoặc chỉ khoảng trắng = danh sách, không phải tìm kiếm.
    assert _ids(client.get(CONVERSATIONS, params={"q": "   "})) == [mine]
    assert _ids(client.get(CONVERSATIONS)) == [mine]


def test_search_returns_at_most_fifty_newest_conversations(client: TestClient, test_database_url: str) -> None:
    account_id, token = _register(client, test_database_url, EMAIL_A)
    ids = [
        _conversation(
            test_database_url,
            account_id,
            title=f"nồng độ cồn {index}",
            updated_at=NOW + timedelta(minutes=index),
        )
        for index in range(51)
    ]

    _act_as(client, token)
    assert _ids(client.get(CONVERSATIONS, params={"q": "nong do con"})) == list(reversed(ids[1:]))


def test_touch_moves_conversation_to_top_and_delete_cascades_turns(test_database_url: str) -> None:
    account_id = _only_account(test_database_url)
    old = _conversation(test_database_url, account_id, title="Cũ", updated_at=NOW - timedelta(days=1))
    new = _conversation(test_database_url, account_id, title="Mới", updated_at=NOW - timedelta(hours=1))
    _turn(test_database_url, old, question="Câu hỏi", answer="Trả lời")

    async def scenario(pool):
        repository = ConversationRepository(pool)
        await repository.touch(old)
        listed = await repository.list_for_account(account_id)
        await repository.delete(old)
        return listed, await repository.list_for_account(account_id), await repository.get_owned(old, account_id)

    listed, remaining, deleted = run_with_pool(test_database_url, scenario)
    assert [row.id for row in listed] == [old, new]
    assert [row.id for row in remaining] == [new]
    assert deleted is None
    with psycopg.connect(test_database_url) as conn:
        assert conn.execute("SELECT count(*) FROM turns WHERE conversation_id = %s", (old,)).fetchone()[0] == 0
