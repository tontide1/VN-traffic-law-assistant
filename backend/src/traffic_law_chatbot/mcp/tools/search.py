"""Công cụ MCP `search_traffic_law`: tìm kiếm lai không phí kèm Bước cấu trúc pháp lý."""

from __future__ import annotations

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.types import CallToolResult
from starlette.requests import Request

from traffic_law_chatbot.mcp.envelope import READ_ONLY_TOOL_ANNOTATIONS, tool_description
from traffic_law_chatbot.mcp.execution import (
    McpCallProgress,
    McpInputError,
    McpToolExecutor,
    McpToolOutcome,
    request_from_context,
    resolve_mcp_principal,
)
from traffic_law_chatbot.mcp.rerank import McpSearchReranker, rerank_enabled
from traffic_law_chatbot.retrieval.legal_search import LegalSearchOutcome, LegalSearchService

TOOL_NAME = "search_traffic_law"
DEFAULT_LIMIT = 8
MIN_LIMIT = 1
MAX_LIMIT = 10
MAX_QUERY_CHARS = 500


def normalize_search_input(query: str, limit: int) -> tuple[str, int]:
    """Kiểm 1..500 ký tự và clamp limit 1..10; lỗi ném `McpInputError` trước admission."""
    if not isinstance(query, str):
        raise McpInputError("Tham số query phải là chuỗi ký tự.")
    if not query.strip():
        raise McpInputError("Tham số query không được để trống.")
    if len(query) > MAX_QUERY_CHARS:
        raise McpInputError(f"Tham số query tối đa {MAX_QUERY_CHARS} ký tự.")
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise McpInputError("Tham số limit phải là số nguyên.")
    return query.strip(), max(MIN_LIMIT, min(MAX_LIMIT, limit))


def _format_content(outcome: LegalSearchOutcome, *, limit: int) -> str:
    if not outcome.evidence:
        return f"Không tìm thấy đoạn trích pháp lý phù hợp (limit={limit})."
    lines = [f"Kết quả tìm kiếm pháp lý ({len(outcome.evidence)} đoạn trích, limit={limit}):"]
    for item in outcome.evidence:
        lines.append(f"[{item.n}] {item.dia_chi}")
        lines.append(
            f"Văn bản: {item.so_hieu or item.doc_id} — trạng thái văn bản: {item.trang_thai}; "
            f"hiệu lực điều khoản: {item.hieu_luc}"
        )
        if item.ngay_hieu_luc:
            lines.append(f"Ngày hiệu lực: {item.ngay_hieu_luc}")
        if item.ngay_ap_dung:
            lines.append(f"Ngày áp dụng: {', '.join(item.ngay_ap_dung)}")
        if item.loi_dan:
            lines.append(f"Lời dẫn:\n{item.loi_dan}")
        lines.append(f"Nội dung:\n{item.noi_dung}")
        spans = item.hieu_luc_tung_phan["phan_bi_bai_bo"]
        for span in spans:
            if not isinstance(span, dict):
                continue
            if span.get("loai") == "phrase":
                lines.append(f"Phần bị bãi bỏ: {span.get('span', '')}")
            else:
                lines.append(f"Bãi bỏ điều khoản: {span.get('provision_id', '')}")
        if item.ghi_chu:
            lines.append("Ghi chú: " + " | ".join(item.ghi_chu))
    return "\n".join(lines)


async def _search_normalized(ctx: Context, query: str, limit: int) -> McpToolOutcome:
    safe_query, safe_limit = normalize_search_input(query, limit)
    return await _search(request_from_context(ctx), safe_query, safe_limit)


async def _search(request: Request, query: str, limit: int) -> McpToolOutcome:
    state = request.app.state
    progress = getattr(request.state, "mcp_progress", None)
    if not isinstance(progress, McpCallProgress):
        progress = McpCallProgress()
        request.state.mcp_progress = progress
    account_rerank_enabled: bool | None = None
    if state.settings.mcp_auth_mode == "oauth":
        principal = resolve_mcp_principal(request, state.settings)
        account_rerank_enabled = (
            await state.account_repository.get_mcp_rerank_enabled(principal.account_id)
            if principal.account_id is not None
            else False
        )
    reranker = McpSearchReranker(
        pool=state.db_pool,
        settings=state.settings,
        pipeline=state.pipeline,
        decision_client=state.decision_client,
        clock=state.clock,
        progress=progress,
        enabled=rerank_enabled(
            state.pipeline,
            state.settings,
            state.decision_client,
            account_rerank_enabled=account_rerank_enabled,
        ),
    )
    service = LegalSearchService(
        pool=state.db_pool,
        clock=state.clock,
        embedding_client=state.embedding_client,
        document_search=state.document_search,
        vector_store=state.vector_store,
        alias_map=state.doc_aliases or {},
        pipeline=state.pipeline,
        reranker=reranker,
    )
    outcome = await service.search(query, limit=limit)
    warnings: list[str] = []
    if outcome.degraded_reasons:
        codes = ", ".join(outcome.degraded_reasons)
        if outcome.evidence:
            warnings.append(
                f"Kết quả hạn chế: {codes} — một phần kết quả có thể thiếu; đã giữ kết quả khả dụng."
            )
        else:
            warnings.append(f"Kết quả hạn chế: {codes} — không có kết quả từ các nhánh khả dụng.")
    if outcome.missing_amendment_addresses:
        warnings.append(
            "Bằng chứng chưa đủ: thiếu sửa đổi bắt buộc do limit quá nhỏ; đọc tiếp: "
            + "; ".join(outcome.missing_amendment_addresses)
        )
    payload: dict[str, object] = {
        "limit": limit,
        "evidence": [item.to_dict() for item in outcome.evidence],
        "incomplete_amendments": outcome.incomplete_amendments,
        "missing_amendment_addresses": list(outcome.missing_amendment_addresses),
        "degraded": outcome.degraded,
        "degraded_reasons": list(outcome.degraded_reasons),
    }
    return McpToolOutcome(
        payload=payload,
        content=_format_content(outcome, limit=limit),
        warnings=tuple(warnings),
        rerank_used=outcome.rerank_used,
        degraded=outcome.degraded,
        cost_usd=outcome.cost_usd,
    )


def register_search_tools(server: MCPServer, executor: McpToolExecutor) -> None:
    @server.tool(
        name=TOOL_NAME,
        title="Tìm kiếm pháp lý",
        description=tool_description(
            "Tìm kiếm lai (BM25 + vector + RRF) và chạy Bước cấu trúc pháp lý, trả tối đa limit đoạn trích "
            "(mặc định 8, tối đa 10) kèm lời dẫn, số hiệu, địa chỉ, trạng thái văn bản, hiệu lực từng phần, "
            "ngày áp dụng và ghi chú; không sinh câu trả lời. Dùng cho các Điều, bảng và phụ lục QCVN 41. "
            "Nếu ghi_chu chứa phần tử 'visual_only', chỉ dùng nhãn, tiêu đề và trang Công báo; "
            "không suy kích thước, tọa độ hay tỷ lệ từ hình hoặc mã biển."
        ),
        annotations=READ_ONLY_TOOL_ANNOTATIONS,
    )
    async def search_traffic_law(ctx: Context, query: str, limit: int = DEFAULT_LIMIT) -> CallToolResult:
        def guard() -> None:
            normalize_search_input(query, limit)

        return await executor.run(
            tool_name=TOOL_NAME,
            ctx=ctx,
            guard=guard,
            invoke=lambda: _search_normalized(ctx, query, limit),
        )
