"""Realized PnL sign for live (YES/NO) and shadow (BUY/SELL) positions."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from polybot.db.sqlite_store import SQLiteStore
from polybot.models.position import Position


@pytest.mark.parametrize(
    ("side", "expected"),
    [("YES", 2.0), ("NO", 2.0), ("BUY", 2.0), ("SELL", -2.0)],
)
async def test_close_position_pnl_sign(tmp_path: Path, side: str, expected: float) -> None:
    store = SQLiteStore(db_path=tmp_path / "state.db")
    await store.connect()
    try:
        pos_id = await store.save_position(
            Position(market_id="m", token_id="t", side=side, size=10, entry_price=0.4)
        )
        closed = await store.close_position(pos_id, exit_price=0.6)
        assert closed is not None
        assert closed.realized_pnl == pytest.approx(expected)
    finally:
        await store.close()


async def test_legacy_position_opened_at_is_utc(tmp_path: Path) -> None:
    store = SQLiteStore(db_path=tmp_path / "state.db")
    await store.connect()
    try:
        position = Position(market_id="m", token_id="t", side="BUY", size=10, entry_price=0.5)
        position.opened_at = datetime.fromisoformat("2026-12-01T12:00:00")
        saved = await store.get_position(await store.save_position(position))
        assert saved is not None
        assert saved.opened_at == datetime(2026, 12, 1, 12, tzinfo=UTC)
    finally:
        await store.close()
