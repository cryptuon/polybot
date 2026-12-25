"""Agent guardrails for the MCP server.

- ``ToolCallRateLimiter`` enforces ``MCP_RATE_LIMIT_PER_MIN`` over a sliding
  60-second window, per MCP server process.
- ``check_daily_trade_limit`` enforces ``MCP_MAX_DAILY_TRADES`` by counting
  today's (UTC) trade entries in the audit log, so the count survives a
  server restart. It fails closed: if the count cannot be trusted (audit
  logging off, or the log cannot be read) the trade is refused.
- ``trade_lock`` serialises trade tools, so the check, the trade and its
  audit record are not interleaved with another trade.
- ``check_daily_loss_limit`` enforces ``MCP_DAILY_LOSS_LIMIT_USD`` from the
  agent positions in the state database: realised PnL closed today (UTC)
  plus realised and unrealised PnL of open positions. It fails closed when
  the database cannot be read; ``0`` turns the limit off.
"""

import asyncio
import json
import logging
import time
import weakref
from collections import deque
from collections.abc import Callable
from datetime import datetime

from polybot.config import get_settings
from polybot.mcp.audit import audit_log, audit_log_path

logger = logging.getLogger(__name__)

# Tools that open or add to a position. Closing and cancelling are not
# counted, so an agent at its limit can still reduce risk.
TRADE_TOOLS = frozenset({"shadow_buy", "shadow_sell", "submit_order"})

# Labels under which agent-sourced orders are recorded. The MCP order tools
# pass source="ai_agent" / "ai_agent_approved"; the executor stores MCP orders
# under the mcp_agent strategy.
AGENT_STRATEGIES = frozenset({"mcp_agent", "ai_agent", "ai_agent_approved"})

_trade_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = (
    weakref.WeakKeyDictionary()
)


def trade_lock() -> asyncio.Lock:
    """The lock trade tools hold from the limit check to the audit record.

    One lock per event loop, so the module can be used from more than one
    loop (for example in tests).
    """
    loop = asyncio.get_running_loop()
    lock = _trade_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _trade_locks[loop] = lock
    return lock


