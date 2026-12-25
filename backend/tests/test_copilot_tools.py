"""Kiểm thử Ticket 04: 5 công cụ Copilot, schema Pydantic, quota và ghi bằng chứng."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime

import pytest
from pydantic import BaseModel

from tests.support import run_with_pool
from traffic_law_chatbot.copilot.fetcher import FetchResult
from traffic_law_chatbot.copilot.search import (
    SearchResponse,
    SearchResult,
    StructuredSearchQuery,
)
from traffic_law_chatbot.copilot.tools import (
    TOOL_NAMES,
    CopilotToolbox,
    CorpusLookupArgs,
    DbDraftPolicy,
    FetchOfficialDocArgs,
    SearchOfficialArgs,
    SubmitDraftArgs,
    openai_tool_definitions,
)


class FakeSearchService:
    def __init__(self, response: SearchResponse | None = None) -> None:
        self.calls: list[StructuredSearchQuery] = []
        self.response = response or SearchResponse(
            provider="tavily",
            results=(
                SearchResult(
                    url="https://congbao.chinhphu.vn/168",
                    title="Nghị định 168",
                    snippet="Trích đoạn",
                    domain="congbao.chinhphu.vn",
                ),
            ),
        )

    async def search_official(self, query: StructuredSearchQuery, *, max_results: int | None = None) -> SearchResponse:
        self.calls.append(query)
        return self.response


class FakeFetcher:
    def __init__(self, result: FetchResult) -> None:
        self.result = result
        self.urls: list[str] = []

    async def fetch(self, url: str) -> FetchResult:
        self.urls.append(url)
        return self.result


class FakeCorpusReader:
    def __init__(self, payload: dict[str, object] | None) -> None:
        self.payload = payload
        self.calls: list[CorpusLookupArgs] = []

    async def lookup(self, args: CorpusLookupArgs) -> dict[str, object] | None:
        self.calls.append(args)
        return self.payload


class FakeCaseRepository:
    async def load_context(self, case_id: int) -> dict[str, object] | None:
        return {
            "id": case_id,
            "source_kind": "feedback",
            "feedback_kind": "rating",
            "feedback_id": 7,
            "target_doc_id": "168/2024/NĐ-CP",
            "target_scope_level": "article",
            "target_provision_ref": "168/2024/NĐ-CP:Điều6",
            "check_as_of_date": date(2025, 1, 1),
            "status": "open",
            "created_at": datetime(2024, 12, 1, tzinfo=UTC),
            "trace_question": "câu hỏi nhạy cảm không được lộ",
            "email": "user@example.com",
        }

    async def list_approved_excerpts(self, case_id: int) -> Sequence[Mapping[str, object]]:
        return [
            {
                "id": 1,
                "source_field": "feedback.reason",
                "redacted_text": "Trích đoạn đã duyệt",
                "approved_at": datetime(2024, 12, 2, tzinfo=UTC),
                "revoked_at": None,
                "approved_by_account_id": 99,
            },
            {
                "id": 2,
                "source_field": "feedback.reason",
                "redacted_text": "Đã thu hồi",
                "approved_at": datetime(2024, 12, 2, tzinfo=UTC),
                "revoked_at": datetime(2024, 12, 3, tzinfo=UTC),
            },
        ]

    async def list_evidence_summary(self, case_id: int) -> Sequence[Mapping[str, object]]:
        return [
            {
                "id": 5,
                "source_origin": "fetcher",
                "evidence_kind": "official_gazette",
                "facts_json": [{"target_doc_id": "100/2019/NĐ-CP", "effect": "repealed"}],
                "url": "https://congbao.chinhphu.vn/100",
                "accessed_at": datetime(2024, 12, 2, tzinfo=UTC),
                "excerpt_text": "nội dung thô không đưa vào context",
                "pinned_for_approval": False,
            }
        ]


class FakeEvidenceWriter:
    def __init__(self) -> None:
        self.created: list[dict[str, object]] = []

    async def create_evidence(
        self, *, case_id: int, run_id: int | None, evidence: Mapping[str, object]
    ) -> int:
        self.created.append({"case_id": case_id, "run_id": run_id, "evidence": dict(evidence)})
        return len(self.created)


class FakePolicy:
    def __init__(self, result: dict[str, object] | None = None, *, raise_error: bool = False) -> None:
        self.calls: list[tuple[int, dict[str, object]]] = []
        self.result = result or {
            "verdict": "verified_changed",
            "policy_violations": [],
        }
        self.raise_error = raise_error

    async def evaluate_draft(self, *, case_id: int, draft: Mapping[str, object] | BaseModel) -> dict[str, object]:
        if self.raise_error:
            raise RuntimeError("policy lỗi")
        payload = draft.model_dump(mode="json") if isinstance(draft, BaseModel) else dict(draft)
        self.calls.append((case_id, payload))
        return dict(self.result)


def _ok_fetch_result(**overrides: object) -> FetchResult:
    base: dict[str, object] = {
        "status": "ok",
        "url": "https://congbao.chinhphu.vn/168",
        "final_url": "https://congbao.chinhphu.vn/168",
        "source_tier": 1,
        "http_status": 200,
        "content_type": "text/html",
        "accessed_at": datetime(2024, 12, 2, tzinfo=UTC),
        "sha256": "a" * 64,
        "byte_length": 123,
        "storage_relpath": f"{'a' * 64}.html",
        "evidence_kind": "official_gazette",
        "text": "Nghị định 100/2019/NĐ-CP bị bãi bỏ từ ngày 01/01/2025.",
        "wrapped_text": "<untrusted_official_document>Nội dung</untrusted_official_document>",
        "facts": (
            {
                "target_doc_id": "100/2019/NĐ-CP",
                "target_scope_level": "document",
                "target_provision_ref": None,
                "locator": "chars:0-20",
                "effect": "repealed",
                "effective_on": "2025-01-01",
                "history_through": None,
                "origin": "extractor",
            },
        ),
    }
    base.update(overrides)
    return FetchResult(**base)


def _toolbox(
    *,
    search: FakeSearchService | None = None,
    fetcher: FakeFetcher | None = None,
    policy: FakePolicy | None = None,
    corpus_reader: FakeCorpusReader | None = None,
    case_repository: FakeCaseRepository | None = None,
    evidence_repository: FakeEvidenceWriter | None = None,
    **overrides: object,
) -> CopilotToolbox:
    return CopilotToolbox(
        case_id=11,
        run_id=22,
        corpus_reader=corpus_reader,
        case_repository=case_repository,
        evidence_repository=evidence_repository,
        search_service=search or FakeSearchService(),
        fetcher=fetcher or FakeFetcher(_ok_fetch_result()),
        policy=policy or FakePolicy(),
        **overrides,
    )


def test_openai_tool_definitions_cover_five_tools_without_free_form_search() -> None:
    definitions = openai_tool_definitions()
    assert [item["function"]["name"] for item in definitions] == list(TOOL_NAMES)
    for item in definitions:
        assert item["type"] == "function"
        parameters = item["function"]["parameters"]
        assert parameters["type"] == "object"
        assert parameters.get("additionalProperties") is False
    search_schema = definitions[2]["function"]["parameters"]
    assert search_schema["required"] == ["intent_topic"]
    assert "query" not in search_schema["properties"]
    assert set(search_schema["properties"]) == {
        "doc_number",
        "doc_type",
        "article_ref",
        "intent_topic",
        "target_domains",
    }
    submit_schema = definitions[4]["function"]["parameters"]
    assert "facts" not in submit_schema["properties"]
    assert "conflict_resolutions" not in submit_schema["properties"]


def test_call_rejects_unknown_tool_invalid_json_and_free_text_search() -> None:
    search = FakeSearchService()
    toolbox = _toolbox(search=search)

    async def run():
        unknown = await toolbox.call("benchmark_eval", {})
        bad_json = await toolbox.call("corpus_lookup", "{không phải json")
        free_text = await toolbox.call("search_official", {"query": "phạt nồng độ cồn"})
        empty_corpus = await toolbox.call("corpus_lookup", {})
        return unknown, bad_json, free_text, empty_corpus

    unknown, bad_json, free_text, empty_corpus = asyncio.run(run())
    assert unknown.error_code == "unknown_tool"
    assert bad_json.error_code == "invalid_arguments"
    assert free_text.error_code == "invalid_arguments"
    assert free_text.ok is False
    assert empty_corpus.error_code == "invalid_arguments"
    assert search.calls == []
    assert isinstance(SearchOfficialArgs, type)
    assert isinstance(FetchOfficialDocArgs, type)


def test_search_and_fetch_quotas_are_enforced_per_case() -> None:
    search = FakeSearchService()
    fetcher = FakeFetcher(_ok_fetch_result())
    evidence = FakeEvidenceWriter()
    toolbox = _toolbox(
        search=search,
        fetcher=fetcher,
        evidence_repository=evidence,
        max_search_calls=2,
        max_fetch_calls=2,
    )

    async def run():
        search_outcomes = [
            await toolbox.call("search_official", {"intent_topic": "hieu_luc"}) for _ in range(3)
        ]
        fetch_outcomes = [
            await toolbox.call("fetch_official_doc", {"url": "https://congbao.chinhphu.vn/168"})
            for _ in range(3)
        ]
        return search_outcomes, fetch_outcomes

    search_outcomes, fetch_outcomes = asyncio.run(run())
    assert [item.ok for item in search_outcomes] == [True, True, False]
    assert search_outcomes[2].error_code == "search_limit_exceeded"
    assert len(search.calls) == 2
    assert search_outcomes[0].result["results"][0]["url"] == "https://congbao.chinhphu.vn/168"
    assert search_outcomes[0].remaining == {"search_calls": 1, "fetch_calls": 2}
    assert [item.ok for item in fetch_outcomes] == [True, True, False]
    assert fetch_outcomes[2].error_code == "fetch_limit_exceeded"
    assert len(fetcher.urls) == 2
    assert toolbox.usage == {"search_calls": 2, "fetch_calls": 2}
    assert len(evidence.created) == 2
    assert evidence.created[0]["case_id"] == 11
    assert evidence.created[0]["run_id"] == 22


def test_fetch_official_doc_stores_deterministic_evidence_and_returns_wrapped_text() -> None:
    fetcher = FakeFetcher(_ok_fetch_result())
    evidence = FakeEvidenceWriter()
    toolbox = _toolbox(fetcher=fetcher, evidence_repository=evidence)
    outcome = asyncio.run(
        toolbox.call("fetch_official_doc", {"url": "https://congbao.chinhphu.vn/168"})
    )
    assert outcome.ok is True
    assert outcome.error_code is None
    assert outcome.result["evidence_id"] == 1
    assert outcome.result["sha256"] == "a" * 64
    assert outcome.result["storage_relpath"] == f"{'a' * 64}.html"
    assert "text" not in outcome.result and "content" not in outcome.result
    assert outcome.result["wrapped_text"].startswith("<untrusted_official_document")
    assert outcome.result["remaining"]["fetch_calls"] == 4
    created = evidence.created[0]["evidence"]
    assert created["source_origin"] == "fetcher"
    assert created["evidence_kind"] == "official_gazette"
    assert created["facts"] == [
        {
            "target_doc_id": "100/2019/NĐ-CP",
            "target_scope_level": "document",
            "target_provision_ref": None,
            "locator": "chars:0-20",
            "effect": "repealed",
            "effective_on": "2025-01-01",
            "history_through": None,
            "origin": "extractor",
        }
    ]
    assert created["sha256"] == "a" * 64
    assert created["storage_relpath"] == f"{'a' * 64}.html"
    assert created["excerpt_text"].startswith("<untrusted_official_document")


def test_fetch_blocked_waf_preserves_error_and_stores_blocked_evidence() -> None:
    blocked = _ok_fetch_result(
        status="blocked",
        final_url="https://vbpl.vn/van-ban/168",
        source_tier=3,
        http_status=None,
        sha256=None,
        byte_length=None,
        storage_relpath=None,
        evidence_kind="blocked_or_unreadable",
        text="",
        wrapped_text="",
        facts=(),
        error_code="source_blocked_waf",
        detail="Nguồn bị WAF chặn truy cập tự động.",
    )
    evidence = FakeEvidenceWriter()
    toolbox = _toolbox(fetcher=FakeFetcher(blocked), evidence_repository=evidence)
    outcome = asyncio.run(
        toolbox.call("fetch_official_doc", {"url": "https://vbpl.vn/van-ban/168"})
    )
    assert outcome.ok is False
    assert outcome.error_code == "source_blocked_waf"
    assert outcome.result["evidence_id"] == 1
    assert outcome.result["evidence_kind"] == "blocked_or_unreadable"
    assert evidence.created[0]["evidence"]["evidence_kind"] == "blocked_or_unreadable"
    assert evidence.created[0]["evidence"]["storage_relpath"] is None


def test_submit_draft_rejects_model_supplied_facts_and_calls_policy() -> None:
    draft = {
        "verdict": "verified_changed",
        "check_as_of_date": "2025-01-01",
        "claims": [
            {
                "statement": "Nghị định 100/2019/NĐ-CP bị bãi bỏ.",
                "evidence_ids": [1],
                "locator": "chars:0-20",
            }
        ],
    }
    policy = FakePolicy({"verdict": "unverified", "policy_violations": ["missing_fact"]})
    toolbox = _toolbox(policy=policy)

    async def run():
        rejected_facts = await toolbox.call("submit_draft", {**draft, "facts": [{"effect": "repealed"}]})
        rejected_conflict = await toolbox.call(
            "submit_draft", {**draft, "conflict_resolutions": []}
        )
        accepted = await toolbox.call("submit_draft", draft)
        return rejected_facts, rejected_conflict, accepted

    rejected_facts, rejected_conflict, accepted = asyncio.run(run())
    assert rejected_facts.error_code == "invalid_arguments"
    assert rejected_conflict.error_code == "invalid_arguments"
    assert policy.calls == [
        (
            11,
            {
                "verdict": "verified_changed",
                "check_as_of_date": "2025-01-01",
                "claims": [
                    {
                        "statement": "Nghị định 100/2019/NĐ-CP bị bãi bỏ.",
                        "evidence_ids": [1],
                        "locator": "chars:0-20",
                    }
                ],
                "missing_items": [],
                "proposed_action": None,
                "summary": None,
                "policy_violations": [],
            },
        )
    ]
    assert accepted.ok is True
    assert accepted.result["verdict"] == "unverified"
    assert accepted.result["policy_violations"] == ["missing_fact"]
    assert accepted.result["stored"] is False
    assert accepted.result["draft"]["verdict"] == "unverified"


def test_submit_draft_fails_closed_when_policy_errors_or_verified_with_violations() -> None:
    policy_error = FakePolicy(raise_error=True)
    error_toolbox = _toolbox(policy=policy_error)
    error_outcome = asyncio.run(
        error_toolbox.call("submit_draft", {"verdict": "verified_changed"})
    )
    assert error_outcome.ok is False
    assert error_outcome.error_code == "policy_evaluation_failed"
    assert error_outcome.result["verdict"] == "unverified"
    assert error_outcome.result["policy_violations"] == ["policy_evaluation_failed"]

    downgrade_policy = FakePolicy({"verdict": "verified_changed", "policy_violations": ["missing_fact"]})
    downgrade_toolbox = _toolbox(policy=downgrade_policy)
    downgraded = asyncio.run(
        downgrade_toolbox.call("submit_draft", {"verdict": "verified_changed"})
    )
    assert downgraded.ok is True
    assert downgraded.result["verdict"] == "unverified"
    assert downgraded.result["policy_violations"] == ["missing_fact"]
    assert SubmitDraftArgs.model_validate({"verdict": "triage_only"}).verdict == "triage_only"


def test_inspect_case_context_returns_only_public_fields_and_active_excerpts() -> None:
    toolbox = _toolbox(case_repository=FakeCaseRepository())
    outcome = asyncio.run(toolbox.call("inspect_case_context", {}))
    assert outcome.ok is True
    case = outcome.result["case"]
    assert case["id"] == 11
    assert case["target_scope_level"] == "article"
    assert case["check_as_of_date"] == "2025-01-01"
    assert "trace_question" not in case
    assert "email" not in case
    excerpts = outcome.result["approved_excerpts"]
    assert [item["id"] for item in excerpts] == [1]
    assert "revoked_at" not in excerpts[0]
    assert "approved_by_account_id" not in excerpts[0]
    evidence = outcome.result["evidences"][0]
    assert evidence["id"] == 5
    assert evidence["facts"] == [{"target_doc_id": "100/2019/NĐ-CP", "effect": "repealed"}]
    assert evidence["facts_json"] == evidence["facts"]
    assert "excerpt_text" not in evidence


def test_corpus_lookup_returns_result_and_not_found() -> None:
    payload = {
        "document": {"doc_id": "168/2024/NĐ-CP"},
        "provision": None,
        "chunks": [],
        "relations": [],
        "related_documents": [],
        "flags": {"loaded": True, "indexed": True, "visual_only": False},
    }
    reader = FakeCorpusReader(payload)
    toolbox = _toolbox(corpus_reader=reader)
    outcome = asyncio.run(
        toolbox.call("corpus_lookup", {"so_hieu": "168/2024/NĐ-CP"})
    )
    assert outcome.ok is True
    assert outcome.result["document"] == {"doc_id": "168/2024/NĐ-CP"}
    assert reader.calls[0].so_hieu == "168/2024/NĐ-CP"

    missing = _toolbox(corpus_reader=FakeCorpusReader(None))
    missing_outcome = asyncio.run(missing.call("corpus_lookup", {"doc_id": "khong-co"}))
    assert missing_outcome.ok is False
    assert missing_outcome.error_code == "not_found"


def test_toolbox_accepts_existing_usage_counters() -> None:
    toolbox = _toolbox(search_calls_used=3, fetch_calls_used=4)
    assert toolbox.usage == {"search_calls": 3, "fetch_calls": 4}
    outcome = asyncio.run(toolbox.call("search_official", {"intent_topic": "hieu_luc"}))
    assert outcome.ok is True
    assert outcome.remaining == {"search_calls": 0, "fetch_calls": 1}
    again = asyncio.run(toolbox.call("search_official", {"intent_topic": "hieu_luc"}))
    assert again.error_code == "search_limit_exceeded"


def test_toolbox_defaults_work_without_optional_ports() -> None:
    # Không có pool/port thì fetch vẫn hoạt động và bỏ qua bước ghi bằng chứng;
    # các thao tác cần đọc hồ sơ/corpus trả lỗi cấu trúc thay vì crash.
    toolbox = _toolbox(case_repository=None, corpus_reader=None, evidence_repository=None)
    inspect_outcome = asyncio.run(toolbox.call("inspect_case_context", {}))
    assert inspect_outcome.error_code == "case_context_unavailable"
    fetch_outcome = asyncio.run(
        toolbox.call("fetch_official_doc", {"url": "https://congbao.chinhphu.vn/168"})
    )
    assert fetch_outcome.ok is True
    assert fetch_outcome.result["evidence_id"] is None

def test_default_corpus_reader_reads_real_corpus_tables(seeded_database: str) -> None:
    async def scenario(pool):
        toolbox = _toolbox(corpus_reader=None, pool=pool)
        return await toolbox.call(
            "corpus_lookup",
            {
                "so_hieu": "168/2024/NĐ-CP",
                "provision_id": "168/2024/NĐ-CP:Điều6",
            },
        )

    outcome = run_with_pool(seeded_database, scenario)
    assert outcome.ok is True
    assert outcome.result["document"]["doc_id"] == "168/2024/NĐ-CP"
    assert outcome.result["document"]["loaded"] is True
    assert outcome.result["provision"]["id"] == "168/2024/NĐ-CP:Điều6"
    assert outcome.result["chunks"]
    assert outcome.result["flags"] == {"loaded": True, "indexed": True, "visual_only": False}
    assert outcome.result["relations"] == []


def test_db_draft_policy_strips_model_facts_and_fails_closed_without_trusted_source(test_database_url: str) -> None:
    async def scenario(pool):
        async with pool.connection() as conn:
            case_id, = await (await conn.execute(
                "INSERT INTO copilot_cases (source_kind, schedule_key, target_doc_id, check_as_of_date) "
                "VALUES ('schedule', 'policy', '100/2019/NĐ-CP', '2025-01-01') RETURNING id"
            )).fetchone()
        result = await DbDraftPolicy(pool).evaluate_draft(case_id=case_id, draft={
            "verdict": "verified_changed", "check_as_of_date": "2025-01-01",
            "claims": [{"statement": "Nhận định", "evidence_ids": [1], "locator": "chars:0-20",
                        "facts": [{"effect": "repealed"}], "verified": True}],
            "missing_items": [], "facts": [{"target_doc_id": "100/2019/NĐ-CP", "effect": "repealed"}],
            "policy_violations": ["forged"],
        })
        assert result.verdict == "unverified"
        assert "missing_change_evidence" in result.policy_violations
        assert "forged" not in result.policy_violations
        assert result.draft.claims[0].model_dump() == {
            "statement": "Nhận định", "evidence_ids": [1], "locator": "chars:0-20",
        }
        assert "facts" not in result.draft.model_dump()

    run_with_pool(test_database_url, scenario)
    with pytest.raises(ValueError):
        DbDraftPolicy(None)
    toolbox = _toolbox(policy=DbDraftPolicy(object()))
    outcome = asyncio.run(toolbox.call("submit_draft", {"verdict": "verified_changed"}))
    assert outcome.ok is False
    assert outcome.error_code == "policy_evaluation_failed"
    assert outcome.result["verdict"] == "unverified"


class _FailingEvidenceWriter:
    async def create_evidence(
        self, *, case_id: int, run_id: int | None, evidence: Mapping[str, object]
    ) -> int:
        raise RuntimeError("insert failed")


def test_fetch_fails_closed_when_evidence_repository_write_fails() -> None:
    toolbox = _toolbox(evidence_repository=_FailingEvidenceWriter())
    outcome = asyncio.run(
        toolbox.call("fetch_official_doc", {"url": "https://congbao.chinhphu.vn/168"})
    )
    assert outcome.ok is False
    assert outcome.error_code == "evidence_write_failed"
    assert outcome.result["evidence_id"] is None
    assert outcome.result["evidence_error"] == "evidence_write_failed"
    assert outcome.result["sha256"] == "a" * 64
