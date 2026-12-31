"""Subscriptions routed through the SDK's stream managers, over a fake socket.

Only ``AsyncWebSocketConnection`` is replaced, so the SDK's own registry,
diffing, handle overlap and ``close()`` behaviour all run in these tests.
"""

import asyncio
import logging
from typing import Any

import pytest
from polymarket._internal.streams.clob import market as market_stream
from polymarket._internal.streams.clob import user as user_stream
from polymarket._internal.ws.connection import ConnectResult
from polymarket.errors import TransportError

from polybot.core.auth import ApiCredentials, L2Auth
from polybot.core.websocket import EventType, WebSocketManager, start_with_retry

# Recorded wire frames, in the shape the CLOB sends them.
BOOK_FRAME: dict[str, Any] = {
    "event_type": "book",
    "asset_id": "tok-a",
    "market": "m1",
    "bids": [{"price": "0.45", "size": "10"}],
    "asks": [{"price": "0.47", "size": "5"}],
    "timestamp": "1782753357257",
    "hash": "",
}

PRICE_CHANGE_FRAME: dict[str, Any] = {
    "event_type": "price_change",
    "market": "m1",
    "timestamp": "1782753357257",
    "price_changes": [
        {
            "asset_id": "tok-a",
            "price": "0.46",
            "size": "3",
            "side": "BUY",
            "best_bid": "0.46",
            "best_ask": "0.47",
            "hash": "",
        }
    ],
}

ORDER_FRAME: dict[str, Any] = {
    "event_type": "order",
    "type": "UPDATE",
    "id": "order-1",
    "market": "m1",
    "asset_id": "t1",
    "side": "BUY",
    "original_size": "10",
    "size_matched": "4",
    "price": "0.5",
    "owner": "owner-1",
    "order_type": "GTC",
    "status": "LIVE",
    "created_at": "1782753000",
    "expiration": "1782756000",
    "timestamp": "1782753357257",
}

TRADE_FRAME: dict[str, Any] = {
    "event_type": "trade",
    "type": "TRADE",
    "id": "venue-trade",
    "taker_order_id": "order-1",
    "market": "m1",
    "asset_id": "t1",
    "side": "BUY",
    "size": "10",
    "fee_rate_bps": "0",
    "price": "0.52",
    "status": "CONFIRMED",
    "match_time": "1782753357",
    "last_update": "1782753357",
    "outcome": "Yes",
    "owner": "owner-1",
    "trade_owner": "owner-1",
    "maker_address": "0xmaker",
    "transaction_hash": "0xhash",
    "bucket_index": 0,
    "maker_orders": [
        {
            "order_id": "maker-1",
            "owner": "owner-2",
            "maker_address": "0xmaker2",
            "matched_amount": "10",
            "price": "0.52",
            "fee_rate_bps": "0",
            "asset_id": "t1",
            "outcome": "Yes",
            "outcome_index": 0,
            "side": "SELL",
        }
    ],
    "trader_side": "TAKER",
    "timestamp": "1782753357257",
}


class FakeConnection:
    """The SDK's socket, replaced at the lowest layer."""

    fail_connect = False

    def __init__(self, *, heartbeat: Any = None, logger: Any = None) -> None:
        self.sent: list[dict[str, Any]] = []
        self.open = False
        self.closed = False
        self.on_message: Any = None

    @property
    def is_open(self) -> bool:
        return self.open

    async def connect(
        self,
        *,
        url: str,
        on_message: Any,
        on_connection_lost: Any,
        on_error: Any,
        headers: Any = None,
    ) -> ConnectResult:
        if self.fail_connect:
            raise TransportError(f"cannot reach {url}")
        self.on_message = on_message
        if self.open:
            return ConnectResult(reused=True)
        self.open = True
        return ConnectResult(reused=False)

    async def send(self, payload: Any) -> bool:
        self.sent.append(payload)
        return True

    async def close(self) -> None:
        self.open = False
        self.closed = True

    def feed(self, frame: Any) -> None:
        """Deliver one decoded frame to the manager, as the socket reader would."""
        self.on_message(frame)


