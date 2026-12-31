"""Regression tests for shadow position bookkeeping without market I/O."""

import pytest

from polybot.core.shadow_tracker import ShadowFillAssumption, ShadowPositionTracker


def tracker(fill: ShadowFillAssumption = ShadowFillAssumption.IMMEDIATE) -> ShadowPositionTracker:
    return ShadowPositionTracker(fill_assumption=fill, slippage_bps=0, apply_fees=False)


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
    subject = ShadowPositionTracker()
    signal(subject, "CLOSE", 10, 0.45)
    assert subject.get_trades()[0]["fee"] == 0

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


@pytest.mark.parametrize(
    ("action", "bid", "ask", "expected"),
    [
        ("BUY", 0.48, 0.52, 0.5213),
        ("SELL", 0.48, 0.52, 0.4788),
        ("BUY", 0.98, 0.999, 1.0),
        ("SELL", 0.0, 0.01, 0.0),
        ("SELL", -0.01, 0.01, 0.0),
    ],
)
def test_default_crosses_spread_with_bounded_slippage(
    action: str, bid: float, ask: float, expected: float
) -> None:
    subject = ShadowPositionTracker()
    signal(subject, action, 10, 0.50, bid=bid, ask=ask)
    assert subject.get_positions()[0]["entry_price"] == pytest.approx(expected)
    assert subject.get_trades()[0]["fee"] == pytest.approx(10 * 0.07 * expected * (1 - expected))


def test_net_fees_on_partial_close_reversal_and_short_close() -> None:
    subject = ShadowPositionTracker(slippage_bps=0, fee_rate=0.1)
    signal(subject, "BUY", 5, 0.2)
    signal(subject, "BUY", 5, 0.4)
    # Entry fees are 0.08 + 0.12. Four shares incur 0.08 entry and 0.10 exit.
    signal(subject, "SELL", 4, 0.5)
    assert subject.get_summary()["realized_pnl"] == pytest.approx(0.62)
    signal(subject, "SELL", 10, 0.5)
    assert subject.get_summary()["realized_pnl"] == pytest.approx(1.55)
    signal(subject, "CLOSE", 4, 0.35, bid=0.3, ask=0.4)
    close = subject.get_trades()[0]
    assert close["side"] == "BUY"
    assert close["fee"] == pytest.approx(0.096)
    assert subject.get_stats("alpha")["total_realized_pnl"] == pytest.approx(1.754)


def test_global_tracker_reads_shadow_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    from polybot import config
    from polybot.core import shadow_tracker

    monkeypatch.setenv("SHADOW_FILL_ASSUMPTION", "passive")
    monkeypatch.setenv("SHADOW_SLIPPAGE_BPS", "100")
    monkeypatch.setenv("SHADOW_FEE_RATE", "0.1")
    monkeypatch.setattr(config, "_settings", None)
    monkeypatch.setattr(shadow_tracker, "_shadow_tracker", None)
    subject = shadow_tracker.get_shadow_tracker()
    signal(subject, "BUY", 10, 0.5, bid=0.4, ask=0.6)
    trade = subject.get_trades()[0]
    assert trade["simulated_fill_price"] == pytest.approx(0.404)
    assert trade["fee"] == pytest.approx(0.404 * 0.596)


def test_close_short_buys_at_ask() -> None:
    subject = tracker(ShadowFillAssumption.AGGRESSIVE)
    signal(subject, "SELL", 10, 0.50)
    signal(subject, "CLOSE", 10, 0.40, bid=0.39, ask=0.42)

    assert subject.get_stats("alpha")["total_realized_pnl"] == pytest.approx(0.80)
