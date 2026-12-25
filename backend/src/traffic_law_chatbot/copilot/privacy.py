"""PrivacyGuard: chặn dữ liệu riêng tư ra ngoài và kiểm tra lại trích đoạn trước mỗi lượt LLM.

Mặc định chỉ mã lý do, mã văn bản và căn cứ pháp luật công khai được gửi tới LLM.
Nội dung trích đoạn chỉ được ghép vào payload sau khi đọc lại DB xác nhận
`revoked_at IS NULL` (kể cả khi resume từ checkpoint cũ), và mọi chuỗi tự do của
Companion hoặc nhật ký `summary_json` đều bị quét email/SĐT/token/câu hỏi thô.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

_EMAIL_PATTERN = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_PHONE_PATTERN = re.compile(
    r"(?<![A-Za-z0-9])(?:\+84|84|0)(?:[\s.\-]?\d){9,10}(?![A-Za-z0-9])"
)
_TOKEN_PATTERNS = (
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=\-]{12,}"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{12,}"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"),
    re.compile(r"(?i)\b(?:api[_\-]?key|access[_\-]?token|secret|password|passwd)\s*[:=]\s*['\"]?[A-Za-z0-9._~+/=\-]{8,}"),
)
_WHITESPACE = re.compile(r"\s+")

PUBLIC_CONTEXT_FIELDS: frozenset[str] = frozenset(
    {
        "active_tab",
        "case_id",
        "trace_id",
        "feedback_ref",
        "doc_id",
        "reason",
        "doc_number",
        "doc_type",
        "article_ref",
        "check_as_of_date",
        "target_doc_id",
        "target_scope_level",
        "target_provision_ref",
        "case_status",
        "source_kind",
        "feedback_kind",
    }
)
_FORBIDDEN_SUMMARY_KEYS: frozenset[str] = frozenset(
    {"question", "raw_question", "user_question", "email", "note"}
)
_QUESTION_WINDOW_CHARS = 24
_EXCERPT_REDACTED = "[excerpt_redacted]"
_PII_REDACTED = "[redacted]"


class PrivacyViolation(Exception):
    """Chặn gửi/lưu dữ liệu riêng tư; `code` ổn định cho tầng API và test."""

    def __init__(self, code: str, field: str = "text") -> None:
        super().__init__(f"{code}: {field}")
        self.code = code
        self.field = field


@dataclass(frozen=True, slots=True)
class ApprovedExcerpt:
    id: int
    case_id: int
    source_field: str
    redacted_text: str
    revoked_at: datetime | None = None


@runtime_checkable
class PrivacyStore(Protocol):
    async def active_excerpts(
        self,
        case_id: int,
        excerpt_ids: Sequence[int] | None = None,
    ) -> list[ApprovedExcerpt]:
        """Trả các trích đoạn đã duyệt còn hiệu lực (`revoked_at IS NULL`)."""
        ...

    async def trace_question(self, trace_id: int) -> str | None:
        """Câu hỏi thô của trace, nếu có, để so khớp chặn rò rỉ."""
        ...


    async def linked_questions(
        self, case_id: int | None, feedback_ref: tuple[str, int] | None
    ) -> list[str]: ...


class PostgresPrivacyStore:
    """Đọc trực tiếp PostgreSQL để mỗi lượt dựng payload luôn thấy trạng thái thu hồi mới nhất."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def active_excerpts(
        self,
        case_id: int,
        excerpt_ids: Sequence[int] | None = None,
    ) -> list[ApprovedExcerpt]:
        return await self.all_excerpts(case_id, excerpt_ids, include_revoked=False)

    async def all_excerpts(
        self,
        case_id: int,
        excerpt_ids: Sequence[int] | None = None,
        *,
        include_revoked: bool = False,
    ) -> list[ApprovedExcerpt]:
        sql = (
            "SELECT id, case_id, source_field, redacted_text, revoked_at "
            "FROM copilot_approved_excerpts "
            "WHERE case_id = %s"
        )
        if not include_revoked:
            sql += " AND revoked_at IS NULL"
        params: list[object] = [case_id]
        if excerpt_ids is not None:
            ids = [int(excerpt_id) for excerpt_id in excerpt_ids]
            if not ids:
                return []
            sql += " AND id = ANY(%s)"
            params.append(ids)
        sql += " ORDER BY id"
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(sql, params)
            rows = await cur.fetchall()
        return [ApprovedExcerpt(**row) for row in rows]

    async def trace_question(self, trace_id: int) -> str | None:
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute("SELECT question FROM traces WHERE id = %s", (trace_id,))
            row = await cur.fetchone()
        return str(row[0]) if row is not None and row[0] is not None else None

    async def linked_questions(
        self, case_id: int | None, feedback_ref: tuple[str, int] | None
    ) -> list[str]:
        kind, identifier = feedback_ref or (None, None)
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(
                """
                WITH refs(kind, id) AS (
                    SELECT feedback_kind, feedback_id FROM copilot_cases WHERE id = %s
                    UNION SELECT %s::text, %s::bigint
                )
                SELECT t.question FROM refs r
                LEFT JOIN feedback f ON r.kind = 'rating' AND f.id = r.id
                LEFT JOIN citation_reports c ON r.kind = 'citation' AND c.id = r.id
                JOIN traces t ON t.id = COALESCE(f.trace_id, c.trace_id)
                WHERE t.question IS NOT NULL
                """, (case_id, kind, identifier)
            )
            return [row[0] for row in await cur.fetchall()]


