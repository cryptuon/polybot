"""The executor authenticates user updates without enabling read-only trading."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from polybot.core.auth import ApiCredentials, L2Auth
from polybot.models.order import Order, OrderSide
from polybot.models.position import Position
from polybot.services import executor as module
from polybot.services.executor import ExecutorService


@pytest.mark.parametrize("wallet,credentials", [(False, False), (True, False), (True, True)])
async def test_startup_subscribes_open_orders_and_positions(
    monkeypatch: pytest.MonkeyPatch, wallet: bool, credentials: bool
) -> None:
    client = MagicMock()
    client.has_private_key = wallet
    client.has_credentials = credentials
    client.create_or_derive_api_key = AsyncMock()
    auth = L2Auth(ApiCredentials("key", "c2VjcmV0", "pass"), "address")
    client.get_ws_auth.return_value = auth if wallet else None
    monkeypatch.setattr(module, "PolymarketClient", MagicMock(return_value=client))
    state = MagicMock()
    state.get_open_orders = AsyncMock(
        return_value=[
            Order(
                id="o",
                market_id="order-market",
                token_id="t",
                side=OrderSide.BUY,
                size=5,
                price=0.5,
            )
        ]
    )
    state.get_open_positions = AsyncMock(
        return_value=[
            Position(
                id=1,
                market_id="position-market",
                token_id="t2",
                side="YES",
                size=1,
                entry_price=0.5,
            )
        ]
    )
    monkeypatch.setattr(module, "get_state_client", AsyncMock(return_value=state))
    monkeypatch.setattr(module, "get_strategy_logs_client", AsyncMock(return_value=None))
    monkeypatch.setattr(module, "NNGPuller", MagicMock(return_value=AsyncMock()))
    monkeypatch.setattr(module, "NNGReplier", MagicMock(return_value=AsyncMock()))
    ws = MagicMock()
    ws.subscribe_user = AsyncMock()
    ws_factory = MagicMock(return_value=ws)
    monkeypatch.setattr(module, "WebSocketManager", ws_factory)
    executor = ExecutorService()
    executor._risk_manager = MagicMock()
    await executor._on_start()
    ws_factory.assert_called_once_with(l2_auth=auth if wallet else None)
    if wallet:
        ws.subscribe_user.assert_awaited_once_with(["order-market", "position-market"])
        assert "o" in executor._pending_orders
        assert client.create_or_derive_api_key.await_count == (not credentials)
    else:
        ws.subscribe_user.assert_not_awaited()
        client.get_ws_auth.assert_not_called()
        client.create_or_derive_api_key.assert_not_awaited()
