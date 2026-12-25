"""Kiểm thử Ticket 04: tìm kiếm miễn phí có cấu trúc và ControlledFetcher 3 tầng (không mạng thật)."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import AsyncIterator, Sequence

import httpx
import pytest
import respx
from pydantic import ValidationError

from tests.support import run_with_pool
from traffic_law_chatbot.copilot.fetcher import (
    MAX_HTML_BYTES,
    ControlledFetcher,
    FetchResult,
    extract_locatable_facts,
)
from traffic_law_chatbot.copilot.search import (
    DocType,
    ExaSearchAdapter,
    IntentTopic,
    OfficialDomain,
    OfficialSearchService,
    StructuredSearchQuery,
    TavilySearchAdapter,
    build_public_query,
)
from traffic_law_chatbot.copilot.tools import CopilotToolbox, DbDraftPolicy

TAVILY_URL = "https://api.tavily.com/search"
EXA_URL = "https://api.exa.ai/search"
PUBLIC_IP = "93.184.216.34"


def _structured_query(**overrides: object) -> StructuredSearchQuery:
    base: dict[str, object] = {
        "doc_number": "168/2024/NĐ-CP",
        "doc_type": DocType.NGHI_DINH,
        "article_ref": "Điều 6",
        "intent_topic": IntentTopic.HIEU_LUC,
    }
    base.update(overrides)
    return StructuredSearchQuery.model_validate(base)


def _service() -> OfficialSearchService:
    client = httpx.AsyncClient()
    return OfficialSearchService(
        TavilySearchAdapter(client, "tavily-test-key"),
        ExaSearchAdapter(client, "exa-test-key"),
    )


def test_structured_query_is_deterministic_and_rejects_free_text() -> None:
    query = _structured_query(target_domains=(OfficialDomain.CONG_BAO, OfficialDomain.VAN_BAN_CP))
    assert build_public_query(query) == "Nghị định 168/2024/NĐ-CP Điều 6 hiệu lực"

    with pytest.raises(ValidationError):
        StructuredSearchQuery.model_validate(
            {"query": "phạt nồng độ cồn", "intent_topic": "hieu_luc"}
        )
    with pytest.raises(ValidationError):
        StructuredSearchQuery.model_validate(
            {"doc_number": "168/2024/NĐ-CP bị bãi bỏ", "intent_topic": "hieu_luc"}
        )
    with pytest.raises(ValidationError):
        StructuredSearchQuery.model_validate(
            {"doc_number": "không có số", "intent_topic": "hieu_luc"}
        )
    with pytest.raises(ValidationError):
        _structured_query(target_domains=())


def test_tavily_429_falls_back_to_exa_and_filters_domains() -> None:
    async def run() -> tuple[object, dict, dict]:
        service = _service()
        with respx.mock(assert_all_called=True) as router:
            tavily_route = router.post(TAVILY_URL).mock(return_value=httpx.Response(429, json={}))
            exa_route = router.post(EXA_URL).mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "results": [
                            {
                                "url": "https://congbao.chinhphu.vn/van-ban/168",
                                "title": "Nghị định 168",
                                "text": "Toàn văn",
                                "score": 0.9,
                                "publishedDate": "2024-12-26",
                            },
                            {
                                "url": "https://evil.example/168",
                                "title": "Giả mạo",
                                "text": "Không được nhận",
                            },
                        ]
                    },
                )
            )
            response = await service.search_official(_structured_query())
        assert tavily_route.called and exa_route.called
        tavily_body = tavily_route.calls[0].request.content.decode()
        exa_body = exa_route.calls[0].request.content.decode()
        return response, {"tavily": tavily_body}, {"exa": exa_body}

    response, tavily, exa = asyncio.run(run())
    assert response.provider == "exa"
    assert response.degraded is True
    assert response.error_code is None
    assert [item.url for item in response.results] == ["https://congbao.chinhphu.vn/van-ban/168"]
    assert "phạt nồng độ cồn" not in tavily["tavily"]
    assert "phạt nồng độ cồn" not in exa["exa"]
    assert "Nghị định 168/2024/NĐ-CP" in exa["exa"]


def test_search_quota_exhausted_does_not_use_paid_plan() -> None:
    async def run():
        service = _service()
        with respx.mock(assert_all_called=True) as router:
            tavily_route = router.post(TAVILY_URL).mock(return_value=httpx.Response(402, json={}))
            exa_route = router.post(EXA_URL).mock(return_value=httpx.Response(429, json={}))
            response = await service.search_official(_structured_query())
        assert tavily_route.call_count == 1
        assert exa_route.call_count == 1
        return response

    response = asyncio.run(run())
    assert response.error_code == "search_quota_exhausted"
    assert response.degraded is True
    assert response.results == ()


def test_search_without_configured_provider_is_unavailable() -> None:
    service = OfficialSearchService(None, None)
    response = asyncio.run(service.search_official(_structured_query()))
    assert response.error_code == "search_unavailable"
    assert response.degraded is True


def test_fetcher_blocks_tier3_vbpl_with_zero_requests(tmp_path) -> None:
    requests = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        return httpx.Response(200, text="không được gọi")

    async def public_resolver(host: str) -> Sequence[str]:
        return (PUBLIC_IP,)

    fetcher = ControlledFetcher(
        httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        evidence_dir=tmp_path,
        resolver=public_resolver,
        sleep=lambda _: asyncio.sleep(0),
    )
    result = asyncio.run(fetcher.fetch("https://vbpl.vn/van-ban/168/2024/NĐ-CP"))
    assert result.status == "blocked"
    assert result.error_code == "source_blocked_waf"
    assert result.evidence_kind == "blocked_or_unreadable"
    assert requests == 0
    assert not list(tmp_path.iterdir())


def _persist(pool_url, fetcher, result):
    async def scenario(pool):
        async with pool.connection() as conn:
            case_id, = await (await conn.execute(
                "INSERT INTO copilot_cases (source_kind, schedule_key) VALUES ('schedule', 'fetch') RETURNING id"
            )).fetchone()

        class Replay:
            evidence_dir = fetcher.evidence_dir

            async def fetch(self, url):
                assert url == result.url
                return result

        tools = CopilotToolbox(case_id=case_id, pool=pool, search_service=object(),
                               fetcher=Replay(), policy=DbDraftPolicy(pool))
        outcome = await tools.call("fetch_official_doc", {"url": result.url})
        assert outcome.result["evidence_id"] is not None
        assert "content" not in outcome.result and "text" not in outcome.result
        context = await tools.call("inspect_case_context", {})
        assert context.ok

    run_with_pool(pool_url, scenario)


def test_fetcher_saves_snapshot_wraps_untrusted_text_and_extracts_locatable_facts(tmp_path, test_database_url) -> None:
    body = (
        "<html><body><h1>Nghị định 168/2024/NĐ-CP</h1>"
        "<p>Nghị định 100/2019/NĐ-CP bị bãi bỏ từ ngày 01/01/2025.</p>"
        "</body></html>"
    ).encode()

    async def public_resolver(host: str) -> Sequence[str]:
        return (PUBLIC_IP,)

    async def fake_sleep(_: float) -> None:
        return None

    with respx.mock(assert_all_called=True) as router:
        router.get("https://congbao.chinhphu.vn/van-ban/168").mock(
            return_value=httpx.Response(200, text=body.decode(), headers={"content-type": "text/html; charset=utf-8"})
        )
        fetcher = ControlledFetcher(
            httpx.AsyncClient(),
            evidence_dir=tmp_path,
            resolver=public_resolver,
            sleep=fake_sleep,
        )
        result = asyncio.run(fetcher.fetch("https://congbao.chinhphu.vn/van-ban/168"))

    assert isinstance(result, FetchResult)
    assert result.ok is True
    assert result.status == "ok"
    assert result.source_tier == 1
    assert result.evidence_kind == "official_gazette"
    digest = hashlib.sha256(body).hexdigest()
    assert result.sha256 == digest
    assert not list(tmp_path.iterdir())
    _persist(test_database_url, fetcher, result)
    snapshot = tmp_path / f"{digest}.html"
    assert snapshot.read_bytes() == body
    assert result.wrapped_text.startswith('<untrusted_official_document url="https://congbao.chinhphu.vn/van-ban/168"')
    assert "<untrusted_official_document" in result.wrapped_text
    assert "</untrusted_official_document>" in result.wrapped_text
    assert "bị bãi bỏ từ ngày 01/01/2025" in result.text
    assert result.facts
    fact = result.facts[0]
    assert fact["target_doc_id"] == "100/2019/NĐ-CP"
    assert fact["effect"] == "repealed"
    assert fact["effective_on"] == "2025-01-01"
    assert fact["locator"].startswith("chars:")
    assert "Nghị định 100/2019/NĐ-CP bị bãi bỏ" in result.text


def test_fetcher_blocks_ssrf_after_redirect_before_connecting(tmp_path) -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(302, headers={"location": "https://vanban.chinhphu.vn/noi-bo"})

    async def resolver(host: str) -> Sequence[str]:
        if host == "vanban.chinhphu.vn":
            return ("127.0.0.1",)
        return (PUBLIC_IP,)

    fetcher = ControlledFetcher(
        httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        evidence_dir=tmp_path,
        resolver=resolver,
        sleep=lambda _: asyncio.sleep(0),
    )
    result = asyncio.run(fetcher.fetch("https://congbao.chinhphu.vn/chuyen-huong"))
    assert result.status == "blocked"
    assert result.error_code == "ssrf_blocked"
    assert requests == ["https://congbao.chinhphu.vn/chuyen-huong"]


def test_fetcher_blocks_non_allowlist_url_and_redirect(tmp_path) -> None:
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(302, headers={"location": "https://evil.example/redirect"})

    async def resolver(host: str) -> Sequence[str]:
        return (PUBLIC_IP,)

    fetcher = ControlledFetcher(
        httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        evidence_dir=tmp_path,
        resolver=resolver,
        sleep=lambda _: asyncio.sleep(0),
    )
    blocked = asyncio.run(fetcher.fetch("http://congbao.chinhphu.vn/khong-https"))
    assert blocked.status == "blocked"
    assert blocked.error_code == "url_not_allowed"
    assert requests == []

    redirected = asyncio.run(fetcher.fetch("https://congbao.chinhphu.vn/redirect-ra-ngoai"))
    assert redirected.status == "blocked"
    assert redirected.error_code == "redirect_not_allowed"
    assert requests == ["https://congbao.chinhphu.vn/redirect-ra-ngoai"]


class _CountingStream(httpx.AsyncByteStream):
    def __init__(self, chunk: bytes, max_chunks: int) -> None:
        self._chunk = chunk
        self._max_chunks = max_chunks
        self.yielded = 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for _ in range(self._max_chunks):
            self.yielded += 1
            yield self._chunk


@pytest.mark.parametrize(("effect", "kind"), [("bị bãi bỏ", "repealing_act"), ("được sửa đổi", "amending_act")])
def test_classifies_locatable_changes(tmp_path, effect, kind) -> None:
    async def scenario():
        async def resolver(host):
            return (PUBLIC_IP,)

        body = f"Nghị định 100/2019/NĐ-CP {effect} từ ngày 01/01/2025."
        transport = httpx.MockTransport(lambda request: httpx.Response(200, text=body,
                                        headers={"content-type": "text/html; charset=utf-8"}))
        async with httpx.AsyncClient(transport=transport) as client:
            result = await ControlledFetcher(client, evidence_dir=tmp_path, resolver=resolver).fetch(
                "https://vanban.chinhphu.vn/change"
            )
            assert result.evidence_kind == kind and result.facts

    asyncio.run(scenario())


def test_fetcher_streams_and_caps_html_at_2mb(tmp_path, test_database_url) -> None:
    chunk = b"a" * 65536

    async def resolver(host: str) -> Sequence[str]:
        return (PUBLIC_IP,)

    async def fake_sleep(_: float) -> None:
        return None

    stream = _CountingStream(chunk, max_chunks=60)
    fetcher = ControlledFetcher(
        httpx.AsyncClient(),
        evidence_dir=tmp_path,
        resolver=resolver,
        sleep=fake_sleep,
    )
    with respx.mock(assert_all_called=True) as router:
        router.get("https://congbao.chinhphu.vn/tai-lieu-lon").mock(
            return_value=httpx.Response(
                200,
                headers={"content-type": "text/html; charset=utf-8"},
                stream=stream,
            )
        )
        result = asyncio.run(fetcher.fetch("https://congbao.chinhphu.vn/tai-lieu-lon"))

    assert result.ok is True
    assert result.truncated is True
    assert result.byte_length == MAX_HTML_BYTES
    assert stream.yielded <= (MAX_HTML_BYTES // len(chunk)) + 2
    _persist(test_database_url, fetcher, result)
    assert len(list(tmp_path.iterdir())) == 1
    saved = next(tmp_path.iterdir())
    assert saved.stat().st_size == MAX_HTML_BYTES


def test_fetcher_pdf_without_text_layer_saves_snapshot_and_blocks(tmp_path, test_database_url) -> None:
    raw_pdf = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF"

    async def resolver(host: str) -> Sequence[str]:
        return (PUBLIC_IP,)

    async def fake_sleep(_: float) -> None:
        return None

    with respx.mock(assert_all_called=True) as router:
        router.get("https://vanban.chinhphu.vn/scan.pdf").mock(
            return_value=httpx.Response(
                200,
                headers={"content-type": "application/pdf"},
                content=raw_pdf,
            )
        )
        fetcher = ControlledFetcher(
            httpx.AsyncClient(),
            evidence_dir=tmp_path,
            resolver=resolver,
            sleep=fake_sleep,
        )
        result = asyncio.run(fetcher.fetch("https://vanban.chinhphu.vn/scan.pdf"))

    assert result.status == "blocked"
    assert result.error_code == "pdf_no_text_layer"
    assert result.evidence_kind == "blocked_or_unreadable"
    digest = hashlib.sha256(raw_pdf).hexdigest()
    assert result.sha256 == digest
    assert result.storage_relpath == f"{digest}.pdf"
    _persist(test_database_url, fetcher, result)
    assert (tmp_path / result.storage_relpath).read_bytes() == raw_pdf


def test_fetcher_tier2_imperva_challenge_is_waf_blocked(tmp_path) -> None:
    async def resolver(host: str) -> Sequence[str]:
        return (PUBLIC_IP,)

    async def fake_sleep(_: float) -> None:
        return None

    with respx.mock(assert_all_called=True) as router:
        router.get("https://vanban.bocongan.gov.vn/van-ban").mock(
            return_value=httpx.Response(
                403,
                headers={"x-iinfo": "1-2-3", "content-type": "text/html"},
                text="<html>Incapsula incident ID 123</html>",
            )
        )
        fetcher = ControlledFetcher(
            httpx.AsyncClient(),
            evidence_dir=tmp_path,
            resolver=resolver,
            sleep=fake_sleep,
        )
        result = asyncio.run(fetcher.fetch("https://vanban.bocongan.gov.vn/van-ban"))

    assert result.status == "blocked"
    assert result.error_code == "source_blocked_waf"
    assert result.source_tier == 2
    assert result.http_status == 403


def test_extract_locatable_facts_requires_explicit_effective_date() -> None:
    assert extract_locatable_facts("Nghị định 168/2024/NĐ-CP có hiệu lực thi hành.") == ()
    facts = extract_locatable_facts("168/2024/NĐ-CP sửa đổi từ ngày 31/02/2025.")
    assert facts == ()
    facts = extract_locatable_facts("168/2024/NĐ-CP sửa đổi từ ngày 15/03/2025.")
    assert len(facts) == 1
    assert facts[0]["effect"] == "amended"
    assert facts[0]["effective_on"] == "2025-03-15"
