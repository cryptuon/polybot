"""Walk both order-book ladders to size a YES/NO pair arbitrage.

Top of book says a pair is cheap; it does not say how much of it you can buy
at that price. ``fill_pair`` walks the YES and NO ask ladders together, one
chunk at a time, and stops as soon as the next chunk is no longer worth
buying after taker fees. The result is the largest fill that is still
profitable, which may be much smaller than the requested size.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from polybot.strategies.fees import FeeSchedule

Level = tuple[float, float]  # (price, size in shares)


def parse_levels(raw: Iterable[Mapping[str, Any]] | None) -> list[Level]:
    """Parse CLOB ``[{"price": "0.48", "size": "120"}]`` levels, best (lowest) ask first.

    Levels with a non-numeric, non-positive or out-of-range price or size are dropped.
    """
    levels: list[Level] = []
    for item in raw or []:
        try:
            price, size = float(item["price"]), float(item["size"])
        except (KeyError, TypeError, ValueError):
            continue
        if 0.0 < price < 1.0 and size > 0.0:
            levels.append((price, size))
    return sorted(levels)


@dataclass(frozen=True)
class PairFill:
    """A profitable YES+NO fill found by walking both ladders."""

    shares: float
    yes_cost: float  # USD, before fees
    no_cost: float
    fee: float  # USD, both legs
    yes_limit: float  # worst YES price touched
    no_limit: float

    @property
    def cost(self) -> float:
        return self.yes_cost + self.no_cost

    @property
    def net_profit_usd(self) -> float:
        # Each share pair pays $1 at resolution.
        return self.shares - self.cost - self.fee

    @property
    def net_profit_pct(self) -> float:
        """Net profit as a fraction of the pre-fee cost (same basis as the top-of-book check)."""
        return self.net_profit_usd / self.cost if self.cost else 0.0


def fill_pair(
    yes_asks: list[Level],
    no_asks: list[Level],
    schedule: FeeSchedule,
    budget_usd: float,
    min_profit_pct: float = 0.0,
) -> PairFill | None:
    """Largest profitable YES+NO fill within ``budget_usd`` (pre-fee cost plus fees).

    Both ladders must be sorted best (lowest) price first, as ``parse_levels``
    returns them. Every chunk added must itself clear ``min_profit_pct`` after
    fees, so deeper, worse-priced levels are only used while they still pay.
    Returns None if not even the first chunk qualifies.
    """
    yes_i = no_i = 0
    yes_left = yes_asks[0][1] if yes_asks else 0.0
    no_left = no_asks[0][1] if no_asks else 0.0
    spent = shares = yes_cost = no_cost = fees = 0.0
    yes_limit = no_limit = 0.0

    while yes_i < len(yes_asks) and no_i < len(no_asks):
        py, pn = yes_asks[yes_i][0], no_asks[no_i][0]
        pair_price = py + pn
        pair_fee = schedule.taker_fee_per_share(py) + schedule.taker_fee_per_share(pn)
        if pair_price >= 1.0 or (1.0 - pair_price - pair_fee) / pair_price < min_profit_pct:
            break  # ladders only get worse from here

        chunk = min(yes_left, no_left, (budget_usd - spent) / (pair_price + pair_fee))
        if chunk <= 0:
            break

        shares += chunk
        yes_cost += chunk * py
        no_cost += chunk * pn
        fees += chunk * pair_fee
        spent += chunk * (pair_price + pair_fee)
        yes_limit, no_limit = py, pn

        yes_left -= chunk
        no_left -= chunk
        if yes_left <= 1e-9:
            yes_i += 1
            yes_left = yes_asks[yes_i][1] if yes_i < len(yes_asks) else 0.0
        if no_left <= 1e-9:
            no_i += 1
            no_left = no_asks[no_i][1] if no_i < len(no_asks) else 0.0
        if spent >= budget_usd - 1e-9:
            break

    if shares <= 0:
        return None
    return PairFill(shares, yes_cost, no_cost, fees, yes_limit, no_limit)
