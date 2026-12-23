"""DuckDB OHLCV candles must ignore snapshot insertion order (#133)."""

from datetime import datetime, timedelta

from polybot.db.duckdb_store import DuckDBStore
from polybot.models.market import MarketSnapshot

START = datetime(2026, 1, 1)


def _snap(market_id: str, minutes: int, mid: float, volume: float) -> MarketSnapshot:
    return MarketSnapshot(
        market_id=market_id,
        token_id="t1",
        timestamp=START + timedelta(minutes=minutes),
        bid=mid - 0.5,
        ask=mid + 0.5,
        mid=mid,
        spread=1.0,
        volume=volume,
    )


def _candle(
    minutes: int, open_: float, high: float, low: float, close: float, volume: float
) -> dict:
    return {
        "time": START + timedelta(minutes=minutes),
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
    }


def test_ohlcv_open_and_close_follow_snapshot_time(tmp_path):
    """Open is the earliest snapshot in each bucket and close the latest,
    even when snapshots arrive out of order (#133)."""
    store = DuckDBStore(db_path=tmp_path / "ohlcv.duckdb")
    store.connect()
    try:
        # Inserted newest-first within each 15-minute bucket.
        store.insert_price_snapshots(
            [
                _snap("m1", 5, 12.0, 1.0),
                _snap("m1", 0, 10.0, 2.0),
                _snap("m1", 25, 22.0, 3.0),
                _snap("m1", 15, 20.0, 4.0),
            ]
        )

        candles = store.get_ohlcv("m1", interval="15m", limit=10)
        assert candles == [
            _candle(15, 20.0, 22.0, 20.0, 22.0, 7.0),
            _candle(0, 10.0, 12.0, 10.0, 12.0, 3.0),
        ]

        # A limit returns only the newest buckets.
        assert store.get_ohlcv("m1", interval="15m", limit=1) == [
            _candle(15, 20.0, 22.0, 20.0, 22.0, 7.0)
        ]
    finally:
        store.close()


def test_ohlcv_identical_for_chronological_and_shuffled_input(tmp_path):
    """Chronological and shuffled insertion of the same snapshots produce
    identical candles, and the market filter stays in effect (#133)."""
    snapshots = [
        _snap("m1", 0, 10.0, 1.0),
        _snap("m1", 5, 12.0, 2.0),
        _snap("m1", 15, 20.0, 3.0),
        _snap("m1", 25, 22.0, 4.0),
        _snap("m2", 3, 50.0, 1.0),
    ]
    shuffled = [snapshots[3], snapshots[1], snapshots[4], snapshots[0], snapshots[2]]

    chronological = DuckDBStore(db_path=tmp_path / "chrono.duckdb")
    shuffled_store = DuckDBStore(db_path=tmp_path / "shuffled.duckdb")
    chronological.connect()
    shuffled_store.connect()
    try:
        chronological.insert_price_snapshots(snapshots)
        shuffled_store.insert_price_snapshots(shuffled)

        for market_id in ("m1", "m2"):
            assert chronological.get_ohlcv(market_id, interval="15m", limit=10) == (
                shuffled_store.get_ohlcv(market_id, interval="15m", limit=10)
            )
    finally:
        chronological.close()
        shuffled_store.close()
