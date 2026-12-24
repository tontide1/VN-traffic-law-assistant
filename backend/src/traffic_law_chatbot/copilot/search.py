"""Tìm nguồn chính thức bằng quota miễn phí (Tavily chính, Exa dự phòng).

Không nhận chuỗi truy vấn tự do từ LLM: `StructuredSearchQuery` chỉ chứa các trường pháp lý
công khai đã validate, backend tự lắp truy vấn và lọc cứng tên miền chính thức. Gặp 402/429
hoặc hết quota miễn phí thì chuyển adapter dự phòng (nếu có khoá), nếu không trả lỗi có cấu
trúc `search_quota_exhausted`; tuyệt đối không chuyển sang gói trả phí.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator

OFFICIAL_SEARCH_DOMAINS: tuple[str, ...] = (
    "congbao.chinhphu.vn",
    "vanban.chinhphu.vn",
    "vanban.bocongan.gov.vn",
    "vbpl.vn",
)
TAVILY_SEARCH_ENDPOINT = "https://api.tavily.com/search"
EXA_SEARCH_ENDPOINT = "https://api.exa.ai/search"
DEFAULT_SEARCH_TIMEOUT_SECONDS = 20.0
DEFAULT_MAX_RESULTS = 5
MAX_RESULTS_LIMIT = 10
MAX_DOC_NUMBER_CHARS = 64
_QUOTA_HTTP_STATUSES = frozenset({402, 429, 432, 433})


class DocType(StrEnum):
    NGHI_DINH = "nghi_dinh"
    THONG_TU = "thong_tu"
    LUAT = "luat"
    NGHI_QUYET = "nghi_quyet"
    QUYET_DINH = "quyet_dinh"
    VBHN = "vbhn"
    QCVN = "qcvn"


class IntentTopic(StrEnum):
    HIEU_LUC = "hieu_luc"
    SUA_DOI_BO_SUNG = "sua_doi_bo_sung"
    BAI_BO = "bai_bo"
    VAN_BAN_HOP_NHAT = "van_ban_hop_nhat"
    CONG_BAO = "cong_bao"


class OfficialDomain(StrEnum):
    CONG_BAO = "congbao.chinhphu.vn"
    VAN_BAN_CP = "vanban.chinhphu.vn"
    BO_CONG_AN = "vanban.bocongan.gov.vn"
    VBPL = "vbpl.vn"


_DOC_TYPE_TERMS: dict[DocType, str] = {
    DocType.NGHI_DINH: "Nghị định",
    DocType.THONG_TU: "Thông tư",
    DocType.LUAT: "Luật",
    DocType.NGHI_QUYET: "Nghị quyết",
    DocType.QUYET_DINH: "Quyết định",
    DocType.VBHN: "Văn bản hợp nhất",
    DocType.QCVN: "Quy chuẩn kỹ thuật quốc gia",
}
_INTENT_TERMS: dict[IntentTopic, str] = {
    IntentTopic.HIEU_LUC: "hiệu lực",
    IntentTopic.SUA_DOI_BO_SUNG: "sửa đổi bổ sung",
    IntentTopic.BAI_BO: "bãi bỏ",
    IntentTopic.VAN_BAN_HOP_NHAT: "văn bản hợp nhất",
    IntentTopic.CONG_BAO: "Công báo",
}


class StructuredSearchQuery(BaseModel):
    """Truy vấn pháp lý công khai có cấu trúc; từ chối mọi trường/chuỗi tự do."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    doc_number: str | None = Field(default=None, max_length=MAX_DOC_NUMBER_CHARS)
    doc_type: DocType | None = None
    article_ref: str | None = Field(default=None, pattern=r"^Điều [0-9]{1,4}[A-Za-z]?$")
    intent_topic: IntentTopic
    target_domains: tuple[OfficialDomain, ...] = tuple(OfficialDomain)

    @field_validator("doc_number", mode="after")
    @classmethod
    def _validate_doc_number(cls, value: str | None) -> str | None:
        if value is None:
            return None
        text = value.strip()
        if not text or text != value or len(text) > MAX_DOC_NUMBER_CHARS:
            raise ValueError("doc_number phải là số hiệu văn bản công khai, không có khoảng trắng")
        if not any(char.isdigit() for char in text):
            raise ValueError("doc_number phải chứa chữ số của số hiệu văn bản")
        if not all(char.isalnum() or char in "./-" for char in text):
            raise ValueError("doc_number chỉ gồm chữ, số và các ký tự . / -")
        return text

    @field_validator("target_domains", mode="after")
    @classmethod
    def _validate_domains(cls, value: tuple[OfficialDomain, ...]) -> tuple[OfficialDomain, ...]:
        unique = tuple(dict.fromkeys(value))
        if not unique:
            raise ValueError("target_domains phải có ít nhất một tên miền chính thức")
        if any(domain not in {OfficialDomain(item) for item in OFFICIAL_SEARCH_DOMAINS} for domain in unique):
            raise ValueError("target_domains phải thuộc allowlist cổng chính thức")
        return unique


