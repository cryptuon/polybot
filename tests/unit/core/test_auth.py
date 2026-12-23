"""L2 request signing and WebSocket authentication."""

import base64

from polybot.core.auth import ApiCredentials, L2Auth

# URL-safe secret containing '-' and '_' (as issued by Polymarket).
SECRET = base64.urlsafe_b64encode(bytes(range(250, 256)) * 6).decode()


def test_secret_fixture_uses_urlsafe_alphabet() -> None:
    assert "-" in SECRET or "_" in SECRET


def test_l2_signature_matches_known_values() -> None:
    auth = L2Auth(ApiCredentials(api_key="k", secret=SECRET, passphrase="p"), "0xabc")
    body = '{"order": {"price": "0.5"}}'
    signature = auth._sign_request("1700000000", "POST", "/order", body)
    assert signature == "n3tiBcEw2XTJmVsKyAQX4ZIjc23l6xbvwNosY5IeN2E="

    # This signature exercises both URL-safe characters in the output.
    signature = auth._sign_request("1700000000", "GET", "/orders")
    assert signature == "KA_P9jC2aemyCETMj8hszYsrLsDweKh3X9U9s-NnLxQ="


def test_ws_auth_payload_sends_secret_not_signature() -> None:
    auth = L2Auth(ApiCredentials(api_key="k", secret=SECRET, passphrase="p"), "0xabc")
    assert auth.ws_auth_payload() == {"apiKey": "k", "secret": SECRET, "passphrase": "p"}
