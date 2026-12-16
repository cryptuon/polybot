"""Unified JSONL audit log for PolyBot.

Records both MCP agent tool calls and order decisions (strategy, CLI, shadow,
and live) to a single append-only JSONL file with secret redaction, optional
size-based rotation, and retention pruning.
"""

import json
import logging
import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from polybot.config import get_settings

logger = logging.getLogger(__name__)

REDACTED = "[REDACTED]"

# Keys that are domain identifiers / counters, NOT credentials
_SAFE_KEY_NAMES = frozenset(
    {
        "token_id",
        "outcome_token",
        "outcome_token_id",
        "yes_token_id",
        "no_token_id",
        "max_tokens",
        "max_tokens_per_day",
        "total_tokens",
        "total_tokens_used",
        "daily_tokens_used",
        "input_tokens",
        "output_tokens",
    }
)

_SENSITIVE_KEY_SUBSTRINGS = (
    "secret",
    "private_key",
    "apikey",
    "api_key",
    "passphrase",
    "password",
    "passwd",
    "authorization",
    "credential",
    "jwt",
    "bearer",
    "access_key",
    "signing_key",
    "token",
)

# Common inline secret / key patterns inside free-form strings
_SECRET_VALUE_PATTERNS = (
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{10,}"),
    re.compile(r"sk-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9\-._~+/]+=*"),
    re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),
)
_HEX_SECRET_PATTERN = re.compile(r"\b(?:0x)?[0-9a-fA-F]{64}\b")
_PUBLIC_ID_PATTERN = re.compile(r"0x[0-9a-fA-F]{64}")
_PUBLIC_ID_KEYS = frozenset({"market_id", "order_id", "token_id"})


def _is_sensitive_key(key: str) -> bool:
    """Return True if a dictionary key looks like it holds a secret."""
    normalized = key.lower().strip()
    if normalized in _SAFE_KEY_NAMES:
        return False
    return any(sub in normalized for sub in _SENSITIVE_KEY_SUBSTRINGS)


def _configured_secret_values() -> list[str]:
    """Collect non-empty secret strings from current settings for scrubbing."""
    try:
        settings = get_settings()
    except Exception:
        return []

    candidates = [
        getattr(getattr(settings, "polymarket", None), "private_key", ""),
        getattr(getattr(settings, "polymarket", None), "api_key", ""),
        getattr(getattr(settings, "polymarket", None), "api_secret", ""),
        getattr(getattr(settings, "polymarket", None), "api_passphrase", ""),
        getattr(getattr(settings, "auth", None), "jwt_secret", ""),
        getattr(getattr(settings, "binance", None), "api_key", ""),
        getattr(getattr(settings, "binance", None), "api_secret", ""),
        getattr(getattr(settings, "kalshi", None), "api_key", ""),
        getattr(getattr(settings, "kalshi", None), "private_key", ""),
        getattr(getattr(settings, "opinion", None), "private_key", ""),
        getattr(settings, "anthropic_api_key", ""),
        getattr(settings, "openai_api_key", ""),
        getattr(settings, "perplexity_api_key", ""),
    ]
    return [v for v in candidates if isinstance(v, str) and len(v) >= 8]


def _redact_string(value: str, configured_secrets: list[str], *, public_id: bool = False) -> str:
    """Scrub secret patterns and configured secret values from a string."""
    result = value
    for secret in configured_secrets:
        if secret in result:
            result = result.replace(secret, REDACTED)
    for pattern in _SECRET_VALUE_PATTERNS:
        result = pattern.sub(REDACTED, result)
    # Keep generic hexadecimal secret detection for free-form text.
    if not public_id:
        result = _HEX_SECRET_PATTERN.sub(REDACTED, result)
    return result