@pytest.fixture
def connections(monkeypatch: pytest.MonkeyPatch) -> list[FakeConnection]:
    made: list[FakeConnection] = []

    def factory(*, heartbeat: Any = None, logger: Any = None) -> FakeConnection:
        connection = FakeConnection(heartbeat=heartbeat, logger=logger)
        made.append(connection)
        return connection

    monkeypatch.setattr(market_stream, "AsyncWebSocketConnection", factory)
    monkeypatch.setattr(user_stream, "AsyncWebSocketConnection", factory)
    monkeypatch.setattr(FakeConnection, "fail_connect", False)
    return made


def manager() -> WebSocketManager:
    return WebSocketManager(L2Auth(ApiCredentials("key", "c2VjcmV0", "pass"), "address"))


async def test_market_subscriptions_go_through_the_sdk(connections: list[FakeConnection]) -> None:
    ws = manager()
    await ws.subscribe_market(["tok-a", "tok-b"])
    await ws.start()
    connection = connections[0]

    assert connection.sent == [
        {"type": "market", "assets_ids": ["tok-a", "tok-b"], "custom_feature_enabled": False}
    ]
    await ws.subscribe_market(["tok-c"])
    assert connection.sent[-1] == {
        "operation": "subscribe",
        "assets_ids": ["tok-c"],
        "custom_feature_enabled": False,
    }
    await ws.unsubscribe_market(["tok-a"])
    # The delta goes out when the replaced handle has drained and closes.
    await asyncio.sleep(0.4)
    assert connection.sent[-1] == {"operation": "unsubscribe", "assets_ids": ["tok-a"]}
    # Replacing the handle keeps the socket.
    assert not connection.closed
    await ws.stop()
    assert connection.closed


async def test_market_events_reach_handlers_as_wire_frames(
    connections: list[FakeConnection],
) -> None:
    ws = manager()
    books: list[dict[str, Any]] = []
    changes: list[dict[str, Any]] = []
    ws.on_event(EventType.BOOK, books.append)
    ws.on_event(EventType.PRICE_CHANGE, changes.append)
    await ws.subscribe_market(["tok-a"])
    await ws.start()

    connections[0].feed(BOOK_FRAME)
    connections[0].feed(PRICE_CHANGE_FRAME)
    await asyncio.sleep(0.05)

    assert books[0]["event_type"] == "book"
    assert books[0]["asset_id"] == "tok-a"
    assert books[0]["market"] == "m1"
    # Prices and sizes stay decimal strings, timestamps epoch-millisecond strings.
    assert books[0]["bids"][0]["price"] == "0.45"
    assert books[0]["timestamp"] == "1782753357257"
    assert changes[0]["price_changes"][0]["best_bid"] == "0.46"
    # SDK-only aliases are not handed to the services.
    assert "condition_id" not in books[0]
    assert "token_id" not in books[0]
    await ws.stop()


async def test_market_events_queued_before_a_resubscribe_are_drained(
    connections: list[FakeConnection],
) -> None:
    ws = manager()
    books: list[dict[str, Any]] = []
    ws.on_event(EventType.BOOK, books.append)
    await ws.subscribe_market(["tok-a"])
    await ws.start()

    # Queued on the handle the unsubscribe is about to replace: the reader has not
    # run yet, so only the drain can deliver it.
    connections[0].feed(BOOK_FRAME)
    await ws.unsubscribe_market(["tok-a"])
    await asyncio.sleep(0.4)

    assert [book["asset_id"] for book in books] == ["tok-a"]
    await ws.stop()


