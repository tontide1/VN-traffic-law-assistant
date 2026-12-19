"""Công cụ MCP `get_document`: đọc văn bản theo trang, lọc Điều và đọc tiếp dòng dài."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
import secrets
from dataclasses import dataclass
from datetime import date
from typing import Annotated
from zoneinfo import ZoneInfo

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.types import CallToolResult
from pydantic import Field
from starlette.requests import Request

from traffic_law_chatbot.config import Settings
from traffic_law_chatbot.db.budget import today_in_timezone
from traffic_law_chatbot.db.mcp_documents import (
    FutureEffectivityNote,
    McpDocumentHeader,
    McpDocumentRepository,
    McpProvision,
    ProvisionFootnote,
)
from traffic_law_chatbot.mcp.envelope import READ_ONLY_TOOL_ANNOTATIONS, build_tool_result, tool_description
from traffic_law_chatbot.mcp.execution import (
    McpInputError,
    McpToolExecutor,
    McpToolOutcome,
    request_from_context,
)
from traffic_law_chatbot.retrieval.address import format_address
from traffic_law_chatbot.retrieval.footnotes import format_footnote_note
from traffic_law_chatbot.retrieval.text import fold_vietnamese

TOOL_NAME = "get_document"
MAX_GET_DOCUMENT_CONTENT_BYTES = 16 * 1024
MAX_GET_DOCUMENT_STRUCTURED_BYTES = 16 * 1024
MAX_GET_DOCUMENT_LIMIT = 200
DEFAULT_GET_DOCUMENT_LIMIT = 50
MAX_GET_DOCUMENT_OFFSET = 100_000
MAX_DOC_ID_CHARS = 200
MAX_ARTICLE_CHARS = 50
MAX_CURSOR_CHARS = 1024
CURSOR_VERSION = 1
ARTICLE_PARAMETER_PATTERN = re.compile(r"^dieu\s*(\d+[a-z]?)$")
_DEV_CURSOR_KEY = "dev-insecure-mcp-document-cursor"
_PROCESS_CURSOR_FALLBACK_KEY = secrets.token_hex(32)


@dataclass(frozen=True, slots=True)
class CursorPosition:
    """Vị trí đọc tiếp bên trong một dòng: `order` ổn định + độ lệch ký tự trong `text`."""

    order: int
    char_offset: int


@dataclass(frozen=True, slots=True)
class GetDocumentQuery:
    doc_id: str
    article_id: str | None
    offset: int
    limit: int
    cursor: CursorPosition | None

    @property
    def article_label(self) -> str | None:
        if self.article_id is None:
            return None
        return self.article_id.split(":", 1)[1]


@dataclass(frozen=True, slots=True)
class _PageItem:
    row_index: int
    row: McpProvision
    start: int
    end: int
    notes: tuple[str, ...]
    footnotes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _NextState:
    has_more: bool
    next_offset: int | None = None
    order: int | None = None
    char_offset: int = 0


def _cursor_key(settings: Settings) -> bytes:
    base = settings.settings_key.get_secret_value()
    if not base:
        base = _PROCESS_CURSOR_FALLBACK_KEY if settings.cookie_secure else _DEV_CURSOR_KEY
    return hmac.new(base.encode("utf-8"), b"mcp-document-cursor/v1", hashlib.sha256).digest()


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.b64decode(text + padding, altchars=b"-_", validate=True)


def encode_cursor(
    settings: Settings,
    *,
    doc_id: str,
    article_id: str | None,
    order: int,
    char_offset: int,
) -> str:
    """Cursor mờ có HMAC: không lộ vị trí đọc dễ đoán và từ chối mọi sửa đổi/ghép sai văn bản."""
    payload = {"v": CURSOR_VERSION, "d": doc_id, "a": article_id, "o": order, "c": char_offset}
    body = _b64encode(json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True).encode())
    signature = hmac.new(_cursor_key(settings), body.encode("ascii"), hashlib.sha256).digest()
    return f"{body}.{_b64encode(signature)}"


def decode_cursor(settings: Settings, token: str) -> tuple[str, str | None, int, int] | None:
    if not token or len(token) > MAX_CURSOR_CHARS or token.count(".") != 1:
        return None
    body, _, signature_text = token.partition(".")
    try:
        signature = _b64decode(signature_text)
        expected = hmac.new(_cursor_key(settings), body.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(signature, expected):
            return None
        payload = json.loads(_b64decode(body).decode("utf-8"))
    except (ValueError, binascii.Error, UnicodeDecodeError):
        return None
    if not isinstance(payload, dict) or payload.get("v") != CURSOR_VERSION:
        return None
    doc_id = payload.get("d")
    article_id = payload.get("a")
    order = payload.get("o")
    char_offset = payload.get("c")
    if not isinstance(doc_id, str) or (article_id is not None and not isinstance(article_id, str)):
        return None
    if type(order) is not int or order < 0 or type(char_offset) is not int or char_offset < 0:
        return None
    return doc_id, article_id, order, char_offset


def parse_get_document_args(
    settings: Settings,
    *,
    doc_id: str,
    article: str | None,
    offset: int,
    limit: int,
    cursor: str | None,
) -> GetDocumentQuery:
    """Kiểm toàn bộ đầu vào trước admission; lỗi trả `invalid_input` và không tiêu hạn mức."""
    if not isinstance(doc_id, str):
        raise McpInputError("doc_id phải là chuỗi.")
    normalized_doc_id = doc_id.strip()
    if not normalized_doc_id:
        raise McpInputError("doc_id không được rỗng.")
    if len(normalized_doc_id) > MAX_DOC_ID_CHARS:
        raise McpInputError(f"doc_id vượt quá {MAX_DOC_ID_CHARS} ký tự.")
    if any(ord(char) < 32 for char in normalized_doc_id):
        raise McpInputError("doc_id chứa ký tự điều khiển không hợp lệ.")

    article_id: str | None = None
    if article is not None:
        if not isinstance(article, str):
            raise McpInputError("article phải là chuỗi.")
        raw_article = article.strip()
        if not raw_article or len(raw_article) > MAX_ARTICLE_CHARS:
            raise McpInputError(
                f"article không hợp lệ; phải là ID Điều dạng 'Điều 6' hoặc 'Điều6', tối đa {MAX_ARTICLE_CHARS} ký tự."
            )
        match = ARTICLE_PARAMETER_PATTERN.fullmatch(fold_vietnamese(raw_article))
        if match is None:
            raise McpInputError("article phải là ID Điều dạng 'Điều 6' hoặc 'Điều6' (ví dụ: Điều 6, Điều52a).")
        article_id = f"{normalized_doc_id}:Điều{match.group(1)}"

    if type(offset) is not int or offset < 0 or offset > MAX_GET_DOCUMENT_OFFSET:
        raise McpInputError(f"offset phải là số nguyên trong khoảng 0..{MAX_GET_DOCUMENT_OFFSET}.")
    if type(limit) is not int or not 1 <= limit <= MAX_GET_DOCUMENT_LIMIT:
        raise McpInputError(f"limit phải là số nguyên trong khoảng 1..{MAX_GET_DOCUMENT_LIMIT}.")

    cursor_position: CursorPosition | None = None
    if cursor is not None:
        if not isinstance(cursor, str) or not cursor.strip():
            raise McpInputError("cursor không hợp lệ.")
        decoded = decode_cursor(settings, cursor)
        if decoded is None:
            raise McpInputError("cursor không hợp lệ hoặc đã bị thay đổi.")
        cursor_doc_id, cursor_article_id, cursor_order, cursor_char_offset = decoded
        if cursor_doc_id != normalized_doc_id or cursor_article_id != article_id:
            raise McpInputError("cursor không khớp văn bản hoặc Điều đã yêu cầu.")
        cursor_position = CursorPosition(order=cursor_order, char_offset=cursor_char_offset)

    return GetDocumentQuery(
        doc_id=normalized_doc_id,
        article_id=article_id,
        offset=offset,
        limit=limit,
        cursor=cursor_position,
    )


def _missing_reason(found: bool, header: McpDocumentHeader | None, doc_id: str) -> str | None:
    if not found or header is None:
        return f"Không tìm thấy văn bản {doc_id} trong Kho văn bản."
    if header.loaded:
        return None
    note = header.status_note.strip()
    return note or "Văn bản chỉ có metadata, không có thân văn bản trong Kho văn bản."


def _provision_notes(future_rows: list[FutureEffectivityNote], today: date) -> dict[str, tuple[str, ...]]:
    notes: dict[str, list[str]] = {}
    for future in future_rows:
        if future.effective_from <= today:
            continue
        message = future.note.strip() or future.source_doc
        line = f"Hiệu lực từ {future.effective_from.strftime('%d/%m/%Y')}: {message}"
        bucket = notes.setdefault(future.provision_id, [])
        if line not in bucket:
            bucket.append(line)
    return {key: tuple(values) for key, values in notes.items()}


def _provision_footnotes(footnote_rows: list[ProvisionFootnote]) -> dict[str, tuple[str, ...]]:
    notes: dict[str, list[str]] = {}
    for footnote in footnote_rows:
        line = format_footnote_note(text=footnote.text, anchor=footnote.anchor)
        if not line:
            continue
        bucket = notes.setdefault(footnote.provision_id, [])
        if line not in bucket:
            bucket.append(line)
    return {key: tuple(values) for key, values in notes.items()}


def _collect_warnings(
    *,
    query: GetDocumentQuery,
    header: McpDocumentHeader | None,
    found: bool,
    missing_reason: str | None,
    selected: list[_PageItem],
    total: int,
    today: date,
) -> list[str]:
    warnings: list[str] = []
    if not found or header is None:
        warnings.append(f"Không tìm thấy văn bản {query.doc_id} trong Kho văn bản.")
        return warnings
    if not header.loaded:
        warnings.append(f"Văn bản chỉ có metadata, không có thân bài: {missing_reason}")
    if header.status == "repealed":
        warnings.append(f"Văn bản đã bị bãi bỏ: {header.status_note or 'không còn hiệu lực'}")
    elif header.status == "superseded":
        warnings.append(f"Văn bản đã bị thay thế: {header.status_note or 'không còn hiệu lực'}")
    elif header.status == "in-force-amended":
        warnings.append(f"Văn bản đã được sửa đổi, bổ sung: {header.status_note or 'cần đọc kèm văn bản sửa đổi'}")
    if header.effective is not None and header.effective > today:
        warnings.append(
            f"Văn bản có ngày hiệu lực {header.effective.strftime('%d/%m/%Y')} sau ngày nghiệp vụ "
            f"{today.strftime('%d/%m/%Y')}; chưa có hiệu lực tại ngày tra cứu."
        )
    for item in selected:
        for note in item.notes:
            if note not in warnings:
                warnings.append(note)
    repealed_count = sum(1 for item in selected if item.row.status == "bi_bai_bo")
    amended_count = sum(1 for item in selected if item.row.status == "bi_sua_doi")
    if repealed_count:
        warnings.append(f"Có {repealed_count} điều khoản đã bị bãi bỏ trong trang này.")
    if amended_count:
        warnings.append(f"Có {amended_count} điều khoản đã bị sửa đổi trong trang này.")
    if header.loaded and total == 0 and query.article_label:
        warnings.append(
            f"Không tìm thấy điều khoản nào khớp {format_address(query.article_label)} trong văn bản {header.number}."
        )
    return warnings


def _item_payload(item: _PageItem) -> dict[str, object]:
    text = item.row.text[item.start : item.end]
    return {
        "order": item.row.order,
        "id": item.row.id,
        "address": item.row.address,
        "kind": item.row.kind,
        "status": item.row.status,
        "text": text,
        "text_offset": item.start,
        "text_length": len(text),
        "text_total_chars": len(item.row.text),
        "truncated": item.start > 0 or item.end < len(item.row.text),
        "ghi_chu": list(dict.fromkeys([*item.notes, *item.footnotes])),
    }


def _next_state(
    selected: list[_PageItem],
    *,
    rows: list[McpProvision],
    start_index: int,
    initial_char_offset: int,
    total: int,
) -> _NextState:
    if not selected:
        if start_index >= total or not rows:
            return _NextState(has_more=False)
        first = rows[0]
        char_offset = initial_char_offset if 0 <= initial_char_offset < len(first.text) else 0
        return _NextState(has_more=True, next_offset=start_index, order=first.order, char_offset=char_offset)
    last = selected[-1]
    if last.end < len(last.row.text):
        return _NextState(
            has_more=True,
            next_offset=last.row_index,
            order=last.row.order,
            char_offset=last.end,
        )
    next_index = last.row_index + 1
    if next_index >= total:
        return _NextState(has_more=False)
    relative = next_index - start_index
    if relative < 0 or relative >= len(rows):
        return _NextState(has_more=False)
    next_row = rows[relative]
    return _NextState(has_more=True, next_offset=next_index, order=next_row.order, char_offset=0)


def _outcome(
    *,
    settings: Settings,
    query: GetDocumentQuery,
    header: McpDocumentHeader | None,
    found: bool,
    missing_reason: str | None,
    total: int,
    start_index: int,
    selected: list[_PageItem],
    next_state: _NextState,
    today: date,
) -> McpToolOutcome:
    next_cursor: str | None = None
    if next_state.has_more and next_state.order is not None:
        next_cursor = encode_cursor(
            settings,
            doc_id=query.doc_id,
            article_id=query.article_id,
            order=next_state.order,
            char_offset=next_state.char_offset,
        )
    next_offset = next_state.next_offset if next_cursor is not None else None
    document = (
        {
            "doc_id": header.doc_id,
            "so_hieu": header.number,
            "ten": header.title,
            "trang_thai": header.status,
            "loaded": header.loaded,
            "ghi_chu": header.status_note,
            "ngay_hieu_luc": header.effective.isoformat() if header.effective else None,
        }
        if header is not None
        else None
    )
    warnings = _collect_warnings(
        query=query,
        header=header,
        found=found,
        missing_reason=missing_reason,
        selected=selected,
        total=total,
        today=today,
    )
    payload: dict[str, object] = {
        "found": found,
        "document": document,
        "loaded": header.loaded if header is not None else False,
        "ly_do_thieu_than": missing_reason,
        "article": query.article_label,
        "offset": start_index,
        "limit": query.limit,
        "total": total,
        "returned": len(selected),
        "provisions": [_item_payload(item) for item in selected],
        "next_offset": next_offset,
        "next_cursor": next_cursor,
        "has_more": next_cursor is not None,
    }
    content = _render_content(
        query=query,
        header=header,
        found=found,
        missing_reason=missing_reason,
        total=total,
        start_index=start_index,
        selected=selected,
        next_offset=next_offset,
        next_cursor=next_cursor,
    )
    return McpToolOutcome(payload=payload, content=content, warnings=tuple(warnings))


def _render_content(
    *,
    query: GetDocumentQuery,
    header: McpDocumentHeader | None,
    found: bool,
    missing_reason: str | None,
    total: int,
    start_index: int,
    selected: list[_PageItem],
    next_offset: int | None,
    next_cursor: str | None,
) -> str:
    if not found or header is None:
        return missing_reason or f"Không tìm thấy văn bản {query.doc_id} trong Kho văn bản."
    lines = [f"Văn bản {header.number} ({header.doc_id})"]
    if header.title:
        lines.append(f"Tên: {header.title}")
    effective = header.effective.isoformat() if header.effective else "không có"
    lines.append(f"Trạng thái: {header.status} | loaded: {str(header.loaded).lower()} | ngày hiệu lực: {effective}")
    if header.status_note:
        lines.append(f"Ghi chú: {header.status_note}")
    if missing_reason:
        lines.append(f"Lý do thiếu thân: {missing_reason}")
    if query.article_label:
        lines.append(f"Lọc theo: {format_address(query.article_label)}")
    lines.append(f"Trang: offset={start_index}, limit={query.limit}, total={total}, trả về={len(selected)}")
    if not selected:
        lines.append("Không có điều khoản nào trong trang này.")
    for item in selected:
        row = item.row
        label = row.address or row.id or f"order {row.order}"
        partial = item.start > 0 or item.end < len(row.text)
        suffix = (
            f" (text_offset={item.start}, text_length={item.end - item.start}, text_total_chars={len(row.text)})"
            if partial
            else ""
        )
        lines.append(f"- order={row.order} | {label} | kind={row.kind} | status={row.status}{suffix}")
        lines.append(row.text[item.start : item.end])
        for note in item.notes:
            lines.append(f"  Ghi chú hiệu lực: {note}")
        for note in item.footnotes:
            lines.append(f"  {note}")
    if next_cursor is not None:
        lines.append(f"Tiếp theo: next_offset={next_offset}; next_cursor={next_cursor}")
    else:
        lines.append("Đã hết phần nội dung phù hợp (trang cuối).")
    return "\n".join(lines)


def _fits(outcome: McpToolOutcome) -> bool:
    result = build_tool_result(
        tool=TOOL_NAME,
        structured=outcome.payload,
        content=outcome.content,
        warnings=outcome.warnings,
    )
    content_bytes = len(result.content[0].text.encode("utf-8"))
    structured_bytes = len(json.dumps(result.structured_content, ensure_ascii=False).encode("utf-8"))
    return (
        content_bytes <= MAX_GET_DOCUMENT_CONTENT_BYTES
        and structured_bytes <= MAX_GET_DOCUMENT_STRUCTURED_BYTES
    )


def _select_page(
    *,
    settings: Settings,
    query: GetDocumentQuery,
    header: McpDocumentHeader | None,
    rows: list[McpProvision],
    total: int,
    start_index: int,
    initial_char_offset: int,
    notes_by_provision: dict[str, tuple[str, ...]],
    footnotes_by_provision: dict[str, tuple[str, ...]],
    today: date,
) -> tuple[list[_PageItem], _NextState]:
    selected: list[_PageItem] = []

    def build(candidate: list[_PageItem]) -> tuple[_NextState, McpToolOutcome]:
        state = _next_state(
            candidate,
            rows=rows,
            start_index=start_index,
            initial_char_offset=initial_char_offset,
            total=total,
        )
        outcome = _outcome(
            settings=settings,
            query=query,
            header=header,
            found=header is not None,
            missing_reason=_missing_reason(header is not None, header, query.doc_id),
            total=total,
            start_index=start_index,
            selected=candidate,
            next_state=state,
            today=today,
        )
        return state, outcome

    for relative, row in enumerate(rows):
        if len(selected) >= query.limit:
            break
        start_char = initial_char_offset if relative == 0 else 0
        if query.cursor is not None and relative == 0 and row.order != query.cursor.order:
            start_char = 0
        if start_char > len(row.text) or (start_char == len(row.text) and len(row.text) > 0):
            continue
        row_index = start_index + relative
        notes = notes_by_provision.get(row.id or "", ())
        footnotes = footnotes_by_provision.get(row.id or "", ())
        full_item = _PageItem(
            row_index=row_index, row=row, start=start_char, end=len(row.text), notes=notes, footnotes=footnotes
        )
        _, outcome = build([*selected, full_item])
        if _fits(outcome):
            selected = [*selected, full_item]
            continue
        remaining_len = len(row.text) - start_char
        if remaining_len <= 1:
            break
        low, high = 1, remaining_len - 1
        best: int | None = None
        while low <= high:
            mid = (low + high) // 2
            item = _PageItem(
                row_index=row_index, row=row, start=start_char, end=start_char + mid, notes=notes, footnotes=footnotes
            )
            _, candidate_outcome = build([*selected, item])
            if _fits(candidate_outcome):
                best = mid
                low = mid + 1
            else:
                high = mid - 1
        if best is not None:
            item = _PageItem(
                row_index=row_index, row=row, start=start_char, end=start_char + best, notes=notes, footnotes=footnotes
            )
            selected = [*selected, item]
        break

    final_state, _ = build(selected)
    return selected, final_state


async def _get_document(
    request: Request,
    *,
    doc_id: str,
    article: str | None,
    offset: int,
    limit: int,
    cursor: str | None,
) -> McpToolOutcome:
    settings: Settings = request.app.state.settings
    query = parse_get_document_args(
        settings,
        doc_id=doc_id,
        article=article,
        offset=offset,
        limit=limit,
        cursor=cursor,
    )
    repository = McpDocumentRepository(request.app.state.db_pool)
    today = today_in_timezone(request.app.state.clock, ZoneInfo(settings.app_timezone))
    header = await repository.get_header(query.doc_id)
    if header is None:
        return _outcome(
            settings=settings,
            query=query,
            header=None,
            found=False,
            missing_reason=_missing_reason(False, None, query.doc_id),
            total=0,
            start_index=query.offset if query.cursor is None else 0,
            selected=[],
            next_state=_NextState(has_more=False),
            today=today,
        )

    total = await repository.count_provisions(doc_id=query.doc_id, article_id=query.article_id)
    if not header.loaded:
        return _outcome(
            settings=settings,
            query=query,
            header=header,
            found=True,
            missing_reason=_missing_reason(True, header, query.doc_id),
            total=total,
            start_index=query.offset if query.cursor is None else 0,
            selected=[],
            next_state=_NextState(has_more=False),
            today=today,
        )

    initial_char_offset = 0
    if query.cursor is not None:
        start_index = await repository.count_provisions_before(
            doc_id=query.doc_id,
            article_id=query.article_id,
            order=query.cursor.order,
        )
        initial_char_offset = query.cursor.char_offset
        rows = await repository.list_provisions_from_order(
            doc_id=query.doc_id,
            article_id=query.article_id,
            min_order=query.cursor.order,
            limit=query.limit + 1,
        )
    else:
        start_index = query.offset
        rows = await repository.list_provisions_page(
            doc_id=query.doc_id,
            article_id=query.article_id,
            offset=query.offset,
            limit=query.limit + 1,
        )

    provision_ids = [row.id for row in rows if row.id]
    future_rows = await repository.future_effectivity(provision_ids)
    footnote_rows = await repository.footnotes(provision_ids)
    notes_by_provision = _provision_notes(future_rows, today)
    footnotes_by_provision = _provision_footnotes(footnote_rows)
    selected, next_state = _select_page(
        settings=settings,
        query=query,
        header=header,
        rows=rows,
        total=total,
        start_index=start_index,
        initial_char_offset=initial_char_offset,
        notes_by_provision=notes_by_provision,
        footnotes_by_provision=footnotes_by_provision,
        today=today,
    )
    return _outcome(
        settings=settings,
        query=query,
        header=header,
        found=True,
        missing_reason=_missing_reason(True, header, query.doc_id),
        total=total,
        start_index=start_index,
        selected=selected,
        next_state=next_state,
        today=today,
    )


def register_document_tools(server: MCPServer, executor: McpToolExecutor) -> None:
    @server.tool(
        name=TOOL_NAME,
        title="Đọc văn bản theo trang",
        description=tool_description(
            "Đọc nội dung một Văn bản pháp luật theo trang: doc_id, lọc theo Điều chuẩn hoá (Điều 6 khác Điều 60), "
            "offset, limit; trả provisions kèm loaded, lý do thiếu thân, cảnh báo hiệu lực và next_offset/next_cursor "
            "để đọc tiếp khi văn bản hoặc một dòng vượt giới hạn byte (truyền lại cursor cho phần tiếp theo)."
        ),
        annotations=READ_ONLY_TOOL_ANNOTATIONS,
    )
    async def get_document(
        ctx: Context,
        doc_id: Annotated[str, Field(description="ID văn bản trong Kho văn bản, ví dụ 168/2024/NĐ-CP.")],
        article: Annotated[
            str | None,
            Field(description="ID Điều cần lọc, ví dụ 'Điều 6' hoặc 'Điều6'; bỏ trống để đọc toàn văn bản."),
        ] = None,
        offset: Annotated[int, Field(description="Vị trí điều khoản bắt đầu (tính theo số dòng điều khoản).")] = 0,
        limit: Annotated[int, Field(description="Số điều khoản tối đa mỗi trang (1..200).")] = (
            DEFAULT_GET_DOCUMENT_LIMIT
        ),
        cursor: Annotated[
            str | None,
            Field(description="Cursor mờ từ next_cursor của trang trước để đọc tiếp chính xác trong dòng dài."),
        ] = None,
    ) -> CallToolResult:
        def guard() -> None:
            parse_get_document_args(
                request_from_context(ctx).app.state.settings,
                doc_id=doc_id,
                article=article,
                offset=offset,
                limit=limit,
                cursor=cursor,
            )

        return await executor.run(
            tool_name=TOOL_NAME,
            ctx=ctx,
            guard=guard,
            invoke=lambda: _get_document(
                request_from_context(ctx),
                doc_id=doc_id,
                article=article,
                offset=offset,
                limit=limit,
                cursor=cursor,
            ),
        )
