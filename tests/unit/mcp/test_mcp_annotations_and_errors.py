"""Tests for MCP tool annotations and CallToolResult isError handling (#37)."""

from __future__ import annotations

import pytest

from polybot.mcp.server import create_mcp_server, execute_tool_call, get_configured_tools
from polybot.mcp.tools import (
    get_assessment_tools,
    get_cli_tools,
    get_live_tools,
    get_readonly_tools,
    get_shadow_tools,
)


def test_every_tool_has_annotations_and_live_tools_are_destructive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MCP_AI_TRADING_MODE", "live")
    monkeypatch.setenv("MCP_ALLOW_CLI_EXECUTION", "true")
    from polybot.config import reload_settings

    reload_settings()
    try:
        tools = get_configured_tools()
        assert len(tools) > 0
        for tool in tools:
            assert tool.annotations is not None, f"Tool {tool.name} is missing annotations"

        for tool in get_readonly_tools() + get_assessment_tools():
            assert tool.annotations is not None
            assert tool.annotations.readOnlyHint is True

        for tool in get_shadow_tools():
            assert tool.annotations is not None
            assert tool.annotations.readOnlyHint is False
            assert tool.annotations.destructiveHint is False

        live_names = {t.name for t in get_live_tools()}
        assert {"submit_order", "cancel_order", "close_position"} <= live_names
        for tool in get_live_tools():
            assert tool.annotations is not None
            assert tool.annotations.readOnlyHint is not True
            assert tool.annotations.destructiveHint is True
            assert tool.annotations.openWorldHint is True

        assert len(get_cli_tools()) > 0
    finally:
        monkeypatch.delenv("MCP_AI_TRADING_MODE", raising=False)
        monkeypatch.delenv("MCP_ALLOW_CLI_EXECUTION", raising=False)
        reload_settings()


@pytest.mark.asyncio
async def test_execute_tool_call_sets_is_error_for_unknown_and_forbidden_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MCP_AI_TRADING_MODE", "shadow")
    monkeypatch.setenv("MCP_AUDIT_LOG_ENABLED", "false")
    from polybot.config import reload_settings

    reload_settings()
    try:
        server = create_mcp_server()
        assert server is not None

        unknown_res = await execute_tool_call("nonexistent_tool", {})
        assert unknown_res.is_error is True
        assert "Invalid arguments" in unknown_res.content[0].text

        forbidden_res = await execute_tool_call(
            "submit_order", {"token_id": "tok", "side": "BUY", "size": 1}
        )
        assert forbidden_res.is_error is True
        assert "Permission denied" in forbidden_res.content[0].text
    finally:
        monkeypatch.delenv("MCP_AI_TRADING_MODE", raising=False)
        monkeypatch.delenv("MCP_AUDIT_LOG_ENABLED", raising=False)
        reload_settings()
