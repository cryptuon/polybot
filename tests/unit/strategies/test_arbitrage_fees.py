"""Arbitrage fee model: quadratic taker fee, no double counting (issue #2)."""

import time

import pytest

from polybot.models.messages import PriceUpdate
from polybot.strategies.arbitrage import ArbitrageStrategy
from polybot.strategies.fees import FeeSchedule, pair_taker_fee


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
    """Fetcher returning one deep level per token at the given asks."""
    books = {
        "yes": {"asks": [{"price": str(yes_ask), "size": "1000"}]},
        "no": {"asks": [{"price": str(no_ask), "size": "1000"}]},
    }

    async def fetch(token: str) -> dict:
        return books[token]

    return fetch


def _strategy(rate: float = 0.07) -> ArbitrageStrategy:
    s = ArbitrageStrategy()
    s._book_fetcher = _deep_books(0.0, 0.0)  # replaced per scan in _scan
    s.arb_config.fee_rate = rate
    s.arb_config.min_profit_pct = 0.0
    s._token_pairs = {"yes": "no"}
    s._market_for_token = {"yes": "m1", "no": "m1"}
    return s


async def _scan(s: ArbitrageStrategy, yes_ask: float, no_ask: float):
    s._book_fetcher = _deep_books(yes_ask, no_ask)
    s._last_depth_check.clear()
    s._prices["yes"] = _update("yes", yes_ask)
    s._prices["no"] = _update("no", no_ask)
    return await s.scan(s._prices["no"])


def test_fee_at_midpoint_matches_issue_numbers() -> None:
    assert FeeSchedule(rate=0.07).taker_fee_per_share(0.5) == pytest.approx(0.0175)
    assert pair_taker_fee(0.5, 0.5, FeeSchedule(rate=0.07)) == pytest.approx(0.035)
    assert pair_taker_fee(0.5, 0.5, FeeSchedule(rate=0.04)) == pytest.approx(0.02)


def test_fee_at_extremes_is_small() -> None:
    # YES 0.05 / NO 0.95 at rate 0.07 -> ~0.67% of a $1 pair
    assert pair_taker_fee(0.05, 0.95, FeeSchedule(rate=0.07)) == pytest.approx(0.00665)


def test_fee_is_zero_for_disabled_or_degenerate_inputs() -> None:
    assert FeeSchedule(rate=0.0).taker_fee_per_share(0.5) == 0.0
    assert FeeSchedule(rate=0.07).taker_fee_per_share(0.0) == 0.0
    assert FeeSchedule(rate=0.07).taker_fee_per_share(1.0) == 0.0


def test_from_gamma() -> None:
    sched = FeeSchedule.from_gamma({"rate": 0.05, "exponent": 1, "takerOnly": True})
    assert sched == FeeSchedule(rate=0.05, exponent=1.0)
    assert FeeSchedule.from_gamma(None) is None
    assert FeeSchedule.from_gamma({"rate": 0.05}, fees_enabled=False) == FeeSchedule(rate=0.0)
    assert FeeSchedule.from_gamma({"bogus": 1}) is None


def test_exponent_applies() -> None:
    assert FeeSchedule(rate=0.1, exponent=2).taker_fee_per_share(0.5) == pytest.approx(0.00625)


async def test_midpoint_gap_that_flat_fee_accepted_is_now_rejected() -> None:
    # Sum 0.97 -> 3.09% gross. Old flat model charged 1% and fired;
    # real fee at 0.5/0.5 is 3.5% of a pair, so this is a net loss.
    s = _strategy(rate=0.07)
    s.arb_config.min_profit_pct = 0.005
    assert await _scan(s, 0.485, 0.485) == []


async def test_extreme_price_gap_still_fires() -> None:
    # 0.05 + 0.90 = 0.95 -> 5.26% gross, fee ~0.0035+0.0063 = ~1% net positive
    s = _strategy(rate=0.07)
    s.arb_config.min_profit_pct = 0.005
    signals = await _scan(s, 0.05, 0.90)
    assert len(signals) == 2
    assert signals[0].metadata["profit_pct"] == pytest.approx(
        (0.05 / 0.95) - pair_taker_fee(0.05, 0.90, FeeSchedule(rate=0.07)) / 0.95
    )
    assert signals[0].size == pytest.approx(signals[1].size)


async def test_per_market_schedule_overrides_fallback() -> None:
    s = _strategy(rate=0.07)
    s.arb_config.min_profit_pct = 0.005
    assert await _scan(s, 0.485, 0.485) == []
    s.set_fee_schedule("m1", FeeSchedule(rate=0.0))  # feesEnabled=false market
    assert len(await _scan(s, 0.485, 0.485)) == 2


async def test_on_start_loads_fee_schedules_from_markets() -> None:
    from polybot.models.market import Market

    class _Store:
        async def get_active_markets(self, limit: int = 500) -> list[Market]:
            return [
                Market(
                    id="a",
                    question="a",
                    outcome_yes_token="ya",
                    outcome_no_token="na",
                    fee_rate=0.05,
                ),
                Market(id="b", question="b", outcome_yes_token="yb", outcome_no_token="nb"),
            ]

    s = ArbitrageStrategy()
    s._sqlite = _Store()  # type: ignore[assignment]
    await s._on_start()
    assert s._fee_schedules == {"a": FeeSchedule(rate=0.05, exponent=1.0)}
