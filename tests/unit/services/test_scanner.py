"""The scanner polls both tokens, reads price_change events and tracks the live market set."""

import asyncio
import json
from typing import Any
from unittest.mock import MagicMock

import pytest

from polybot.models.messages import PriceUpdate
from polybot.services.scanner import ScannerService


def _gamma_market(
    condition_id: str, yes: str, no: str, *, accepting: bool = True, liquidity: float = 5000.0
) -> dict[str, Any]:
    return {
        "conditionId": condition_id,
        "question": f"Question {condition_id}?",
        "clobTokenIds": json.dumps([yes, no]),
        "liquidityNum": liquidity,
        "acceptingOrders": accepting,
    }


def _book(token_id: str, bids: list[str], asks: list[str]) -> dict[str, Any]:
    return {
        "asset_id": token_id,
        "bids": [{"price": p, "size": "10"} for p in bids],
        "asks": [{"price": p, "size": "10"} for p in asks],
    }


class FakeClient:
    def __init__(self, markets: list[dict[str, Any]]) -> None:
        self.markets = markets
        self.fail = False
        self.books: dict[str, dict[str, Any]] = {}
        self.book_requests: list[list[str]] = []

    async def get_markets(self, limit: int, offset: int, closed: bool) -> list[dict[str, Any]]:
        if self.fail:
            raise RuntimeError("gamma unavailable")
        return self.markets[offset : offset + limit]

    async def get_orderbooks(self, token_ids: list[str]) -> list[dict[str, Any]]:
        self.book_requests.append(list(token_ids))
        return [self.books[t] for t in token_ids if t in self.books]


class FakeWebSocketManager:
    def __init__(self) -> None:
        self.subscribed: set[str] = set()
        self.unsubscribed: list[str] = []
        self.starts = 0

    async def subscribe_market(self, asset_ids: list[str]) -> None:
        self.subscribed.update(asset_ids)

    async def unsubscribe_market(self, asset_ids: list[str]) -> None:
        self.unsubscribed.extend(asset_ids)
        self.subscribed -= set(asset_ids)

    async def start(self) -> None:
        self.starts += 1


class FakePublisher:
    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []

    async def publish(self, message: dict[str, Any]) -> None:
        self.messages.append(message)


class FakeStateClient:
    def __init__(self) -> None:
        self.saved: list[str] = []

    async def save_market(self, market: Any) -> None:
        self.saved.append(market.id)


def _scanner(markets: list[dict[str, Any]]) -> ScannerService:
    scanner = ScannerService(settings=MagicMock())
    scanner._client = FakeClient(markets)
    scanner._ws_manager = FakeWebSocketManager()
    scanner._price_publisher = FakePublisher()
    scanner._state_client = FakeStateClient()
    return scanner


def _published(scanner: ScannerService) -> list[dict[str, Any]]:
    return scanner._price_publisher.messages


async def test_poll_requests_and_publishes_both_outcome_tokens() -> None:
    scanner = _scanner([_gamma_market("m1", "y1", "n1"), _gamma_market("m2", "y2", "n2")])
    await scanner._load_markets()
    scanner._running = True
    client = scanner._client
    client.books = {
        "y1": _book("y1", ["0.40", "0.42"], ["0.47", "0.45"]),
        "n1": _book("n1", ["0.53"], ["0.58", "0.56"]),
    }

    await scanner._poll_prices()

    requested = {t for chunk in client.book_requests for t in chunk}
    assert requested == {"y1", "n1", "y2", "n2"}
    quotes = {m["token_id"]: m for m in _published(scanner)}
    assert set(quotes) == {"y1", "n1"}
    assert quotes["y1"]["bid"] == pytest.approx(0.42)
    assert quotes["y1"]["ask"] == pytest.approx(0.45)
    assert quotes["y1"]["outcome"] == "YES"
    assert quotes["n1"]["market_id"] == "m1"
    assert quotes["n1"]["bid"] == pytest.approx(0.53)
    assert quotes["n1"]["ask"] == pytest.approx(0.56)
    assert quotes["n1"]["outcome"] == "NO"


async def test_price_updates_carry_the_token_outcome() -> None:
    scanner = _scanner([_gamma_market("m1", "y1", "n1"), _gamma_market("m2", "y2", "n2")])
    await scanner._load_markets()

    for token in ("y1", "n1", "y2", "n2"):
        assert await scanner._process_book(_book(token, ["0.40"], ["0.60"])) is True

    outcomes = {m["token_id"]: m["outcome"] for m in _published(scanner)}
    assert outcomes == {"y1": "YES", "n1": "NO", "y2": "YES", "n2": "NO"}


def test_price_update_from_dict_without_outcome() -> None:
    update = PriceUpdate.from_dict(
        {
            "market_id": "m1",
            "token_id": "y1",
            "bid": 0.40,
            "ask": 0.45,
            "mid": 0.425,
            "spread": 0.05,
        }
    )
    assert update.outcome is None


