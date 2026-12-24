"""Read-only prediction venue backed by ccxt's Kalshi adapter (#142).

Supports market discovery, order books and tickers. Order placement,
cancellation and order queries raise ``NotImplementedError`` pointing to
#103 until executor integration is designed.
"""

import inspect
import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from polybot.venues.base import (
    Balance,
    BaseVenue,
    Market,
    Order,
    OrderResult,
    Position,
    Ticker,
)
from polybot.venues.types import (
    VENUE_CAPABILITIES,
    MarketType,
    VenueCapabilities,
    VenueType,
)

logger = logging.getLogger(__name__)

_ORDER_METHODS_DISABLED = (
    "CcxtPredictionVenue is read-only: order placement, cancellation and order "
    "queries are not implemented until executor integration is designed (#103)"
)
_ACCOUNT_METHODS_DISABLED = (
    "CcxtPredictionVenue is read-only and has no account access; positions and "
    "balances are not implemented (#103)"
)


def _ms_to_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(float(value) / 1000, tz=UTC).replace(tzinfo=None)
    except (TypeError, ValueError, OverflowError):
        return None


def _as_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class CcxtPredictionVenue(BaseVenue):
    """Read-only Kalshi prediction venue using ccxt's async Kalshi client."""

    venue_type = VenueType.KALSHI

    def __init__(self, settings: Any = None, exchange: Any = None) -> None:
        """Initialize the venue.

        Args:
            settings: Application settings
            exchange: Optional ccxt Kalshi client (injected for tests)
        """
        super().__init__(settings)
        self._client: Any = exchange
        self._outcome_ids: dict[str, str] = {}

    def get_capabilities(self) -> VenueCapabilities:
        """Get Kalshi capabilities."""
        return VENUE_CAPABILITIES[VenueType.KALSHI]

    # =========================================================================
    # Lifecycle
    # =========================================================================

    async def connect(self) -> None:
        """Create the async ccxt Kalshi client if one was not injected."""
        if self._connected:
            return
        if self._client is None:
            try:
                from ccxt.prediction import kalshi as kalshi_exchange
            except ImportError as exc:
                raise RuntimeError(
                    "CcxtPredictionVenue requires the optional ccxt extra "
                    "(pip install 'polybot-trader[ccxt]', ccxt >= 4.5.66)"
                ) from exc
            self._client = kalshi_exchange({"enableRateLimit": True})
        self._connected = True
        logger.info("Connected to ccxt prediction venue (Kalshi)")

    async def disconnect(self) -> None:
        """Close the ccxt client and clear cached outcome ids."""
        client = self._client
        self._client = None
        self._connected = False
        self._outcome_ids.clear()
        close = getattr(client, "close", None)
        if close is not None:
            result = close()
            if inspect.isawaitable(result):
                await result
        logger.info("Disconnected from ccxt prediction venue (Kalshi)")

    # =========================================================================
    # Market Data
    # =========================================================================

    async def get_markets(self, market_type: MarketType | None = None) -> list[Market]:
        """Get available Kalshi markets, one Market per YES/NO outcome."""
        if not self._connected or self._client is None:
            raise RuntimeError("Not connected")
        if market_type is not None and market_type != MarketType.PREDICTION:
            return []

        raw_markets = await self._client.fetch_markets()
        markets: list[Market] = []
        for raw_market in raw_markets:
            info = raw_market.get("info") or {}
            expiry = _ms_to_datetime(raw_market.get("expiry"))
            precision = raw_market.get("precision") or {}
            limits = (raw_market.get("limits") or {}).get("amount") or {}
            for outcome in raw_market.get("outcomes") or []:
                label = str(outcome.get("label") or "").upper()
                symbol = str(outcome.get("outcome") or "")
                outcome_id = str(outcome.get("id") or "")
                if label not in {"YES", "NO"} or not symbol or not outcome_id:
                    continue
                self._outcome_ids[symbol] = outcome_id
                markets.append(
                    Market(
                        symbol=symbol,
                        venue=VenueType.KALSHI,
                        market_type=MarketType.PREDICTION,
                        base_asset=label,
                        quote_asset="USD",
                        description=str(info.get("title") or raw_market.get("market") or ""),
                        is_active=bool(raw_market.get("active", False))
                        and bool(outcome.get("active", True)),
                        min_order_size=_as_float(limits.get("min")),
                        tick_size=_as_float(precision.get("price")),
                        expiry=expiry,
                        metadata={
                            "outcome": label,
                            "outcome_id": outcome_id,
                            "outcome_symbol": symbol,
                            "market_id": str(raw_market.get("id") or ""),
                            "market_symbol": str(raw_market.get("market") or ""),
                            "event_id": info.get("eventTicker"),
                            "volume": _as_float(info.get("volume")),
                            "liquidity": _as_float(info.get("liquidity")),
                            "open_interest": _as_float(info.get("openInterest")),
                            "subtitle": info.get(
                                "yes_sub_title" if label == "YES" else "no_sub_title"
                            ),
                        },
                    )
                )
        return markets

    async def get_ticker(self, symbol: str) -> Ticker:
        """Get a ticker for one YES/NO outcome on Kalshi.

        Uses ccxt's ticker for quotes and last price, falling back to the best
        levels of ccxt's order book when the ticker carries no bid or ask.
        """
        if not self._connected or self._client is None:
            raise RuntimeError("Not connected")

        outcome_id = self._outcome_ids.get(symbol, symbol)
        raw_ticker = await self._client.fetch_ticker(outcome_id)
        order_book = await self._client.fetch_order_book(outcome_id)

        bid = _as_float(raw_ticker.get("bid"))
        ask = _as_float(raw_ticker.get("ask"))
        bids = order_book.get("bids") or []
        asks = order_book.get("asks") or []
        if bid is None and bids:
            bid = _as_float(bids[0][0])
        if ask is None and asks:
            ask = _as_float(asks[0][0])
        if bid is None:
            bid = 0.0
        if ask is None:
            ask = 1.0

        timestamp = (
            _ms_to_datetime(raw_ticker.get("timestamp"))
            or _ms_to_datetime(order_book.get("timestamp"))
            or datetime.now(UTC).replace(tzinfo=None)
        )
        return Ticker(
            symbol=symbol,
            venue=VenueType.KALSHI,
            bid=bid,
            ask=ask,
            last=_as_float(raw_ticker.get("last")),
            volume_24h=_as_float(raw_ticker.get("baseVolume")),
            timestamp=timestamp,
        )

    async def subscribe_prices(
        self,
        symbols: list[str],
        callback: Callable[[Ticker], None],
    ) -> None:
        """Streaming price updates are not implemented for this read-only venue."""
        raise NotImplementedError(
            "CcxtPredictionVenue is read-only and does not implement price streaming (#142)"
        )

    # =========================================================================
    # Trading (disabled until executor integration in #103)
    # =========================================================================

    async def place_order(self, order: Order) -> OrderResult:
        """Order placement is disabled for this read-only venue."""
        raise NotImplementedError(_ORDER_METHODS_DISABLED)

    async def cancel_order(self, order_id: str, symbol: str | None = None) -> bool:
        """Order cancellation is disabled for this read-only venue."""
        raise NotImplementedError(_ORDER_METHODS_DISABLED)

    async def get_order(self, order_id: str, symbol: str | None = None) -> dict[str, Any] | None:
        """Order queries are disabled for this read-only venue."""
        raise NotImplementedError(_ORDER_METHODS_DISABLED)

    async def get_open_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        """Order queries are disabled for this read-only venue."""
        raise NotImplementedError(_ORDER_METHODS_DISABLED)

    # =========================================================================
    # Positions & Account (read-only venue)
    # =========================================================================

    async def get_positions(self) -> list[Position]:
        """Positions are not available without account access."""
        raise NotImplementedError(_ACCOUNT_METHODS_DISABLED)

    async def get_balance(self, currency: str | None = None) -> Balance:
        """Balances are not available without account access."""
        raise NotImplementedError(_ACCOUNT_METHODS_DISABLED)
