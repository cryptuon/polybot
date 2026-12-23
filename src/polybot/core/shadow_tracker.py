"""Shadow position tracker for paper trading analysis.

Tracks simulated positions and PnL for strategies running in shadow mode.
Allows comparison of shadow vs real trading performance.
"""

import logging
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from polybot.config import ShadowFillAssumption, get_settings
from polybot.models.market import Market
from polybot.strategies.fees import FeeSchedule

logger = logging.getLogger(__name__)


@dataclass
class ShadowPosition:
    """A simulated position in shadow mode."""

    id: str
    strategy: str
    market_id: str
    token_id: str
    side: str  # "BUY" or "SELL"
    size: float
    entry_price: float
    entry_time: datetime
    current_price: float = 0.0
    unrealized_pnl: float = 0.0
    status: str = "open"  # "open", "closed"
    exit_price: float | None = None
    exit_time: datetime | None = None
    realized_pnl: float = 0.0
    entry_fee: float = 0.0

    def update_price(self, price: float) -> None:
        """Update current price and unrealized PnL."""
        self.current_price = price
        if self.side == "BUY":
            self.unrealized_pnl = (price - self.entry_price) * self.size
        else:
            self.unrealized_pnl = (self.entry_price - price) * self.size

    def close(self, exit_price: float, exit_fee: float = 0.0) -> float:
        """Close the position and calculate realized PnL."""
        self.exit_price = exit_price
        self.exit_time = datetime.utcnow()
        self.status = "closed"

        if self.side == "BUY":
            self.realized_pnl = (exit_price - self.entry_price) * self.size
        else:
            self.realized_pnl = (self.entry_price - exit_price) * self.size

        self.realized_pnl -= self.entry_fee + exit_fee
        self.unrealized_pnl = 0.0
        return self.realized_pnl

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        # Calculate unrealized PnL dynamically to ensure accuracy
        if self.status == "open" and self.current_price > 0:
            if self.side == "BUY":
                unrealized = (self.current_price - self.entry_price) * self.size
            else:
                unrealized = (self.entry_price - self.current_price) * self.size
        else:
            unrealized = self.unrealized_pnl

        return {
            "id": self.id,
            "strategy": self.strategy,
            "market_id": self.market_id,
            "token_id": self.token_id,
            "side": self.side,
            "size": self.size,
            "entry_price": self.entry_price,
            "entry_time": self.entry_time.isoformat() if self.entry_time else None,
            "current_price": self.current_price,
            "unrealized_pnl": round(unrealized, 4),
            "status": self.status,
            "exit_price": self.exit_price,
            "exit_time": self.exit_time.isoformat() if self.exit_time else None,
            "realized_pnl": self.realized_pnl,
        }


@dataclass
class ShadowTrade:
    """A simulated trade in shadow mode."""

    id: str
    strategy: str
    market_id: str
    token_id: str
    side: str
    price: float
    size: float
    notional: float
    timestamp: datetime
    signal_reason: str
    signal_confidence: float
    simulated_fill_price: float
    slippage: float = 0.0
    fee: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        return {
            "id": self.id,
            "strategy": self.strategy,
            "market_id": self.market_id,
            "token_id": self.token_id,
            "side": self.side,
            "price": self.price,
            "size": self.size,
            "notional": self.notional,
            "timestamp": self.timestamp.isoformat() if self.timestamp else None,
            "signal_reason": self.signal_reason,
            "signal_confidence": self.signal_confidence,
            "simulated_fill_price": self.simulated_fill_price,
            "slippage": self.slippage,
            "fee": self.fee,
        }


