"""Arbitrage scan decisions for a paired YES/NO market."""

import time

import pytest

from polybot.models.messages import PriceUpdate, SignalAction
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
    return strategy


@pytest.mark.parametrize("yes,no", [(0.50, 0.50), (0.60, 0.45), (0.485, 0.485)])
async def test_scan_rejects_pairs_without_net_profit(yes: float, no: float) -> None:
    strategy = _strategy(yes, no)
    assert await strategy.scan(strategy._prices["no"]) == []
    assert strategy._arb_positions == {}


async def test_scan_emits_equal_share_signals_for_profitable_pair() -> None:
    strategy = _strategy(0.40, 0.50)
    signals = await strategy.scan(strategy._prices["no"])

    assert len(signals) == 2
    assert [signal.token_id for signal in signals] == ["yes", "no"]
    assert all(signal.action == SignalAction.BUY for signal in signals)
    assert signals[0].size == pytest.approx(signals[1].size)
    assert signals[0].size == pytest.approx(strategy.arb_config.max_position_size / 0.90)
    assert all(signal.metadata["profit_pct"] > 0 for signal in signals)
    assert await strategy.scan(strategy._prices["yes"]) == []  # already tracking this pair


@pytest.mark.parametrize("yes,no", [(0.009, 0.50), (0.40, 0.995)])
async def test_scan_rejects_prices_outside_bounds(yes: float, no: float) -> None:
    strategy = _strategy(yes, no)
    assert await strategy.scan(strategy._prices["no"]) == []
    assert strategy._arb_positions == {}
