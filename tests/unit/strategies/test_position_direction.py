"""Live outcome tokens use the long exit rules."""

from datetime import datetime

import pytest

from polybot.models.messages import PriceUpdate
from polybot.models.position import Position
from polybot.plugins.base import Prediction
from polybot.strategies.ai_model import AIModelStrategy, CachedPrediction
from polybot.strategies.momentum import MarketMomentum, MomentumStrategy
from polybot.strategies.poll_divergence import PollData, PollDivergenceStrategy
from polybot.strategies.volume_spike import VolumeSpikeStrategy


@pytest.fixture(params=["YES", "NO"])
def position(request: pytest.FixtureRequest) -> Position:
    return Position(market_id="m", token_id="t", side=request.param, size=10, entry_price=0.5)


@pytest.fixture
def quote() -> PriceUpdate:
    return PriceUpdate(market_id="m", token_id="t", bid=0.53, ask=0.535, mid=0.5325, spread=0.005)


async def test_momentum_holds_below_profit_target(position: Position, quote: PriceUpdate) -> None:
    strategy = MomentumStrategy()
    strategy._momentum["t"] = MarketMomentum(market_id="m", token_id="t")
    assert not await strategy.should_exit(position, quote)


async def test_volume_spike_takes_profit(position: Position, quote: PriceUpdate) -> None:
    assert await VolumeSpikeStrategy().should_exit(position, quote)


async def test_poll_holds_while_undervalued(position: Position, quote: PriceUpdate) -> None:
    strategy = PollDivergenceStrategy()
    strategy._poll_cache["m"] = PollData("m", "topic", 0.8, [], datetime.utcnow(), "")
    assert not await strategy.should_exit(position, quote)


async def test_ai_compares_no_quote_to_no_probability(quote: PriceUpdate) -> None:
    strategy = AIModelStrategy()
    strategy._predictions["m"] = CachedPrediction(
        Prediction(yes_probability=0.55, confidence=1), datetime.utcnow(), 0.5
    )
    position = Position(market_id="m", token_id="t", outcome="NO", size=10, entry_price=0.5)
    quote.mid = 0.7
    assert await strategy.should_exit(position, quote)