@dataclass(frozen=True, slots=True)
class CompanionContext:
    active_tab: str
    case_id: int | None = None
    trace_id: int | None = None
    feedback_ref: tuple[str, int] | None = None
    doc_id: str | None = None
    reason: str | None = None

    def public_payload(self) -> dict[str, object]:
        payload: dict[str, object] = {"active_tab": self.active_tab}
        for key in ("case_id", "trace_id", "doc_id", "reason"):
            value = getattr(self, key)
            if value is not None:
                payload[key] = value
        if self.feedback_ref is not None:
            payload["feedback_ref"] = list(self.feedback_ref)
        return _validate_public_context(payload)


def _normalize(text: str) -> str:
    return _WHITESPACE.sub(" ", text).strip().casefold()


def _forbidden_pattern(
    forbidden_texts: Sequence[str], *, windows: bool = True
) -> re.Pattern[str] | None:
    """Gộp mọi trích đoạn cấm thành một regex: khớp cả nguyên cụm lẫn cửa sổ trượt."""
    fragments: list[str] = []
    seen: set[str] = set()
    for text in forbidden_texts:
        if not isinstance(text, str):
            continue
        normalized = _normalize(text)
        if len(normalized) < 4:
            continue
        candidates = [normalized]
        if windows and len(normalized) > _QUESTION_WINDOW_CHARS:
            candidates.extend(
                normalized[start : start + _QUESTION_WINDOW_CHARS]
                for start in range(len(normalized) - _QUESTION_WINDOW_CHARS + 1)
            )
        for candidate in candidates:
            candidate = candidate.strip()
            if len(candidate) < 4 or candidate in seen:
                continue
            seen.add(candidate)
            fragments.append(r"\s+".join(re.escape(token) for token in candidate.split(" ")))
    if not fragments:
        return None
    fragments.sort(key=len, reverse=True)
    return re.compile("|".join(fragments), re.IGNORECASE)


def _scrub_text_with_pattern(text: str, pattern: re.Pattern[str] | None) -> str:
    scrubbed = text
    if pattern is not None:
        scrubbed = pattern.sub(_EXCERPT_REDACTED, scrubbed)
    for token_pattern in _TOKEN_PATTERNS:
        scrubbed = token_pattern.sub(_PII_REDACTED, scrubbed)
    scrubbed = _EMAIL_PATTERN.sub(_PII_REDACTED, scrubbed)
    scrubbed = _PHONE_PATTERN.sub(_PII_REDACTED, scrubbed)
    return scrubbed


def scrub_text(
    text: str, forbidden_texts: Sequence[str] = (), *, windows: bool = True
) -> str:
    """Thay trích đoạn cấm (không phân biệt hoa thường/khoảng trắng) và PII bằng nhãn an toàn.

    `windows=False` chỉ khớp nguyên cụm trích đoạn, dùng cho bản nháp trả về Admin để không
    phá trích dẫn pháp lý vốn trùng một phần với trích đoạn đã duyệt.
    """
    if not isinstance(text, str) or not text:
        return text
    return _scrub_text_with_pattern(text, _forbidden_pattern(forbidden_texts, windows=windows))


