"""Kiểm trích dẫn tất định phân tầng (P3-07, ADR-0013 kế thừa ADR-0003).

Bộ kiểm này chỉ soi cấu trúc và con số, không suy diễn ngữ nghĩa. Mọi offset `start`/`end`
được tính trên `normalized_text` sau `sanitize_answer_text`; vì văn bản đã loại ký tự ngoài
BMP nên chỉ số ký tự Python trùng 100% chỉ số UTF-16 của `frontend/src/lib/answerText.ts`.
"""

from __future__ import annotations

import math
import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Literal

from traffic_law_chatbot.pipeline.types import (
    CheckErrorData,
    CheckMode,
    CitationCheckOutcome,
    EvidenceChunk,
)

SENTINEL = "KHONG_DU_CAN_CU"

# Nhóm đơn vị khoá ở ADR-0013 (thay thế ADR-0003); `None` là số chưa xác định được nhóm.
UnitGroup = Literal[
    "money",
    "points",
    "month",
    "day",
    "year",
    "age",
    "speed",
    "alcohol",
    "percent",
    "length_mm",
    "length_cm",
    "length_m",
]

_CITE = re.compile(r"\[(\d+)\]")
_HEADING = re.compile(r"(?m)^#{1,6}\s*")
# Đọc hết trị số trước khi xét hậu tố: không lùi từ 1.000kg về 1.
# Dấu / sau biến hoặc đơn vị khác dấu / trong ngày và số hiệu văn bản.
_NUMBER = re.compile(r"(?:(?<!\w)|(?<=[Øø]))\d+(?:[.,]\d+)*")
_DIVISION = re.compile(r"(?:[A-Za-z²)]|mét) */$", re.IGNORECASE)
_CODE_PREFIX = re.compile(
    r"(?:\b[A-Za-zĐđ]{1,3}\.|\b[A-Za-z]\.[A-Za-z],|\bsources/(?:\d+-)?|\bQCVN (?:\d+(?:-\d+)*[-:])?)$",
    re.IGNORECASE,
)
_TABLE_PREFIX = re.compile(r"\bbảng $", re.IGNORECASE)
_FIGURE_PREFIX = re.compile(r"\bhình (?:[A-Za-z]\.)?$", re.IGNORECASE)
_PAGE_PREFIX = re.compile(r"\btrang (?:PDF )?$", re.IGNORECASE)
_ITEM_PREFIX = re.compile(r"\bmục thứ $", re.IGNORECASE)
_VARIABLE = re.compile(r"[A-Za-z](?:\b|[.\u00b7\u00d7*])")
_LENGTH_UNIT = r"(?:mm|cm|m|milimét|xentimét|mét)"
_LENGTH_END = r"(?!\w|[ \t]*/(?![ \t]*\d))"
_COMPOUND = re.compile(rf"[ \t]*({_LENGTH_UNIT})[ \t]*/[ \t]*([^\W\d_]+\w*)", re.IGNORECASE)
_UNIT_NAMES = {"milimét": "mm", "xentimét": "cm", "mét": "m"}
_SYMBOL = re.compile(r"[ \t]*(kg|m[2²])\b", re.IGNORECASE)
_WS = re.compile(r"\s+")
_INT = re.compile(r"\d+")
_SINGLE_SEP = re.compile(r"\d+[.,]\d+")
_THOUSANDS_DOT = re.compile(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?")
_ANY_DIGIT = re.compile(r"\d")
_BULLET = re.compile(r"^\s*[-*•]\s+")
_LABEL = re.compile(r"^(Kết luận|Chi tiết)\s*:\s*")
_ONLY_CITES = re.compile(r"^(?:\s*\[\d+\]\s*)+$")
_SENTENCE_END = re.compile(r"[.!?]+(?=\s|$)")
# Loại địa chỉ/ngày/mã hiệu nhưng giữ trị số sau `hệ số`/`thông số`/`chỉ số`/`tỷ số`/`tỉ số`.
_PREFIX_EXCLUDE = re.compile(
    r"(?:Điều|Khoản|Điểm|ngày|tháng|năm|mục|chương|phần|"
    r"(?<!hệ )(?<!thông )(?<!chỉ )(?<!tỷ )(?<!tỉ )số)\s*$",
    re.IGNORECASE,
)
_LENGTH_GROUPS: frozenset[UnitGroup] = frozenset({"length_mm", "length_cm", "length_m"})
# Chỉ loại mã vạch dạng có dấu chấm (`3.1a`, `4.2`) đứng sau `vạch`/`vạch số` khi không nằm
# trong danh sách số đo có đơn vị chiều dài ở ngữ cảnh đo (`bề rộng vạch`, `mép vạch`, ...).
_MARKING_PREFIX_EXCLUDE = re.compile(
    r"\bvạch(?:\s+số)?(?:\s+(?:\d+(?:\.\d+)+[a-z]?(?:\s*[,;/]\s*|\s+(?:và|hay|hoặc)\s+))*|\s*)$",
    re.IGNORECASE,
)
_MEASUREMENT_BEFORE_VACH = re.compile(
    r"(?:bề\s+rộng|chiều\s+(?:rộng|dài|cao|dày|sâu)|kích\s+thước|độ\s+(?:dày|rộng|dài|cao)|"
    r"khoảng\s+cách|mép|bán\s+kính|đường\s+kính|cự\s+ly)(?:\s+của)?\s*$",
    re.IGNORECASE,
)
# Không lan truyền đơn vị chiều dài ngược vào số hiệu (`G.12`, `Hình 12`) hoặc mẫu số tỷ lệ (`1:15`).
_STRUCTURED_LABEL_PREFIX = re.compile(
    r"(?:[A-Za-z]\.|\b(?:hình|bảng|biển)\s+)$",
    re.IGNORECASE,
)
_RATIO_SEP = re.compile(r"^[^\S\r\n\v\f\u0085\u2028\u2029]*:[^\S\r\n\v\f\u0085\u2028\u2029]*$")
# Chỉ lan truyền đơn vị chiều dài ngược qua liên từ danh sách/khoảng trên cùng một dòng.
_LENGTH_LIST_SEP = re.compile(
    r"^(?:[ \t]*,[ \t]*|[ \t]+(?:và|hay|hoặc|đến|tới)[ \t]+|[ \t]*(?:-|\u2013|\u2014)[ \t]*)$",
    re.IGNORECASE,
)
# Mẫu số của nồng độ cồn (`1 lít`, `100 mililít`) không phải giá trị cần trích dẫn.
_DENOMINATOR_TAIL = re.compile(r"^\s*(?:lít|mililít|ml|máu)\b", re.IGNORECASE)
_RANGE_MONEY_TAIL = re.compile(
    r"^\s*(?:đến|tới|-|\u2013|\u2014)\s*\d[\d.,]*\s*(triệu|nghìn|ngàn)?\s*đồng\b", re.IGNORECASE
)
_MULTIPLIER = {"triệu": 1_000_000.0, "nghìn": 1_000.0, "ngàn": 1_000.0}

_UNIT_PATTERNS: tuple[tuple[UnitGroup, re.Pattern[str], float], ...] = (
    ("money", re.compile(r"^\s*đồng\b", re.IGNORECASE), 1.0),
    ("points", re.compile(r"^\s*điểm\b", re.IGNORECASE), 1.0),
    ("month", re.compile(r"^\s*tháng\b", re.IGNORECASE), 1.0),
    ("day", re.compile(r"^\s*ngày\b", re.IGNORECASE), 1.0),
    ("year", re.compile(r"^\s*năm\b", re.IGNORECASE), 1.0),
    ("age", re.compile(r"^\s*tuổi\b", re.IGNORECASE), 1.0),
    ("speed", re.compile(r"^\s*km\s*/\s*(?:h|giờ)\b", re.IGNORECASE), 1.0),
    ("alcohol", re.compile(r"^\s*(?:miligam|mg)\b", re.IGNORECASE), 1.0),
    ("percent", re.compile(r"^\s*(?:%|phần\s+trăm\b)", re.IGNORECASE), 1.0),
    # Đơn vị chiều dài không nhảy qua dòng mới và loại đơn vị ghép kiểu `mm / s`.
    ("length_mm", re.compile(rf"^[ \t]*(?:mm|milimét){_LENGTH_END}", re.IGNORECASE), 1.0),
    ("length_cm", re.compile(rf"^[ \t]*(?:cm|xentimét){_LENGTH_END}", re.IGNORECASE), 1.0),
    ("length_m", re.compile(rf"^[ \t]*(?:m|mét){_LENGTH_END}", re.IGNORECASE), 1.0),
)


@dataclass(frozen=True, slots=True)
class LegalNumber:
    """Một con số pháp lý đã chuẩn hoá cùng vị trí tuyệt đối trên `normalized_text`."""

    value: float
    group: UnitGroup | None
    start: int
    end: int
    compound_unit: str | None = None
    symbol: str | None = None


@dataclass(slots=True)
class _NumberCandidate:
    raw: str
    start: int
    end: int
    group: UnitGroup | None
    multiplier: float
    compound_unit: str | None
    symbol: str | None
    is_marking_code: bool
    in_measurement_vach_context: bool
    is_structured_label: bool


def sanitize_answer_text(raw: str) -> str:
    """Chuẩn hoá trước khi tính offset: xuống dòng, bỏ non-BMP, gỡ Markdown thừa."""
    text = raw.replace("\r\n", "\n")
    text = "".join(char for char in text if ord(char) <= 0xFFFF)
    text = text.replace("**", "").replace("__", "").replace("`", "")
    return _HEADING.sub("", text)


def _parse_single_number(raw: str) -> float | None:
    if _INT.fullmatch(raw):
        return float(raw)
    # Chỉ `0.xxx` (đúng 1 dấu chấm, không `,`) là số thập phân; `04.000.000` và `04.000` vẫn là hàng nghìn đệm 0.
    if _THOUSANDS_DOT.fullmatch(raw) and not (raw.startswith("0.") and raw.count(".") == 1 and "," not in raw):
        if "," in raw:
            integer, _, fraction = raw.rpartition(",")
            return float(integer.replace(".", "") + "." + fraction)
        return float(raw.replace(".", ""))
    if _SINGLE_SEP.fullmatch(raw):
        return float(raw.replace(",", "."))
    return None


def _parse_number_parts(raw: str, base_start: int) -> list[tuple[float, int, int]]:
    single = _parse_single_number(raw)
    if single is not None:
        return [(single, base_start, base_start + len(raw))]
    if "," not in raw:
        return []
    parts: list[tuple[float, int, int]] = []
    cursor = base_start
    for piece in raw.split(","):
        value = _parse_single_number(piece)
        if value is not None:
            parts.append((value, cursor, cursor + len(piece)))
        cursor += len(piece) + 1
    return parts


def _unit_at(text: str, end: int) -> tuple[UnitGroup | None, float]:
    tail = text[end : end + 32]
    multiplier = re.match(r"^\s*(triệu|nghìn|ngàn)\s*(?:đồng)?", tail, re.IGNORECASE)
    if multiplier:
        return "money", _MULTIPLIER[multiplier.group(1).casefold()]
    for group, pattern, factor in _UNIT_PATTERNS:
        if pattern.match(tail):
            return group, factor
    return None, 1.0


def extract_legal_numbers(text: str, start: int = 0, end: int | None = None) -> list[LegalNumber]:
    """Trích con số pháp lý trong `text[start:end]`, loại số hiệu/ngày/địa chỉ/`[n]`."""
    return [n for n in _citation_numbers(text, start, end) if n.compound_unit is None]


def _citation_numbers(text: str, start: int = 0, end: int | None = None) -> list[LegalNumber]:
    # Giữ đơn vị ghép để so khớp nguyên đơn vị, không dùng làm chiều dài hay hệ số công thức.
    stop = len(text) if end is None else end
    candidates: list[_NumberCandidate] = []
    for match in _NUMBER.finditer(text, start, stop):
        token_start, token_end = match.span()
        if text[token_start - 1 : token_start] == "[" and text[token_end : token_end + 1] == "]":
            continue
        # Chuẩn hoá khoảng trắng trên bản sao tiền tố để không lệch offset gốc.
        prefix = _WS.sub(" ", text[max(start, token_start - 40) : token_start])
        if prefix.endswith("/") and not _DIVISION.search(prefix):
            continue
        figure = _FIGURE_PREFIX.search(prefix) and not text[token_end : token_end + 1].isalpha()
        if _PREFIX_EXCLUDE.search(prefix) or (_CODE_PREFIX.search(prefix) and not figure):
            continue
        if _DENOMINATOR_TAIL.match(text[token_end : token_end + 12]):
            continue
        raw = match.group()
        tail = text[token_end : token_end + 40]
        compound_unit = symbol = None
        if compound := _COMPOUND.match(tail):
            numerator, denominator = (part.casefold() for part in compound.groups())
            compound_unit = f"{_UNIT_NAMES.get(numerator, numerator)}/{denominator}"
            group, multiplier = None, 1.0
        else:
            group, multiplier = _unit_at(text, token_end)
        if group is None and not compound_unit:
            if unit := _SYMBOL.match(tail):
                symbol = unit[1].casefold().replace("²", "2")
            elif re.match(r"[\w/]", tail) and not (_SINGLE_SEP.fullmatch(raw) and _VARIABLE.match(tail)):
                continue
            elif prefix.rstrip().endswith(("Ø", "ø", "⌀")):
                symbol = "Ø"
            elif _PAGE_PREFIX.search(prefix):
                symbol = "page"
            elif _ITEM_PREFIX.search(prefix):
                symbol = "item"
            elif _TABLE_PREFIX.search(prefix):
                symbol = "table"
            elif figure:
                symbol = "figure"
        if group is None and not compound_unit and not symbol:
            range_tail = _RANGE_MONEY_TAIL.match(text[token_end : token_end + 40])
            if range_tail:
                group = "money"
                multiplier = _MULTIPLIER.get((range_tail.group(1) or "").casefold(), 1.0)
        marking_match = None
        if group is None and not compound_unit and not symbol and "." in raw:
            marking_match = _MARKING_PREFIX_EXCLUDE.search(prefix)
        is_marking_code = marking_match is not None
        in_measurement_vach_context = bool(
            marking_match and _MEASUREMENT_BEFORE_VACH.search(prefix[: marking_match.start()])
        )
        candidates.append(
            _NumberCandidate(
                raw=raw,
                start=token_start,
                end=token_end,
                group=group,
                multiplier=multiplier,
                compound_unit=compound_unit,
                symbol=symbol,
                is_marking_code=is_marking_code,
                in_measurement_vach_context=in_measurement_vach_context,
                is_structured_label=_STRUCTURED_LABEL_PREFIX.search(prefix) is not None,
            )
        )

    # Lan truyền cả đơn vị ghép từ cuối danh sách/khoảng, không vượt qua mã hay tỷ lệ.
    for index in range(len(candidates) - 2, -1, -1):
        prev = candidates[index]
        curr = candidates[index + 1]
        if prev.is_structured_label or prev.group is not None or prev.compound_unit:
            continue
        if prev.symbol and not (prev.symbol == "Ø" and curr.group in _LENGTH_GROUPS):
            continue
        if curr.group not in _LENGTH_GROUPS and not curr.compound_unit and curr.symbol not in {"kg", "m2"}:
            continue
        if index > 0:
            left = candidates[index - 1]
            if (
                left.group is None
                and not left.is_marking_code
                and not left.is_structured_label
                and _RATIO_SEP.fullmatch(text[left.end : prev.start])
            ):
                continue
        if not _LENGTH_LIST_SEP.fullmatch(text[prev.end : curr.start]):
            continue
        if prev.is_marking_code and not prev.in_measurement_vach_context:
            continue
        prev.group = curr.group
        prev.compound_unit = curr.compound_unit
        prev.symbol = curr.symbol
        prev.is_marking_code = False

    for prev, curr in pairwise(candidates):
        if (
            prev.symbol in {"page", "Ø"}
            and curr.group is None
            and not curr.compound_unit
            and not curr.symbol
            and _LENGTH_LIST_SEP.fullmatch(text[prev.end : curr.start])
        ):
            curr.symbol = prev.symbol

    numbers: list[LegalNumber] = []
    for candidate in candidates:
        if candidate.is_marking_code:
            continue
        for value, part_start, part_end in _parse_number_parts(candidate.raw, candidate.start):
            numbers.append(
                LegalNumber(
                    value=value * candidate.multiplier,
                    group=candidate.group,
                    start=part_start,
                    end=part_end,
                    compound_unit=candidate.compound_unit,
                    symbol=candidate.symbol,
                )
            )
    return numbers


def _is_single_sentence_starting_with_cite(text: str, start: int, end: int) -> bool:
    if len(_sentence_spans(text, start, end)) != 1:
        return False
    return _CITE.match(text[start:end].lstrip()) is not None


def _content_lines(text: str) -> list[tuple[int, int]]:
    """Vị trí (start, end) của các dòng nội dung cần kiểm.

    Bỏ nhãn `Kết luận:`/bullet và header `Chi tiết:`, bỏ dòng trống cùng dòng chỉ có `[n]`;
    mọi dòng còn lại đều được kiểm để câu trả lời không theo rubric cũng không bỏ lọt trích dẫn.
    """
    lines: list[tuple[int, int, str]] = []
    offset = 0
    for raw in text.split("\n"):
        line_start = offset
        offset += len(raw) + 1
        line_end = line_start + len(raw)
        if not raw.strip():
            continue
        label = _LABEL.match(raw)
        if label and label.group(1) == "Chi tiết":
            remainder_start = line_start + label.end()
            if text[remainder_start:line_end].strip():
                lines.append((remainder_start, line_end, text[remainder_start:line_end]))
            continue
        if label and label.group(1) == "Kết luận":
            lines.append((line_start + label.end(), line_end, text[line_start + label.end() : line_end]))
            continue
        bullet = _BULLET.match(raw)
        if bullet:
            lines.append((line_start + bullet.end(), line_end, text[line_start + bullet.end() : line_end]))
            continue
        lines.append((line_start, line_end, raw))

    selected = [line for line in lines if line[2].strip() and not _ONLY_CITES.match(line[2])]
    return [(start, end) for start, end, _ in selected]


def _sentence_spans(text: str, start: int, end: int) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    cursor = start
    for match in _SENTENCE_END.finditer(text, start, end):
        sentence_start, sentence_end = cursor, match.end()
        while sentence_start < sentence_end and text[sentence_start].isspace():
            sentence_start += 1
        while sentence_end > sentence_start and text[sentence_end - 1].isspace():
            sentence_end -= 1
        if sentence_start < sentence_end:
            spans.append((sentence_start, sentence_end))
        cursor = match.end()
    sentence_start, sentence_end = cursor, end
    while sentence_start < sentence_end and text[sentence_start].isspace():
        sentence_start += 1
    while sentence_end > sentence_start and text[sentence_end - 1].isspace():
        sentence_end -= 1
    if sentence_start < sentence_end:
        spans.append((sentence_start, sentence_end))
    return spans


def _error(kind: str, sentence: int, text: str, start: int, end: int) -> CheckErrorData:
    return CheckErrorData(kind=kind, sentence=sentence, start=start, end=end, text=text[start:end])


def _sentence_index(sentences: Sequence[tuple[int, int]], position: int) -> int:
    """Chỉ số 0-based của câu chứa `position`; rơi về câu cuối nếu nằm ngoài khoảng."""
    for index, (sentence_start, sentence_end) in enumerate(sentences):
        if sentence_start <= position < sentence_end:
            return index
    return len(sentences) - 1


def _matches(answer: LegalNumber, chunk_numbers: Sequence[LegalNumber]) -> bool:
    return any(
        candidate.group == answer.group
        and candidate.compound_unit == answer.compound_unit
        and candidate.symbol == answer.symbol
        and math.isclose(candidate.value, answer.value, rel_tol=1e-9, abs_tol=1e-9)
        for candidate in chunk_numbers
    )


def _check_line(
    text: str,
    start: int,
    end: int,
    sentence_base: int,
    chunks: Sequence[EvidenceChunk],
    allowed_repealed: Collection[str],
    hard: list[CheckErrorData],
    soft: list[CheckErrorData],
    numbers_by_chunk: dict[int, list[LegalNumber]],
) -> int:
    """Kiểm một dòng nội dung; trả số câu đã dùng để đánh số câu kế tiếp."""
    sentences = _sentence_spans(text, start, end)
    if not sentences:
        return sentence_base

    citations: list[tuple[int, int, int]] = []
    for match in _CITE.finditer(text, start, end):
        n = int(match.group(1))
        sentence = sentence_base + _sentence_index(sentences, match.start())
        if not 1 <= n <= len(chunks):
            hard.append(_error("trich_dan_ngoai_bang_chung", sentence, text, match.start(), match.end()))
            continue
        chunk = chunks[n - 1]
        citations.append((n, match.start(), match.end()))
        if chunk.hieu_luc == "bi_bai_bo" and chunk.chunk_id not in allowed_repealed:
            hard.append(_error("trich_dan_dieu_khoan_bai_bo", sentence, text, match.start(), match.end()))

    if not citations:
        hard.append(_error("cau_khong_trich_dan", sentence_base, text, sentences[0][0], sentences[0][1]))
        return sentence_base + len(sentences)

    last_cite_end = citations[-1][2]
    line_numbers = _citation_numbers(text, start, end)

    if _is_single_sentence_starting_with_cite(text, start, end):
        covered_n = citations[0][0]
        for number in line_numbers:
            if not _matches(number, numbers_by_chunk[covered_n]):
                soft.append(_error("con_so_khong_khop", sentence_base, text, number.start, number.end))
    else:
        last_cite_n = citations[-1][0]
        last_cite_sentence = _sentence_index(sentences, citations[-1][1])
        for number in line_numbers:
            if number.start >= last_cite_end:
                # Số nằm ngay trong câu chứa `[n]` cuối dòng vẫn thuộc `[n]` đó: chỉ báo lỗi
                # khi giá trị không khớp (ADR-0003, "không từ chối oan câu hợp lệ").
                if _sentence_index(sentences, number.start) == last_cite_sentence:
                    if not _matches(number, numbers_by_chunk[last_cite_n]):
                        soft.append(_error("con_so_khong_khop", sentence_base, text, number.start, number.end))
                    continue
                soft.append(_error("con_so_khong_trich_dan", sentence_base, text, number.start, number.end))
                continue
            # Số đứng trước `[n]` thuộc `[n]` gần nhất phía sau, đúng cách `errorCiteN` gắn lỗi.
            target = next((n for n, cite_start, _ in citations if cite_start >= number.end), None)
            if target is None or not _matches(number, numbers_by_chunk[target]):
                kind = "con_so_khong_trich_dan" if target is None else "con_so_khong_khop"
                soft.append(_error(kind, sentence_base, text, number.start, number.end))

        # Câu nằm sau `[n]` cuối cùng mà không có con số nào là câu khẳng định thiếu căn cứ.
        for index, (sentence_start, sentence_end) in enumerate(sentences):
            if sentence_start < last_cite_end:
                continue
            if not _ANY_DIGIT.search(text, sentence_start, sentence_end):
                hard.append(
                    _error(
                        "cau_khong_trich_dan",
                        sentence_base + index,
                        text,
                        sentence_start,
                        sentence_end,
                    )
                )
    return sentence_base + len(sentences)


def check_citations(
    text: str,
    chunks: Sequence[EvidenceChunk],
    *,
    allowed_repealed_chunk_ids: Collection[str] = (),
    check_mode: CheckMode = "normal",
) -> CitationCheckOutcome:
    """Chạy vị ngữ phân tầng ADR-0013 (kế thừa ADR-0003) và trả lỗi nặng/mềm kèm offset chuẩn hoá."""
    normalized = sanitize_answer_text(text)

    if check_mode == "metadata_only":
        if _CITE.search(normalized):
            raise ValueError("câu trả lời metadata_only không được chứa [n]")
        return CitationCheckOutcome(
            normalized_text=normalized,
            status="answer",
            check_mode="metadata_only",
        )

    if SENTINEL in normalized:
        return CitationCheckOutcome(
            normalized_text=normalized,
            status="refusal",
            abstained=True,
        )

    cited_numbers: list[int] = []
    for match in _CITE.finditer(normalized):
        n = int(match.group(1))
        if 1 <= n <= len(chunks) and n not in cited_numbers:
            cited_numbers.append(n)

    numbers_by_chunk: dict[int, list[LegalNumber]] = {}
    for n, chunk in enumerate(chunks, start=1):
        numbers = _citation_numbers(chunk.check_text)
        if chunk.visual_only:
            # Chỉ dùng chỉ dẫn tra cứu, không dùng số trên nhãn hay hình để xác nhận hình học.
            numbers = [number for number in numbers if number.symbol in {"page", "item", "table"}]
        numbers_by_chunk[n] = numbers

    hard: list[CheckErrorData] = []
    soft: list[CheckErrorData] = []
    sentence_index = 1
    for start, end in _content_lines(normalized):
        sentence_index = _check_line(
            normalized,
            start,
            end,
            sentence_index,
            chunks,
            allowed_repealed_chunk_ids,
            hard,
            soft,
            numbers_by_chunk,
        )

    # ADR-0003: "toàn bài không có [n] hợp lệ nào" là lỗi nặng, kể cả văn bản rỗng.
    if not cited_numbers and not hard:
        hard.append(
            CheckErrorData(
                kind="cau_khong_trich_dan",
                sentence=1,
                start=0,
                end=len(normalized),
                text=normalized,
            )
        )

    def _dedupe(errors: list[CheckErrorData]) -> tuple[CheckErrorData, ...]:
        seen: set[tuple[str, int, int]] = set()
        unique: list[CheckErrorData] = []
        for error in sorted(errors, key=lambda item: (item.start, item.end, item.kind)):
            key = (error.kind, error.start, error.end)
            if key not in seen:
                seen.add(key)
                unique.append(error)
        return tuple(unique)

    hard_errors = _dedupe(hard)
    soft_errors = _dedupe(soft)
    status: Literal["answer", "answer_warning", "refusal"] = (
        "answer_warning" if hard_errors or soft_errors else "answer"
    )
    return CitationCheckOutcome(
        normalized_text=normalized,
        status=status,
        hard_errors=hard_errors,
        soft_errors=soft_errors,
        cited_numbers=tuple(sorted(cited_numbers)),
    )
