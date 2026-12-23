"""GET /api/analytics/prices/{market_id} returns time-ordered candles (#133)."""

from datetime import datetime, timedelta

from fastapi.testclient import TestClient

from polybot.api.app import create_app
from polybot.db.analytics_client import get_analytics_client
from polybot.db.duckdb_store import DuckDBStore
from polybot.models.market import MarketSnapshot

START = datetime(2026, 1, 1)


def _snap(market_id: str, minutes: int, mid: float) -> MarketSnapshot:
    return MarketSnapshot(
        market_id=market_id,
        token_id="t1",
        timestamp=START + timedelta(minutes=minutes),
        bid=mid - 0.5,
        ask=mid + 0.5,
        mid=mid,
        spread=1.0,
        volume=1.0,
    )


class OfflineAnalyticsClient:
    """Serves get_price_history straight from a local DuckDB store."""

    def __init__(self, store: DuckDBStore) -> None:
        self._store = store

    async def get_price_history(
        self, market_id: str, interval: str = "1h", limit: int = 100
    ) -> list[dict]:
        return self._store.get_ohlcv(market_id, interval=interval, limit=limit)


def test_price_history_endpoint_returns_ordered_candles(tmp_path):
    store = DuckDBStore(db_path=tmp_path / "api.duckdb")
    store.connect()
    try:
        store.insert_price_snapshots(
            [
                _snap("m1", 5, 12.0),  # out of order: newest snapshot inserted first
                _snap("m1", 0, 10.0),
                _snap("m1", 25, 22.0),
                _snap("m1", 15, 20.0),
            ]
        )

        app = create_app()
        app.dependency_overrides[get_analytics_client] = lambda: OfflineAnalyticsClient(store)
        client = TestClient(app)

        response = client.get("/api/analytics/prices/m1", params={"interval": "15m", "limit": 10})

        assert response.status_code == 200
        body = response.json()
        assert body["market_id"] == "m1"
        assert body["interval"] == "15m"
        candles = body["candles"]
        assert [
            (c["time"], c["open"], c["high"], c["low"], c["close"], c["volume"]) for c in candles
        ] == [
            ((START + timedelta(minutes=15)).isoformat(), 20.0, 22.0, 20.0, 22.0, 2.0),
            ((START + timedelta(minutes=0)).isoformat(), 10.0, 12.0, 10.0, 12.0, 2.0),
        ]
    finally:
        store.close()
