"""The strategy logs service must forward end_time and market_id to the count query."""

from datetime import datetime
from unittest.mock import Mock

from polybot.db.strategy_logs_store import LogLevel, LogType
from polybot.services.strategy_logs import StrategyLogsService


async def test_get_log_count_forwards_end_time_and_market_id() -> None:
    service = StrategyLogsService()
    store = Mock()
    store.get_log_count.return_value = 7
    service._store = store

    result = await service._process_query(
        {
            "query_type": "get_log_count",
            "params": {
                "strategy": "s1",
                "log_type": "scan",
                "level": "INFO",
                "start_time": "2026-01-01T00:00:00",
                "end_time": "2026-01-02T00:00:00",
                "market_id": "m1",
            },
        }
    )

    assert result == {"success": True, "data": 7}
    store.get_log_count.assert_called_once_with(
        strategy="s1",
        log_type=LogType.SCAN,
        level=LogLevel.INFO,
        start_time=datetime(2026, 1, 1),
        end_time=datetime(2026, 1, 2),
        market_id="m1",
    )
