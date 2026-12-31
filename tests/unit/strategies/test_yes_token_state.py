"""poll_divergence and ai_model read YES prices only.

These strategies hold one number per market (a poll estimate or a model's
YES probability) and compare it with a market price.
The scanner sends updates for both the YES and the NO token, keyed by the same
``market_id``. A NO-token update must not be read as the YES price, and must
not overwrite or block YES-side state.
"""

import time
from datetime import datetime
from types import SimpleNamespace

from polybot.models.market import Market
from polybot.models.messages import PriceUpdate, SignalAction
from polybot.models.position import Position
from polybot.plugins.base import MarketContext, Prediction
from polybot.strategies.ai_model import AIModelStrategy, AIPosition, CachedPrediction
from polybot.strategies.poll_divergence import PollData, PollDivergenceStrategy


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


def _market(market_id: str, question: str) -> Market:
    return Market(
        id=market_id,
        question=question,
        outcome_yes_token=f"{market_id}-yes",
        outcome_no_token=f"{market_id}-no",
    )


def _store(*markets: Market) -> SimpleNamespace:
    by_id = {m.id: m for m in markets}

    async def get_market(market_id: str) -> Market | None:
        return by_id.get(market_id)

    return SimpleNamespace(get_market=get_market)


async def _feed(strategy, *updates: PriceUpdate) -> list:
    """Feed updates the way BaseStrategy does: cache by token, then scan."""
    signals = []
    for update in updates:
        strategy._prices[update.token_id] = update
        signals.extend(await strategy.scan(update))
    return signals


# ---------------------------------------------------------------------------
# poll_divergence
# ---------------------------------------------------------------------------


def _poll_strategy(poll_probability: float) -> PollDivergenceStrategy:
    strategy = PollDivergenceStrategy()
    strategy._sqlite = _store(_market("m1", "Will the Republican win the Senate election?"))
    strategy._poll_cache["m1"] = PollData(
        market_id="m1",
        topic="Senate election polls",
        poll_probability=poll_probability,
        poll_sources=[],
        fetched_at=datetime.utcnow(),
        raw_summary="",
    )
    return strategy


async def test_poll_divergence_does_not_read_no_price_as_yes_price() -> None:
    # Polls say 55% YES; the market agrees (YES 0.54, NO 0.46).
    strategy = _poll_strategy(0.55)

    assert await strategy.scan(_update("m1", "m1-no", 0.46)) == []
    assert await strategy.scan(_update("m1", "m1-yes", 0.54)) == []


async def test_poll_divergence_no_update_does_not_block_yes_signal() -> None:
    # Polls say 60% YES; YES trades at 0.50 (NO 0.50 + noise).
    strategy = _poll_strategy(0.60)

    assert await strategy.scan(_update("m1", "m1-no", 0.42)) == []
    signals = await strategy.scan(_update("m1", "m1-yes", 0.50))

    assert len(signals) == 1
    assert signals[0].action == SignalAction.BUY
    assert signals[0].token_id == "m1-yes"


# ---------------------------------------------------------------------------
# ai_model
# ---------------------------------------------------------------------------


class _FakePlugin:
    name = "fake"
    version = "0"

    def __init__(self, yes_probability: float) -> None:
        self.yes_probability = yes_probability
        self.contexts: list[MarketContext] = []

    async def predict(self, context: MarketContext) -> Prediction:
        self.contexts.append(context)
        return Prediction(yes_probability=self.yes_probability, confidence=0.9)

    async def should_update(self) -> bool:
        return False


def _ai_strategy(yes_probability: float) -> tuple[AIModelStrategy, _FakePlugin]:
    strategy = AIModelStrategy()
    plugin = _FakePlugin(yes_probability)
    strategy._plugin = plugin  # type: ignore[assignment]
    strategy._sqlite = _store(_market("m1", "Will it rain?"))
    strategy._last_model_update = datetime.utcnow()
    return strategy, plugin


async def test_ai_model_does_not_read_no_price_as_yes_price() -> None:
    # Model says 60% YES; the market agrees (YES 0.58, NO 0.42).
    strategy, plugin = _ai_strategy(0.60)

    signals = await _feed(strategy, _update("m1", "m1-no", 0.42), _update("m1", "m1-yes", 0.58))

    assert signals == []
    assert strategy._ai_positions == {}
    assert plugin.contexts, "the YES update should reach the model"
    assert all(c.current_yes_price == 0.58 for c in plugin.contexts)


async def test_ai_model_buys_no_at_the_no_token_ask() -> None:
    # Model says 30% YES; YES trades at 0.50, so NO is underpriced.
    strategy, _ = _ai_strategy(0.30)

    signals = await _feed(strategy, _update("m1", "m1-no", 0.52), _update("m1", "m1-yes", 0.50))

    assert len(signals) == 1
    assert signals[0].token_id == "m1-no"
    assert signals[0].price == 0.53  # NO ask, not 1 - YES bid


async def test_ai_model_no_position_exit_uses_no_price() -> None:
    # Holding NO with the model at 40% YES (NO fair value 0.60). NO now trades
    # at 0.59: the edge is gone and the position should close.
    strategy, _ = _ai_strategy(0.40)
    strategy._predictions["m1"] = CachedPrediction(
        prediction=Prediction(yes_probability=0.40, confidence=0.9),
        timestamp=datetime.utcnow(),
        market_price_at_prediction=0.50,
    )
    position = Position(market_id="m1", token_id="m1-no", side="NO", size=10, entry_price=0.50)

    assert await strategy.should_exit(position, _update("m1", "m1-no", 0.59)) is True


async def test_ai_model_no_position_holds_while_edge_remains() -> None:
    # Model at 40% YES (NO fair 0.60); NO trades at 0.45: 15% edge left.
    strategy, _ = _ai_strategy(0.40)
    strategy._predictions["m1"] = CachedPrediction(
        prediction=Prediction(yes_probability=0.40, confidence=0.9),
        timestamp=datetime.utcnow(),
        market_price_at_prediction=0.50,
    )
    position = Position(market_id="m1", token_id="m1-no", side="NO", size=10, entry_price=0.45)

    assert await strategy.should_exit(position, _update("m1", "m1-no", 0.45)) is False


async def test_ai_model_exit_uses_recorded_outcome_when_position_side_is_buy() -> None:
    # Positions built from fills carry side="BUY"; the strategy recorded that
    # this BUY was for the NO token, so the NO-side edge applies.
    strategy, _ = _ai_strategy(0.40)
    strategy._predictions["m1"] = CachedPrediction(
        prediction=Prediction(yes_probability=0.40, confidence=0.9),
        timestamp=datetime.utcnow(),
        market_price_at_prediction=0.50,
    )
    strategy._ai_positions["m1"] = AIPosition(
        market_id="m1", token_id="m1-no", side="NO", entry_edge=0.10, entry_confidence=0.9
    )
    position = Position(market_id="m1", token_id="m1-no", side="BUY", size=10, entry_price=0.50)

    # NO fair value 0.60, NO at 0.45: edge 0.15 is above the entry edge, hold.
    assert await strategy.should_exit(position, _update("m1", "m1-no", 0.45)) is False
    # NO at 0.59: edge gone, exit.
    assert await strategy.should_exit(position, _update("m1", "m1-no", 0.59)) is True
