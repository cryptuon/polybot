"""Agent guardrails for the MCP server.

- ``ToolCallRateLimiter`` enforces ``MCP_RATE_LIMIT_PER_MIN`` over a sliding
  60-second window, per MCP server process.
- ``check_daily_trade_limit`` enforces ``MCP_MAX_DAILY_TRADES`` by counting
  today's (UTC) trade entries in the audit log, so the count survives a
  server restart.
"""

import json
import logging
import time
from collections import deque
from collections.abc import Callable
from datetime import datetime

from polybot.config import get_settings
from polybot.mcp.audit import audit_log, audit_log_path

logger = logging.getLogger(__name__)

# Tools that open or add to a position. Closing and cancelling are not
# counted, so an agent at its limit can still reduce risk.
TRADE_TOOLS = frozenset({"shadow_buy", "shadow_sell", "submit_order"})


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
    """
    now = now or datetime.utcnow()
    path = audit_log_path()
    if not path.exists():
        return 0

    count = 0
    try:
        with open(path) as f:
            for line in f:
                if not line.strip():
                    continue
                entry = json.loads(line)
                if entry.get("action") not in TRADE_TOOLS:
                    continue
                if datetime.fromisoformat(entry["timestamp"]).date() == now.date():
                    count += 1
    except Exception as e:
        logger.error(f"Failed to count trades in audit log: {e}")
    return count


async def check_daily_trade_limit(tool: str, arguments: dict) -> str | None:
    """Return a JSON error if today's agent trades reached MCP_MAX_DAILY_TRADES.

    Returns None when the trade may go ahead. A refusal is audit-logged.
    """
    settings = get_settings()
    limit = settings.mcp.max_daily_trades
    if tool not in TRADE_TOOLS or limit <= 0:
        return None
    if not settings.mcp.audit_log_enabled:
        logger.warning("MCP_MAX_DAILY_TRADES is not enforced while MCP_AUDIT_LOG_ENABLED is false")
        return None

    now = datetime.utcnow()
    count = count_trades_today(now)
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
