"""Unit tests for the shared polybot.audit module, redaction, rotation, and CLI."""

import json
import os
import stat
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from click.testing import CliRunner

from polybot.audit import (
    REDACTED,
    get_audit_log_path,
    log_order_decision,
    read_audit_logs,
    sanitize_audit_value,
    write_audit_entry,
)
from polybot.mcp.audit import audit_log as mcp_audit_log
from polybot.models.messages import Signal, SignalAction


def _fake_settings(
    tmp_path: Path,
    *,
    log_path: Path | None = None,
    max_bytes: int = 10 * 1024 * 1024,
    retention_days: int = 30,
    enabled: bool = True,
    private_key: str = "",
    api_key: str = "",
) -> SimpleNamespace:
    return SimpleNamespace(
        audit=SimpleNamespace(
            enabled=enabled,
            log_path=log_path,
            max_bytes=max_bytes,
            retention_days=retention_days,
        ),
        database=SimpleNamespace(
            sqlite_path=tmp_path / "custom_data" / "polybot.db",
        ),
        mcp=SimpleNamespace(
            audit_log_enabled=True,
            ai_trading_mode="shadow",
        ),
        polymarket=SimpleNamespace(
            private_key=private_key,
            api_key=api_key,
            api_secret="",
            api_passphrase="",
        ),
        auth=SimpleNamespace(jwt_secret=""),
        binance=SimpleNamespace(api_key="", api_secret=""),
        kalshi=SimpleNamespace(api_key="", private_key=""),
        opinion=SimpleNamespace(private_key=""),
        anthropic_api_key="",
        openai_api_key="",
        perplexity_api_key="",
    )


class TestAuditPathResolution:
    """Tests for AUDIT_LOG_PATH and configured data-dir default."""

    def test_defaults_to_configured_data_dir_not_cwd(self, tmp_path: Path) -> None:
        settings = _fake_settings(tmp_path, log_path=None)
        with patch("polybot.audit.get_settings", return_value=settings):
            assert get_audit_log_path() == tmp_path / "custom_data" / "audit.jsonl"

    def test_audit_log_path_override(self, tmp_path: Path) -> None:
        explicit = tmp_path / "var" / "orders.jsonl"
        settings = _fake_settings(tmp_path, log_path=explicit)
        with patch("polybot.audit.get_settings", return_value=settings):
            assert get_audit_log_path() == explicit


class TestSecretRedaction:
    """Secrets and API keys must never appear in audit log entries."""

    @pytest.mark.asyncio
    async def test_secrets_and_api_keys_redacted_in_jsonl(self, tmp_path: Path) -> None:
        audit_file = tmp_path / "audit.jsonl"
        eth_key = "a" * 64
        configured_secret = "super-secret-poly-key-987654321"
        settings = _fake_settings(
            tmp_path,
            log_path=audit_file,
            private_key=eth_key,
            api_key=configured_secret,
        )

        with patch("polybot.audit.get_settings", return_value=settings):
            await mcp_audit_log(
                action="tool_call",
                tool="submit_order",
                arguments={
                    "token_id": "tok-yes-12345",
                    "api_key": "sk-ant-api03-abcdefghijklmnop",
                    "private_key": f"0x{eth_key}",
                    "passphrase": "my-secret-passphrase",
                    "headers": {
                        "Authorization": "Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig1234567890"
                    },
                    "note": f"leaked key {configured_secret} and sk-live1234567890abcdef",
                },
                timestamp=datetime.now(UTC),
                agent_id="claude-agent",
            )

        raw = audit_file.read_text(encoding="utf-8")
        assert "sk-ant-api03" not in raw
        assert "sk-live1234567890abcdef" not in raw
        assert eth_key not in raw
        assert "my-secret-passphrase" not in raw
        assert "eyJhbGciOiJIUzI1NiJ9" not in raw
        assert configured_secret not in raw
        assert REDACTED in raw

        # Polymarket token_id is a market identifier, not a secret, and must remain intact
        entry = json.loads(raw.strip())
        assert entry["arguments"]["token_id"] == "tok-yes-12345"
        assert entry["arguments"]["api_key"] == REDACTED
        assert entry["arguments"]["private_key"] == REDACTED
        assert entry["arguments"]["passphrase"] == REDACTED

    def test_sanitize_preserves_safe_token_counters(self) -> None:
        cleaned = sanitize_audit_value(
            {"token_id": "123", "max_tokens": 1024, "api_token": "secret-val"},
            _configured_secrets=[],
        )
        assert cleaned == {"token_id": "123", "max_tokens": 1024, "api_token": REDACTED}

    def test_public_identifiers_survive_but_configured_secrets_do_not(self) -> None:
        market_id = "0x" + "ab" * 32
        order_id = "0x" + "cd" * 32
        token_id = "0x" + "ef" * 32
        secret = "99" * 32
        assert sanitize_audit_value(
            {
                "market_id": market_id,
                "order_id": order_id,
                "token_id": token_id,
                "tokens": 42,
                "nested": {"market_id": "0x" + secret},
                "note": f"key {secret} and {market_id}",
            },
            _configured_secrets=[secret],
        ) == {
            "market_id": market_id,
            "order_id": order_id,
            "token_id": token_id,
            "tokens": 42,
            "nested": {"market_id": "0x" + REDACTED},
            "note": f"key {REDACTED} and {REDACTED}",
        }


