"""API authentication module for PolyBot.

Provides JWT token and API key authentication for securing API endpoints.
"""

import hashlib
import logging
import re
import secrets
from datetime import UTC, datetime, timedelta

from fastapi import Depends, HTTPException, Request, WebSocket, status
from fastapi.security import APIKeyHeader, HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from polybot.config import get_settings

logger = logging.getLogger(__name__)

# Security schemes
api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)
bearer_scheme = HTTPBearer(auto_error=False)


class TokenData(BaseModel):
    """JWT token payload data."""

    sub: str  # Subject (user identifier)
    exp: datetime  # Expiration time
    iat: datetime  # Issued at
    scopes: list[str] = []  # Permission scopes


class AuthResult(BaseModel):
    """Authentication result."""

    authenticated: bool
    user_id: str | None = None
    method: str | None = None  # "jwt" or "api_key"
    error: str | None = None


def hash_api_key(api_key: str) -> str:
    """Hash an API key using SHA256.

    Args:
        api_key: The raw API key

    Returns:
        SHA256 hash of the key
    """
    return hashlib.sha256(api_key.encode()).hexdigest()


def generate_api_key() -> tuple[str, str]:
    """Generate a new API key.

    Returns:
        Tuple of (raw_key, hashed_key)
    """
    raw_key = f"pb_{secrets.token_urlsafe(32)}"
    hashed_key = hash_api_key(raw_key)
    return raw_key, hashed_key


def verify_api_key(api_key: str) -> bool:
    """Verify an API key against stored hashes.

    Args:
        api_key: The API key to verify

    Returns:
        True if valid, False otherwise
    """
    valid_hashes = get_settings().auth.api_key_hashes()
    if not valid_hashes:
        return False

    # Hash the provided key and check against valid hashes
    provided_hash = hash_api_key(api_key)
    return provided_hash in valid_hashes


def create_jwt_token(
    user_id: str, scopes: list[str] | None = None, expires_delta: timedelta | None = None
) -> str:
    """Create a JWT token.

    Args:
        user_id: User identifier to encode in token
        scopes: Permission scopes
        expires_delta: Custom expiration time

    Returns:
        Encoded JWT token string

    Raises:
        HTTPException: If JWT secret is not configured
    """
    settings = get_settings()

    if not settings.auth.jwt_secret:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="JWT secret not configured",
        )

    # Import jose here to make it optional
    try:
        from jose import jwt
    except ImportError as err:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="JWT library not installed. Run: pip install python-jose[cryptography]",
        ) from err

    now = datetime.now(UTC)
    expire = now + (expires_delta or timedelta(minutes=settings.auth.jwt_expire_minutes))

    payload = {
        "sub": user_id,
        "exp": expire,
        "iat": now,
        "scopes": scopes or [],
    }

    return jwt.encode(payload, settings.auth.jwt_secret, algorithm=settings.auth.jwt_algorithm)


def verify_jwt_token(token: str) -> TokenData:
    """Verify and decode a JWT token.

    Args:
        token: JWT token string

    Returns:
        TokenData with decoded payload

    Raises:
        HTTPException: If token is invalid or expired
    """
    settings = get_settings()

    if not settings.auth.jwt_secret:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="JWT secret not configured",
        )

    try:
        from jose import JWTError, jwt
    except ImportError as err:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="JWT library not installed",
        ) from err

    try:
        payload = jwt.decode(
            token,
            settings.auth.jwt_secret,
            algorithms=[settings.auth.jwt_algorithm],
        )
        return TokenData(
            sub=payload["sub"],
            exp=datetime.fromtimestamp(payload["exp"], tz=UTC),
            iat=datetime.fromtimestamp(payload["iat"], tz=UTC),
            scopes=payload.get("scopes", []),
        )
    except JWTError as e:
        logger.warning(f"JWT verification failed: {e}")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from e