def scrub_mapping(
    value: object, forbidden_texts: Sequence[str] = (), *, windows: bool = True
) -> object:
    """Quét đệ quy str/dict/list để xóa trích đoạn cấm và PII trước khi lưu hoặc gửi model."""
    return _scrub_value(value, _forbidden_pattern(forbidden_texts, windows=windows))


def _scrub_value(value: object, pattern: re.Pattern[str] | None) -> object:
    if isinstance(value, str):
        return _scrub_text_with_pattern(value, pattern) if value else value
    if isinstance(value, Mapping):
        return {str(key): _scrub_value(item, pattern) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrub_value(item, pattern) for item in value]
    return value


def scan_text(text: str) -> tuple[str, ...]:
    """Trả các mã vi phạm phát hiện trong `text` (email/SĐT/token), theo thứ tự ổn định."""
    found: list[str] = []
    if _EMAIL_PATTERN.search(text):
        found.append("email_detected")
    if _PHONE_PATTERN.search(text):
        found.append("phone_detected")
    if any(pattern.search(text) for pattern in _TOKEN_PATTERNS):
        found.append("token_detected")
    return tuple(found)


def assert_text_clean(text: str, *, field: str = "text") -> None:
    violations = scan_text(text)
    if violations:
        raise PrivacyViolation(violations[0], field)


def detect_unapproved_question(
    text: str,
    questions: Sequence[str],
    approved_texts: Sequence[str] = (),
) -> bool:
    """Phát hiện câu hỏi thô `traces.question` chưa được duyệt xuất hiện trong `text`."""
    normalized_text = _normalize(text)
    if not normalized_text:
        return False
    approved = [_normalize(item) for item in approved_texts if item and item.strip()]
    for question in questions:
        normalized_question = _normalize(question)
        if len(normalized_question) < 4:
            continue
        if any(normalized_question in item for item in approved):
            continue
        if normalized_question in normalized_text:
            return True
        if len(normalized_question) >= _QUESTION_WINDOW_CHARS:
            for start in range(len(normalized_question) - _QUESTION_WINDOW_CHARS + 1):
                window = normalized_question[start : start + _QUESTION_WINDOW_CHARS]
                if window in normalized_text and not any(window in item for item in approved):
                    return True
    return False


def _scan_public_value(value: object, field: str) -> object:
    if isinstance(value, str):
        assert_text_clean(value, field=field)
        return value
    if isinstance(value, Mapping):
        return {str(key): _scan_public_value(item, f"{field}.{key}") for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scan_public_value(item, f"{field}[{index}]") for index, item in enumerate(value)]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    raise PrivacyViolation("forbidden_context_field", field)


def _validate_public_context(base_context: Mapping[str, object] | None) -> dict[str, object]:
    if base_context is None:
        return {}
    validated: dict[str, object] = {}
    for key, value in base_context.items():
        if key not in PUBLIC_CONTEXT_FIELDS:
            raise PrivacyViolation("forbidden_context_field", str(key))
        validated[key] = _scan_public_value(value, str(key))
    return validated


