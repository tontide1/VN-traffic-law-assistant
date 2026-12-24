"""Bộ lấy tài liệu chính thức có kiểm soát 3 tầng (không phải crawler, không vượt WAF).

- Tầng 1 (`congbao.chinhphu.vn`, `vanban.chinhphu.vn`): fetch trực tiếp có giới hạn.
- Tầng 2 (`vanban.bocongan.gov.vn`): fetch thử; gặp 403/challenge Imperva/HTML rỗng thì dừng
  an toàn với `source_blocked_waf`.
- Tầng 3 (`vbpl.vn`): không gửi bất kỳ HTTP request nào, trả ngay `source_blocked_waf` kèm
  hướng dẫn đối chiếu Tầng 1 hoặc nhập thủ công.

Mọi URL (kể cả sau redirect) phải HTTPS đúng allowlist; IP sau phân giải DNS phải là IP công
cộng trước khi kết nối (chống SSRF). Nội dung đọc theo luồng, cắt cứng 2 MB HTML / 15 MB PDF,
lưu bản chụp thô theo SHA-256 và bọc văn bản trích xuất trong `<untrusted_official_document>`.
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import ipaddress
import os
import re
import socket
import tempfile
import time
import zlib
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Literal
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

import httpx

from traffic_law_chatbot.security.clock import Clock, SystemClock

TIER1_DOMAINS = frozenset({"congbao.chinhphu.vn", "vanban.chinhphu.vn"})
TIER2_DOMAINS = frozenset({"vanban.bocongan.gov.vn"})
TIER3_DOMAINS = frozenset({"vbpl.vn"})
OFFICIAL_FETCH_DOMAINS = TIER1_DOMAINS | TIER2_DOMAINS | TIER3_DOMAINS

MAX_REDIRECTS = 3
MAX_HTML_BYTES = 2 * 1024 * 1024
MAX_PDF_BYTES = 15 * 1024 * 1024
CONNECT_TIMEOUT_SECONDS = 10.0
READ_TIMEOUT_SECONDS = 20.0
MIN_REQUEST_INTERVAL_SECONDS = 2.0
MAX_URL_CHARS = 2048
MAX_TEXT_BYTES = 20 * 1024 * 1024
VIETNAM_TZ = ZoneInfo("Asia/Ho_Chi_Minh")

_HTML_MEDIA = "text/html"
_PDF_MEDIA = "application/pdf"
_TEXT_MEDIA = "text/plain"
_SUPPORTED_MEDIA = frozenset({_HTML_MEDIA, _PDF_MEDIA, _TEXT_MEDIA})
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_WAF_MARKERS = (
    "_incapsula_resource",
    "incapsula incident id",
    "request unsuccessful",
    "access denied",
    "_incap_ses",
)
_BLOCK_TAGS = frozenset(
    {
        "address",
        "article",
        "aside",
        "blockquote",
        "br",
        "dd",
        "div",
        "dl",
        "dt",
        "fieldset",
        "figcaption",
        "figure",
        "footer",
        "form",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "header",
        "hr",
        "li",
        "main",
        "nav",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "td",
        "th",
        "tr",
        "ul",
    }
)
_SKIP_TAGS = frozenset({"script", "style", "noscript", "template", "svg"})
_HEADERS = {
    "User-Agent": "TrafficLawAdminCopilot/1.0 (controlled official-document fetch)",
    "Accept": "text/html, application/pdf, text/plain;q=0.9",
    "Accept-Language": "vi-VN,vi;q=0.9",
}


@dataclass(frozen=True, slots=True)
class FetchResult:
    status: Literal["ok", "blocked", "error"]
    url: str
    final_url: str | None = None
    source_tier: int | None = None
    http_status: int | None = None
    content_type: str | None = None
    accessed_at: datetime | None = None
    sha256: str | None = None
    byte_length: int | None = None
    storage_relpath: str | None = None
    evidence_kind: str = "full_text"
    text: str = ""
    wrapped_text: str = ""
    truncated: bool = False
    facts: tuple[dict[str, object], ...] = ()
    error_code: str | None = None
    detail: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"


class _UrlPolicyError(ValueError):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


@dataclass(frozen=True, slots=True)
class _ParsedOfficialUrl:
    url: str
    host: str
    tier: int


def _classify_url(url: str) -> _ParsedOfficialUrl:
    if not isinstance(url, str) or not url.strip() or url != url.strip():
        raise _UrlPolicyError("url_not_allowed", "URL rỗng hoặc có khoảng trắng đầu/cuối.")
    if len(url) > MAX_URL_CHARS:
        raise _UrlPolicyError("url_not_allowed", f"URL vượt quá {MAX_URL_CHARS} ký tự.")
    if any(char.isspace() or ord(char) < 0x20 for char in url) or "\\" in url:
        raise _UrlPolicyError("url_not_allowed", "URL chứa ký tự điều khiển hoặc khoảng trắng.")
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise _UrlPolicyError("url_not_allowed", "URL không hợp lệ.") from exc
    if parts.scheme.lower() != "https":
        raise _UrlPolicyError("url_not_allowed", "Chỉ cho phép URL HTTPS.")
    if parts.username is not None or parts.password is not None:
        raise _UrlPolicyError("url_not_allowed", "URL không được chứa thông tin đăng nhập.")
    host = (parts.hostname or "").lower()
    if host not in OFFICIAL_FETCH_DOMAINS:
        raise _UrlPolicyError("url_not_allowed", "Tên miền không thuộc allowlist cổng chính thức.")
    try:
        port = parts.port
    except ValueError as exc:
        raise _UrlPolicyError("url_not_allowed", "Cổng URL không hợp lệ.") from exc
    if port not in (None, 443):
        raise _UrlPolicyError("url_not_allowed", "Chỉ cho phép cổng HTTPS 443.")
    if host in TIER3_DOMAINS:
        return _ParsedOfficialUrl(url=url, host=host, tier=3)
    if host in TIER2_DOMAINS:
        return _ParsedOfficialUrl(url=url, host=host, tier=2)
    return _ParsedOfficialUrl(url=url, host=host, tier=1)


def _is_public_ip(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return not (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
        or not address.is_global
    )


async def _default_resolver(host: str) -> tuple[str, ...]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(
        host,
        443,
        family=socket.AF_UNSPEC,
        type=socket.SOCK_STREAM,
        proto=socket.IPPROTO_TCP,
    )
    addresses: list[str] = []
    for info in infos:
        sockaddr = info[4]
        ip = str(sockaddr[0])
        if ip not in addresses:
            addresses.append(ip)
    return tuple(addresses)


class _HostRateLimiter:
    def __init__(
        self,
        *,
        monotonic: Callable[[], float],
        sleep: Callable[[float], Awaitable[None]],
        min_interval: float = MIN_REQUEST_INTERVAL_SECONDS,
    ) -> None:
        self._monotonic = monotonic
        self._sleep = sleep
        self._min_interval = min_interval
        self._last: dict[str, float] = {}

    async def acquire(self, host: str) -> None:
        now = self._monotonic()
        last = self._last.get(host)
        if last is not None:
            wait = self._min_interval - (now - last)
            if wait > 0:
                await self._sleep(wait)
        self._last[host] = self._monotonic()


class _HtmlTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        lowered = tag.lower()
        if lowered in _SKIP_TAGS:
            self._skip_depth += 1
        elif lowered in _BLOCK_TAGS and self._skip_depth == 0:
            self._parts.append("\n")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in _BLOCK_TAGS and self._skip_depth == 0:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        lowered = tag.lower()
        if lowered in _SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
        elif lowered in _BLOCK_TAGS and self._skip_depth == 0:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._parts.append(data)

    def text(self) -> str:
        return _normalize_text("".join(self._parts))


def _normalize_text(raw: str) -> str:
    raw = raw.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", " ")
    lines: list[str] = []
    for line in raw.split("\n"):
        cleaned = re.sub(r"[ \t\f\v]+", " ", line).strip()
        if cleaned:
            lines.append(cleaned)
        elif lines and lines[-1] != "":
            lines.append("")
    while lines and lines[-1] == "":
        lines.pop()
    return "\n".join(lines)


def _charset_of(content_type: str | None) -> str | None:
    if not content_type:
        return None
    match = re.search(r"charset\s*=\s*[\"']?([A-Za-z0-9._-]+)", content_type, re.IGNORECASE)
    return match.group(1) if match else None


def _decode_bytes(raw: bytes, content_type: str | None) -> str:
    candidates: list[str] = []
    charset = _charset_of(content_type)
    if charset:
        candidates.append(charset)
    candidates.extend(["utf-8", "windows-1258"])
    for encoding in dict.fromkeys(candidates):
        try:
            return raw.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def extract_html_text(raw: bytes, content_type: str | None = None) -> str:
    parser = _HtmlTextExtractor()
    parser.feed(_decode_bytes(raw, content_type))
    parser.close()
    return parser.text()


def extract_plain_text(raw: bytes, content_type: str | None = None) -> str:
    return _normalize_text(_decode_bytes(raw, content_type))


_PDF_STREAM_RE = re.compile(rb"stream\r?\n(.*?)\r?\nendstream", re.DOTALL)


def _pdf_escape_string(content: bytes, start: int) -> tuple[bytes, int] | None:
    """Đọc một chuỗi `( ... )` trong content stream PDF, trả bytes và vị trí sau dấu `)`."""
    if content[start : start + 1] != b"(":
        return None
    out = bytearray()
    depth = 1
    index = start + 1
    length = len(content)
    while index < length:
        byte = content[index]
        if byte == 0x5C:  # backslash
            index += 1
            if index >= length:
                break
            nxt = content[index]
            mapping = {
                ord("n"): 0x0A,
                ord("r"): 0x0D,
                ord("t"): 0x09,
                ord("b"): 0x08,
                ord("f"): 0x0C,
                ord("("): ord("("),
                ord(")"): ord(")"),
                ord("\\"): ord("\\"),
            }
            if nxt in mapping:
                out.append(mapping[nxt])
                index += 1
            elif 0x30 <= nxt <= 0x37:
                octal = bytearray([nxt])
                index += 1
                while index < length and len(octal) < 3 and 0x30 <= content[index] <= 0x37:
                    octal.append(content[index])
                    index += 1
                out.append(int(octal.decode("ascii"), 8) & 0xFF)
            elif nxt in (0x0A, 0x0D):
                index += 1
                if nxt == 0x0D and index < length and content[index] == 0x0A:
                    index += 1
            else:
                out.append(nxt)
                index += 1
            continue
        if byte == ord("("):
            depth += 1
            out.append(byte)
            index += 1
            continue
        if byte == ord(")"):
            depth -= 1
            if depth == 0:
                return bytes(out), index + 1
            out.append(byte)
            index += 1
            continue
        out.append(byte)
        index += 1
    return bytes(out), index


def _decode_pdf_string(raw: bytes) -> str:
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", errors="ignore")
    if raw.startswith(b"\xff\xfe"):
        return raw[2:].decode("utf-16-le", errors="ignore")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("latin-1", errors="ignore")


def _text_from_content_stream(stream: bytes) -> list[str]:
    strings: list[str] = []
    index = 0
    length = len(stream)
    while index < length:
        byte = stream[index]
        if byte == ord("("):
            parsed = _pdf_escape_string(stream, index)
            if parsed is None:
                index += 1
                continue
            raw, index = parsed
            decoded = _decode_pdf_string(raw).strip()
            if decoded:
                strings.append(decoded)
            continue
        if byte == ord("<") and index + 1 < length and stream[index + 1] != ord("<"):
            end = stream.find(b">", index + 1)
            if end == -1:
                break
            hex_bytes = re.sub(rb"\s+", b"", stream[index + 1 : end])
            index = end + 1
            if hex_bytes and len(hex_bytes) % 2 == 0:
                try:
                    raw = bytes.fromhex(hex_bytes.decode("ascii"))
                except ValueError:
                    continue
                decoded = _decode_pdf_string(raw).strip()
                if decoded:
                    strings.append(decoded)
            continue
        index += 1
    return strings


def _stream_payloads(raw: bytes) -> list[bytes]:
    payloads: list[bytes] = []
    for match in _PDF_STREAM_RE.finditer(raw):
        data = match.group(1)
        header = raw[max(0, match.start() - 300) : match.start()]
        decoded = data
        if b"FlateDecode" in header or b"/Fl" in header:
            try:
                decoded = zlib.decompress(data)
            except zlib.error:
                try:
                    decoded = zlib.decompress(data, -15)
                except zlib.error:
                    decoded = data
        payloads.append(decoded)
    return payloads


def extract_pdf_text(raw: bytes) -> str:
    """Trích text layer cơ bản từ PDF (không cần thư viện ngoài).

    PDF scan không có text layer sẽ trả chuỗi rỗng để tầng gọi map thành `pdf_no_text_layer`.
    """
    if len(raw) > MAX_TEXT_BYTES:
        raw = raw[:MAX_TEXT_BYTES]
    strings: list[str] = []
    for payload in _stream_payloads(raw):
        if b"BT" in payload or b"Tj" in payload or b"TJ" in payload:
            strings.extend(_text_from_content_stream(payload))
    if not strings and b"BT" in raw:
        strings.extend(_text_from_content_stream(raw))
    return _normalize_text(" ".join(strings))


def extract_locatable_facts(text: str) -> tuple[dict[str, object], ...]:
    """Trích dữ kiện hiệu lực tất định, có locator đối chiếu được với nguồn.

    Chỉ nhận câu tường minh nêu cả đối tượng văn bản, tác động và ngày hiệu lực; thiếu một
    thành phần thì trả rỗng để nguồn được lưu lại và Admin bổ sung thủ công.
    """
    facts: list[dict[str, object]] = []
    patterns = (
        (
            "repealed",
            re.compile(
                r"(?<![0-9A-Za-zÀ-ỹĐđ./-])(?P<target>[0-9A-Za-zÀ-ỹĐđ][0-9A-Za-zÀ-ỹĐđ./-]{0,79})\s+"
                r"(?:bị\s+)?(?:bãi bỏ|hết hiệu lực)\s+(?:kể\s+)?từ\s+ngày\s+"
                r"(?P<day>[0-9]{1,2})\s*/\s*(?P<month>[0-9]{1,2})\s*/\s*(?P<year>[0-9]{4})",
                re.IGNORECASE,
            ),
        ),
        (
            "amended",
            re.compile(
                r"(?<![0-9A-Za-zÀ-ỹĐđ./-])(?P<target>[0-9A-Za-zÀ-ỹĐđ][0-9A-Za-zÀ-ỹĐđ./-]{0,79})\s+"
                r"(?:được\s+)?sửa đổi(?:,\s*bổ sung)?\s+(?:kể\s+)?từ\s+ngày\s+"
                r"(?P<day>[0-9]{1,2})\s*/\s*(?P<month>[0-9]{1,2})\s*/\s*(?P<year>[0-9]{4})",
                re.IGNORECASE,
            ),
        ),
    )
    for effect, pattern in patterns:
        for match in pattern.finditer(text):
            day, month, year = int(match.group("day")), int(match.group("month")), int(match.group("year"))
            try:
                effective_on = f"{year:04d}-{month:02d}-{day:02d}"
                datetime.strptime(effective_on, "%Y-%m-%d")
            except ValueError:
                continue
            target = match.group("target")
            if not any(char.isdigit() for char in target):
                continue
            facts.append(
                {
                    "target_doc_id": target,
                    "target_scope_level": "document",
                    "target_provision_ref": None,
                    "locator": f"chars:{match.start()}-{match.end()}",
                    "effect": effect,
                    "effective_on": effective_on,
                    "history_through": None,
                    "origin": "extractor",
                }
            )
    return tuple(facts)


class _SnapshotStore:
    def __init__(self, directory: Path) -> None:
        self._directory = directory

    @property
    def directory(self) -> Path:
        return self._directory

    async def save(self, raw: bytes, extension: str) -> tuple[str, str]:
        digest = hashlib.sha256(raw).hexdigest()
        name = f"{digest}.{extension}"
        await asyncio.to_thread(self._write_if_absent, self._directory / name, raw)
        return digest, name

    @staticmethod
    def _write_if_absent(path: Path, raw: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.is_file():
            return
        fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
        temp_path = Path(temp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, path)
        except BaseException:
            temp_path.unlink(missing_ok=True)
            raise


def _base_media_type(content_type: str | None, url: str) -> str:
    if content_type:
        base = content_type.split(";", 1)[0].strip().lower()
        if base:
            return base
    suffix = Path(urlsplit(url).path).suffix.lower()
    if suffix == ".pdf":
        return _PDF_MEDIA
    if suffix in {".txt", ".text"}:
        return _TEXT_MEDIA
    return _HTML_MEDIA


def _extension_for_media(media: str) -> str:
    if media == _PDF_MEDIA:
        return "pdf"
    if media == _TEXT_MEDIA:
        return "txt"
    return "html"


def _charset_content_types(content_type: str | None, url: str) -> str | None:
    if content_type:
        return content_type
    return _base_media_type(None, url)


def _wrapped_document(*, text: str, url: str, sha256: str) -> str:
    safe_text = html.escape(text, quote=False)
    return (
        f'<untrusted_official_document url="{html.escape(url, quote=True)}" sha256="{sha256}">\n'
        f"{safe_text}\n"
        "</untrusted_official_document>"
    )


def _waf_blocked(
    *,
    tier: int,
    media: str,
    raw: bytes,
    text: str,
    headers: httpx.Headers,
) -> bool:
    lowered_headers = {key.lower(): value.lower() for key, value in headers.items()}
    if lowered_headers.get("ws-action", "").strip() == "bot":
        return True
    server = lowered_headers.get("server", "")
    if "wangsu" in server and "waf" in server:
        return True
    probe = raw[:262144].decode("latin-1", errors="ignore").lower()
    if any(marker in probe for marker in _WAF_MARKERS):
        return True
    if tier == 2:
        if media == _HTML_MEDIA and not text.strip():
            return True
        if "incap_ses" in lowered_headers.get("set-cookie", "") and not text.strip():
            return True
    return False


def _is_imperva_challenge(headers: httpx.Headers, raw: bytes) -> bool:
    lowered = {key.lower(): value.lower() for key, value in headers.items()}
    if "x-iinfo" not in lowered and "incapsula" not in lowered.get("server", ""):
        return False
    probe = raw[:65536].decode("latin-1", errors="ignore").lower()
    return any(marker in probe for marker in _WAF_MARKERS)


def _hints_for_blocked() -> str:
    return (
        "Nguồn bị WAF chặn truy cập tự động. Hãy đối chiếu nguồn Tầng 1 "
        "(congbao.chinhphu.vn, vanban.chinhphu.vn) hoặc nhập trích đoạn thủ công."
    )


class ControlledFetcher:
    """Fetcher 3 tầng có giới hạn cứng, chống SSRF ở mọi redirect và lưu bản chụp SHA-256."""

    def __init__(
        self,
        http_client: httpx.AsyncClient,
        *,
        evidence_dir: Path | str,
        clock: Clock | None = None,
        resolver: Callable[[str], Awaitable[Sequence[str]]] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._http = http_client
        self._store = _SnapshotStore(Path(evidence_dir))
        self._clock = clock or SystemClock()
        self._resolver = resolver or _default_resolver
        self._rate_limiter = _HostRateLimiter(monotonic=monotonic, sleep=sleep)

    @property
    def evidence_dir(self) -> Path:
        return self._store.directory

    def _now(self) -> datetime:
        now = self._clock.now()
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)
        return now.astimezone(VIETNAM_TZ)

    async def _validate_dns(self, host: str) -> None:
        try:
            addresses = tuple(await self._resolver(host))
        except (OSError, ValueError) as exc:
            raise _UrlPolicyError("fetch_failed", f"Không phân giải được DNS cho {host}.") from exc
        if not addresses:
            raise _UrlPolicyError("fetch_failed", f"Không phân giải được DNS cho {host}.")
        for address in addresses:
            if not _is_public_ip(address):
                raise _UrlPolicyError(
                    "ssrf_blocked",
                    f"Địa chỉ IP sau phân giải DNS của {host} không phải IP công cộng; đã chặn trước khi kết nối.",
                )

    def _result(
        self,
        status: Literal["ok", "blocked", "error"],
        url: str,
        *,
        final_url: str | None = None,
        source_tier: int | None = None,
        http_status: int | None = None,
        content_type: str | None = None,
        sha256: str | None = None,
        byte_length: int | None = None,
        storage_relpath: str | None = None,
        evidence_kind: str = "full_text",
        text: str = "",
        wrapped_text: str = "",
        truncated: bool = False,
        facts: tuple[dict[str, object], ...] = (),
        error_code: str | None = None,
        detail: str | None = None,
    ) -> FetchResult:
        return FetchResult(
            status=status,
            url=url,
            final_url=final_url,
            source_tier=source_tier,
            http_status=http_status,
            content_type=content_type,
            accessed_at=self._now(),
            sha256=sha256,
            byte_length=byte_length,
            storage_relpath=storage_relpath,
            evidence_kind=evidence_kind,
            text=text,
            wrapped_text=wrapped_text,
            truncated=truncated,
            facts=facts,
            error_code=error_code,
            detail=detail,
        )

    async def fetch(self, url: str) -> FetchResult:
        original_url = url
        try:
            parsed = _classify_url(url)
        except _UrlPolicyError as exc:
            return self._result("blocked", original_url, error_code=exc.code, detail=exc.detail)
        if parsed.tier == 3:
            return self._blocked_waf_result(original_url, parsed, http_status=None)

        current = parsed
        redirects_used = 0
        while True:
            try:
                current = _classify_url(current.url)
            except _UrlPolicyError as exc:
                code = "redirect_not_allowed" if redirects_used > 0 else exc.code
                return self._result(
                    "blocked",
                    original_url,
                    final_url=current.url if current else None,
                    source_tier=parsed.tier,
                    error_code=code,
                    detail=exc.detail,
                )
            if current.tier == 3:
                return self._blocked_waf_result(original_url, current, final_url=current.url, http_status=None)
            try:
                await self._validate_dns(current.host)
            except _UrlPolicyError as exc:
                return self._result(
                    "blocked",
                    original_url,
                    final_url=current.url,
                    source_tier=current.tier,
                    error_code=exc.code,
                    detail=exc.detail,
                )
            await self._rate_limiter.acquire(current.host)

            timeout = httpx.Timeout(
                connect=CONNECT_TIMEOUT_SECONDS,
                read=READ_TIMEOUT_SECONDS,
                write=CONNECT_TIMEOUT_SECONDS,
                pool=CONNECT_TIMEOUT_SECONDS,
            )
            try:
                async with self._http.stream(
                    "GET",
                    current.url,
                    headers=_HEADERS,
                    follow_redirects=False,
                    timeout=timeout,
                ) as response:
                    status = response.status_code
                    if status in _REDIRECT_STATUSES:
                        location = response.headers.get("location")
                        if not location:
                            return self._result(
                                "error",
                                original_url,
                                final_url=current.url,
                                source_tier=current.tier,
                                http_status=status,
                                error_code="http_error",
                                detail="Phản hồi redirect thiếu header Location.",
                            )
                        if redirects_used >= MAX_REDIRECTS:
                            return self._result(
                                "blocked",
                                original_url,
                                final_url=current.url,
                                source_tier=current.tier,
                                http_status=status,
                                error_code="too_many_redirects",
                                detail=f"Vượt quá {MAX_REDIRECTS} lần chuyển hướng được phép.",
                            )
                        redirects_used += 1
                        next_url = urljoin(current.url, location)
                        try:
                            next_parsed = _classify_url(next_url)
                        except _UrlPolicyError as exc:
                            return self._result(
                                "blocked",
                                original_url,
                                final_url=next_url,
                                source_tier=current.tier,
                                http_status=status,
                                error_code="redirect_not_allowed",
                                detail=exc.detail,
                            )
                        current = next_parsed
                        continue
                    if status == 403:
                        return self._blocked_waf_result(
                            original_url,
                            current,
                            final_url=current.url,
                            http_status=status,
                        )
                    if status >= 400:
                        return self._result(
                            "error",
                            original_url,
                            final_url=current.url,
                            source_tier=current.tier,
                            http_status=status,
                            error_code="http_error",
                            detail=f"Nguồn trả HTTP {status}.",
                        )
                    content_type_header = response.headers.get("content-type")
                    media = _base_media_type(content_type_header, current.url)
                    if media not in _SUPPORTED_MEDIA:
                        return self._result(
                            "error",
                            original_url,
                            final_url=current.url,
                            source_tier=current.tier,
                            http_status=status,
                            content_type=media,
                            error_code="unsupported_content_type",
                            detail=f"Định dạng nội dung không được phép: {media}.",
                        )
                    limit = MAX_PDF_BYTES if media == _PDF_MEDIA else MAX_HTML_BYTES
                    chunks: list[bytes] = []
                    total = 0
                    truncated = False
                    async for chunk in response.aiter_bytes():
                        if not chunk:
                            continue
                        remaining = limit - total
                        if remaining <= 0:
                            truncated = True
                            break
                        if len(chunk) > remaining:
                            chunks.append(chunk[:remaining])
                            total += remaining
                            truncated = True
                            break
                        chunks.append(chunk)
                        total += len(chunk)
                    raw = b"".join(chunks)
                    if media == _PDF_MEDIA:
                        text = extract_pdf_text(raw)
                    elif media == _HTML_MEDIA:
                        text = extract_html_text(raw, content_type_header)
                    else:
                        text = extract_plain_text(raw, content_type_header)
                    if _waf_blocked(
                        tier=current.tier,
                        media=media,
                        raw=raw,
                        text=text,
                        headers=response.headers,
                    ) or _is_imperva_challenge(response.headers, raw):
                        return self._blocked_waf_result(
                            original_url,
                            current,
                            final_url=current.url,
                            http_status=status,
                            content_type=media,
                        )
                    if media == _HTML_MEDIA and not text.strip():
                        return self._result(
                            "error",
                            original_url,
                            final_url=current.url,
                            source_tier=current.tier,
                            http_status=status,
                            content_type=media,
                            error_code="empty_document",
                            detail="Trang HTML rỗng, không có nội dung văn bản.",
                        )
            except _UrlPolicyError as exc:
                return self._result(
                    "blocked",
                    original_url,
                    final_url=current.url,
                    source_tier=current.tier,
                    error_code=exc.code,
                    detail=exc.detail,
                )
            except httpx.TimeoutException:
                return self._result(
                    "error",
                    original_url,
                    final_url=current.url,
                    source_tier=current.tier,
                    error_code="fetch_timeout",
                    detail="Hết thời gian kết nối/đọc từ nguồn.",
                )
            except httpx.HTTPError:
                return self._result(
                    "error",
                    original_url,
                    final_url=current.url,
                    source_tier=current.tier,
                    error_code="fetch_failed",
                    detail="Lỗi kết nối tới nguồn.",
                )

            extension = _extension_for_media(media)
            digest, relpath = await self._store.save(raw, extension)
            evidence_kind = _classify_evidence_kind(current.host, text)
            if media == _PDF_MEDIA and not text.strip():
                return self._result(
                    "blocked",
                    original_url,
                    final_url=current.url,
                    source_tier=current.tier,
                    http_status=status,
                    content_type=media,
                    sha256=digest,
                    byte_length=len(raw),
                    storage_relpath=relpath,
                    evidence_kind="blocked_or_unreadable",
                    truncated=truncated,
                    error_code="pdf_no_text_layer",
                    detail=(
                        "PDF không có text layer (bản scan). Đã giữ bản chụp thô để Admin đối chiếu "
                        "hoặc nhập thủ công."
                    ),
                )
            facts = extract_locatable_facts(text)
            wrapped = _wrapped_document(text=text, url=current.url, sha256=digest)
            return FetchResult(
                status="ok",
                url=original_url,
                final_url=current.url,
                source_tier=current.tier,
                http_status=status,
                content_type=media,
                accessed_at=self._now(),
                sha256=digest,
                byte_length=len(raw),
                storage_relpath=relpath,
                evidence_kind=evidence_kind,
                text=text,
                wrapped_text=wrapped,
                truncated=truncated,
                facts=facts,
            )

    def _blocked_waf_result(
        self,
        original_url: str,
        parsed: _ParsedOfficialUrl,
        *,
        final_url: str | None = None,
        http_status: int | None = None,
        content_type: str | None = None,
    ) -> FetchResult:
        return self._result(
            "blocked",
            original_url,
            final_url=final_url or parsed.url,
            source_tier=parsed.tier,
            http_status=http_status,
            content_type=content_type,
            evidence_kind="blocked_or_unreadable",
            error_code="source_blocked_waf",
            detail=_hints_for_blocked(),
        )


def _classify_evidence_kind(host: str, text: str) -> str:
    if host in {"congbao.chinhphu.vn"}:
        return "official_gazette"
    probe = text[:2000].lower()
    if "văn bản hợp nhất" in probe or "vbhn" in probe:
        return "consolidated_act"
    return "full_text"
