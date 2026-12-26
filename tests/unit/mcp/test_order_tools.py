"""Exercise MCP tools through the real clients and executor with in-memory NNG."""

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from click.testing import CliRunner

from polybot.cli import cli
from polybot.config import ShadowFillAssumption, get_settings
from polybot.core.nng import NNGRequester
from polybot.core.shadow_tracker import ShadowPositionTracker
from polybot.db.state_client import StateClient
from polybot.mcp import approval
from polybot.mcp.tools import get_live_tools, get_shadow_tools, handle_tool_call
from polybot.models.position import Position
from polybot.services.executor import ExecutorService

BUY = {"market_id": "m", "side": "NO", "size": 4, "reason": "test"}
ORDER = {**BUY, "action": "BUY", "confidence": 0.7}
SLIPPAGE_BPS = 25
FEE_RATE = 0.07


def paper_pnl(action: str, entry: float, exit: float, size: float) -> float:
    """Realized PnL after shadow slippage and taker fees on both fills."""
    sign = 1 if action == "BUY" else -1
    slip = SLIPPAGE_BPS / 10000
    entry_fill = entry * (1 + sign * slip)
    exit_fill = exit * (1 - sign * slip)

    def fee(price: float) -> float:
        return FEE_RATE * price * (1 - price) * size

    return sign * (exit_fill - entry_fill) * size - fee(entry_fill) - fee(exit_fill)


@pytest.fixture
def executor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ExecutorService:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(approval, "_pending_approvals", {})
    settings = get_settings().mcp
    monkeypatch.setattr(settings, "ai_trading_mode", "live")
    monkeypatch.setattr(settings, "require_approval", False)
    monkeypatch.setattr(settings, "allow_cli_execution", True)
    monkeypatch.setattr(settings, "audit_log_enabled", True)
    service = ExecutorService()
    service._running = True
    service._shadow_tracker = ShadowPositionTracker(
        fill_assumption=ShadowFillAssumption.CROSS_SPREAD,
        slippage_bps=SLIPPAGE_BPS,
        apply_fees=True,
        fee_rate=FEE_RATE,
    )
    service._state_client = StateClient()
    service._validate_risk = Mock(return_value=True)
    service._place_order = AsyncMock(return_value={"success": True, "order_id": "o"})
    service.cancel_order = AsyncMock(return_value=True)

    async def request(self: NNGRequester, msg: dict[str, Any]) -> dict[str, Any]:
        if msg.get("query_type") == "get_market":
            return {
                "success": True,
                "data": {
                    "id": "m",
                    "question": "?",
                    "outcome_yes_token": "y",
                    "outcome_no_token": "n",
                    "yes_price": 0.6,
                    "no_price": 0.4,
                },
            }
        if msg.get("query_type") == "get_strategy_config":
            assert msg["params"]["name"] == "mcp_agent"
            return {"success": True, "data": {"shadow": False}}

        async def requests() -> AsyncIterator[dict[str, Any]]:
            yield msg

        service._request_replier = Mock(requests=requests, reply=AsyncMock())
        await service._handle_requests()
        return service._request_replier.reply.call_args.args[0]

    monkeypatch.setattr(NNGRequester, "open", AsyncMock())
    monkeypatch.setattr(NNGRequester, "request", request)
    return service


async def test_shadow_tools_always_simulate(executor: ExecutorService) -> None:
    assert {t.name for t in get_shadow_tools()} == {
        "shadow_buy",
        "shadow_sell",
        "shadow_close_position",
    }
    for name, action in [("shadow_buy", "BUY"), ("shadow_sell", "SELL")]:
        result = json.loads(await handle_tool_call(name, BUY))
        (position,) = executor.get_shadow_positions("mcp_agent")
        assert position["id"] == result["position_id"]
        assert (position["token_id"], position["side"], position["size"]) == ("n", action, 10)
        market = await executor._state_client.get_market("m")
        market.no_price = 0.5
        executor._state_client.get_market = AsyncMock(return_value=market)
        closed = json.loads(
            await handle_tool_call("shadow_close_position", {"position_id": position["id"]})
        )
        # Paper fills cross the spread with slippage and pay fees, so PnL is
        # below the frictionless 0.4 -> 0.5 move of +/-1.
        expected = paper_pnl(action, 0.4, 0.5, 10)
        assert closed["realized_pnl"] == pytest.approx(expected, abs=1e-4)
        assert closed["realized_pnl"] < (1 if action == "BUY" else -1)
        assert not executor.get_shadow_positions("mcp_agent")
    executor._place_order.assert_not_awaited()


