"""Đăng ký các module công cụ MCP Chặng 1 trên cùng một `MCPServer`."""

from __future__ import annotations

from mcp.server import MCPServer

from traffic_law_chatbot.mcp.execution import McpToolExecutor
from traffic_law_chatbot.mcp.tools.catalog import register_catalog_tools
from traffic_law_chatbot.mcp.tools.document import register_document_tools
from traffic_law_chatbot.mcp.tools.lookup import register_lookup_tools
from traffic_law_chatbot.mcp.tools.search import register_search_tools


def register_tools(server: MCPServer, executor: McpToolExecutor) -> None:
    register_catalog_tools(server, executor)
    register_document_tools(server, executor)
    register_lookup_tools(server, executor)
    register_search_tools(server, executor)