def test_audit_write_does_not_raise_when_parent_is_a_file(tmp_path: Path, caplog) -> None:
    parent = tmp_path / "not-a-directory"
    parent.touch()
    settings = _fake_settings(tmp_path, log_path=parent / "audit.jsonl")
    with patch("polybot.audit.get_settings", return_value=settings):
        write_audit_entry({"action": "test"})
    assert "Failed to write audit log" in caplog.text


@pytest.mark.skipif(os.name != "posix", reason="POSIX permission bits")
def test_audit_directory_and_file_are_private(tmp_path: Path) -> None:
    path = tmp_path / "private" / "audit.jsonl"
    settings = _fake_settings(tmp_path, log_path=path)
    with patch("polybot.audit.get_settings", return_value=settings):
        write_audit_entry({"action": "test"})
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


class TestMCPAndStrategyAuditEntries:
    """Both MCP tool calls and strategy order decisions write to the shared audit log."""

    @pytest.mark.asyncio
    async def test_mcp_call_writes_shared_audit_entry(self, tmp_path: Path) -> None:
        audit_file = tmp_path / "audit.jsonl"
        settings = _fake_settings(tmp_path, log_path=audit_file)

        with patch("polybot.audit.get_settings", return_value=settings):
            await mcp_audit_log(
                action="tool_call",
                tool="list_markets",
                arguments={"limit": 10},
                timestamp=datetime.now(UTC),
                agent_id="agent-42",
                result="ok",
            )
            entries = read_audit_logs(tail=10)

        assert len(entries) == 1
        assert entries[0]["action"] == "tool_call"
        assert entries[0]["actor"] == "agent-42"
        assert entries[0]["actor_type"] == "mcp_agent"
        assert entries[0]["tool"] == "list_markets"
        assert entries[0]["result"] == "ok"

    @pytest.mark.asyncio
    async def test_strategy_shadow_and_live_orders_write_audit_entries(
        self, tmp_path: Path
    ) -> None:
        from polybot.services.executor import ExecutorService

        audit_file = tmp_path / "audit.jsonl"
        settings = _fake_settings(tmp_path, log_path=audit_file)

        # Build a minimal ExecutorService instance without NNG/DB sockets
        executor = ExecutorService.__new__(ExecutorService)
        executor._logger = MagicMock()
        executor._logs_client = None
        executor._ws_manager = None
        executor._pending_orders = {}
        executor._order_lock = MagicMock()
        executor._order_lock.__aenter__ = AsyncMock(return_value=None)
        executor._order_lock.__aexit__ = AsyncMock(return_value=None)
        executor._publish_event = AsyncMock()

        shadow_trade = SimpleNamespace(id="shadow-001", simulated_fill_price=0.45)
        executor._shadow_tracker = MagicMock()
        executor._shadow_tracker.simulate_signal.return_value = shadow_trade
        executor._shadow_tracker.get_stats.return_value = {
            "total_realized_pnl": 0.0,
            "total_unrealized_pnl": 0.0,
            "total_trades": 1,
        }

        signal = Signal(
            strategy="arbitrage",
            market_id="mkt-arb-1",
            token_id="tok-yes-1",
            action=SignalAction.BUY,
            price=0.45,
            size=50.0,
            reason="YES+NO < 1.0",
            confidence=0.95,
        )

        with patch("polybot.audit.get_settings", return_value=settings):
            # 1. Shadow mode order decision
            executor._is_shadow_mode = AsyncMock(return_value=True)
            shadow_res = await executor._execute_signal(signal)
            assert shadow_res["success"] is True

            # 2. Live mode order rejected by risk manager
            executor._is_shadow_mode = AsyncMock(return_value=False)
            executor._validate_risk = MagicMock(return_value=False)
            rejected_res = await executor._execute_signal(signal)
            assert rejected_res["success"] is False

            # 3. Live mode order approved and placed
            executor._validate_risk = MagicMock(return_value=True)
            executor._client = MagicMock(
                has_private_key=False,
                place_order=AsyncMock(return_value={"orderID": "ord-live-99", "orderHash": "0xh"}),
            )
            executor._state_client = MagicMock(save_order=AsyncMock())
            live_res = await executor._execute_signal(signal)
            assert live_res["success"] is True
            assert live_res["order_id"] == "ord-live-99"

            entries = read_audit_logs(tail=10)

        assert len(entries) == 3
        # read_audit_logs returns most recent first
        live_entry, rejected_entry, shadow_entry = entries

        assert shadow_entry["action"] == "order_decision"
        assert shadow_entry["actor"] == "arbitrage"
        assert shadow_entry["venue"] == "polymarket"
        assert shadow_entry["market_id"] == "mkt-arb-1"
        assert shadow_entry["token_id"] == "tok-yes-1"
        assert shadow_entry["side"] == "BUY"
        assert shadow_entry["size"] == 50.0
        assert shadow_entry["price"] == 0.45
        assert shadow_entry["mode"] == "shadow"
        assert shadow_entry["risk_outcome"] == "skipped_shadow"
        assert shadow_entry["order_id"] == "shadow-001"
        assert shadow_entry["result"] == "simulated"

        assert rejected_entry["mode"] == "live"
        assert rejected_entry["risk_outcome"] == "rejected"
        assert rejected_entry["result"] == "rejected"
        assert rejected_entry["error"] == "Risk limit exceeded"

        assert live_entry["mode"] == "live"
        assert live_entry["risk_outcome"] == "approved"
        assert live_entry["order_id"] == "ord-live-99"
        assert live_entry["result"] == "placed"


