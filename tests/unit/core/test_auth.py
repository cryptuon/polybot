"""L2 HMAC signing must match the official py-clob-client implementation."""

import base64

from py_clob_client.signing.hmac import build_hmac_signature

from polybot.core.auth import ApiCredentials, L2Auth

# URL-safe secret containing '-' and '_' (as issued by Polymarket).
SECRET = base64.urlsafe_b64encode(bytes(range(250, 256)) * 6).decode()


def test_secret_fixture_uses_urlsafe_alphabet() -> None:
    assert "-" in SECRET or "_" in SECRET


def test_l2_signature_matches_py_clob_client() -> None:
    auth = L2Auth(ApiCredentials(api_key="k", secret=SECRET, passphrase="p"), "0xabc")
    body = '{"order": {"price": "0.5"}}'
    ours = auth._sign_request("1700000000", "POST", "/order", body)
    theirs = build_hmac_signature(SECRET, "1700000000", "POST", "/order", body)
    assert ours == theirs


def test_ws_auth_payload_sends_secret_not_signature() -> None:
    auth = L2Auth(ApiCredentials(api_key="k", secret=SECRET, passphrase="p"), "0xabc")
    assert auth.ws_auth_payload() == {"apiKey": "k", "secret": SECRET, "passphrase": "p"}