async def test_repeated_user_subscription_does_not_duplicate_events(
    connections: list[FakeConnection],
) -> None:
    ws = manager()
    trades: list[dict[str, Any]] = []
    ws.on_event(EventType.TRADE, trades.append)
    await ws.subscribe_user(["m1"])
    await ws.start()

    # One call per order: the set is unchanged, so no handle is added.
    await ws.subscribe_user(["m1"], wait_connected=True)
    await ws.subscribe_user(["m1"], wait_connected=True)
    assert len(ws._user_handles) == 1

    connections[0].feed(TRADE_FRAME)
    await asyncio.sleep(0.05)

    assert len(trades) == 1
    await ws.stop()


async def test_growing_user_subscription_keeps_handles_disjoint(
    connections: list[FakeConnection],
) -> None:
    ws = manager()
    trades: list[dict[str, Any]] = []
    ws.on_event(EventType.TRADE, trades.append)
    await ws.subscribe_user(["m1"])
    await ws.start()

    await ws.subscribe_user(["m2"], wait_connected=True)
    assert len(ws._user_handles) == 2
    # Only the added market went out, and nothing was unsubscribed.
    assert connections[0].sent[-1] == {"operation": "subscribe", "markets": ["m2"]}

    connections[0].feed(TRADE_FRAME)
    connections[0].feed(dict(TRADE_FRAME, id="venue-trade-2", market="m2"))
    await asyncio.sleep(0.05)

    assert [trade["market"] for trade in trades] == ["m1", "m2"]
    await ws.stop()


async def test_all_markets_handle_does_not_duplicate_a_later_market(
    connections: list[FakeConnection],
) -> None:
    ws = manager()
    trades: list[dict[str, Any]] = []
    ws.on_event(EventType.TRADE, trades.append)

    # The executor starts with no open orders or positions, so the user stream is
    # subscribed with no market filter: one handle that matches every market.
    await ws.subscribe_user([])
    await ws.start()
    assert len(ws._user_handles) == 1
    assert "markets" not in connections[0].sent[0]

    # One call per order, each adding its own market. The open handle already matches
    # them, so no second handle is opened and no frame goes out.
    await ws.subscribe_user(["m1"], wait_connected=True)
    await ws.subscribe_user(["m2"], wait_connected=True)
    assert len(ws._user_handles) == 1
    assert ws._user_market_ids == {"m1", "m2"}
    assert len(connections[0].sent) == 1

    connections[0].feed(TRADE_FRAME)
    await asyncio.sleep(0.05)

    # Dispatched once, not once per handle.
    assert len(trades) == 1
    assert trades[0]["market"] == "m1"
    await ws.stop()


async def test_recorded_user_frames_keep_the_executor_fields(
    connections: list[FakeConnection],
) -> None:
    ws = manager()
    orders: list[dict[str, Any]] = []
    trades: list[dict[str, Any]] = []
    ws.on_event(EventType.ORDER, orders.append)
    ws.on_event(EventType.TRADE, trades.append)
    await ws.subscribe_user(["m1"])
    await ws.start()

    connections[0].feed(ORDER_FRAME)
    connections[0].feed(TRADE_FRAME)
    await asyncio.sleep(0.05)

    # The wire's names, not the SDK's.
    assert orders[0]["type"] == "UPDATE"
    assert orders[0]["market"] == "m1"
    assert orders[0]["expiration"] == "1782756000"
    assert orders[0]["created_at"] == "1782753000"
    assert orders[0]["timestamp"] == "1782753357257"
    assert orders[0]["size_matched"] == "4"
    assert "order_event_type" not in orders[0]
    assert "expires_at" not in orders[0]

    assert trades[0]["type"] == "TRADE"
    assert trades[0]["match_time"] == "1782753357"
    assert trades[0]["last_update"] == "1782753357"
    assert trades[0]["price"] == "0.52"
    assert trades[0]["timestamp"] == "1782753357257"
    assert "matched_at" not in trades[0]
    assert trades[0]["maker_orders"][0]["matched_amount"] == "10"
    assert trades[0]["maker_orders"][0]["price"] == "0.52"
    assert trades[0]["maker_orders"][0]["order_id"] == "maker-1"
    await ws.stop()


