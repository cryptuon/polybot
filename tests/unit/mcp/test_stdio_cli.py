"""The MCP CLI must keep stdout clean for JSON-RPC clients."""

import json
import os
import subprocess
import sys


def run_mcp(*args: str, enabled: bool, request: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "polybot.cli", "mcp", "start", *args],
        input=request,
        capture_output=True,
        text=True,
        timeout=15,
        env={**os.environ, "MCP_ENABLED": str(enabled).lower(), "AUTH_ENABLED": "false"},
        check=False,
    )


def test_initialize_writes_only_json_rpc_to_stdout() -> None:
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "1.0"},
        },
    }

    result = run_mcp(enabled=True, request=json.dumps(request) + "\n")

    assert result.returncode == 0, result.stderr
    messages = [json.loads(line) for line in result.stdout.splitlines()]
    assert messages
    assert messages[0]["jsonrpc"] == "2.0"
    assert messages[0]["id"] == 1
    assert "result" in messages[0]
    assert "Starting MCP server" in result.stderr


def test_disabled_server_reports_to_stderr_only() -> None:
    result = run_mcp(enabled=False)

    assert result.returncode != 0
    assert result.stdout == ""
    assert "MCP server is disabled" in result.stderr


def test_stdio_command_rejects_unused_network_options() -> None:
    for option in ("--host", "--port"):
        result = run_mcp(option, "1234", enabled=True)
        assert result.returncode != 0
        assert "No such option" in result.stderr
        assert result.stdout == ""
