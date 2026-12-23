"""Offline execution tests using venue-shaped user events."""

import asyncio
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from polybot.models.market import Market
from polybot.models.messages import EventType, Signal, SignalAction
from polybot.models.order import Order, OrderSide, OrderStatus
from polybot.models.position import Position, PositionSide, PositionStatus
from polybot.models.trade import Trade
from polybot.risk.manager import RiskManager
from polybot.services.executor import ExecutorService


class MemoryState:
    def __init__(self) -> None:
        self.orders = {}
        self.trades = {}
        self.positions = {}

    async def get_market(self, market_id: str) -> Market:
        return Market(id=market_id, question="?", outcome_yes_token="yes", outcome_no_token="token")

    async def get_order(self, order_id: str) -> Order | None:
        return self.orders.get(order_id)

    async def get_trade(self, trade_id: str) -> Trade | None:
        return self.trades.get(trade_id)

    async def save_order(self, order: Order) -> None:
        self.orders[order.id] = order.model_copy(deep=True)

    async def save_trade(self, trade: Trade) -> None:
        self.trades[trade.id] = trade.model_copy(deep=True)

    async def save_position(self, position: Position) -> int:
        position_id = position.id or len(self.positions) + 1
        stored = position.model_copy(deep=True)
        stored.id = position_id
        self.positions[position_id] = stored
        return position_id

    async def save_trade_and_position(self, trade: Trade, position: Position) -> int | None:
        if trade.id in self.trades:
            return None
        await self.save_trade(trade)
        return await self.save_position(position)


@pytest.fixture
def executor() -> ExecutorService:
    executor = ExecutorService()
    executor._state_client = MemoryState()
    executor._risk_manager = RiskManager()
    executor._risk_manager.register_venue("polymarket")
    executor._publish_event = AsyncMock()
    return executor


def order(order_id: str = "order-1", side: OrderSide = OrderSide.BUY) -> Order:
    return Order(
        id=order_id,
        market_id="market",
        token_id="token",
        side=side,
        price=0.5,
        size=10,
        strategy="momentum",
        status=OrderStatus.OPEN,
    )


def trade(
    trade_id: str = "trade-1", side: OrderSide = OrderSide.SELL, size: float = 2, fee: float = 0.01
) -> Trade:
    return Trade(
        id=trade_id,
        order_id="order-1",
        market_id="market",
        token_id="token",
        side=side,
        price=0.6,
        size=size,
        notional=0.6 * size,
        fee=fee,
        strategy="momentum",
    )


def event(**updates: Any) -> dict[str, Any]:
    data = {
        "event_type": "trade",
        "type": "TRADE",
        "id": "venue-trade",
        "taker_order_id": "order-1",
        "market": "market",
        "asset_id": "token",
        "side": "BUY",
        "size": "2",
        "price": "0.5",
        "status": "CONFIRMED",
        "trader_side": "TAKER",
        "maker_orders": [],
    }
    return data | updates


async def test_partial_sell_retains_position_and_records_net_pnl_once(
    executor: ExecutorService,
) -> None:
    position = Position(
        id=1,
        market_id="market",
        token_id="token",
        side="YES",
        size=10,
        entry_price=0.4,
        strategy="momentum",
    )
    executor._open_positions["market:token"] = position
    await executor._update_position(trade())
    remaining = executor._open_positions["market:token"]
    assert remaining.size == 8
    assert remaining.status == PositionStatus.OPEN
    assert remaining.realized_pnl == pytest.approx(0.39)
    assert executor._state_client.positions[1].size == 8
    risk = executor._risk_manager.get_risk_status()
    assert risk["unrealized_pnl"] == pytest.approx(1.60)
    # Daily PnL includes both the realized sale and the remaining eight shares.
    assert risk["daily_pnl"] == pytest.approx(0.39 + 1.60)
    assert not any(
        call.args[0] == EventType.POSITION_CLOSED
        for call in executor._publish_event.await_args_list
    )
    await executor._update_position(trade("trade-2", size=8, fee=0.02))
    assert "market:token" not in executor._open_positions
    assert executor._state_client.positions[1].realized_pnl == pytest.approx(1.97)
    assert executor._risk_manager.get_risk_status()["daily_pnl"] == pytest.approx(1.97)


async def test_wire_event_uses_persisted_order_after_terminal_update(
    executor: ExecutorService,
) -> None:
    original = order()
    executor._pending_orders[original.id] = original
    await executor._state_client.save_order(original)
    await executor._process_order_update(
        {"id": original.id, "type": "UPDATE", "size_matched": "10"}
    )
    assert not executor._pending_orders
    await executor._process_trade_update(event())
    position = executor._open_positions["market:token"]
    assert position.size == 2
    assert position.strategy == "momentum"
    assert position.id is not None


