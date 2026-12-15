"""User subscriptions, reconnect state, and application heartbeats without networking."""

import asyncio
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from polybot.core.auth import ApiCredentials, L2Auth
from polybot.core.client import PolymarketClient
from polybot.core.websocket import ChannelType, WebSocketManager


def manager() -> WebSocketManager:
    return WebSocketManager(L2Auth(ApiCredentials("key", "c2VjcmV0", "pass"), "address"))


async def test_subscription_frames_and_reconnect_union(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = manager()
    first, second = AsyncMock(), AsyncMock()
    connect = AsyncMock(side_effect=[first, second])
    monkeypatch.setattr("polybot.core.websocket.websockets.connect", connect)
    await ws.subscribe_user(["market-1"])
    await ws._connect(ChannelType.USER)
    initial = json.loads(first.send.await_args.args[0])
    assert initial == {
        "type": "user",
        "markets": ["market-1"],
        "auth": {"apiKey": "key", "secret": "c2VjcmV0", "passphrase": "pass"},
    }
    await ws.subscribe_user(["market-1", "market-2"])
    assert json.loads(first.send.await_args.args[0]) == {
        "operation": "subscribe",
        "markets": ["market-2"],
    }
    await ws.subscribe_user(["market-2"])
    assert first.send.await_count == 2
    await ws._connect(ChannelType.USER)
    assert json.loads(second.send.await_args.args[0])["markets"] == ["market-1", "market-2"]


async def test_subscribe_during_handshake_is_in_initial_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = manager()
    conn = AsyncMock()

    async def connect(_: Any) -> AsyncMock:
        await ws.subscribe_user(["new"])
        return conn

    monkeypatch.setattr("polybot.core.websocket.websockets.connect", connect)
    await ws.subscribe_user(["old"])
    await ws._connect(ChannelType.USER)
    assert json.loads(conn.send.await_args.args[0])["markets"] == ["new", "old"]


async def test_subscribing_after_start_creates_one_listener(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = manager()
    listen = AsyncMock()
    monkeypatch.setattr(ws, "_listen", listen)
    await ws.start()
    await ws.subscribe_user(["m"])
    await ws.subscribe_user(["n"])
    await asyncio.gather(*ws._tasks)
    listen.assert_awaited_once_with(ChannelType.USER)
    await ws.stop()


async def test_failed_dynamic_subscription_can_be_retried() -> None:
    ws = manager()
    await ws.subscribe_user(["old"])
    conn = AsyncMock()
    conn.send.side_effect = [ConnectionError("offline"), None]
    ws._connections[ChannelType.USER] = conn
    with pytest.raises(ConnectionError):
        await ws.subscribe_user(["new"])
    await ws.subscribe_user(["new"])
    assert conn.send.await_count == 2


async def test_user_heartbeat_and_pong(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = manager()
    ws._running = True
    conn = AsyncMock()

    async def sent(_: Any) -> None:
        ws._running = False

    conn.send.side_effect = sent
    sleep = AsyncMock()
    monkeypatch.setattr("polybot.core.websocket.asyncio.sleep", sleep)
    await ws._heartbeat(conn)
    sleep.assert_awaited_once_with(10)
    conn.send.assert_awaited_once_with("PING")
    handler = MagicMock()
    for event_type in ws._handlers:
        ws.on_event(event_type, handler)
    await ws._handle_message("PONG")
    handler.assert_not_called()


async def test_readonly_cannot_subscribe_user() -> None:
    with pytest.raises(ValueError, match="L2 auth"):
        await WebSocketManager().subscribe_user(["m"])


async def test_running_subscription_waits_for_initial_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ws = manager()
    conn = AsyncMock()
    ready = asyncio.Event()
    release = asyncio.Event()

    async def connect(_: str) -> AsyncMock:
        ready.set()
        await release.wait()
        return conn

    monkeypatch.setattr("polybot.core.websocket.websockets.connect", connect)
    await ws.subscribe_user(["old"])
    ws._running = True
    handshake = asyncio.create_task(ws._connect(ChannelType.USER))
    await ready.wait()
    subscription = asyncio.create_task(ws.subscribe_user(["new"], wait_connected=True))
    await asyncio.sleep(0)
    assert not subscription.done()
    release.set()
    await asyncio.wait_for(asyncio.gather(handshake, subscription), timeout=1)
    assert json.loads(conn.send.await_args.args[0])["markets"] == ["new", "old"]
    await ws.stop()


@pytest.mark.parametrize(
    "address,has_credentials", [(None, True), ("address", False), ("address", True)]
)
def test_client_auth_uses_active_credentials(address: str | None, has_credentials: bool) -> None:
    client = object.__new__(PolymarketClient)
    client._address = address
    client._clob = MagicMock()
    client._clob.creds = (
        MagicMock(
            api_key="derived-key",
            api_secret="c2VjcmV0",
            api_passphrase="derived-pass",
        )
        if has_credentials
        else None
    )
    auth = client.get_ws_auth()
    if address and has_credentials:
        assert auth.ws_auth_payload() == {
            "apiKey": "derived-key",
            "secret": "c2VjcmV0",
            "passphrase": "derived-pass",
        }
    else:
        assert auth is None