# Tên ngắn dùng trong nội bộ/peer; cùng một schema.
SearchQuery = StructuredSearchQuery


def build_public_query(query: StructuredSearchQuery) -> str:
    """Lắp truy vấn tất định từ dữ liệu pháp lý công khai đã validate (không tự do)."""
    parts: list[str] = []
    if query.doc_type is not None:
        parts.append(_DOC_TYPE_TERMS[query.doc_type])
    if query.doc_number is not None:
        parts.append(query.doc_number)
    if query.article_ref is not None:
        parts.append(query.article_ref)
    parts.append(_INTENT_TERMS[query.intent_topic])
    return " ".join(parts)


@dataclass(frozen=True, slots=True)
class SearchRequest:
    """Yêu cầu tìm kiếm đã dựng ở backend, sẵn sàng cho adapter HTTP."""

    query: str
    include_domains: tuple[str, ...]
    max_results: int


class SearchResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    url: str
    title: str
    snippet: str
    domain: str
    score: float | None = None
    published_date: str | None = None


class SearchResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    provider: str | None = None
    results: tuple[SearchResult, ...] = ()
    degraded: bool = False
    error_code: str | None = None
    detail: str | None = None


class SearchQuotaExhausted(RuntimeError):
    """Provider trả 402/429 hoặc báo hết quota miễn phí."""


class SearchProviderError(RuntimeError):
    """Lỗi tạm thời/không khả dụng của provider tìm kiếm."""


@runtime_checkable
class SearchProvider(Protocol):
    name: str

    @property
    def configured(self) -> bool:
        """Có khoá/khả dụng thực tế để gọi hay không."""
        ...

    async def search(
        self,
        request: SearchRequest,
        *,
        timeout_seconds: float = DEFAULT_SEARCH_TIMEOUT_SECONDS,
    ) -> SearchResponse:
        """Thực hiện một lượt tìm kiếm giới hạn trong danh sách tên miền đã yêu cầu."""
        ...


def _api_key_value(api_key: str | object) -> str:
    if api_key is None:
        return ""
    getter = getattr(api_key, "get_secret_value", None)
    if callable(getter):
        return str(getter()).strip()
    return str(api_key).strip()


async def _post_search(
    http_client: httpx.AsyncClient,
    *,
    name: str,
    endpoint: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout_seconds: float,
) -> dict[str, Any]:
    try:
        response = await http_client.post(
            endpoint,
            json=payload,
            headers=headers,
            timeout=timeout_seconds,
        )
    except httpx.TimeoutException as exc:
        raise SearchProviderError("hết thời gian tìm kiếm") from exc
    except httpx.HTTPError as exc:
        raise SearchProviderError(f"lỗi kết nối tìm kiếm ({name})") from exc
    if response.status_code in _QUOTA_HTTP_STATUSES:
        raise SearchQuotaExhausted(f"{name} trả HTTP {response.status_code}")
    if response.status_code >= 400:
        raise SearchProviderError(f"{name} trả HTTP {response.status_code}")
    try:
        data: Any = response.json()
    except ValueError as exc:
        raise SearchProviderError(f"{name} trả dữ liệu không phải JSON") from exc
    if not isinstance(data, dict):
        raise SearchProviderError(f"{name} trả JSON không phải đối tượng")
    return data


