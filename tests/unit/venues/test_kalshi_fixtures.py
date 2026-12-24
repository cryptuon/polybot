"""Validation tests for the sanitized Kalshi demo fixtures (issue #141).

The fixtures are recorded Kalshi demo API responses for the read-only ccxt
prediction venue (#142). These tests use only the standard library so the
default `dev` extra keeps validating the fixtures in CI without ccxt.
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURES_DIR = REPO_ROOT / "tests" / "fixtures" / "ccxt"
FETCH_MARKETS_FILE = FIXTURES_DIR / "kalshi_demo_fetch_markets.json"
ORDER_BOOK_PREFIX = "kalshi_demo_orderbook_"

# Keys that would indicate credentials, account identifiers or other
# account-specific data in a sanitized fixture.
FORBIDDEN_KEYS = {
    "api_key",
    "apikey",
    "access_key",
    "authorization",
    "passphrase",
    "password",
    "private_key",
    "secret",
    "session_id",
    "token",
}


def _json_fixtures() -> list[Path]:
    files = sorted(FIXTURES_DIR.glob("*.json"))
    assert files, f"no JSON fixtures under {FIXTURES_DIR}"
    return files


def _assert_no_account_data(value: object, path: str) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            assert key.lower() not in FORBIDDEN_KEYS, f"account-specific key {key!r} in {path}"
            _assert_no_account_data(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _assert_no_account_data(child, f"{path}[{index}]")


def _load_markets() -> list[dict[str, object]]:
    payload = json.loads(FETCH_MARKETS_FILE.read_text(encoding="utf-8"))
    return payload["markets"]  # type: ignore[return-value]


def test_pyproject_declares_ccxt_extra() -> None:
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    extras = pyproject["project"]["optional-dependencies"]
    assert "ccxt" in extras
    specs = [spec for spec in extras["ccxt"] if str(spec).lower().startswith("ccxt")]
    assert specs, f"ccxt extra has no ccxt requirement: {extras['ccxt']}"


def test_all_ccxt_fixtures_are_valid_json_without_account_data() -> None:
    for path in _json_fixtures():
        payload = json.loads(path.read_text(encoding="utf-8"))
        assert payload, f"{path.name} is empty"
        _assert_no_account_data(payload, path.name)


def test_fetch_markets_fixture_distinguishes_yes_and_no_outcomes() -> None:
    markets = _load_markets()
    assert len(markets) >= 2
    for market in markets:
        assert market["status"] == "active"
        assert market["ticker"] and market["event_ticker"]
        yes_bid = float(market["yes_bid_dollars"])
        yes_ask = float(market["yes_ask_dollars"])
        no_bid = float(market["no_bid_dollars"])
        no_ask = float(market["no_ask_dollars"])
        # YES and NO outcomes quote distinct, disjoint price levels in [0, 1].
        assert 0 <= yes_bid <= yes_ask <= 1
        assert 0 <= no_bid <= no_ask <= 1
        assert yes_ask != no_ask
        assert market["yes_sub_title"] != market["no_sub_title"]
        assert float(market["notional_value_dollars"]) == 1.0


def test_order_book_fixtures_match_markets_and_cover_yes_and_no() -> None:
    market_tickers = {market["ticker"] for market in _load_markets()}
    order_book_files = [
        path for path in _json_fixtures() if path.name.startswith(ORDER_BOOK_PREFIX)
    ]
    assert order_book_files
    covered = set()
    for path in order_book_files:
        ticker = path.name[len(ORDER_BOOK_PREFIX) : -len(".json")]
        assert ticker in market_tickers, f"{path.name}: {ticker!r} is not in fetch_markets"
        payload = json.loads(path.read_text(encoding="utf-8"))
        book = payload["orderbook_fp"]
        yes_levels = book["yes_dollars"]
        no_levels = book["no_dollars"]
        assert yes_levels and no_levels
        for side in (yes_levels, no_levels):
            for price, size in side:
                assert 0 < float(price) < 1
                assert float(size) > 0
        # The two outcome sides quote different prices (YES ~= 1 - NO).
        assert float(yes_levels[0][0]) != float(no_levels[0][0])
        covered.add(ticker)
    assert covered == market_tickers, "every fetch_markets ticker needs an order book fixture"