def sanitize_audit_value(value: Any, _configured_secrets: list[str] | None = None) -> Any:
    """Recursively redact secrets and API keys from any audit payload."""
    secrets = (
        _configured_secrets if _configured_secrets is not None else _configured_secret_values()
    )

    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if key_str == "tokens" and type(v) is int:
                sanitized[key_str] = v
            elif _is_sensitive_key(key_str):
                sanitized[key_str] = REDACTED
            elif (
                key_str in _PUBLIC_ID_KEYS
                and isinstance(v, str)
                and _PUBLIC_ID_PATTERN.fullmatch(v)
            ):
                sanitized[key_str] = _redact_string(v, secrets, public_id=True)
            else:
                sanitized[key_str] = sanitize_audit_value(v, secrets)
        return sanitized
    if isinstance(value, list):
        return [sanitize_audit_value(item, secrets) for item in value]
    if isinstance(value, tuple):
        return [sanitize_audit_value(item, secrets) for item in value]
    if isinstance(value, str):
        return _redact_string(value, secrets)
    return value


def get_audit_log_path() -> Path:
    """Resolve the configured audit log path.

    Precedence:
    1. ``AUDIT_LOG_PATH`` (``settings.audit.log_path``)
    2. ``<configured data dir>/audit.jsonl`` (derived from ``settings.database.sqlite_path``)
    """
    settings = get_settings()
    audit_cfg = getattr(settings, "audit", None)
    if audit_cfg is not None and audit_cfg.log_path is not None:
        return Path(audit_cfg.log_path)

    db_cfg = getattr(settings, "database", None)
    if db_cfg is not None and getattr(db_cfg, "sqlite_path", None) is not None:
        data_dir = Path(db_cfg.sqlite_path).parent
    else:
        data_dir = Path("./data")
    return data_dir / "audit.jsonl"


def _rotate_and_prune(audit_file: Path, max_bytes: int, retention_days: int) -> None:
    """Rotate the audit log when it reaches ``max_bytes`` and prune old archives."""
    if max_bytes > 0 and audit_file.exists():
        try:
            if audit_file.stat().st_size >= max_bytes:
                stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
                rotated = audit_file.with_name(f"{audit_file.stem}.{stamp}{audit_file.suffix}")
                os.replace(audit_file, rotated)
        except OSError as e:
            logger.error(f"Failed to rotate audit log: {e}")

    if retention_days > 0 and audit_file.parent.exists():
        cutoff_ts = (datetime.now(UTC) - timedelta(days=retention_days)).timestamp()
        pattern = f"{audit_file.stem}.*{audit_file.suffix}"
        for archive in audit_file.parent.glob(pattern):
            if archive == audit_file:
                continue
            try:
                if archive.stat().st_mtime < cutoff_ts:
                    archive.unlink()
            except OSError as e:
                logger.warning(f"Failed to prune rotated audit log {archive}: {e}")


def _open_private_audit(path: str, flags: int) -> int:
    """Create new audit files without granting access to group or others."""
    return os.open(path, flags, 0o600)


def write_audit_entry(entry: dict[str, Any]) -> None:
    """Sanitize and append a JSONL entry without masking the caller's result."""
    try:
        settings = get_settings()
        audit_cfg = getattr(settings, "audit", None)
        if audit_cfg is not None and not audit_cfg.enabled:
            return

        audit_file = get_audit_log_path()
        audit_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)

        max_bytes = getattr(audit_cfg, "max_bytes", 0) if audit_cfg is not None else 0
        retention_days = getattr(audit_cfg, "retention_days", 0) if audit_cfg is not None else 0
        _rotate_and_prune(audit_file, max_bytes=max_bytes, retention_days=retention_days)

        if "timestamp" not in entry:
            entry = {"timestamp": datetime.now(UTC).isoformat(), **entry}

        sanitized = sanitize_audit_value(entry)
        with open(audit_file, "a", encoding="utf-8", opener=_open_private_audit) as f:
            f.write(json.dumps(sanitized, default=str) + "\n")
    except Exception as e:
        # Exception details can themselves contain a path or sensitive value.
        logger.error("Failed to write audit log (%s)", type(e).__name__)


