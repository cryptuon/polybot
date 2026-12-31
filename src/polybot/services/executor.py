"""Order executor service.

Responsible for:
- Receiving trading signals from strategies
- Validating orders against risk limits
- Executing orders via CLOB API
- Managing order lifecycle
- Position management
"""

import asyncio
import logging
import time
import uuid
from collections.abc import Coroutine
from decimal import Decimal
from typing import Any

from polybot.config import Settings
from polybot.core.client import PolymarketClient
from polybot.core.nng import NNGPuller, NNGReplier
from polybot.core.shadow_tracker import ShadowPositionTracker, get_shadow_tracker
from polybot.core.websocket import EventType as WSEventType
from polybot.core.websocket import WebSocketManager, start_with_retry
from polybot.db.state_client import StateClient, get_state_client
from polybot.db.strategy_logs_client import StrategyLogsClient, get_strategy_logs_client
from polybot.models.messages import (
    CancelRequest,
    CloseRequest,
    EventType,
    OrderResponse,
    Signal,
    SignalAction,
)
from polybot.models.order import Order, OrderSide, OrderStatus, OrderType
from polybot.models.position import Position, PositionStatus
from polybot.models.trade import Trade
from polybot.risk import AssetClass, RiskManager, VenuePosition, get_risk_manager
from polybot.services.base import BaseService
from polybot.tracing import span
from polybot.utils.time import utcnow

logger = logging.getLogger(__name__)


# How long a strategy's shadow/live flag is cached before re-reading it.
SHADOW_CACHE_TTL_SEC = 5.0


