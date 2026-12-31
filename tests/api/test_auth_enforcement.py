"""API authentication is enforced on every route outside an explicit allowlist."""

import logging
import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi.routing import APIRoute, APIWebSocketRoute
from fastapi.testclient import TestClient
from starlette.routing import Mount, Route
from starlette.websockets import WebSocketDisconnect

from polybot.api import auth as auth_module
from polybot.api.app import create_app
from polybot.api.auth import hash_api_key
from polybot.config import reload_settings

API_KEY = "pb_test-key-for-auth-enforcement"

# Routes that are public by design.
PUBLIC_PATHS = {"/", "/health", "/health/live", "/health/ready", "/metrics"}
# FastAPI's generated docs: schema only, no data and no actions.
DOCS_PATHS = {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}
# Static dashboard assets, mounted when a bundled UI is present.
PUBLIC_MOUNTS = {"/ui"}

# Representative state-changing and read routes (method, path, json body).
PROTECTED_REQUESTS: list[tuple[str, str, Any]] = [
    ("POST", "/api/orders", {"token_id": "t", "side": "BUY", "price": 0.5, "size": 1}),
    ("DELETE", "/api/orders", None),
    ("DELETE", "/api/orders/abc", None),
    ("GET", "/api/orders", None),
    ("GET", "/api/strategies", None),
    ("POST", "/api/strategies/arbitrage/toggle", {"enabled": True}),
    ("POST", "/api/strategies/arbitrage/shadow", {"shadow": False}),
    ("POST", "/api/mcp/pending/abc/approve", {"approved_by": "test"}),
    ("POST", "/api/mcp/pending/abc/reject", {"rejected_by": "test"}),
    ("PUT", "/api/mcp/settings", {}),
    ("PUT", "/api/settings", {}),
    ("POST", "/api/settings/reload", None),
    ("POST", "/api/shadow/reset", None),
    ("POST", "/api/positions/1/close", None),
]


