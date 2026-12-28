"""Prompt và lời gọi Generator (P3-07, ADR-0003/0005).

Generator chỉ được dùng các đoạn trích trong `evidence`; mọi câu khẳng định phải mang `[n]`
và câu trả lời là văn bản thuần. Văn bản nguồn `loaded=false` phải kèm cảnh báo kho để model
không lấp chỗ trống bằng trí nhớ.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

from traffic_law_chatbot.config import PipelineConfig, Settings
from traffic_law_chatbot.pipeline.citation_check import sanitize_answer_text
from traffic_law_chatbot.pipeline.types import CheckErrorData, CitationCheckOutcome, EvidenceChunk
from traffic_law_chatbot.providers.ports import LLMClient, LLMResult, Message

MAX_ANSWER_WORDS = 250
# Reasoning dùng chung ngân sách `max_tokens`; 4096 chừa chỗ cho câu hỏi nhiều bằng chứng (ADR-0016).
GENERATOR_MAX_TOKENS = 4096
SENTINEL = "KHONG_DU_CAN_CU"
_CITE = re.compile(r"\[\d+\]")

_SYSTEM_PROMPT = f"""Bạn là trợ lý pháp luật về trật tự, an toàn giao thông đường bộ Việt Nam.
Chỉ trả lời dựa trên các đoạn trích trong phần BẰNG CHỨNG; tuyệt đối không dùng kiến thức ngoài.

Định dạng bắt buộc (văn bản thuần, không Markdown, không emoji, tối đa {MAX_ANSWER_WORDS} từ):
Kết luận: <1-2 câu kết luận>
Chi tiết:
- <mỗi ý một dòng>

Quy tắc:
- Mỗi câu khẳng định phải kèm [n] là số thứ tự đoạn trích đã dùng, ví dụ "... [1]".
- Con số (mức phạt, số điểm, thời hạn, tốc độ, nồng độ cồn) phải chép đúng như đoạn trích.
- Khi xác định số điểm bị trừ, đối chiếu đúng điểm, khoản của hành vi với điều khoản dẫn chiếu đến hành vi đó.
  Nêu tiền phạt và số điểm trong hai câu riêng, đặt [n] của từng căn cứ ngay cuối câu tương ứng.
