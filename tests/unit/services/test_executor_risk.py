"""The executor keeps the risk manager's open-order count in step with its pending orders."""

from polybot.config import RiskConfig, Settings
from polybot.models.messages import Signal, SignalAction
from polybot.models.order import Order, OrderSide, OrderStatus, OrderType
from polybot.risk.manager import RiskManager
from polybot.services.executor import ExecutorService


def _order(order_id: str) -> Order:
    return Order(
        id=order_id,
        market_id="m1",
        token_id="t1",
        side=OrderSide.BUY,
        price=0.5,
        size=10,
        order_type=OrderType.GTC,
        status=OrderStatus.OPEN,
    )


def _signal() -> Signal:
    return Signal(
        strategy="test",
        market_id="m2",
        token_id="t2",
        action=SignalAction.BUY,
        price=0.5,
        size=10,
        reason="test",
        confidence=0.9,
    )


def test_max_open_orders_rejects_signal_after_limit() -> None:
    executor = ExecutorService()
    executor._risk_manager = RiskManager(Settings(risk=RiskConfig(max_open_orders=2)))
    executor._risk_manager.register_venue("polymarket")

    executor._pending_orders = {"o1": _order("o1")}
    assert executor._validate_risk(_signal()) is True

    executor._pending_orders["o2"] = _order("o2")
    assert executor._validate_risk(_signal()) is False

    executor._pending_orders.pop("o1")
    assert executor._validate_risk(_signal()) is True
