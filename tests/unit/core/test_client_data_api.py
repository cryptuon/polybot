"""Offline coverage of the Polymarket Data API v2 contract."""

from collections.abc import AsyncIterator
from unittest.mock import AsyncMock, call, patch

import httpx
import pytest

from polybot.config import Settings
from polybot.core.client import PolymarketClient
from polybot.strategies.copy_trade import CopyTradeStrategy
from polybot.venues.polymarket import PolymarketVenue

HOST = "https://data.example"
POSITION = {
    "condition_id": "market",
    "token_id": "42",
    "current_size": 10,
    "outcome": "No",
    "outcome_index": 1,
    "avg_price": 0.4,
    "current_price": 0.5,
    "unrealized_pnl": 1,
    "realized_pnl": 2,
}


@pytest.fixture
async def client(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[PolymarketClient]:
    monkeypatch.setenv("POLYMARKET_PRIVATE_KEY", "")
    with patch("polybot.core.client.get_settings", return_value=Settings(data_base_url=HOST)):
        async with PolymarketClient() as client:
            yield client


@pytest.fixture
def get(client: PolymarketClient) -> AsyncMock:
    mock = AsyncMock()
    client._http_client.get = mock
    return mock


def page(row: dict | None, cursor: str | None = None) -> httpx.Response:
    return httpx.Response(
        200,
        request=httpx.Request("GET", HOST),
        json={"data": [row] if row else [], "pagination": {"next_cursor": cursor}},
    )


async def test_positions(client: PolymarketClient, get: AsyncMock) -> None:
    second = dict(POSITION, condition_id="other")
    get.side_effect = [page(POSITION, "opaque"), page(second)]
    assert await client.get_positions("wallet") == [POSITION, second]
    assert get.call_args_list == [
        call(f"{HOST}/v2/positions", params={"user": "wallet"}),
        call(f"{HOST}/v2/positions", params={"user": "wallet", "cursor": "opaque"}),
    ]


async def test_trades(client: PolymarketClient, get: AsyncMock) -> None:
    trade = {"condition_id": "market", "proxy_wallet": "wallet", "size": 3}
    get.return_value = page(trade)
    assert await client.get_trades("wallet", market="market", limit=1) == [trade]
    get.assert_awaited_once_with(
        f"{HOST}/v2/trades", params={"user": "wallet", "condition": "market", "limit": 1}
    )


async def test_leaderboard(client: PolymarketClient, get: AsyncMock) -> None:
    get.return_value = page(None)
    assert await client.get_leaderboard(limit=5) == []
    get.assert_awaited_once_with(f"{HOST}/v2/leaderboard", params={"limit": 5})


async def test_copy_trade(client: PolymarketClient, get: AsyncMock) -> None:
    trader = {"user_id": "wallet", "user_name": "Alice", "volume": 200000, "pnl": 100}
    get.side_effect = [page(trader), page(POSITION)]
    strategy = CopyTradeStrategy()
    strategy._client = client
    await strategy._scan_whales()
    whale = strategy._whales["wallet"]
    assert (whale.label, whale.balance, whale.pnl_30d) == ("Alice", 200000, 100)
    position = whale.positions["market"]
    assert (position.token_id, position.size, position.is_yes) == ("42", 10, False)


async def test_venue(client: PolymarketClient, get: AsyncMock) -> None:
    client._address = "wallet"
    get.return_value = page(POSITION)
    venue = PolymarketVenue()
    venue._client = client
    (position,) = await venue.get_positions()
    assert (position.symbol, position.size) == ("42", 10)
    assert (position.entry_price, position.current_price) == (0.4, 0.5)
    assert (position.unrealized_pnl, position.realized_pnl) == (1, 2)
    assert (await venue.get_balance()).total == 5
