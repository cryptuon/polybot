"""MCP server implementation for PolyBot.

Provides Model Context Protocol server that exposes trading tools to AI agents.
"""

import asyncio
import logging
from datetime import datetime
from typing import Any

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

from polybot.config import get_settings
from polybot.mcp.audit import audit_log
from polybot.mcp.tools import (
    get_assessment_tools,
    get_cli_tools,
    get_live_tools,
    get_readonly_tools,
    get_shadow_tools,
    handle_tool_call,
)

logger = logging.getLogger(__name__)


def get_configured_tools() -> list[Tool]:
    """Return available tools based on configuration."""
    settings = get_settings()
    tools: list[Tool] = []

    tools.extend(get_readonly_tools())
    tools.extend(get_assessment_tools())

    if settings.mcp.allow_cli_execution:
        tools.extend(get_cli_tools())

    if settings.mcp.ai_trading_mode in ("shadow", "live"):
        tools.extend(get_shadow_tools())

    if settings.mcp.ai_trading_mode == "live":
        tools.extend(get_live_tools())

    return tools


async def execute_tool_call(name: str, arguments: dict[str, Any]) -> CallToolResult:
    """Handle tool calls with audit logging and MCP isError results on failure."""
    settings = get_settings()

    if settings.mcp.audit_log_enabled:
        await audit_log(
            action="tool_call",
            tool=name,
            arguments=arguments,
            timestamp=datetime.utcnow(),
        )

    try:
        result = await handle_tool_call(name, arguments)
        return CallToolResult(content=[TextContent(type="text", text=result)], isError=False)
    except PermissionError as e:
        error_msg = f"Permission denied: {e}"
        logger.warning(f"Tool {name} permission denied: {e}")
        return CallToolResult(content=[TextContent(type="text", text=error_msg)], isError=True)
    except ValueError as e:
        error_msg = f"Invalid arguments: {e}"
        logger.warning(f"Tool {name} invalid arguments: {e}")
        return CallToolResult(content=[TextContent(type="text", text=error_msg)], isError=True)
    except Exception as e:
        error_msg = f"Error executing {name}: {e}"
        logger.exception(f"Tool {name} failed")
        return CallToolResult(content=[TextContent(type="text", text=error_msg)], isError=True)


def create_mcp_server() -> Server:
    """Create and configure the MCP server."""
    if hasattr(Server, "list_tools") and hasattr(Server, "call_tool"):
        server = Server("polybot")

        @server.list_tools()
        async def list_tools() -> list[Tool]:
            return get_configured_tools()

        @server.call_tool()
        async def call_tool(name: str, arguments: dict[str, Any]) -> CallToolResult:
            return await execute_tool_call(name, arguments)

        return server

    async def _on_list_tools(_ctx: Any, _params: Any) -> ListToolsResult:
        return ListToolsResult(tools=get_configured_tools())

    async def _on_call_tool(_ctx: Any, params: Any) -> CallToolResult:
        return await execute_tool_call(params.name, dict(params.arguments or {}))

    return Server("polybot", on_list_tools=_on_list_tools, on_call_tool=_on_call_tool)


async def run_mcp_server() -> None:
    """Run the MCP server using stdio transport."""
    settings = get_settings()

    if not settings.mcp.enabled:
        logger.error("MCP server is disabled. Set MCP_ENABLED=true to enable.")
        return

    logger.info(
        f"Starting MCP server (mode: {settings.mcp.ai_trading_mode}, "
        f"approval_required: {settings.mcp.require_approval})"
    )

    server = create_mcp_server()

    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


def main() -> None:
    """Entry point for running MCP server."""
    asyncio.run(run_mcp_server())


if __name__ == "__main__":
    main()