@dataclass
class ShadowStrategyStats:
    """Aggregated stats for a strategy in shadow mode."""

    strategy: str
    total_trades: int = 0
    winning_trades: int = 0
    losing_trades: int = 0
    total_realized_pnl: float = 0.0
    total_unrealized_pnl: float = 0.0
    total_volume: float = 0.0
    avg_trade_pnl: float = 0.0
    win_rate: float = 0.0
    largest_win: float = 0.0
    largest_loss: float = 0.0
    open_positions: int = 0
    start_time: datetime | None = None
    last_trade_time: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        return {
            "strategy": self.strategy,
            "total_trades": self.total_trades,
            "winning_trades": self.winning_trades,
            "losing_trades": self.losing_trades,
            "total_realized_pnl": round(self.total_realized_pnl, 4),
            "total_unrealized_pnl": round(self.total_unrealized_pnl, 4),
            "total_pnl": round(self.total_realized_pnl + self.total_unrealized_pnl, 4),
            "total_volume": round(self.total_volume, 2),
            "avg_trade_pnl": round(self.avg_trade_pnl, 4),
            "win_rate": round(self.win_rate, 4),
            "largest_win": round(self.largest_win, 4),
            "largest_loss": round(self.largest_loss, 4),
            "open_positions": self.open_positions,
            "start_time": self.start_time.isoformat() if self.start_time else None,
            "last_trade_time": self.last_trade_time.isoformat() if self.last_trade_time else None,
        }


