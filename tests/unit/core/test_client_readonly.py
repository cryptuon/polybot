"""Market data and paper trading must work without a wallet key."""

import pytest

from polybot.config import reload_settings
from polybot.core.client import PolymarketClient


async def test_client_without_private_key_is_read_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POLYMARKET_PRIVATE_KEY", "")
    monkeypatch.setenv("POLYMARKET_API_KEY", "")
    monkeypatch.setenv("POLYMARKET_API_SECRET", "")
    monkeypatch.setenv("POLYMARKET_API_PASSPHRASE", "")
    reload_settings()
    client = PolymarketClient()
    try:
        assert client._clob is not None  # public (level 0) CLOB client
        assert client.has_private_key is False
        assert client.has_credentials is False
        assert client.get_ws_auth() is None
        with pytest.raises(ValueError):
            await client.create_or_derive_api_key()
        with pytest.raises(ValueError):
            await client.place_order(token_id="1", side="BUY", price=0.5, size=1)
        with pytest.raises(ValueError):
            await client.cancel_order("order-1")
        with pytest.raises(ValueError):
            await client.cancel_all_orders()
        with pytest.raises(ValueError):
            await client.get_orders()
    finally:
        await client.close()
