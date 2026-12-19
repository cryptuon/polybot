"""Strategies keep YES and NO prices apart (issue #27).

The scanner sends price updates for both outcome tokens of a market. A market
trading flat at 0.30 / 0.70 must not look like a 130% move to strategies that
track a price series.
"""

import time
from datetime import datetime
from types import SimpleNamespace

import pytest

from polybot.models.market import Market
from polybot.models.messages import PriceUpdate, SignalAction
from polybot.strategies import momentum as momentum_mod
from polybot.strategies import volume_spike as volume_spike_mod
from polybot.strategies.momentum import MomentumStrategy
from polybot.strategies.spread_farm import SpreadFarmStrategy
from polybot.strategies.stat_arb import ArbPair, StatArbStrategy
from polybot.strategies.volume_spike import VolumeSpikeStrategy


def _update(market: str, token: str, mid: float, spread: float = 0.02) -> PriceUpdate:
    return PriceUpdate(
        market_id=market,
        token_id=token,
        bid=round(mid - spread / 2, 4),
        ask=round(mid + spread / 2, 4),
        mid=mid,
        spread=spread,
        timestamp=int(time.time() * 1000),
    )


class _Clock:
    """Stands in for the ``time`` module so a test can step time forward."""

    def __init__(self) -> None:
        self.now = 1_000_000.0

    def time(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    c = _Clock()
    fake = SimpleNamespace(time=c.time)
    monkeypatch.setattr(momentum_mod, "time", fake)
    monkeypatch.setattr(volume_spike_mod, "time", fake)
    return c


async def _feed_alternating(
    strategy, clock: _Clock, ticks: int, yes_spread: float, no_spread: float
):
    """Feed a flat market: YES always 0.30, NO always 0.70, 40s apart.

    40s makes the 5-minute window start on the other token than the latest
    update, which is when a mixed series shows a jump.
    """
    signals = []
    for i in range(ticks):
        clock.now += 40
        if i % 2 == 0:
            update = _update("m1", "yes1", 0.30, yes_spread)
        else:
            update = _update("m1", "no1", 0.70, no_spread)
        signals.extend(await strategy.scan(update))
    return signals


async def test_momentum_ignores_flat_market_with_alternating_tokens(clock: _Clock) -> None:
    strategy = MomentumStrategy()
    signals = await _feed_alternating(strategy, clock, ticks=60, yes_spread=0.02, no_spread=0.02)
    assert signals == []
    assert set(strategy._momentum) == {"yes1", "no1"}


async def test_momentum_still_follows_a_moving_token(clock: _Clock) -> None:
    strategy = MomentumStrategy()
    signals = []
    for i in range(30):
        clock.now += 30
        yes = 0.30 + 0.005 * i
        signals.extend(await strategy.scan(_update("m1", "yes1", yes)))
        signals.extend(await strategy.scan(_update("m1", "no1", round(1 - yes, 4))))

    assert signals, "a steady YES rise should still produce a momentum signal"
    for s in signals:
        # Rising YES is a BUY on the YES token; the matching NO fall is a SELL on NO.
        assert (s.action, s.token_id) in {(SignalAction.BUY, "yes1"), (SignalAction.SELL, "no1")}


async def test_volume_spike_ignores_flat_market_with_alternating_tokens(clock: _Clock) -> None:
    strategy = VolumeSpikeStrategy()
    # Each token is flat; the NO book is tighter than the YES book.
    signals = await _feed_alternating(strategy, clock, ticks=80, yes_spread=0.04, no_spread=0.01)
    assert signals == []
    assert set(strategy._baselines) == {"yes1", "no1"}


async def test_spread_farm_keeps_quote_state_per_token() -> None:
    strategy = SpreadFarmStrategy()

    yes_signals = await strategy.scan(_update("m1", "yes1", 0.30, 0.03))
    no_signals = await strategy.scan(_update("m1", "no1", 0.70, 0.03))

    assert {s.token_id for s in yes_signals} == {"yes1"}
    assert {s.token_id for s in no_signals} == {"no1"}
    assert len(no_signals) == 2  # NO is quoted on its own, not blocked by YES's pending orders

    quotes = strategy.get_quotes()
    assert set(quotes) == {"yes1", "no1"}
    assert quotes["no1"]["market_id"] == "m1"

    strategy.handle_fill("no1", "BUY", 10, 0.69)
    assert strategy._quotes["no1"].inventory > 0
    assert strategy._quotes["yes1"].inventory == 0


def _market(market_id: str) -> Market:
    return Market(
        id=market_id,
        question=f"Question {market_id}?",
        outcome_yes_token=f"{market_id}-yes",
        outcome_no_token=f"{market_id}-no",
    )


def _stat_arb_with_pair() -> StatArbStrategy:
    strategy = StatArbStrategy()
    a, b = _market("ma"), _market("mb")
    strategy._markets = {a.id: a, b.id: b}
    strategy._pairs = {
        "ma:mb": ArbPair(
            market_a_id=a.id,
            market_b_id=b.id,
            market_a_yes_token=a.outcome_yes_token,
            market_a_no_token=a.outcome_no_token,
            market_b_yes_token=b.outcome_yes_token,
            market_b_no_token=b.outcome_no_token,
            correlation=0.9,
        )
    }
    strategy._last_pair_refresh = datetime.utcnow()  # skip the analytics refresh
    return strategy


async def test_stat_arb_only_caches_yes_prices() -> None:
    strategy = _stat_arb_with_pair()
    threshold = strategy.stat_config.spread_threshold

    # YES prices sit just inside the threshold: no trade.
    assert await strategy.scan(_update("ma", "ma-yes", 0.40)) == []
    assert await strategy.scan(_update("mb", "mb-yes", round(0.40 + threshold / 2, 4))) == []

    # The NO token of market B arrives. It must not replace B's YES price.
    assert await strategy.scan(_update("mb", "mb-no", round(0.60 - threshold / 2, 4))) == []
    assert strategy._market_prices["mb"].token_id == "mb-yes"
    assert strategy._market_prices["mb"].mid == pytest.approx(0.40 + threshold / 2)


async def test_stat_arb_ignores_tokens_of_unknown_markets() -> None:
    strategy = _stat_arb_with_pair()
    assert await strategy.scan(_update("other", "other-yes", 0.40)) == []
    assert "other" not in strategy._market_prices
