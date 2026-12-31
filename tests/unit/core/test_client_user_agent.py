"""CLOB requests must not pretend to be a browser."""

import httpx
import pytest

from polybot.config import reload_settings
from polybot.core.client import PolymarketClient


async def test_clob_requests_do_not_send_a_browser_user_agent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("POLYMARKET_PRIVATE_KEY", "")
    reload_settings()

    seen: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("user-agent"))
        return httpx.Response(200, json={"mid": "0.5"})

    client = PolymarketClient()
    try:
        # No network: route the SDK's CLOB AsyncClient through a mocked transport.
        clob_transport = client._clob._ctx.clob
        monkeypatch.setattr(
            clob_transport,
            "_client",
            httpx.AsyncClient(
                base_url=clob_transport._base_url,
                transport=httpx.MockTransport(handler),
            ),
        )
        midpoint = await client.get_midpoint("12345")
    finally:
        await client.close()
        reload_settings()

    assert midpoint == pytest.approx(0.5)
    assert seen, "the CLOB client sent no request"
    assert "Mozilla" not in (seen[0] or "")
