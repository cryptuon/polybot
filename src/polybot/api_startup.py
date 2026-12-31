"""Startup checks for the PolyBot API server.

Kept outside the ``polybot.api`` package so that entry points can run them
without importing (and building) the FastAPI app.
"""

import ipaddress
import logging

from polybot.config import Settings, get_settings

logger = logging.getLogger(__name__)


class InsecureAPIConfigError(RuntimeError):
    """Raised when the API server is configured to start in an unsafe way."""


def is_loopback_host(host: str) -> bool:
    """Return True if ``host`` only accepts connections from this machine."""
    host = host.strip().strip("[]")
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_api_startup(host: str, settings: Settings | None = None) -> None:
    """Refuse unsafe API server configurations.

    Called by every PolyBot entry point that starts the API server
    (``polybot api``, ``polybot start`` and the API service). Running
    uvicorn directly skips this check.

    Raises:
        InsecureAPIConfigError: if auth is enabled with no credentials
            configured, or auth is disabled on a non-loopback host without
            POLYBOT_ALLOW_INSECURE_API=true.
    """
    settings = settings or get_settings()
    auth = settings.auth

    if auth.enabled:
        if not auth.api_key_hashes() and not auth.jwt_secret:
            raise InsecureAPIConfigError(
                "API authentication is enabled (AUTH_ENABLED=true) but neither "
                "AUTH_API_KEYS_HASH nor AUTH_JWT_SECRET is set, so every API request "
                "would be rejected. Set AUTH_API_KEYS_HASH (see .env.example for how to "
                "generate a key) or AUTH_JWT_SECRET, or set AUTH_ENABLED=false when "
                "binding to 127.0.0.1."
            )
        return

    if is_loopback_host(host):
        return

    if auth.allow_insecure_api:
        logger.warning(
            "API authentication is disabled and the API is bound to %s. Anyone who can "
            "reach this address can place orders and change settings "
            "(POLYBOT_ALLOW_INSECURE_API=true).",
            host,
        )
        return

    raise InsecureAPIConfigError(
        f"Refusing to start: API authentication is disabled (AUTH_ENABLED=false) and the "
        f"API would bind to {host}, which is not a loopback address. Set AUTH_ENABLED=true "
        f"with AUTH_API_KEYS_HASH or AUTH_JWT_SECRET, bind to 127.0.0.1 (API_HOST), or set "
        f"POLYBOT_ALLOW_INSECURE_API=true to override."
    )
