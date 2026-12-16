"""Arbitrage scan decisions for a paired YES/NO market."""

import time

import pytest

from polybot.models.messages import PriceUpdate
from polybot.strategies.arbitrage import ArbitrageStrategy


def _price(token: str, ask: float) -> PriceUpdate:
    return PriceUpdate(
        market_id="market",
        token_id=token,
        bid=max(0.0, ask - 0.01),
        ask=ask,
        mid=ask - 0.005,
        spread=0.01,
        timestamp=int(time.time() * 1000),
    )


def _strategy(yes: float, no: float) -> ArbitrageStrategy:
    strategy = ArbitrageStrategy()
    strategy._token_pairs = {"yes": "no"}
    strategy._market_for_token = {"yes": "market", "no": "market"}
    strategy._prices = {"yes": _price("yes", yes), "no": _price("no", no)}

    async def fetch_book(token: str) -> dict:
        return {"asks": [{"price": strategy._prices[token].ask, "size": 12.0}]}

    strategy._book_fetcher = fetch_book
    return strategy


@pytest.mark.parametrize("yes,no", [(0.50, 0.50), (0.60, 0.45), (0.485, 0.485)])
async def test_scan_rejects_pairs_without_net_profit(yes: float, no: float) -> None:
    strategy = _strategy(yes, no)
    assert await strategy.scan(strategy._prices["no"]) == []
    assert strategy._arb_positions == {}


async def test_scan_does_not_repeat_signals_for_an_already_tracked_pair() -> None:
    strategy = _strategy(0.40, 0.50)
    first_signals = await strategy.scan(strategy._prices["no"])

    # The depth suite checks exact shares and limit prices. Here the first scan
    # must produce a pair so an empty second scan actually proves suppression.
    assert [signal.token_id for signal in first_signals] == ["yes", "no"]
    assert await strategy.scan(strategy._prices["yes"]) == []


@pytest.mark.parametrize("yes,no", [(0.009, 0.50), (0.40, 0.995)])
async def test_scan_rejects_prices_outside_bounds(yes: float, no: float) -> None:
    strategy = _strategy(yes, no)
    assert await strategy.scan(strategy._prices["no"]) == []
    assert strategy._arb_positions == {}
