"""Agents must not be able to approve their own trades or take strategies live."""

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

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
def approvals_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(approval, "_pending_approvals", {})
    executed: list[dict[str, Any]] = []

    async def fake_execute(record: dict[str, Any]) -> dict[str, Any]:
        executed.append(record)
        return {"success": True}

    monkeypatch.setattr(approval, "_execute_approved_trade", fake_execute)
    return tmp_path


def _simulate_new_process() -> dict[str, dict[str, Any]]:
    """Swap in an empty in-memory store, as a fresh CLI process would have."""
    stale = dict(approval._pending_approvals)
    approval._pending_approvals.clear()
    return stale


async def test_cli_process_can_approve_trade_created_by_mcp_process(approvals_dir: Path) -> None:
    created = await approval.submit_for_approval(
        order_type="submit_order",
        arguments={"market_id": "m", "side": "YES", "action": "BUY", "size": 1, "reason": "t"},
        expires_at=utcnow() + timedelta(minutes=5),
    )
    _simulate_new_process()

    result = await approval.approve_trade(created["id"], approved_by="cli_operator")
    assert result["status"] == approval.ApprovalStatus.APPROVED.value


async def test_mcp_process_does_not_resurrect_approved_trade(approvals_dir: Path) -> None:
    first = await approval.submit_for_approval(
        order_type="submit_order",
        arguments={"market_id": "m", "side": "YES", "action": "BUY", "size": 1, "reason": "t"},
        expires_at=utcnow() + timedelta(minutes=5),
    )
    mcp_memory = _simulate_new_process()

    # A human approves in a separate CLI process.
    await approval.approve_trade(first["id"], approved_by="cli_operator")

    # Back in the MCP process (stale memory still says "pending"), the agent
    # submits another trade. The first one must stay approved on disk.
    approval._pending_approvals.clear()
    approval._pending_approvals.update(mcp_memory)
    await approval.submit_for_approval(
        order_type="submit_order",
        arguments={"market_id": "m2", "side": "YES", "action": "BUY", "size": 1, "reason": "t"},
        expires_at=utcnow() + timedelta(minutes=5),
    )

    on_disk = json.loads((approvals_dir / "data" / "mcp_approvals.json").read_text())
    assert on_disk[first["id"]]["status"] == approval.ApprovalStatus.APPROVED.value
    with pytest.raises(ValueError):
        await approval.approve_trade(first["id"])
