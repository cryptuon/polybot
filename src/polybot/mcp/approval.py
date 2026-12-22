"""Approval workflow for AI agent live trades.

When MCP_REQUIRE_APPROVAL=true, live trading requests are queued
for human approval before execution.
"""

import json
import logging
import sqlite3
import uuid
from datetime import datetime
from enum import Enum
from typing import Any

from polybot.db.sqlite_store import approval_transaction
from polybot.utils.time import as_utc, utcnow

logger = logging.getLogger(__name__)


class ApprovalStatus(str, Enum):
    """Status of a pending approval."""

    PENDING = "pending"
    EXECUTING = "executing"
    FAILED = "failed"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"


def _decode(row: sqlite3.Row) -> dict[str, Any]:
    record = dict(row)
    record["arguments"] = json.loads(record["arguments"])
    for key in ("created_at", "expires_at", "approved_at"):
        if record[key] is not None:
            record[key] = as_utc(datetime.fromisoformat(record[key]))
    return record


async def submit_for_approval(
    order_type: str,
    arguments: dict[str, Any],
    expires_at: datetime,
    agent_id: str = "default",
) -> dict[str, Any]:
    """Submit a live trade for human approval.

    Args:
        order_type: Type of order (submit_order, close_position)
        arguments: Order arguments
        expires_at: When the approval expires
        agent_id: Identifier for the AI agent

    Returns:
        Approval record with ID
    """
    approval_id = str(uuid.uuid4())[:8]

    approval = {
        "id": approval_id,
        "order_type": order_type,
        "arguments": arguments,
        "agent_id": agent_id,
        "status": ApprovalStatus.PENDING.value,
        "created_at": utcnow(),
        "expires_at": as_utc(expires_at),
        "approved_by": None,
        "approved_at": None,
        "rejection_reason": None,
    }

    with approval_transaction() as db:
        db.execute(
            """INSERT INTO mcp_approvals
               (id, order_type, arguments, agent_id, status, created_at, expires_at)
               VALUES (:id, :order_type, :arguments, :agent_id, :status, :created_at, :expires_at)""",
            {
                **approval,
                "arguments": json.dumps(arguments),
                "created_at": approval["created_at"].isoformat(),
                "expires_at": approval["expires_at"].isoformat(),
            },
        )

    logger.info(f"Trade submitted for approval: {approval_id}")

    return approval


async def approve_trade(approval_id: str, approved_by: str = "operator") -> dict[str, Any]:
    """Approve a pending trade.

    Args:
        approval_id: ID of the approval
        approved_by: Who approved (for audit)

    Returns:
        Updated approval record
    """
    # Reserve the request (pending -> executing) and commit before awaiting
    # execution, so a second approval cannot send the order again.
    approval = _decide(approval_id, ApprovalStatus.EXECUTING, approved_by)

    try:
        result = await _execute_approved_trade(approval)
        if not result.get("success"):
            raise RuntimeError(result.get("error") or "Execution failed")
    except Exception as exc:
        approval["status"] = ApprovalStatus.FAILED.value
        approval["execution_error"] = str(exc)
        raise
    else:
        approval["status"] = ApprovalStatus.APPROVED.value
    finally:
        _record_outcome(approval)

    logger.info(f"Trade approved and executed: {approval_id}")

    return {**approval, "execution_result": result}


async def reject_trade(
    approval_id: str,
    reason: str = "Rejected by operator",
    rejected_by: str = "operator",
) -> dict[str, Any]:
    """Reject a pending trade.

    Args:
        approval_id: ID of the approval
        reason: Reason for rejection
        rejected_by: Who rejected (for audit)

    Returns:
        Updated approval record
    """
    approval = _decide(approval_id, ApprovalStatus.REJECTED, rejected_by, reason)

    logger.info(f"Trade rejected: {approval_id} - {reason}")

    return approval


def _decide(
    approval_id: str, status: ApprovalStatus, operator: str, reason: str | None = None
) -> dict[str, Any]:
    # Acquire the write lock before checking the deadline. Commit before execution.
    with approval_transaction() as db:
        db.execute("BEGIN IMMEDIATE")
        now = utcnow()
        row = db.execute("SELECT * FROM mcp_approvals WHERE id = ?", (approval_id,)).fetchone()
        if row is None:
            raise ValueError(f"Approval not found: {approval_id}")
        approval = _decode(row)
        if now > approval["expires_at"]:
            status = ApprovalStatus.EXPIRED
        expired = status == ApprovalStatus.EXPIRED
        approval.update(
            status=status.value,
            approved_by=None if expired else operator,
            approved_at=None if expired else now,
            rejection_reason=None if expired else reason,
        )
        changed = db.execute(
            """UPDATE mcp_approvals
               SET status = :status, approved_by = :approved_by, approved_at = :approved_at,
                   rejection_reason = :rejection_reason
               WHERE id = :id AND status = 'pending'""",
            {**approval, "approved_at": None if expired else now.isoformat()},
        )
        if changed.rowcount != 1:
            raise ValueError(f"Approval is not pending: {row['status']}")

    if expired:
        raise ValueError("Approval has expired")
    return approval


def _record_outcome(approval: dict[str, Any]) -> None:
    """Move an executing approval to approved or failed."""
    with approval_transaction() as db:
        db.execute(
            """UPDATE mcp_approvals SET status = :status, execution_error = :execution_error
               WHERE id = :id AND status = 'executing'""",
            {
                "id": approval["id"],
                "status": approval["status"],
                "execution_error": approval.get("execution_error"),
            },
        )


def get_pending_approvals() -> list[dict[str, Any]]:
    """Expire stale requests and list pending approvals oldest first."""
    with approval_transaction() as db:
        db.execute(
            "UPDATE mcp_approvals SET status = 'expired' WHERE status = 'pending' AND expires_at < ?",
            (utcnow().isoformat(),),
        )
        return [
            _decode(row)
            for row in db.execute(
                "SELECT * FROM mcp_approvals WHERE status = 'pending' ORDER BY created_at"
            )
        ]


def get_approval(approval_id: str) -> dict[str, Any] | None:
    """Get a specific approval by ID."""
    with approval_transaction() as db:
        row = db.execute("SELECT * FROM mcp_approvals WHERE id = ?", (approval_id,)).fetchone()
        return _decode(row) if row else None


async def _execute_approved_trade(approval: dict[str, Any]) -> dict[str, Any]:
    """Execute an approved trade.

    Args:
        approval: Approval record

    Returns:
        Execution result
    """
    from polybot.db.executor_client import ExecutorClient

    order_type = approval["order_type"]
    args = approval["arguments"]

    client = ExecutorClient()
    await client.connect()

    try:
        if order_type == "submit_order":
            result = await client.submit_order(
                market_id=args["market_id"],
                side=args["side"],
                action=args["action"],
                size=args["size"],
                price=args.get("price"),
                confidence=args.get("confidence", 1.0),
                reason=args["reason"],
                source="ai_agent_approved",
            )
        elif order_type == "close_position":
            result = await client.close_position(
                position_id=args["position_id"],
                reason=args["reason"],
            )
        else:
            result = {"error": f"Unknown order type: {order_type}"}

        return result
    finally:
        await client.close()
