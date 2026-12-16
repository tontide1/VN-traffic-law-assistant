"""Envelope kết quả MCP dùng chung: nội dung text, structuredContent, phạm vi và trích dẫn."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from mcp.types import CallToolResult, TextContent, ToolAnnotations

CORPUS_DOCUMENT_COUNT = 50
CORPUS_DATA_AS_OF = "06/10/2026"
CORPUS_DOMAIN = "pháp luật trật tự, an toàn giao thông đường bộ Việt Nam"
CORPUS_COVERAGE_GAP = "chưa phủ phụ lục biển báo QCVN 41"
CORPUS_SCOPE_WARNING = (
    f"Phạm vi Kho văn bản: {CORPUS_DOCUMENT_COUNT} văn bản {CORPUS_DOMAIN}, "
    f"mốc dữ liệu {CORPUS_DATA_AS_OF}; {CORPUS_COVERAGE_GAP}."
)
DEFAULT_WARNINGS = (CORPUS_SCOPE_WARNING,)
CITATION_GUIDANCE = (
    "Chỉ trích nguyên văn số hiệu văn bản, điều/khoản/điểm và con số từ nội dung trả về; "
    "không tự suy diễn mức phạt hoặc quy định khi Kho văn bản không có dữ liệu."
)
SCOPE_DESCRIPTION = (
    f"Phạm vi: {CORPUS_DOCUMENT_COUNT} văn bản {CORPUS_DOMAIN}, mốc dữ liệu {CORPUS_DATA_AS_OF}; "
    f"{CORPUS_COVERAGE_GAP}. "
    f"{CITATION_GUIDANCE}"
)
READ_ONLY_TOOL_ANNOTATIONS = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)


def corpus_scope() -> dict[str, object]:
    return {
        "document_count": CORPUS_DOCUMENT_COUNT,
        "data_as_of": CORPUS_DATA_AS_OF,
        "domain": CORPUS_DOMAIN,
        "coverage_gap": CORPUS_COVERAGE_GAP,
    }


def tool_description(base: str) -> str:
    """Gắn phạm vi 50 văn bản + hướng dẫn trích nguyên văn vào mô tả công cụ."""
    return f"{base.strip()} {SCOPE_DESCRIPTION}"


def build_tool_result(
    *,
    tool: str,
    structured: Mapping[str, object],
    content: str,
    warnings: Sequence[str] = (),
    is_error: bool = False,
) -> CallToolResult:
    merged_warnings = list(dict.fromkeys((*DEFAULT_WARNINGS, *warnings)))
    payload: dict[str, object] = {
        "ok": not is_error,
        "tool": tool,
        **structured,
        "corpus_scope": corpus_scope(),
        "warnings": merged_warnings,
        "citation_guidance": CITATION_GUIDANCE,
    }
    footer = f"Cảnh báo: {' '.join(merged_warnings)}\nHướng dẫn trích dẫn: {CITATION_GUIDANCE}"
    text = f"{content.rstrip()}\n\n{footer}" if content.strip() else footer
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        structured_content=payload,
        is_error=is_error,
    )


def error_result(*, tool: str, code: str, message: str, warnings: Sequence[str] = ()) -> CallToolResult:
    return build_tool_result(
        tool=tool,
        structured={"error_code": code, "message": message},
        content=f"Lỗi MCP ({code}): {message}",
        warnings=warnings,
        is_error=True,
    )
