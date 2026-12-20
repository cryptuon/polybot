"""MCP_RATE_LIMIT_PER_MIN and MCP_MAX_DAILY_TRADES are enforced (#36)."""

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from mcp.types import CallToolResult

from polybot.config import get_settings
from polybot.mcp import handlers, server
from polybot.mcp.audit import audit_log_path, get_audit_logs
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
def fake_state_client(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    created: list[dict[str, Any]] = []

    class FakeStateClient:
        async def connect(self) -> None:
            pass

        async def close(self) -> None:
            pass

        async def create_shadow_position(self, **kwargs: Any) -> dict[str, Any]:
            created.append(kwargs)
            return {"position_id": f"p{len(created)}"}

        async def close_shadow_position(self, position_id: str) -> dict[str, Any]:
            return {"realized_pnl": 0.0}

    import polybot.db.state_client as state_client

    monkeypatch.setattr(state_client, "StateClient", FakeStateClient)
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
        assert json.loads(result[0].text) == {"ok": True}

    refused = await server.run_tool_call("get_markets", {}, limiter)
    assert isinstance(refused, CallToolResult)
    assert refused.isError is True
    assert "Rate limit exceeded" in refused.content[0].text
    assert len(calls) == limit

    latest = get_audit_logs(tail=1)[0]
    assert latest["action"] == "rate_limited"
    assert "MCP_RATE_LIMIT_PER_MIN" in latest["error"]

    clock.now += 60
    allowed = await server.run_tool_call("get_markets", {}, limiter)
    assert json.loads(allowed[0].text) == {"ok": True}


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
    audit_dir: Path, fake_state_client: list[dict[str, Any]]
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
    assert len(fake_state_client) == 1  # the refused trade never reached the state service

    latest = get_audit_logs(tail=1)[0]
    assert latest["action"] == "trade_limit_reached"
    assert latest["tool"] == "shadow_sell"
    assert count_trades_today() == limit  # refusals are not counted as trades


async def test_closing_is_allowed_at_the_trade_limit(
    audit_dir: Path, fake_state_client: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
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


async def test_trade_limit_is_off_when_audit_logging_is_disabled(
    audit_dir: Path,
    fake_state_client: list[dict[str, Any]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(get_settings().mcp, "max_daily_trades", 1)
    _write_audit(_trade_entries(1, datetime.utcnow()))
    monkeypatch.setattr(get_settings().mcp, "audit_log_enabled", False)

    result = json.loads(await handle_shadow_tool("shadow_buy", SHADOW_BUY))
    assert result["success"] is True
    assert "not enforced while MCP_AUDIT_LOG_ENABLED is false" in caplog.text
