"""The executor must fail closed: anything other than an explicit live flag is shadow."""

from typing import Any

import pytest

from polybot.services import executor as executor_module
from polybot.services.executor import ExecutorService


class FakeStateClient:
    def __init__(self, config: dict[str, Any] | None = None, error: bool = False) -> None:
        self.config = config
        self.error = error
        self.calls = 0

    async def get_strategy_config(self, name: str) -> dict[str, Any] | None:
        self.calls += 1
        if self.error:
            raise ConnectionError("state service unreachable")
        return self.config


@pytest.fixture
def executor() -> ExecutorService:
    return ExecutorService()


async def test_missing_config_is_shadow(executor: ExecutorService) -> None:
    executor._state_client = FakeStateClient(config=None)  # type: ignore[assignment]
    assert await executor._is_shadow_mode("arbitrage") is True


async def test_config_without_shadow_key_is_shadow(executor: ExecutorService) -> None:
    executor._state_client = FakeStateClient(config={"enabled": True})  # type: ignore[assignment]
    assert await executor._is_shadow_mode("arbitrage") is True


async def test_state_error_is_shadow(executor: ExecutorService) -> None:
    executor._state_client = FakeStateClient(error=True)  # type: ignore[assignment]
    assert await executor._is_shadow_mode("arbitrage") is True


async def test_no_state_client_is_shadow(executor: ExecutorService) -> None:
    executor._state_client = None
    assert await executor._is_shadow_mode("arbitrage") is True


async def test_explicit_live_flag_is_live(executor: ExecutorService) -> None:
    executor._state_client = FakeStateClient(config={"shadow": False})  # type: ignore[assignment]
    assert await executor._is_shadow_mode("arbitrage") is False


async def test_cache_expires_so_toggling_back_to_shadow_takes_effect(
    executor: ExecutorService, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = FakeStateClient(config={"shadow": False})
    executor._state_client = state  # type: ignore[assignment]
    clock = [1000.0]
    monkeypatch.setattr(executor_module.time, "monotonic", lambda: clock[0])

    assert await executor._is_shadow_mode("arbitrage") is False
    state.config = {"shadow": True}

    # Within the TTL the cached value is used.
    assert await executor._is_shadow_mode("arbitrage") is False
    assert state.calls == 1

    # After the TTL the new value is read.
    clock[0] += executor_module.SHADOW_CACHE_TTL_SEC + 0.1
    assert await executor._is_shadow_mode("arbitrage") is True
    assert state.calls == 2


@pytest.mark.parametrize(("rate", "fee"), [(0.04, 0.025), (0.0, 0.0)])
async def test_shadow_fill_uses_market_tick_and_fee_schedule(
    executor: ExecutorService, rate: float, fee: float
) -> None:
    from unittest.mock import AsyncMock

    from polybot.core.shadow_tracker import ShadowPositionTracker
    from polybot.db.state_client import StateClient
    from polybot.models.market import Market
    from polybot.models.messages import Signal, SignalAction
    from polybot.services.state import StateService

    state = AsyncMock()
    state.get_strategy_config.return_value = {"shadow": True}
    market = Market(
        id="m",
        question="Test?",
        outcome_yes_token="yes",
        outcome_no_token="no",
        tick_size=0.01,
        fee_rate=rate,
        fee_exponent=2,
    )
    client = StateClient()
    service = StateService()
    stored = service._dict_to_market(client._market_to_dict(market))
    state.get_market.return_value = client._dict_to_market(service._market_to_dict(stored))
    executor._state_client = state
    executor._shadow_tracker = ShadowPositionTracker()
    await executor._execute_signal(
        Signal(
            strategy="alpha",
            market_id="m",
            token_id="yes",
            action=SignalAction.BUY,
            price=0.45,
            size=10,
            bid=0.4,
            ask=0.5,
        )
    )
    trade = executor._shadow_tracker.get_trades()[0]
    assert trade["simulated_fill_price"] == 0.5
    assert trade["fee"] == pytest.approx(fee)
