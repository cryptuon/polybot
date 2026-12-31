"""Agents must not be able to approve their own trades or take strategies live."""

import asyncio
import json
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from threading import Barrier
from typing import Any

import pytest
from click.testing import CliRunner

from polybot.cli import mcp_pending
from polybot.config import get_settings
from polybot.mcp import approval
from polybot.mcp.handlers import handle_cli_tool
from polybot.utils.time import utcnow


async def _run_cli(**arguments: Any) -> dict[str, Any]:
    return json.loads(await handle_cli_tool("run_cli", arguments))


@pytest.mark.parametrize(
    "arguments",
    [
        {"command": "mcp", "subcommand": "approve", "args": ["abc123"]},
        {"command": "mcp", "subcommand": "reject", "args": ["abc123"]},
        {"command": "mcp", "subcommand": "mode", "args": ["live"]},
        {"command": "strategy", "subcommand": "shadow", "args": ["arbitrage", "--disable"]},
        # Smuggling a blocked subcommand through args must not work either.
        {"command": "mcp", "subcommand": "", "args": ["approve", "abc123"]},
        {"command": "mcp", "args": ["mode", "live"]},
        {"command": "strategy", "args": ["shadow", "arbitrage", "--disable"]},
        {"command": "auth", "subcommand": "", "args": []},
        {"command": "start", "subcommand": "", "args": []},
        {"command": "config", "subcommand": "anything", "args": []},
        {"command": "strategy", "subcommand": "list", "args": [1, 2]},
    ],
)
async def test_run_cli_rejects_privileged_commands(arguments: dict[str, Any]) -> None:
    result = await _run_cli(**arguments)
    assert "error" in result
    assert "exit_code" not in result


async def test_agent_cannot_disable_shadow_mode() -> None:
    with pytest.raises(PermissionError):
        await handle_cli_tool("strategy_set_shadow", {"name": "arbitrage", "enabled": False})


async def test_unknown_strategy_rejected_before_permission_check() -> None:
    result = json.loads(
        await handle_cli_tool("strategy_set_shadow", {"name": "nope", "enabled": True})
    )
    assert "error" in result


@pytest.fixture
def executions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(get_settings().database, "sqlite_path", tmp_path / "state.db")
    executed: list[dict[str, Any]] = []

    async def fake_execute(record: dict[str, Any]) -> dict[str, Any]:
        executed.append(record)
        return {"success": True}

    monkeypatch.setattr(approval, "_execute_approved_trade", fake_execute)
    return executed


async def _submit() -> str:
    created = await approval.submit_for_approval(
        order_type="submit_order",
        arguments={"market_id": "m", "side": "YES", "action": "BUY", "size": 1, "reason": "t"},
        expires_at=utcnow() + timedelta(minutes=5),
    )
    return created["id"]


async def test_cli_process_can_approve_trade_created_by_mcp_process(
    executions: list, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trade_id = await _submit()
    cli_dir = tmp_path / "cli"
    cli_dir.mkdir()
    monkeypatch.chdir(cli_dir)
    pending = CliRunner().invoke(mcp_pending)
    assert pending.exit_code == 0
    assert trade_id in pending.output
    assert re.search(r"\b\d+s\b", pending.output)
    result = await approval.approve_trade(trade_id, approved_by="cli_operator")
    assert result["status"] == approval.ApprovalStatus.APPROVED.value
    assert executions[0]["arguments"]["market_id"] == "m"


async def test_mcp_process_does_not_resurrect_approved_trade(executions: list) -> None:
    first = await _submit()
    await approval.approve_trade(first, approved_by="cli_operator")
    second = await _submit()
    assert [a["id"] for a in approval.get_pending_approvals()] == [second]
    with closing(sqlite3.connect(get_settings().database.sqlite_path)) as db:
        assert db.execute("SELECT status FROM mcp_approvals WHERE id = ?", (first,)).fetchone() == (
            "approved",
        )
    with pytest.raises(ValueError):
        await approval.approve_trade(first)
    assert len(executions) == 1


async def test_concurrent_approvals_execute_once(executions: list) -> None:
    trade_id = await _submit()
    start = Barrier(2)

    def approve() -> str:
        start.wait(timeout=5)
        try:
            return asyncio.run(approval.approve_trade(trade_id))["status"]
        except ValueError as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(approve) for _ in range(2)]
    outcomes = sorted(f.result() for f in results)
    assert outcomes[1] == "approved"
    assert outcomes[0] in (
        "Approval is not pending: approved",
        "Approval is not pending: executing",
    )
    assert [a["id"] for a in executions] == [trade_id]


async def test_expired_and_rejected_trades_cannot_execute(executions: list) -> None:
    expired = await approval.submit_for_approval(
        "submit_order", {}, utcnow() - timedelta(seconds=1)
    )
    with pytest.raises(ValueError, match="expired"):
        await approval.approve_trade(expired["id"])
    assert approval.get_approval(expired["id"])["status"] == "expired"
    rejected = await _submit()
    await approval.reject_trade(rejected, reason="cancelled")
    with pytest.raises(ValueError, match="rejected"):
        await approval.approve_trade(rejected)
    assert approval.get_approval(rejected)["rejection_reason"] == "cancelled"
    assert approval.get_pending_approvals() == []
    assert executions == []


async def test_legacy_naive_approval_rows_read_as_utc(executions: list) -> None:
    trade_id = await _submit()
    approval.get_pending_approvals()  # creates the table
    later = (utcnow() + timedelta(minutes=5)).replace(tzinfo=None).isoformat()
    with closing(sqlite3.connect(get_settings().database.sqlite_path)) as db, db:
        db.execute(
            "UPDATE mcp_approvals SET created_at = ?, expires_at = ? WHERE id = ?",
            (later, later, trade_id),
        )
    record = approval.get_approval(trade_id)
    assert record["expires_at"].utcoffset() == timedelta(0)
    assert (await approval.approve_trade(trade_id))["status"] == "approved"
