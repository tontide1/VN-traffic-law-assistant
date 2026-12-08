"""Kho hội thoại và lượt: lưu/replay SSE, lịch sử 6 lượt, tìm kiếm không dấu (ADR-0008).

`title`/`question` được chuẩn hoá NFC trước khi lưu; `payload.events` giữ nguyên thứ tự
`[event, data]` do lượt phát ra để frontend replay đúng bằng `applyEvent`.

Mọi truy vấn đọc đều lọc theo `account_id`: sai chủ sở hữu và không tồn tại trả cùng một
kết quả rỗng để tầng API chỉ có một mã 404.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from typing import Any, Literal

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

CONVERSATION_TITLE_MAX_CHARS = 48
DEFAULT_CONVERSATION_TITLE = "Hội thoại"
HISTORY_TURN_LIMIT = 6
SEARCH_RESULT_LIMIT = 50
# Độ dài ngữ cảnh mỗi bên chỗ khớp: snippet khoảng 200 ký tự, chưa kể phần khớp.
SNIPPET_CONTEXT_CHARS = 100
ELLIPSIS = "…"

MatchField = Literal["title", "question", "answer"]


def normalize_nfc(text: str) -> str:
    """Chuẩn hoá NFC trước khi lưu: client gửi NFD vẫn lưu và so khớp như nhau."""
    return unicodedata.normalize("NFC", text)


@lru_cache(maxsize=512)
def _fold_char(char: str) -> str:
    """Một ký tự đã bỏ dấu; giữ tương đương `foldVietnamese` của frontend và `fold_vietnamese` SQL."""
    decomposed = unicodedata.normalize("NFD", char.lower())
    return "".join(part for part in decomposed if not unicodedata.combining(part)).replace("đ", "d")


def fold_with_positions(text: str) -> tuple[str, list[int]]:
    """Chữ đã bỏ dấu kèm chỉ số ký tự gốc, để snippet cắt đúng trên chữ có dấu."""
    folded: list[str] = []
    positions: list[int] = []
    for index, char in enumerate(text):
        for part in _fold_char(char):
            folded.append(part)
            positions.append(index)
    return "".join(folded), positions


def fold_text(text: str) -> str:
    return "".join(_fold_char(char) for char in text)


def snippet_around(text: str, folded_query: str) -> str | None:
    """Đoạn ~200 ký tự quanh chỗ khớp đầu tiên, vẫn là chữ gốc có dấu; `None` nếu không khớp."""
    if not folded_query:
        return None
    # Cắt trên NFC: mỗi chữ có dấu là một ký tự, không thể lìa dấu khỏi ký tự gốc ở ranh giới.
    text = normalize_nfc(text)
    folded, positions = fold_with_positions(text)
    at = folded.find(folded_query)
    if at < 0:
        return None
    start = positions[at]
    end = positions[at + len(folded_query) - 1] + 1
    left = max(0, start - SNIPPET_CONTEXT_CHARS)
    right = min(len(text), end + SNIPPET_CONTEXT_CHARS)
    prefix = ELLIPSIS if left > 0 else ""
    suffix = ELLIPSIS if right < len(text) else ""
    return f"{prefix}{text[left:right]}{suffix}"


def like_pattern(folded_query: str) -> str:
    """Bọc `%...%` sau khi vô hiệu hoá ký tự đại diện người dùng gõ vào."""
    escaped = folded_query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


@dataclass(frozen=True, slots=True)
class ConversationRow:
    id: int
    title: str
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class ConversationMatch:
    field: MatchField
    content: str
    trace_id: int | None


@dataclass(frozen=True, slots=True)
class SearchHit:
    id: int
    title: str
    updated_at: datetime
    match: ConversationMatch


@dataclass(frozen=True, slots=True)
class TurnReplay:
    question: str
    payload: dict[str, Any]


def _title_expression(alias: str) -> str:
    """Fallback tiêu đề: `title` → 48 ký tự câu hỏi đầu → "Hội thoại"."""
    return (
        f"COALESCE({alias}.title, left(first_turn.question, {CONVERSATION_TITLE_MAX_CHARS}), "
        f"'{DEFAULT_CONVERSATION_TITLE}')"
    )


_FIRST_TURN_JOIN = """
    LEFT JOIN LATERAL (
        SELECT t.question
        FROM turns AS t
        WHERE t.conversation_id = c.id
        ORDER BY t.created_at, t.id
        LIMIT 1
    ) AS first_turn ON true