async def test_unparseable_frames_are_logged_as_warnings(
    connections: list[FakeConnection], caplog: pytest.LogCaptureFixture
) -> None:
    ws = manager()
    books: list[dict[str, Any]] = []
    ws.on_event(EventType.BOOK, books.append)
    await ws.subscribe_market(["tok-a"])
    await ws.start()

    with caplog.at_level(logging.WARNING, logger="polybot.core.websocket"):
        connections[0].feed({"event_type": "book", "asset_id": "tok-a"})
        connections[0].feed(BOOK_FRAME)
        await asyncio.sleep(0.05)

    assert books[0]["asset_id"] == "tok-a"
    assert any("dropped 1 frame" in record.getMessage() for record in caplog.records)
    await ws.stop()


async def test_reader_tasks_are_pruned(connections: list[FakeConnection]) -> None:
    ws = manager()
    await ws.subscribe_market(["tok-a"])
    await ws.start()
    assert len(ws._tasks) == 1

    await ws.unsubscribe_market(["tok-a"])
    await asyncio.sleep(0.4)

    assert ws._tasks == set()
    await ws.stop()


async def test_start_reports_a_failed_connect_and_can_be_retried(
    connections: list[FakeConnection],
) -> None:
    ws = manager()
    await ws.subscribe_market(["tok-a"])

    FakeConnection.fail_connect = True
    with pytest.raises(TransportError):
        await ws.start()
    assert not ws._running
    assert ws._market_stream is None

    FakeConnection.fail_connect = False
    await ws.start()
    assert ws._running
    # The retry built a fresh stream, so it is the newest connection that carries it.
    assert connections[-1].sent == [
        {"type": "market", "assets_ids": ["tok-a"], "custom_feature_enabled": False}
    ]
    await ws.stop()


async def test_start_with_retry_waits_out_an_outage(
    connections: list[FakeConnection],
) -> None:
    ws = manager()
    await ws.subscribe_market(["tok-a"])

    FakeConnection.fail_connect = True
    retry = asyncio.create_task(start_with_retry(ws, initial_delay_s=0.01, max_delay_s=0.02))
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 5
    while len(connections) < 3 and loop.time() < deadline:
        await asyncio.sleep(0.01)
    # Two attempts failed before this one; the task is still trying.
    assert len(connections) >= 3
    assert not retry.done()

    FakeConnection.fail_connect = False
    await asyncio.wait_for(retry, timeout=5)

    assert ws._running
    # The connection that finally opened carries the whole subscription.
    assert connections[-1].sent == [
        {"type": "market", "assets_ids": ["tok-a"], "custom_feature_enabled": False}
    ]
    await ws.stop()


class _BrokenManager:
    """A manager whose ``start()`` fails for a reason a retry cannot fix."""

    def __init__(self, exc: Exception) -> None:
        self._exc = exc
        self.calls = 0

    async def start(self) -> None:
        self.calls += 1
        raise self._exc


async def test_start_with_retry_does_not_retry_other_errors(
    caplog: pytest.LogCaptureFixture,
) -> None:
    broken = _BrokenManager(ValueError("L2 auth required for user channel"))

    with caplog.at_level(logging.ERROR, logger="polybot.core.websocket"):
        await start_with_retry(broken, initial_delay_s=0.01)  # type: ignore[arg-type]

    assert broken.calls == 1
    assert any("not retrying" in record.getMessage() for record in caplog.records)


async def test_failed_market_subscription_is_retried(connections: list[FakeConnection]) -> None:
    ws = manager()
    await ws.subscribe_market(["tok-a"])
    await ws.start()
    connections[0].open = False

    FakeConnection.fail_connect = True
    with pytest.raises(TransportError):
        await ws.subscribe_market(["tok-b"])
    # The set the SDK rejected was not recorded, so the next call retries it.
    assert ws._market_ids == {"tok-a"}

    FakeConnection.fail_connect = False
    await ws.subscribe_market(["tok-b"])
    assert ws._market_ids == {"tok-a", "tok-b"}
    # The retried subscription reaches the server with both tokens.
    assert connections[0].sent[-1] == {
        "type": "market",
        "assets_ids": ["tok-a", "tok-b"],
        "custom_feature_enabled": False,
    }
    await ws.stop()


