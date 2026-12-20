"""ArbitrageStrategy.scan unit tests (issue #21)."""

import time

from polybot.models.messages import PriceUpdate, SignalAction
from polybot.strategies.arbitrage import ArbitrageStrategy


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


def _deep_books(yes_ask: float, no_ask: float):
    books = {
        "yes": {"asks": [{"price": str(yes_ask), "size": "1000"}]},
        "no": {"asks": [{"price": str(no_ask), "size": "1000"}]},
    }

    async def fetch(token: str) -> dict:
        return books[token]

    return fetch


def _strategy() -> ArbitrageStrategy:
    strategy = ArbitrageStrategy()
    strategy.arb_config.fee_rate = 0.0
    strategy.arb_config.min_profit_pct = 0.0
    strategy._token_pairs = {"yes": "no"}
    strategy._market_for_token = {"yes": "m1", "no": "m1"}
    return strategy


async def _scan(strategy: ArbitrageStrategy, yes_ask: float, no_ask: float):
    strategy._book_fetcher = _deep_books(yes_ask, no_ask)
    strategy._last_depth_check.clear()
    strategy._prices["yes"] = _update("yes", yes_ask)
    strategy._prices["no"] = _update("no", no_ask)
    return await strategy.scan(strategy._prices["no"])


async def test_no_signal_when_the_pair_costs_at_least_one_dollar() -> None:
    strategy = _strategy()

    assert await _scan(strategy, 0.55, 0.50) == []


async def test_signal_buys_both_legs_below_one_dollar() -> None:
    strategy = _strategy()

    signals = await _scan(strategy, 0.45, 0.45)

    assert [signal.action for signal in signals] == [SignalAction.BUY, SignalAction.BUY]
    assert [signal.token_id for signal in signals] == ["yes", "no"]
    assert all(signal.market_id == "m1" for signal in signals)


async def test_prices_outside_the_configured_bounds_are_ignored() -> None:
    for yes_ask, no_ask in ((0.005, 0.50), (0.50, 0.005), (0.50, 0.995)):
        strategy = _strategy()
        assert await _scan(strategy, yes_ask, no_ask) == []
