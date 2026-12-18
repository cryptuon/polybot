"""ResolutionArbStrategy must only buy the token that wins the resolved outcome."""

import time
from datetime import datetime

from polybot.models.market import Market
from polybot.models.messages import PriceUpdate, SignalAction
from polybot.strategies.resolution_arb import MarketCheckResult, ResolutionArbStrategy

MARKET_ID = "m1"
YES_TOKEN = "yes1"
NO_TOKEN = "no1"


def _market() -> Market:
    return Market(
        id=MARKET_ID,
        question="Will X happen before Dec 31?",
        outcome_yes_token=YES_TOKEN,
        outcome_no_token=NO_TOKEN,
    )


def _update(token_id: str, mid: float) -> PriceUpdate:
    return PriceUpdate(
        market_id=MARKET_ID,
        token_id=token_id,
        bid=mid - 0.01,
        ask=mid + 0.01,
        mid=mid,
        spread=0.02,
        timestamp=int(time.time() * 1000),
    )


def _strategy(outcome: str) -> ResolutionArbStrategy:
    """Strategy with a cached, confident resolution and no network access."""
    strategy = ResolutionArbStrategy()
    assert strategy._perplexity is None
    strategy._markets[MARKET_ID] = _market()
    strategy._check_cache[MARKET_ID] = MarketCheckResult(
        market_id=MARKET_ID,
        checked_at=datetime.utcnow(),
        resolved=True,
        outcome=outcome,
        confidence=0.95,
        evidence="stub",
    )
    # Checked just now, so scan() uses the cached result.
    strategy._last_check_times[MARKET_ID] = time.time()
    return strategy


async def test_yes_resolution_ignores_cheap_no_token() -> None:
    strategy = _strategy("YES")
    assert await strategy.scan(_update(NO_TOKEN, 0.15)) == []


async def test_yes_resolution_buys_cheap_yes_token() -> None:
    strategy = _strategy("YES")
    signals = await strategy.scan(_update(YES_TOKEN, 0.80))
    assert len(signals) == 1
    assert signals[0].action == SignalAction.BUY
    assert signals[0].token_id == YES_TOKEN
    assert signals[0].price == 0.81


async def test_no_resolution_buys_cheap_no_token() -> None:
    strategy = _strategy("NO")
    signals = await strategy.scan(_update(NO_TOKEN, 0.80))
    assert len(signals) == 1
    assert signals[0].action == SignalAction.BUY
    assert signals[0].token_id == NO_TOKEN


async def test_no_resolution_ignores_yes_token() -> None:
    strategy = _strategy("NO")
    assert await strategy.scan(_update(YES_TOKEN, 0.15)) == []


async def test_winning_token_without_edge_gives_no_signal() -> None:
    strategy = _strategy("YES")
    # ask 0.93 is above 1 - min_edge (0.90)
    assert await strategy.scan(_update(YES_TOKEN, 0.92)) == []


async def test_unknown_market_gives_no_signal() -> None:
    strategy = _strategy("YES")
    strategy._markets.clear()
    assert await strategy.scan(_update(YES_TOKEN, 0.80)) == []
