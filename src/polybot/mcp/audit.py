"""Audit logging for MCP server.

Delegates to the shared ``polybot.audit`` module so MCP agent actions and order
decisions are written to one unified, secret-redacted JSONL audit log.
"""

from datetime import datetime
from typing import Any

from polybot.audit import (
    get_audit_stats as _get_audit_stats,
)
from polybot.audit import (
    log_mcp_action,
    read_audit_logs,
)


async def audit_log(
    action: str,
    tool: str,
    arguments: dict[str, Any],
    timestamp: datetime,
    agent_id: str = "default",
    result: str | None = None,
    error: str | None = None,
) -> None:
    """Log an AI agent action to the shared audit log."""
    log_mcp_action(
        action=action,
        tool=tool,
        arguments=arguments,
        timestamp=timestamp,
        agent_id=agent_id,
        result=result,
        error=error,
    )


def get_audit_logs(tail: int = 20, agent_id: str | None = None) -> list[dict[str, Any]]:
    """Read recent MCP audit log entries (most recent first)."""
    return read_audit_logs(tail=tail, agent_id=agent_id)


def get_audit_stats(days: int = 7) -> dict[str, Any]:
    """Get statistics from the shared audit log."""
    return _get_audit_stats(days=days)
