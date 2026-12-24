"""Tests for health check endpoints."""

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from polybot import __version__
from polybot.api import health
from polybot.api.health import ComponentHealth, HealthStatus


def test_health_live(client: TestClient):
    """Liveness probe should return alive status."""
    response = client.get("/health/live")

    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "alive"


@pytest.mark.parametrize(
    ("failed_component", "expected_status_code", "expected_status"),
    [
        pytest.param(None, 200, "healthy", id="all-healthy"),
        pytest.param("sqlite", 503, "unhealthy", id="sqlite-unhealthy"),
        pytest.param("duckdb", 200, "degraded", id="duckdb-unhealthy"),
    ],
)
def test_health_full(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    failed_component: str | None,
    expected_status_code: int,
    expected_status: str,
) -> None:
    """Only a SQLite failure should make health and readiness unavailable."""
    components = {}
    failure_reason = f"{failed_component} database connection failed"
    for name in ("sqlite", "duckdb", "nng", "config"):
        component = ComponentHealth(
            status=HealthStatus.UNHEALTHY if name == failed_component else HealthStatus.HEALTHY,
            latency_ms=1.0,
            message=failure_reason if name == failed_component else None,
            last_check=datetime(2026, 1, 1, tzinfo=UTC),
        )
        components[name] = component
        monkeypatch.setattr(health, f"check_{name}_health", AsyncMock(return_value=component))

    response = client.get("/health")

    assert response.status_code == expected_status_code
    data = response.json()

    assert data["status"] == expected_status
    assert data["version"] == __version__
    assert "timestamp" in data
    assert "uptime_seconds" in data
    assert data["components"] == {
        name: component.model_dump(mode="json") for name, component in components.items()
    }

    readiness = client.get("/health/ready")
    if failed_component == "sqlite":
        assert readiness.status_code == 503
        assert readiness.json() == {"status": "not_ready", "reason": failure_reason}
    else:
        assert readiness.status_code == 200
        assert readiness.json() == {"status": "ready", "version": __version__}


def test_root_endpoint(client: TestClient):
    """Root endpoint should return API info."""
    response = client.get("/")

    assert response.status_code == 200
    data = response.json()

    assert data["name"] == "PolyBot API"
    assert "version" in data
    assert data["docs"] == "/docs"
