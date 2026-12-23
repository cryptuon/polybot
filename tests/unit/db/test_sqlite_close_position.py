"""Realized PnL sign for live (YES/NO) and shadow (BUY/SELL) positions."""

import sqlite3
from pathlib import Path

import pytest

from polybot.db.sqlite_store import SQLiteStore
from polybot.models.position import Position, PositionSide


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


async def test_migrate_position_sides(tmp_path: Path) -> None:
    path = tmp_path / "state.db"
    store = SQLiteStore(db_path=path)
    await store.connect()
    await store.close()
    with sqlite3.connect(path) as db:
        db.executescript("""
            DROP TABLE positions;
            CREATE TABLE positions (
                id INTEGER PRIMARY KEY, market_id TEXT, token_id TEXT, side TEXT,
                status TEXT, size REAL, entry_price REAL, current_price REAL,
                realized_pnl REAL DEFAULT 0, unrealized_pnl REAL, strategy TEXT,
                opened_at TEXT DEFAULT CURRENT_TIMESTAMP, closed_at TEXT, exit_price REAL
            );
            INSERT INTO markets (id, condition_id, outcome_yes_token, outcome_no_token)
                VALUES ('m', 'm', 'y', 'n');
            INSERT INTO positions (market_id, token_id, side, status, size, entry_price)
                VALUES ('m', 'n', 'YES', 'OPEN', 10, 0.4),
                       ('m', 'n', 'NO', 'OPEN', 10, 0.4),
                       ('m', 'y', 'BUY', 'OPEN', 10, 0.4),
                       ('m', 'y', 'SELL', 'OPEN', 10, 0.4);
        """)
    await store.connect()
    try:
        for i, outcome in enumerate(["NO", "NO", "YES", "YES"], start=1):
            pos = await store.get_position(i)
            assert pos.outcome == outcome
            assert pos.direction is (PositionSide.SHORT if i == 4 else PositionSide.LONG)
            closed = await store.close_position(i, 0.6)
            assert closed.realized_pnl == pytest.approx(-2 if i == 4 else 2)
    finally:
        await store.close()
