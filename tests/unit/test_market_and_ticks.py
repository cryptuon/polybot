"""Tests for Gamma Market parsing, SQLiteStore persistence, and tick rounding (#38)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from polybot.core.ticks import round_to_tick
from polybot.db.sqlite_store import SQLiteStore
from polybot.services.scanner import ScannerService

FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "gamma_markets.json"


def test_parse_market_populates_tick_min_size_negrisk_event_and_fees() -> None:
    raw_markets = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    scanner = ScannerService.__new__(ScannerService)

    m1 = scanner._parse_market(raw_markets[0])
    assert m1 is not None
    assert m1.tick_size == pytest.approx(0.01)
    assert m1.min_order_size == pytest.approx(5.0)
    assert m1.neg_risk is False
    assert m1.neg_risk_market_id is None
    assert m1.event_id == "evt_btc_120k"
    assert m1.fee_rate == pytest.approx(0.25)
    assert m1.fee_exponent == pytest.approx(2.0)

    m2 = scanner._parse_market(raw_markets[1])
    assert m2 is not None
    assert m2.tick_size == pytest.approx(0.001)
    assert m2.min_order_size == pytest.approx(15.0)
    assert m2.neg_risk is True
    assert m2.neg_risk_market_id == "0xnegrisk_group_abc"
    assert m2.event_id == "evt_election_2026"
    assert m2.fee_rate == 0.0


@pytest.mark.asyncio
async def test_sqlite_store_persists_new_market_fields_and_migrates_old_table(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "polybot.db"

    # Pre-create an older markets table missing the new columns to verify migration
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE markets (
            id TEXT PRIMARY KEY,
            condition_id TEXT NOT NULL,
            question TEXT,
            slug TEXT,
            description TEXT,
            outcome_yes_token TEXT,
            outcome_no_token TEXT,
            yes_price REAL,
            no_price REAL,
            volume REAL,
            volume_24h REAL,
            liquidity REAL,
            active INTEGER DEFAULT 1,
            closed INTEGER DEFAULT 0,
            resolved INTEGER DEFAULT 0,
            resolution TEXT,
            end_date TEXT,
            event_id TEXT,
            tags TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.commit()
    conn.close()

    raw_markets = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    scanner = ScannerService.__new__(ScannerService)
    market = scanner._parse_market(raw_markets[1])
    assert market is not None

    async with SQLiteStore(db_path) as store:
        await store.save_market(market)
        loaded = await store.get_market(market.id)

    assert loaded is not None
    assert loaded.tick_size == pytest.approx(0.001)
    assert loaded.min_order_size == pytest.approx(15.0)
    assert loaded.neg_risk is True
    assert loaded.neg_risk_market_id == "0xnegrisk_group_abc"
    assert loaded.event_id == "evt_election_2026"
    assert loaded.fee_rate == 0.0


@pytest.mark.parametrize(
    ("price", "tick", "side", "expected"),
    [
        (0.574, 0.01, "BUY", 0.57),
        (0.574, 0.01, "SELL", 0.58),
        (0.57, 0.01, "BUY", 0.57),
        (0.57, 0.01, "SELL", 0.57),
        (0.4123, 0.001, "BUY", 0.412),
        (0.4123, 0.001, "SELL", 0.413),
        # Edges (0.01, 0.99)
        (0.004, 0.01, "BUY", 0.01),
        (0.01, 0.01, "BUY", 0.01),
        (0.01, 0.01, "SELL", 0.01),
        (0.99, 0.01, "BUY", 0.99),
        (0.99, 0.01, "SELL", 0.99),
        (0.996, 0.01, "SELL", 0.99),
    ],
)
def test_round_to_tick(price: float, tick: float, side: str, expected: float) -> None:
    assert round_to_tick(price, tick, side) == pytest.approx(expected)


def test_round_to_tick_rejects_invalid_inputs() -> None:
    with pytest.raises(ValueError, match="tick"):
        round_to_tick(0.5, 0.0, "BUY")
    with pytest.raises(ValueError, match="side"):
        round_to_tick(0.5, 0.01, "HOLD")
