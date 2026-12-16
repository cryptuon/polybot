"""Dispatch incoming WebSocket frames without connecting to a server."""

import json
import logging

import pytest

from polybot.core.websocket import EventType, WebSocketManager

BOOK_A = {"event_type": "book", "asset_id": "a"}
BOOK_B = {"event_type": "book", "asset_id": "b"}


@pytest.mark.parametrize(
    "payload, expected",
    [
        (BOOK_A, [BOOK_A]),
        ([BOOK_A, BOOK_B], [BOOK_A, BOOK_B]),
        ([BOOK_A, None, {"event_type": "unknown"}, BOOK_B], [BOOK_A, BOOK_B]),
        ([], []),
    ],
    ids=["single", "batch", "mixed", "empty"],
)
async def test_book_events(payload: object, expected: list[dict[str, str]]) -> None:
    manager = WebSocketManager()
    received: list[dict[str, str]] = []
    manager.on_event(EventType.BOOK, received.append)

    await manager._handle_message(json.dumps(payload))

    assert received == expected


@pytest.mark.parametrize("message", ["PONG", "PING"])
async def test_plain_text_is_ignored(message: str, caplog: pytest.LogCaptureFixture) -> None:
    manager = WebSocketManager()
    received: list[object] = []
    manager.on_event(EventType.BOOK, received.append)

    await manager._handle_message(message)

    assert not received
    assert all(record.levelno < logging.ERROR for record in caplog.records)
