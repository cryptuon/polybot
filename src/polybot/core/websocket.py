"""WebSocket manager for Polymarket real-time data.

Handles connections to market and user channels for real-time
price updates, order status, and trade confirmations.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any

import websockets

from polybot.config import get_settings
from polybot.core.auth import L2Auth

if TYPE_CHECKING:
    from websockets import ClientConnection

logger = logging.getLogger(__name__)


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


@dataclass
class Subscription:
    """Subscription to a WebSocket channel."""

    channel: ChannelType
    asset_ids: set[str] = field(default_factory=set)
    callback: Callable[[dict[str, Any]], None] | None = None


MessageHandler = Callable[[dict[str, Any]], None]


class WebSocketManager:
    """Manager for Polymarket WebSocket connections.

    Handles:
    - Market channel for price/orderbook updates
    - User channel for order/trade updates
    - Automatic reconnection
    - Subscription management
    """

    def __init__(self, l2_auth: L2Auth | None = None) -> None:
        """Initialize the WebSocket manager.

        Args:
            l2_auth: L2 authentication for user channel (optional)
        """
        settings = get_settings()
        self._ws_url = settings.ws_base_url
        self._l2_auth = l2_auth

        self._connections: dict[ChannelType, ClientConnection] = {}
        self._subscriptions: dict[ChannelType, Subscription] = {}
        self._handlers: dict[EventType, list[MessageHandler]] = {
            event_type: [] for event_type in EventType
        }
        self._running = False
        self._tasks: list[asyncio.Task[Any]] = []
        self._subscription_lock = asyncio.Lock()
        self._user_ready = asyncio.Event()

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
        if ChannelType.MARKET not in self._subscriptions:
            self._subscriptions[ChannelType.MARKET] = Subscription(channel=ChannelType.MARKET)

        sub = self._subscriptions[ChannelType.MARKET]
        new_ids = set(asset_ids) - sub.asset_ids
        sub.asset_ids.update(asset_ids)

        # If connected, send subscription message
        conn = self._connections.get(ChannelType.MARKET)
        if conn and new_ids:
            await conn.send(
                json.dumps(
                    {
                        "assets_ids": list(new_ids),
                        "operation": "subscribe",
                    }
                )
            )

    async def unsubscribe_market(self, asset_ids: list[str]) -> None:
        """Unsubscribe from market channel for assets.

        Args:
            asset_ids: List of token IDs to unsubscribe from
        """
        sub = self._subscriptions.get(ChannelType.MARKET)
        if not sub:
            return

        sub.asset_ids -= set(asset_ids)

        conn = self._connections.get(ChannelType.MARKET)
        if conn:
            await conn.send(
                json.dumps(
                    {
                        "assets_ids": asset_ids,
                        "operation": "unsubscribe",
                    }
                )
            )

    async def subscribe_user(self, market_ids: list[str], *, wait_connected: bool = False) -> None:
        """Subscribe to user channel for order/trade updates.

        Args:
            market_ids: List of market condition IDs
            wait_connected: Require the subscription frame to be sent before returning.
        """
        if not self._l2_auth:
            raise ValueError("L2 auth required for user channel")

        async with self._subscription_lock:
            new_channel = ChannelType.USER not in self._subscriptions
            sub = self._subscriptions.setdefault(
                ChannelType.USER, Subscription(channel=ChannelType.USER)
            )
            new_ids = set(market_ids) - sub.asset_ids
            conn = self._connections.get(ChannelType.USER)
            if conn and new_ids:
                await conn.send(json.dumps({"markets": sorted(new_ids), "operation": "subscribe"}))
            sub.asset_ids.update(market_ids)
            if self._running and new_channel:
                self._tasks.append(asyncio.create_task(self._listen(ChannelType.USER)))

        # Never wait under the lock needed by _connect to send the initial frame.
        if wait_connected:
            if not self._running:
                raise RuntimeError("User stream is not running")
            await asyncio.wait_for(self._user_ready.wait(), timeout=10)
            if ChannelType.USER not in self._connections:
                raise ConnectionError("User stream disconnected during subscription")

    async def _connect(self, channel: ChannelType) -> ClientConnection:
        """Establish WebSocket connection.

        Args:
            channel: Channel type to connect to

        Returns:
            WebSocket connection
        """
        url = f"{self._ws_url}/{channel.value}"

        conn = await websockets.connect(url)
        try:
            async with self._subscription_lock:
                # Build from the latest subscriptions after connecting, so additions made
                # during the handshake are included in the initial frame.
                conn_msg: dict[str, Any] = {"type": channel.value}
                sub = self._subscriptions.get(channel)
                if sub:
                    if channel == ChannelType.MARKET:
                        conn_msg["assets_ids"] = sorted(sub.asset_ids)
                    elif channel == ChannelType.USER:
                        if sub.asset_ids:
                            conn_msg["markets"] = sorted(sub.asset_ids)
                        if self._l2_auth:
                            conn_msg["auth"] = self._l2_auth.ws_auth_payload()
                await conn.send(json.dumps(conn_msg))
                self._connections[channel] = conn
                if channel == ChannelType.USER:
                    self._user_ready.set()
        except BaseException:
            await conn.close()
            raise
        logger.info(f"Connected to {channel.value} channel")

        return conn

    async def _handle_message(self, message: str) -> None:
        """Handle incoming WebSocket message.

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

        events = payload if isinstance(payload, list) else [payload]
        for data in events:
            if not isinstance(data, dict):
                continue
            event_type_str = data.get("event_type", "")

            # Map to EventType
            try:
                event_type = EventType(event_type_str)
            except ValueError:
                logger.debug(f"Unknown event type: {event_type_str}")
                continue

            # Call handlers
            for handler in self._handlers[event_type]:
                try:
                    handler(data)
                except Exception as e:
                    logger.error(f"Handler error: {e}")

    async def _listen(self, channel: ChannelType) -> None:
        """Listen for messages on a channel.

        Args:
            channel: Channel to listen on
        """
        while self._running:
            heartbeat = None
            conn = None
            retry_delay = 1
            try:
                conn = self._connections.get(channel)
                if not conn:
                    conn = await self._connect(channel)

                if channel == ChannelType.USER:
                    heartbeat = asyncio.create_task(self._heartbeat(conn))

                async for message in conn:
                    if isinstance(message, bytes):
                        message = message.decode("utf-8")
                    await self._handle_message(message)

            except websockets.ConnectionClosed:
                logger.warning(f"{channel.value} connection closed, reconnecting...")

            except Exception as e:
                logger.error(f"{channel.value} error: {e}")
                retry_delay = 5
            finally:
                self._connections.pop(channel, None)
                if channel == ChannelType.USER:
                    self._user_ready.clear()
                if heartbeat:
                    heartbeat.cancel()
                    await asyncio.gather(heartbeat, return_exceptions=True)
                if conn:
                    await conn.close()
            if self._running:
                await asyncio.sleep(retry_delay)

    async def _heartbeat(self, conn: ClientConnection) -> None:
        """Send the user stream's application-level heartbeat."""
        try:
            while self._running:
                await asyncio.sleep(10)
                await conn.send("PING")
        except Exception:
            await conn.close()
            raise

    async def start(self) -> None:
        """Start WebSocket connections."""
        if self._running:
            return
        self._running = True

        for channel in self._subscriptions:
            task = asyncio.create_task(self._listen(channel))
            self._tasks.append(task)

        logger.info("WebSocket manager started")

    async def stop(self) -> None:
        """Stop WebSocket connections."""
        self._running = False
        self._user_ready.clear()

        # Cancel tasks
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

        # Close connections
        for conn in self._connections.values():
            await conn.close()

        self._connections.clear()
        self._tasks.clear()

        logger.info("WebSocket manager stopped")

    async def __aenter__(self) -> WebSocketManager:
        await self.start()
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.stop()
