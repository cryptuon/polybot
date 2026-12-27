"""MCP_RATE_LIMIT_PER_MIN and MCP_MAX_DAILY_TRADES are enforced (#36)."""

import asyncio
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from mcp.types import CallToolResult

from polybot.config import get_settings
from polybot.mcp import audit, handlers, limits, server
from polybot.mcp.audit import AuditWriteError, audit_log_path, get_audit_logs
from polybot.mcp.handlers import handle_live_tool, handle_shadow_tool
from polybot.mcp.limits import ToolCallRateLimiter, count_trades_today

SHADOW_BUY = {"market_id": "m1", "side": "YES", "size": 10, "reason": "test"}
SUBMIT_ORDER = {"market_id": "m1", "side": "YES", "action": "BUY", "size": 10, "reason": "test"}


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def audit_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Run in a temp dir so data/mcp_audit.jsonl starts empty."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(get_settings().mcp, "audit_log_enabled", True)
    return tmp_path


def _write_audit(entries: list[dict[str, Any]]) -> None:
    path = audit_log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as f:
        for entry in entries:
            f.write(json.dumps(entry) + "\n")


def _trade_entries(count: int, when: datetime, action: str = "shadow_buy") -> list[dict[str, Any]]:
    return [
        {"timestamp": when.isoformat(), "action": action, "tool": action, "arguments": {}}
        for _ in range(count)
    ]


