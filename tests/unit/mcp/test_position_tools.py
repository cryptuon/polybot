"""Read-only MCP position tools handle Position models and stored status values."""

import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from polybot.db import state_client
from polybot.db.sqlite_store import SQLiteStore
from polybot.mcp.handlers import handle_readonly_tool
from polybot.models.position import Position


@pytest.fixture
async def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[SQLiteStore]:
    """A SQLite store with two open positions and one closed, behind a fake StateClient."""
    db = SQLiteStore(tmp_path / "state.db")
    await db.connect()
    await db.save_position(
        Position(
            market_id="m1", token_id="t1", side="YES", size=10, entry_price=0.4, strategy="arb"
        )
    )
    await db.save_position(
        Position(
            market_id="m2",
            token_id="t2",
            side="NO",
            size=5,
            entry_price=0.2,
            strategy="momentum",
        )
    )
    closed_id = await db.save_position(
        Position(market_id="m3", token_id="t3", side="YES", size=4, entry_price=0.5, strategy="arb")
    )
    await db.close_position(closed_id, exit_price=0.6)

    class _StoreBackedStateClient:
        """Answers get_positions from the store, as the state service does."""

        async def connect(self) -> None:
            pass

        async def close(self) -> None:
            pass

        async def get_positions(self, **kwargs: Any) -> list[Position]:
            return await db.get_positions(**kwargs)

        async def get_open_positions(self, strategy: str | None = None) -> list[Position]:
            return await db.get_open_positions(strategy=strategy)

    monkeypatch.setattr(state_client, "StateClient", _StoreBackedStateClient)
    yield db
    await db.close()


async def _call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = json.loads(await handle_readonly_tool(name, arguments))
    return result


async def test_get_positions_defaults_to_open(store: SQLiteStore) -> None:
    result = await _call("get_positions", {})

    assert result["count"] == 2
    assert {p["market_id"] for p in result["positions"]} == {"m1", "m2"}
    assert all(p["status"] == "OPEN" for p in result["positions"])


async def test_get_positions_closed_and_all(store: SQLiteStore) -> None:
    closed = await _call("get_positions", {"status": "closed"})
    everything = await _call("get_positions", {"status": "all"})

    assert [p["market_id"] for p in closed["positions"]] == ["m3"]
    assert everything["count"] == 3


async def test_get_positions_filters_by_strategy(store: SQLiteStore) -> None:
    result = await _call("get_positions", {"strategy": "arb"})

    assert [p["market_id"] for p in result["positions"]] == ["m1"]


async def test_get_positions_returns_json_values(store: SQLiteStore) -> None:
    position = (await _call("get_positions", {"strategy": "momentum"}))["positions"][0]

    assert position["size"] == 5
    assert position["entry_price"] == 0.2
    assert isinstance(position["opened_at"], str)


async def test_get_risk_status_counts_open_exposure(store: SQLiteStore) -> None:
    result = await _call("get_risk_status", {})

    assert result["open_positions"] == 2
    assert result["total_exposure_usd"] == pytest.approx(10 * 0.4 + 5 * 0.2)


async def test_get_risk_status_counts_more_than_100_open_positions(store: SQLiteStore) -> None:
    for i in range(99):
        await store.save_position(
            Position(market_id=f"x{i}", token_id=f"y{i}", side="YES", size=2, entry_price=0.5)
        )

    result = await _call("get_risk_status", {})

    assert result["open_positions"] == 101
    assert result["total_exposure_usd"] == pytest.approx(10 * 0.4 + 5 * 0.2 + 99 * 2 * 0.5)
