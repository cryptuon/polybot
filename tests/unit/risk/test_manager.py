"""RiskManager.check_pre_trade: one test per check, plus day rollover and PnL counting."""

from datetime import datetime, timedelta

import pytest

from polybot.config import RiskConfig, Settings
from polybot.risk.manager import RiskManager
from polybot.risk.models import AssetClass, VenuePosition

VENUE = "polymarket"


class _Clock:
    """Settable UTC clock for the risk manager."""

    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


def _manager(clock: _Clock | None = None, **limits: float) -> RiskManager:
    risk = {
        "max_position_size_usd": 100.0,
        "max_total_exposure_usd": 1000.0,
        "max_venue_exposure_usd": 1000.0,
        "daily_loss_limit_usd": 50.0,
        "max_open_orders": 3,
        "max_venue_concentration": 1.0,
        "max_delta": 10_000.0,
    }
    risk.update(limits)
    manager = RiskManager(Settings(risk=RiskConfig(**risk)), now=clock)
    manager.register_venue(VENUE)
    return manager


def _position(notional: float, symbol: str = "m1", token_id: str = "t1") -> VenuePosition:
    return VenuePosition(
        venue=VENUE,
        asset_class=AssetClass.PREDICTION,
        symbol=symbol,
        token_id=token_id,
        side="long",
        size=notional / 0.5,
        entry_price=0.5,
        notional_usd=notional,
    )


def _check(manager: RiskManager, size: float = 10.0, price: float = 0.5, side: str = "buy"):
    return manager.check_pre_trade(venue=VENUE, symbol="m9", side=side, size=size, price=price)


def test_approves_order_within_all_limits() -> None:
    result = _check(_manager())
    assert result.approved
    assert result.warnings == []
    assert result.adjusted_size is None


def test_rejects_order_above_position_size_limit() -> None:
    result = _check(_manager(), size=300.0, price=0.5)  # $150 > $100
    assert not result.approved
    assert "Position size" in result.reason


def test_rejects_order_after_daily_loss_limit() -> None:
    manager = _manager()
    manager.record_pnl(VENUE, -60.0)
    result = _check(manager)
    assert not result.approved
    assert "Daily loss limit" in result.reason


def test_rejects_order_when_total_exposure_is_used_up() -> None:
    manager = _manager(max_total_exposure_usd=100.0)
    manager.update_position(_position(100.0))
    result = _check(manager)
    assert not result.approved
    assert "Total exposure limit" in result.reason


def test_reduces_size_to_fit_total_exposure() -> None:
    manager = _manager(max_total_exposure_usd=100.0)
    manager.update_position(_position(90.0))
    result = _check(manager, size=40.0, price=0.5)  # $20, only $10 left
    assert result.approved
    assert result.adjusted_size == pytest.approx(20.0)
    assert any("Size reduced" in w for w in result.warnings)


def test_rejects_order_above_venue_exposure_limit() -> None:
    manager = _manager(max_venue_exposure_usd=50.0)
    manager.update_position(_position(45.0))
    result = _check(manager)  # $5 + $45 = $50 is fine, $5.01 more is not
    assert result.approved
    result = _check(manager, size=12.0)
    assert not result.approved
    assert f"Venue {VENUE} exposure limit" in result.reason


def test_rejects_order_at_open_orders_limit() -> None:
    manager = _manager(max_open_orders=2)
    manager.increment_open_orders()
    assert _check(manager).approved
    manager.increment_open_orders()
    result = _check(manager)
    assert not result.approved
    assert "Max open orders" in result.reason
    manager.decrement_open_orders()
    assert _check(manager).approved


def test_warns_when_delta_limit_would_be_breached() -> None:
    result = _check(_manager(max_delta=1.0))
    assert result.approved
    assert any("delta limit" in w for w in result.warnings)


def test_warns_on_high_venue_concentration() -> None:
    manager = _manager(max_venue_concentration=0.7)
    manager.update_position(_position(10.0))
    result = _check(manager)
    assert result.approved
    assert any("High venue concentration" in w for w in result.warnings)


def test_loss_from_previous_utc_day_does_not_block_orders() -> None:
    clock = _Clock(datetime(2026, 12, 18, 23, 59))
    manager = _manager(clock)
    manager.record_pnl(VENUE, -60.0)
    assert not _check(manager).approved

    clock.now += timedelta(minutes=2)  # 2026-12-19 00:01 UTC
    assert _check(manager).approved
    assert manager.get_risk_status()["daily_pnl"] == 0


def test_snapshot_also_resets_on_new_utc_day() -> None:
    clock = _Clock(datetime(2026, 12, 18, 12, 0))
    manager = _manager(clock)
    manager.record_pnl(VENUE, -20.0)

    clock.now += timedelta(days=1)
    manager.update_position(_position(10.0))  # takes a snapshot
    assert manager.get_risk_status()["daily_pnl"] == 0


def test_same_utc_day_keeps_daily_loss() -> None:
    clock = _Clock(datetime(2026, 12, 18, 0, 1))
    manager = _manager(clock)
    manager.record_pnl(VENUE, -60.0)
    clock.now += timedelta(hours=23)
    assert not _check(manager).approved


def test_closing_a_position_records_its_pnl_once() -> None:
    manager = _manager()
    manager.update_position(_position(10.0))
    manager.close_position(VENUE, "m1", "t1", realized_pnl=-10.0)
    assert manager.get_risk_status()["daily_pnl"] == pytest.approx(-10.0)
