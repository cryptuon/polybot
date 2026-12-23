"""Smoke tests for the ``polybot`` command-line interface."""

from __future__ import annotations

import click
import pytest
from click.testing import CliRunner

from polybot.cli import cli
from polybot.config import reload_settings


def _walk(group: click.Group, prefix: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
    paths: list[tuple[str, ...]] = []
    for name, command in sorted(group.commands.items()):
        path = (*prefix, name)
        paths.append(path)
        if isinstance(command, click.Group):
            paths.extend(_walk(command, path))
    return paths


COMMAND_PATHS = _walk(cli)


def test_root_help() -> None:
    result = CliRunner().invoke(cli, ["--help"])
    assert result.exit_code == 0, result.output


@pytest.mark.parametrize("path", COMMAND_PATHS, ids=lambda p: " ".join(p))
def test_every_command_help(path: tuple[str, ...]) -> None:
    result = CliRunner().invoke(cli, [*path, "--help"])
    assert result.exit_code == 0, result.output


def test_invalid_log_level_is_usage_error() -> None:
    result = CliRunner().invoke(cli, ["--log-level", "BOGUS", "scanner", "--help"])
    assert result.exit_code == 2, result.output
    assert "Invalid value for '--log-level'" in result.output


def test_log_level_is_case_insensitive() -> None:
    result = CliRunner().invoke(cli, ["--log-level", "debug", "scanner", "--help"])
    assert result.exit_code == 0, result.output


def test_scanner_takes_no_positional_argument() -> None:
    result = CliRunner().invoke(cli, ["scanner", "--help"])
    assert result.exit_code == 0, result.output
    assert "SERVICE" not in result.output


def test_mcp_mode_explains_restart_and_does_not_change_runtime_setting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MCP_AI_TRADING_MODE", "shadow")
    settings = reload_settings()

    result = CliRunner().invoke(cli, ["mcp", "mode", "live"])
    output = " ".join(result.output.split())

    assert result.exit_code == 0, result.output
    assert settings.mcp.ai_trading_mode == "shadow"
    assert "already-running server is unchanged" in output
    assert "MCP_AI_TRADING_MODE=live" in output
    assert "restart the MCP server" in output
    assert "will be enabled after the server restarts" in output
