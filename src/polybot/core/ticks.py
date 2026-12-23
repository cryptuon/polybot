"""Tick-size price rounding helpers for Polymarket orders and shadow fills."""

from __future__ import annotations

from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from polybot.models.order import OrderSide


def round_to_tick(price: float, tick: float, side: str) -> float:
    """Round ``price`` conservatively to ``tick`` for ``BUY`` (down) or ``SELL`` (up).

    Results are clamped to ``[tick, 1.0 - tick]`` so edge prices never leave
    Polymarket's valid probability book.
    """
    if tick <= 0 or tick >= 1:
        raise ValueError(f"tick must be in (0, 1), got {tick!r}")

    normalized_side = side.strip().upper()
    if normalized_side not in {OrderSide.BUY, OrderSide.SELL}:
        raise ValueError(f"side must be 'BUY' or 'SELL', got {side!r}")

    d_price = Decimal(str(price))
    d_tick = Decimal(str(tick))
    rounding = ROUND_FLOOR if normalized_side == OrderSide.BUY else ROUND_CEILING
    steps = (d_price / d_tick).to_integral_value(rounding=rounding)
    rounded = steps * d_tick

    min_price = d_tick
    max_price = Decimal("1") - d_tick
    clamped = max(min_price, min(max_price, rounded))
    return float(clamped)
