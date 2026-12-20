"""MCP clients can tell safe tools from calls that can place real orders."""

from typing import Any

from mcp.types import CallToolRequest, CallToolRequestParams, CallToolResult

from polybot.mcp.server import create_mcp_server
from polybot.mcp.tools import (
    get_assessment_tools,
    get_cli_tools,
    get_live_tools,
    get_readonly_tools,
    get_shadow_tools,
)


def _all_tools() -> dict[str, Any]:
    tools = [
        *get_readonly_tools(),
        *get_assessment_tools(),
        *get_shadow_tools(),
        *get_live_tools(),
        *get_cli_tools(),
    ]
    return {tool.name: tool for tool in tools}


def test_every_tool_has_annotations() -> None:
    tools = _all_tools()
    assert len(tools) == 28
    assert all(tool.annotations is not None for tool in tools.values())


def test_read_only_tools_are_marked_read_only() -> None:
    for tool in [*get_readonly_tools(), *get_assessment_tools()]:
        assert tool.annotations is not None
        assert tool.annotations.readOnlyHint is True
        assert tool.annotations.destructiveHint is False


def test_live_tools_cannot_be_auto_approved_as_read_only() -> None:
    for tool in get_live_tools():
        assert tool.annotations is not None
        assert tool.annotations.readOnlyHint is False
        assert tool.annotations.destructiveHint is True
        assert tool.annotations.openWorldHint is True


def test_shadow_tools_are_not_destructive() -> None:
    for tool in get_shadow_tools():
        assert tool.annotations is not None
        assert tool.annotations.readOnlyHint is False
        assert tool.annotations.destructiveHint is False


def test_cli_tools_that_can_trade_are_destructive() -> None:
    tools = _all_tools()
    for name in ("run_cli", "strategy_enable"):
        annotations = tools[name].annotations
        assert annotations is not None
        assert annotations.readOnlyHint is False
        assert annotations.destructiveHint is True


async def _call(server: Any, name: str, arguments: dict[str, Any]) -> CallToolResult:
    handler = server.request_handlers[CallToolRequest]
    request = CallToolRequest(
        method="tools/call",
        params=CallToolRequestParams(name=name, arguments=arguments),
    )
    result = await handler(request)
    assert isinstance(result.root, CallToolResult)
    return result.root


async def test_unknown_tool_returns_is_error() -> None:
    result = await _call(create_mcp_server(), "no_such_tool", {})

    assert result.isError is True
    assert "Unknown tool" in result.content[0].text


async def test_forbidden_tool_returns_is_error() -> None:
    result = await _call(
        create_mcp_server(),
        "strategy_set_shadow",
        {"name": "arbitrage", "enabled": False},
    )

    assert result.isError is True
    assert "Permission denied" in result.content[0].text
