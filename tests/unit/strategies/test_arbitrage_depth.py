"""Pair sizing walks both ladders instead of assuming the whole size fills at top of book."""

import time

import pytest

from polybot.models.messages import PriceUpdate
from polybot.strategies.arbitrage import ArbitrageStrategy
from polybot.strategies.depth import fill_pair, parse_levels
from polybot.strategies.fees import FeeSchedule

NO_FEE = FeeSchedule(rate=0.0)


def test_parse_levels_sorts_and_drops_bad_rows() -> None:
    raw = [
        {"price": "0.52", "size": "10"},
        {"price": "0.48", "size": "5"},
        {"price": "0", "size": "5"},
        {"price": "0.5", "size": "0"},
        {"price": "x", "size": "5"},
        {"size": "5"},
    ]
    assert parse_levels(raw) == [(0.48, 5.0), (0.52, 10.0)]
    assert parse_levels(None) == []


def test_thin_top_of_book_is_not_scaled_up() -> None:
    # 10 shares at 0.45/0.45, then the next rung is 0.60 and kills the edge.
    yes = [(0.45, 10.0), (0.60, 1000.0)]
    no = [(0.45, 1000.0)]
    fill = fill_pair(yes, no, NO_FEE, budget_usd=100.0)
    assert fill is not None
    assert fill.shares == pytest.approx(10.0)  # not 100 / 0.9 = 111
    assert fill.yes_limit == 0.45


def test_walks_into_second_rung_while_it_still_pays() -> None:
    yes = [(0.40, 10.0), (0.45, 10.0), (0.70, 10.0)]
    no = [(0.50, 1000.0)]
    fill = fill_pair(yes, no, NO_FEE, budget_usd=1000.0)
    assert fill is not None
    assert fill.shares == pytest.approx(20.0)
    assert fill.yes_cost == pytest.approx(10 * 0.40 + 10 * 0.45)
    assert fill.yes_limit == 0.45 and fill.no_limit == 0.50
    assert fill.net_profit_usd == pytest.approx(20 - fill.cost)


def test_budget_caps_the_fill() -> None:
    fill = fill_pair([(0.40, 1000.0)], [(0.40, 1000.0)], NO_FEE, budget_usd=8.0)
    assert fill is not None
    assert fill.shares == pytest.approx(10.0)  # $0.80 per pair
    assert fill.cost == pytest.approx(8.0)


def test_fees_stop_the_walk_earlier_than_gross_prices() -> None:
    yes = [(0.485, 100.0)]
    no = [(0.485, 100.0)]
    assert fill_pair(yes, no, NO_FEE, 1000.0) is not None  # 3% gross edge
    assert fill_pair(yes, no, FeeSchedule(rate=0.07), 1000.0) is None  # fee is 3.5%


def test_min_profit_applies_per_chunk() -> None:
    yes = [(0.40, 10.0), (0.49, 10.0)]
    no = [(0.50, 1000.0)]  # second chunk: 0.99 -> ~1% edge
    fill = fill_pair(yes, no, NO_FEE, 1000.0, min_profit_pct=0.05)
    assert fill is not None and fill.shares == pytest.approx(10.0)


def test_empty_or_inverted_books_give_none() -> None:
    assert fill_pair([], [(0.4, 5.0)], NO_FEE, 100.0) is None
    assert fill_pair([(0.6, 5.0)], [(0.6, 5.0)], NO_FEE, 100.0) is None


def _update(token: str, ask: float) -> PriceUpdate:
    return PriceUpdate(
        market_id="m1",
        token_id=token,
        bid=ask - 0.01,
        ask=ask,
        mid=ask - 0.005,
        spread=0.01,
        timestamp=int(time.time() * 1000),
    )


def _strategy(books: dict | Exception | None) -> ArbitrageStrategy:
    s = ArbitrageStrategy()
    s.arb_config.fee_rate = 0.0
    s.arb_config.min_profit_pct = 0.0
    s._token_pairs = {"yes": "no"}
    s._market_for_token = {"yes": "m1", "no": "m1"}
    s._prices["yes"] = _update("yes", 0.40)
    s._prices["no"] = _update("no", 0.40)

    if isinstance(books, dict):

        async def fetch(token: str) -> dict:
            return books[token]

        s._book_fetcher = fetch
    elif isinstance(books, Exception):

        async def boom(token: str) -> dict:
            raise books

        s._book_fetcher = boom
    return s


async def test_signal_is_sized_to_real_depth_with_limit_prices() -> None:
    books = {
        "yes": {"asks": [{"price": "0.40", "size": "7"}, {"price": "0.45", "size": "9"}]},
        "no": {"asks": [{"price": "0.40", "size": "1000"}]},
    }
    s = _strategy(books)
    signals = await s.scan(s._prices["no"])
    assert [sig.token_id for sig in signals] == ["yes", "no"]
    assert signals[0].size == signals[1].size == pytest.approx(16.0)
    assert signals[0].price == 0.45  # worst YES level touched
    assert signals[1].price == 0.40


async def test_thin_book_below_min_fill_emits_nothing() -> None:
    books = {
        "yes": {"asks": [{"price": "0.40", "size": "2"}, {"price": "0.80", "size": "1000"}]},
        "no": {"asks": [{"price": "0.40", "size": "1000"}]},
    }
    s = _strategy(books)
    assert await s.scan(s._prices["no"]) == []


async def test_fails_closed_without_a_book_source_or_on_fetch_error() -> None:
    s = _strategy(None)
    assert await s.scan(s._prices["no"]) == []
    s = _strategy(RuntimeError("clob down"))
    assert await s.scan(s._prices["no"]) == []


async def test_depth_fetches_are_throttled_per_market() -> None:
    calls = 0
    books = {"asks": [{"price": "0.80", "size": "1000"}]}  # no edge -> no signal

    s = _strategy(None)

    async def fetch(token: str) -> dict:
        nonlocal calls
        calls += 1
        return books

    s._book_fetcher = fetch
    await s.scan(s._prices["no"])
    await s.scan(s._prices["no"])
    assert calls == 2  # one fetch per token, not per scan