class ExecutorService(BaseService):
    """Order execution service.

    Receives signals, validates risk, executes orders, and manages positions.
    """

    name = "executor"

    def __init__(self, settings: Settings | None = None) -> None:
        super().__init__(settings)

        self._client: PolymarketClient | None = None
        self._ws_manager: WebSocketManager | None = None

        self._signal_puller: NNGPuller | None = None
        self._request_replier: NNGReplier | None = None

        self._state_client: StateClient | None = None
        self._logs_client: StrategyLogsClient | None = None

        # Order tracking
        self._pending_orders: dict[str, Order] = {}
        self._open_positions: dict[str, Position] = {}
        self._order_lock = asyncio.Lock()
        self._fill_lock = asyncio.Lock()
        self._user_tasks: set[asyncio.Task[None]] = set()

        # Risk manager - unified cross-venue risk layer
        self._risk_manager: RiskManager = get_risk_manager()

        # Shadow mode cache: strategy_name -> (is_shadow, fetched_at monotonic).
        # Entries expire after SHADOW_CACHE_TTL_SEC so that toggling a strategy
        # back into shadow mode takes effect without restarting the executor.
        self._shadow_mode_cache: dict[str, tuple[bool, float]] = {}

        # Shadow position tracker for paper trading analysis
        self._shadow_tracker: ShadowPositionTracker = get_shadow_tracker()

    async def _on_start(self) -> None:
        """Initialize executor resources."""
        # Initialize API client
        self._client = PolymarketClient()

        # Ensure L2 credentials when a wallet is configured. Without a private
        # key the executor still runs, but only shadow (paper) signals can be
        # filled; live orders are rejected by PolymarketClient.place_order.
        if not self._client.has_private_key:
            self._logger.warning(
                "No POLYMARKET_PRIVATE_KEY configured: live trading disabled, "
                "shadow (paper) trading only"
            )
        elif not self._client.has_credentials:
            self._logger.info("Creating API credentials...")
            await self._client.create_or_derive_api_key()

        # Initialize state client (queries state service via NNG)
        self._state_client = await get_state_client()

        # Initialize strategy logs client for execution logging
        try:
            self._logs_client = await get_strategy_logs_client()
            self._logger.info("Connected to strategy logs service")
        except Exception as e:
            self._logger.warning(f"Failed to connect to strategy logs service: {e}")
            self._logs_client = None

        # Initialize NNG sockets
        self._signal_puller = NNGPuller(self._settings.nng.signals_address)
        await self._signal_puller.open()

        self._request_replier = NNGReplier(self._settings.nng.executor_address)
        await self._request_replier.open()

        # Initialize WebSocket for order updates
        auth = self._client.get_ws_auth() if self._client.has_private_key else None
        self._ws_manager = WebSocketManager(l2_auth=auth)
        self._ws_manager.on_event(WSEventType.ORDER, self._handle_order_update)
        self._ws_manager.on_event(WSEventType.TRADE, self._handle_trade_update)

        # Load open positions
        await self._load_positions()
        if auth:
            orders = await self._state_client.get_open_orders()
            self._pending_orders = {order.id: order for order in orders if order.id}
            markets = {order.market_id for order in orders}
            markets.update(position.market_id for position in self._open_positions.values())
            await self._ws_manager.subscribe_user(sorted(markets))

    async def _on_stop(self) -> None:
        """Cleanup executor resources."""
        if self._ws_manager:
            await self._ws_manager.stop()

        # Drain already received updates, but don't block shutdown on an offline state service.
        if self._user_tasks:
            _, pending = await asyncio.wait(self._user_tasks, timeout=10)
            if pending:
                self._logger.error(
                    "Shutdown timed out with %d unfinished user updates", len(pending)
                )
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)

        if self._signal_puller:
            await self._signal_puller.close()

        if self._request_replier:
            await self._request_replier.close()

        if self._client:
            await self._client.close()

    async def _run(self) -> None:
        """Main executor loop."""
        # Start WebSocket for order updates. The connection is opened by start(), so an
        # unreachable venue would raise here; the task retries with backoff and the
        # executor keeps handling signals and requests while it does.
        if self._ws_manager:
            self.create_task(start_with_retry(self._ws_manager, log=self._logger))

        # Start signal processing
        signal_task = self.create_task(self._process_signals())

        # Start request handling
        request_task = self.create_task(self._handle_requests())

        # Start order monitoring
        monitor_task = self.create_task(self._monitor_orders())

        await asyncio.gather(signal_task, request_task, monitor_task, return_exceptions=True)

    async def _load_positions(self) -> None:
        """Load open positions from database and sync with RiskManager."""
        if not self._state_client:
            return

        positions = await self._state_client.get_open_positions()
        for pos in positions:
            self._open_positions[f"{pos.market_id}:{pos.token_id}"] = pos

            self._sync_risk_position(pos)

        self._logger.info(f"Loaded {len(positions)} open positions")

    def _sync_risk_position(self, position: Position) -> None:
        mark = (
            position.current_price if position.current_price is not None else position.entry_price
        )
        self._risk_manager.update_position(
            VenuePosition(
                venue="polymarket",
                asset_class=AssetClass.PREDICTION,
                symbol=position.market_id,
                token_id=position.token_id,
                side="short" if position.side == "SELL" else "long",
                size=position.size,
                entry_price=position.entry_price,
                current_price=mark,
                notional_usd=position.size * mark,
                unrealized_pnl=position.unrealized_pnl or 0,
                realized_pnl=position.realized_pnl,
            )
        )

    async def _process_signals(self) -> None:
        """Process incoming trading signals."""
        if not self._signal_puller:
            return

        async for msg in self._signal_puller.messages():
            if not self._running:
                break

            try:
                if msg.get("type") == "signal":
                    signal = Signal.from_dict(msg)
                    await self._execute_signal(signal)
            except Exception as e:
                self._logger.error(f"Signal processing error: {e}")

    async def _handle_requests(self) -> None:
        """Handle order and query requests via REQ/REP."""
        if not self._request_replier:
            return

        async for msg in self._request_replier.requests():
            if not self._running:
                break

            try:
                msg_type = msg.get("type", "")

                if msg_type == "order_req":
                    request_id = msg.get("request_id", "")
                    signal_data = msg.get("signal", {})
                    signal = Signal.from_dict(signal_data)

                    result = await self._execute_signal(signal)

                    status = "shadow" if result.get("shadow") else "submitted"
                    response = OrderResponse(
                        request_id=request_id,
                        success=result.get("success", False),
                        order_id=result.get("order_id"),
                        status=status if result.get("success") else None,
                        error=result.get("error"),
                    )
                    await self._request_replier.reply(response.to_dict())

                elif msg_type == "shadow_order_req":
                    signal = Signal.from_dict(msg["signal"])
                    result = self._simulate_mcp_order(signal)
                    await self._request_replier.reply(result)

                elif msg_type == "cancel_req":
                    order_id = CancelRequest.model_validate(msg).order_id
                    order = self._pending_orders.get(order_id)
                    if not order or order.strategy != "mcp_agent":
                        raise ValueError("MCP order not found")
                    if await self._is_shadow_mode("mcp_agent"):
                        raise ValueError("MCP live trading disabled")
                    if not await self.cancel_order(order_id):
                        raise RuntimeError("Cancellation failed")
                    await self._request_replier.reply({"success": True, "order_id": order_id})

                elif msg_type == "close_req":
                    result = await self._close_mcp_position(CloseRequest.model_validate(msg))
                    await self._request_replier.reply(result)

                elif msg_type == "shadow_summary":
                    summary = self._shadow_tracker.get_summary()
                    await self._request_replier.reply({"success": True, "data": summary})

                elif msg_type == "shadow_stats":
                    strategy = msg.get("strategy")
                    stats = self._shadow_tracker.get_stats(strategy)
                    await self._request_replier.reply({"success": True, "data": stats})

                elif msg_type == "shadow_positions":
                    strategy = msg.get("strategy")
                    positions = self._shadow_tracker.get_positions(strategy)
                    await self._request_replier.reply({"success": True, "data": positions})

                elif msg_type == "shadow_trades":
                    strategy = msg.get("strategy")
                    limit = msg.get("limit", 100)
                    trades = self._shadow_tracker.get_trades(strategy, limit)
                    await self._request_replier.reply({"success": True, "data": trades})

                elif msg_type == "shadow_reset":
                    strategy = msg.get("strategy")
                    self._shadow_tracker.reset(strategy)
                    await self._request_replier.reply({"success": True})

                else:
                    await self._request_replier.reply(
                        {"success": False, "error": f"Unknown request type: {msg_type}"}
                    )

            except Exception as e:
                self._logger.error(f"Request handling error: {e}")
                response = OrderResponse(
                    request_id=msg.get("request_id", ""),
                    success=False,
                    error=str(e),
                )
                await self._request_replier.reply(response.to_dict())

    def _simulate_mcp_order(self, signal: Signal) -> dict[str, Any]:
        """Explicit paper requests always use the tracker, even if mcp_agent is live."""
        tracker = self._shadow_tracker
        strategy = "mcp_agent"
        before = tracker.get_stats(strategy).get("total_realized_pnl", 0)
        tracker.simulate_signal(
            strategy=strategy,
            market_id=signal.market_id,
            token_id=signal.token_id,
            action=signal.action.value,
            signal_price=signal.price,
            size=signal.size,
            reason=signal.reason,
            confidence=signal.confidence,
        )
        position_id = next(
            (
                p["id"]
                for p in tracker.get_positions(strategy)
                if p["market_id"] == signal.market_id and p["token_id"] == signal.token_id
            ),
            None,
        )
        return {
            "success": True,
            "position_id": position_id,
            "realized_pnl": tracker.get_stats(strategy)["total_realized_pnl"] - before,
        }

    async def _close_mcp_position(self, request: CloseRequest) -> dict[str, Any]:
        """Resolve the position in its own ledger and close the held token."""
        strategy = "mcp_agent"
        if request.shadow:
            positions = self._shadow_tracker.get_positions(strategy)
        else:
            positions = [
                p.model_dump()
                for p in self._open_positions.values()
                if p.strategy == strategy and p.id is not None
            ]
        position = next((p for p in positions if str(p["id"]) == request.position_id), None)
        if not position:
            raise ValueError("MCP position not found")
        if not self._state_client:
            raise ValueError("State client unavailable")
        market = await self._state_client.get_market(position["market_id"])
        if not market:
            raise ValueError("Market not found")
        price = {
            market.outcome_yes_token: market.yes_price,
            market.outcome_no_token: market.no_price,
        }.get(position["token_id"])
        if price is None or not 0 < price < 1:
            raise ValueError("Missing or invalid outcome price")
        # Both YES and NO are long holdings. Only a paper short needs a buy.
        signal = Signal(
            strategy=strategy,
            market_id=position["market_id"],
            token_id=position["token_id"],
            action=SignalAction.BUY
            if request.shadow and position["side"] == "SELL"
            else SignalAction.SELL,
            price=price,
            size=position["size"],
            reason=request.reason,
        )
        if request.shadow:
            return self._simulate_mcp_order(signal)
        if await self._is_shadow_mode(strategy):
            raise ValueError("MCP live trading disabled")
        if not self._validate_risk(signal):
            raise ValueError("Risk limit exceeded")
        return await self._place_order(signal)

    async def _is_shadow_mode(self, strategy: str) -> bool:
        """Check if a strategy is in shadow mode.

        Args:
            strategy: Strategy name

        Returns:
            True if strategy is in shadow mode

        Fails closed: if the strategy has no stored config, or the state
        service cannot be reached, the signal is treated as shadow (paper).
        Only an explicit ``shadow = False`` in the stored config means live.
        """
        cached = self._shadow_mode_cache.get(strategy)
        if cached is not None and time.monotonic() - cached[1] < SHADOW_CACHE_TTL_SEC:
            return cached[0]

        if self._state_client:
            try:
                config = await self._state_client.get_strategy_config(strategy)
                is_shadow = bool(config.get("shadow", True)) if config else True
                self._shadow_mode_cache[strategy] = (is_shadow, time.monotonic())
                return is_shadow
            except Exception as e:
                self._logger.warning(
                    f"Failed to check shadow mode for {strategy}, treating as shadow: {e}"
                )

        return True

    def clear_shadow_cache(self, strategy: str | None = None) -> None:
        """Clear shadow mode cache.

        Args:
            strategy: Strategy to clear, or None to clear all
        """
        if strategy:
            self._shadow_mode_cache.pop(strategy, None)
        else:
            self._shadow_mode_cache.clear()

    async def _execute_signal(self, signal: Signal) -> dict[str, Any]:
        """Execute a trading signal.

        Args:
            signal: Trading signal from strategy

        Returns:
            Execution result dict
        """
        with span(
            "executor.execute_signal", strategy=signal.strategy, market_id=signal.market_id
        ) as attrs:
            is_shadow = await self._is_shadow_mode(signal.strategy)
            attrs["shadow"] = is_shadow
            if is_shadow:
                return await self._simulate_signal(signal)

            self._logger.info(
                f"Executing signal: {signal.strategy} {signal.action.value} "
                f"{signal.size}@{signal.price} for {signal.market_id}"
            )

            with span("executor.validate_risk", **attrs) as risk:
                approved = self._validate_risk(signal)
                risk["risk.approved"] = attrs["risk.approved"] = approved
            if not approved:
                return {"success": False, "error": "Risk limit exceeded"}

            if signal.action == SignalAction.CLOSE:
                return await self._close_position(signal)
            return await self._place_order(signal)

    async def _simulate_signal(self, signal: Signal) -> dict[str, Any]:
        with span(
            "executor.simulate_signal",
            strategy=signal.strategy,
            market_id=signal.market_id,
            shadow=True,
        ):
            self._logger.info(
                f"[SHADOW] Signal from {signal.strategy}: {signal.action.value} "
                f"{signal.size}@{signal.price} for {signal.market_id} "
                f"(reason: {signal.reason})"
            )

            market = None
            if self._state_client:
                try:
                    market = await self._state_client.get_market(signal.market_id)
                except Exception as exc:
                    self._logger.warning("Using shadow defaults for %s: %s", signal.market_id, exc)

            # Simulate the trade using shadow tracker
            shadow_trade = self._shadow_tracker.simulate_signal(
                strategy=signal.strategy,
                market_id=signal.market_id,
                token_id=signal.token_id,
                action=signal.action.value,
                signal_price=signal.price,
                size=signal.size,
                reason=signal.reason,
                confidence=signal.confidence,
                bid=signal.bid,
                ask=signal.ask,
                market=market,
            )

            # Get current shadow stats for this strategy
            shadow_stats = self._shadow_tracker.get_stats(signal.strategy)

            # Log shadow signal to strategy logs
            if self._logs_client:
                try:
                    await self._logs_client.log(
                        strategy=signal.strategy,
                        log_type="signal",
                        level="INFO",
                        message=f"[SHADOW] {signal.action.value} {signal.size:.4f}@{signal.price:.4f} - {signal.reason}",
                        market_id=signal.market_id,
                        token_id=signal.token_id,
                        price=signal.price,
                        size=signal.size,
                        action=signal.action.value,
                        reason=signal.reason,
                        confidence=signal.confidence,
                        metadata={
                            "shadow": True,
                            "shadow_trade_id": shadow_trade.id if shadow_trade else None,
                            "shadow_fill_price": shadow_trade.simulated_fill_price
                            if shadow_trade
                            else None,
                            "shadow_total_pnl": shadow_stats.get("total_realized_pnl", 0)
                            + shadow_stats.get("total_unrealized_pnl", 0)
                            if shadow_stats
                            else 0,
                        },
                    )
                except Exception as log_err:
                    self._logger.warning(f"Failed to log shadow signal: {log_err}")

            # Publish shadow event for monitoring (with PnL info)
            await self._publish_event(
                EventType.ALERT,
                {
                    "type": "shadow_signal",
                    "strategy": signal.strategy,
                    "action": signal.action.value,
                    "market_id": signal.market_id,
                    "token_id": signal.token_id,
                    "price": signal.price,
                    "size": signal.size,
                    "reason": signal.reason,
                    "shadow_pnl": shadow_stats.get("total_realized_pnl", 0)
                    + shadow_stats.get("total_unrealized_pnl", 0)
                    if shadow_stats
                    else 0,
                    "shadow_trades": shadow_stats.get("total_trades", 0) if shadow_stats else 0,
                },
            )
            return {
                "success": True,
                "shadow": True,
                "message": "Shadow mode - trade simulated",
                "shadow_trade_id": shadow_trade.id if shadow_trade else None,
                "shadow_stats": shadow_stats,
            }

    def _validate_risk(self, signal: Signal) -> bool:
        """Validate signal against risk limits using RiskManager.

        Args:
            signal: Trading signal

        Returns:
            True if signal passes risk checks
        """
        # Open orders are tracked here; keep the risk manager's count in step.
        self._risk_manager.set_open_orders_count(len(self._pending_orders))

        # Use unified risk manager for pre-trade checks
        result = self._risk_manager.check_pre_trade(
            venue="polymarket",
            symbol=signal.market_id,
            side=signal.action.value.lower(),
            size=signal.size,
            price=signal.price,
            strategy=signal.strategy,
        )

        if not result.approved:
            self._logger.warning(f"Risk check failed: {result.reason}")
            return False

        # Log any warnings
        for warning in result.warnings:
            self._logger.warning(f"Risk warning: {warning}")

        # Update signal size if adjusted by risk manager
        if result.adjusted_size is not None:
            self._logger.info(
                f"Size adjusted by risk manager: {signal.size} -> {result.adjusted_size}"
            )
            signal.size = result.adjusted_size

        return True

    async def _place_order(self, signal: Signal) -> dict[str, Any]:
        """Place an order via CLOB API.

        Args:
            signal: Trading signal

        Returns:
            Execution result
        """
        with span(
            "executor.place_order",
            strategy=signal.strategy,
            market_id=signal.market_id,
            shadow=False,
            **{"risk.approved": True},
        ) as attrs:
            result = await self._submit_order(signal)
            attrs["success"] = result["success"]
            return result

    async def _submit_order(self, signal: Signal) -> dict[str, Any]:
        if not self._client or not self._state_client:
            return {"success": False, "error": "Client not initialized"}

        # Create order
        order = Order(
            id=str(uuid.uuid4()),
            market_id=signal.market_id,
            token_id=signal.token_id,
            side=OrderSide.BUY if signal.action == SignalAction.BUY else OrderSide.SELL,
            price=signal.price,
            size=signal.size,
            order_type=OrderType.GTC,
            status=OrderStatus.PENDING,
            strategy=signal.strategy,
        )

        try:
            # Subscribe before submission, and retain the order before processing a fast fill.
            async with self._order_lock:
                if self._ws_manager and self._client.has_private_key:
                    await self._ws_manager.subscribe_user([order.market_id], wait_connected=True)
                result = await self._client.place_order(
                    token_id=order.token_id,
                    side=order.side.value,
                    price=order.price,
                    size=order.size,
                )
                venue_id = result.get("orderID")
                if (
                    result.get("success") is False
                    or not isinstance(venue_id, str)
                    or not venue_id.strip()
                ):
                    raise ValueError(result.get("errorMsg") or "Missing venue order ID")
                order.id = venue_id
                order.order_hash = result.get("orderHash")
                order.status = OrderStatus.OPEN
                order.updated_at = utcnow()
                self._pending_orders[venue_id] = order
                await self._state_client.save_order(order)

            # Publish event
            await self._publish_event(
                EventType.ORDER_PLACED,
                {
                    "order_id": order.id,
                    "market_id": order.market_id,
                    "strategy": order.strategy,
                    "side": order.side.value,
                    "price": order.price,
                    "size": order.size,
                },
            )

            # Log successful execution to strategy logs
            if self._logs_client and signal.strategy:
                try:
                    await self._logs_client.log(
                        strategy=signal.strategy,
                        log_type="entry",
                        level="INFO",
                        message=f"Order placed: {order.side.value} {order.size:.4f}@{order.price:.4f}",
                        market_id=order.market_id,
                        token_id=order.token_id,
                        price=order.price,
                        size=order.size,
                        action=order.side.value,
                        metadata={"order_id": order.id, "order_hash": order.order_hash},
                    )
                except Exception as log_err:
                    self._logger.warning(f"Failed to log execution: {log_err}")

            self._logger.info(f"Order placed: {order.id}")
            return {"success": True, "order_id": order.id}

        except Exception as e:
            # An accepted order is still live if a local save or notification fails.
            # Reporting a rejection here could cause a caller to submit it twice.
            if order.status == OrderStatus.OPEN:
                self._logger.exception("Local tracking failed for accepted order %s", order.id)
                return {"success": True, "order_id": order.id}
            import traceback

            error_msg = str(e)
            self._logger.error(f"Order failed: {e}\n{traceback.format_exc()}")

            order.status = OrderStatus.FAILED
            order.error_message = error_msg

            try:
                await self._state_client.save_order(order)
            except Exception as save_err:
                self._logger.error(f"Failed to save failed order: {save_err}")

            # Log failed execution to strategy logs
            if self._logs_client and signal.strategy:
                try:
                    await self._logs_client.log(
                        strategy=signal.strategy,
                        log_type="error",
                        level="ERROR",
                        message=f"Order failed: {error_msg}",
                        market_id=order.market_id,
                        token_id=order.token_id,
                        price=order.price,
                        size=order.size,
                        action=order.side.value,
                        metadata={"error": error_msg, "order_id": order.id},
                    )
                except Exception as log_err:
                    self._logger.warning(f"Failed to log error: {log_err}")

            await self._publish_event(
                EventType.ORDER_FAILED,
                {"order_id": order.id, "error": error_msg},
            )

            return {"success": False, "error": error_msg}

    async def _close_position(self, signal: Signal) -> dict[str, Any]:
        """Close an existing position.

        Args:
            signal: Close signal

        Returns:
            Execution result
        """
        key = f"{signal.market_id}:{signal.token_id}"
        position = self._open_positions.get(key)

        if not position:
            return {"success": False, "error": "Position not found"}

        # Create closing order (opposite side)
        close_signal = Signal(
            type=signal.type,
            strategy=signal.strategy,
            market_id=signal.market_id,
            token_id=signal.token_id,
            action=SignalAction.SELL if position.side == "YES" else SignalAction.BUY,
            price=signal.price,
            size=position.size,
            reason=f"Close: {signal.reason}",
        )

        return await self._place_order(close_signal)

    def _handle_order_update(self, data: dict[str, Any]) -> None:
        """Handle WebSocket order update."""
        self._schedule_user_update(self._process_order_update(data))

    def _schedule_user_update(self, update: Coroutine[Any, Any, None]) -> None:
        """Track user updates until completion, and report processing failures."""
        task = asyncio.create_task(update)
        self._user_tasks.add(task)
        task.add_done_callback(self._user_update_done)

    def _user_update_done(self, task: asyncio.Task[None]) -> None:
        self._user_tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            self._logger.error("User update failed: %s", error)

    async def _notify_committed(self, event: EventType, data: dict[str, Any]) -> None:
        """A failed notification must not undo an update or skip the next maker leg."""
        try:
            await self._publish_event(event, data)
        except Exception:
            self._logger.exception("Could not publish committed %s update", event.value)

    async def _process_order_update(self, data: dict[str, Any]) -> None:
        """Process order status update."""
        if not self._state_client:
            return
        async with self._order_lock:
            order_id = data.get("id", "")
            update_type = data.get("type", "")
            if not order_id or update_type not in ("CANCELLATION", "UPDATE", "PLACEMENT"):
                return
            original = self._pending_orders.get(order_id)
            if original is None:
                # The REST cancel response may have arrived before the final matched size.
                if "size_matched" not in data:
                    return
                original = await self._state_client.get_order(order_id)
                if not original or original.status != OrderStatus.CANCELLED:
                    return
            if (
                data.get("market", original.market_id) != original.market_id
                or data.get("asset_id", original.token_id) != original.token_id
            ):
                raise ValueError("Order update does not match the market and token")
            order = original.model_copy(deep=True)
            matched = float(data.get("size_matched", order.filled_size))
            if not 0 <= matched <= order.size:
                raise ValueError("Invalid cumulative filled quantity")
            order.filled_size = max(order.filled_size, matched)
            if original.status == OrderStatus.CANCELLED:
                if order.filled_size > original.filled_size:
                    order.updated_at = utcnow()
                    await self._state_client.save_order(order)
                return
            if update_type == "CANCELLATION":
                await self._mark_cancelled(order_id, order.filled_size)
                return
            if order.filled_size >= order.size:
                order.status = OrderStatus.FILLED
                order.filled_at = utcnow()
            elif order.filled_size:
                order.status = OrderStatus.MATCHED
            else:
                return
            order.updated_at = utcnow()
            await self._state_client.save_order(order)
            if order.status == OrderStatus.FILLED:
                self._pending_orders.pop(order_id, None)
                await self._notify_committed(
                    EventType.ORDER_FILLED, {"order_id": order_id, "filled_size": order.filled_size}
                )
            else:
                self._pending_orders[order_id] = order

    def _handle_trade_update(self, data: dict[str, Any]) -> None:
        """Handle WebSocket trade update."""
        self._schedule_user_update(self._process_trade_update(data))

    async def _process_trade_update(self, data: dict[str, Any]) -> None:
        """Apply confirmed executions for this executor's orders, once per order leg.

        MATCHED/MINED are provisional and FAILED is not a fill. Waiting for
        CONFIRMED avoids treating settlement status transitions as new executions.
        """
        if not self._state_client or data.get("status") != "CONFIRMED":
            return
        trade_id = data.get("id")
        if not trade_id:
            raise ValueError("Trade event has no stable ID")
        role = data.get("trader_side")
        if role not in (None, "MAKER", "TAKER"):
            raise ValueError("Invalid trader side")
        # trader_side can be absent. In that case resolve both types by known order ID.
        legs = []
        if role != "MAKER" and data.get("taker_order_id"):
            legs.append(
                (
                    False,
                    dict(data, order_id=data["taker_order_id"], matched_amount=data.get("size")),
                )
            )
        if role != "TAKER":
            legs.extend((True, leg) for leg in data.get("maker_orders") or [])
        if not legs:
            raise ValueError("Trade event has no order legs")
        for is_maker, leg in legs:
            order_id = leg.get("order_id")
            if not order_id:
                raise ValueError("Trade leg has no order ID")
            async with self._order_lock:
                order = self._pending_orders.get(order_id)
                if order is None:
                    order = await self._state_client.get_order(order_id)
            if order is None:
                continue  # Other participants' orders are not this executor's fills.
            if data.get("market") != order.market_id or leg.get("asset_id") != order.token_id:
                raise ValueError("Trade leg does not match the order's market and token")
            if leg.get("side") != order.side.value:
                raise ValueError("Trade leg side does not match its order")
            size = float(leg["matched_amount"])
            price = float(leg["price"])
            trade = Trade(
                id=f"{trade_id}:{order_id}",
                order_id=order_id,
                market_id=order.market_id,
                token_id=order.token_id,
                side=order.side,
                price=price,
                size=size,
                notional=price * size,
                # The user-channel trade frame carries no fee amount: it has
                # fee_rate_bps, which is a rate the venue has deprecated, and nothing
                # to convert it into cash. A fill is recorded with no fee.
                fee=0.0,
                strategy=order.strategy,
                is_maker=is_maker,
                timestamp=utcnow(),
            )
            await self._update_position(trade)

    async def _update_position(self, trade: Trade) -> None:
        """Update position based on trade and sync with RiskManager.

        Args:
            trade: Executed trade
        """
        if not self._state_client:
            return
        async with self._fill_lock:
            if not trade.id:
                raise ValueError("A stable trade ID is required")
            if await self._state_client.get_trade(trade.id):
                return
            size, price, fee = (
                Decimal(str(value)) for value in (trade.size, trade.price, trade.fee)
            )
            if not all(value.is_finite() for value in (size, price, fee)) or not (
                size > 0 and 0 <= price <= 1 and fee >= 0
            ):
                raise ValueError("Invalid trade quantity, price or fee")
            key = f"{trade.market_id}:{trade.token_id}"
            previous = self._open_positions.get(key)
            position = previous.model_copy(deep=True) if previous else None
            pnl = -fee
            if trade.side == OrderSide.BUY:
                if position:
                    old_size = Decimal(str(position.size))
                    cost = Decimal(str(position.entry_price)) * old_size + price * size
                    position.size = float(old_size + size)
                    position.entry_price = float(cost / (old_size + size))
                else:
                    position = Position(
                        market_id=trade.market_id,
                        token_id=trade.token_id,
                        side="YES",  # Outcome/direction normalization is tracked separately in #10.
                        size=trade.size,
                        entry_price=trade.price,
                        strategy=trade.strategy,
                    )
            else:
                if position is None or size > Decimal(str(position.size)):
                    raise ValueError("Sell fill exceeds the known position")
                pnl += (price - Decimal(str(position.entry_price))) * size
                position.size = float(Decimal(str(position.size)) - size)
                if position.size == 0:
                    position.status = PositionStatus.CLOSED
                    position.exit_price = trade.price
                    position.closed_at = utcnow()
            position.realized_pnl = float(Decimal(str(position.realized_pnl)) + pnl)
            position.update_unrealized_pnl(trade.price)
            position_id = await self._state_client.save_trade_and_position(trade, position)
            if position_id is None:
                return
            position.id = position_id
            # Publish in-memory effects only after both database writes have committed.
            if position.status == PositionStatus.CLOSED:
                self._open_positions.pop(key, None)
                self._risk_manager.close_position(
                    "polymarket", trade.market_id, trade.token_id, realized_pnl=float(pnl)
                )
                await self._notify_committed(
                    EventType.POSITION_CLOSED,
                    {
                        "market_id": trade.market_id,
                        "exit_price": trade.price,
                        "pnl": float(pnl),
                    },
                )
            else:
                self._open_positions[key] = position
                self._sync_risk_position(position)
                if pnl:
                    self._risk_manager.record_pnl("polymarket", float(pnl))
                if previous is None:
                    await self._notify_committed(
                        EventType.POSITION_OPENED,
                        {
                            "market_id": trade.market_id,
                            "size": trade.size,
                            "entry_price": trade.price,
                        },
                    )

    async def _monitor_orders(self) -> None:
        """Monitor pending orders and handle timeouts."""
        while self._running:
            try:
                await asyncio.sleep(30)  # Check every 30 seconds

                # Check for stale orders
                now = utcnow()
                stale_orders = [
                    order_id
                    for order_id, order in self._pending_orders.items()
                    if (now - order.created_at).total_seconds() > 3600  # 1 hour timeout
                ]

                for order_id in stale_orders:
                    self._logger.warning(f"Cancelling stale order: {order_id}")
                    await self.cancel_order(order_id)

            except asyncio.CancelledError:
                break
            except Exception as e:
                self._logger.error(f"Order monitoring error: {e}")

    # =========================================================================
    # Public API
    # =========================================================================

    async def cancel_order(self, order_id: str) -> bool:
        """Cancel an order.

        Args:
            order_id: Order ID to cancel

        Returns:
            True if cancellation succeeded
        """
        if not self._client or not self._state_client:
            return False

        try:
            async with self._order_lock:
                result = await self._client.cancel_order(order_id)
                if order_id not in result.get("canceled", []):
                    return False
                await self._mark_cancelled(order_id)
                return True
        except Exception as e:
            self._logger.error(f"Cancel failed: {e}")
            return False

    async def _mark_cancelled(self, order_id: str, filled_size: float | None = None) -> None:
        """Persist a confirmed cancellation before removing pending state (under order lock)."""
        original = self._pending_orders.get(order_id)
        if original and self._state_client:
            order = original.model_copy(deep=True)
            if filled_size is not None:
                order.filled_size = filled_size
            order.status = OrderStatus.CANCELLED
            order.cancelled_at = order.updated_at = utcnow()
            await self._state_client.save_order(order)
            self._pending_orders.pop(order_id, None)
            await self._notify_committed(EventType.ORDER_CANCELLED, {"order_id": order_id})

    async def cancel_all_orders(self) -> bool:
        """Cancel all open orders.

        Returns:
            True if cancellation succeeded
        """
        if not self._client or not self._state_client:
            return False

        try:
            async with self._order_lock:
                result = await self._client.cancel_all_orders()
                for order_id in result.get("canceled", []):
                    await self._mark_cancelled(order_id)
                return not self._pending_orders and not result.get("not_canceled")
        except Exception as e:
            self._logger.error(f"Cancel all failed: {e}")
            return False

    def get_open_orders(self) -> list[Order]:
        """Get list of open orders."""
        return list(self._pending_orders.values())

    def get_open_positions(self) -> list[Position]:
        """Get list of open positions."""
        return list(self._open_positions.values())

    def get_risk_status(self) -> dict[str, Any]:
        """Get current risk status from RiskManager."""
        # Get comprehensive status from RiskManager
        risk_status = self._risk_manager.get_risk_status()

        # Add local order tracking
        risk_status["open_orders"] = len(self._pending_orders)
        risk_status["local_positions"] = len(self._open_positions)

        return risk_status

    # =========================================================================
    # Shadow Trading API
    # =========================================================================

    def get_shadow_summary(self) -> dict[str, Any]:
        """Get high-level summary of shadow trading performance."""
        return self._shadow_tracker.get_summary()

    def get_shadow_stats(self, strategy: str | None = None) -> dict[str, Any]:
        """Get shadow trading stats.

        Args:
            strategy: Specific strategy, or None for all

        Returns:
            Stats dictionary
        """
        return self._shadow_tracker.get_stats(strategy)

    def get_shadow_positions(self, strategy: str | None = None) -> list[dict[str, Any]]:
        """Get open shadow positions.

        Args:
            strategy: Filter by strategy, or None for all

        Returns:
            List of position dictionaries
        """
        return self._shadow_tracker.get_positions(strategy)

    def get_shadow_trades(
        self,
        strategy: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Get shadow trade history.

        Args:
            strategy: Filter by strategy, or None for all
            limit: Maximum trades to return

        Returns:
            List of trade dictionaries
        """
        return self._shadow_tracker.get_trades(strategy, limit)

    def reset_shadow_tracking(self, strategy: str | None = None) -> None:
        """Reset shadow tracking data.

        Args:
            strategy: Reset specific strategy, or None for all
        """
        self._shadow_tracker.reset(strategy)
        self._logger.info(f"Reset shadow tracking for {strategy or 'all strategies'}")
