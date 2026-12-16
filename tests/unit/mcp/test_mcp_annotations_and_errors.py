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


def _hint(ann: object, snake: str, camel: str) -> object:
    if hasattr(ann, snake):
        return getattr(ann, snake)
    return getattr(ann, camel)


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
            assert _hint(tool.annotations, "read_only_hint", "readOnlyHint") is True

        for tool in get_shadow_tools():
            assert tool.annotations is not None
            assert _hint(tool.annotations, "read_only_hint", "readOnlyHint") is False
            assert _hint(tool.annotations, "destructive_hint", "destructiveHint") is False

        live_names = {t.name for t in get_live_tools()}
        assert {"submit_order", "cancel_order", "close_position"} <= live_names
        for tool in get_live_tools():
            assert tool.annotations is not None
            assert _hint(tool.annotations, "read_only_hint", "readOnlyHint") is not True
            assert _hint(tool.annotations, "destructive_hint", "destructiveHint") is True
            assert _hint(tool.annotations, "open_world_hint", "openWorldHint") is True

        assert len(get_cli_tools()) > 0
    finally:
        monkeypatch.delenv("MCP_AI_TRADING_MODE", raising=False)
        monkeypatch.delenv("MCP_ALLOW_CLI_EXECUTION", raising=False)
        reload_settings()


def test_cli_annotations_distinguish_mutating_tools() -> None:
    tools = {tool.name: tool.annotations for tool in get_cli_tools()}
    for name in ("run_cli", "strategy_enable", "strategy_disable", "strategy_set_shadow"):
        assert _hint(tools[name], "read_only_hint", "readOnlyHint") is False
        assert _hint(tools[name], "destructive_hint", "destructiveHint") is True

    for name in ("run_cli", "strategy_enable"):
        assert _hint(tools[name], "open_world_hint", "openWorldHint") is True

    for name in ("get_config", "db_stats"):
        assert _hint(tools[name], "read_only_hint", "readOnlyHint") is True
        assert _hint(tools[name], "destructive_hint", "destructiveHint") is False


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
        is_err_unknown = getattr(unknown_res, "is_error", getattr(unknown_res, "isError", False))
        assert is_err_unknown is True
        assert "Invalid arguments" in unknown_res.content[0].text

        forbidden_res = await execute_tool_call(
            "submit_order", {"token_id": "tok", "side": "BUY", "size": 1}
        )
        is_err_forbidden = getattr(
            forbidden_res, "is_error", getattr(forbidden_res, "isError", False)
        )
        assert is_err_forbidden is True
        assert "Permission denied" in forbidden_res.content[0].text
    finally:
        monkeypatch.delenv("MCP_AI_TRADING_MODE", raising=False)
        monkeypatch.delenv("MCP_AUDIT_LOG_ENABLED", raising=False)
        reload_settings()
