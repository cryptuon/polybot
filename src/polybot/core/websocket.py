"""WebSocket manager for Polymarket real-time data.

Handles connections to market and user channels for real-time
price updates, order status, and trade confirmations.

The transport, the subscription state and the reconnect loop belong to
``polymarket-client``'s stream objects; this module keeps PolyBot's own
surface (``on_event``, ``subscribe_market``, ``unsubscribe_market``,
``subscribe_user``, ``start``, ``stop``) and turns the SDK's typed events back
into the CLOB frame dictionaries the scanner and the executor read.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from enum import Enum
from typing import Any

from polymarket._internal.streams.clob.market import ClobMarketStreamManager
from polymarket._internal.streams.clob.user import ClobUserStreamManager
from polymarket._internal.streams.handle import AsyncSubscriptionHandle
from polymarket.models import ApiKeyCreds
from polymarket.streams import (
    MarketEvent,
    MarketSpec,
    UserEvent,
    UserOrderEvent,
    UserSpec,
)

from polybot.config import get_settings
from polybot.core.auth import L2Auth

logger = logging.getLogger(__name__)

# How long subscribe_user(..., wait_connected=True) may take to see a frame sent.
CONNECT_TIMEOUT_S = 10.0


class ChannelType(str, Enum):
    """WebSocket channel types."""

    MARKET = "market"
    USER = "user"


class EventType(str, Enum):
    """WebSocket event types."""

    # Market channel events
    BOOK = "book"
    PRICE_CHANGE = "price_change"
    TICK_SIZE_CHANGE = "tick_size_change"
    LAST_TRADE_PRICE = "last_trade_price"

    # User channel events
    TRADE = "trade"
    ORDER = "order"


MessageHandler = Callable[[dict[str, Any]], None]


def market_event_to_frame(event: MarketEvent) -> dict[str, Any]:
    """Convert an SDK market event to the CLOB frame dict handlers expect."""
    data: dict[str, Any] = event.payload.model_dump()
    data["event_type"] = event.type
    return data


def user_event_to_frame(event: UserEvent) -> dict[str, Any]:
    """Convert an SDK user event to the CLOB frame dict handlers expect."""
    data: dict[str, Any] = event.payload.model_dump()
    data["event_type"] = event.type
    if isinstance(event, UserOrderEvent):
        # The wire calls this field ``type``; the SDK names it for what it is.
        data["type"] = data.pop("order_event_type")
    return data


class WebSocketManager:
    """Manager for Polymarket WebSocket connections.

    Handles:
    - Market channel for price/orderbook updates
    - User channel for order/trade updates
    - Subscription bookkeeping on top of the SDK's stream objects
    """

    def __init__(self, l2_auth: L2Auth | None = None) -> None:
        """Initialize the WebSocket manager.

        Args:
            l2_auth: L2 authentication for user channel (optional)
        """
        settings = get_settings()
        self._ws_url = settings.ws_base_url
        self._l2_auth = l2_auth

        self._handlers: dict[EventType, list[MessageHandler]] = {
            event_type: [] for event_type in EventType
        }
        self._market_stream: ClobMarketStreamManager | None = None
        self._user_stream: ClobUserStreamManager | None = None
        self._market_handle: AsyncSubscriptionHandle[MarketEvent] | None = None
        self._user_handle: AsyncSubscriptionHandle[UserEvent] | None = None
        self._market_ids: set[str] = set()
        self._user_market_ids: set[str] = set()
        self._user_requested = False
        self._market_generation = 0
        self._running = False
        self._tasks: list[asyncio.Task[Any]] = []
        self._subscription_lock = asyncio.Lock()

    def on_event(self, event_type: EventType, handler: MessageHandler) -> None:
        """Register a handler for an event type.

        Args:
            event_type: Type of event to handle
            handler: Callback function
        """
        self._handlers[event_type].append(handler)

    def off_event(self, event_type: EventType, handler: MessageHandler) -> None:
        """Unregister a handler for an event type.

        Args:
            event_type: Type of event
            handler: Callback function to remove
        """
        if handler in self._handlers[event_type]:
            self._handlers[event_type].remove(handler)

    async def subscribe_market(self, asset_ids: list[str]) -> None:
        """Subscribe to market channel for asset updates.

        Args:
            asset_ids: List of token IDs to subscribe to
        """
        async with self._subscription_lock:
            wanted = self._market_ids | set(asset_ids)
            if wanted == self._market_ids:
                return
            self._market_ids = wanted
            if self._running:
                await self._apply_market_subscription()

    async def unsubscribe_market(self, asset_ids: list[str]) -> None:
        """Unsubscribe from market channel for assets.

        Args:
            asset_ids: List of token IDs to unsubscribe from
        """
        async with self._subscription_lock:
            remaining = self._market_ids - set(asset_ids)
            if remaining == self._market_ids:
                return
            self._market_ids = remaining
            if self._running:
                await self._apply_market_subscription()

    async def subscribe_user(self, market_ids: list[str], *, wait_connected: bool = False) -> None:
        """Subscribe to user channel for order/trade updates.

        Args:
            market_ids: List of market condition IDs
            wait_connected: Require the subscription frame to be sent before returning.
        """
        if not self._l2_auth:
            raise ValueError("L2 auth required for user channel")
        if wait_connected and not self._running:
            raise RuntimeError("User stream is not running")

        async with self._subscription_lock:
            self._user_requested = True
            wanted = self._user_market_ids | set(market_ids)
            changed = wanted != self._user_market_ids
            if not self._running:
                self._user_market_ids = wanted
                return
            if changed or wait_connected:
                if wait_connected:
                    # Bounded: the caller is about to place an order.
                    try:
                        await asyncio.wait_for(
                            self._apply_user_subscription(wanted), timeout=CONNECT_TIMEOUT_S
                        )
                    except TimeoutError:
                        raise TimeoutError(
                            "Timed out waiting for the user subscription frame"
                        ) from None
                else:
                    await self._apply_user_subscription(wanted)
            # Only a subscription the SDK accepted becomes the recorded set, so a
            # failed one is retried by the next call.
            self._user_market_ids = wanted

    async def start(self) -> None:
        """Start WebSocket connections."""
        if self._running:
            return
        self._running = True

        async with self._subscription_lock:
            if self._market_ids:
                await self._apply_market_subscription()
            if self._user_requested:
                await self._apply_user_subscription()

        logger.info("WebSocket manager started")

    async def stop(self) -> None:
        """Stop WebSocket connections."""
        self._running = False

        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

        for handle in (self._market_handle, self._user_handle):
            if handle is not None:
                await handle.close()
        self._market_handle = None
        self._user_handle = None

        # The SDK stream objects are single-use: closing one leaves it closed, so a
        # later start() builds fresh ones.
        for stream in (self._market_stream, self._user_stream):
            if stream is not None:
                await stream.close()
        self._market_stream = None
        self._user_stream = None

        logger.info("WebSocket manager stopped")

    async def _apply_market_subscription(self) -> None:
        """Point the SDK market stream at the current token set.

        The SDK holds the subscription state and rebuilds the initial frame on
        reconnect. Replacing the handle (new set first, old handle after) makes the
        SDK send exactly the difference: a subscribe delta for added tokens and an
        unsubscribe delta for removed ones, without dropping the socket.
        """
        old = self._market_handle
        new: AsyncSubscriptionHandle[MarketEvent] | None = None
        if self._market_ids:
            spec = MarketSpec(asset_ids=tuple(sorted(self._market_ids)))
            new = await self._market_manager().subscribe(token_ids=spec.asset_ids)

        self._market_handle = new
        self._market_generation += 1
        if new is not None:
            self._tasks.append(asyncio.create_task(self._read_market(new, self._market_generation)))
        if old is not None:
            await old.close()

    async def _apply_user_subscription(self, market_ids: set[str] | None = None) -> None:
        """Point the SDK user stream at the given market set."""
        ids = self._user_market_ids if market_ids is None else market_ids
        spec = UserSpec(markets=tuple(sorted(ids)) or None)
        old = self._user_handle
        new = await self._user_manager().subscribe(markets=spec.markets)
        self._user_handle = new
        self._tasks.append(asyncio.create_task(self._read_user(new)))
        if old is not None:
            await old.close()

    async def _read_market(
        self, handle: AsyncSubscriptionHandle[MarketEvent], generation: int
    ) -> None:
        """Dispatch market events until the handle is superseded or closed."""
        async for event in handle:
            if generation != self._market_generation:
                return
            self._dispatch(market_event_to_frame(event))

    async def _read_user(self, handle: AsyncSubscriptionHandle[UserEvent]) -> None:
        """Dispatch user events until the handle is closed."""
        async for event in handle:
            self._dispatch(user_event_to_frame(event))

    def _market_manager(self) -> ClobMarketStreamManager:
        if self._market_stream is None:
            self._market_stream = ClobMarketStreamManager(
                url=f"{self._ws_url}/{ChannelType.MARKET.value}",
                logger=logger,
            )
        return self._market_stream

    def _user_manager(self) -> ClobUserStreamManager:
        if self._user_stream is None:
            self._user_stream = ClobUserStreamManager(
                url=f"{self._ws_url}/{ChannelType.USER.value}",
                resolve_credentials=self._resolve_credentials,
                logger=logger,
            )
        return self._user_stream

    async def _resolve_credentials(self) -> ApiKeyCreds:
        """Credentials for the user channel, read fresh for every connection."""
        if not self._l2_auth:
            raise ValueError("L2 auth required for user channel")
        return self._l2_auth.api_key_creds()

    def _dispatch(self, payload: object) -> None:
        """Call the handlers for one decoded frame, or for each frame in a batch."""
        events = payload if isinstance(payload, list) else [payload]
        for data in events:
            if not isinstance(data, dict):
                continue
            try:
                event_type = EventType(data.get("event_type", ""))
            except ValueError:
                logger.debug(f"Unknown event type: {data.get('event_type')}")
                continue

            for handler in self._handlers[event_type]:
                try:
                    handler(data)
                except Exception as e:
                    logger.error(f"Handler error: {e}")

    async def _handle_message(self, message: str) -> None:
        """Dispatch a raw CLOB frame through the same handlers as SDK events.

        The SDK parses frames now, so this is the replay path for recorded frames.

        Args:
            message: Raw message string
        """
        if message == "PONG":
            return
        try:
            payload = json.loads(message)
        except json.JSONDecodeError:
            logger.debug("Ignoring non-JSON WebSocket frame")
            return

        self._dispatch(payload)

    async def __aenter__(self) -> WebSocketManager:
        await self.start()
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.stop()