- Không bịa điều khoản, mức phạt, thẩm quyền hoặc thủ tục không có trong đoạn trích.
- Chỉ khi toàn bộ đoạn trích không liên quan đến câu hỏi, trả lời đúng một dòng: {SENTINEL}
"""


@dataclass(frozen=True, slots=True)
class DocumentGuard:
    """Thông tin hiệu lực của văn bản `documents.loaded = false`."""

    label: str
    status: str
    status_note: str


def _unloaded_documents(
    evidence: Sequence[EvidenceChunk], documents: Sequence[DocumentGuard] = ()
) -> list[DocumentGuard]:
    """Gộp cảnh báo kho khai báo tường minh với metadata duck-type trên bằng chứng."""
    merged: list[DocumentGuard] = []
    seen: set[str] = set()
    for document in documents:
        label = document.label
        if label in seen:
            continue
        seen.add(label)
        merged.append(document)
    for item in evidence:
        if getattr(item, "loaded", None) is not False:
            continue
        label = str(getattr(item, "label", "") or getattr(item, "so_hieu", "") or getattr(item, "doc_id", ""))
        if label in seen:
            continue
        seen.add(label)
        merged.append(
            DocumentGuard(
                label=label,
                status=str(getattr(item, "status", "") or ""),
                status_note=str(getattr(item, "status_note", "") or ""),
            )
        )
    return merged


def _guard_line(document: DocumentGuard) -> str:
    return (
        f"CẢNH BÁO KHO: {document.label} không có điều khoản trong kho "
        f"({document.status}; {document.status_note}). "
        "Chỉ nêu hiệu lực từ đoạn trích; cấm nêu mức phạt, thẩm quyền, thủ tục cũ từ trí nhớ."
    )


def _evidence_block(evidence: Sequence[EvidenceChunk]) -> str:
    if not evidence:
        return "BẰNG CHỨNG: (không có đoạn trích nào)"
    blocks: list[str] = ["BẰNG CHỨNG:"]
    for chunk in evidence:
        header = f"[{chunk.n}] {chunk.dia_chi}"
        if getattr(chunk, "visual_only", False):
            header += " (visual_only)"
        source = chunk.so_hieu or chunk.doc_id
        kind = f" - {chunk.loai_van_ban}" if chunk.loai_van_ban else ""
        blocks.append(f"{header} ({source}{kind}; hiệu lực: {chunk.hieu_luc})")
        if chunk.ghi_chu:
            blocks.append("Ghi chú: " + " | ".join(chunk.ghi_chu))
        blocks.append(chunk.noi_dung)
    return "\n".join(blocks)


def build_generator_messages(
    question: str, evidence: Sequence[EvidenceChunk], *, documents: Sequence[DocumentGuard] = ()
) -> list[Message]:
    """Prompt lần 1: rubric + bằng chứng + cảnh báo kho cho văn bản `loaded=false`."""
    user_parts: list[str] = []
    for document in _unloaded_documents(evidence, documents):
        user_parts.append(_guard_line(document))
    user_parts.append(f"CÂU HỎI: {question.strip()}")
    user_parts.append(_evidence_block(evidence))
    system = _SYSTEM_PROMPT
    if any(getattr(chunk, "visual_only", False) for chunk in evidence):
        system += (
            "- Đoạn visual_only chỉ dùng nhận diện nhãn, tiêu đề và trang Công báo. "
            "Không suy kích thước, tọa độ hay tỷ lệ từ hình, mã biển hoặc số trang. "
            "Chỉ nêu thông số nếu có đoạn chữ hoặc bảng ghi rõ và trích chính đoạn đó.\n"
        )
    return [
        Message(role="system", content=system),
        Message(role="user", content="\n\n".join(user_parts)),
    ]


def build_retry_messages(
    question: str,
    evidence: Sequence[EvidenceChunk],
    draft: str,
    errors: Sequence[CheckErrorData],
    *,
    documents: Sequence[DocumentGuard] = (),
) -> list[Message]:
    """Prompt sinh lại: giữ rubric và liệt kê đúng vị trí câu/con số cần sửa."""
    issues: list[str] = []
    for error in errors:
        if error.kind == "con_so_khong_khop":
            issues.append(f'- Câu {error.sentence}: số "{error.text}" không khớp đoạn trích được trích dẫn.')
        elif error.kind == "con_so_khong_trich_dan":
            issues.append(f'- Câu {error.sentence}: số "{error.text}" chưa có [n] tương ứng.')
        elif error.kind == "trich_dan_dieu_khoan_bai_bo":
            issues.append(f"- Câu {error.sentence}: {error.text} trỏ điều khoản đã bị bãi bỏ.")
        elif error.kind == "trich_dan_ngoai_bang_chung":
            issues.append(f"- Câu {error.sentence}: {error.text} không có trong bảng bằng chứng.")
        else:
            issues.append(f"- Câu {error.sentence}: {error.text} thiếu trích dẫn [n] hợp lệ.")
    instruction = (
        "Bản nháp dưới đây chưa đạt kiểm trích dẫn. Hãy viết lại toàn bộ câu trả lời theo đúng "
        "định dạng, sửa các lỗi sau và chỉ dùng đoạn trích trong BẰNG CHỨNG:\n" + "\n".join(issues)
    )
    messages = build_generator_messages(question, evidence, documents=documents)
    messages.append(Message(role="assistant", content=draft))
    messages.append(Message(role="user", content=instruction))
    return messages


async def generate_answer(
    client: LLMClient,
    question: str,
    evidence: Sequence[EvidenceChunk],
    *,
    settings: Settings,
    pipeline: PipelineConfig,
    timeout_seconds: float | None = None,
    documents: Sequence[DocumentGuard] = (),
) -> LLMResult:
    """Gọi Generator với cấu hình khoá ở ADR-0005/0009/0016."""
    return await client.complete(
        build_generator_messages(question, evidence, documents=documents),
        model=settings.generator_model,
        reasoning_effort=pipeline.generator.reasoning_effort,
        max_tokens=GENERATOR_MAX_TOKENS,
        timeout_seconds=pipeline.generator.timeout_seconds if timeout_seconds is None else timeout_seconds,
    )


def build_metadata_only_answer(status_note: str, *, label: str | None = None) -> CitationCheckOutcome:
    """Dựng câu `answer` tất định từ `status_note`, không gọi LLM và không chứa `[n]`."""
    note = status_note.strip().rstrip(".")
    subject = f"{label.strip()} " if label and label.strip() else "Văn bản này "
    if not note:
        note = "chưa có thông tin hiệu lực trong kho dữ liệu"
    text = (
        f"Kết luận: {subject}{note}.\n"
        "Chi tiết:\n"
        "- Kho dữ liệu chỉ lưu thông tin hiệu lực của văn bản, không có điều khoản nội dung để trích dẫn."
    )
    normalized = sanitize_answer_text(text)
    if _CITE.search(normalized):
        raise ValueError("câu trả lời metadata_only không được chứa [n]")
    return CitationCheckOutcome(
        normalized_text=normalized,
        status="answer",
        check_mode="metadata_only",
    )