async def test_live_tools(executor: ExecutorService) -> None:
    assert {t.name for t in get_live_tools()} == {"submit_order", "cancel_order", "close_position"}
    result = json.loads(await handle_tool_call("submit_order", {**ORDER, "price": 0.5}))
    assert result["success"] and result["order_id"] == "o"
    signal = executor._place_order.await_args.args[0]
    assert (signal.strategy, signal.token_id, signal.size, signal.price) == (
        "mcp_agent",
        "n",
        8,
        0.5,
    )
    executor._pending_orders["o"] = Mock(strategy="mcp_agent")
    assert json.loads(await handle_tool_call("cancel_order", {"order_id": "o"}))["success"]
    executor.cancel_order.assert_awaited_once_with("o")
    executor._open_positions["m:n"] = Position(
        id=7, market_id="m", token_id="n", side="NO", size=3, entry_price=0.3, strategy="mcp_agent"
    )
    assert json.loads(
        await handle_tool_call("close_position", {"position_id": "7", "reason": "exit"})
    )["success"]
    close = executor._place_order.await_args.args[0]
    assert (close.action, close.size, close.token_id) == ("SELL", 3, "n")


def test_only_cli_approval_sends_order(
    executor: ExecutorService, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings().mcp, "require_approval", True)
    queued = json.loads(asyncio.run(handle_tool_call("submit_order", ORDER)))
    assert queued["status"] == "pending_approval"
    assert executor._request_replier is None
    approval._pending_approvals.clear()
    result = CliRunner().invoke(cli, ["mcp", "approve", queued["approval_id"]])
    assert result.exit_code == 0, result.output
    executor._place_order.assert_awaited_once()
    assert approval.get_approval(queued["approval_id"])["status"] == "approved"


async def test_execution_failure_persisted(
    executor: ExecutorService, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings().mcp, "require_approval", True)
    queued = json.loads(await handle_tool_call("submit_order", ORDER))
    executor._place_order.side_effect = RuntimeError("venue unavailable")
    with pytest.raises(RuntimeError, match="venue unavailable"):
        await approval.approve_trade(queued["approval_id"])
    approval._pending_approvals.clear()
    record = approval.get_approval(queued["approval_id"])
    assert record["status"] == "failed"
    assert "venue unavailable" in record["execution_error"]


async def test_missing_config_simulates(executor: ExecutorService) -> None:
    executor._state_client.get_strategy_config = AsyncMock(return_value=None)
    result = json.loads(await handle_tool_call("submit_order", ORDER))
    assert result["status"] == "shadow"
    executor._place_order.assert_not_awaited()


def test_only_human_can_enable_live_mcp(
    executor: ExecutorService, monkeypatch: pytest.MonkeyPatch
) -> None:
    save = AsyncMock()
    monkeypatch.setattr(StateClient, "save_strategy_config", save)
    monkeypatch.setattr(StateClient, "get_strategy_config", AsyncMock(return_value=None))
    args = {"name": "mcp_agent", "enabled": False}
    denied = asyncio.run(handle_tool_call("strategy_set_shadow", args))
    assert "error" in json.loads(denied)
    save.assert_not_awaited()
    result = CliRunner().invoke(cli, ["strategy", "shadow", "mcp_agent", "--disable"])
    assert result.exit_code == 0, result.output
    save.assert_awaited_once_with(name="mcp_agent", enabled=False, config={}, shadow=False)


