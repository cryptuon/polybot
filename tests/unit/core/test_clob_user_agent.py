"""CLOB requests should use the upstream client's honest user agent."""

from unittest.mock import Mock

from py_clob_client.http_helpers import helpers

# Load the integration before exercising the helper it previously patched.
import polybot.core.client  # noqa: F401


def test_clob_request_does_not_impersonate_browser(monkeypatch):
    response = Mock(status_code=200)
    response.json.return_value = {"ok": True}
    send = Mock(return_value=response)
    monkeypatch.setattr(helpers._http_client, "request", send)

    assert helpers.get("https://example.test/clob") == {"ok": True}
    headers = send.call_args.kwargs["headers"]
    assert headers["User-Agent"] == "py_clob_client"
    assert "Mozilla" not in headers["User-Agent"]
