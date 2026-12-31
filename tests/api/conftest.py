"""API test fixtures."""

import pytest
from fastapi.testclient import TestClient

from polybot.api.app import create_app
from polybot.config import reload_settings


@pytest.fixture(autouse=True)
def auth_disabled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Route tests run without API auth; test_auth_enforcement.py turns it on."""
    monkeypatch.setenv("AUTH_ENABLED", "false")
    reload_settings()


@pytest.fixture
def app():
    """Create test application."""
    return create_app()


@pytest.fixture
def client(app):
    """Create test client."""
    return TestClient(app)