async def test_stop_waits_for_an_in_flight_subscribe(connections: list[FakeConnection]) -> None:
    ws = manager()
    await ws.subscribe_user(["m1"])
    await ws.start()
    connection = connections[0]

    started = asyncio.Event()
    release = asyncio.Event()
    original_connect = connection.connect

    async def slow_connect(**kwargs: Any) -> ConnectResult:
        started.set()
        await release.wait()
        return await original_connect(**kwargs)

    connection.open = False
    connection.connect = slow_connect  # type: ignore[method-assign]

    subscribe = asyncio.create_task(ws.subscribe_user(["m2"], wait_connected=True))
    await started.wait()
    stopping = asyncio.create_task(ws.stop())
    await asyncio.sleep(0.05)
    assert not stopping.done()

    release.set()
    await subscribe
    await stopping

    # No stream, handle or socket outlived the stop.
    assert ws._user_stream is None
    assert ws._market_stream is None
    assert ws._user_handles == []
    assert connection.closed


async def test_user_wait_is_bounded(
    connections: list[FakeConnection], monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = manager()
    await ws.subscribe_user(["m1"])
    await ws.start()
    connection = connections[0]

    async def never(**_kwargs: Any) -> ConnectResult:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    connection.open = False
    connection.connect = never  # type: ignore[method-assign]
    monkeypatch.setattr("polybot.core.websocket.CONNECT_TIMEOUT_S", 0.05)
    with pytest.raises(TimeoutError):
        await ws.subscribe_user(["m2"], wait_connected=True)
    await ws.stop()


async def test_user_wait_reopens_a_dropped_stream(connections: list[FakeConnection]) -> None:
    ws = manager()
    await ws.subscribe_user(["m1"])
    await ws.start()
    connection = connections[0]
    connection.open = False

    await ws.subscribe_user(["m1"], wait_connected=True)

    # The connection came back and re-sent the frame it already had.
    assert connection.open
    assert connection.sent[-1]["type"] == "user"
    assert connection.sent[-1]["markets"] == ["m1"]
    assert len(ws._user_handles) == 1
    await ws.stop()


async def test_readonly_cannot_subscribe_user() -> None:
    with pytest.raises(ValueError, match="L2 auth"):
        await WebSocketManager().subscribe_user(["m"])


async def test_stop_closes_the_sdk_streams(connections: list[FakeConnection]) -> None:
    ws = manager()
    await ws.subscribe_market(["tok-a"])
    await ws.subscribe_user(["m1"])
    await ws.start()
    await ws.stop()

    assert all(connection.closed for connection in connections)
    assert ws._market_stream is None and ws._user_stream is None
    assert ws._market_handle is None and ws._user_handles == []


def test_client_auth_uses_active_credentials() -> None:
    from polymarket import ApiKeyCreds

    from polybot.core.client import PolymarketClient

    for address, has_credentials in [(None, True), ("address", False), ("address", True)]:
        client = object.__new__(PolymarketClient)
        client._address = address
        client._creds = (
            ApiKeyCreds(key="derived-key", secret="c2VjcmV0", passphrase="derived-pass")
            if has_credentials
            else None
        )
        auth = client.get_ws_auth()
        if address and has_credentials:
            assert auth.api_key_creds() == ApiKeyCreds(
                key="derived-key", secret="c2VjcmV0", passphrase="derived-pass"
            )
        else:
            assert auth is None


async def test_recorded_market_frames_replay_through_the_manager() -> None:
    ws = manager()
    books: list[dict[str, Any]] = []
    ws.on_event(EventType.BOOK, books.append)
    await ws._handle_message('{"event_type": "book", "asset_id": "a"}')
    assert books == [{"event_type": "book", "asset_id": "a"}]