async def authenticate_request(
    request: Request,
    api_key: str | None = Depends(api_key_header),
    bearer: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> AuthResult:
    """Authenticate a request using API key or JWT token.

    Args:
        request: FastAPI request object
        api_key: API key from header
        bearer: Bearer token from header

    Returns:
        AuthResult with authentication status
    """
    settings = get_settings()

    # Skip authentication if disabled
    if not settings.auth.enabled:
        return AuthResult(authenticated=True, user_id="anonymous", method="disabled")

    # Try API key authentication
    if api_key:
        if verify_api_key(api_key):
            logger.debug(f"API key authentication successful from {request.client.host}")
            return AuthResult(
                authenticated=True,
                user_id=f"apikey:{hash_api_key(api_key)[:8]}",
                method="api_key",
            )
        else:
            logger.warning(f"Invalid API key from {request.client.host}")
            return AuthResult(authenticated=False, error="Invalid API key")

    # Try JWT authentication
    if bearer:
        try:
            token_data = verify_jwt_token(bearer.credentials)
            logger.debug(f"JWT authentication successful for {token_data.sub}")
            return AuthResult(
                authenticated=True,
                user_id=token_data.sub,
                method="jwt",
            )
        except HTTPException as e:
            return AuthResult(authenticated=False, error=e.detail)

    return AuthResult(authenticated=False, error="No authentication provided")


async def require_auth(
    auth_result: AuthResult = Depends(authenticate_request),
) -> str:
    """Dependency that requires authentication.

    Use this in route dependencies to require authentication.

    Returns:
        User ID of authenticated user

    Raises:
        HTTPException: If not authenticated
    """
    if not auth_result.authenticated:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=auth_result.error or "Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return auth_result.user_id or "unknown"


async def optional_auth(
    auth_result: AuthResult = Depends(authenticate_request),
) -> str | None:
    """Dependency for optional authentication.

    Use this when authentication is optional but you want to know who's calling.

    Returns:
        User ID if authenticated, None otherwise
    """
    if auth_result.authenticated:
        return auth_result.user_id
    return None


# WebSocket query parameter that may carry an API key. Browsers cannot set
# headers on a WebSocket handshake, so /ws (and only /ws) accepts it here.
WS_API_KEY_QUERY_PARAM = "api_key"


async def authenticate_websocket(websocket: WebSocket) -> AuthResult:
    """Authenticate a WebSocket handshake.

    Accepts the same credentials as HTTP routes (``X-API-Key`` header or
    ``Authorization: Bearer <jwt>``), plus an API key in the ``api_key``
    query parameter for browser clients.
    """
    settings = get_settings()

    if not settings.auth.enabled:
        return AuthResult(authenticated=True, user_id="anonymous", method="disabled")

    api_key = websocket.headers.get("x-api-key") or websocket.query_params.get(
        WS_API_KEY_QUERY_PARAM
    )
    if api_key:
        if verify_api_key(api_key):
            return AuthResult(
                authenticated=True,
                user_id=f"apikey:{hash_api_key(api_key)[:8]}",
                method="api_key",
            )
        return AuthResult(authenticated=False, error="Invalid API key")

    scheme, _, token = websocket.headers.get("authorization", "").partition(" ")
    if scheme.lower() == "bearer" and token:
        try:
            token_data = verify_jwt_token(token.strip())
        except HTTPException as e:
            return AuthResult(authenticated=False, error=e.detail)
        return AuthResult(authenticated=True, user_id=token_data.sub, method="jwt")

    return AuthResult(authenticated=False, error="No authentication provided")


# ---------------------------------------------------------------------------
# Log redaction
# ---------------------------------------------------------------------------

_API_KEY_QUERY_RE = re.compile(rf"({WS_API_KEY_QUERY_PARAM}=)[^&\s\"']*", re.IGNORECASE)


def redact_api_key(text: str) -> str:
    """Replace the value of any ``api_key=`` query parameter in ``text``."""
    return _API_KEY_QUERY_RE.sub(r"\1[REDACTED]", text)


class APIKeyRedactionFilter(logging.Filter):
    """Logging filter that strips ``api_key=`` values from log records.

    uvicorn logs the WebSocket path with its query string, which would
    otherwise write the dashboard's API key to the logs.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_api_key(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(
                redact_api_key(arg) if isinstance(arg, str) else arg for arg in record.args
            )
        return True


REDACTED_LOGGERS = ("uvicorn.access", "uvicorn.error")


def install_log_redaction() -> None:
    """Attach APIKeyRedactionFilter to the uvicorn loggers (idempotent)."""
    for name in REDACTED_LOGGERS:
        target = logging.getLogger(name)
        if not any(isinstance(f, APIKeyRedactionFilter) for f in target.filters):
            target.addFilter(APIKeyRedactionFilter())