async def test_trade_status_updates_and_duplicates_apply_once(executor: ExecutorService) -> None:
    await executor._state_client.save_order(order())
    for status in ("MATCHED", "MINED", "RETRYING", "FAILED"):
        await executor._process_trade_update(event(status=status))
    assert not executor._open_positions
    await executor._process_trade_update(event())
    await executor._process_trade_update(event())
    assert executor._open_positions["market:token"].size == 2
    assert len(executor._state_client.trades) == 1


async def test_maker_uses_own_leg_not_counterparty_total(executor: ExecutorService) -> None:
    await executor._state_client.save_order(order("maker-1"))
    await executor._process_trade_update(
        event(
            trader_side="MAKER",
            taker_order_id="someone-else",
            side="SELL",
            size="20",
            maker_orders=[
                {
                    "order_id": "maker-1",
                    "asset_id": "token",
                    "side": "BUY",
                    "price": "0.4",
                    "matched_amount": "2",
                },
                {
                    "order_id": "other-maker",
                    "asset_id": "token",
                    "side": "BUY",
                    "price": "0.4",
                    "matched_amount": "18",
                },
            ],
        )
    )
    assert executor._open_positions["market:token"].size == 2
    assert executor._open_positions["market:token"].entry_price == 0.4


@pytest.mark.parametrize("accepted", [True, False])
async def test_cancel_only_removes_confirmed_cancellations(
    executor: ExecutorService, accepted: bool
) -> None:
    original = order()
    executor._pending_orders[original.id] = original
    executor._client = MagicMock()
    executor._client.cancel_order = AsyncMock(
        return_value={
            "canceled": [original.id] if accepted else [],
            "not_canceled": {} if accepted else {original.id: "already matched"},
        }
    )
    assert await executor.cancel_order(original.id) is accepted
    assert (original.id in executor._pending_orders) is not accepted
    if accepted:
        await executor._process_trade_update(event())
        assert executor._open_positions["market:token"].strategy == "momentum"


