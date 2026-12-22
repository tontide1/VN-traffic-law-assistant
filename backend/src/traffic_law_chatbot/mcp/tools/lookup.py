"""Công cụ MCP `lookup_legal_address`: đọc đúng nút đích trên cây `provisions` (T04)."""

from __future__ import annotations

from zoneinfo import ZoneInfo

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.types import CallToolResult
from starlette.requests import Request

from traffic_law_chatbot.db.budget import today_in_timezone
from traffic_law_chatbot.mcp.envelope import READ_ONLY_TOOL_ANNOTATIONS, tool_description
from traffic_law_chatbot.mcp.execution import (
    McpInputError,
    McpToolExecutor,
    McpToolOutcome,
    request_from_context,
)
from traffic_law_chatbot.retrieval.provision_tree import lookup_legal_address

TOOL_NAME = "lookup_legal_address"
MAX_ADDRESS_CHARS = 500


def validate_address(address: str) -> None:
    if not isinstance(address, str) or not address.strip():
        raise McpInputError("Địa chỉ pháp lý không được để trống.")
    if len(address) > MAX_ADDRESS_CHARS:
        raise McpInputError(f"Địa chỉ pháp lý tối đa {MAX_ADDRESS_CHARS} ký tự.")


async def _lookup(request: Request, address: str) -> McpToolOutcome:
    state = request.app.state
    alias_map = state.doc_aliases
    if alias_map is None:
        raise RuntimeError("thiếu doc_aliases trong app state")
    today = today_in_timezone(state.clock, ZoneInfo(state.settings.app_timezone))
    result = await lookup_legal_address(
        state.db_pool,
        address=address,
        alias_map=alias_map,
        today=today,
    )
    return McpToolOutcome(payload=result.payload, content=result.content, warnings=result.warnings)


def register_lookup_tools(server: MCPServer, executor: McpToolExecutor) -> None:
    @server.tool(
        name=TOOL_NAME,
        title="Tra cứu địa chỉ pháp lý",
        description=tool_description(
            "Tra cứu trực tiếp một địa chỉ pháp lý (số hiệu hoặc alias kể cả Văn bản hợp nhất, "
            "Điều, Khoản, Điểm) trên cây provisions; trả trạng thái found/not_found/ambiguous/"
            "metadata_only, lời dẫn, địa chỉ, số hiệu, trạng thái văn bản tách khỏi hiệu lực điều khoản, "
            "bãi bỏ toàn phần/một phần, liên kết sửa đổi, ngày áp dụng và ghi chú có cấu trúc. "
            "Chỉ phân giải nút trên cây provisions (Điều/Khoản/Điểm); mục QCVN 41 có ID dạng "
            "QCVN41:... không có nút trên cây nên trả not_found với lý do dia_chi_thieu_dieu — "
            "dùng search_traffic_law cho các mục này (giới hạn chỉ áp dụng cho ID QCVN41:..., "
            "không suy rộng cho toàn văn bản 51/2024/TT-BGTVT). "
            f"Địa chỉ dài 1-{MAX_ADDRESS_CHARS} ký tự."
        ),
        annotations=READ_ONLY_TOOL_ANNOTATIONS,
    )
    async def lookup_legal_address_tool(ctx: Context, address: str) -> CallToolResult:
        return await executor.run(
            tool_name=TOOL_NAME,
            ctx=ctx,
            guard=lambda: validate_address(address),
            invoke=lambda: _lookup(request_from_context(ctx), address),
        )