class ShadowPositionTracker:
    """Tracks simulated positions and PnL for shadow mode strategies.

    Features:
    - Simulates order fills at configurable prices
    - Tracks open positions per strategy
    - Calculates realized and unrealized PnL
    - Maintains trade history for analysis
    - Aggregates stats per strategy
    """

    def __init__(
        self,
        fill_assumption: ShadowFillAssumption = ShadowFillAssumption.CROSS_SPREAD,
        slippage_bps: float = 25,
        apply_fees: bool = True,
        fee_rate: float = 0.07,
    ) -> None:
        """Initialize the tracker.

        Args:
            fill_assumption: How to simulate order fills
            slippage_bps: Additional slippage in basis points (100 bps = 1%)
            apply_fees: Charge taker fees on simulated fills
            fee_rate: Fallback rate when market fees are unknown
        """
        self._fill_assumption = fill_assumption
        self._slippage_bps = slippage_bps
        self._apply_fees = apply_fees
        self._fallback_schedule = FeeSchedule(rate=fee_rate)

        # Positions by strategy -> market:token -> position
        self._positions: dict[str, dict[str, ShadowPosition]] = {}

        # Trade history by strategy
        self._trades: dict[str, list[ShadowTrade]] = {}

        # Stats per strategy
        self._stats: dict[str, ShadowStrategyStats] = {}

        # Current prices for unrealized PnL calculation
        self._current_prices: dict[str, float] = {}  # token_id -> price

        # Trade ID counter
        self._trade_counter = 0

    def simulate_signal(
        self,
        strategy: str,
        market_id: str,
        token_id: str,
        action: str,  # "BUY", "SELL", "CLOSE"
        signal_price: float,
        size: float,
        reason: str = "",
        confidence: float = 0.0,
        bid: float | None = None,
        ask: float | None = None,
        market: Market | None = None,
    ) -> ShadowTrade | None:
        """Simulate a trading signal and create shadow trade/position.

        Args:
            strategy: Strategy name
            market_id: Market ID
            token_id: Token ID
            action: Signal action (BUY, SELL, CLOSE)
            signal_price: Price from signal
            size: Order size
            reason: Signal reason
            confidence: Signal confidence
            bid: Current bid price (for fill simulation)
            ask: Current ask price (for fill simulation)
            market: Optional venue tick size and fee schedule

        Returns:
            ShadowTrade if simulated, None if rejected
        """
        # Initialize strategy tracking if needed
        if strategy not in self._positions:
            self._positions[strategy] = {}
            self._trades[strategy] = []
            self._stats[strategy] = ShadowStrategyStats(
                strategy=strategy,
                start_time=datetime.utcnow(),
            )

        # Update current prices for all positions of this token (for unrealized PnL)
        # Use midpoint of bid/ask as the "current" market price
        if bid is not None and ask is not None:
            market_price = (bid + ask) / 2
        elif bid is not None:
            market_price = bid
        elif ask is not None:
            market_price = ask
        else:
            market_price = signal_price

        # Update existing positions with current price
        self.update_price(token_id, market_price)

        pos_key = f"{market_id}:{token_id}"
        existing_pos = self._positions[strategy].get(pos_key)
        side = action
        if action == "CLOSE":
            side = "BUY" if existing_pos and existing_pos.side == "SELL" else "SELL"
            size = existing_pos.size if existing_pos else 0.0

        fill_price = self._calculate_fill_price(
            signal_price, side, bid, ask, market.tick_size if market else None
        )
        schedule = self._fallback_schedule
        if market and market.fee_rate is not None:
            schedule = FeeSchedule(
                market.fee_rate, market.fee_exponent if market.fee_exponent is not None else 1.0
            )
        fee_per_share = schedule.taker_fee_per_share(fill_price) if self._apply_fees else 0.0

        # Create trade record
        self._trade_counter += 1
        trade_id = f"shadow_{strategy}_{self._trade_counter}"

        trade = ShadowTrade(
            id=trade_id,
            strategy=strategy,
            market_id=market_id,
            token_id=token_id,
            side=side,
            price=signal_price,
            size=size,
            notional=fill_price * size,
            timestamp=datetime.utcnow(),
            signal_reason=reason,
            signal_confidence=confidence,
            simulated_fill_price=fill_price,
            fee=fee_per_share * size,
            slippage=abs(fill_price - signal_price),
        )

        self._trades[strategy].append(trade)

        # Update stats
        stats = self._stats[strategy]
        stats.total_trades += 1
        stats.total_volume += trade.notional
        stats.last_trade_time = trade.timestamp

        if action == "CLOSE":
            # Explicit close - close existing position
            if existing_pos:
                pnl = existing_pos.close(fill_price, trade.fee)
                del self._positions[strategy][pos_key]

                stats.total_realized_pnl += pnl
                stats.open_positions = len(self._positions[strategy])

                if pnl > 0:
                    stats.winning_trades += 1
                    stats.largest_win = max(stats.largest_win, pnl)
                else:
                    stats.losing_trades += 1
                    stats.largest_loss = min(stats.largest_loss, pnl)

                logger.info(
                    f"[SHADOW] {strategy} closed position {pos_key}: "
                    f"PnL=${pnl:.4f}, total=${stats.total_realized_pnl:.4f}"
                )
        else:
            # BUY or SELL - check for opposing position first
            if existing_pos and existing_pos.side != action:
                # Opposing position exists - close or reduce it
                if size >= existing_pos.size:
                    # Full close (and possibly open reverse)
                    pnl = existing_pos.close(fill_price, fee_per_share * existing_pos.size)
                    del self._positions[strategy][pos_key]

                    stats.total_realized_pnl += pnl
                    if pnl > 0:
                        stats.winning_trades += 1
                        stats.largest_win = max(stats.largest_win, pnl)
                    else:
                        stats.losing_trades += 1
                        stats.largest_loss = min(stats.largest_loss, pnl)

                    logger.info(
                        f"[SHADOW] {strategy} closed {existing_pos.side} position {pos_key}: "
                        f"PnL=${pnl:.4f}, total=${stats.total_realized_pnl:.4f}"
                    )

                    # If size exceeds existing, open new position with remainder
                    remainder = size - existing_pos.size
                    if remainder > 0.01:  # Minimum position size
                        position = ShadowPosition(
                            id=f"shadow_pos_{strategy}_{self._trade_counter}",
                            strategy=strategy,
                            market_id=market_id,
                            token_id=token_id,
                            side=action,
                            size=remainder,
                            entry_fee=fee_per_share * remainder,
                            entry_price=fill_price,
                            entry_time=datetime.utcnow(),
                            current_price=market_price,
                        )
                        self._positions[strategy][pos_key] = position
                        logger.info(
                            f"[SHADOW] {strategy} opened reverse {action} {remainder:.4f}@{fill_price:.4f}"
                        )
                else:
                    # Partial close - reduce existing position
                    close_size = size
                    # Calculate PnL for the closed portion
                    if existing_pos.side == "BUY":
                        pnl = (fill_price - existing_pos.entry_price) * close_size
                    else:
                        pnl = (existing_pos.entry_price - fill_price) * close_size

                    entry_fee = existing_pos.entry_fee * close_size / existing_pos.size
                    existing_pos.entry_fee -= entry_fee
                    pnl -= entry_fee + trade.fee
                    existing_pos.size -= close_size
                    stats.total_realized_pnl += pnl

                    if pnl > 0:
                        stats.winning_trades += 1
                        stats.largest_win = max(stats.largest_win, pnl)
                    else:
                        stats.losing_trades += 1
                        stats.largest_loss = min(stats.largest_loss, pnl)

                    logger.info(
                        f"[SHADOW] {strategy} reduced {existing_pos.side} by {close_size:.4f}: "
                        f"PnL=${pnl:.4f}, remaining={existing_pos.size:.4f}"
                    )

                stats.open_positions = len(
                    [p for p in self._positions[strategy].values() if p.status == "open"]
                )

            elif existing_pos and existing_pos.side == action:
                # Same direction - add to existing position (average in)
                total_cost = existing_pos.entry_price * existing_pos.size + fill_price * size
                existing_pos.entry_fee += trade.fee
                existing_pos.size += size
                existing_pos.entry_price = total_cost / existing_pos.size
                existing_pos.current_price = market_price

                logger.info(
                    f"[SHADOW] {strategy} added to {action} {size:.4f}@{fill_price:.4f}, "
                    f"avg={existing_pos.entry_price:.4f}, total={existing_pos.size:.4f}"
                )
            else:
                # No existing position - create new
                position = ShadowPosition(
                    id=f"shadow_pos_{strategy}_{self._trade_counter}",
                    strategy=strategy,
                    market_id=market_id,
                    token_id=token_id,
                    side=action,
                    size=size,
                    entry_fee=trade.fee,
                    entry_price=fill_price,
                    entry_time=datetime.utcnow(),
                    current_price=market_price,
                )
                self._positions[strategy][pos_key] = position
                stats.open_positions = len(self._positions[strategy])

                logger.info(
                    f"[SHADOW] {strategy} {action} {size:.4f}@{fill_price:.4f} "
                    f"({reason}), confidence={confidence:.2f}"
                )

        # Recalculate aggregate stats
        self._update_stats(strategy)

        return trade

    def _calculate_fill_price(
        self,
        signal_price: float,
        action: str,
        bid: float | None,
        ask: float | None,
        tick_size: float | None = None,
    ) -> float:
        """Select a quote, apply adverse slippage and round to the venue tick."""
        quote = None
        if self._fill_assumption == ShadowFillAssumption.MIDPOINT:
            if bid is not None and ask is not None:
                quote = (bid + ask) / 2
        elif self._fill_assumption == ShadowFillAssumption.CROSS_SPREAD:
            quote = ask if action == "BUY" else bid
        elif self._fill_assumption == ShadowFillAssumption.PASSIVE:
            quote = bid if action == "BUY" else ask

        price = signal_price if quote is None else quote
        adjustment = self._slippage_bps / 10000
        price *= 1 + adjustment if action == "BUY" else 1 - adjustment
        if tick_size and tick_size > 0:
            tick = Decimal(str(tick_size))
            ticks = (Decimal(str(price)) / tick).to_integral_value(rounding=ROUND_HALF_UP)
            price = float(ticks * tick)
        return min(1.0, max(0.0, price))

    def update_price(self, token_id: str, price: float) -> None:
        """Update current price for a token.

        Updates unrealized PnL for all positions holding this token.

        Args:
            token_id: Token ID
            price: Current price
        """
        self._current_prices[token_id] = price

        # Update all positions for this token
        for strategy, positions in self._positions.items():
            for position in positions.values():
                if position.token_id == token_id and position.status == "open":
                    position.update_price(price)

            # Recalculate stats
            self._update_stats(strategy)

    def _update_stats(self, strategy: str) -> None:
        """Recalculate aggregate stats for a strategy."""
        if strategy not in self._stats:
            return

        stats = self._stats[strategy]

        # Calculate total unrealized PnL (dynamically calculated per position)
        total_unrealized = 0.0
        for p in self._positions.get(strategy, {}).values():
            if p.status == "open" and p.current_price > 0:
                if p.side == "BUY":
                    total_unrealized += (p.current_price - p.entry_price) * p.size
                else:
                    total_unrealized += (p.entry_price - p.current_price) * p.size
        stats.total_unrealized_pnl = total_unrealized
        stats.open_positions = len(
            [p for p in self._positions.get(strategy, {}).values() if p.status == "open"]
        )

        # Calculate win rate
        closed_trades = stats.winning_trades + stats.losing_trades
        if closed_trades > 0:
            stats.win_rate = stats.winning_trades / closed_trades
            stats.avg_trade_pnl = stats.total_realized_pnl / closed_trades

    def get_positions(self, strategy: str | None = None) -> list[dict[str, Any]]:
        """Get open positions.

        Args:
            strategy: Filter by strategy, or None for all

        Returns:
            List of position dictionaries
        """
        positions = []

        strategies = [strategy] if strategy else list(self._positions.keys())

        for strat in strategies:
            for position in self._positions.get(strat, {}).values():
                if position.status == "open":
                    positions.append(position.to_dict())

        return positions

    def get_trades(
        self,
        strategy: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Get trade history.

        Args:
            strategy: Filter by strategy, or None for all
            limit: Maximum trades to return

        Returns:
            List of trade dictionaries
        """
        trades = []

        strategies = [strategy] if strategy else list(self._trades.keys())

        for strat in strategies:
            for trade in self._trades.get(strat, []):
                trades.append(trade.to_dict())

        # Sort by timestamp descending and limit
        trades.sort(key=lambda t: t["timestamp"] or "", reverse=True)
        return trades[:limit]

    def get_stats(self, strategy: str | None = None) -> dict[str, Any]:
        """Get aggregated stats.

        Args:
            strategy: Specific strategy, or None for all

        Returns:
            Stats dictionary
        """
        if strategy:
            if strategy in self._stats:
                return self._stats[strategy].to_dict()
            return {}

        # Return all strategies
        return {
            "strategies": {name: stats.to_dict() for name, stats in self._stats.items()},
            "totals": {
                "total_realized_pnl": sum(s.total_realized_pnl for s in self._stats.values()),
                "total_unrealized_pnl": sum(s.total_unrealized_pnl for s in self._stats.values()),
                "total_trades": sum(s.total_trades for s in self._stats.values()),
                "total_volume": sum(s.total_volume for s in self._stats.values()),
                "open_positions": sum(s.open_positions for s in self._stats.values()),
            },
        }

    def get_summary(self) -> dict[str, Any]:
        """Get a high-level summary of all shadow trading.

        Returns:
            Summary dictionary
        """
        total_realized = sum(s.total_realized_pnl for s in self._stats.values())
        total_unrealized = sum(s.total_unrealized_pnl for s in self._stats.values())
        total_trades = sum(s.total_trades for s in self._stats.values())
        total_winning = sum(s.winning_trades for s in self._stats.values())
        total_losing = sum(s.losing_trades for s in self._stats.values())

        return {
            "total_pnl": round(total_realized + total_unrealized, 4),
            "realized_pnl": round(total_realized, 4),
            "unrealized_pnl": round(total_unrealized, 4),
            "total_trades": total_trades,
            "win_rate": round(total_winning / (total_winning + total_losing), 4)
            if (total_winning + total_losing) > 0
            else 0,
            "strategies_count": len(self._stats),
            "open_positions": sum(s.open_positions for s in self._stats.values()),
        }

    def reset(self, strategy: str | None = None) -> None:
        """Reset tracking data.

        Args:
            strategy: Reset specific strategy, or None for all
        """
        if strategy:
            self._positions.pop(strategy, None)
            self._trades.pop(strategy, None)
            self._stats.pop(strategy, None)
            logger.info(f"Reset shadow tracking for {strategy}")
        else:
            self._positions.clear()
            self._trades.clear()
            self._stats.clear()
            logger.info("Reset all shadow tracking")


# Global tracker instance
_shadow_tracker: ShadowPositionTracker | None = None


def get_shadow_tracker() -> ShadowPositionTracker:
    """Get or create the global shadow position tracker."""
    global _shadow_tracker
    if _shadow_tracker is None:
        _shadow_tracker = ShadowPositionTracker(**get_settings().shadow.model_dump())
    return _shadow_tracker
