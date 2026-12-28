"""Offline HTTP tests for market filtering, pagination and order books."""

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from polybot.db.sqlite_store import SQLiteStore
from polybot.db.state_client import StateClient, get_state_client
from polybot.models.market import Market
from polybot.services.state import StateService


class InProcessStateClient(StateClient):
    """State client that calls the state service directly instead of over NNG."""

    def __init__(self, db_path: Path) -> None:
        super().__init__()
        self._db_path = db_path

    async def _query(self, query_type: str, params: dict[str, Any]) -> Any:
        service = StateService()
        async with SQLiteStore(db_path=self._db_path) as store:
            service._sqlite = store
            result = await service._execute_query(query_type, json.loads(json.dumps(params)))
        return json.loads(json.dumps(result))


async def _seed(db_path: Path) -> None:
    async with SQLiteStore(db_path=db_path) as store:
        for i in range(7):
            is_match = i >= 4
            await store.save_market(
                Market(
                    id=f"m{i}",
                    question="Will Bitcoin rise?" if is_match else "Will it rain?",
                    outcome_yes_token=f"yes{i}",
                    outcome_no_token=f"no{i}",
                    volume_24h=100.0,
                    tags=["crypto"] if is_match else ["crypto-prices"],
                )
            )
        await store.save_market(
            Market(
                id="closed",
                question="Will Bitcoin rise?",
                outcome_yes_token="yes",
                outcome_no_token="no",
                volume_24h=500.0,
                closed=True,
                tags=["crypto"],
            )
        )


@pytest.fixture
def markets_client(app: FastAPI, client: TestClient, tmp_path: Path) -> TestClient:
    db_path = tmp_path / "state.db"
    asyncio.run(_seed(db_path))
    app.dependency_overrides[get_state_client] = lambda: InProcessStateClient(db_path)
    return client


def _get(client: TestClient, **params: Any) -> tuple[list[str], int]:
    response = client.get("/api/markets", params=params)
    assert response.status_code == 200
    data = response.json()
    assert set(data) == {"markets", "total", "offset", "limit"}
    return [m["id"] for m in data["markets"]], data["total"]


def test_three_pages_without_gaps_or_duplicates(markets_client: TestClient) -> None:
    pages = [_get(markets_client, limit=3, offset=offset) for offset in (0, 3, 6)]

    assert pages == [(["m0", "m1", "m2"], 7), (["m3", "m4", "m5"], 7), (["m6"], 7)]


@pytest.mark.parametrize("filters", [{"search": "bitcoin"}, {"tag": "crypto"}])
def test_filters_find_markets_beyond_first_page(
    markets_client: TestClient, filters: dict[str, str]
) -> None:
    assert _get(markets_client, limit=2, **filters) == (["m4", "m5"], 3)


def test_combined_filters_keep_total_on_every_page(markets_client: TestClient) -> None:
    filters = {"search": "BITCOIN", "tag": "crypto", "limit": 2}

    assert _get(markets_client, offset=2, **filters) == (["m6"], 3)
    assert _get(markets_client, offset=4, **filters) == ([], 3)


@pytest.fixture
def fetch_orderbook() -> Iterator[AsyncMock]:
    """Replace the upstream order book fetch while keeping the local market lookup."""
    with patch("polybot.api.routes.markets.PolymarketClient", autospec=True) as client:
        client.return_value.__aenter__.return_value = client.return_value
        yield client.return_value.get_orderbook


def test_orderbook_sorts_levels_and_computes_spread(
    markets_client: TestClient, fetch_orderbook: AsyncMock
) -> None:
    fetch_orderbook.return_value = {
        "asset_id": "yes1",
        "bids": [
            {"price": "0.321", "size": "10"},
            {"price": "0.358", "size": "20"},
            {"price": "0.340", "size": "30"},
        ],
        "asks": [
            {"price": "0.410", "size": "40"},
            {"price": "0.396", "size": "50"},
            {"price": "0.420", "size": "60"},
        ],
    }

    response = markets_client.get("/api/markets/m1/orderbook", params={"token": "yes1"})

    assert response.status_code == 200
    fetch_orderbook.assert_awaited_once_with("yes1")
    body = response.json()
    assert body["market_id"] == "m1"
    assert body["token_id"] == "yes1"
    assert body["bids"] == [
        {"price": 0.358, "size": 20},
        {"price": 0.340, "size": 30},
        {"price": 0.321, "size": 10},
    ]
    assert body["asks"] == [
        {"price": 0.396, "size": 50},
        {"price": 0.410, "size": 40},
        {"price": 0.420, "size": 60},
    ]
    assert body["best_bid"] == 0.358
    assert body["best_ask"] == 0.396
    assert body["spread"] == pytest.approx(0.038)


@pytest.mark.parametrize(
    ("best_bid", "best_ask"),
    [
        pytest.param(0.45, None, id="bids-only"),
        pytest.param(None, 0.55, id="asks-only"),
        pytest.param(None, None, id="empty"),
    ],
)
def test_orderbook_missing_quotes(
    markets_client: TestClient,
    fetch_orderbook: AsyncMock,
    best_bid: float | None,
    best_ask: float | None,
) -> None:
    fetch_orderbook.return_value = {
        "asset_id": "no1",
        "bids": [] if best_bid is None else [{"price": str(best_bid), "size": "10"}],
        "asks": [] if best_ask is None else [{"price": str(best_ask), "size": "20"}],
    }

    response = markets_client.get("/api/markets/m1/orderbook", params={"token": "no1"})

    assert response.status_code == 200
    fetch_orderbook.assert_awaited_once_with("no1")
    body = response.json()
    assert body["best_bid"] == best_bid
    assert body["best_ask"] == best_ask
    assert body["spread"] is None


def test_unknown_market_skips_orderbook_fetch(
    markets_client: TestClient, fetch_orderbook: AsyncMock
) -> None:
    response = markets_client.get("/api/markets/unknown/orderbook", params={"token": "yes1"})

    assert response.status_code == 404
    assert response.json()["detail"] == "Market not found"
    fetch_orderbook.assert_not_called()
