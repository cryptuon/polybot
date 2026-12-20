"""Calendar spread pairs are priced from YES-token updates only (issue #28)."""

import time
from datetime import UTC, datetime

from polybot.models.market import Market
from polybot.models.messages import PriceUpdate, SignalAction
from polybot.strategies.calendar_spread import (
    CalendarSpreadStrategy,
    MarketPairRelationship,
)


class _Store:
    def __init__(self, markets: dict[str, Market]) -> None:
        self._markets = markets

    async def get_market(self, market_id: str) -> Market | None:
        return self._markets.get(market_id)


def _market(market_id: str) -> Market:
    return Market(
        id=market_id,
        question=f"Question {market_id}",
        outcome_yes_token=f"yes-{market_id}",
        outcome_no_token=f"no-{market_id}",
    )


def _update(market_id: str, token_id: str, mid: float) -> PriceUpdate:
    return PriceUpdate(
        market_id=market_id,
        token_id=token_id,
        bid=mid - 0.01,
        ask=mid + 0.01,
        mid=mid,
        spread=0.02,
        timestamp=int(time.time() * 1000),
    )


def _strategy() -> CalendarSpreadStrategy:
    strategy = CalendarSpreadStrategy()
    strategy._sqlite = _Store({"A": _market("A"), "B": _market("B")})  # type: ignore[assignment]
    strategy._perplexity = None
    strategy._pair_cache["A|B"] = MarketPairRelationship(
        market_a_id="A",
        market_b_id="B",
        relationship_type="CALENDAR",
        price_constraint="A <= B",
        confidence=1.0,
        analyzed_at=datetime.now(UTC),
        reasoning="test",
    )
    return strategy


async def test_buys_b_when_a_is_above_b() -> None:
    strategy = _strategy()

    assert await strategy.scan(_update("A", "yes-A", 0.20)) == []
    signals = await strategy.scan(_update("B", "yes-B", 0.10))

    assert len(signals) == 1
    assert signals[0].action == SignalAction.BUY
    assert signals[0].market_id == "B"
    assert signals[0].token_id == "yes-B"


async def test_no_signal_when_a_is_below_b() -> None:
    strategy = _strategy()

    assert await strategy.scan(_update("A", "yes-A", 0.10)) == []
    assert await strategy.scan(_update("B", "yes-B", 0.20)) == []


async def test_no_token_updates_do_not_reach_mispricing() -> None:
    strategy = _strategy()
    calls: list[tuple[PriceUpdate, PriceUpdate, MarketPairRelationship]] = []

    def record(current, other, relationship):
        calls.append((current, other, relationship))
        return None

    strategy._check_mispricing = record  # type: ignore[method-assign]

    await strategy.scan(_update("A", "yes-A", 0.20))
    assert await strategy.scan(_update("B", "no-B", 0.10)) == []
    assert calls == []