class ToolCallRateLimiter:
    """Allow at most ``max_calls`` calls in any ``window_seconds`` window.

    A ``max_calls`` of 0 or less turns the limit off. Refused calls are not
    counted, so a client that backs off gets through once older calls age out.
    """

    def __init__(
        self,
        max_calls: int,
        window_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_calls = max_calls
        self._window_seconds = window_seconds
        self._clock = clock
        self._calls: deque[float] = deque()

    def allow(self) -> bool:
        """Record and allow a call, or return False if the window is full."""
        if self._max_calls <= 0:
            return True
        now = self._clock()
        while self._calls and self._calls[0] <= now - self._window_seconds:
            self._calls.popleft()
        if len(self._calls) >= self._max_calls:
            return False
        self._calls.append(now)
        return True


def count_trades_today(now: datetime | None = None) -> int:
    """Count today's (UTC) trade entries in the audit log.

    Audit timestamps are naive UTC (``datetime.utcnow()``), so ``now`` is too.
    A malformed line is skipped with a warning. An error reading the file is
    raised (``OSError`` or ``UnicodeDecodeError``), so the caller can refuse
    the trade instead of trusting a partial count.
    """
    now = now or datetime.utcnow()
    path = audit_log_path()
    if not path.exists():
        return 0

    count = 0
    skipped = 0
    with open(path) as f:
        for line in f:
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
                if entry.get("action") not in TRADE_TOOLS:
                    continue
                day = datetime.fromisoformat(entry["timestamp"]).date()
            except (ValueError, KeyError, TypeError, AttributeError):
                skipped += 1
                continue
            if day == now.date():
                count += 1
    if skipped:
        logger.warning(f"Skipped {skipped} malformed line(s) while counting trades in {path}")
    return count


async def record_trade(tool: str, arguments: dict) -> None:
    """Write the audit entry that counts a trade towards MCP_MAX_DAILY_TRADES.

    Raises ``AuditWriteError`` if it cannot be written, so the trade is not
    carried out without being counted.
    """
    await audit_log(
        action=tool,
        tool=tool,
        arguments=arguments,
        timestamp=datetime.utcnow(),
        raise_on_error=True,
    )


async def agent_daily_pnl(now: datetime | None = None) -> float:
    """Realised and unrealised PnL today (UTC) from agent positions."""
    from polybot.db.sqlite_store import SQLiteStore
    from polybot.models.position import PositionStatus

    now = now or datetime.utcnow()
    store = SQLiteStore()
    await store.connect()
    try:
        positions = await store.get_positions(limit=100_000)
    finally:
        await store.close()

    total = 0.0
    for position in positions:
        if position.strategy not in AGENT_STRATEGIES:
            continue
        if position.status == PositionStatus.CLOSED:
            if position.closed_at and position.closed_at.date() == now.date():
                total += position.realized_pnl
        else:
            total += position.realized_pnl + (position.unrealized_pnl or 0.0)
    return total


async def check_daily_loss_limit(tool: str, arguments: dict) -> str | None:
    """Return a JSON error if today's agent loss reached MCP_DAILY_LOSS_LIMIT_USD.

    Returns None when the trade may go ahead. A refusal is audit-logged.
    """
    settings = get_settings()
    limit = settings.mcp.daily_loss_limit_usd
    if tool not in TRADE_TOOLS or limit <= 0:
        return None
    now = datetime.utcnow()
    try:
        pnl = await agent_daily_pnl(now)
    except Exception as e:
        message = f"Daily loss limit cannot be checked: agent PnL could not be read ({e})"
        logger.error(message)
        await audit_log(
            action="loss_limit_unavailable",
            tool=tool,
            arguments=arguments,
            timestamp=now,
            error=message,
        )
        return json.dumps({"error": message})
    if pnl > -limit:
        return None

    message = (
        f"Daily loss limit reached: agent PnL today (UTC) is ${pnl:.2f}, "
        f"loss ${-pnl:.2f} reached MCP_DAILY_LOSS_LIMIT_USD of ${limit:.2f}"
    )
    await audit_log(
        action="loss_limit_reached",
        tool=tool,
        arguments=arguments,
        timestamp=now,
        error=message,
    )
    return json.dumps({"error": message})


async def check_daily_trade_limit(tool: str, arguments: dict) -> str | None:
    """Return a JSON error if today's agent trades reached MCP_MAX_DAILY_TRADES.

    Returns None when the trade may go ahead. A refusal is audit-logged.
    """
    settings = get_settings()
    limit = settings.mcp.max_daily_trades
    if tool not in TRADE_TOOLS or limit <= 0:
        return None
    if not settings.mcp.audit_log_enabled:
        message = (
            "Daily trade limit cannot be checked: MCP_MAX_DAILY_TRADES counts trades in the "
            "audit log, and MCP_AUDIT_LOG_ENABLED is false. Turn audit logging on, or set "
            "MCP_MAX_DAILY_TRADES=0 to turn the limit off."
        )
        logger.warning(message)
        return json.dumps({"error": message})

    now = datetime.utcnow()
    try:
        count = count_trades_today(now)
    except (OSError, UnicodeDecodeError) as e:
        message = f"Daily trade limit cannot be checked: the audit log could not be read ({e})"
        logger.error(message)
        await audit_log(
            action="trade_limit_unavailable",
            tool=tool,
            arguments=arguments,
            timestamp=now,
            error=message,
        )
        return json.dumps({"error": message})
    if count < limit:
        return None

    message = (
        f"Daily trade limit reached: {count} agent trades today (UTC), "
        f"MCP_MAX_DAILY_TRADES is {limit}"
    )
    await audit_log(
        action="trade_limit_reached",
        tool=tool,
        arguments=arguments,
        timestamp=now,
        error=message,
    )
    return json.dumps({"error": message})
