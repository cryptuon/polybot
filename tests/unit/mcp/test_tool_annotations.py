"""MCP clients can tell safe tools from calls that can place real orders."""

import sys
from typing import Any

from mcp.client import Client
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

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
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False


def test_live_tools_cannot_be_auto_approved_as_read_only() -> None:
    for tool in get_live_tools():
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is False
        assert tool.annotations.destructive_hint is True
        assert tool.annotations.open_world_hint is True


def test_shadow_tools_are_not_destructive() -> None:
    for tool in get_shadow_tools():
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is False
        assert tool.annotations.destructive_hint is False


def test_cli_tools_that_can_trade_are_destructive() -> None:
    tools = _all_tools()
    for name in ("run_cli", "strategy_enable"):
        annotations = tools[name].annotations
        assert annotations is not None
        assert annotations.read_only_hint is False
        assert annotations.destructive_hint is True


async def test_stdio_lists_annotated_tools_and_flags_invalid_input() -> None:
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "polybot.cli", "mcp", "start"],
        env={
            "MCP_ENABLED": "true",
            "MCP_AI_TRADING_MODE": "shadow",
            "MCP_ALLOW_CLI_EXECUTION": "true",
        },
    )
    async with stdio_client(server) as streams, ClientSession(*streams) as client:
        await client.initialize()
        listed = await client.list_tools()
        expected = [
            *get_readonly_tools(),
            *get_assessment_tools(),
            *get_cli_tools(),
            *get_shadow_tools(),
        ]
        assert [(t.name, t.annotations) for t in listed.tools] == [
            (t.name, t.annotations) for t in expected
        ]

        result = await client.call_tool("get_market", {})
        assert result.is_error is True
        assert "market_id" in result.content[0].text


async def test_unknown_tool_returns_is_error() -> None:
    async with Client(create_mcp_server()) as client:
        result = await client.call_tool("no_such_tool", {})

    assert result.is_error is True
    assert "Unknown tool" in result.content[0].text


async def test_forbidden_tool_returns_is_error() -> None:
    async with Client(create_mcp_server()) as client:
        result = await client.call_tool(
            "strategy_set_shadow", {"name": "arbitrage", "enabled": False}
        )

    assert result.is_error is True
    assert "Permission denied" in result.content[0].text
