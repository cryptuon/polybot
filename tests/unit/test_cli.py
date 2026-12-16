"""Smoke tests for the ``polybot`` command-line interface."""

from __future__ import annotations

import click
import pytest
from click.testing import CliRunner

from polybot.cli import cli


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
