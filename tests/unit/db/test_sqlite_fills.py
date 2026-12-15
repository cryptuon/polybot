"""Execution deduplication and position updates share one database transaction."""

from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from polybot.db.sqlite_store import SQLiteStore
from polybot.db.state_client import StateClient
from polybot.models.order import OrderSide
from polybot.models.position import Position
from polybot.models.trade import Trade
from polybot.services.state import StateService


def position() -> Position:
    return Position(market_id="m", token_id="t", side="YES", size=2, entry_price=0.4)


def trade() -> Trade:
    return Trade(
        id="trade:order",
        order_id="order",
        market_id="m",
        token_id="t",
        side=OrderSide.BUY,
        size=2,
        price=0.4,
        notional=0.8,
    )


async def test_atomic_fill_roundtrip_through_state_client_and_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with SQLiteStore(tmp_path / "state.db") as store:
        service = StateService()
        service._sqlite = store
        client = StateClient()
        monkeypatch.setattr(client, "_query", service._execute_query)
        pos = position()
        pos.id = await client.save_trade_and_position(trade(), pos)
        assert pos.id is not None
        assert (await client.get_trade(trade().id)).size == 2
        assert (await client.get_position(pos.id)).size == 2
        duplicate = pos.model_copy(update={"size": 99})
        assert await client.save_trade_and_position(trade(), duplicate) is None
        assert (await client.get_position(pos.id)).size == 2


async def test_position_write_failure_rolls_back_trade_and_can_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with SQLiteStore(tmp_path / "state.db") as store:
        original_write = store._write_position
        monkeypatch.setattr(
            store, "_write_position", AsyncMock(side_effect=RuntimeError("disk failure"))
        )
        pos = position()
        with pytest.raises(RuntimeError, match="disk failure"):
            await store.save_trade_and_position(trade(), pos)
        assert await store.get_trade(trade().id) is None
        assert await store.get_open_positions() == []
        assert pos.id is None
        monkeypatch.setattr(store, "_write_position", original_write)
        assert await store.save_trade_and_position(trade(), pos) is not None


async def test_updated_average_entry_price_survives_reload(tmp_path: Path) -> None:
    async with SQLiteStore(tmp_path / "state.db") as store:
        pos = position()
        pos.id = await store.save_position(pos)
        pos.size = 4
        pos.entry_price = 0.5
        await store.save_trade_and_position(trade(), pos)
        restored = await store.get_position(pos.id)
        assert restored.entry_price == 0.5
        assert restored.size == 4


async def test_duplicate_remains_noop_after_reopening_database(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    pos = position()
    async with SQLiteStore(path) as store:
        pos.id = await store.save_trade_and_position(trade(), pos)
    async with SQLiteStore(path) as store:
        pos.size = 99
        assert await store.save_trade_and_position(trade(), pos) is None
        assert (await store.get_position(pos.id)).size == 2


async def test_missing_position_cannot_commit_trade_alone(tmp_path: Path) -> None:
    async with SQLiteStore(tmp_path / "state.db") as store:
        pos = position()
        pos.id = 404
        with pytest.raises(RuntimeError, match="position"):
            await store.save_trade_and_position(trade(), pos)
        assert await store.get_trade("trade:order") is None


async def test_failed_standalone_save_does_not_poison_next_fill(tmp_path: Path) -> None:
    async with SQLiteStore(tmp_path / "state.db") as store:
        with pytest.raises(RuntimeError, match="position"):
            await store.save_position(position().model_copy(update={"id": 404}))
        assert await store.save_trade_and_position(trade(), position()) is not None


async def test_late_fill_cannot_reopen_closed_position(tmp_path: Path) -> None:
    async with SQLiteStore(tmp_path / "state.db") as store:
        pos = position()
        pos.realized_pnl = 0.39
        pos.unrealized_pnl = 0.4
        pos.id = await store.save_position(pos)
        closed = await store.close_position(pos.id, 0.6)
        assert closed.realized_pnl == pytest.approx(0.79)
        assert closed.unrealized_pnl == 0
        with pytest.raises(RuntimeError, match="closed position"):
            await store.save_trade_and_position(trade(), pos)
        assert not await store.get_open_positions()
        assert await store.get_trade("trade:order") is None