def _as_optional_float(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _as_optional_text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


class TavilySearchAdapter:
    """Adapter Tavily miễn phí (chính) trên `httpx.AsyncClient`."""

    name = "tavily"

    def __init__(
        self,
        http_client: httpx.AsyncClient,
        api_key: str | object,
        *,
        endpoint: str = TAVILY_SEARCH_ENDPOINT,
        timeout_seconds: float = DEFAULT_SEARCH_TIMEOUT_SECONDS,
    ) -> None:
        self._http = http_client
        self._api_key = _api_key_value(api_key)
        self._endpoint = endpoint
        self._timeout = timeout_seconds

    @property
    def configured(self) -> bool:
        return bool(self._api_key)

    async def search(
        self,
        request: SearchRequest,
        *,
        timeout_seconds: float | None = None,
    ) -> SearchResponse:
        if not self.configured:
            raise SearchProviderError("chưa cấu hình TAVILY_API_KEY")
        payload: dict[str, Any] = {
            "query": request.query,
            "topic": "general",
            "search_depth": "basic",
            "max_results": request.max_results,
            "include_domains": list(request.include_domains),
            "include_answer": False,
            "include_raw_content": False,
        }
        data = await _post_search(
            self._http,
            name=self.name,
            endpoint=self._endpoint,
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
            },
            payload=payload,
            timeout_seconds=timeout_seconds or self._timeout,
        )
        results: list[SearchResult] = []
        for item in data.get("results") or ():
            if not isinstance(item, Mapping):
                continue
            url = _as_optional_text(item.get("url"))
            if url is None:
                continue
            results.append(
                SearchResult(
                    url=url,
                    title=_as_optional_text(item.get("title")) or "",
                    snippet=_as_optional_text(item.get("content")) or "",
                    domain=(urlsplit(url).hostname or "").lower(),
                    score=_as_optional_float(item.get("score")),
                    published_date=_as_optional_text(item.get("published_date")),
                )
            )
        return SearchResponse(provider=self.name, results=tuple(results[: request.max_results]))


class ExaSearchAdapter:
    """Adapter Exa miễn phí (dự phòng) trên `httpx.AsyncClient`."""

    name = "exa"

    def __init__(
        self,
        http_client: httpx.AsyncClient,
        api_key: str | object,
        *,
        endpoint: str = EXA_SEARCH_ENDPOINT,
        timeout_seconds: float = DEFAULT_SEARCH_TIMEOUT_SECONDS,
    ) -> None:
        self._http = http_client
        self._api_key = _api_key_value(api_key)
        self._endpoint = endpoint
        self._timeout = timeout_seconds

    @property
    def configured(self) -> bool:
        return bool(self._api_key)

    async def search(
        self,
        request: SearchRequest,
        *,
        timeout_seconds: float | None = None,
    ) -> SearchResponse:
        if not self.configured:
            raise SearchProviderError("chưa cấu hình EXA_API_KEY")
        payload: dict[str, Any] = {
            "query": request.query,
            "type": "auto",
            "numResults": request.max_results,
            "includeDomains": list(request.include_domains),
            "contents": {"text": {"maxCharacters": 1200}},
        }
        data = await _post_search(
            self._http,
            name=self.name,
            endpoint=self._endpoint,
            headers={"x-api-key": self._api_key, "Content-Type": "application/json"},
            payload=payload,
            timeout_seconds=timeout_seconds or self._timeout,
        )
        results: list[SearchResult] = []
        for item in data.get("results") or ():
            if not isinstance(item, Mapping):
                continue
            url = _as_optional_text(item.get("url"))
            if url is None:
                continue
            results.append(
                SearchResult(
                    url=url,
                    title=_as_optional_text(item.get("title")) or "",
                    snippet=_as_optional_text(item.get("text")) or "",
                    domain=(urlsplit(url).hostname or "").lower(),
                    score=_as_optional_float(item.get("score")),
                    published_date=_as_optional_text(item.get("publishedDate")),
                )
            )
        return SearchResponse(provider=self.name, results=tuple(results[: request.max_results]))


def _allowed_https_url(url: str, allowed_domains: set[str]) -> str | None:
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme.lower() != "https":
        return None
    if parts.username is not None or parts.password is not None:
        return None
    host = (parts.hostname or "").lower()
    if host not in allowed_domains:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    if port not in (None, 443):
        return None
    return url


