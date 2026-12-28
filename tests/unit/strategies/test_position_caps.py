"""Position caps must count the positions loaded into strategy state (issue #176)."""

from polybot.models.messages import PriceUpdate, SignalAction
from polybot.models.position import Position
from polybot.strategies import momentum as momentum_mod
from polybot.strategies import volume_spike as volume_spike_mod
from polybot.strategies.momentum import MomentumStrategy
from polybot.strategies.volume_spike import VolumeSpikeStrategy


class _Clock:
    def __init__(self, now: float) -> None:
        self.now = now

    def time(self) -> float:
        return self.now


def _update(token: str, mid: float, spread: float, ts: float) -> PriceUpdate:
    return PriceUpdate(
        market_id="m-" + token,
        token_id=token,
        bid=mid - spread / 2,
        ask=mid + spread / 2,
        mid=mid,
        spread=spread,
        timestamp=int(ts * 1000),
    )


def _positions(count: int, side: str) -> dict[str, Position]:
    return {
        f"m-{side}{i}:tok{i}": Position(
            market_id=f"m-{side}{i}",
            token_id=f"tok{i}",
            side=side,
            size=10,
            entry_price=0.5,
        )
        for i in range(count)
    }


async def _feed_momentum(
    strategy: MomentumStrategy,
    token: str,
    clock: _Clock,
    start: float,
    end: float,
) -> list:
    signals = []
    for i in range(12):
        clock.now += 1
        mid = start + (end - start) * i / 11
        signals.extend(await strategy.scan(_update(token, mid, 0.02, clock.now)))
    return signals


async def test_momentum_long_position_cap(monkeypatch) -> None:
    clock = _Clock(1_000_000.0)
    monkeypatch.setattr(momentum_mod, "time", clock)
    strategy = MomentumStrategy()
    strategy._state.positions = _positions(5, "BUY")

    signals = await _feed_momentum(strategy, "tok9", clock, 0.40, 0.51)

    assert signals == []
    assert strategy.get_stats()["long_positions"] == 5


async def test_momentum_short_position_cap(monkeypatch) -> None:
    clock = _Clock(1_000_000.0)
    monkeypatch.setattr(momentum_mod, "time", clock)
    strategy = MomentumStrategy()
    strategy._state.positions = _positions(5, "SELL")

    signals = await _feed_momentum(strategy, "tok9", clock, 0.51, 0.40)

    assert signals == []
    assert strategy.get_stats()["short_positions"] == 5


async def test_momentum_caps_count_live_side_names_and_open_below_cap(monkeypatch) -> None:
    clock = _Clock(1_000_000.0)
    monkeypatch.setattr(momentum_mod, "time", clock)
    strategy = MomentumStrategy()
    strategy._state.positions = _positions(4, "YES")

    signals = await _feed_momentum(strategy, "tok9", clock, 0.40, 0.51)

    assert [s.action for s in signals] == [SignalAction.BUY]
    assert strategy.get_stats()["long_positions"] == 4
    assert strategy.get_stats()["short_positions"] == 0

    strategy._state.positions.update(_positions(5, "NO"))
    clock.now += 1_000.0
    signals = await _feed_momentum(strategy, "tok10", clock, 0.51, 0.40)
    assert signals == []


async def test_volume_spike_counts_state_positions_at_cap(monkeypatch) -> None:
    strategy = VolumeSpikeStrategy()

    async def scan_spike(clock: _Clock, token: str) -> list:
        monkeypatch.setattr(volume_spike_mod, "time", clock)
        t = clock.now
        points = [(t + i * 60, 0.50 + (0.001 if i % 2 else -0.001), 0.04) for i in range(50)]
        points += [(t + 3000 + i, 0.50 + 0.01 * i, 0.01) for i in range(8)]
        signals = []
        for ts, mid, spread in points:
            clock.now = ts
            signals.extend(await strategy.scan(_update(token, mid, spread, ts)))
        return signals

    signals = await scan_spike(_Clock(2_000_000.0), "v9")
    assert [s.action for s in signals] == [SignalAction.SELL]

    strategy = VolumeSpikeStrategy()
    strategy._state.positions = _positions(5, "BUY")
    signals = await scan_spike(_Clock(2_000_000.0), "v9")

    assert signals == []
    assert strategy.get_stats()["active_positions"] == 5
