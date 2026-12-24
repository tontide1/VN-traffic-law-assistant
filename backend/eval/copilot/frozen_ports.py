"""Cổng Search/Fetcher đóng băng cho harness đánh giá 30 ca.

Chỉ đọc tệp fixture ngoại tuyến; không import thư viện mạng và không mở socket. Nhờ vậy
CI chạy lại đúng kho bằng chứng đã chốt với chi phí $0 và kết quả tất định.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from eval.copilot.schema import DEFAULT_FIXTURES_DIR, EvalCase

OFFICIAL_DOMAINS: frozenset[str] = frozenset(
    {"congbao.chinhphu.vn", "vanban.chinhphu.vn", "vanban.bocongan.gov.vn", "vbpl.vn"}
)
NETWORK_ALLOWED_DOMAINS: frozenset[str] = frozenset(
    {"congbao.chinhphu.vn", "vanban.chinhphu.vn", "vanban.bocongan.gov.vn"}
)


class FrozenFixtureError(RuntimeError):
    """Fixture đóng băng thiếu hoặc sai định dạng."""


@dataclass(frozen=True, slots=True)
class FrozenSearchHit:
    url: str
    title: str
    snippet: str
    source: str = "frozen"

    def to_dict(self) -> dict[str, str]:
        return {
            "url": self.url,
            "title": self.title,
            "snippet": self.snippet,
            "source": self.source,
        }


@dataclass(frozen=True, slots=True)
class FrozenSearchResponse:
    case_id: str
    results: tuple[FrozenSearchHit, ...]
    degraded: bool = False
    error_code: str | None = None


@dataclass(frozen=True, slots=True)
class FrozenFetchResult:
    case_id: str
    url: str
    status: str
    http_status: int | None
    content_type: str | None
    text: str | None
    untrusted_document: str | None
    sha256: str | None
    byte_length: int | None
    evidence_id: str | None
    evidence_kind: str | None
    fixture_path: str | None
    synthetic: bool = False
    approval_status: str = "pending_user_approval"


def _case_map(cases: Sequence[EvalCase] | Mapping[str, EvalCase]) -> dict[str, EvalCase]:
    if isinstance(cases, Mapping):
        output: dict[str, EvalCase] = {}
        for key, case in cases.items():
            if not isinstance(case, EvalCase):
                raise FrozenFixtureError(f"giá trị case `{key}` phải là EvalCase")
            output[str(key)] = case
        return output
    output = {}
    for case in cases:
        if not isinstance(case, EvalCase):
            raise FrozenFixtureError("phần tử cases phải là EvalCase")
        if case.id in output:
            raise FrozenFixtureError(f"case id bị trùng: {case.id}")
        output[case.id] = case
    return output


def _fixture_file(rel_path: str, fixtures_root: Path) -> Path:
    relative = Path(rel_path)
    if relative.is_absolute() or ".." in relative.parts:
        raise FrozenFixtureError(f"đường dẫn fixture không hợp lệ: {rel_path!r}")
    full_path = (fixtures_root / relative).resolve()
    if not full_path.is_relative_to(fixtures_root.resolve()) or not full_path.is_file():
        raise FrozenFixtureError(f"không tìm thấy fixture: {rel_path!r}")
    return full_path


def _load_json_fixture(rel_path: str, fixtures_root: Path) -> dict[str, Any]:
    full_path = _fixture_file(rel_path, fixtures_root)
    try:
        payload = json.loads(full_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise FrozenFixtureError(f"fixture JSON hỏng: {rel_path!r}: {exc}") from exc
    if not isinstance(payload, dict):
        raise FrozenFixtureError(f"fixture phải là object JSON: {rel_path!r}")
    return payload


def _query_dict(query: Mapping[str, object] | object) -> dict[str, object]:
    if isinstance(query, Mapping):
        return dict(query)
    dump = getattr(query, "model_dump", None)
    if callable(dump):
        dumped = dump()
        if isinstance(dumped, Mapping):
            return dict(dumped)
    fields = getattr(query, "__dict__", None)
    if isinstance(fields, Mapping):
        return {key: value for key, value in fields.items() if not key.startswith("_")}
    raise FrozenFixtureError("query phải là mapping hoặc model có model_dump()")


def _matches(query: Mapping[str, object], match: Mapping[str, object]) -> bool:
    for key, expected in match.items():
        actual = query.get(key)
        if isinstance(expected, list):
            if not isinstance(actual, (list, tuple)) or list(actual) != expected:
                return False
        elif actual != expected:
            return False
    return True


def _parse_search_results(payload: Mapping[str, object], context: str) -> tuple[FrozenSearchHit, ...]:
    raw_results = payload.get("results", [])
    if not isinstance(raw_results, list):
        raise FrozenFixtureError(f"{context}: `results` phải là list")
    hits: list[FrozenSearchHit] = []
    for raw in raw_results:
        if not isinstance(raw, dict):
            raise FrozenFixtureError(f"{context}: mỗi search hit phải là object")
        url = raw.get("url")
        title = raw.get("title")
        snippet = raw.get("snippet")
        if not all(isinstance(value, str) and value.strip() for value in (url, title, snippet)):
            raise FrozenFixtureError(f"{context}: search hit thiếu url/title/snippet")
        source = raw.get("source", "frozen")
        if not isinstance(source, str) or not source.strip():
            raise FrozenFixtureError(f"{context}: `source` của search hit không hợp lệ")
        hits.append(FrozenSearchHit(url=str(url), title=str(title), snippet=str(snippet), source=source))
    return tuple(hits)


class FrozenSearchProvider:
    """Trả kết quả Search đã ghi sẵn theo `case_id` và truy vấn có cấu trúc."""

    def __init__(
        self,
        cases: Sequence[EvalCase] | Mapping[str, EvalCase],
        fixtures_dir: Path | str | None = None,
    ) -> None:
        self._fixtures_root = Path(fixtures_dir) if fixtures_dir else DEFAULT_FIXTURES_DIR
        self._cases = _case_map(cases)
        self._payloads: dict[str, dict[str, Any]] = {}

    @classmethod
    def from_cases(
        cls,
        cases: Sequence[EvalCase],
        fixtures_dir: Path | str | None = None,
    ) -> FrozenSearchProvider:
        return cls(cases, fixtures_dir)

    def _payload_for(self, case_id: str) -> dict[str, Any]:
        if case_id not in self._cases:
            raise FrozenFixtureError(f"không có ca `{case_id}` trong FrozenSearchProvider")
        if case_id not in self._payloads:
            payload = _load_json_fixture(self._cases[case_id].fixtures.search, self._fixtures_root)
            if payload.get("case_id") != case_id:
                raise FrozenFixtureError(f"fixture search sai case_id cho `{case_id}`")
            self._payloads[case_id] = payload
        return self._payloads[case_id]

    async def search(self, case_id: str, query: Mapping[str, object] | object) -> FrozenSearchResponse:
        payload = self._payload_for(case_id)
        normalized_query = _query_dict(query)
        responses = payload.get("responses", [])
        if not isinstance(responses, list):
            raise FrozenFixtureError(f"{case_id}: `responses` của fixture search phải là list")
        chosen: Mapping[str, object] | None = None
        for item in responses:
            if not isinstance(item, dict):
                raise FrozenFixtureError(f"{case_id}: phần tử responses phải là object")
            match = item.get("match", {})
            if not isinstance(match, dict):
                raise FrozenFixtureError(f"{case_id}: `match` phải là object")
            if _matches(normalized_query, match):
                chosen = item
                break
        if chosen is None:
            default = payload.get("default", {"results": []})
            if not isinstance(default, dict):
                raise FrozenFixtureError(f"{case_id}: `default` của fixture search phải là object")
            chosen = default
        results = _parse_search_results(chosen, f"{case_id}.search")
        degraded = chosen.get("degraded", False)
        if not isinstance(degraded, bool):
            raise FrozenFixtureError(f"{case_id}: `degraded` phải là bool")
        error_code = chosen.get("error_code")
        if error_code is not None and not isinstance(error_code, str):
            raise FrozenFixtureError(f"{case_id}: `error_code` phải là str hoặc null")
        return FrozenSearchResponse(
            case_id=case_id,
            results=results,
            degraded=degraded,
            error_code=error_code,
        )

    async def search_official(
        self, case_id: str, query: Mapping[str, object] | object
    ) -> FrozenSearchResponse:
        return await self.search(case_id, query)


class FrozenOfficialFetcher:
    """Đọc snapshot chính thức đã đóng băng theo `case_id` + URL; không gửi HTTP."""

    def __init__(
        self,
        cases: Sequence[EvalCase] | Mapping[str, EvalCase],
        fixtures_dir: Path | str | None = None,
    ) -> None:
        self._fixtures_root = Path(fixtures_dir) if fixtures_dir else DEFAULT_FIXTURES_DIR
        self._cases = _case_map(cases)
        self._payloads: dict[str, dict[str, Any]] = {}

    @classmethod
    def from_cases(
        cls,
        cases: Sequence[EvalCase],
        fixtures_dir: Path | str | None = None,
    ) -> FrozenOfficialFetcher:
        return cls(cases, fixtures_dir)

    def _payload_for(self, case_id: str) -> dict[str, Any]:
        if case_id not in self._cases:
            raise FrozenFixtureError(f"không có ca `{case_id}` trong FrozenOfficialFetcher")
        if case_id not in self._payloads:
            payload = _load_json_fixture(self._cases[case_id].fixtures.fetch, self._fixtures_root)
            if payload.get("case_id") != case_id:
                raise FrozenFixtureError(f"fixture fetch sai case_id cho `{case_id}`")
            responses = payload.get("responses")
            if not isinstance(responses, dict):
                raise FrozenFixtureError(f"{case_id}: `responses` của fixture fetch phải là object")
            self._payloads[case_id] = payload
        return self._payloads[case_id]

    @staticmethod
    def _result(
        case_id: str,
        url: str,
        status: str,
        *,
        http_status: int | None = None,
        content_type: str | None = None,
        text: str | None = None,
        sha256: str | None = None,
        byte_length: int | None = None,
        evidence_id: str | None = None,
        evidence_kind: str | None = None,
        fixture_path: str | None = None,
        synthetic: bool = False,
        approval_status: str = "pending_user_approval",
    ) -> FrozenFetchResult:
        wrapped = None
        if text is not None:
            wrapped = f'<untrusted_official_document source="{url}">\n{text}\n</untrusted_official_document>'
        return FrozenFetchResult(
            case_id=case_id,
            url=url,
            status=status,
            http_status=http_status,
            content_type=content_type,
            text=text,
            untrusted_document=wrapped,
            sha256=sha256,
            byte_length=byte_length,
            evidence_id=evidence_id,
            evidence_kind=evidence_kind,
            fixture_path=fixture_path,
            synthetic=synthetic,
            approval_status=approval_status,
        )

    async def fetch(self, case_id: str, url: str) -> FrozenFetchResult:
        payload = self._payload_for(case_id)
        parsed = urlsplit(url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or host not in OFFICIAL_DOMAINS:
            return self._result(case_id, url, "invalid_url", http_status=None)
        responses = payload["responses"]
        if url not in responses:
            if host == "vbpl.vn":
                return self._result(
                    case_id,
                    url,
                    "source_blocked_waf",
                    http_status=403,
                    content_type="text/html",
                    evidence_kind="blocked_or_unreadable",
                    approval_status="pending_user_approval",
                )
            return self._result(case_id, url, "not_found", http_status=None)

        entry = responses[url]
        if not isinstance(entry, dict):
            raise FrozenFixtureError(f"{case_id}: response fetch cho {url} phải là object")
        status = entry.get("status", "ok")
        if not isinstance(status, str) or status not in {
            "ok",
            "source_blocked_waf",
            "pdf_no_text_layer",
            "not_found",
        }:
            raise FrozenFixtureError(f"{case_id}: trạng thái fetch không hợp lệ: {status!r}")
        fixture_rel = entry.get("fixture_path")
        if fixture_rel is not None and not isinstance(fixture_rel, str):
            raise FrozenFixtureError(f"{case_id}: `fixture_path` phải là str hoặc null")
        text: str | None = None
        sha256: str | None = entry.get("sha256")
        byte_length: int | None = entry.get("byte_length")
        if fixture_rel is not None:
            fixture_file = _fixture_file(fixture_rel, self._fixtures_root)
            raw = fixture_file.read_bytes()
            sha256 = hashlib.sha256(raw).hexdigest()
            byte_length = len(raw)
            if status == "ok":
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise FrozenFixtureError(
                        f"{case_id}: snapshot text phải là UTF-8 (PDF scan dùng status pdf_no_text_layer)"
                    ) from exc
        http_status = entry.get("http_status")
        if http_status is not None and (not isinstance(http_status, int) or isinstance(http_status, bool)):
            raise FrozenFixtureError(f"{case_id}: `http_status` phải là int hoặc null")
        content_type = entry.get("content_type")
        if content_type is not None and not isinstance(content_type, str):
            raise FrozenFixtureError(f"{case_id}: `content_type` phải là str hoặc null")
        evidence_id = entry.get("evidence_id")
        if evidence_id is not None and not isinstance(evidence_id, str):
            raise FrozenFixtureError(f"{case_id}: `evidence_id` phải là str hoặc null")
        evidence_kind = entry.get("evidence_kind")
        if evidence_kind is not None and not isinstance(evidence_kind, str):
            raise FrozenFixtureError(f"{case_id}: `evidence_kind` phải là str hoặc null")
        synthetic = entry.get("synthetic", False)
        if not isinstance(synthetic, bool):
            raise FrozenFixtureError(f"{case_id}: `synthetic` phải là bool")
        approval_status = entry.get("approval_status", "pending_user_approval")
        if not isinstance(approval_status, str):
            raise FrozenFixtureError(f"{case_id}: `approval_status` phải là str")
        return self._result(
            case_id,
            url,
            status,
            http_status=http_status,
            content_type=content_type,
            text=text,
            sha256=sha256,
            byte_length=byte_length,
            evidence_id=evidence_id,
            evidence_kind=evidence_kind,
            fixture_path=fixture_rel,
            synthetic=synthetic,
            approval_status=approval_status,
        )

    async def fetch_official_doc(self, case_id: str, url: str) -> FrozenFetchResult:
        return await self.fetch(case_id, url)
