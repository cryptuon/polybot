"""Market filters apply before paging, and the total counts every match."""

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from polybot.db.sqlite_store import SQLiteStore
from polybot.models.market import Market


def _market(market_id: str, question: str = "Will it rain?", **kwargs) -> Market:
    return Market(
        id=market_id,
        question=question,
        outcome_yes_token=f"{market_id}-yes",
        outcome_no_token=f"{market_id}-no",
        **{"volume_24h": 100.0, **kwargs},
    )


@pytest.fixture
async def store(tmp_path: Path) -> AsyncIterator[SQLiteStore]:
    async with SQLiteStore(db_path=tmp_path / "state.db") as store:
        yield store


async def test_pages_cover_equal_volume_markets_once(store: SQLiteStore) -> None:
    for i in (3, 6, 0, 5, 2, 4, 1):
        await store.save_market(_market(f"m{i}"))

    pages = [await store.search_active_markets(limit=3, offset=offset) for offset in (0, 3, 6)]

    assert [[m.id for m in markets] for markets, _ in pages] == [
        ["m0", "m1", "m2"],
        ["m3", "m4", "m5"],
        ["m6"],
    ]
    assert [total for _, total in pages] == [7, 7, 7]
    assert [m.id for m in await store.get_active_markets(limit=3)] == ["m0", "m1", "m2"]


@pytest.mark.parametrize(
    ("question", "search"),
    [
        ("Will Bitcoin reach a new high?", "bITCOIN"),
        ("Will ÉVIAN win?", "évian"),
        ("Will turnout pass 50%?", "50%"),
    ],
)
async def test_search_ignores_case_and_is_literal(
    store: SQLiteStore, question: str, search: str
) -> None:
    await store.save_market(_market("other", "Will 500 people come?"))
    await store.save_market(_market("match", question, volume_24h=1.0))

    markets, total = await store.search_active_markets(search=search, limit=1)

    assert [m.id for m in markets] == ["match"]
    assert total == 1


async def test_tag_matches_exactly(store: SQLiteStore) -> None:
    await store.save_market(_market("longer", tags=["crypto-prices"]))
    await store.save_market(_market("case", tags=["Crypto"]))
    await store.save_market(_market("untagged"))
    await store.save_market(_market("match", tags=["news", "crypto"], volume_24h=1.0))

    markets, total = await store.search_active_markets(tag="crypto", limit=1)

    assert [m.id for m in markets] == ["match"]
    assert total == 1


async def test_combined_filters_exclude_closed_and_inactive(store: SQLiteStore) -> None:
    for i in range(3):
        await store.save_market(_market(f"m{i}", "Bitcoin up?", tags=["crypto"]))
    await store.save_market(_market("closed", "Bitcoin up?", tags=["crypto"], closed=True))
    await store.save_market(_market("inactive", "Bitcoin up?", tags=["crypto"], active=False))
    await store.save_market(_market("no-tag", "Bitcoin up?"))
    await store.save_market(_market("no-match", "Rain?", tags=["crypto"]))

    markets, total = await store.search_active_markets(
        search="bitcoin", tag="crypto", limit=2, offset=2
    )
    assert [m.id for m in markets] == ["m2"]
    assert total == 3

    markets, total = await store.search_active_markets(
        search="bitcoin", tag="crypto", limit=2, offset=10
    )
    assert markets == []
    assert total == 3