class TestRotationAndRetention:
    """Tests for size-based rotation and AUDIT_RETENTION_DAYS pruning."""

    def test_size_rotation_and_retention_pruning(self, tmp_path: Path) -> None:
        audit_file = tmp_path / "audit.jsonl"
        old_archive = tmp_path / "audit.20200101T000000000000Z.jsonl"
        old_archive.write_text('{"old": true}\n', encoding="utf-8")
        old_mtime = time.time() - (40 * 86400)
        os.utime(old_archive, (old_mtime, old_mtime))

        settings = _fake_settings(
            tmp_path,
            log_path=audit_file,
            max_bytes=120,
            retention_days=30,
        )

        with patch("polybot.audit.get_settings", return_value=settings):
            log_order_decision(
                actor="arbitrage",
                venue="polymarket",
                market_id="mkt-1",
                token_id="tok-1",
                side="BUY",
                size=10.0,
                price=0.5,
                mode="shadow",
                risk_outcome="skipped_shadow",
                result="simulated",
            )
            # First write exceeds 120 bytes; second write triggers rotation + pruning
            log_order_decision(
                actor="arbitrage",
                venue="polymarket",
                market_id="mkt-2",
                token_id="tok-2",
                side="SELL",
                size=20.0,
                price=0.6,
                mode="shadow",
                risk_outcome="skipped_shadow",
                result="simulated",
            )

        assert not old_archive.exists()
        rotated_files = [p for p in tmp_path.glob("audit.*.jsonl") if p != audit_file]
        assert len(rotated_files) == 1
        assert audit_file.exists()


class TestAuditCLI:
    """Tests for `polybot audit tail` and `--json`."""

    def test_cli_audit_tail_json_and_table(self, tmp_path: Path) -> None:
        from polybot.cli import cli

        audit_file = tmp_path / "audit.jsonl"
        settings = _fake_settings(tmp_path, log_path=audit_file)

        with patch("polybot.audit.get_settings", return_value=settings):
            log_order_decision(
                actor="stat_arb",
                venue="polymarket",
                market_id="mkt-cli-1",
                token_id="tok-cli-1",
                side="BUY",
                size=25.0,
                price=0.4,
                mode="shadow",
                risk_outcome="skipped_shadow",
                order_id="sh-1",
                result="simulated",
            )

            runner = CliRunner()
            json_res = runner.invoke(cli, ["audit", "tail", "--json", "-n", "5"])
            assert json_res.exit_code == 0, json_res.output
            parsed = [json.loads(line) for line in json_res.output.strip().splitlines()]
            assert len(parsed) == 1
            assert parsed[0]["actor"] == "stat_arb"
            assert parsed[0]["market_id"] == "mkt-cli-1"

            table_res = runner.invoke(cli, ["audit", "tail", "-n", "5"])
            assert table_res.exit_code == 0, table_res.output
            assert "stat_arb" in table_res.output
            assert "order_decision" in table_res.output
