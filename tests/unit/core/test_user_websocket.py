"""Subscriptions routed through the SDK's stream objects, without networking."""

import asyncio
import json
from typing import Any

import pytest
from polymarket.models.clob.market_events import parse_market_event

from polybot.core.auth import ApiCredentials, L2Auth
from polybot.core.websocket import EventType, WebSocketManager

_END = object()


class FakeHandle:
    """One SDK subscription handle: an async queue plus a close()."""

    def __init__(self) -> None:
        self.closed = False
        self.queue: asyncio.Queue[Any] = asyncio.Queue()

    def __aiter__(self) -> "FakeHandle":
        return self

    async def __anext__(self) -> Any:
        item = await self.queue.get()
        if item is _END:
            raise StopAsyncIteration
        return item

    async def close(self) -> None:
        self.closed = True
        self.queue.put_nowait(_END)

    def push(self, event: Any) -> None:
        self.queue.put_nowait(event)


class FakeStream:
    """Stand-in for the SDK market/user stream manager."""

    def __init__(self) -> None:
        self.calls: list[list[str] | None] = []
        self.handles: list[FakeHandle] = []
        self.closed = False

    async def subscribe(self, **kwargs: Any) -> FakeHandle:
        ids = kwargs.get("token_ids") or kwargs.get("markets")
        self.calls.append(sorted(ids) if ids else None)
        handle = FakeHandle()
        self.handles.append(handle)
        return handle

    async def close(self) -> None:
        self.closed = True

    @property
    def latest(self) -> FakeHandle:
        return self.handles[-1]


def manager() -> WebSocketManager:
    return WebSocketManager(L2Auth(ApiCredentials("key", "c2VjcmV0", "pass"), "address"))


async def started_market(ws: WebSocketManager) -> FakeStream:
    stream = FakeStream()
    ws._market_stream = stream  # type: ignore[assignment]
    await ws.subscribe_market(["tok-a", "tok-b"])
    await ws.start()
    return stream


async def test_market_subscriptions_go_through_the_sdk() -> None:
    ws = manager()
    stream = await started_market(ws)

    assert stream.calls == [["tok-a", "tok-b"]]
    await ws.subscribe_market(["tok-c"])
    assert stream.calls[-1] == ["tok-a", "tok-b", "tok-c"]
    await ws.unsubscribe_market(["tok-a"])
    assert stream.calls[-1] == ["tok-b", "tok-c"]
    # Replacing the handle keeps the socket: the old one is closed, not the stream.
    assert stream.handles[0].closed
    assert not stream.closed
    await ws.stop()


async def test_market_events_reach_handlers_as_frames() -> None:
    ws = manager()
    stream = await started_market(ws)
    books: list[dict[str, Any]] = []
    changes: list[dict[str, Any]] = []
    ws.on_event(EventType.BOOK, books.append)
    ws.on_event(EventType.PRICE_CHANGE, changes.append)

    stream.latest.push(
        parse_market_event(
            {
                "event_type": "book",
                "asset_id": "tok-a",
                "market": "market-1",
                "bids": [{"price": "0.45", "size": "10"}],
                "asks": [{"price": "0.47", "size": "5"}],
            }
        )
    )
    stream.latest.push(
        parse_market_event(
            {
                "event_type": "price_change",
                "market": "market-1",
                "price_changes": [
                    {
                        "asset_id": "tok-a",
                        "price": "0.46",
                        "size": "3",
                        "side": "BUY",
                        "best_bid": "0.46",
                        "best_ask": "0.47",
                    },
                ],
            }
        )
    )
    await asyncio.sleep(0.05)

    assert books[0]["event_type"] == "book"
    assert books[0]["asset_id"] == "tok-a"
    assert [float(level["price"]) for level in books[0]["bids"]] == [0.45]
    assert changes[0]["price_changes"][0]["asset_id"] == "tok-a"
    assert float(changes[0]["price_changes"][0]["best_bid"]) == 0.46
    await ws.stop()


async def test_readonly_cannot_subscribe_user() -> None:
    with pytest.raises(ValueError, match="L2 auth"):
        await WebSocketManager().subscribe_user(["m"])


