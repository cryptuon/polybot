"""GET /api/markets filters before paging."""

import asyncio
import json
from pathlib import Path
from typing import Any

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
