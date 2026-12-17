"""Tests for optional Polymarket Builder attribution configuration."""

from unittest.mock import patch

import pytest

from polybot.config import PolymarketCredentials, reload_settings
from polybot.core.client import PolymarketClient, build_optional_builder_config

_DUMMY_PRIVATE_KEY = "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"


def _clear_builder_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "POLYMARKET_BUILDER_SIGNING_URL",
        "POLYMARKET_BUILDER_SIGNING_TOKEN",
        "POLYMARKET_BUILDER_API_KEY",
        "POLYMARKET_BUILDER_API_SECRET",
        "POLYMARKET_BUILDER_API_PASSPHRASE",
    ):
        monkeypatch.setenv(var, "")


async def test_builder_config_unset_defaults_to_none_and_omits_kwarg(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_builder_env(monkeypatch)
    monkeypatch.setenv("POLYMARKET_PRIVATE_KEY", _DUMMY_PRIVATE_KEY)
    monkeypatch.setenv("POLYMARKET_SIGNATURE_TYPE", "0")
    settings = reload_settings()

    assert build_optional_builder_config(settings.polymarket) is None

    captured: dict[str, object] = {}
    from py_clob_client.client import ClobClient as RealClobClient

    def spy_clob_client(**kwargs: object) -> RealClobClient:
        captured.update(kwargs)
        return RealClobClient(**kwargs)

    with patch("polybot.core.client.ClobClient", side_effect=spy_clob_client):
        client = PolymarketClient()
    try:
        assert "builder_config" not in captured
        assert client._clob is not None
        assert client._clob.can_builder_auth() is False
    finally:
        await client.close()


async def test_read_only_client_ignores_builder_vars(monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_builder_env(monkeypatch)
    monkeypatch.setenv("POLYMARKET_PRIVATE_KEY", "")
    monkeypatch.setenv("POLYMARKET_BUILDER_SIGNING_URL", "http://insecure.example.com/sign")
    reload_settings()

    client = PolymarketClient()
    try:
        assert client.has_private_key is False
        assert client._clob is not None
        assert client._clob.can_builder_auth() is False
    finally:
        await client.close()


@pytest.mark.parametrize("sig_type", ["0", "2"])
@pytest.mark.parametrize("token", ["", "secret-bearer-token"])
async def test_remote_https_builder_config_attaches_to_clob_client(
    monkeypatch: pytest.MonkeyPatch,
    sig_type: str,
    token: str,
) -> None:
    _clear_builder_env(monkeypatch)
    monkeypatch.setenv("POLYMARKET_PRIVATE_KEY", _DUMMY_PRIVATE_KEY)
    monkeypatch.setenv("POLYMARKET_SIGNATURE_TYPE", sig_type)
    if sig_type != "0":
        monkeypatch.setenv("POLYMARKET_PROXY_ADDRESS", "0x0000000000000000000000000000000000000001")
    else:
        monkeypatch.setenv("POLYMARKET_PROXY_ADDRESS", "")
    monkeypatch.setenv("POLYMARKET_BUILDER_SIGNING_URL", "https://signer.example.test/sign")
    monkeypatch.setenv("POLYMARKET_BUILDER_SIGNING_TOKEN", token)
    reload_settings()

    client = PolymarketClient()
    try:
        assert client._clob is not None
        assert client._clob.can_builder_auth() is True
        assert client._clob.builder_config is not None
        assert client._clob.builder_config.remote_builder_config is not None
        assert (
            client._clob.builder_config.remote_builder_config.url
            == "https://signer.example.test/sign"
        )
        expected_token = token or None
        assert client._clob.builder_config.remote_builder_config.token == expected_token
    finally:
        await client.close()


@pytest.mark.parametrize(
    "valid_url",
    [
        "https://signer.example.test/sign",
        "http://127.0.0.1:8787/sign",
        "http://localhost:8787/sign",
        "http://[::1]:8787/sign",
    ],
)
def test_remote_builder_url_allows_https_and_loopback(valid_url: str) -> None:
    creds = PolymarketCredentials(builder_signing_url=valid_url)
    cfg = build_optional_builder_config(creds)
    assert cfg is not None
    assert cfg.is_valid() is True
    assert cfg.remote_builder_config is not None
    assert cfg.remote_builder_config.url == valid_url


@pytest.mark.parametrize(
    "invalid_url",
    [
        "http://example.com/sign",
        "file:///tmp/sign",
        "https://user:pass@signer.example.test/sign",
        "not-a-url",
    ],
)
def test_remote_builder_url_rejects_unsafe_urls(invalid_url: str) -> None:
    creds = PolymarketCredentials(builder_signing_url=invalid_url)
    with pytest.raises(ValueError):
        build_optional_builder_config(creds)


async def test_local_builder_creds_attaches_to_clob_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_builder_env(monkeypatch)
    monkeypatch.setenv("POLYMARKET_PRIVATE_KEY", _DUMMY_PRIVATE_KEY)
    monkeypatch.setenv("POLYMARKET_SIGNATURE_TYPE", "0")
    monkeypatch.setenv("POLYMARKET_BUILDER_API_KEY", "builder-key-1")
    monkeypatch.setenv("POLYMARKET_BUILDER_API_SECRET", "c2VjcmV0")
    monkeypatch.setenv("POLYMARKET_BUILDER_API_PASSPHRASE", "pass-1")
    reload_settings()

    client = PolymarketClient()
    try:
        assert client._clob is not None
        assert client._clob.can_builder_auth() is True
        assert client._clob.builder_config is not None
        assert client._clob.builder_config.local_builder_creds is not None
        assert client._clob.builder_config.local_builder_creds.key == "builder-key-1"
    finally:
        await client.close()


def test_incomplete_builder_config_raises_value_error() -> None:
    with pytest.raises(ValueError, match="POLYMARKET_BUILDER_SIGNING_URL"):
        build_optional_builder_config(PolymarketCredentials(builder_signing_token="orphan-token"))

    with pytest.raises(ValueError, match="POLYMARKET_BUILDER_API_SECRET"):
        build_optional_builder_config(
            PolymarketCredentials(
                builder_api_key="only-key",
                builder_api_passphrase="only-pass",
            )
        )
