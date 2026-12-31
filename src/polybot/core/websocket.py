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
from collections.abc import Callable, Coroutine, Iterable, Mapping
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any

from polymarket._internal.streams.clob.market import ClobMarketStreamManager
from polymarket._internal.streams.clob.user import ClobUserStreamManager
from polymarket._internal.streams.handle import AsyncSubscriptionHandle
from polymarket.errors import TransportError
from polymarket.models import ApiKeyCreds
from polymarket.streams import (
    MarketEvent,
    MarketSpec,
    UserEvent,
    UserSpec,
)

from polybot.config import get_settings
from polybot.core.auth import L2Auth

logger = logging.getLogger(__name__)

# How long subscribe_user(..., wait_connected=True) may take to see a frame sent.
CONNECT_TIMEOUT_S = 10.0

# How long a service waits before retrying a WebSocket start that could not connect,
# and the cap on that wait.
START_RETRY_INITIAL_S = 1.0
START_RETRY_MAX_S = 30.0

# How long a superseded market handle may take to finish draining, and how long
# it has to stay quiet before it is considered drained.
DRAIN_QUIET_S = 0.25
DRAIN_MAX_S = 5.0

_RETIRED = object()
_STOP = object()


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

# The SDK names a few fields for what they are; the wire names are what the
# services read. ``None`` means the SDK-only alias is dropped.
_WIRE_NAMES: dict[str, str | None] = {
    # ``market`` (the condition id) is on the payload too; ``condition_id`` is the SDK alias.
    "condition_id": None,
    # Deprecated SDK alias for ``asset_id``.
    "token_id": None,
    "matched_at": "match_time",
    "updated_at": "last_update",
    "expires_at": "expiration",
    # The wire calls the order action ``type``; the SDK names it for what it is.
    "order_event_type": "type",
}

# Prices, sizes and rates are decimal strings on the wire, not Decimal objects.
_DECIMAL_FIELDS = frozenset(
    {
        "price",
        "size",
        "original_size",
        "size_matched",
        "matched_amount",
        "best_bid",
        "best_ask",
        "spread",
        "min_order_size",
        "tick_size",
        "old_tick_size",
        "new_tick_size",
        "last_trade_price",
        "fee_rate_bps",
    }
)

# Timestamps the wire sends as digit strings of epoch milliseconds / seconds.
_EPOCH_MS_FIELDS = frozenset({"timestamp"})
_EPOCH_SECONDS_FIELDS = frozenset({"match_time", "last_update", "created_at", "expiration"})


def _wire_value(name: str, value: object) -> object:
    """Convert one SDK field value back to the type the wire carried."""
    if isinstance(value, Mapping):
        return _wire_frame(value)
    if isinstance(value, list | tuple):
        return [_wire_value(name, item) for item in value]
    if isinstance(value, Decimal) and name in _DECIMAL_FIELDS:
        return str(value)
    if isinstance(value, datetime):
        if name in _EPOCH_MS_FIELDS:
            return str(int(value.timestamp() * 1000))
        if name in _EPOCH_SECONDS_FIELDS:
            return str(int(value.timestamp()))
    return value


def _wire_frame(data: Mapping[str, Any]) -> dict[str, Any]:
    """Map an SDK payload back to wire field names and wire value types."""
    frame: dict[str, Any] = {}
    for name, value in data.items():
        wire_name = _WIRE_NAMES.get(name, name)
        if wire_name is None:
            continue
        frame[wire_name] = _wire_value(wire_name, value)
    return frame


def market_event_to_frame(event: MarketEvent) -> dict[str, Any]:
    """Convert an SDK market event to the CLOB frame dict handlers expect."""
    frame = _wire_frame(event.payload.model_dump())
    frame["event_type"] = event.type
    return frame