def log_order_decision(
    *,
    actor: str,
    venue: str,
    market_id: str | None = None,
    token_id: str | None = None,
    side: str,
    size: float,
    price: float,
    mode: str,
    risk_outcome: str,
    order_id: str | None = None,
    result: str | None = None,
    reason: str | None = None,
    error: str | None = None,
    actor_type: str = "strategy",
    timestamp: datetime | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    """Record an order decision (strategy, CLI, or agent) in the shared audit log."""
    ts = timestamp or datetime.now(UTC)
    entry: dict[str, Any] = {
        "timestamp": ts.isoformat(),
        "action": "order_decision",
        "actor": actor,
        "actor_type": actor_type,
        "venue": venue,
        "market_id": market_id,
        "token_id": token_id,
        "side": side,
        "size": size,
        "price": price,
        "mode": mode,
        "risk_outcome": risk_outcome,
    }
    if order_id is not None:
        entry["order_id"] = order_id
    if result is not None:
        entry["result"] = result
    if reason is not None:
        entry["reason"] = reason
    if error is not None:
        entry["error"] = error
    if metadata:
        entry["metadata"] = metadata

    write_audit_entry(entry)


def log_mcp_action(
    *,
    action: str,
    tool: str,
    arguments: dict[str, Any],
    timestamp: datetime | None = None,
    agent_id: str = "default",
    result: str | None = None,
    error: str | None = None,
) -> None:
    """Record an MCP agent action in the shared audit log."""
    settings = get_settings()
    if not settings.mcp.audit_log_enabled:
        return

    ts = timestamp or datetime.now(UTC)
    entry: dict[str, Any] = {
        "timestamp": ts.isoformat(),
        "action": action,
        "actor": agent_id,
        "actor_type": "mcp_agent",
        "agent_id": agent_id,
        "tool": tool,
        "arguments": arguments,
        "ai_trading_mode": settings.mcp.ai_trading_mode,
    }
    if result is not None:
        entry["result"] = result
    if error is not None:
        entry["error"] = error

    write_audit_entry(entry)


def read_audit_logs(
    tail: int = 20,
    *,
    actor: str | None = None,
    agent_id: str | None = None,
    action: str | None = None,
) -> list[dict[str, Any]]:
    """Read recent audit log entries (most recent first)."""
    audit_file = get_audit_log_path()
    if not audit_file.exists():
        return []

    entries: list[dict[str, Any]] = []
    try:
        with open(audit_file, encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                entry = json.loads(line)
                if actor is not None and entry.get("actor") != actor:
                    continue
                if agent_id is not None and entry.get("agent_id") != agent_id:
                    continue
                if action is not None and entry.get("action") != action:
                    continue
                entries.append(entry)
    except Exception as e:
        logger.error(f"Failed to read audit log: {e}")
        return []

    if tail <= 0:
        return []
    return entries[-tail:][::-1]


def get_audit_stats(days: int = 7) -> dict[str, Any]:
    """Get summary statistics from the shared audit log."""
    cutoff = datetime.now(UTC) - timedelta(days=days)
    audit_file = get_audit_log_path()

    if not audit_file.exists():
        return {"total_actions": 0, "period_days": days}

    total = 0
    by_tool: dict[str, int] = {}
    by_action: dict[str, int] = {}
    errors = 0

    try:
        with open(audit_file, encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                entry = json.loads(line)
                raw_ts = entry["timestamp"]
                ts = datetime.fromisoformat(raw_ts)
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=UTC)
                if ts >= cutoff:
                    total += 1
                    tool = entry.get("tool") or entry.get("actor") or "unknown"
                    action_name = entry.get("action", "unknown")
                    by_tool[tool] = by_tool.get(tool, 0) + 1
                    by_action[action_name] = by_action.get(action_name, 0) + 1
                    if entry.get("error"):
                        errors += 1
    except Exception as e:
        logger.error(f"Failed to analyze audit log: {e}")

    return {
        "period_days": days,
        "total_actions": total,
        "by_tool": by_tool,
        "by_action": by_action,
        "errors": errors,
    }
