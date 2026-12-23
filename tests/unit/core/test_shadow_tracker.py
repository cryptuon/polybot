"""Regression tests for shadow position bookkeeping without market I/O."""

import pytest

from polybot.core.shadow_tracker import ShadowFillAssumption, ShadowPositionTracker


def tracker(fill: ShadowFillAssumption = ShadowFillAssumption.IMMEDIATE) -> ShadowPositionTracker:
    return ShadowPositionTracker(fill_assumption=fill, slippage_bps=0)


def signal(
    subject: ShadowPositionTracker,
    action: str,
    size: float,
    price: float,
    strategy: str = "alpha",
    **quotes: float,
) -> None:
    subject.simulate_signal(strategy, "market", "token", action, price, size, **quotes)


def test_average_into_long_position() -> None:
    subject = tracker()
    signal(subject, "BUY", 10, 0.40)
    signal(subject, "BUY", 10, 0.60)

    positions = subject.get_positions("alpha")
    assert len(positions) == 1
    assert positions[0]["direction"] == "long"
    assert positions[0]["side"] == "BUY"
    assert positions[0]["size"] == 20
    assert positions[0]["entry_price"] == pytest.approx(0.50)


def test_partial_close_realizes_profit_and_keeps_remainder() -> None:
    subject = tracker()
    signal(subject, "BUY", 10, 0.40)
    signal(subject, "SELL", 4, 0.50)

    positions = subject.get_positions("alpha")
    assert len(positions) == 1
    assert positions[0]["size"] == 6
    stats = subject.get_stats("alpha")
    assert stats["total_realized_pnl"] == pytest.approx(0.40)
    assert stats["winning_trades"] == 1


def test_losing_close_opens_reverse_short() -> None:
    subject = tracker()
    signal(subject, "BUY", 10, 0.40)
    signal(subject, "SELL", 15, 0.30)

    positions = subject.get_positions("alpha")
    assert len(positions) == 1
    assert positions[0]["direction"] == "short"
    assert positions[0]["side"] == "SELL"
    assert positions[0]["size"] == 5
    assert positions[0]["entry_price"] == pytest.approx(0.30)
    assert subject.get_stats("alpha")["total_realized_pnl"] == pytest.approx(-1.0)


def test_explicit_close_realizes_profit() -> None:
    subject = tracker()
    signal(subject, "BUY", 10, 0.40)
    signal(subject, "CLOSE", 10, 0.45)

    assert subject.get_positions("alpha") == []
    assert subject.get_stats("alpha")["total_realized_pnl"] == pytest.approx(0.50)


def test_close_without_position_records_signal_but_no_position() -> None:
    subject = tracker()
    signal(subject, "CLOSE", 10, 0.45)

    assert subject.get_positions("alpha") == []
    assert subject.get_stats("alpha")["total_trades"] == 1
    assert subject.get_stats("alpha")["total_realized_pnl"] == 0


def test_reset_only_clears_selected_strategy() -> None:
    subject = tracker()
    signal(subject, "BUY", 10, 0.40, "alpha")
    signal(subject, "BUY", 5, 0.60, "beta")
    subject.reset("alpha")

    assert subject.get_positions("alpha") == []
    assert subject.get_stats("alpha") == {}
    assert len(subject.get_positions("beta")) == 1
    assert subject.get_stats("beta")["total_trades"] == 1


def test_aggressive_buy_fills_at_ask() -> None:
    subject = tracker(ShadowFillAssumption.AGGRESSIVE)
    signal(subject, "BUY", 10, 0.40, bid=0.39, ask=0.42)

    assert subject.get_positions("alpha")[0]["entry_price"] == pytest.approx(0.42)
    assert subject.get_trades("alpha")[0]["simulated_fill_price"] == pytest.approx(0.42)


def test_close_short_buys_at_ask() -> None:
    subject = tracker(ShadowFillAssumption.AGGRESSIVE)
    signal(subject, "SELL", 10, 0.50)
    signal(subject, "CLOSE", 10, 0.40, bid=0.39, ask=0.42)

    assert subject.get_stats("alpha")["total_realized_pnl"] == pytest.approx(0.80)
