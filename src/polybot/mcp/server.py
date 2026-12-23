"""MCP server implementation for PolyBot.

Provides Model Context Protocol server that exposes trading tools to AI agents.
"""

import asyncio
import logging
from datetime import datetime
from typing import Any

import jsonschema
from mcp.server import Server, ServerRequestContext
from mcp.server.stdio import stdio_server
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
    Tool,
)

from polybot.config import get_settings
from polybot.mcp.audit import audit_log
from polybot.mcp.limits import ToolCallRateLimiter
from polybot.mcp.tools import (
    get_assessment_tools,
    get_cli_tools,
    get_live_tools,
    get_readonly_tools,
    get_shadow_tools,
    handle_tool_call,
)
from polybot.tracing import span

logger = logging.getLogger(__name__)


def _error_result(text: str) -> CallToolResult:
    """A tool result the client sees as a failure (``isError=True``)."""
    return CallToolResult(content=[TextContent(type="text", text=text)], is_error=True)


async def run_tool_call(
    name: str, arguments: dict[str, Any], limiter: ToolCallRateLimiter
) -> CallToolResult:
    """Run one tool call with rate limiting and audit logging."""
    with span("mcp.call_tool", **{"tool.name": name, "outcome": "error"}) as attrs:
        result = await _run_tool_call(name, arguments, limiter)
        if not result.is_error:
            attrs["outcome"] = "success"
        return result


async def _run_tool_call(
    name: str, arguments: dict[str, Any], limiter: ToolCallRateLimiter
) -> CallToolResult:
    settings = get_settings()

    if not limiter.allow():
        error_msg = (
            f"Rate limit exceeded: more than {settings.mcp.rate_limit_per_min} tool calls "
            "in the last minute (MCP_RATE_LIMIT_PER_MIN). Wait and retry."
        )
        logger.warning(f"Tool {name} refused: rate limit")
        await audit_log(
            action="rate_limited",
            tool=name,
            arguments=arguments,
            timestamp=datetime.utcnow(),
            error=error_msg,
        )
        return _error_result(error_msg)

    # Audit log the call
    if settings.mcp.audit_log_enabled:
        await audit_log(
            action="tool_call",
            tool=name,
            arguments=arguments,
            timestamp=datetime.utcnow(),
        )

    try:
        result = await handle_tool_call(name, arguments)
        return CallToolResult(content=[TextContent(type="text", text=result)])
    except PermissionError as e:
        error_msg = f"Permission denied: {e}"
        logger.warning(f"Tool {name} permission denied: {e}")
        return _error_result(error_msg)
    except ValueError as e:
        error_msg = f"Invalid arguments: {e}"
        logger.warning(f"Tool {name} invalid arguments: {e}")
        return _error_result(error_msg)
    except Exception as e:
        error_msg = f"Error executing {name}: {e}"
        logger.exception(f"Tool {name} failed")
        return _error_result(error_msg)


def create_mcp_server() -> Server:
    """Create and configure the MCP server."""
    settings = get_settings()
    limiter = ToolCallRateLimiter(settings.mcp.rate_limit_per_min)

    def available_tools() -> list[Tool]:
        """Return available tools based on configuration."""
        tools = []

        # Read-only tools are always available
        tools.extend(get_readonly_tools())

        # Strategy assessment tools (always available when MCP enabled)
        tools.extend(get_assessment_tools())

        # CLI tools (if allowed)
        if settings.mcp.allow_cli_execution:
            tools.extend(get_cli_tools())

        # Shadow trading tools
        if settings.mcp.ai_trading_mode in ("shadow", "live"):
            tools.extend(get_shadow_tools())

        # Live trading tools
        if settings.mcp.ai_trading_mode == "live":
            tools.extend(get_live_tools())

        return tools

    async def list_tools(
        ctx: ServerRequestContext, params: PaginatedRequestParams | None
    ) -> ListToolsResult:
        return ListToolsResult(tools=available_tools())

    async def call_tool(ctx: ServerRequestContext, params: CallToolRequestParams) -> CallToolResult:
        arguments = params.arguments or {}
        # SDK 2.x no longer validates tool arguments before dispatch.
        tool = next((t for t in available_tools() if t.name == params.name), None)
        if tool is not None:
            try:
                jsonschema.validate(arguments, tool.input_schema)
            except jsonschema.ValidationError as exc:
                return _error_result(f"Input validation error: {exc.message}")
        return await run_tool_call(params.name, arguments, limiter)

    return Server("polybot", on_list_tools=list_tools, on_call_tool=call_tool)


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