@pytest.fixture
def fake_executor_client(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    created: list[dict[str, Any]] = []

    class FakeExecutorClient:
        async def connect(self) -> None:
            pass

        async def close(self) -> None:
            pass

        async def submit_order(self, **kwargs: Any) -> dict[str, Any]:
            created.append(kwargs)
            return {"position_id": f"p{len(created)}"}

        async def close_position(
            self, position_id: str, reason: str, *, shadow: bool
        ) -> dict[str, Any]:
            return {"realized_pnl": 0.0}

    import polybot.db.executor_client as executor_client

    monkeypatch.setattr(executor_client, "ExecutorClient", FakeExecutorClient)
    return created


# -- rate limit -------------------------------------------------------------


def test_rate_limiter_sliding_window() -> None:
    clock = FakeClock()
    limiter = ToolCallRateLimiter(3, clock=clock)
    assert [limiter.allow() for _ in range(4)] == [True, True, True, False]

    clock.now += 59.9
    assert limiter.allow() is False  # all three are still inside the window
    clock.now += 0.1  # the first three calls are now exactly 60 s old
    assert limiter.allow() is True


def test_rate_limiter_zero_turns_it_off() -> None:
    limiter = ToolCallRateLimiter(0, clock=FakeClock())
    assert all(limiter.allow() for _ in range(100))


async def test_31st_tool_call_in_a_minute_is_refused_and_audited(
    audit_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    async def fake_handle(name: str, arguments: dict[str, Any]) -> str:
        calls.append(name)
        return json.dumps({"ok": True})

    monkeypatch.setattr(server, "handle_tool_call", fake_handle)
    limit = get_settings().mcp.rate_limit_per_min
    assert limit == 30  # the default the issue refers to
    clock = FakeClock()
    limiter = ToolCallRateLimiter(limit, clock=clock)

    for _ in range(limit):
        result = await server.run_tool_call("get_markets", {}, limiter)
        assert json.loads(result.content[0].text) == {"ok": True}

    refused = await server.run_tool_call("get_markets", {}, limiter)
    assert isinstance(refused, CallToolResult)
    assert refused.is_error is True
    assert "Rate limit exceeded" in refused.content[0].text
    assert len(calls) == limit

    latest = get_audit_logs(tail=1)[0]
    assert latest["action"] == "rate_limited"
    assert "MCP_RATE_LIMIT_PER_MIN" in latest["error"]

    clock.now += 60
    allowed = await server.run_tool_call("get_markets", {}, limiter)
    assert allowed.is_error is False
    assert json.loads(allowed.content[0].text) == {"ok": True}


# -- daily trades -----------------------------------------------------------


def test_count_trades_today_counts_only_todays_trades(audit_dir: Path) -> None:
    now = datetime.utcnow()
    _write_audit(
        _trade_entries(2, now)
        + _trade_entries(1, now, action="submit_order")
        + _trade_entries(5, now - timedelta(days=1))
        + _trade_entries(3, now, action="tool_call")
        + _trade_entries(2, now, action="shadow_close")
    )
    assert count_trades_today(now) == 3


async def test_51st_agent_trade_in_a_utc_day_is_refused(
    audit_dir: Path, fake_executor_client: list[dict[str, Any]]
) -> None:
    limit = get_settings().mcp.max_daily_trades
    assert limit == 50  # the default the issue refers to
    now = datetime.utcnow()
    _write_audit(_trade_entries(limit - 1, now) + _trade_entries(10, now - timedelta(days=1)))

    fiftieth = json.loads(await handle_shadow_tool("shadow_buy", SHADOW_BUY))
    assert fiftieth["success"] is True
    assert count_trades_today() == limit

    refused = json.loads(await handle_shadow_tool("shadow_sell", SHADOW_BUY))
    assert "Daily trade limit reached" in refused["error"]
    assert len(fake_executor_client) == 1  # the refused trade never reached the executor

    latest = get_audit_logs(tail=1)[0]
    assert latest["action"] == "trade_limit_reached"
    assert latest["tool"] == "shadow_sell"
    assert count_trades_today() == limit  # refusals are not counted as trades


async def test_closing_is_allowed_at_the_trade_limit(
    audit_dir: Path, fake_executor_client: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings().mcp, "max_daily_trades", 2)
    _write_audit(_trade_entries(2, datetime.utcnow()))

    result = json.loads(
        await handle_shadow_tool("shadow_close_position", {"position_id": "p1", "size": 0})
    )
    assert result["success"] is True


async def test_submit_order_is_counted_and_limited(
    audit_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings().mcp, "max_daily_trades", 2)
    monkeypatch.setattr(get_settings().mcp, "require_approval", True)
    queued: list[dict[str, Any]] = []

    async def fake_submit_for_approval(**kwargs: Any) -> dict[str, Any]:
        queued.append(kwargs)
        return {"id": f"a{len(queued)}", "expires_at": kwargs["expires_at"]}

    monkeypatch.setattr(handlers, "submit_for_approval", fake_submit_for_approval)

    for _ in range(2):
        result = json.loads(await handle_live_tool("submit_order", SUBMIT_ORDER))
        assert result["status"] == "pending_approval"
    assert count_trades_today() == 2

    refused = json.loads(await handle_live_tool("submit_order", SUBMIT_ORDER))
    assert "Daily trade limit reached" in refused["error"]
    assert len(queued) == 2


async def test_trade_is_refused_when_audit_logging_is_disabled(
    audit_dir: Path,
    fake_executor_client: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings().mcp, "max_daily_trades", 5)
    monkeypatch.setattr(get_settings().mcp, "audit_log_enabled", False)

    refused = json.loads(await handle_shadow_tool("shadow_buy", SHADOW_BUY))
    assert "MCP_AUDIT_LOG_ENABLED is false" in refused["error"]
    assert fake_executor_client == []

    # Closing is not a trade and stays available
    closed = json.loads(
        await handle_shadow_tool("shadow_close_position", {"position_id": "p1", "size": 0})
    )
    assert closed["success"] is True


async def test_trade_is_allowed_without_audit_log_when_the_limit_is_off(
    audit_dir: Path,
    fake_executor_client: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings().mcp, "max_daily_trades", 0)
    monkeypatch.setattr(get_settings().mcp, "audit_log_enabled", False)

    result = json.loads(await handle_shadow_tool("shadow_buy", SHADOW_BUY))
    assert result["success"] is True


async def test_trade_is_refused_when_the_audit_log_cannot_be_read(
    audit_dir: Path,
    fake_executor_client: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _write_audit(_trade_entries(1, datetime.utcnow()))
    real_open = open

    def failing_open(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if "r" in mode and str(file).endswith("mcp_audit.jsonl"):
            raise PermissionError("read denied")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(limits, "open", failing_open, raising=False)

    refused = json.loads(await handle_shadow_tool("shadow_buy", SHADOW_BUY))
    assert "audit log could not be read" in refused["error"]
    assert fake_executor_client == []
    with real_open(audit_log_path()) as f:
        last = json.loads(f.readlines()[-1])
    assert last["action"] == "trade_limit_unavailable"


def test_malformed_audit_lines_are_skipped(
    audit_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    now = datetime.utcnow()
    _write_audit(_trade_entries(2, now))
    with open(audit_log_path(), "a") as f:
        f.write("{not json\n")
        f.write(json.dumps({"action": "shadow_buy", "timestamp": "yesterday"}) + "\n")
        f.write(json.dumps({"action": "shadow_buy"}) + "\n")
        f.write("[1, 2]\n")
    _write_audit(_trade_entries(1, now, action="submit_order"))

    assert count_trades_today(now) == 3
    assert "Skipped 4 malformed line(s)" in caplog.text


def _fail_audit_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    real_open = open

    def failing_open(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        if "a" in mode and str(file).endswith("mcp_audit.jsonl"):
            raise OSError("disk full")
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(audit, "open", failing_open, raising=False)


async def test_shadow_trade_is_not_made_when_its_audit_entry_cannot_be_written(
    audit_dir: Path,
    fake_executor_client: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fail_audit_writes(monkeypatch)

    with pytest.raises(AuditWriteError, match="disk full"):
        await handle_shadow_tool("shadow_buy", SHADOW_BUY)
    assert fake_executor_client == []


async def test_submit_order_is_not_queued_when_its_audit_entry_cannot_be_written(
    audit_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings().mcp, "require_approval", True)
    monkeypatch.setattr(get_settings().mcp, "ai_trading_mode", "live")
    queued: list[dict[str, Any]] = []

    async def fake_submit_for_approval(**kwargs: Any) -> dict[str, Any]:
        queued.append(kwargs)
        return {"id": "a1", "expires_at": kwargs["expires_at"]}

    monkeypatch.setattr(handlers, "submit_for_approval", fake_submit_for_approval)
    _fail_audit_writes(monkeypatch)

    result = await server.run_tool_call("submit_order", SUBMIT_ORDER, ToolCallRateLimiter(0))
    assert isinstance(result, CallToolResult)
    assert result.is_error is True
    assert "Failed to write audit log" in result.content[0].text
    assert queued == []


async def test_concurrent_trades_cannot_overshoot_the_daily_limit(
    audit_dir: Path,
    fake_executor_client: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings().mcp, "max_daily_trades", 3)
    real_record_trade = handlers.record_trade

    async def slow_record_trade(tool: str, arguments: dict[str, Any]) -> None:
        await asyncio.sleep(0)  # let other calls run between the check and the record
        await real_record_trade(tool, arguments)

    monkeypatch.setattr(handlers, "record_trade", slow_record_trade)

    results = await asyncio.gather(
        *(handle_shadow_tool("shadow_buy", SHADOW_BUY) for _ in range(8))
    )
    outcomes = [json.loads(r) for r in results]
    assert sum(1 for o in outcomes if o.get("success")) == 3
    assert sum(1 for o in outcomes if "Daily trade limit reached" in o.get("error", "")) == 5
    assert len(fake_executor_client) == 3
    assert count_trades_today() == 3


# -- daily loss -------------------------------------------------------------


async def _save_agent_position(
    *,
    strategy: str = "mcp_agent",
    realized_pnl: float = 0.0,
    unrealized_pnl: float | None = None,
    closed_at: datetime | None = None,
) -> None:
    from polybot.db.sqlite_store import SQLiteStore
    from polybot.models.position import Position, PositionStatus

    store = SQLiteStore()
    await store.connect()
    try:
        position = Position(
            market_id="m1",
            token_id="t1",
            side="YES",
            size=10.0,
            entry_price=0.5,
            strategy=strategy,
            realized_pnl=realized_pnl,
            unrealized_pnl=unrealized_pnl,
        )
        position_id = await store.save_position(position)
        if closed_at is not None:
            stored = await store.get_position(position_id)
            assert stored is not None
            stored.status = PositionStatus.CLOSED
            stored.closed_at = closed_at
            await store.save_position(stored)
    finally:
        await store.close()


def _queue_submits(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    queued: list[dict[str, Any]] = []
    monkeypatch.setattr(get_settings().mcp, "require_approval", True)

    async def fake_submit_for_approval(**kwargs: Any) -> dict[str, Any]:
        queued.append(kwargs)
        return {"id": f"a{len(queued)}", "expires_at": kwargs["expires_at"]}

    monkeypatch.setattr(handlers, "submit_for_approval", fake_submit_for_approval)
    return queued


async def test_live_order_refused_at_daily_loss_limit(
    audit_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings().mcp, "daily_loss_limit_usd", 50.0)
    queued = _queue_submits(monkeypatch)
    await _save_agent_position(unrealized_pnl=-49.5)

    allowed = json.loads(await handle_live_tool("submit_order", SUBMIT_ORDER))
    assert allowed["status"] == "pending_approval"
    assert len(queued) == 1

    await _save_agent_position(realized_pnl=-0.5)
    refused = json.loads(await handle_live_tool("submit_order", SUBMIT_ORDER))
    assert "Daily loss limit reached" in refused["error"]
    assert "MCP_DAILY_LOSS_LIMIT_USD" in refused["error"]
    assert len(queued) == 1
    latest = get_audit_logs(tail=1)[0]
    assert latest["action"] == "loss_limit_reached"
    assert latest["tool"] == "submit_order"


async def test_closed_agent_losses_count_only_for_the_current_utc_day(
    audit_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings().mcp, "daily_loss_limit_usd", 50.0)
    queued = _queue_submits(monkeypatch)
    now = datetime.utcnow()
    await _save_agent_position(realized_pnl=-100.0, closed_at=now - timedelta(days=1))
    await _save_agent_position(strategy="momentum", realized_pnl=-100.0, closed_at=now)

    allowed = json.loads(await handle_live_tool("submit_order", SUBMIT_ORDER))
    assert allowed["status"] == "pending_approval"
    assert len(queued) == 1

    await _save_agent_position(strategy="ai_agent_approved", realized_pnl=-50.0, closed_at=now)
    refused = json.loads(await handle_live_tool("submit_order", SUBMIT_ORDER))
    assert "Daily loss limit reached" in refused["error"]
    assert len(queued) == 1