class PrivacyGuard:
    """Cổng dữ liệu ra ngoài; store được đọc lại ở *mọi* lượt dựng payload."""

    def __init__(self, store: PrivacyStore | None = None) -> None:
        self._store = store

    async def load_active_excerpts(
        self,
        *,
        case_id: int,
        excerpt_ids: Sequence[int] | None = None,
    ) -> list[ApprovedExcerpt]:
        if self._store is None:
            raise PrivacyViolation("excerpt_store_unavailable", "excerpts")
        excerpts = await self._store.active_excerpts(case_id, excerpt_ids)
        # Phòng thủ hai lớp: bỏ ngay cả khi store trả về bản đã thu hồi.
        return [excerpt for excerpt in excerpts if excerpt.revoked_at is None]

    async def _load_excerpts(
        self, *, case_id: int, include_revoked: bool
    ) -> list[ApprovedExcerpt]:
        if self._store is None:
            raise PrivacyViolation("excerpt_store_unavailable", "excerpts")
        reader = getattr(self._store, "all_excerpts", None)
        if callable(reader):
            rows = await reader(case_id, include_revoked=include_revoked)
            return [row for row in rows if isinstance(row, ApprovedExcerpt)]
        # Fake PrivacyStore cũ chỉ có active_excerpts: fallback an toàn, không phá hợp đồng test cũ.
        rows = await self._store.active_excerpts(case_id)
        return [row for row in rows if isinstance(row, ApprovedExcerpt)]

    async def all_excerpt_texts(self, *, case_id: int) -> tuple[str, ...]:
        """Toàn bộ trích đoạn của hồ sơ (kể cả đã thu hồi) để scrub trước khi lưu checkpoint."""
        excerpts = await self._load_excerpts(case_id=case_id, include_revoked=True)
        return tuple(excerpt.redacted_text for excerpt in excerpts if excerpt.redacted_text)

    async def revoked_excerpt_texts(self, *, case_id: int) -> tuple[str, ...]:
        """Chỉ các trích đoạn đã thu hồi để scrub lại lịch sử trước khi gọi LLM."""
        excerpts = await self._load_excerpts(case_id=case_id, include_revoked=True)
        return tuple(
            excerpt.redacted_text
            for excerpt in excerpts
            if excerpt.revoked_at is not None and excerpt.redacted_text
        )

    async def build_llm_public_payload(
        self,
        *,
        case_id: int,
        excerpt_ids: Sequence[int] = (),
        base_context: Mapping[str, object] | None = None,
    ) -> dict[str, object]:
        """Dựng payload LLM công khai, đọc lại DB để loại trích đoạn đã bị thu hồi."""
        context = _validate_public_context(base_context)
        excerpts_payload: list[dict[str, object]] = []
        if excerpt_ids:
            excerpts = await self.load_active_excerpts(case_id=case_id, excerpt_ids=excerpt_ids)
            for excerpt in excerpts:
                assert_text_clean(excerpt.redacted_text, field=f"excerpt:{excerpt.id}")
                excerpts_payload.append(
                    {
                        "excerpt_id": excerpt.id,
                        "source_field": excerpt.source_field,
                        "redacted_text": excerpt.redacted_text,
                    }
                )
        return {"context": context, "excerpts": excerpts_payload}

    async def assert_companion_message_allowed(
        self,
        message: str,
        *,
        case_id: int | None = None,
        trace_id: int | None = None,
        feedback_ref: tuple[str, int] | None = None,
        extra_questions: Sequence[str] = (),
    ) -> None:
        """Chặn tin nhắn Companion chứa PII hoặc câu hỏi thô chưa duyệt."""
        assert_text_clean(message, field="message")
        questions = list(extra_questions)
        approved_texts: list[str] = []
        if trace_id is not None:
            if self._store is None:
                raise PrivacyViolation("trace_store_unavailable", "trace_id")
            question = await self._store.trace_question(trace_id)
            if question:
                questions.append(question)
        if case_id is not None or feedback_ref is not None:
            if self._store is None:
                raise PrivacyViolation("trace_store_unavailable", "case_id")
            questions.extend(await self._store.linked_questions(case_id, feedback_ref))
        if case_id is not None and self._store is not None:
            excerpts = await self.load_active_excerpts(case_id=case_id)
            approved_texts.extend(excerpt.redacted_text for excerpt in excerpts)
        if detect_unapproved_question(message, questions, approved_texts):
            raise PrivacyViolation("unapproved_trace_question", "message")

    async def validate_summary_json(
        self,
        summary: Mapping[str, Any],
        *,
        unapproved_questions: Sequence[str] = (),
        field: str = "summary_json",
    ) -> None:
        """Quét đệ quy nhật ký `summary_json` trước khi lưu; vi phạm thì từ chối ghi."""
        _validate_summary_mapping(summary, unapproved_questions, field)


def _validate_summary_mapping(
    summary: Mapping[str, Any],
    unapproved_questions: Sequence[str],
    field: str,
) -> None:
    for key, value in summary.items():
        key_text = str(key)
        path = f"{field}.{key_text}"
        if key_text.casefold() in _FORBIDDEN_SUMMARY_KEYS:
            raise PrivacyViolation("forbidden_context_field", path)
        _validate_summary_value(value, unapproved_questions, path)


def _validate_summary_value(value: object, unapproved_questions: Sequence[str], field: str) -> None:
    if isinstance(value, str):
        assert_text_clean(value, field=field)
        if detect_unapproved_question(value, unapproved_questions):
            raise PrivacyViolation("unapproved_trace_question", field)
        return
    if isinstance(value, Mapping):
        _validate_summary_mapping(value, unapproved_questions, field)
        return
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _validate_summary_value(item, unapproved_questions, f"{field}[{index}]")
        return
    if value is None or isinstance(value, (bool, int, float)):
        return
    raise PrivacyViolation("forbidden_context_field", field)
