"""should_exit must work with the shared Position model (no entry_time attribute)."""

import time
from datetime import datetime, timedelta

from polybot.models.messages import PriceUpdate
from polybot.models.position import Position
from polybot.strategies.poll_divergence import PollDivergenceStrategy
from polybot.strategies.volume_spike import VolumeSpikeStrategy


def _update(mid: float = 0.5) -> PriceUpdate:
    return PriceUpdate(
        market_id="m",
        token_id="t",
        bid=mid - 0.01,
        ask=mid + 0.01,
        mid=mid,
        spread=0.02,
        timestamp=int(time.time() * 1000),
    )


def _position(hours_old: float) -> Position:
    return Position(
        market_id="m",
        token_id="t",
        side="BUY",
        size=10,
        entry_price=0.5,
        opened_at=datetime.utcnow() - timedelta(hours=hours_old),
    )


async def test_volume_spike_exits_after_max_hold() -> None:
    strategy = VolumeSpikeStrategy()
    old = _position(strategy.spike_config.max_hold_hours + 1)
    assert await strategy.should_exit(old, _update()) is True


async def test_poll_divergence_exits_stale_position_without_poll_data() -> None:
    strategy = PollDivergenceStrategy()
    assert await strategy.should_exit(_position(25), _update()) is True
    assert await strategy.should_exit(_position(1), _update()) is False
