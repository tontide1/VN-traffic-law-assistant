"""Kiểu dữ liệu dùng chung của pipeline RAG trực tuyến (P3).

Ticket 01 sở hữu module này; các ticket 02-05 chỉ tiêu thụ, không định nghĩa lại. Các kiểu
`*Outcome`/`*Output` là dữ liệu giữa các node LangGraph; `EvidenceChunk.to_wire_dict()`
khớp đúng 14 trường `Chunk` phía frontend (`frontend/src/lib/types.ts`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, TypedDict

from traffic_law_chatbot.providers.ports import GateIntent, Usage

HieuLuc = Literal["con_hieu_luc", "bi_sua_doi", "bi_bai_bo"]
CheckMode = Literal["normal", "metadata_only"]
CitationStatus = Literal["answer", "answer_warning", "refusal"]
SseEventName = Literal[
    "analyzing",
    "retrieving",
    "evidence",
    "generating",
    "checking",
    "answer",
    "refusal",
    "error",
    "done",
]

# Nhãn hiển thị của `documents.type` (wire `loai_van_ban`).
LOAI_VAN_BAN_LABELS: dict[str, str] = {
    "luat": "Luật",
    "nghi-dinh": "Nghị định",
    "thong-tu": "Thông tư",
    "vbhn": "Văn bản hợp nhất",
}

_ADDRESS_PREFIXES = ("Điều", "Khoản", "Điểm")


def loai_van_ban_label(code: str | None) -> str | None:
    """Ánh xạ mã loại văn bản sang nhãn hiển thị; mã lạ giữ nguyên để không mất dữ liệu."""
    if code is None:
        return None
    return LOAI_VAN_BAN_LABELS.get(code, code)


def _space_address(key: str | None) -> str | None:
    """`"Điều7"` -> `"Điều 7"`; đầu vào đã có dấu cách hoặc lạ thì chuẩn hoá nhẹ."""
    if key is None:
        return None
    for prefix in _ADDRESS_PREFIXES:
        if key.startswith(prefix):
            rest = key[len(prefix) :].strip()
            return f"{prefix} {rest}" if rest else prefix
    return key


@dataclass(frozen=True, slots=True)
class LegalAddress:
    """Địa chỉ pháp lý trích từ câu hỏi.

    `dieu`/`khoan`/`diem` giữ định dạng khoá máy (`"Điều7"`, `"Khoản2a"`, `"Điểmđ"`);
    các thuộc tính `*_display` chuyển sang dạng hiển thị có dấu cách.
    """

    raw: str
    doc_hint: str | None = None
    resolved_doc_ids: tuple[str, ...] = ()
    dieu: str | None = None
    khoan: str | None = None
    diem: str | None = None

    @property
    def dieu_display(self) -> str | None:
        return _space_address(self.dieu)

    @property
    def khoan_display(self) -> str | None:
        return _space_address(self.khoan)

    @property
    def diem_display(self) -> str | None:
        return _space_address(self.diem)

    def display(self) -> str:
        """Ghép địa chỉ hiển thị theo thứ tự Điều - Khoản - Điểm (bỏ phần rỗng)."""
        parts = [part for part in (self.dieu_display, self.khoan_display, self.diem_display) if part]
        return ", ".join(parts) if parts else self.raw


@dataclass(frozen=True, slots=True)
class EvidenceChunk:
    """Một đoạn trích gửi frontend; `check_text` chỉ dùng nội bộ cho kiểm trích dẫn."""

    n: int
    chunk_id: str
    dia_chi: str
    noi_dung: str
    doc_id: str
    check_text: str
    so_hieu: str | None = None
    loai_van_ban: str | None = None
    nhan: str | None = None
    dieu: str | None = None
    khoan: str | None = None
    diem: str | None = None
    hieu_luc: HieuLuc = "con_hieu_luc"
    ngay_hieu_luc: str | None = None
    ghi_chu: tuple[str, ...] = ()
    visual_only: bool = False

    def to_wire_dict(self) -> dict[str, object]:
        """14 trường wire của `Chunk`; tuyệt đối không lộ `check_text`."""
        return {
            "n": self.n,
            "chunk_id": self.chunk_id,
            "dia_chi": self.dia_chi,
            "noi_dung": self.noi_dung,
            "doc_id": self.doc_id,
            "so_hieu": self.so_hieu,
            "loai_van_ban": self.loai_van_ban,
            "nhan": self.nhan,
            "dieu": self.dieu,
            "khoan": self.khoan,
            "diem": self.diem,
            "hieu_luc": self.hieu_luc,
            "ngay_hieu_luc": self.ngay_hieu_luc,
            "ghi_chu": list(self.ghi_chu),
        }


@dataclass(frozen=True, slots=True)
class CheckErrorData:
    kind: str
    sentence: int
    start: int
    end: int
    text: str

    def to_wire_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "sentence": self.sentence,
            "start": self.start,
            "end": self.end,
            "text": self.text,
        }


@dataclass(frozen=True, slots=True)
class CitationCheckOutcome:
    normalized_text: str
    status: CitationStatus
    hard_errors: tuple[CheckErrorData, ...] = ()
    soft_errors: tuple[CheckErrorData, ...] = ()
    cited_numbers: tuple[int, ...] = ()
    abstained: bool = False
    check_mode: CheckMode = "normal"


@dataclass(frozen=True, slots=True)
class ChatContext:
    """Seam tài khoản/phiên cho P4; P3 chỉ đọc các trường này."""

    account_id: int | None = None
    conversation_id: int | None = None
    client_ip_hash: str | None = None
    history: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class SseFrame:
    event: SseEventName
    data: dict[str, object]


@dataclass(frozen=True, slots=True)
class AnalyzerOutput:
    queries: tuple[str, ...]
    addresses: tuple[LegalAddress, ...] = ()
    intent: GateIntent = "phap_luat"
    usage: Usage = field(default_factory=Usage)
    cost_usd: float = 0.0
    fallback_used: bool = False
    cost_unknown: bool = False


@dataclass(frozen=True, slots=True)
class RetrievalOutcome:
    """Kết quả Hybrid Retrieval trước bước cấu trúc pháp lý.

    `candidates` là `chunk_id` đã gộp RRF theo thứ tự giảm dần; `chunks` là bằng chứng đã
    dựng (nếu bước trước đã tạo) — bước cấu trúc có thể thay `chunks` bằng danh sách cuối.
    """

    candidates: tuple[str, ...] = ()
    chunks: tuple[EvidenceChunk, ...] = ()
    degraded: bool = False
    degraded_reasons: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RerankOutcome:
    chunks: tuple[EvidenceChunk, ...] = ()
    degraded: bool = False
    degraded_reasons: tuple[str, ...] = ()
    cost_usd: float = 0.0
    latency_ms: int = 0


class GraphState(TypedDict, total=False):
    """State dùng chung của `StateGraph`; node chỉ cập nhật các khoá nó sở hữu."""

    question: str
    history: tuple[tuple[str, str], ...]
    context: ChatContext
    analyzer: AnalyzerOutput
    retrieval: RetrievalOutcome
    rerank: RerankOutcome
    chunks: tuple[EvidenceChunk, ...]
    allowed_repealed_chunk_ids: tuple[str, ...]
    metadata_only: bool
    degraded: bool
    degraded_reasons: tuple[str, ...]
    answer_text: str
    citation: CitationCheckOutcome
    attempt: int
    status: str
    refusal_reason: str | None
    trace_id: int | None
    detail: dict[str, object]
