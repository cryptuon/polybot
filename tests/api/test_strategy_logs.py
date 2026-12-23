"""Strategy log endpoints must apply end_time and market_id to their totals."""

from datetime import datetime

from fastapi.testclient import TestClient

from polybot.db.strategy_logs_client import get_strategy_logs_client


class _FakeLogsClient:
    def __init__(self) -> None:
        self.count_calls: list[dict] = []
        self.logs_calls: list[dict] = []

    async def get_logs(self, **kwargs):
        self.logs_calls.append(kwargs)
        return []

    async def get_log_count(self, **kwargs):
        self.count_calls.append(kwargs)
        return 3


def test_all_logs_count_uses_end_time(client: TestClient, app) -> None:
    fake = _FakeLogsClient()
    app.dependency_overrides[get_strategy_logs_client] = lambda: fake
    response = client.get(
        "/api/strategy-logs/all/logs",
        params={"end_time": "2026-01-02T00:00:00", "limit": 10},
    )
    assert response.status_code == 200
    assert response.json()["total"] == 3
    assert fake.count_calls[-1]["strategy"] is None
    assert fake.count_calls[-1]["end_time"] == datetime(2026, 1, 2)
    assert fake.logs_calls[-1]["end_time"] == datetime(2026, 1, 2)


def test_strategy_logs_count_uses_end_time_and_market_id(client: TestClient, app) -> None:
    fake = _FakeLogsClient()
    app.dependency_overrides[get_strategy_logs_client] = lambda: fake
    response = client.get(
        "/api/strategy-logs/arbitrage/logs",
        params={"end_time": "2026-01-02T00:00:00", "market_id": "m1"},
    )
    assert response.status_code == 200
    assert response.json()["total"] == 3
    assert fake.count_calls[-1]["strategy"] == "arbitrage"
    assert fake.count_calls[-1]["end_time"] == datetime(2026, 1, 2)
    assert fake.count_calls[-1]["market_id"] == "m1"
    assert fake.logs_calls[-1]["end_time"] == datetime(2026, 1, 2)
    assert fake.logs_calls[-1]["market_id"] == "m1"
