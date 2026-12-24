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


def _capture_start_selection(monkeypatch: pytest.MonkeyPatch, args: list[str]) -> list[str] | None:
    """Invoke ``polybot start`` with ``ServiceManager.run`` mocked; return the selection it got."""
    from polybot.services import manager

    calls: list[list[str] | None] = []

    async def fake_run(self: manager.ServiceManager, services: list[str] | None = None) -> None:
        calls.append(services)

    monkeypatch.setattr(manager.ServiceManager, "run", fake_run)
    result = CliRunner().invoke(cli, ["start", *args])
    assert result.exit_code == 0, result.output
    assert len(calls) == 1
    return calls[0]


def test_start_no_api_selects_every_registered_service_except_api(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from polybot.services.manager import SERVICE_REGISTRY

    selected = _capture_start_selection(monkeypatch, ["--no-api"])

    assert selected == [name for name in SERVICE_REGISTRY if name != "api"]
    assert set(selected) == {
        "state",
        "scanner",
        "executor",
        "analytics",
        "strategy_logs",
        "strategy_runner",
    }


def test_start_without_options_selects_all_services(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _capture_start_selection(monkeypatch, []) is None


def test_start_explicit_services_are_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    selected = _capture_start_selection(
        monkeypatch, ["-s", "scanner", "-s", "executor", "--no-api"]
    )

    assert selected == ["scanner", "executor"]
