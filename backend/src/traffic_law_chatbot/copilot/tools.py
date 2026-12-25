"""Năm công cụ dùng chung cho Workflow và Agent của Admin AI Copilot (Ticket 04).

Toolbox là biên thực thi duy nhất: mọi tham số đi qua Pydantic trước khi có tác dụng phụ,
mọi URL/hợp đồng tìm kiếm đều bị giới hạn bởi `OfficialSearchService`/`ControlledFetcher`.
Các port repository được tiêm từ Ticket 01/02 khi tích hợp; khi có `pool`, toolbox tự dựng
adapter mỏng gọi đúng repository của các ticket đó (lazy import để tránh phụ thuộc chéo).
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, fields, is_dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from traffic_law_chatbot.copilot.fetcher import ControlledFetcher, FetchResult
from traffic_law_chatbot.copilot.search import (
    OfficialSearchService,
    SearchResponse,
    StructuredSearchQuery,
)

TOOL_NAMES: tuple[str, ...] = (
    "corpus_lookup",
    "inspect_case_context",
    "search_official",
    "fetch_official_doc",
    "submit_draft",
)
MAX_SEARCH_CALLS_PER_CASE = 4
MAX_FETCH_CALLS_PER_CASE = 5
MAX_CORPUS_CHUNKS = 200
MAX_CORPUS_RELATIONS = 500
EVIDENCE_EXCERPT_MAX_CHARS = 8192

_PUBLIC_CASE_FIELDS = frozenset(
    {
        "id",
        "source_kind",
        "schedule_key",
        "feedback_kind",
        "feedback_id",
        "target_doc_id",
        "target_scope_level",
        "target_provision_ref",
        "check_as_of_date",
        "status",
        "due_at",
        "closed_at",
        "created_at",
        "updated_at",
    }
)
_PUBLIC_EXCERPT_FIELDS = frozenset(
    {"id", "source_field", "redacted_text", "approved_at", "revoked_at"}
)
_PUBLIC_EVIDENCE_FIELDS = frozenset(
    {
        "id",
        "case_id",
        "run_id",
        "source_origin",
        "evidence_kind",
        "facts_json",
        "facts",
        "url",
        "final_url",
        "accessed_at",
        "http_status",
        "content_type",
        "sha256",
        "byte_length",
        "storage_relpath",
        "pinned_for_approval",
        "facts_confirmed_by_account_id",
        "facts_confirmed_at",
        "created_at",
    }
)
_DOC_FIELDS = (
    "doc_id",
    "number",
    "type",
    "kind",
    "label",
    "title",
    "issued",
    "effective",
    "status",
    "status_note",
    "loaded",
    "indexed",
    "part_of",
    "consolidates",
    "source",
    "sources",
)
_PROVISION_FIELDS = (
    "doc_id",
    "order",
    "id",
    "kind",
    "address",
    "parent",
    "title",
    "text",
    "chapter",
    "chapter_title",
    "section",
    "section_title",
    "annex_note",
    "indexed",
    "status",
    "status_via",
    "status_inherited_from",
)
_CHUNK_FIELDS = (
    "chunk_id",
    "provision_id",
    "doc_id",
    "kind",
    "part",
    "clause_id",
    "chapter",
    "chapter_title",
    "section",
    "section_title",
    "header",
    "body",
    "text",
    "status",
    "via",
    "repealed_payload",
)
_RELATION_FIELDS = (
    "id",
    "level",
    "kind",
    "source_doc",
    "target_doc",
    "source_id",
    "target_id",
    "span",
    "start",
    "end",
    "detail",
    "origin",
    "resolution",
    "note",
)


def _jsonable(value: Any) -> Any:
    """Chuẩn hóa datetime/date/dataclass/Pydantic thành dữ liệu JSON an toàn."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if is_dataclass(value) and not isinstance(value, type):
        return _jsonable(asdict(value))
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [_jsonable(item) for item in value]
    if isinstance(value, datetime):
        moment = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
        return moment.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return str(value)


def _as_mapping(value: object) -> dict[str, Any]:
    if isinstance(value, BaseModel):
        return _jsonable(value)
    if is_dataclass(value) and not isinstance(value, type):
        return _jsonable(asdict(value))
    if isinstance(value, Mapping):
        return _jsonable(dict(value))
    if hasattr(value, "__dict__"):
        return _jsonable({key: item for key, item in vars(value).items() if not key.startswith("_")})
    return {}


def _except_public(mapping: Mapping[str, Any], fields: frozenset[str] | tuple[str, ...]) -> dict[str, Any]:
    return {key: mapping[key] for key in fields if key in mapping}


class CorpusLookupArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    doc_id: str | None = Field(default=None, min_length=1, max_length=128)
    so_hieu: str | None = Field(default=None, min_length=1, max_length=128)
    provision_id: str | None = Field(default=None, min_length=1, max_length=256)

    @model_validator(mode="after")
    def _require_lookup_key(self) -> CorpusLookupArgs:
        values = [self.doc_id, self.so_hieu, self.provision_id]
        if not any(value is not None and value.strip() for value in values):
            raise ValueError("cần ít nhất doc_id, so_hieu hoặc provision_id")
        if any(value is not None and not value.strip() for value in values):
            raise ValueError("định danh tra cứu không được chỉ có khoảng trắng")
        return self


class InspectCaseContextArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SearchOfficialArgs(StructuredSearchQuery):
    """Cùng schema có cấu trúc với `StructuredSearchQuery`; không có trường truy vấn tự do."""


class FetchOfficialDocArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    url: str = Field(min_length=1, max_length=2048)


class DraftClaimArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    statement: str = ""
    evidence_ids: list[int] = Field(default_factory=list)
    locator: str = ""


class SubmitDraftArgs(BaseModel):
    """Chỉ nhận trường của DraftOutput; không nhận dữ kiện xác minh/giải trình từ model."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    verdict: Literal["verified_no_change", "verified_changed", "triage_only", "unverified"]
    check_as_of_date: date | None = None
    claims: list[DraftClaimArgs] = Field(default_factory=list)
    missing_items: list[str] = Field(default_factory=list)
    proposed_action: str | None = None
    summary: str | None = None
    policy_violations: list[str] = Field(default_factory=list)


class ToolOutcome(BaseModel):
    model_config = ConfigDict(frozen=True)

    tool: str
    ok: bool
    result: dict[str, Any] = Field(default_factory=dict)
    error_code: str | None = None
    detail: str | None = None
    remaining: dict[str, int] = Field(default_factory=dict)


@runtime_checkable
class CorpusLookupPort(Protocol):
    async def lookup(self, args: CorpusLookupArgs) -> dict[str, object] | None: ...


@runtime_checkable
class CaseContextPort(Protocol):
    async def load_context(self, case_id: int) -> dict[str, object] | None: ...
    async def list_approved_excerpts(self, case_id: int) -> Sequence[Mapping[str, object]]: ...
    async def list_evidence_summary(self, case_id: int) -> Sequence[Mapping[str, object]]: ...


@runtime_checkable
class EvidenceWriterPort(Protocol):
    async def create_evidence(
        self, *, case_id: int, run_id: int | None, evidence: Mapping[str, object]
    ) -> int: ...


@runtime_checkable
class DraftPolicyPort(Protocol):
    async def evaluate_draft(
        self, *, case_id: int, draft: Mapping[str, object] | BaseModel
    ) -> Mapping[str, object] | BaseModel: ...


def _validate_args(model_cls: type[Any], args: object | None) -> Any:
    if isinstance(args, model_cls):
        return args
    if args is None:
        return model_cls()
    if isinstance(args, BaseModel):
        return model_cls.model_validate(args.model_dump(mode="python"))
    if isinstance(args, Mapping):
        return model_cls.model_validate(dict(args))
    return model_cls.model_validate(args)


def _validation_message(exc: ValidationError) -> str:
    parts: list[str] = []
    for error in exc.errors():
        location = ".".join(str(item) for item in error.get("loc", ())) or "arguments"
        parts.append(f"{location}: {error.get('msg', 'không hợp lệ')}")
    return "; ".join(parts)[:1000]


class _DbCorpusLookupReader:
    """Adapter đọc corpus chỉ đọc; dùng bảng `documents/provisions/chunks/relations`."""

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def _resolve_doc_id(self, cur: Any, args: CorpusLookupArgs) -> str | None:
        doc_id = args.doc_id.strip() if args.doc_id else None
        so_hieu = args.so_hieu.strip() if args.so_hieu else None
        provision_id = args.provision_id.strip() if args.provision_id else None
        if doc_id is not None:
            await cur.execute("SELECT doc_id FROM documents WHERE doc_id = %s", (doc_id,))
            row = await cur.fetchone()
            if row is None:
                return None
            if so_hieu is not None:
                await cur.execute(
                    """
                    SELECT 1 FROM documents d
                    WHERE d.doc_id = %s AND (
                        d.number = %s OR EXISTS (
                            SELECT 1 FROM doc_aliases a WHERE a.doc_id = d.doc_id AND a.alias = %s
                        )
                    )
                    """,
                    (doc_id, so_hieu, so_hieu),
                )
                if await cur.fetchone() is None:
                    return None
            return doc_id
        if so_hieu is not None:
            await cur.execute(
                "SELECT doc_id FROM documents WHERE number = %s ORDER BY doc_id LIMIT 1",
                (so_hieu,),
            )
            row = await cur.fetchone()
            if row is None:
                await cur.execute(
                    """
                    SELECT doc_id FROM doc_aliases
                    WHERE alias = %s
                    ORDER BY CASE kind WHEN 'number' THEN 0 ELSE 1 END, doc_id
                    LIMIT 1
                    """,
                    (so_hieu,),
                )
                row = await cur.fetchone()
            return str(row["doc_id"]) if row is not None else None
        if provision_id is not None:
            await cur.execute("SELECT doc_id FROM provisions WHERE id = %s", (provision_id,))
            row = await cur.fetchone()
            return str(row["doc_id"]) if row is not None else None
        return None

    async def lookup(self, args: CorpusLookupArgs) -> dict[str, object] | None:
        from psycopg.rows import dict_row

        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            doc_id = await self._resolve_doc_id(cur, args)
            if doc_id is None:
                return None
            await cur.execute(
                """
                SELECT doc_id, number, type, kind, label, title, issued, effective, status,
                       status_note, loaded, "index" AS indexed, part_of, consolidates,
                       source, sources
                FROM documents WHERE doc_id = %s
                """,
                (doc_id,),
            )
            doc_row = await cur.fetchone()
            if doc_row is None:
                return None
            document = _jsonable(_except_public(dict(doc_row), _DOC_FIELDS))
            document["loaded"] = bool(document.get("loaded"))
            document["indexed"] = bool(document.get("indexed"))

            provision_id = args.provision_id.strip() if args.provision_id else None
            provision: dict[str, Any] | None = None
            if provision_id is not None:
                await cur.execute(
                    """
                    SELECT doc_id, "order", id, kind, address, parent, title, text,
                           chapter, chapter_title, section, section_title, annex_note,
                           "index" AS indexed, status, status_via, status_inherited_from
                    FROM provisions WHERE doc_id = %s AND id = %s
                    LIMIT 1
                    """,
                    (doc_id, provision_id),
                )
                row = await cur.fetchone()
                if row is not None:
                    provision = _jsonable(_except_public(dict(row), _PROVISION_FIELDS))

            if provision_id is not None:
                await cur.execute(
                    """
                    SELECT chunk_id, provision_id, doc_id, kind, part, clause_id, chapter,
                           chapter_title, section, section_title, header, body, text, status,
                           via, repealed_payload
                    FROM chunks
                    WHERE doc_id = %s
                      AND (provision_id = %s OR starts_with(provision_id, %s))
                    ORDER BY chunk_id LIMIT %s
                    """,
                    (doc_id, provision_id, f"{provision_id}.", MAX_CORPUS_CHUNKS),
                )
            else:
                await cur.execute(
                    """
                    SELECT chunk_id, provision_id, doc_id, kind, part, clause_id, chapter,
                           chapter_title, section, section_title, header, body, text, status,
                           via, repealed_payload
                    FROM chunks WHERE doc_id = %s
                    ORDER BY chunk_id LIMIT %s
                    """,
                    (doc_id, MAX_CORPUS_CHUNKS),
                )
            chunks = [
                _jsonable(_except_public(dict(row), _CHUNK_FIELDS)) for row in await cur.fetchall()
            ]

            provision_ids = [provision_id] if provision_id else []
            await cur.execute(
                """
                SELECT id, level, kind, source_doc, target_doc, source_id, target_id,
                       span, start, "end", detail, origin, resolution, note
                FROM relations
                WHERE source_doc = %s OR target_doc = %s
                   OR source_id = ANY(%s::text[]) OR target_id = ANY(%s::text[])
                ORDER BY id LIMIT %s
                """,
                (doc_id, doc_id, provision_ids, provision_ids, MAX_CORPUS_RELATIONS),
            )
            relations = [
                _jsonable(_except_public(dict(row), _RELATION_FIELDS)) for row in await cur.fetchall()
            ]

            related_ids: set[str] = set()
            for item in relations:
                for key in ("source_doc", "target_doc"):
                    value = item.get(key)
                    if isinstance(value, str) and value and value != doc_id:
                        related_ids.add(value)
            for key in ("part_of",):
                value = document.get(key)
                if isinstance(value, str) and value and value != doc_id:
                    related_ids.add(value)
            consolidates = document.get("consolidates")
            if isinstance(consolidates, list):
                related_ids.update(
                    item for item in consolidates if isinstance(item, str) and item and item != doc_id
                )
            related_documents: list[dict[str, Any]] = []
            if related_ids:
                await cur.execute(
                    """
                    SELECT doc_id, number, type, kind, label, title, issued, effective, status,
                           status_note, loaded, "index" AS indexed, part_of, consolidates,
                           source, sources
                    FROM documents WHERE doc_id = ANY(%s::text[]) ORDER BY doc_id
                    """,
                    (sorted(related_ids),),
                )
                for row in await cur.fetchall():
                    item = _jsonable(_except_public(dict(row), _DOC_FIELDS))
                    item["loaded"] = bool(item.get("loaded"))
                    item["indexed"] = bool(item.get("indexed"))
                    related_documents.append(item)

        flags = {
            "loaded": bool(document.get("loaded")),
            "indexed": bool(document.get("indexed")),
            "visual_only": any(chunk.get("kind") == "qcvn_visual" for chunk in chunks),
        }
        return {
            "document": document,
            "provision": provision,
            "chunks": chunks,
            "relations": relations,
            "related_documents": related_documents,
            "flags": flags,
        }


class _DbCaseContextRepository:
    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def load_context(self, case_id: int) -> dict[str, object] | None:
        from traffic_law_chatbot.db.copilot_cases import get_case

        record = await get_case(self._pool, case_id)
        return _jsonable(record) if record is not None else None

    async def list_approved_excerpts(self, case_id: int) -> Sequence[Mapping[str, object]]:
        from traffic_law_chatbot.db.copilot_cases import list_excerpts

        records = await list_excerpts(self._pool, case_id=case_id)
        return [
            _jsonable(record)
            for record in records
            if getattr(record, "revoked_at", None) is None
        ]

    async def list_evidence_summary(self, case_id: int) -> Sequence[Mapping[str, object]]:
        from traffic_law_chatbot.db.copilot_evidence import list_evidences

        records = await list_evidences(self._pool, case_id)
        summaries: list[dict[str, Any]] = []
        for record in records:
            mapping = _as_mapping(record)
            summaries.append(
                {
                    "id": mapping.get("id"),
                    "case_id": mapping.get("case_id"),
                    "source_origin": mapping.get("source_origin"),
                    "evidence_kind": mapping.get("evidence_kind"),
                    "facts_json": mapping.get("facts_json") or [],
                    "url": mapping.get("url"),
                    "final_url": mapping.get("final_url"),
                    "accessed_at": mapping.get("accessed_at"),
                    "http_status": mapping.get("http_status"),
                    "content_type": mapping.get("content_type"),
                    "sha256": mapping.get("sha256"),
                    "byte_length": mapping.get("byte_length"),
                    "storage_relpath": mapping.get("storage_relpath"),
                    "pinned_for_approval": mapping.get("pinned_for_approval", False),
                    "facts_confirmed_by_account_id": mapping.get("facts_confirmed_by_account_id"),
                    "facts_confirmed_at": mapping.get("facts_confirmed_at"),
                }
            )
        return summaries


def _to_datetime(value: object) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    return None


def _optional_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


class _DbEvidenceWriter:
    def __init__(self, pool: Any, directory: Path | None) -> None:
        self._directory = directory
        self._pool = pool

    async def create_evidence(
        self, *, case_id: int, run_id: int | None, evidence: Mapping[str, object]
    ) -> int:
        from traffic_law_chatbot.db.copilot_evidence import add_evidence

        raw_facts = evidence.get("facts")
        facts: list[dict[str, Any]] = []
        if raw_facts is not None:
            if not isinstance(raw_facts, Sequence) or isinstance(raw_facts, (str, bytes, bytearray)):
                raise ValueError("facts phải là danh sách đối tượng JSON")
            for item in raw_facts:
                if not isinstance(item, Mapping):
                    raise ValueError("mỗi phần tử facts phải là đối tượng JSON")
                facts.append(dict(item))
        record = await add_evidence(
            self._pool,
            case_id=case_id,
            run_id=run_id,
            source_origin=str(evidence.get("source_origin") or "fetcher"),
            evidence_kind=str(evidence["evidence_kind"]),
            facts=facts,
            url=evidence.get("url") if isinstance(evidence.get("url"), str) else None,
            final_url=evidence.get("final_url") if isinstance(evidence.get("final_url"), str) else None,
            accessed_at=_to_datetime(evidence.get("accessed_at")),
            http_status=_optional_int(evidence.get("http_status")),
            content_type=evidence.get("content_type")
            if isinstance(evidence.get("content_type"), str)
            else None,
            evidence_dir=self._directory,
            content=evidence.get("content") if isinstance(evidence.get("content"), bytes) else None,
            extension=Path(str(evidence["storage_relpath"])).suffix.lstrip(".") or None,
            sha256=evidence.get("sha256") if isinstance(evidence.get("sha256"), str) else None,
            byte_length=_optional_int(evidence.get("byte_length")),
            storage_relpath=evidence.get("storage_relpath")
            if isinstance(evidence.get("storage_relpath"), str)
            else None,
            excerpt_text=evidence.get("excerpt_text")
            if isinstance(evidence.get("excerpt_text"), str)
            else None,
        )
        return int(record.id)


_DRAFT_OUTPUT_KEYS = (
    "verdict",
    "check_as_of_date",
    "claims",
    "missing_items",
    "proposed_action",
    "summary",
)
_DRAFT_CLAIM_KEYS = ("statement", "evidence_ids", "locator")


def _sanitize_draft_for_policy(draft: Mapping[str, object] | BaseModel) -> dict[str, object]:
    """Chỉ giữ trường DraftOutput; tuyệt đối không lấy facts/conflict_resolutions từ model."""
    if isinstance(draft, BaseModel):
        raw = draft.model_dump(mode="python")
    elif isinstance(draft, Mapping):
        raw = dict(draft)
    else:
        raise TypeError("draft phải là mapping hoặc BaseModel")
    sanitized: dict[str, object] = {key: raw[key] for key in _DRAFT_OUTPUT_KEYS if key in raw and key != "claims"}
    if "claims" in raw:
        raw_claims = raw["claims"]
        if not isinstance(raw_claims, Sequence) or isinstance(raw_claims, (str, bytes, bytearray)):
            sanitized["claims"] = raw_claims
        else:
            claims: list[object] = []
            for item in raw_claims:
                if isinstance(item, BaseModel):
                    item_map = item.model_dump(mode="python")
                elif isinstance(item, Mapping):
                    item_map = dict(item)
                else:
                    claims.append(item)
                    continue
                claims.append({key: item_map[key] for key in _DRAFT_CLAIM_KEYS if key in item_map})
            sanitized["claims"] = claims
    return sanitized


class DbDraftPolicy:
    """DraftPolicyPort dùng Ticket 02 `EvidencePolicy` với hồ sơ/bằng chứng DB Ticket 01.

    Không nhận facts hay conflict_resolutions từ nháp/model: mọi dự kiện được đọc lại từ
    `copilot_evidences.facts_json` của đúng hồ sơ.
    """

    def __init__(self, pool: Any) -> None:
        if pool is None:
            raise ValueError("DbDraftPolicy cần AsyncConnectionPool của PostgreSQL")
        self._pool = pool

    async def evaluate_draft(
        self, *, case_id: int, draft: Mapping[str, object] | BaseModel
    ) -> Mapping[str, object] | BaseModel:
        from traffic_law_chatbot.copilot.evidence_policy import evaluate_draft as evaluate_policy_draft
        from traffic_law_chatbot.copilot.types import CaseContext, DraftOutput
        from traffic_law_chatbot.db.copilot_cases import get_case
        from traffic_law_chatbot.db.copilot_evidence import list_evidences

        record = await get_case(self._pool, int(case_id))
        if record is None:
            raise LookupError(f"Không tìm thấy hồ sơ Copilot #{int(case_id)}")
        draft_model = DraftOutput.model_validate(_sanitize_draft_for_policy(draft))
        case_context = CaseContext(
            case_id=record.id,
            target_doc_id=record.target_doc_id,
            target_scope_level=record.target_scope_level or "document",
            target_provision_ref=record.target_provision_ref,
            check_as_of_date=record.check_as_of_date,
            feedback_kind=record.feedback_kind,
        )
        evidences = await list_evidences(self._pool, int(case_id))
        return evaluate_policy_draft(
            draft_model,
            case=case_context,
            evidences=evidences,
            feedback_kind=record.feedback_kind,
        )


class CopilotToolbox:
    """Bộ thực thi 5 công cụ, giới hạn quota theo hồ sơ và ghi bằng chứng qua port."""

    def __init__(
        self,
        *,
        case_id: int,
        run_id: int | None = None,
        pool: Any | None = None,
        corpus_reader: CorpusLookupPort | None = None,
        case_repository: CaseContextPort | None = None,
        evidence_repository: EvidenceWriterPort | None = None,
        search_service: OfficialSearchService,
        fetcher: ControlledFetcher,
        policy: DraftPolicyPort,
        max_search_calls: int = MAX_SEARCH_CALLS_PER_CASE,
        max_fetch_calls: int = MAX_FETCH_CALLS_PER_CASE,
        search_calls_used: int = 0,
        fetch_calls_used: int = 0,
        persist_usage: Callable[[dict[str, int]], Awaitable[None]] | None = None,
    ) -> None:
        if max_search_calls < 0 or max_fetch_calls < 0:
            raise ValueError("giới hạn gọi công cụ không được âm")
        if search_calls_used < 0 or fetch_calls_used < 0:
            raise ValueError("số lượt đã dùng không được âm")
        if search_service is None or fetcher is None or policy is None:
            raise ValueError("thiếu dịch vụ tìm kiếm, fetcher hoặc policy")
        self._case_id = int(case_id)
        self._run_id = run_id
        self._corpus_reader = corpus_reader or (_DbCorpusLookupReader(pool) if pool is not None else None)
        self._case_repository = case_repository or (
            _DbCaseContextRepository(pool) if pool is not None else None
        )
        self._evidence_repository = evidence_repository or (
            _DbEvidenceWriter(pool, getattr(fetcher, 'evidence_dir', None)) if pool is not None else None
        )
        self._search_service = search_service
        self._fetcher = fetcher
        self._policy = policy
        self._max_search_calls = int(max_search_calls)
        self._max_fetch_calls = int(max_fetch_calls)
        self._search_calls_used = int(search_calls_used)
        self._fetch_calls_used = int(fetch_calls_used)
        self._persist_usage = persist_usage

    @property
    def usage(self) -> dict[str, int]:
        return {
            "search_calls": self._search_calls_used,
            "fetch_calls": self._fetch_calls_used,
        }

    @property
    def remaining(self) -> dict[str, int]:
        return {
            "search_calls": max(0, self._max_search_calls - self._search_calls_used),
            "fetch_calls": max(0, self._max_fetch_calls - self._fetch_calls_used),
        }

    def _outcome(
        self,
        tool: str,
        *,
        ok: bool,
        result: Mapping[str, object] | None = None,
        error_code: str | None = None,
        detail: str | None = None,
    ) -> ToolOutcome:
        payload = dict(result or {})
        remaining = self.remaining
        payload.setdefault("remaining", dict(remaining))
        return ToolOutcome(
            tool=tool,
            ok=ok,
            result=_jsonable(payload),
            error_code=error_code,
            detail=detail,
            remaining=remaining,
        )

    def _invalid(
        self, tool: str, exc: ValidationError, *, extra: Mapping[str, object] | None = None
    ) -> ToolOutcome:
        result: dict[str, object] = {"errors": _jsonable(exc.errors(include_url=False))}
        if extra:
            result.update(extra)
        return self._outcome(
            tool,
            ok=False,
            result=result,
            error_code="invalid_arguments",
            detail=_validation_message(exc),
        )

    async def call(
        self,
        tool_name: str,
        arguments: Mapping[str, object] | str | BaseModel | None = None,
    ) -> ToolOutcome:
        name = str(tool_name)
        if name not in TOOL_NAMES:
            return self._outcome(
                name,
                ok=False,
                result={"error": "unknown_tool"},
                error_code="unknown_tool",
                detail=f"Công cụ không được hỗ trợ: {name}",
            )
        if arguments is None:
            parsed: object = {}
        elif isinstance(arguments, str):
            try:
                parsed = json.loads(arguments)
            except (ValueError, TypeError):
                return self._outcome(
                    name,
                    ok=False,
                    result={"error": "invalid_json"},
                    error_code="invalid_arguments",
                    detail="Tham số công cụ phải là JSON hợp lệ.",
                )
            if not isinstance(parsed, Mapping):
                return self._outcome(
                    name,
                    ok=False,
                    result={"error": "invalid_json"},
                    error_code="invalid_arguments",
                    detail="Tham số công cụ phải là đối tượng JSON.",
                )
        elif isinstance(arguments, Mapping | BaseModel):
            parsed = arguments
        else:
            return self._outcome(
                name,
                ok=False,
                result={"error": "invalid_arguments"},
                error_code="invalid_arguments",
                detail="Tham số công cụ phải là đối tượng.",
            )
        handlers = {
            "corpus_lookup": self.corpus_lookup,
            "inspect_case_context": self.inspect_case_context,
            "search_official": self.search_official,
            "fetch_official_doc": self.fetch_official_doc,
            "submit_draft": self.submit_draft,
        }
        return await handlers[name](parsed)  # type: ignore[arg-type]

    async def corpus_lookup(self, args: CorpusLookupArgs | Mapping[str, object]) -> ToolOutcome:
        try:
            parsed = _validate_args(CorpusLookupArgs, args)
        except ValidationError as exc:
            return self._invalid("corpus_lookup", exc)
        if self._corpus_reader is None:
            return self._outcome(
                "corpus_lookup",
                ok=False,
                result={},
                error_code="corpus_unavailable",
                detail="Chưa cấu hình nguồn đọc corpus.",
            )
        try:
            found = await self._corpus_reader.lookup(parsed)
        except Exception:
            return self._outcome(
                "corpus_lookup",
                ok=False,
                result={},
                error_code="corpus_lookup_failed",
                detail="Không tra cứu được corpus.",
            )
        if found is None:
            return self._outcome(
                "corpus_lookup",
                ok=False,
                result={"document": None},
                error_code="not_found",
                detail="Không tìm thấy văn bản hoặc điều khoản trong corpus.",
            )
        return self._outcome("corpus_lookup", ok=True, result=found)

    async def inspect_case_context(
        self, args: InspectCaseContextArgs | Mapping[str, object] | None = None
    ) -> ToolOutcome:
        try:
            _validate_args(InspectCaseContextArgs, args)
        except ValidationError as exc:
            return self._invalid("inspect_case_context", exc)
        if self._case_repository is None:
            return self._outcome(
                "inspect_case_context",
                ok=False,
                result={},
                error_code="case_context_unavailable",
                detail="Chưa cấu hình nguồn đọc hồ sơ.",
            )
        try:
            context = await self._case_repository.load_context(self._case_id)
            if context is None:
                return self._outcome(
                    "inspect_case_context",
                    ok=False,
                    result={"case": None, "approved_excerpts": [], "evidences": []},
                    error_code="case_not_found",
                    detail="Không tìm thấy hồ sơ.",
                )
            excerpts_raw = await self._case_repository.list_approved_excerpts(self._case_id)
            evidences_raw = await self._case_repository.list_evidence_summary(self._case_id)
        except Exception:
            return self._outcome(
                "inspect_case_context",
                ok=False,
                result={"case": None, "approved_excerpts": [], "evidences": []},
                error_code="case_context_failed",
                detail="Không đọc được ngữ cảnh hồ sơ.",
            )
        case = _except_public(_as_mapping(context), _PUBLIC_CASE_FIELDS)
        excerpts: list[dict[str, Any]] = []
        for item in excerpts_raw:
            mapping = _as_mapping(item)
            if mapping.get("revoked_at") is not None:
                continue
            filtered = _except_public(mapping, _PUBLIC_EXCERPT_FIELDS)
            filtered.pop("revoked_at", None)
            excerpts.append(filtered)
        evidences: list[dict[str, Any]] = []
        for item in evidences_raw:
            mapping = _as_mapping(item)
            filtered = _except_public(mapping, _PUBLIC_EVIDENCE_FIELDS)
            facts = filtered.get("facts")
            if not isinstance(facts, list):
                facts = filtered.get("facts_json")
            facts_list = list(facts) if isinstance(facts, list) else []
            filtered["facts"] = facts_list
            filtered["facts_json"] = list(facts_list)
            evidences.append(filtered)
        return self._outcome(
            "inspect_case_context",
            ok=True,
            result={"case": case, "approved_excerpts": excerpts, "evidences": evidences},
        )

    async def search_official(
        self, args: SearchOfficialArgs | Mapping[str, object]
    ) -> ToolOutcome:
        try:
            parsed = _validate_args(SearchOfficialArgs, args)
        except ValidationError as exc:
            return self._invalid("search_official", exc, extra={"results": []})
        if self._search_calls_used >= self._max_search_calls:
            return self._outcome(
                "search_official",
                ok=False,
                result={"results": [], "provider": None, "degraded": True},
                error_code="search_limit_exceeded",
                detail=f"Đã dùng hết {self._max_search_calls} lượt tìm kiếm cho hồ sơ này.",
            )
        self._search_calls_used += 1
        if self._persist_usage:
            await self._persist_usage(self.usage)
        try:
            response = await self._search_service.search_official(
                StructuredSearchQuery.model_validate(parsed.model_dump(mode="python"))
            )
        except Exception:
            return self._outcome(
                "search_official",
                ok=False,
                result={"results": [], "provider": None, "degraded": True},
                error_code="search_failed",
                detail="Dịch vụ tìm kiếm gặp lỗi không xác định.",
            )
        if not isinstance(response, SearchResponse):
            try:
                response = SearchResponse.model_validate(response)
            except Exception:
                return self._outcome(
                    "search_official",
                    ok=False,
                    result={"results": [], "provider": None, "degraded": True},
                    error_code="search_failed",
                    detail="Phản hồi tìm kiếm không hợp lệ.",
                )
        payload = _jsonable(response)
        results = payload.get("results") if isinstance(payload.get("results"), list) else []
        result: dict[str, object] = {
            "provider": payload.get("provider"),
            "results": results,
            "degraded": bool(payload.get("degraded")),
        }
        if response.error_code is not None:
            return self._outcome(
                "search_official",
                ok=False,
                result=result,
                error_code=response.error_code,
                detail=response.detail,
            )
        return self._outcome("search_official", ok=True, result=result)

    async def _write_evidence(
        self,
        *,
        fetch_result: FetchResult,
        evidence_kind: str,
        excerpt_text: str | None,
    ) -> int | None:
        if self._evidence_repository is None:
            return None
        evidence: dict[str, object] = {
            "source_origin": "fetcher",
            "evidence_kind": evidence_kind,
            "facts": [dict(item) for item in fetch_result.facts],
            "url": fetch_result.url,
            "final_url": fetch_result.final_url,
            "accessed_at": fetch_result.accessed_at,
            "http_status": fetch_result.http_status,
            "content_type": fetch_result.content_type,
            "sha256": fetch_result.sha256,
            "byte_length": fetch_result.byte_length,
            "content": fetch_result.content,
            "storage_relpath": fetch_result.storage_relpath,
            "excerpt_text": excerpt_text,
        }
        return await self._evidence_repository.create_evidence(
            case_id=self._case_id, run_id=self._run_id, evidence=evidence
        )

    async def fetch_official_doc(
        self, args: FetchOfficialDocArgs | Mapping[str, object]
    ) -> ToolOutcome:
        try:
            parsed = _validate_args(FetchOfficialDocArgs, args)
        except ValidationError as exc:
            return self._invalid("fetch_official_doc", exc)
        if self._fetch_calls_used >= self._max_fetch_calls:
            return self._outcome(
                "fetch_official_doc",
                ok=False,
                result={"url": parsed.url, "status": "blocked"},
                error_code="fetch_limit_exceeded",
                detail=f"Đã dùng hết {self._max_fetch_calls} lượt tải tài liệu cho hồ sơ này.",
            )
        self._fetch_calls_used += 1
        if self._persist_usage:
            await self._persist_usage(self.usage)
        try:
            fetch_result = await self._fetcher.fetch(parsed.url)
        except Exception:
            return self._outcome(
                "fetch_official_doc",
                ok=False,
                result={"url": parsed.url, "status": "error"},
                error_code="fetch_failed",
                detail="Bộ tải tài liệu gặp lỗi không xác định.",
            )
        if not isinstance(fetch_result, FetchResult):
            try:
                fetch_result = FetchResult(**fetch_result)
            except Exception:
                return self._outcome(
                    "fetch_official_doc",
                    ok=False,
                    result={"url": parsed.url, "status": "error"},
                    error_code="fetch_failed",
                    detail="Phản hồi tải tài liệu không hợp lệ.",
                )
        payload = {
            field.name: _jsonable(getattr(fetch_result, field.name))
            for field in fields(fetch_result) if field.name not in {"text", "content", "wrapped_text"}
        }
        retryable_block = fetch_result.status != "ok" and fetch_result.error_code in {
            "source_blocked_waf",
            "pdf_no_text_layer",
        }
        evidence_id: int | None = None
        evidence_error: str | None = None
        excerpt: str | None = None
        if fetch_result.status == "ok" or retryable_block:
            if fetch_result.status == "ok":
                excerpt = fetch_result.wrapped_text
                if len(excerpt) > EVIDENCE_EXCERPT_MAX_CHARS:
                    closing = "…</untrusted_official_document>"
                    excerpt = excerpt[:EVIDENCE_EXCERPT_MAX_CHARS - len(closing)] + closing
                    payload["truncated"] = True
                payload["wrapped_text"] = excerpt
            else:
                code = fetch_result.error_code or "source_blocked"
                excerpt = f"{code}: {fetch_result.detail}" if fetch_result.detail else code
            evidence_kind = (
                fetch_result.evidence_kind
                if fetch_result.status == "ok"
                else "blocked_or_unreadable"
            )
            try:
                evidence_id = await self._write_evidence(
                    fetch_result=fetch_result, evidence_kind=evidence_kind, excerpt_text=excerpt
                )
            except Exception:
                evidence_error = "evidence_write_failed"
        if evidence_error is not None:
            payload["evidence_error"] = evidence_error
        payload["evidence_id"] = evidence_id
        payload["source_origin"] = "fetcher"
        if excerpt is not None and not fetch_result.ok:
            payload["excerpt_text"] = excerpt
        if fetch_result.status == "blocked" and fetch_result.error_code:
            payload["blocked_reason"] = fetch_result.error_code
        if fetch_result.status == "ok":
            if evidence_error is not None:
                return self._outcome(
                    "fetch_official_doc",
                    ok=False,
                    result=payload,
                    error_code=evidence_error,
                    detail="Không ghi được bằng chứng vào cơ sở dữ liệu; không thể dùng nguồn này để lập nháp.",
                )
            return self._outcome("fetch_official_doc", ok=True, result=payload)
        detail = fetch_result.detail
        if evidence_error is not None:
            detail = f"{detail or ''} (không ghi được bằng chứng)".strip()
        return self._outcome(
            "fetch_official_doc",
            ok=False,
            result=payload,
            error_code=fetch_result.error_code or "fetch_failed",
            detail=detail,
        )

    async def submit_draft(
        self, args: SubmitDraftArgs | Mapping[str, object]
    ) -> ToolOutcome:
        try:
            parsed = _validate_args(SubmitDraftArgs, args)
        except ValidationError as exc:
            return self._invalid("submit_draft", exc)
        draft_input = parsed.model_dump(mode="json")
        try:
            evaluated = self._policy.evaluate_draft(case_id=self._case_id, draft=draft_input)
            if inspect.isawaitable(evaluated):
                evaluated = await evaluated
            result_map = _as_mapping(evaluated)
        except Exception:
            failed_draft = dict(draft_input)
            failed_draft["verdict"] = "unverified"
            failed_draft["policy_violations"] = ["policy_evaluation_failed"]
            return self._outcome(
                "submit_draft",
                ok=False,
                result={
                    "verdict": "unverified",
                    "policy_violations": ["policy_evaluation_failed"],
                    "stored": False,
                    "draft": failed_draft,
                },
                error_code="policy_evaluation_failed",
                detail="Không kiểm tra được chính sách bằng chứng; nháp được hạ về unverified.",
            )
        if not result_map or not isinstance(result_map, dict):
            failed_draft = dict(draft_input)
            failed_draft["verdict"] = "unverified"
            failed_draft["policy_violations"] = ["policy_evaluation_failed"]
            return self._outcome(
                "submit_draft",
                ok=False,
                result={
                    "verdict": "unverified",
                    "policy_violations": ["policy_evaluation_failed"],
                    "stored": False,
                    "draft": failed_draft,
                },
                error_code="policy_evaluation_failed",
                detail="Kết quả kiểm tra chính sách không hợp lệ; nháp được hạ về unverified.",
            )
        raw_violations = result_map.get("policy_violations")
        violations = [str(item) for item in raw_violations] if isinstance(raw_violations, list) else []
        draft_map = result_map.get("draft")
        if isinstance(draft_map, Mapping):
            final_draft = _jsonable(dict(draft_map))
        elif isinstance(draft_map, BaseModel):
            final_draft = _jsonable(draft_map)
        else:
            final_draft = dict(draft_input)
        verdict = result_map.get("verdict") or final_draft.get("verdict") or draft_input["verdict"]
        verdict = str(verdict)
        if verdict not in {"verified_no_change", "verified_changed", "triage_only", "unverified"}:
            verdict = "unverified"
            violations.append("invalid_policy_verdict")
        allowed = result_map.get("allowed")
        if (violations or allowed is False) and verdict in {"verified_no_change", "verified_changed"}:
            verdict = "unverified"
        final_draft["verdict"] = verdict
        final_draft["policy_violations"] = violations
        if "missing_items" in result_map and isinstance(result_map["missing_items"], list):
            final_draft.setdefault("missing_items", list(result_map["missing_items"]))
        return self._outcome(
            "submit_draft",
            ok=True,
            result={
                "verdict": verdict,
                "policy_violations": violations,
                "stored": False,
                "draft": final_draft,
            },
        )


CopilotToolExecutor = CopilotToolbox


def openai_tool_definitions() -> list[dict[str, object]]:
    """Sinh JSON schema cho native tool calling; không có trường truy vấn tự do."""
    specs: tuple[tuple[str, type[BaseModel], str], ...] = (
        (
            "corpus_lookup",
            CorpusLookupArgs,
            "Tra cứu tất định văn bản/điều khoản trong corpus đã nạp (metadata, chunks, quan hệ).",
        ),
        (
            "inspect_case_context",
            InspectCaseContextArgs,
            "Đọc ngữ cảnh hồ sơ đã đóng băng: trường công khai, trích đoạn đã duyệt và bằng chứng.",
        ),
        (
            "search_official",
            SearchOfficialArgs,
            "Tìm kiếm nguồn chính thức bằng truy vấn pháp lý có cấu trúc (không nhận chuỗi tự do).",
        ),
        (
            "fetch_official_doc",
            FetchOfficialDocArgs,
            "Tải tài liệu công khai HTTPS trong allowlist chính thức; vbpl.vn luôn trả source_blocked_waf.",
        ),
        (
            "submit_draft",
            SubmitDraftArgs,
            "Gửi nháp để EvidencePolicy kiểm tra tất định; không nhận dữ kiện xác minh hay giải trình.",
        ),
    )
    definitions: list[dict[str, object]] = []
    for name, model_cls, description in specs:
        definitions.append(
            {
                "type": "function",
                "function": {
                    "name": name,
                    "description": description,
                    "parameters": model_cls.model_json_schema(),
                },
            }
        )
    return definitions