@pytest.mark.parametrize("tool", ["shadow_buy", "shadow_sell"])
async def test_paper_tools_skip_the_approval_queue(
    executor: ExecutorService, monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    """Current behaviour (#178): paper orders and closes run at once, with nothing to approve."""
    settings = get_settings().mcp
    monkeypatch.setattr(settings, "ai_trading_mode", "shadow")
    monkeypatch.setattr(settings, "require_approval", True)

    opened = json.loads(await handle_tool_call(tool, BUY))
    assert approval.get_pending_approvals() == []
    (position,) = executor.get_shadow_positions("mcp_agent")
    assert position["id"] == opened["position_id"]

    closed = json.loads(
        await handle_tool_call("shadow_close_position", {"position_id": position["id"]})
    )
    assert closed["success"]
    assert approval.get_pending_approvals() == []
    assert executor.get_shadow_positions("mcp_agent") == []


@pytest.mark.parametrize("stored_shadow", [True, False])
@pytest.mark.parametrize("tool", ["shadow_buy", "shadow_sell"])
async def test_paper_orders_stay_paper_through_approval(
    executor: ExecutorService, monkeypatch: pytest.MonkeyPatch, tool: str, stored_shadow: bool
) -> None:
    """Invariant (#178): holds whether or not the paper tools use the approval queue."""
    monkeypatch.setattr(get_settings().mcp, "require_approval", True)
    executor._state_client.get_strategy_config = AsyncMock(return_value={"shadow": stored_shadow})

    async def approve_pending() -> None:
        for record in approval.get_pending_approvals():
            await approval.approve_trade(record["id"])

    await handle_tool_call(tool, BUY)
    await approve_pending()
    executor._place_order.assert_not_awaited()
    (position,) = executor.get_shadow_positions("mcp_agent")

    await handle_tool_call("shadow_close_position", {"position_id": position["id"]})
    await approve_pending()
    executor._place_order.assert_not_awaited()
    assert executor.get_shadow_positions("mcp_agent") == []


@pytest.mark.parametrize(
    ("shadow_when_queued", "shadow_when_approved"),
    [(True, True), (True, False), (False, True), (False, False)],
)
async def test_queued_order_follows_the_flag_stored_at_approval(
    executor: ExecutorService,
    monkeypatch: pytest.MonkeyPatch,
    shadow_when_queued: bool,
    shadow_when_approved: bool,
) -> None:
    """Current behaviour (#178): the queue does not record paper or live.

    In the (True, False) case an order queued while the agent was on paper goes out live.
    """
    monkeypatch.setattr(get_settings().mcp, "require_approval", True)
    stored = {"shadow": shadow_when_queued}
    executor._state_client.get_strategy_config = AsyncMock(return_value=stored)
    queued = json.loads(await handle_tool_call("submit_order", ORDER))

    stored["shadow"] = shadow_when_approved
    result = await approval.approve_trade(queued["approval_id"])

    assert "shadow" not in result["arguments"]
    if shadow_when_approved:
        assert result["execution_result"]["status"] == "shadow"
        executor._place_order.assert_not_awaited()
        assert len(executor.get_shadow_positions("mcp_agent")) == 1
    else:
        assert result["execution_result"]["status"] == "submitted"
        executor._place_order.assert_awaited_once()
        assert executor.get_shadow_positions("mcp_agent") == []


async def test_approval_ignores_a_paper_marker(
    executor: ExecutorService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Current behaviour (#178): a queued order marked as paper is still sent as a live one."""
    monkeypatch.setattr(get_settings().mcp, "require_approval", True)
    queued = json.loads(await handle_tool_call("submit_order", {**ORDER, "shadow": True}))
    result = await approval.approve_trade(queued["approval_id"])
    assert result["arguments"]["shadow"] is True
    executor._place_order.assert_awaited_once()
    assert result["execution_result"]["status"] == "submitted"
    assert executor.get_shadow_positions("mcp_agent") == []


async def test_approved_close_does_not_find_a_paper_position(
    executor: ExecutorService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Current behaviour (#178): an approved close only looks at live positions."""
    opened = json.loads(await handle_tool_call("shadow_buy", BUY))
    monkeypatch.setattr(get_settings().mcp, "require_approval", True)
    queued = json.loads(
        await handle_tool_call(
            "close_position", {"position_id": opened["position_id"], "reason": "exit"}
        )
    )
    with pytest.raises(RuntimeError, match="MCP position not found"):
        await approval.approve_trade(queued["approval_id"])
    assert approval.get_approval(queued["approval_id"])["status"] == "failed"
    executor._place_order.assert_not_awaited()
    (position,) = executor.get_shadow_positions("mcp_agent")
    assert position["id"] == opened["position_id"]


async def test_approved_close_is_refused_while_the_agent_is_on_paper(
    executor: ExecutorService, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Current behaviour: closing a live position fails if the stored flag is paper."""
    monkeypatch.setattr(get_settings().mcp, "require_approval", True)
    executor._state_client.get_strategy_config = AsyncMock(return_value={"shadow": True})
    executor._open_positions["m:n"] = Position(
        id=7, market_id="m", token_id="n", side="NO", size=3, entry_price=0.3, strategy="mcp_agent"
    )
    queued = json.loads(
        await handle_tool_call("close_position", {"position_id": "7", "reason": "exit"})
    )
    with pytest.raises(RuntimeError, match="MCP live trading disabled"):
        await approval.approve_trade(queued["approval_id"])
    assert approval.get_approval(queued["approval_id"])["status"] == "failed"
    executor._place_order.assert_not_awaited()