async def test_user_subscription_waits_for_the_frame() -> None:
    ws = manager()
    stream = FakeStream()
    ws._user_stream = stream  # type: ignore[assignment]
    await ws.subscribe_user(["m1"])
    with pytest.raises(RuntimeError, match="not running"):
        await ws.subscribe_user(["m2"], wait_connected=True)

    await ws.start()
    assert stream.calls == [["m1"]]
    await ws.subscribe_user(["m2"], wait_connected=True)
    assert stream.calls[-1] == ["m1", "m2"]
    # Nothing new to add, but a waiting caller still gets a connected stream.
    await ws.subscribe_user(["m2"], wait_connected=True)
    assert stream.calls[-1] == ["m1", "m2"]
    await ws.stop()


async def test_user_wait_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = manager()
    stream = FakeStream()
    ws._user_stream = stream  # type: ignore[assignment]
    await ws.subscribe_user(["m1"])
    await ws.start()

    async def never(**_kwargs: Any) -> FakeHandle:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    monkeypatch.setattr(stream, "subscribe", never)
    monkeypatch.setattr("polybot.core.websocket.CONNECT_TIMEOUT_S", 0.05)
    with pytest.raises(TimeoutError):
        await ws.subscribe_user(["m2"], wait_connected=True)
    await ws.stop()


async def test_failed_dynamic_subscription_can_be_retried() -> None:
    ws = manager()
    stream = FakeStream()
    ws._user_stream = stream  # type: ignore[assignment]
    await ws.subscribe_user(["old"])
    await ws.start()

    calls = {"n": 0}
    original = stream.subscribe

    async def flaky(**kwargs: Any) -> FakeHandle:
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectionError("offline")
        return await original(**kwargs)

    stream.subscribe = flaky  # type: ignore[method-assign]
    with pytest.raises(ConnectionError):
        await ws.subscribe_user(["new"])
    await ws.subscribe_user(["new"])
    assert stream.calls[-1] == ["new", "old"]
    await ws.stop()


async def test_recorded_user_frames_keep_the_executor_fields() -> None:
    ws = manager()
    stream = FakeStream()
    ws._user_stream = stream  # type: ignore[assignment]
    orders: list[dict[str, Any]] = []
    trades: list[dict[str, Any]] = []
    ws.on_event(EventType.ORDER, orders.append)
    ws.on_event(EventType.TRADE, trades.append)
    await ws.subscribe_user(["m1"])
    await ws.start()

    from polymarket.models.clob.user_events import parse_user_event

    stream.latest.push(
        parse_user_event(
            {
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
            }
        )
    )
    stream.latest.push(
        parse_user_event(
            {
                "event_type": "trade",
                "id": "venue-trade",
                "taker_order_id": "order-1",
                "market": "m1",
                "asset_id": "t1",
                "side": "BUY",
                "size": "2",
                "price": "0.5",
                "status": "CONFIRMED",
                "trader_side": "TAKER",
                "owner": "owner-1",
                "maker_orders": [
                    {
                        "order_id": "maker-1",
                        "asset_id": "t1",
                        "side": "BUY",
                        "price": "0.4",
                        "matched_amount": "2",
                        "owner": "owner-2",
                    }
                ],
            }
        )
    )
    await asyncio.sleep(0.05)

    assert orders[0]["id"] == "order-1"
    assert orders[0]["type"] == "UPDATE"
    assert orders[0]["market"] == "m1"
    assert orders[0]["asset_id"] == "t1"
    assert float(orders[0]["size_matched"]) == 4
    assert trades[0]["status"] == "CONFIRMED"
    assert trades[0]["trader_side"] == "TAKER"
    assert trades[0]["maker_orders"][0]["order_id"] == "maker-1"
    assert float(trades[0]["maker_orders"][0]["matched_amount"]) == 2
    await ws.stop()


async def test_stop_closes_the_sdk_streams() -> None:
    ws = manager()
    market = FakeStream()
    user = FakeStream()
    ws._market_stream = market  # type: ignore[assignment]
    ws._user_stream = user  # type: ignore[assignment]
    await ws.subscribe_market(["tok-a"])
    await ws.subscribe_user(["m1"])
    await ws.start()
    await ws.stop()
    assert market.closed and user.closed
    assert ws._market_stream is None and ws._user_stream is None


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
    await ws._handle_message(json.dumps({"event_type": "book", "asset_id": "a"}))
    assert books == [{"event_type": "book", "asset_id": "a"}]
