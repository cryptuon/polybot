"""Strategy-assessment MCP tools return JSON instead of failing (#74)."""

import asyncio
import json
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from polybot.db import duckdb_store, state_client, strategy_logs_client
from polybot.db.duckdb_store import DuckDBStore
from polybot.mcp import handlers
from polybot.mcp.handlers import handle_assessment_tool, handle_readonly_tool
from polybot.mcp.tools import get_assessment_tools
from polybot.utils.time import utcnow


class _FakeLogsClient:
    """Stands in for StrategyLogsClient; records queries, returns canned logs."""

    calls: list[dict[str, Any]] = []
    logs: list[dict[str, Any]] = []
    fail = False
    hang = False
    closed = 0

    async def connect(self) -> None:
        if _FakeLogsClient.fail:
            raise RuntimeError("no strategy logs service")
        if _FakeLogsClient.hang:
            await asyncio.Event().wait()  # like an NNG request with no peer

    async def close(self) -> None:
        _FakeLogsClient.closed += 1

    async def get_logs(self, **kwargs: Any) -> list[dict[str, Any]]:
        _FakeLogsClient.calls.append(kwargs)
        return list(_FakeLogsClient.logs)


class _DownStateClient:
    async def connect(self) -> None:
        raise RuntimeError("no state service")

    async def close(self) -> None:
        pass


class _HangingStateClient:
    async def connect(self) -> None:
        await asyncio.Event().wait()  # like an NNG request with no peer

    async def close(self) -> None:
        pass


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[DuckDBStore]:
    """A fresh DuckDB file and no running services."""
    db = DuckDBStore(db_path=tmp_path / "data" / "polybot.duckdb")
    db.connect()
    monkeypatch.setattr(duckdb_store, "_store", db)
    monkeypatch.setattr(strategy_logs_client, "StrategyLogsClient", _FakeLogsClient)
    monkeypatch.setattr(state_client, "StateClient", _DownStateClient)
    monkeypatch.setattr(_FakeLogsClient, "calls", [])
    monkeypatch.setattr(_FakeLogsClient, "logs", [])
    monkeypatch.setattr(_FakeLogsClient, "fail", False)
    monkeypatch.setattr(_FakeLogsClient, "hang", False)
    monkeypatch.setattr(_FakeLogsClient, "closed", 0)
    yield db
    db.close()


async def _call(name: str, **arguments: Any) -> dict[str, Any]:
    return json.loads(await handle_assessment_tool(name, arguments))


@pytest.mark.parametrize("tool", [t.name for t in get_assessment_tools()])
async def test_every_assessment_tool_returns_json_on_fresh_data(
    store: DuckDBStore, tool: str
) -> None:
    result = await _call(tool, strategy="arbitrage")
    assert isinstance(result, dict)


async def test_every_assessment_tool_returns_json_when_services_are_down(
    store: DuckDBStore,
) -> None:
    _FakeLogsClient.fail = True
    for tool in get_assessment_tools():
        result = await _call(tool.name, strategy="arbitrage")
        assert isinstance(result, dict)


async def test_strategy_logs_all_means_no_type_filter(store: DuckDBStore) -> None:
    _FakeLogsClient.logs = [{"id": 1, "message": "scan", "timestamp": datetime(2026, 12, 1)}]
    result = await _call("get_strategy_logs", strategy="arbitrage", limit=5)
    assert result["count"] == 1
    assert "error" not in result
    assert _FakeLogsClient.calls == [{"strategy": "arbitrage", "log_type": None, "limit": 5}]


async def test_strategy_logs_passes_log_type(store: DuckDBStore) -> None:
    await _call("get_strategy_logs", strategy="arbitrage", log_type="error")
    assert _FakeLogsClient.calls[0]["log_type"] == "error"


async def test_strategy_logs_rejects_unknown_log_type(store: DuckDBStore) -> None:
    result = await _call("get_strategy_logs", strategy="arbitrage", log_type="nope")
    assert "error" in result
    assert _FakeLogsClient.calls == []


async def test_strategy_signals_read_signal_logs(store: DuckDBStore) -> None:
    _FakeLogsClient.logs = [{"id": 7, "log_type": "signal"}]
    result = await _call("get_strategy_signals", strategy="momentum", limit=3)
    assert result["signals"] == [{"id": 7, "log_type": "signal"}]
    assert _FakeLogsClient.calls == [{"strategy": "momentum", "log_type": "signal", "limit": 3}]


async def test_logs_service_down_gives_empty_list_and_error(store: DuckDBStore) -> None:
    _FakeLogsClient.fail = True
    result = await _call("get_strategy_logs", strategy="arbitrage")
    assert result["logs"] == []
    assert result["count"] == 0
    assert "unavailable" in result["error"]


async def test_services_that_never_reply_time_out_with_an_error(
    store: DuckDBStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(handlers, "SERVICE_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(state_client, "StateClient", _HangingStateClient)
    _FakeLogsClient.hang = True

    logs = await asyncio.wait_for(_call("get_strategy_logs", strategy="arbitrage"), timeout=5)
    config = await asyncio.wait_for(_call("get_strategy_config", strategy="arbitrage"), timeout=5)

    assert logs["logs"] == []
    assert logs["error"] == "Strategy logs service unavailable: no reply within 0.05s"
    assert _FakeLogsClient.closed == 1
    assert config["config"] == {}
    assert config["error"] == "State service unavailable: no reply within 0.05s"


async def test_strategy_performance_is_per_strategy(store: DuckDBStore) -> None:
    today = utcnow()
    store.update_daily_stats(
        "arbitrage", today, trades=4, wins=3, losses=1, pnl=12.5, volume=100, fees=1
    )
    store.update_daily_stats(
        "momentum", today, trades=2, wins=0, losses=2, pnl=-5, volume=40, fees=0.5
    )

    result = await _call("get_strategy_performance", strategy="arbitrage", days=7)
    assert result["strategy"] == "arbitrage"
    assert result["total_trades"] == 4
    assert result["win_rate"] == 0.75
    assert result["total_pnl"] == 12.5

    compared = await _call("compare_strategies", days=7)
    by_name = {row["strategy"]: row for row in compared["strategies"]}
    assert by_name["arbitrage"]["total_pnl"] == 12.5
    assert by_name["momentum"]["total_pnl"] == -5
    assert compared["strategies"][0]["strategy"] == "arbitrage"


async def test_analyze_strategy_uses_performance_and_logs(store: DuckDBStore) -> None:
    _FakeLogsClient.logs = [{"id": 1}, {"id": 2}]
    result = await _call("analyze_strategy", strategy="arbitrage")
    assert result["performance"]["total_trades"] == 0
    assert result["recent_activity"] == 2
    assert "No trades recorded in analysis period" in result["observations"]


async def test_shadow_performance_description_says_what_it_sums(store: DuckDBStore) -> None:
    from polybot.mcp.tools import get_readonly_tools

    tool = next(t for t in get_readonly_tools() if t.name == "get_shadow_performance")
    assert "not separated" in (tool.description or "")
    result = json.loads(await handle_readonly_tool("get_shadow_performance", {"days": 7}))
    assert result["total_trades"] == 0