def user_event_to_frame(event: UserEvent) -> dict[str, Any]:
    """Convert an SDK user event to the CLOB frame dict handlers expect."""
    frame = _wire_frame(event.payload.model_dump())
    frame["event_type"] = event.type
    if event.type == EventType.TRADE.value:
        # A trade frame carries both: ``event_type`` and the event's own ``type``.
        frame["type"] = "TRADE"
    return frame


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
        self._market_reader: tuple[asyncio.Task[None], asyncio.Event] | None = None
        self._user_handles: list[AsyncSubscriptionHandle[UserEvent]] = []
        self._market_ids: set[str] = set()
        self._user_market_ids: set[str] = set()
        self._user_all_markets = False
        self._user_requested = False
        self._running = False
        self._tasks: set[asyncio.Task[Any]] = set()
        self._subscription_lock = asyncio.Lock()
        self._dropped = {"market": 0, "user": 0}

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
            if self._running:
                await self._apply_market_subscription(wanted)
            # Only a subscription the SDK accepted becomes the recorded set, so a
            # failed one is retried by the next call.
            self._market_ids = wanted

    async def unsubscribe_market(self, asset_ids: list[str]) -> None:
        """Unsubscribe from market channel for assets.

        Args:
            asset_ids: List of token IDs to unsubscribe from
        """
        async with self._subscription_lock:
            remaining = self._market_ids - set(asset_ids)
            if remaining == self._market_ids:
                return
            if self._running:
                await self._apply_market_subscription(remaining)
            self._market_ids = remaining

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
            added = set(market_ids) - self._user_market_ids
            if not self._running:
                self._user_market_ids |= added
                return
            if added and not self._user_all_markets:
                # Only the added markets go on a new handle: the handles already
                # open keep theirs, so no two of them match the same event.
                subscribe = self._apply_user_subscription(added)
                if wait_connected:
                    await self._wait_for_frame(subscribe)
                else:
                    await subscribe
                self._user_market_ids |= added
                return
            # An all-markets handle matches every event already, so new ids are only
            # recorded: a second handle for them would dispatch each fill twice.
            self._user_market_ids |= added
            if wait_connected and not self._user_stream_is_open():
                # Nothing new to subscribe, but the caller needs a live connection.
                # A throwaway handle makes the SDK open one; closing it changes
                # nothing, because the markets it names are already subscribed.
                await self._wait_for_frame(self._reopen_user_stream())

    async def start(self) -> None:
        """Start WebSocket connections.

        Raises:
            TransportError: the subscription could not open its connection. The
                manager is left stopped, so calling ``start()`` again retries.
        """
        if self._running:
            return

        async with self._subscription_lock:
            self._running = True
            try:
                if self._market_ids:
                    await self._apply_market_subscription(self._market_ids)
                if self._user_requested:
                    await self._apply_user_subscription()
            except Exception:
                # Any failure here, not only a refused connection, leaves the manager
                # stopped: with ``_running`` set, a retry would return without doing
                # anything and the channels would stay down for good.
                logger.warning("WebSocket subscription failed to connect; not started")
                self._running = False
                await self._teardown()
                raise

        logger.info("WebSocket manager started")

    async def stop(self) -> None:
        """Stop WebSocket connections."""
        async with self._subscription_lock:
            self._running = False
            await self._teardown()
            logger.info("WebSocket manager stopped")

    async def _teardown(self) -> None:
        """Close every reader, stream and handle. Caller holds the subscription lock."""
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()

        self._warn_on_drops("market")
        self._warn_on_drops("user")

        # The streams go first: each one owns its socket, and closing a stream ends
        # the handles registered on it, so a handle close below has no delta left to
        # send and cannot resurrect the connection.
        for stream in (self._market_stream, self._user_stream):
            if stream is not None:
                await stream.close()
        self._market_stream = None
        self._user_stream = None

        handles: list[AsyncSubscriptionHandle[Any] | None] = [
            self._market_handle,
            *self._user_handles,
        ]
        self._market_handle = None
        self._market_reader = None
        self._user_handles = []
        self._user_all_markets = False
        for handle in handles:
            if handle is not None:
                await handle.close()

    async def _apply_market_subscription(self, asset_ids: set[str]) -> None:
        """Point the SDK market stream at the current token set.

        The SDK holds the subscription state and rebuilds the initial frame on
        reconnect. Replacing the handle (new set first, old handle after) makes the
        SDK send exactly the difference: a subscribe delta for added tokens and an
        unsubscribe delta for removed ones, without dropping the socket.
        """
        old = self._market_handle
        old_reader = self._market_reader
        new: AsyncSubscriptionHandle[MarketEvent] | None = None
        if asset_ids:
            spec = MarketSpec(asset_ids=tuple(sorted(asset_ids)))
            new = await self._market_manager().subscribe(token_ids=spec.asset_ids)

        self._market_handle = new
        if new is not None:
            retired = asyncio.Event()
            self._market_reader = (self._start_reader(self._read_market(new, retired)), retired)
        else:
            self._market_reader = None
        if old is not None and old_reader is not None:
            # Hand the old handle to its reader to drain and close; closing it here
            # would discard the events it has already been sent.
            old_reader[1].set()

    async def _apply_user_subscription(self, market_ids: Iterable[str] | None = None) -> None:
        """Add an SDK user-stream handle for the given markets."""
        ids = self._user_market_ids if market_ids is None else set(market_ids)
        spec = UserSpec(markets=tuple(sorted(ids)) or None)
        handle = await self._user_manager().subscribe(markets=spec.markets)
        if spec.markets is None:
            # A handle with no market filter matches every user event, so no other
            # handle may be opened while it is registered.
            self._user_all_markets = True
        self._user_handles.append(handle)
        self._start_reader(self._read_user(handle))

    async def _reopen_user_stream(self) -> None:
        """Make the SDK open the user connection without changing the subscription."""
        markets = None if self._user_all_markets else tuple(sorted(self._user_market_ids)) or None
        handle = await self._user_manager().subscribe(markets=markets)
        await handle.close()

    async def _wait_for_frame(self, subscribe: Coroutine[Any, Any, None]) -> None:
        """Bound a subscribe that a caller is waiting on before it places an order."""
        try:
            await asyncio.wait_for(subscribe, timeout=CONNECT_TIMEOUT_S)
        except TimeoutError:
            raise TimeoutError("Timed out waiting for the user subscription frame") from None

    def _user_stream_is_open(self) -> bool:
        return self._user_stream is not None and self._user_stream.is_open

    async def _read_market(
        self, handle: AsyncSubscriptionHandle[MarketEvent], retired: asyncio.Event
    ) -> None:
        """Dispatch market events until the handle is closed.

        A handle a newer subscription replaced is drained before it is closed: the
        SDK keeps delivering to it until then, and closing it discards what is still
        queued, so an event sent before the replacement would be lost. A duplicate
        quote is harmless, a missing one leaves a stale price.
        """
        loop = asyncio.get_running_loop()
        deadline: float | None = None
        while True:
            if deadline is None and retired.is_set():
                deadline = loop.time() + DRAIN_MAX_S
            if deadline is None:
                event = await self._next_or_retired(handle, retired)
                if event is _RETIRED:
                    continue
            else:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    break
                try:
                    event = await asyncio.wait_for(anext(handle), min(DRAIN_QUIET_S, remaining))
                except (TimeoutError, StopAsyncIteration):
                    break
            if event is _STOP:
                break
            self._warn_on_drops("market")
            self._dispatch(market_event_to_frame(event))

        await handle.close()

    async def _next_or_retired(
        self, handle: AsyncSubscriptionHandle[MarketEvent], retired: asyncio.Event
    ) -> object:
        """Wait for the next event, or for the handle to be superseded."""
        next_event = asyncio.ensure_future(anext(handle))
        stop = asyncio.ensure_future(retired.wait())
        try:
            await asyncio.wait({next_event, stop}, return_when=asyncio.FIRST_COMPLETED)
            if next_event.done():
                try:
                    return next_event.result()
                except StopAsyncIteration:
                    return _STOP
            return _RETIRED
        finally:
            stop.cancel()
            if not next_event.done():
                next_event.cancel()

    async def _read_user(self, handle: AsyncSubscriptionHandle[UserEvent]) -> None:
        """Dispatch user events until the handle is closed."""
        try:
            while True:
                event = await anext(handle)
                self._warn_on_drops("user")
                self._dispatch(user_event_to_frame(event))
        except StopAsyncIteration:
            pass
        await handle.close()

    def _start_reader(self, reader: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        task = asyncio.create_task(reader)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _warn_on_drops(self, channel: str) -> None:
        """Report frames the SDK could not parse, which it only logs at debug level."""
        stream = self._market_stream if channel == "market" else self._user_stream
        if stream is None:
            return
        dropped = stream.dropped_events
        if dropped > self._dropped[channel]:
            logger.warning(
                "%s channel dropped %d frame(s) it could not parse",
                channel,
                dropped - self._dropped[channel],
            )
            self._dropped[channel] = dropped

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


async def start_with_retry(
    manager: WebSocketManager,
    *,
    log: logging.Logger | None = None,
    initial_delay_s: float = START_RETRY_INITIAL_S,
    max_delay_s: float = START_RETRY_MAX_S,
) -> None:
    """Start the manager, retrying a connection failure with exponential backoff.

    ``start()`` opens the connection before it returns, so an unreachable venue raises
    out of it instead of leaving a retry to the SDK. A service starts it from a task of
    its own and gets the retries here, so an outage delays the channels instead of
    stopping the service. Any other failure is logged once and ends the retries: bad
    credentials or input do not fix themselves.
    """
    log = log or logger
    delay = initial_delay_s
    while True:
        try:
            await manager.start()
        except TransportError as exc:
            log.warning("WebSocket connection failed (%s); retrying in %.1fs", exc, delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, max_delay_s)
        except Exception:
            log.exception("WebSocket could not be started; not retrying")
            return
        else:
            return
