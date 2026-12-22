"""NNG client for executor orders and shadow data."""

import logging
import math
import uuid
from typing import Any

from polybot.config import get_settings
from polybot.core.nng import NNGRequester
from polybot.db.state_client import StateClient
from polybot.models.messages import CancelRequest, CloseRequest, OrderRequest, Signal, SignalAction

logger = logging.getLogger(__name__)


class ExecutorClient:
    """Client for the executor service.

    Uses NNG REQ/REP pattern to query shadow data from the executor.
    """

    def __init__(self) -> None:
        """Initialize the client."""
        self._settings = get_settings()
        self._requester: NNGRequester | None = None
        self._connected = False

    async def connect(self) -> None:
        """Connect to the executor service."""
        if self._connected:
            return

        self._requester = NNGRequester(self._settings.nng.executor_address)
        await self._requester.open()
        self._connected = True
        logger.info("Executor client connected")

    async def close(self) -> None:
        """Close the connection."""
        if self._requester:
            await self._requester.close()
            self._requester = None
            self._connected = False

    async def _query(self, request: dict[str, Any]) -> Any:
        """Execute a query against the executor service."""
        if not self._connected or not self._requester:
            await self.connect()

        try:
            response = await self._requester.request(request)

            if not response.get("success"):
                error = response.get("error", "Unknown error")
                raise RuntimeError(f"Executor query failed: {error}")

            return response.get("data", response)

        except Exception as e:
            logger.error(f"Executor query error: {e}")
            raise

    async def submit_order(
        self,
        market_id: str,
        side: str,
        action: str,
        size: float,
        price: float | None,
        reason: str,
        source: str,
        confidence: float = 1.0,
        *,
        shadow: bool = False,
    ) -> dict[str, Any]:
        """Resolve the outcome token and convert MCP dollars to executor shares."""
        if side not in ("YES", "NO") or action not in ("BUY", "SELL"):
            raise ValueError("Invalid outcome or action")
        if not math.isfinite(size) or size <= 0:
            raise ValueError("Invalid order size")
        state = StateClient()
        try:
            market = await state.get_market(market_id)
        finally:
            await state.close()
        if not market:
            raise ValueError("Market not found")
        token = market.outcome_yes_token if side == "YES" else market.outcome_no_token
        if price is None:
            price = market.yes_price if side == "YES" else market.no_price
        if not token or price is None or not 0 < price < 1:
            raise ValueError("Missing outcome token or invalid price")
        signal = Signal(
            strategy="mcp_agent",
            market_id=market_id,
            token_id=token,
            action=SignalAction(action),
            size=size / price,
            price=price,
            reason=reason,
            confidence=confidence,
            metadata={"source": source},
        )
        request = OrderRequest(request_id=str(uuid.uuid4()), signal=signal.to_dict())
        if shadow:
            request.type = "shadow_order_req"
        return await self._query(request.to_dict())

    async def cancel_order(self, order_id: str) -> dict[str, Any]:
        """Cancel a pending MCP order."""
        return await self._query(CancelRequest(order_id=order_id).model_dump())

    async def close_position(
        self, position_id: str, reason: str, *, shadow: bool = False
    ) -> dict[str, Any]:
        """Close an MCP position in the selected ledger."""
        request = CloseRequest(position_id=position_id, reason=reason, shadow=shadow)
        return await self._query(request.model_dump())

    async def get_shadow_summary(self) -> dict[str, Any]:
        """Get shadow trading summary."""
        return await self._query({"type": "shadow_summary"})

    async def get_shadow_stats(self, strategy: str | None = None) -> dict[str, Any]:
        """Get shadow trading statistics."""
        return await self._query({"type": "shadow_stats", "strategy": strategy})

    async def get_shadow_positions(self, strategy: str | None = None) -> list[dict[str, Any]]:
        """Get shadow positions."""
        return await self._query({"type": "shadow_positions", "strategy": strategy})

    async def get_shadow_trades(
        self, strategy: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        """Get shadow trade history."""
        return await self._query({"type": "shadow_trades", "strategy": strategy, "limit": limit})

    async def reset_shadow(self, strategy: str | None = None) -> None:
        """Reset shadow tracking data."""
        await self._query({"type": "shadow_reset", "strategy": strategy})


# Module-level client instance for dependency injection
_client: ExecutorClient | None = None


async def get_executor_client() -> ExecutorClient:
    """Get or create the executor client singleton."""
    global _client
    if _client is None:
        _client = ExecutorClient()
        await _client.connect()
    return _client