async def test_price_change_event_publishes_the_best_bid_and_ask() -> None:
    scanner = _scanner([_gamma_market("m1", "y1", "n1")])
    await scanner._load_markets()
    event = {
        "event_type": "price_change",
        "market": "m1",
        "price_changes": [
            {
                "asset_id": "y1",
                "price": "0.5",
                "size": "200",
                "side": "BUY",
                "hash": "",
                "best_bid": "0.48",
                "best_ask": "0.52",
            },
            {
                "asset_id": "not-tracked",
                "price": "0.3",
                "size": "5",
                "side": "SELL",
                "best_bid": "0.29",
                "best_ask": "0.31",
            },
        ],
        "timestamp": "1757908892351",
    }

    scanner._handle_price_change(event)
    await asyncio.sleep(0)

    [update] = _published(scanner)
    assert update["market_id"] == "m1"
    assert update["token_id"] == "y1"
    assert update["bid"] == pytest.approx(0.48)
    assert update["ask"] == pytest.approx(0.52)
    assert update["mid"] == pytest.approx(0.50)
    assert update["spread"] == pytest.approx(0.04)
    assert scanner.get_price("y1") == pytest.approx({"bid": 0.48, "ask": 0.52, "mid": 0.50})


@pytest.mark.parametrize(
    "best_bid,best_ask",
    [("0", "0.60"), ("0.40", "1"), ("", "0.60"), (None, "0.60"), ("0.55", "0.50")],
)
async def test_price_change_without_a_two_sided_quote_is_not_published(
    best_bid: str | None, best_ask: str
) -> None:
    scanner = _scanner([_gamma_market("m1", "y1", "n1")])
    await scanner._load_markets()
    await scanner._process_price_change(
        {"price_changes": [{"asset_id": "y1", "best_bid": "0.48", "best_ask": "0.52"}]}
    )
    _published(scanner).clear()

    change: dict[str, Any] = {"asset_id": "y1", "best_ask": best_ask}
    if best_bid is not None:
        change["best_bid"] = best_bid
    await scanner._process_price_change({"price_changes": [change]})

    assert _published(scanner) == []
    if best_bid in ("0", "0.55") or best_ask == "1":
        assert scanner.get_price("y1") is None


@pytest.mark.parametrize("bids,asks", [(["0.40"], []), ([], ["0.60"]), ([], [])])
@pytest.mark.parametrize("source", ["poll", "websocket"])
async def test_one_sided_book_is_not_published_as_a_quote(
    source: str, bids: list[str], asks: list[str]
) -> None:
    scanner = _scanner([_gamma_market("m1", "y1", "n1")])
    await scanner._load_markets()
    await scanner._process_book(_book("y1", ["0.40"], ["0.60"]))
    _published(scanner).clear()

    book = _book("y1", bids, asks)
    if source == "poll":
        assert await scanner._process_book(book) is False
    else:
        await scanner._process_ws_book(book)

    assert _published(scanner) == []
    assert scanner.get_price("y1") is None


async def test_refresh_subscribes_new_markets_and_drops_closed_ones() -> None:
    scanner = _scanner(
        [
            _gamma_market("m1", "y1", "n1"),
            _gamma_market("m2", "y2", "n2"),
            _gamma_market("m3", "y3", "n3"),
        ]
    )
    await scanner._load_markets()
    ws = scanner._ws_manager
    assert ws.subscribed == {"y1", "n1", "y2", "n2", "y3", "n3"}
    await scanner._process_book(_book("y2", ["0.40"], ["0.60"]))
    await scanner._process_book(_book("n3", ["0.40"], ["0.60"]))

    scanner._running = True
    scanner._client.markets = [
        _gamma_market("m1", "y1", "n1"),
        _gamma_market("m2", "y2", "n2", accepting=False),
        # m3 closed, so Gamma no longer returns it for closed=False
        _gamma_market("m4", "y4", "n4"),
    ]
    await scanner._load_markets()

    assert set(scanner._markets) == {"m1", "m4"}
    assert set(scanner._token_to_market) == {"y1", "n1", "y4", "n4"}
    assert scanner._token_outcome == {"y1": "YES", "n1": "NO", "y4": "YES", "n4": "NO"}
    assert ws.subscribed == {"y1", "n1", "y4", "n4"}
    assert set(ws.unsubscribed) == {"y2", "n2", "y3", "n3"}
    assert scanner.get_price("y2") is None
    assert scanner.get_price("n3") is None


async def test_refresh_starts_the_market_channel_when_the_first_load_was_empty() -> None:
    scanner = _scanner([])
    await scanner._load_markets()
    ws = scanner._ws_manager
    assert ws.subscribed == set()

    scanner._running = True
    scanner._client.markets = [_gamma_market("m1", "y1", "n1")]
    await scanner._load_markets()

    assert ws.subscribed == {"y1", "n1"}
    assert ws.starts == 1


@pytest.mark.parametrize("outcome", ["error", "empty"])
async def test_failed_or_empty_refresh_keeps_the_current_markets(outcome: str) -> None:
    scanner = _scanner([_gamma_market("m1", "y1", "n1")])
    await scanner._load_markets()

    scanner._running = True
    if outcome == "error":
        scanner._client.fail = True
    else:
        scanner._client.markets = []
    await scanner._load_markets()

    assert set(scanner._markets) == {"m1"}
    assert set(scanner._token_to_market) == {"y1", "n1"}
    assert scanner._ws_manager.unsubscribed == []