async def test_stale_order_cancelled_once(
    executor: ExecutorService, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = order()
    original.created_at = datetime.utcnow() - timedelta(hours=2)
    executor._pending_orders[original.id] = original
    executor._client = MagicMock()
    executor._client.cancel_order = AsyncMock(return_value={"canceled": [original.id]})
    iterations = 0

    async def tick(_: Any) -> None:
        nonlocal iterations
        iterations += 1
        if iterations == 2:
            executor._running = False

    monkeypatch.setattr("polybot.services.executor.asyncio.sleep", tick)
    executor._running = True
    await executor._monitor_orders()
    executor._client.cancel_order.assert_awaited_once_with(original.id)


async def test_concurrent_duplicate_notifications_apply_once(executor: ExecutorService) -> None:
    await executor._state_client.save_order(order())
    await asyncio.gather(*(executor._process_trade_update(event()) for _ in range(5)))
    assert executor._open_positions["market:token"].size == 2
    assert len(executor._state_client.trades) == 1


async def test_two_own_maker_orders_share_trade_id_without_losing_a_leg(
    executor: ExecutorService,
) -> None:
    for name in ("maker-1", "maker-2"):
        await executor._state_client.save_order(order(name))
    await executor._process_trade_update(
        event(
            trader_side="MAKER",
            taker_order_id="other",
            side="SELL",
            size="5",
            maker_orders=[
                {
                    "order_id": "maker-1",
                    "asset_id": "token",
                    "side": "BUY",
                    "price": "0.4",
                    "matched_amount": "2",
                },
                {
                    "order_id": "maker-2",
                    "asset_id": "token",
                    "side": "BUY",
                    "price": "0.5",
                    "matched_amount": "3",
                },
            ],
        )
    )
    assert executor._open_positions["market:token"].size == 5
    assert executor._open_positions["market:token"].entry_price == pytest.approx(0.46)
    assert len(executor._state_client.positions) == 1
    assert len(executor._state_client.trades) == 2


async def test_database_failure_does_not_mutate_position_or_risk(executor: ExecutorService) -> None:
    executor._open_positions["market:token"] = Position(
        id=1,
        market_id="market",
        token_id="token",
        side="YES",
        size=10,
        entry_price=0.4,
    )
    executor._state_client.save_trade_and_position = AsyncMock(side_effect=RuntimeError("offline"))
    with pytest.raises(RuntimeError, match="offline"):
        await executor._update_position(trade())
    assert executor._open_positions["market:token"].size == 10
    assert executor._risk_manager.get_risk_status()["daily_pnl"] == 0
    executor._publish_event.assert_not_awaited()


@pytest.mark.parametrize("size", [11, 0, -1, float("nan"), float("inf")])
async def test_invalid_sell_never_discards_excess_or_mutates_state(
    executor: ExecutorService, size: float
) -> None:
    executor._open_positions["market:token"] = Position(
        id=1,
        market_id="market",
        token_id="token",
        side="YES",
        size=10,
        entry_price=0.4,
    )
    with pytest.raises(ValueError):
        await executor._update_position(trade(size=size))
    assert executor._open_positions["market:token"].size == 10
    assert not executor._state_client.trades


async def test_fractional_sell_reaches_zero_without_float_dust(executor: ExecutorService) -> None:
    executor._open_positions["market:token"] = Position(
        id=1,
        market_id="market",
        token_id="token",
        side="YES",
        size=0.3,
        entry_price=0.4,
    )
    await executor._update_position(trade(size=0.1, fee=0))
    assert executor._open_positions["market:token"].size == 0.2
    await executor._update_position(trade("trade-2", size=0.2, fee=0))
    assert not executor._open_positions


async def test_out_of_order_order_updates_do_not_reduce_filled_size(
    executor: ExecutorService,
) -> None:
    original = order()
    executor._pending_orders[original.id] = original
    for size in ("3", "2"):
        await executor._process_order_update(
            {"id": original.id, "type": "UPDATE", "size_matched": size}
        )
    current = executor._pending_orders[original.id]
    assert current.filled_size == 3
    assert current.status == OrderStatus.MATCHED


async def test_cancel_failure_preserves_pending_order(executor: ExecutorService) -> None:
    original = order()
    executor._pending_orders[original.id] = original
    executor._client = MagicMock()
    executor._client.cancel_order = AsyncMock(side_effect=ConnectionError("offline"))
    assert await executor.cancel_order(original.id) is False
    assert executor._pending_orders[original.id].status == OrderStatus.OPEN


async def test_cancel_all_only_removes_successful_cancellations(executor: ExecutorService) -> None:
    for name in ("cancelled", "matched"):
        executor._pending_orders[name] = order(name)
    executor._client = MagicMock()
    executor._client.cancel_all_orders = AsyncMock(
        return_value={
            "canceled": ["cancelled"],
            "not_canceled": {"matched": "already matched"},
        }
    )
    assert await executor.cancel_all_orders() is False
    assert set(executor._pending_orders) == {"matched"}
    assert executor._state_client.orders["cancelled"].status == OrderStatus.CANCELLED


async def test_new_market_is_subscribed_before_order_and_fast_fill_is_attributed(
    executor: ExecutorService,
) -> None:
    executor._client = MagicMock()
    executor._client.has_private_key = True
    executor._ws_manager = MagicMock()
    executor._ws_manager.subscribe_user = AsyncMock()
    fills = []

    async def place(**_: Any) -> dict[str, str]:
        executor._ws_manager.subscribe_user.assert_awaited_once_with(
            ["market"], wait_connected=True
        )
        fills.append(asyncio.create_task(executor._process_trade_update(event())))
        await asyncio.sleep(0)
        assert not fills[0].done()
        return {"orderID": "order-1"}

    executor._client.place_order = AsyncMock(side_effect=place)
    result = await executor._place_order(
        Signal(
            strategy="momentum",
            market_id="market",
            token_id="token",
            action=SignalAction.BUY,
            price=0.5,
            size=10,
        )
    )
    assert result["success"]
    await asyncio.gather(*fills)
    assert executor._open_positions["market:token"].strategy == "momentum"


async def test_buy_fee_is_recorded_once_and_position_id_is_reused(
    executor: ExecutorService,
) -> None:
    await executor._update_position(trade(side=OrderSide.BUY, fee=0.01))
    await executor._update_position(trade("trade-2", side=OrderSide.BUY, fee=0.02))
    assert len(executor._state_client.positions) == 1
    assert executor._open_positions["market:token"].size == 4
    assert executor._open_positions["market:token"].realized_pnl == pytest.approx(-0.03)
    assert executor._risk_manager.get_risk_status()["daily_pnl"] == pytest.approx(-0.03)


@pytest.mark.parametrize(
    "field,value", [("market", "other"), ("asset_id", "other"), ("side", "SELL")]
)
async def test_trade_identity_mismatch_does_not_change_positions(
    executor: ExecutorService, field: str, value: str
) -> None:
    await executor._state_client.save_order(order())
    with pytest.raises(ValueError, match="match"):
        await executor._process_trade_update(event(**{field: value}))
    assert not executor._state_client.trades
    assert not executor._open_positions


async def test_unrelated_account_order_is_not_imported(executor: ExecutorService) -> None:
    await executor._process_trade_update(event(taker_order_id="unknown"))
    assert not executor._state_client.trades
    assert not executor._open_positions


@pytest.mark.parametrize("rest_first", [True, False])
async def test_cancellation_retains_final_matched_size(
    executor: ExecutorService, rest_first: bool
) -> None:
    original = order()
    executor._pending_orders["order-1"] = original
    if rest_first:
        executor._client = MagicMock()
        executor._client.cancel_order = AsyncMock(return_value={"canceled": ["order-1"]})
        assert await executor.cancel_order("order-1")
    await executor._process_order_update(
        {"id": "order-1", "type": "CANCELLATION", "size_matched": "2.5"}
    )
    await executor._process_order_update({"id": "order-1", "type": "UPDATE", "size_matched": "1"})
    saved = executor._state_client.orders["order-1"]
    assert saved.filled_size == 2.5
    assert saved.status == OrderStatus.CANCELLED
    assert not executor._pending_orders
    executor._publish_event.assert_awaited_once()


async def test_missing_role_matches_known_order_id(executor: ExecutorService) -> None:
    await executor._state_client.save_order(order())
    await executor._process_trade_update(event(trader_side=None))
    assert executor._open_positions["market:token"].size == 2


async def test_acknowledged_order_is_not_failed_when_publish_fails(
    executor: ExecutorService,
) -> None:
    executor._client = MagicMock()
    executor._client.place_order = AsyncMock(return_value={"orderID": "accepted"})
    executor._publish_event.side_effect = RuntimeError("publisher disconnected")
    result = await executor._place_order(
        Signal(
            strategy="momentum",
            market_id="market",
            token_id="token",
            action=SignalAction.BUY,
            price=0.5,
            size=10,
        )
    )
    assert result["success"]
    assert executor._pending_orders["accepted"].status == OrderStatus.OPEN
    assert executor._state_client.orders["accepted"].status == OrderStatus.OPEN


async def test_rejected_order_does_not_create_pending_entry(executor: ExecutorService) -> None:
    executor._client = MagicMock()
    executor._client.place_order = AsyncMock(
        return_value={"success": False, "errorMsg": "rejected"}
    )
    result = await executor._place_order(
        Signal(
            strategy="momentum",
            market_id="market",
            token_id="token",
            action=SignalAction.BUY,
            price=0.5,
            size=10,
        )
    )
    assert not result["success"]
    assert not executor._pending_orders


async def test_shutdown_drains_received_fill(executor: ExecutorService) -> None:
    await executor._state_client.save_order(order())
    executor._handle_trade_update(event())
    await executor._on_stop()
    assert executor._open_positions["market:token"].size == 2


async def test_disconnected_subscription_prevents_submission(executor: ExecutorService) -> None:
    executor._client = MagicMock(has_private_key=True)
    executor._client.place_order = AsyncMock()
    executor._ws_manager = MagicMock()
    executor._ws_manager.subscribe_user = AsyncMock(side_effect=TimeoutError("disconnected"))
    result = await executor._place_order(
        Signal(
            strategy="momentum",
            market_id="market",
            token_id="token",
            action=SignalAction.BUY,
            price=0.5,
            size=10,
        )
    )
    assert not result["success"]
    executor._client.place_order.assert_not_awaited()
    assert not executor._pending_orders


async def test_failed_notification_does_not_skip_next_maker_leg(executor: ExecutorService) -> None:
    for name in ("one", "two"):
        await executor._state_client.save_order(order(name))
    executor._publish_event.side_effect = RuntimeError("offline")
    legs = [
        {
            "order_id": name,
            "asset_id": "token",
            "side": "BUY",
            "price": "0.5",
            "matched_amount": "1",
        }
        for name in ("one", "two")
    ]
    await executor._process_trade_update(
        event(trader_side=None, taker_order_id="other", maker_orders=legs)
    )
    assert executor._open_positions["market:token"].size == 2
    assert all(t.is_maker for t in executor._state_client.trades.values())


async def test_partial_position_restores_mark_and_exposure(executor: ExecutorService) -> None:
    position = Position(
        id=1,
        market_id="market",
        token_id="token",
        side="NO",
        size=8,
        entry_price=0.4,
        current_price=0.6,
        unrealized_pnl=1.6,
        realized_pnl=0.39,
    )
    executor._state_client.get_open_positions = AsyncMock(return_value=[position])
    await executor._load_positions()
    risk = executor._risk_manager.get_risk_status()
    assert risk["unrealized_pnl"] == pytest.approx(1.6)
    assert risk["total_exposure_usd"] == pytest.approx(4.8)
    assert risk["net_delta"] == 8


@pytest.mark.parametrize(("token", "outcome"), [("yes", "YES"), ("token", "NO"), ("other", None)])
async def test_buy_records_token_outcome(
    executor: ExecutorService, token: str, outcome: str | None
) -> None:
    fill = trade(side=OrderSide.BUY)
    fill.token_id = token
    await executor._update_position(fill)
    position = executor._state_client.positions[1]
    assert position.direction is PositionSide.LONG
    assert position.outcome == outcome
