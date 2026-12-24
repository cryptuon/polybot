"""Offline tests for the read-only ccxt prediction venue (#142).

The fake exchange serves the Kalshi demo fixtures under tests/fixtures/ccxt in
ccxt's parsed shape, so the venue is tested without network access and the
default test suite keeps working without the optional ccxt extra.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from polybot.venues.base import Order
from polybot.venues.ccxt_prediction import CcxtPredictionVenue
from polybot.venues.types import MarketType, OrderSide, OrderType, VenueType

FIXTURES_DIR = Path(__file__).resolve().parents[2] / "fixtures" / "ccxt"
MARKETS_FIXTURE = FIXTURES_DIR / "kalshi_demo_fetch_markets.json"
T120 = "KXDEMOTEMP-25DEC31-T120"


def _fixture_markets() -> list[dict[str, object]]:
    return json.loads(MARKETS_FIXTURE.read_text(encoding="utf-8"))["markets"]


def _epoch_ms(value: str) -> int:
    return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000)


def _ccxt_market(raw: dict[str, object]) -> dict[str, object]:
    ticker = str(raw["ticker"])
    market_symbol = f"{raw['event_ticker']}_{ticker}"
    outcomes = [
        {
            "id": ticker if label == "YES" else f"{ticker}-NO",
            "outcomeId": ticker if label == "YES" else f"{ticker}-NO",
            "outcome": f"{market_symbol}:{label}",
            "market": market_symbol,
            "label": label,
            "active": raw["status"] == "active",
        }
        for label in ("YES", "NO")
    ]
    return {
        "id": ticker,
        "market": market_symbol,
        "active": raw["status"] == "active",
        "expiry": _epoch_ms(str(raw["close_time"])),
        "precision": {"price": float(raw["price_ranges"][0]["step"])},  # type: ignore[index]
        "limits": {"amount": {"min": 1}},
        "outcomes": outcomes,
        "info": raw,
    }


class FakeKalshiExchange:
    """Offline stand-in for ccxt's async kalshi exchange."""

    def __init__(self, ticker_overrides: dict[str, dict[str, object]] | None = None) -> None:
        self.raw_markets = _fixture_markets()
        self.markets = [_ccxt_market(raw) for raw in self.raw_markets]
        self.ticker_calls: list[str] = []
        self.order_book_calls: list[str] = []
        self.closed = False
        self.ticker_overrides = ticker_overrides or {}

    async def fetch_markets(self) -> list[dict[str, object]]:
        return self.markets

    def _find(self, outcome: str) -> tuple[dict[str, object], str]:
        for raw, market in zip(self.raw_markets, self.markets, strict=True):
            for item in market["outcomes"]:  # type: ignore[union-attr]
                if outcome in (item["id"], item["outcome"]):
                    return raw, str(item["label"])
        raise AssertionError(f"unknown outcome {outcome!r}")

    async def fetch_ticker(self, outcome: str) -> dict[str, object]:
        self.ticker_calls.append(outcome)
        if outcome in self.ticker_overrides:
            return self.ticker_overrides[outcome]
        raw, label = self._find(outcome)
        last = float(raw["last_price_dollars"])
        if label == "YES":
            bid = float(raw["yes_bid_dollars"])
            ask = float(raw["yes_ask_dollars"])
        else:
            bid = float(raw["no_bid_dollars"])
            ask = float(raw["no_ask_dollars"])
            last = 1 - last
        return {
            "bid": bid,
            "ask": ask,
            "last": last,
            "baseVolume": float(raw["volume_24h_fp"]),
            "timestamp": _epoch_ms(str(raw["updated_time"])),
            "outcome": outcome,
        }

    async def fetch_order_book(self, outcome: str) -> dict[str, object]:
        self.order_book_calls.append(outcome)
        raw, label = self._find(outcome)
        ticker = str(raw["ticker"])
        path = FIXTURES_DIR / f"kalshi_demo_orderbook_{ticker}.json"
        payload = json.loads(path.read_text(encoding="utf-8"))["orderbook_fp"]
        yes_levels = [[float(price), float(size)] for price, size in payload["yes_dollars"]]
        no_levels = [[float(price), float(size)] for price, size in payload["no_dollars"]]
        if label == "NO":
            bids = sorted(no_levels, key=lambda level: level[0], reverse=True)
            asks = sorted([[1 - price, size] for price, size in yes_levels])
        else:
            bids = sorted(yes_levels, key=lambda level: level[0], reverse=True)
            asks = sorted([[1 - price, size] for price, size in no_levels])
        return {"bids": bids, "asks": asks, "timestamp": None, "outcome": outcome}

    async def close(self) -> None:
        self.closed = True


async def _connected(exchange: FakeKalshiExchange | None = None) -> CcxtPredictionVenue:
    venue = CcxtPredictionVenue(exchange=exchange or FakeKalshiExchange())
    await venue.connect()
    return venue


async def test_capabilities_describe_kalshi_prediction_markets() -> None:
    venue = CcxtPredictionVenue(exchange=FakeKalshiExchange())
    caps = venue.get_capabilities()
    assert venue.venue_type == VenueType.KALSHI
    assert caps.supports_prediction_markets is True
    assert caps.settlement_currency == "USD"


async def test_connect_and_disconnect_manage_client_lifecycle() -> None:
    exchange = FakeKalshiExchange()
    venue = CcxtPredictionVenue(exchange=exchange)
    assert not venue.is_connected

    await venue.connect()
    assert venue.is_connected
    await venue.connect()
    assert venue._client is exchange

    await venue.disconnect()
    assert not venue.is_connected
    assert exchange.closed
    assert venue._client is None


