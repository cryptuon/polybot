"""CLOB requests must not pretend to be a browser."""

import httpx
import pytest
from py_clob_client.client import ClobClient
from py_clob_client.http_helpers import helpers as clob_helpers

import polybot.core.client  # noqa: F401  (importing it must not patch the HTTP helpers)


def test_clob_requests_do_not_send_a_browser_user_agent(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("user-agent"))
        return httpx.Response(200, json="OK")

    # No network: the request goes through a mocked transport.
    monkeypatch.setattr(
        clob_helpers, "_http_client", httpx.Client(transport=httpx.MockTransport(handler))
    )

    ClobClient("https://clob.invalid").get_ok()

    assert seen, "the CLOB client sent no request"
    assert "Mozilla" not in (seen[0] or "")
