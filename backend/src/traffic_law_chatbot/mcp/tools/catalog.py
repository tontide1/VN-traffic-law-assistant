"""Công cụ MCP `list_documents`: metadata 50 văn bản, không trả nội dung điều/khoản."""

from __future__ import annotations

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.types import CallToolResult
from starlette.requests import Request

from traffic_law_chatbot.db.documents import DOCUMENT_STATUSES, DocumentRepository
from traffic_law_chatbot.mcp.envelope import READ_ONLY_TOOL_ANNOTATIONS, tool_description
from traffic_law_chatbot.mcp.execution import (
    McpInputError,
    McpToolExecutor,
    McpToolOutcome,
    request_from_context,
)

TOOL_NAME = "list_documents"


def validate_status(status: str | None) -> None:
    if status is None:
        return
    if status not in DOCUMENT_STATUSES:
        allowed = ", ".join(sorted(DOCUMENT_STATUSES))
        raise McpInputError(f"Trạng thái văn bản không hợp lệ; dùng một trong: {allowed}.")


async def _list_documents(request: Request, status: str | None) -> McpToolOutcome:
    repository: DocumentRepository = request.app.state.document_repository
    rows = await repository.list_catalog_documents(status=status)
    documents = [
        {
            "doc_id": row.doc_id,
            "so_hieu": row.number,
            "ten": row.title,
            "trang_thai": row.status,
            "loaded": row.loaded,
            "ghi_chu": row.status_note,
        }
        for row in rows
    ]
    filter_label = f"bộ lọc trạng thái: {status}" if status else "tất cả trạng thái"
    loaded_count = sum(row.loaded for row in rows)
    metadata_only_count = len(rows) - loaded_count
    lines = [
        f"Danh mục Kho văn bản ({len(rows)} văn bản, {filter_label}):",
        f"{loaded_count} đã nạp nội dung, {metadata_only_count} chỉ có metadata.",
    ]
    if documents:
        for item in documents:
            note = f" — {item['ghi_chu']}" if item["ghi_chu"] else ""
            loaded = "có" if item["loaded"] else "không"
            lines.append(f"- {item['so_hieu']}: {item['ten']} [{item['trang_thai']}] loaded={loaded}{note}")
    else:
        lines.append("Không có văn bản nào phù hợp.")
    return McpToolOutcome(
        payload={
            "count": len(rows),
            "loaded_count": loaded_count,
            "metadata_only_count": metadata_only_count,
            "status": status,
            "documents": documents,
        },
        content="\n".join(lines),
    )


def register_catalog_tools(server: MCPServer, executor: McpToolExecutor) -> None:
    @server.tool(
        name=TOOL_NAME,
        title="Danh mục Kho văn bản",
        description=tool_description(
            "Liệt kê metadata 50 văn bản trong Kho văn bản (doc_id, số hiệu, tên, trạng thái, loaded, ghi chú), "
            "có thể lọc theo trạng thái; không trả nội dung điều/khoản. "
            "Dùng loaded_count và metadata_only_count để báo số lượng sau lọc, không tự đếm."
        ),
        annotations=READ_ONLY_TOOL_ANNOTATIONS,
    )
    async def list_documents(ctx: Context, status: str | None = None) -> CallToolResult:
        return await executor.run(
            tool_name=TOOL_NAME,
            ctx=ctx,
            guard=lambda: validate_status(status),
            invoke=lambda: _list_documents(request_from_context(ctx), status),
        )