async def test_market_data_methods_require_connection() -> None:
    venue = CcxtPredictionVenue(exchange=FakeKalshiExchange())
    with pytest.raises(RuntimeError, match="Not connected"):
        await venue.get_markets()
    with pytest.raises(RuntimeError, match="Not connected"):
        await venue.get_ticker(T120)


async def test_get_markets_maps_each_outcome_with_explicit_yes_no() -> None:
    exchange = FakeKalshiExchange()
    venue = await _connected(exchange)
    markets = await venue.get_markets()

    assert len(markets) == 4
    raw_markets = _fixture_markets()
    by_ticker: dict[str, set[str]] = {}
    for market in markets:
        metadata = market.metadata
        ticker = metadata["market_id"]
        outcome = metadata["outcome"]
        assert market.venue == VenueType.KALSHI
        assert market.market_type == MarketType.PREDICTION
        assert market.symbol == metadata["outcome_symbol"]
        assert market.symbol.endswith(f":{outcome}")
        assert outcome in {"YES", "NO"}
        assert market.base_asset == outcome
        assert market.quote_asset == "USD"
        assert market.is_active is True
        assert market.description
        assert metadata["outcome_id"] == (ticker if outcome == "YES" else f"{ticker}-NO")
        assert market.expiry is not None
        by_ticker.setdefault(ticker, set()).add(outcome)

    assert by_ticker == {str(raw["ticker"]): {"YES", "NO"} for raw in raw_markets}
    assert markets[0].description == raw_markets[0]["title"]
    assert markets[0].tick_size == 0.01
    assert markets[0].min_order_size == 1.0


async def test_get_markets_filters_non_prediction_market_types() -> None:
    venue = await _connected()
    assert await venue.get_markets(MarketType.SPOT) == []
    assert len(await venue.get_markets(MarketType.PREDICTION)) == 4


async def test_get_ticker_quotes_each_outcome_in_its_own_leg() -> None:
    exchange = FakeKalshiExchange()
    venue = await _connected(exchange)
    markets = {
        m.metadata["outcome"]: m
        for m in await venue.get_markets()
        if m.metadata["market_id"] == T120
    }

    yes = await venue.get_ticker(markets["YES"].symbol)
    no = await venue.get_ticker(markets["NO"].symbol)

    assert (yes.bid, yes.ask, yes.last) == (0.43, 0.44, 0.42)
    assert (no.bid, no.ask, no.last) == (0.58, 0.59, pytest.approx(0.58))
    assert yes.volume_24h == 85.0
    assert yes.venue == VenueType.KALSHI
    assert yes.symbol == markets["YES"].symbol
    assert yes.timestamp is not None
    # ccxt outcome ids are explicit: the bare ticker is YES, the -NO suffix is NO.
    assert exchange.ticker_calls == [T120, f"{T120}-NO"]
    assert exchange.order_book_calls == [T120, f"{T120}-NO"]


async def test_get_ticker_falls_back_to_order_book_when_ticker_has_no_quotes() -> None:
    exchange = FakeKalshiExchange(
        ticker_overrides={
            T120: {"bid": None, "ask": None, "last": None, "baseVolume": None, "timestamp": None},
        }
    )
    venue = await _connected(exchange)
    markets = {
        m.metadata["outcome"]: m
        for m in await venue.get_markets()
        if m.metadata["market_id"] == T120
    }

    ticker = await venue.get_ticker(markets["YES"].symbol)

    # YES bids come from yes_dollars; YES asks invert the no_dollars bids.
    assert ticker.bid == 0.43
    assert ticker.ask == pytest.approx(0.42)
    assert ticker.last is None
    assert ticker.volume_24h is None


async def test_order_methods_are_disabled_and_point_to_issue_103() -> None:
    venue = await _connected()
    order = Order(
        symbol=f"{T120}:YES",
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        size=1,
        price=0.44,
    )

    with pytest.raises(NotImplementedError, match="#103"):
        await venue.place_order(order)
    with pytest.raises(NotImplementedError, match="#103"):
        await venue.cancel_order("order-1")
    with pytest.raises(NotImplementedError, match="#103"):
        await venue.get_order("order-1")
    with pytest.raises(NotImplementedError, match="#103"):
        await venue.get_open_orders()
    with pytest.raises(NotImplementedError, match="#103"):
        await venue.get_positions()
    with pytest.raises(NotImplementedError, match="#103"):
        await venue.get_balance()


async def test_shadow_mode_does_not_enable_order_placement() -> None:
    venue = await _connected()
    venue.set_shadow_mode(True)
    order = Order(
        symbol=f"{T120}:YES",
        side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        size=1,
    )
    with pytest.raises(NotImplementedError, match="#103"):
        await venue.place_order(order)


async def test_subscribe_prices_is_not_implemented() -> None:
    venue = await _connected()
    with pytest.raises(NotImplementedError, match="#142"):
        await venue.subscribe_prices([f"{T120}:YES"], lambda _ticker: None)


def test_demo_fixtures_parse_into_the_ccxt_shape_the_venue_maps() -> None:
    kalshi_module = pytest.importorskip("ccxt.prediction.kalshi")
    exchange = kalshi_module.kalshi({"enableRateLimit": False})
    try:
        parsed = [exchange.parse_market(raw) for raw in _fixture_markets()]
    finally:
        import asyncio

        asyncio.run(exchange.close())

    assert len(parsed) == 2
    for market in parsed:
        assert market["active"] is True
        outcomes = market["outcomes"]
        assert [(outcome["label"], outcome["id"]) for outcome in outcomes] == [
            ("YES", market["id"]),
            ("NO", f"{market['id']}-NO"),
        ]
        assert outcomes[0]["outcome"].endswith(":YES")
        assert outcomes[1]["outcome"].endswith(":NO")