@pytest.fixture
def isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> pytest.MonkeyPatch:
    """Keep databases and IPC out of the working tree and ignore any local .env."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SQLITE_PATH", str(tmp_path / "polybot.db"))
    monkeypatch.setenv("DUCKDB_PATH", str(tmp_path / "analytics.duckdb"))
    monkeypatch.setenv("STRATEGY_LOGS_PATH", str(tmp_path / "strategy_logs.duckdb"))
    monkeypatch.setenv("POLYMARKET_PRIVATE_KEY", "")
    monkeypatch.delenv("POLYBOT_ALLOW_INSECURE_API", raising=False)
    monkeypatch.delenv("AUTH_JWT_SECRET", raising=False)
    return monkeypatch


@pytest.fixture
def auth_env(isolated_env: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    isolated_env.setenv("AUTH_ENABLED", "true")
    isolated_env.setenv("AUTH_API_KEYS_HASH", hash_api_key(API_KEY))
    reload_settings()
    return isolated_env


@pytest.fixture
def auth_client(auth_env: pytest.MonkeyPatch) -> TestClient:
    return TestClient(create_app())


def _request(client: TestClient, method: str, path: str, **kwargs: Any) -> Any:
    """Send a request, failing (not hanging) if a handler runs without auth.

    Some handlers wait on backend services that are not running in tests. If
    auth is not enforced the request reaches them and blocks, so a timeout
    counts as "not rejected".
    """
    result: dict[str, Any] = {}

    def run() -> None:
        try:
            result["response"] = client.request(method, path, **kwargs)
        except Exception as exc:  # pragma: no cover - surfaced below
            result["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(timeout=10)
    if thread.is_alive():
        pytest.fail(f"{method} {path} reached its handler instead of being rejected")
    if "error" in result:
        raise result["error"]
    return result["response"]


@pytest.mark.parametrize(("method", "path", "body"), PROTECTED_REQUESTS)
def test_protected_route_rejects_missing_credentials(
    auth_client: TestClient, method: str, path: str, body: Any
) -> None:
    response = _request(auth_client, method, path, json=body)
    assert response.status_code == 401, response.text


@pytest.mark.parametrize(("method", "path", "body"), PROTECTED_REQUESTS)
def test_protected_route_rejects_wrong_api_key(
    auth_client: TestClient, method: str, path: str, body: Any
) -> None:
    response = _request(auth_client, method, path, json=body, headers={"X-API-Key": "pb_wrong"})
    assert response.status_code == 401, response.text


def test_api_key_query_parameter_is_not_accepted_on_http_routes(
    auth_client: TestClient,
) -> None:
    response = _request(auth_client, "GET", f"/api/mcp/status?api_key={API_KEY}")
    assert response.status_code == 401


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/mcp/status"),
        ("GET", "/api/mcp/pending"),
        ("GET", "/api/settings/system"),
        ("POST", "/api/settings/reload"),
    ],
)
def test_valid_api_key_is_accepted(auth_client: TestClient, method: str, path: str) -> None:
    response = _request(auth_client, method, path, headers={"X-API-Key": API_KEY})
    assert response.status_code == 200, response.text


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/api/mcp/pending/abc/approve", {"approved_by": "test"}),
        ("POST", "/api/positions/not-an-int/close", None),
    ],
)
def test_valid_api_key_passes_auth_on_state_changing_routes(
    auth_client: TestClient, method: str, path: str, body: Any
) -> None:
    response = _request(auth_client, method, path, json=body, headers={"X-API-Key": API_KEY})
    assert response.status_code != 401, response.text


@pytest.mark.parametrize("path", sorted(PUBLIC_PATHS))
def test_public_routes_stay_open(auth_client: TestClient, path: str) -> None:
    response = _request(auth_client, "GET", path)
    assert response.status_code != 401, response.text


def _ping(ws: Any) -> Any:
    """Exchange a ping; a rejected handshake raises WebSocketDisconnect first."""
    ws.send_json({"type": "ping"})
    return ws.receive_json()


def _route_requires_auth(route: APIRoute | APIWebSocketRoute) -> bool:
    stack = list(route.dependant.dependencies)
    while stack:
        dep = stack.pop()
        if dep.call is auth_module.require_auth:
            return True
        stack.extend(dep.dependencies)
    return False


def test_every_non_allowlisted_route_requires_auth(auth_env: pytest.MonkeyPatch) -> None:
    """New routes must not slip through without authentication."""
    app = create_app()
    unprotected = []
    for route in app.routes:
        path = getattr(route, "path", "")
        if isinstance(route, APIRoute):
            if path in PUBLIC_PATHS:
                continue
            if not _route_requires_auth(route):
                unprotected.append(f"{sorted(route.methods)} {path}")
        elif isinstance(route, APIWebSocketRoute):
            # WebSocket routes authenticate inside the handler; check behaviour.
            client = TestClient(app)
            with pytest.raises(WebSocketDisconnect), client.websocket_connect(path) as ws:
                _ping(ws)
        elif isinstance(route, Mount):
            assert path in PUBLIC_MOUNTS, f"unexpected mount {path}"
        elif isinstance(route, Route):
            assert path in DOCS_PATHS, f"unexpected non-API route {path}"
        else:  # pragma: no cover
            pytest.fail(f"unknown route type {type(route).__name__} at {path}")
    assert not unprotected, f"routes without authentication: {unprotected}"


def test_websocket_rejects_missing_credentials(auth_client: TestClient) -> None:
    with pytest.raises(WebSocketDisconnect), auth_client.websocket_connect("/ws") as ws:
        _ping(ws)


def test_websocket_rejects_wrong_api_key(auth_client: TestClient) -> None:
    with (
        pytest.raises(WebSocketDisconnect),
        auth_client.websocket_connect("/ws?api_key=pb_wrong") as ws,
    ):
        _ping(ws)


@pytest.mark.parametrize(
    "connect_kwargs",
    [{"url": f"/ws?api_key={API_KEY}"}, {"url": "/ws", "headers": {"X-API-Key": API_KEY}}],
)
def test_websocket_accepts_valid_api_key(
    auth_client: TestClient, connect_kwargs: dict[str, Any]
) -> None:
    url = connect_kwargs.pop("url")
    with auth_client.websocket_connect(url, **connect_kwargs) as ws:
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}


def test_auth_disabled_keeps_routes_open(isolated_env: pytest.MonkeyPatch) -> None:
    isolated_env.setenv("AUTH_ENABLED", "false")
    reload_settings()
    client = TestClient(create_app())
    assert _request(client, "GET", "/api/mcp/status").status_code == 200
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}


# ---------------------------------------------------------------------------
# Log redaction of the WebSocket query parameter
# ---------------------------------------------------------------------------


def test_uvicorn_logs_redact_websocket_api_key() -> None:
    create_app()  # installs the filter
    record = logging.LogRecord(
        "uvicorn.error",
        logging.INFO,
        __file__,
        0,
        '%s - "WebSocket %s" [accepted]',
        ("127.0.0.1:5000", f"/ws?api_key={API_KEY}&x=1"),
        None,
    )
    for flt in logging.getLogger("uvicorn.error").filters:
        flt.filter(record)
    message = record.getMessage()
    assert API_KEY not in message
    assert "api_key=[REDACTED]&x=1" in message


# ---------------------------------------------------------------------------
# Startup checks
# ---------------------------------------------------------------------------


def _check(host: str) -> None:
    from polybot.api_startup import check_api_startup

    reload_settings()
    check_api_startup(host)


def test_startup_refuses_auth_disabled_on_public_host(isolated_env: pytest.MonkeyPatch) -> None:
    from polybot.api_startup import InsecureAPIConfigError

    isolated_env.setenv("AUTH_ENABLED", "false")
    for host in ("0.0.0.0", "::", "192.168.1.10", "example.com"):
        with pytest.raises(InsecureAPIConfigError, match="POLYBOT_ALLOW_INSECURE_API"):
            _check(host)


def test_startup_allows_auth_disabled_on_loopback(isolated_env: pytest.MonkeyPatch) -> None:
    isolated_env.setenv("AUTH_ENABLED", "false")
    for host in ("127.0.0.1", "localhost", "::1", "127.0.0.2"):
        _check(host)


def test_startup_insecure_opt_out(isolated_env: pytest.MonkeyPatch) -> None:
    isolated_env.setenv("AUTH_ENABLED", "false")
    isolated_env.setenv("POLYBOT_ALLOW_INSECURE_API", "true")
    _check("0.0.0.0")


def test_startup_refuses_auth_enabled_without_credentials(
    isolated_env: pytest.MonkeyPatch,
) -> None:
    from polybot.api_startup import InsecureAPIConfigError

    isolated_env.setenv("AUTH_ENABLED", "true")
    isolated_env.setenv("AUTH_API_KEYS_HASH", " , ")
    for host in ("127.0.0.1", "0.0.0.0"):
        with pytest.raises(InsecureAPIConfigError, match="AUTH_API_KEYS_HASH nor AUTH_JWT_SECRET"):
            _check(host)


@pytest.mark.parametrize(
    ("name", "value"),
    [("AUTH_API_KEYS_HASH", hash_api_key(API_KEY)), ("AUTH_JWT_SECRET", "s" * 32)],
)
def test_startup_allows_auth_enabled_with_credentials(
    isolated_env: pytest.MonkeyPatch, name: str, value: str
) -> None:
    isolated_env.setenv("AUTH_ENABLED", "true")
    isolated_env.setenv(name, value)
    _check("0.0.0.0")


def test_cli_api_refuses_insecure_start(
    isolated_env: pytest.MonkeyPatch,
) -> None:
    from click.testing import CliRunner

    from polybot.cli import cli

    isolated_env.setenv("AUTH_ENABLED", "false")
    reload_settings()
    started: list[str] = []
    isolated_env.setattr("uvicorn.run", lambda *a, **k: started.append("run"))
    result = CliRunner().invoke(cli, ["api", "--host", "0.0.0.0"])
    assert result.exit_code != 0
    assert "Refusing to start" in result.output
    assert not started


def test_api_service_refuses_insecure_start(isolated_env: pytest.MonkeyPatch) -> None:
    import asyncio

    from polybot.api_startup import InsecureAPIConfigError
    from polybot.services.api_service import APIService

    isolated_env.setenv("AUTH_ENABLED", "false")
    isolated_env.setenv("API_HOST", "0.0.0.0")
    reload_settings()
    with pytest.raises(InsecureAPIConfigError):
        asyncio.run(APIService()._on_start())


def test_valid_jwt_is_accepted(auth_env: pytest.MonkeyPatch) -> None:
    from polybot.api.auth import create_jwt_token

    auth_env.setenv("AUTH_JWT_SECRET", "s" * 32)
    reload_settings()
    client = TestClient(create_app())
    token = create_jwt_token("tester")
    headers = {"Authorization": f"Bearer {token}"}
    assert _request(client, "GET", "/api/mcp/status", headers=headers).status_code == 200
    bad = {"Authorization": "Bearer not-a-token"}
    assert _request(client, "GET", "/api/mcp/status", headers=bad).status_code == 401
    with client.websocket_connect("/ws", headers=headers) as ws:
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong"}
