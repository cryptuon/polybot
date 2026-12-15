"""Polymarket taker-fee model.

Polymarket charges takers ``shares * rate * (P * (1 - P)) ** exponent`` where
``rate`` and ``exponent`` come from the market's Gamma ``feeSchedule``
(``feesEnabled`` false means no fee). The fee is quadratic in price for the
common ``exponent == 1`` case and peaks at P = 0.5.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class FeeSchedule:
    """Taker fee parameters for one market."""

    rate: float = 0.0
    exponent: float = 1.0

    @classmethod
    def from_gamma(
        cls, fee_schedule: Mapping[str, Any] | None, fees_enabled: bool | None = True
    ) -> FeeSchedule | None:
        """Build from Gamma ``feeSchedule``/``feesEnabled``.

        Returns None when the schedule is unknown so callers can fall back to
        a configured default. Returns a zero-rate schedule when the market
        explicitly has fees disabled.
        """
        if fees_enabled is False:
            return cls(rate=0.0)
        if not fee_schedule:
            return None
        try:
            return cls(
                rate=float(fee_schedule["rate"]),
                exponent=float(fee_schedule.get("exponent", 1.0)),
            )
        except (KeyError, TypeError, ValueError):
            return None

    def taker_fee_per_share(self, price: float) -> float:
        """USD fee per share for a taker fill at ``price`` (0-1)."""
        if self.rate <= 0 or not 0.0 < price < 1.0:
            return 0.0
        return self.rate * (price * (1.0 - price)) ** self.exponent


def pair_taker_fee(yes_ask: float, no_ask: float, schedule: FeeSchedule) -> float:
    """USD fee to buy one YES and one NO share as a taker."""
    return schedule.taker_fee_per_share(yes_ask) + schedule.taker_fee_per_share(no_ask)
