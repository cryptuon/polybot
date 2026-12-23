"""Abstract state store interface.

This module defines the interface for internal state storage,
allowing different backends (SQLite, PostgreSQL, etc.) to be
used interchangeably.
"""

from abc import ABC, abstractmethod
from typing import Any

from polybot.models.market import Market
from polybot.models.order import Order
from polybot.models.position import Position
from polybot.models.trade import Trade


class StateStore(ABC):
    """Abstract base class for internal state storage.

    Implementations can use SQLite, PostgreSQL, or other databases.
    """

    @abstractmethod
    async def connect(self) -> None:
        """Connect to the database."""
        pass

    @abstractmethod
    async def get_trade(self, trade_id: str) -> Trade | None:
        """Look up an execution by its stable identity."""
        pass

    @abstractmethod
    async def save_trade_and_position(self, trade: Trade, position: Position) -> int | None:
        """Atomically apply a new execution, returning None if already stored."""
        pass

    @abstractmethod
    async def close(self) -> None:
        """Close the database connection."""
        pass

    # =========================================================================
    # Markets
    # =========================================================================

    @abstractmethod
    async def save_market(self, market: Market) -> None:
        """Save or update a market.

        Args:
            market: Market to save
        """
        pass

    @abstractmethod
    async def get_market(self, market_id: str) -> Market | None:
        """Get a market by ID.

        Args:
            market_id: Market ID

        Returns:
            Market or None if not found
        """
        pass

    @abstractmethod
    async def get_active_markets(self, limit: int = 100) -> list[Market]:
        """Get active markets.

        Args:
            limit: Maximum markets to return

        Returns:
            List of active markets
        """
        pass

    @abstractmethod
    async def search_active_markets(
        self,
        search: str | None = None,
        tag: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[list[Market], int]:
        """Get a page of active markets matching the filters.

        Args:
            search: Case-insensitive text to find in the question
            tag: Exact tag to match
            limit: Maximum markets to return
            offset: Number of matching markets to skip

        Returns:
            Markets on the page and the total number of matches
        """
        pass

    # =========================================================================
    # Orders
    # =========================================================================

    @abstractmethod
    async def save_order(self, order: Order) -> None:
        """Save or update an order.

        Args:
            order: Order to save
        """
        pass

    @abstractmethod
    async def get_order(self, order_id: str) -> Order | None:
        """Get an order by ID.

        Args:
            order_id: Order ID

        Returns:
            Order or None if not found
        """
        pass

    @abstractmethod
    async def get_open_orders(self, strategy: str | None = None) -> list[Order]:
        """Get open orders.

        Args:
            strategy: Filter by strategy

        Returns:
            List of open orders
        """
        pass

    @abstractmethod
    async def get_orders(
        self,
        strategy: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[Order]:
        """Get orders with optional filters.

        Args:
            strategy: Filter by strategy
            status: Filter by status
            limit: Maximum orders to return

        Returns:
            List of orders
        """
        pass

    # =========================================================================
    # Positions
    # =========================================================================

    @abstractmethod
    async def save_position(self, position: Position) -> int:
        """Save or update a position.

        Args:
            position: Position to save

        Returns:
            Position ID
        """
        pass

    @abstractmethod
    async def get_position(self, position_id: int) -> Position | None:
        """Get a position by ID.

        Args:
            position_id: Position ID

        Returns:
            Position or None if not found
        """
        pass

    @abstractmethod
    async def get_open_positions(self, strategy: str | None = None) -> list[Position]:
        """Get open positions.

        Args:
            strategy: Filter by strategy

        Returns:
            List of open positions
        """
        pass

    @abstractmethod
    async def get_positions(
        self,
        strategy: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[Position]:
        """Get positions with optional filters.

        Args:
            strategy: Filter by strategy
            status: Filter by status
            limit: Maximum positions to return

        Returns:
            List of positions
        """
        pass

    @abstractmethod
    async def close_position(self, position_id: int, exit_price: float) -> Position | None:
        """Close a position.

        Args:
            position_id: Position ID
            exit_price: Exit price

        Returns:
            Updated position or None if not found
        """
        pass

    # =========================================================================
    # Trades
    # =========================================================================

    @abstractmethod
    async def save_trade(self, trade: Trade) -> None:
        """Save a trade record.

        Args:
            trade: Trade to save
        """
        pass

    @abstractmethod
    async def get_trades(
        self,
        strategy: str | None = None,
        market_id: str | None = None,
        limit: int = 100,
    ) -> list[Trade]:
        """Get trades with optional filters.

        Args:
            strategy: Filter by strategy
            market_id: Filter by market
            limit: Maximum trades to return

        Returns:
            List of trades
        """
        pass

    # =========================================================================
    # Strategy Config
    # =========================================================================

    @abstractmethod
    async def get_strategy_config(self, name: str) -> dict[str, Any] | None:
        """Get strategy configuration.

        Args:
            name: Strategy name

        Returns:
            Config dict or None if not found
        """
        pass

    @abstractmethod
    async def save_strategy_config(
        self, name: str, enabled: bool, config: dict[str, Any], shadow: bool = True
    ) -> None:
        """Save strategy configuration.

        Args:
            name: Strategy name
            enabled: Whether strategy is enabled
            config: Strategy config dict
            shadow: Whether to run in shadow mode (paper trading)
        """
        pass