def _filter_results(
    results: tuple[SearchResult, ...],
    *,
    allowed_domains: tuple[str, ...],
    max_results: int,
) -> tuple[SearchResult, ...]:
    allowed = set(allowed_domains) & set(OFFICIAL_SEARCH_DOMAINS)
    kept: list[SearchResult] = []
    seen: set[str] = set()
    for item in results:
        url = _allowed_https_url(item.url, allowed)
        if url is None or url in seen:
            continue
        seen.add(url)
        kept.append(item.model_copy(update={"url": url, "domain": (urlsplit(url).hostname or "").lower()}))
        if len(kept) >= max_results:
            break
    return tuple(kept)


class OfficialSearchService:
    """Cổng tìm kiếm chính thức: dựng truy vấn có cấu trúc + fallback miễn phí."""

    def __init__(
        self,
        primary: SearchProvider | None,
        fallback: SearchProvider | None = None,
        *,
        max_results: int = DEFAULT_MAX_RESULTS,
    ) -> None:
        if not 1 <= max_results <= MAX_RESULTS_LIMIT:
            raise ValueError(f"max_results phải trong khoảng 1..{MAX_RESULTS_LIMIT}")
        self._primary = primary
        self._fallback = fallback
        self._max_results = max_results

    @property
    def providers(self) -> tuple[SearchProvider, ...]:
        return tuple(item for item in (self._primary, self._fallback) if item is not None)

    def _effective_max_results(self, value: int | None) -> int:
        if value is None:
            return self._max_results
        if not 1 <= value <= MAX_RESULTS_LIMIT:
            raise ValueError(f"max_results phải trong khoảng 1..{MAX_RESULTS_LIMIT}")
        return value

    async def search_official(
        self,
        query: StructuredSearchQuery | Mapping[str, object],
        *,
        max_results: int | None = None,
    ) -> SearchResponse:
        """Chỉ nhận schema Pydantic; trả lỗi cấu trúc nếu hết quota miễn phí."""
        structured = query if isinstance(query, StructuredSearchQuery) else StructuredSearchQuery.model_validate(query)
        limit = self._effective_max_results(max_results)
        request = SearchRequest(
            query=build_public_query(structured),
            include_domains=tuple(domain.value for domain in structured.target_domains),
            max_results=limit,
        )
        attempts: list[SearchProvider] = []
        for provider in self.providers:
            if getattr(provider, "configured", True):
                attempts.append(provider)
        if not attempts:
            return SearchResponse(
                degraded=True,
                error_code="search_unavailable",
                detail="Chưa cấu hình khoá Tavily hoặc Exa miễn phí.",
            )

        quota_hit = False
        last_unavailable = False
        last_provider: str | None = None
        for index, provider in enumerate(attempts):
            last_provider = provider.name
            try:
                response = await provider.search(request)
            except SearchQuotaExhausted:
                quota_hit = True
                last_unavailable = True
                if index == 0:
                    continue
                break
            except (SearchProviderError, httpx.HTTPError, ValueError):
                last_unavailable = True
                if index == 0:
                    continue
                break
            if response.error_code is not None:
                if response.error_code == "search_quota_exhausted":
                    quota_hit = True
                last_unavailable = True
                if index == 0:
                    continue
                break
            filtered = _filter_results(
                response.results,
                allowed_domains=request.include_domains,
                max_results=limit,
            )
            return SearchResponse(
                provider=response.provider or provider.name,
                results=filtered,
                degraded=index > 0,
            )

        if quota_hit:
            return SearchResponse(
                provider=last_provider,
                degraded=True,
                error_code="search_quota_exhausted",
                detail=(
                    "Đã hết quota tìm kiếm miễn phí của Tavily/Exa. "
                    "Không chuyển sang gói trả phí; hãy đối chiếu nguồn Tầng 1 hoặc nhập thủ công."
                ),
            )
        if last_unavailable:
            return SearchResponse(
                provider=last_provider,
                degraded=True,
                error_code="search_unavailable",
                detail="Dịch vụ tìm kiếm miễn phí tạm thời không khả dụng; hãy thử lại hoặc nhập thủ công.",
            )
        return SearchResponse(degraded=True, error_code="search_unavailable", detail="Không có provider khả dụng.")