"""


class ConversationRepository:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def create(self, account_id: int, title: str | None = None) -> int:
        stored_title = normalize_nfc(title)[:CONVERSATION_TITLE_MAX_CHARS] if title else None
        stored_title = stored_title or None
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                "INSERT INTO conversations (account_id, title) VALUES (%s, %s) RETURNING id",
                (account_id, stored_title),
            )
            row = await cur.fetchone()
        if row is None:
            raise RuntimeError("không nhận được conversation_id")
        return int(row[0])

    async def get_owned(self, conversation_id: int, account_id: int) -> ConversationRow | None:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                f"""
                SELECT c.id, {_title_expression("c")} AS title, c.updated_at
                FROM conversations AS c
                {_FIRST_TURN_JOIN}
                WHERE c.id = %s AND c.account_id = %s
                """,
                (conversation_id, account_id),
            )
            row = await cur.fetchone()
        return ConversationRow(**row) if row else None

    async def list_for_account(self, account_id: int) -> list[ConversationRow]:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                f"""
                SELECT c.id, {_title_expression("c")} AS title, c.updated_at
                FROM conversations AS c
                {_FIRST_TURN_JOIN}
                WHERE c.account_id = %s
                ORDER BY c.updated_at DESC, c.id DESC
                """,
                (account_id,),
            )
            rows = await cur.fetchall()
        return [ConversationRow(**row) for row in rows]

    async def touch(self, conversation_id: int) -> None:
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute("UPDATE conversations SET updated_at = now() WHERE id = %s", (conversation_id,))

    async def delete(self, conversation_id: int) -> None:
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute("DELETE FROM conversations WHERE id = %s", (conversation_id,))

    async def load_history(
        self,
        conversation_id: int,
        limit: int = HISTORY_TURN_LIMIT,
    ) -> list[tuple[str, str]]:
        """Tối đa `limit` lượt mới nhất **có** câu trả lời, trả về cũ → mới; không cắt ký tự."""
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                SELECT question, answer_text
                FROM turns
                WHERE conversation_id = %s AND answer_text IS NOT NULL
                ORDER BY created_at DESC, id DESC
                LIMIT %s
                """,
                (conversation_id, limit),
            )
            rows = await cur.fetchall()
        return [(question, answer) for question, answer in reversed(rows)]

    async def load_replay(self, conversation_id: int) -> list[TurnReplay]:
        """Toàn bộ lượt theo thứ tự phát ra, kèm `payload.events` nguyên trạng để replay."""
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                """
                SELECT question, payload
                FROM turns
                WHERE conversation_id = %s
                ORDER BY created_at, id
                """,
                (conversation_id,),
            )
            rows = await cur.fetchall()
        return [TurnReplay(question=row["question"], payload=row["payload"] or {}) for row in rows]

    async def save_turn(
        self,
        conversation_id: int,
        trace_id: int,
        question: str,
        events: Iterable[tuple[str, Any]],
        answer_text: str | None,
    ) -> None:
        """Ghi một lượt trong transaction riêng; `events` giữ nguyên thứ tự `[event, data]`."""
        payload = {"events": [[event, data] for event, data in events]}
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                INSERT INTO turns (conversation_id, trace_id, question, payload, answer_text)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (conversation_id, trace_id, normalize_nfc(question), Jsonb(payload), answer_text),
            )

    async def search(self, account_id: int, query: str, limit: int = SEARCH_RESULT_LIMIT) -> list[SearchHit]:
        """Tìm không dấu trong `title` > `question` > `answer`, mới nhất trước, tối đa `limit`."""
        folded_query = fold_text(query)
        pattern = like_pattern(folded_query)
        # Biểu thức `fold_vietnamese(...)` khớp đúng index GIN trigram của 0003/0005; ILIKE với
        # chuỗi dựng từ tham số vẫn dùng được index (đã kiểm bằng EXPLAIN trên 3000 hội thoại).
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(
                f"""
                SELECT c.id,
                       {_title_expression("c")} AS title,
                       c.updated_at,
                       c.title IS NOT NULL AND fold_vietnamese(c.title) ILIKE %(pattern)s ESCAPE '\\' AS title_hit,
                       latest.trace_id AS latest_trace_id,
                       question_hit.trace_id AS question_trace_id,
                       question_hit.question AS question_text,
                       answer_hit.trace_id AS answer_trace_id,
                       answer_hit.answer_text AS answer_text
                FROM conversations AS c
                {_FIRST_TURN_JOIN}
                LEFT JOIN LATERAL (
                    SELECT t.trace_id
                    FROM turns AS t
                    WHERE t.conversation_id = c.id
                    ORDER BY t.created_at DESC, t.id DESC
                    LIMIT 1
                ) AS latest ON true
                LEFT JOIN LATERAL (
                    SELECT t.trace_id, t.question
                    FROM turns AS t
                    WHERE t.conversation_id = c.id
                      AND fold_vietnamese(t.question) ILIKE %(pattern)s ESCAPE '\\'
                    ORDER BY t.created_at DESC, t.id DESC
                    LIMIT 1
                ) AS question_hit ON true
                LEFT JOIN LATERAL (
                    SELECT t.trace_id, t.answer_text
                    FROM turns AS t
                    WHERE t.conversation_id = c.id
                      AND fold_vietnamese(t.answer_text) ILIKE %(pattern)s ESCAPE '\\'
                    ORDER BY t.created_at DESC, t.id DESC
                    LIMIT 1
                ) AS answer_hit ON true
                WHERE c.account_id = %(account_id)s
                  AND (
                      (c.title IS NOT NULL AND fold_vietnamese(c.title) ILIKE %(pattern)s ESCAPE '\\')
                      OR question_hit.trace_id IS NOT NULL
                      OR answer_hit.trace_id IS NOT NULL
                  )
                ORDER BY c.updated_at DESC, c.id DESC
                LIMIT %(limit)s
                """,
                {"account_id": account_id, "pattern": pattern, "limit": limit},
            )
            rows = await cur.fetchall()
        return [self._search_hit(row, folded_query) for row in rows]

    @staticmethod
    def _search_hit(row: dict[str, Any], folded_query: str) -> SearchHit:
        if row["title_hit"]:
            field: MatchField = "title"
            text, trace_id = row["title"], row["latest_trace_id"]
        elif row["question_trace_id"] is not None:
            field, text, trace_id = "question", row["question_text"], row["question_trace_id"]
        else:
            field, text, trace_id = "answer", row["answer_text"], row["answer_trace_id"]
        content = snippet_around(text, folded_query)
        if content is None:
            # Chỉ xảy ra khi phép gập dấu của SQL và Python lệch nhau: vẫn trả hit, không tô sáng.
            content = text[: 2 * SNIPPET_CONTEXT_CHARS] + (ELLIPSIS if len(text) > 2 * SNIPPET_CONTEXT_CHARS else "")
        return SearchHit(
            id=row["id"],
            title=row["title"],
            updated_at=row["updated_at"],
            match=ConversationMatch(field=field, content=content, trace_id=trace_id),
        )
