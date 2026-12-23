"""Strategy log counts must apply the same time and market filters as the row query."""

from datetime import datetime, timedelta
from pathlib import Path

from polybot.db.strategy_logs_store import LogLevel, LogType, StrategyLogEntry, StrategyLogsStore


def _entry(
    store: StrategyLogsStore, strategy: str, timestamp: datetime, market_id: str | None = None
) -> int:
    return store.insert_log(
        StrategyLogEntry(
            id=None,
            strategy=strategy,
            timestamp=timestamp,
            log_type=LogType.SCAN,
            level=LogLevel.INFO,
            message="scan",
            market_id=market_id,
        )
    )


def test_log_count_honours_end_time_and_market_id(tmp_path: Path) -> None:
    store = StrategyLogsStore(db_path=tmp_path / "logs.duckdb")
    store.connect()
    try:
        base = datetime(2026, 1, 1)
        _entry(store, "s1", base, market_id="m1")
        _entry(store, "s1", base + timedelta(hours=1), market_id="m2")
        _entry(store, "s1", base + timedelta(hours=2), market_id="m1")
        _entry(store, "s2", base + timedelta(hours=1), market_id="m1")

        # end_time is inclusive, exactly like the row query.
        assert store.get_log_count(strategy="s1", end_time=base + timedelta(hours=1)) == 2
        assert store.get_log_count(strategy="s1", market_id="m1") == 2
        assert store.get_log_count(strategy="s1", market_id="m2") == 1
        assert store.get_log_count(strategy="s1", market_id="m1", end_time=base) == 1

        # The total must match the complete filtered result regardless of limit/offset.
        assert len(store.get_logs(strategy="s1", end_time=base + timedelta(hours=1), limit=1)) == 1
        assert store.get_log_count(strategy="s1", end_time=base + timedelta(hours=1)) == 2
    finally:
        store.close()
