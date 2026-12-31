"""Mocked polymarket-client SDK tests for PolymarketClient (no network or real wallet)."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from eth_account import Account
from polymarket import (
    PRODUCTION,
    AcceptedOrder,
    ApiKeyCreds,
    CancelOrdersResponse,
    OpenOrder,
    OrderBook,
    OrderBookLevel,
    RejectedOrder,
)

from polybot.config import reload_settings
from polybot.core import client as client_module
from polybot.core.auth import ApiCredentials
from polybot.core.client import PolymarketClient

# Deterministic synthetic test key (never funded; used only for offline unit tests).
DUMMY_PRIVATE_KEY = "0x" + "11" * 32
DUMMY_SIGNER_ADDRESS = Account.from_key(DUMMY_PRIVATE_KEY).address
DUMMY_PROXY_ADDRESS = "0x2222222222222222222222222222222222222222"
DUMMY_DEPOSIT_WALLET = "0x3333333333333333333333333333333333333333"
DUMMY_CONDITION_ID = "0x" + "ab" * 32
DUMMY_TOKEN_ID = "1234567890"


def _configure_env(
    monkeypatch: pytest.MonkeyPatch,
    *,
    private_key: str = DUMMY_PRIVATE_KEY,
    proxy_address: str = "",
    signature_type: int = 3,
    api_key: str = "",
    api_secret: str = "",
    api_passphrase: str = "",
) -> None:
    monkeypatch.setenv("POLYMARKET_PRIVATE_KEY", private_key)
    monkeypatch.setenv("POLYMARKET_PROXY_ADDRESS", proxy_address)
    monkeypatch.setenv("POLYMARKET_SIGNATURE_TYPE", str(signature_type))
    monkeypatch.setenv("POLYMARKET_API_KEY", api_key)
    monkeypatch.setenv("POLYMARKET_API_SECRET", api_secret)
    monkeypatch.setenv("POLYMARKET_API_PASSPHRASE", api_passphrase)
    reload_settings()


def _make_mock_secure_client(
    *,
    creds: ApiKeyCreds | None = None,
    wallet: str = DUMMY_DEPOSIT_WALLET,
) -> MagicMock:
    secure = MagicMock()
    secure.credentials = creds or ApiKeyCreds(
        key="derived-key",
        secret="c2VjcmV0",
        passphrase="derived-pass",
    )
    secure.wallet = wallet
    secure.close = AsyncMock()
    secure.place_limit_order = AsyncMock()
    secure.cancel_order = AsyncMock()
    secure.cancel_all = AsyncMock()
    return secure


def test_no_legacy_overload_headers_monkey_patch() -> None:
    assert not hasattr(client_module, "_patched_overload_headers")
    assert not hasattr(client_module, "_original_overload_headers")


@pytest.mark.parametrize(
    ("sig_type", "proxy_address", "expected_wallet", "expect_error"),
    [
        (0, "", DUMMY_SIGNER_ADDRESS, False),
        (0, DUMMY_PROXY_ADDRESS, DUMMY_SIGNER_ADDRESS, False),
        (1, "", None, True),
        (1, "   ", None, True),
        (1, DUMMY_PROXY_ADDRESS, DUMMY_PROXY_ADDRESS, False),
        (2, "", None, True),
        (2, DUMMY_PROXY_ADDRESS, DUMMY_PROXY_ADDRESS, False),
        (3, "", None, False),
        (3, DUMMY_DEPOSIT_WALLET, DUMMY_DEPOSIT_WALLET, False),
    ],
)
async def test_signature_type_and_funder_wallet_resolution(
    monkeypatch: pytest.MonkeyPatch,
    sig_type: int,
    proxy_address: str,
    expected_wallet: str | None,
    expect_error: bool,
) -> None:
    _configure_env(
        monkeypatch,
        proxy_address=proxy_address,
        signature_type=sig_type,
        api_key="cfg-key",
        api_secret="c2VjcmV0",
        api_passphrase="cfg-pass",
    )
    if expect_error:
        with pytest.raises(ValueError, match="POLYMARKET_PROXY_ADDRESS"):
            PolymarketClient()
        return

    async with PolymarketClient() as client:
        assert client.has_private_key is True
        assert client.address == DUMMY_SIGNER_ADDRESS
        assert client.wallet == expected_wallet
        assert client.has_credentials is True

        ws_auth = client.get_ws_auth()
        assert ws_auth is not None
        assert ws_auth.address == DUMMY_SIGNER_ADDRESS
        assert ws_auth.ws_auth_payload() == {
            "apiKey": "cfg-key",
            "secret": "c2VjcmV0",
            "passphrase": "cfg-pass",
        }


def test_unsupported_chain_id_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_env(monkeypatch)
    settings = reload_settings()
    settings.chain_id = 80002
    with pytest.raises(ValueError, match="chain_id"):
        PolymarketClient()


async def test_create_or_derive_api_key_populates_ws_auth(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_env(monkeypatch, signature_type=3, proxy_address="")
    secure = _make_mock_secure_client(wallet=DUMMY_DEPOSIT_WALLET)
    create_mock = AsyncMock(return_value=secure)
    monkeypatch.setattr(client_module.AsyncSecureClient, "create", create_mock)

    async with PolymarketClient() as client:
        assert client.has_private_key is True
        assert client.has_credentials is False
        assert client.get_ws_auth() is None

        creds = await client.create_or_derive_api_key()

        assert creds == ApiCredentials(
            api_key="derived-key",
            secret="c2VjcmV0",
            passphrase="derived-pass",
        )
        assert client.has_credentials is True
        assert client.wallet == DUMMY_DEPOSIT_WALLET

        ws_auth = client.get_ws_auth()
        assert ws_auth is not None
        assert ws_auth.ws_auth_payload() == {
            "apiKey": "derived-key",
            "secret": "c2VjcmV0",
            "passphrase": "derived-pass",
        }

        create_mock.assert_awaited_once_with(
            private_key=DUMMY_PRIVATE_KEY,
            wallet=None,
            environment=PRODUCTION,
            credentials=None,
        )

    secure.close.assert_awaited_once()


async def test_private_key_without_credentials_blocks_live_orders(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _configure_env(monkeypatch)
    create_mock = AsyncMock()
    monkeypatch.setattr(client_module.AsyncSecureClient, "create", create_mock)

    async with PolymarketClient() as client:
        assert client.has_private_key is True
        assert client.has_credentials is False

        with pytest.raises(ValueError, match="API credentials required"):
            await client.place_order(token_id=DUMMY_TOKEN_ID, side="BUY", price=0.5, size=10)
        with pytest.raises(ValueError, match="API credentials required"):
            await client.cancel_order("order-1")
        with pytest.raises(ValueError, match="API credentials required"):
            await client.cancel_all_orders()
        with pytest.raises(ValueError, match="API credentials required"):
            await client.get_orders()

    create_mock.assert_not_awaited()


async def test_place_order_accepted_and_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_env(
        monkeypatch,
        signature_type=2,
        proxy_address=DUMMY_PROXY_ADDRESS,
        api_key="cfg-key",
        api_secret="c2VjcmV0",
        api_passphrase="cfg-pass",
    )
    secure = _make_mock_secure_client(
        creds=ApiKeyCreds(key="cfg-key", secret="c2VjcmV0", passphrase="cfg-pass"),
        wallet=DUMMY_PROXY_ADDRESS,
    )
    secure.place_limit_order.side_effect = [
        AcceptedOrder(
            order_id="0x" + "cc" * 32,
            status="live",
            making_amount=Decimal("5.0"),
            taking_amount=Decimal("10.0"),
            trade_ids=("trade-1",),
            transactions_hashes=(),
        ),
        RejectedOrder(
            code="not_enough_balance",
            message="insufficient balance",
        ),
    ]
    create_mock = AsyncMock(return_value=secure)
    monkeypatch.setattr(client_module.AsyncSecureClient, "create", create_mock)

    async with PolymarketClient() as client:
        accepted = await client.place_order(
            token_id=DUMMY_TOKEN_ID,
            side="buy",
            price=0.5,
            size=10.0,
        )
        assert accepted["success"] is True
        assert accepted["orderID"] == "0x" + "cc" * 32
        assert accepted["status"] == "live"
        assert accepted["tradeIDs"] == ["trade-1"]

        rejected = await client.place_order(
            token_id=DUMMY_TOKEN_ID,
            side="SELL",
            price=0.6,
            size=5.0,
        )
        assert rejected == {
            "success": False,
            "errorMsg": "insufficient balance",
            "errorCode": "not_enough_balance",
        }

        with pytest.raises(ValueError, match="Invalid order side"):
            await client.place_order(token_id=DUMMY_TOKEN_ID, side="HOLD", price=0.5, size=1.0)

    # Authenticated SDK client is lazily created once and reused across calls.
    create_mock.assert_awaited_once()
    assert secure.place_limit_order.await_count == 2
    assert secure.place_limit_order.await_args_list[0].kwargs == {
        "token_id": DUMMY_TOKEN_ID,
        "price": 0.5,
        "size": 10.0,
        "side": "BUY",
    }
    assert secure.place_limit_order.await_args_list[1].kwargs == {
        "token_id": DUMMY_TOKEN_ID,
        "price": 0.6,
        "size": 5.0,
        "side": "SELL",
    }


async def test_cancel_order_and_cancel_all_orders(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_env(
        monkeypatch,
        signature_type=3,
        api_key="cfg-key",
        api_secret="c2VjcmV0",
        api_passphrase="cfg-pass",
    )
    secure = _make_mock_secure_client(
        creds=ApiKeyCreds(key="cfg-key", secret="c2VjcmV0", passphrase="cfg-pass")
    )
    secure.cancel_order.return_value = CancelOrdersResponse(
        canceled=("order-1",),
        not_canceled={},
    )
    secure.cancel_all.return_value = CancelOrdersResponse(
        canceled=("order-1", "order-2"),
        not_canceled={"order-3": "already matched"},
    )
    monkeypatch.setattr(client_module.AsyncSecureClient, "create", AsyncMock(return_value=secure))

    async with PolymarketClient() as client:
        single = await client.cancel_order("order-1")
        assert single == {"canceled": ["order-1"], "not_canceled": {}}

        all_res = await client.cancel_all_orders()
        assert all_res == {
            "canceled": ["order-1", "order-2"],
            "not_canceled": {"order-3": "already matched"},
        }

    secure.cancel_order.assert_awaited_once_with(order_id="order-1")
    secure.cancel_all.assert_awaited_once_with()


async def test_get_orders_iterates_sdk_paginator(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_env(
        monkeypatch,
        signature_type=0,
        api_key="cfg-key",
        api_secret="c2VjcmV0",
        api_passphrase="cfg-pass",
    )
    created_at = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
    sample_order = OpenOrder(
        id="order-99",
        market=DUMMY_CONDITION_ID,
        asset_id=DUMMY_TOKEN_ID,
        owner="owner-1",
        maker_address=DUMMY_SIGNER_ADDRESS,
        side="BUY",
        price=Decimal("0.42"),
        original_size=Decimal("25"),
        size_matched=Decimal("5"),
        outcome="Yes",
        order_type="GTC",
        status="LIVE",
        created_at=created_at,
    )

    class _FakePaginator:
        async def iter_items(self) -> AsyncIterator[OpenOrder]:
            yield sample_order

    secure = _make_mock_secure_client(
        creds=ApiKeyCreds(key="cfg-key", secret="c2VjcmV0", passphrase="cfg-pass"),
        wallet=DUMMY_SIGNER_ADDRESS,
    )
    secure.list_open_orders = MagicMock(return_value=_FakePaginator())
    monkeypatch.setattr(client_module.AsyncSecureClient, "create", AsyncMock(return_value=secure))

    async with PolymarketClient() as client:
        orders = await client.get_orders()

    assert orders == [
        {
            "id": "order-99",
            "market": DUMMY_CONDITION_ID,
            "asset_id": DUMMY_TOKEN_ID,
            "owner": "owner-1",
            "maker_address": DUMMY_SIGNER_ADDRESS,
            "side": "BUY",
            "price": "0.42",
            "original_size": "25",
            "size_matched": "5",
            "outcome": "Yes",
            "order_type": "GTC",
            "status": "LIVE",
            "associate_trades": [],
            "created_at": created_at.isoformat(),
            "expiration": None,
        }
    ]


async def test_public_clob_methods_without_wallet(monkeypatch: pytest.MonkeyPatch) -> None:
    _configure_env(monkeypatch, private_key="")
    book = OrderBook(
        market=DUMMY_CONDITION_ID,
        asset_id=DUMMY_TOKEN_ID,
        bids=(OrderBookLevel(price=Decimal("0.45"), size=Decimal("100")),),
        asks=(OrderBookLevel(price=Decimal("0.55"), size=Decimal("50")),),
        min_order_size=Decimal("5"),
        tick_size=Decimal("0.01"),
        neg_risk=False,
    )

    async with PolymarketClient() as client:
        public_mock = MagicMock()
        public_mock.get_order_book = AsyncMock(return_value=book)
        public_mock.get_order_books = AsyncMock(return_value=(book,))
        public_mock.get_midpoint = AsyncMock(return_value=Decimal("0.50"))
        public_mock.get_spread = AsyncMock(return_value=Decimal("0.10"))
        public_mock.close = AsyncMock()
        await client._clob.close()
        client._clob = public_mock

        single_book: dict[str, Any] = await client.get_orderbook(DUMMY_TOKEN_ID)
        assert single_book == {
            "asset_id": DUMMY_TOKEN_ID,
            "bids": [{"price": "0.45", "size": "100"}],
            "asks": [{"price": "0.55", "size": "50"}],
        }

        batch_books = await client.get_orderbooks([DUMMY_TOKEN_ID])
        assert batch_books == [single_book]
        assert await client.get_orderbooks([]) == []

        assert await client.get_midpoint(DUMMY_TOKEN_ID) == 0.5
        assert await client.get_spread(DUMMY_TOKEN_ID) == {"spread": "0.10"}

    public_mock.close.assert_awaited_once()
