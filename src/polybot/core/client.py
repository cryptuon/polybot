"""Polymarket API client.

Wraps the official polymarket-client SDK for CLOB operations and provides
additional methods for Gamma and Data APIs.
"""

from typing import Any, Literal

import httpx
from eth_account import Account
from polymarket import (
    PRODUCTION,
    AcceptedOrder,
    ApiKeyCreds,
    AsyncPublicClient,
    AsyncSecureClient,
    CancelOrdersResponse,
    OpenOrder,
    OrderBook,
)

from polybot.config import get_settings
from polybot.core.auth import ApiCredentials, L2Auth
from polybot.core.rate_limiter import EndpointType, get_rate_limiter

POLYGON_MAINNET_CHAIN_ID = 137


class PolymarketClient:
    """Unified client for Polymarket APIs.

    Uses the official polymarket-client SDK for CLOB operations (market data,
    credentials, orders) and httpx for Gamma/Data API calls.
    """

    def __init__(self) -> None:
        """Initialize the client from settings without performing network I/O."""
        settings = get_settings()

        self._gamma_url = settings.gamma_base_url
        self._data_url = f"{settings.data_base_url.rstrip('/')}/v2"
        self._rate_limiter = get_rate_limiter()
        self._http_client = httpx.AsyncClient(timeout=30.0)
        self._chain_id = settings.chain_id

        # Public (read-only) CLOB client works without a wallet or credentials.
        self._clob: AsyncPublicClient = AsyncPublicClient(environment=PRODUCTION)
        self._secure_clob: AsyncSecureClient | None = None

        self._private_key: str | None = None
        self._address: str | None = None
        self._wallet: str | None = None
        self._signature_type: int = settings.polymarket.signature_type
        self._creds: ApiKeyCreds | None = None

        pk = settings.polymarket.private_key
        if pk:
            if self._chain_id != POLYGON_MAINNET_CHAIN_ID:
                raise ValueError(
                    f"Unsupported chain_id {self._chain_id}: "
                    f"polymarket-client PRODUCTION requires Polygon mainnet ({POLYGON_MAINNET_CHAIN_ID})"
                )

            self._private_key = pk
            self._address = Account.from_key(pk).address
            self._wallet = self._resolve_configured_wallet(
                signer_address=self._address,
                signature_type=self._signature_type,
                proxy_address=settings.polymarket.proxy_address,
            )

            if settings.polymarket.api_key:
                self._creds = ApiKeyCreds(
                    key=settings.polymarket.api_key,
                    secret=settings.polymarket.api_secret,
                    passphrase=settings.polymarket.api_passphrase,
                )

    @staticmethod
    def _resolve_configured_wallet(
        *,
        signer_address: str,
        signature_type: int,
        proxy_address: str,
    ) -> str | None:
        """Map PolyBot signature_type and proxy_address to the SDK wallet parameter.

        In polymarket-client, wallet=None resolves to the signer's V2 Deposit
        Wallet (signature type 3). Direct EOA trading (signature type 0)
        requires passing the signer's own address as wallet. Proxy (type 1)
        and Safe (type 2) wallets require a configured POLYMARKET_PROXY_ADDRESS.
        """
        funder = proxy_address.strip() or None
        if signature_type == 0:
            return signer_address
        if signature_type in (1, 2):
            if funder is None:
                raise ValueError(
                    "POLYMARKET_PROXY_ADDRESS is required when "
                    f"POLYMARKET_SIGNATURE_TYPE={signature_type}"
                )
            return funder
        if signature_type == 3:
            return funder
        raise ValueError(f"Unsupported signature_type: {signature_type}")

    @property
    def has_private_key(self) -> bool:
        """True if a wallet private key is configured (needed for live trading)."""
        return self._address is not None

    @property
    def address(self) -> str | None:
        """Get the signer wallet address."""
        return self._address

    @property
    def wallet(self) -> str | None:
        """Get the active trading wallet/funder address, if resolved."""
        return self._wallet

    @property
    def has_credentials(self) -> bool:
        """Check if API credentials are set."""
        return self._creds is not None

    def get_ws_auth(self) -> L2Auth | None:
        """Return user-channel auth using the currently installed API credentials."""
        if self._address is None or self._creds is None:
            return None
        return L2Auth(
            ApiCredentials(
                api_key=self._creds.key,
                secret=self._creds.secret,
                passphrase=self._creds.passphrase,
            ),
            self._address,
        )

    async def _get_secure_client(self) -> AsyncSecureClient:
        """Lazily initialize the authenticated polymarket-client instance."""
        if self._secure_clob is not None:
            return self._secure_clob
        if not self._private_key or not self.has_private_key:
            raise ValueError("Private key required")

        self._secure_clob = await AsyncSecureClient.create(
            private_key=self._private_key,
            wallet=self._wallet,
            environment=PRODUCTION,
            credentials=self._creds,
        )
        self._creds = self._secure_clob.credentials
        self._wallet = str(self._secure_clob.wallet)
        return self._secure_clob

    async def close(self) -> None:
        """Close the HTTP and SDK clients."""
        await self._http_client.aclose()
        await self._clob.close()
        if self._secure_clob is not None:
            await self._secure_clob.close()
            self._secure_clob = None

    async def __aenter__(self) -> "PolymarketClient":
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.close()

    # =========================================================================
    # API Key Management
    # =========================================================================

    async def create_or_derive_api_key(self) -> ApiCredentials:
        """Create or derive API credentials via the official SDK.

        Returns:
            API credentials compatible with local L2 WebSocket authentication.
        """
        if not self._private_key or not self.has_private_key:
            raise ValueError("Private key required")

        await self._rate_limiter.acquire(EndpointType.CLOB_GENERAL)

        if self._secure_clob is not None:
            await self._secure_clob.close()
            self._secure_clob = None

        secure = await AsyncSecureClient.create(
            private_key=self._private_key,
            wallet=self._wallet,
            environment=PRODUCTION,
            credentials=None,
        )
        self._secure_clob = secure
        self._creds = secure.credentials
        self._wallet = str(secure.wallet)
        return ApiCredentials(
            api_key=secure.credentials.key,
            secret=secure.credentials.secret,
            passphrase=secure.credentials.passphrase,
        )

    # =========================================================================
    # CLOB Methods (orderbook, prices)
    # =========================================================================

    @staticmethod
    def _orderbook_to_dict(book: OrderBook) -> dict[str, Any]:
        """Convert an SDK OrderBook model to the dict shape expected by callers."""
        return {
            "asset_id": str(book.asset_id),
            "bids": [{"price": str(b.price), "size": str(b.size)} for b in (book.bids or ())],
            "asks": [{"price": str(a.price), "size": str(a.size)} for a in (book.asks or ())],
        }

    async def get_orderbook(self, token_id: str) -> dict[str, Any]:
        """Get orderbook for a token."""
        await self._rate_limiter.acquire(EndpointType.CLOB_BOOK)
        book = await self._clob.get_order_book(token_id=token_id)
        return self._orderbook_to_dict(book)

    async def get_orderbooks(self, token_ids: list[str]) -> list[dict[str, Any]]:
        """Get orderbooks for multiple tokens."""
        await self._rate_limiter.acquire(EndpointType.CLOB_BOOKS)
        if not token_ids:
            return []
        books = await self._clob.get_order_books(token_ids=token_ids)
        return [self._orderbook_to_dict(book) for book in books]

    async def get_midpoint(self, token_id: str) -> float:
        """Get midpoint price for a token."""
        await self._rate_limiter.acquire(EndpointType.CLOB_PRICE)
        mid = await self._clob.get_midpoint(token_id=token_id)
        return float(mid)

    async def get_spread(self, token_id: str) -> dict[str, Any]:
        """Get spread for a token."""
        await self._rate_limiter.acquire(EndpointType.CLOB_PRICE)
        spread = await self._clob.get_spread(token_id=token_id)
        return {"spread": str(spread)}

    # =========================================================================
    # Order Methods (require API credentials)
    # =========================================================================

    @staticmethod
    def _cancel_response_to_dict(response: CancelOrdersResponse) -> dict[str, Any]:
        """Convert an SDK CancelOrdersResponse to the legacy dict interface."""
        return {
            "canceled": [str(order_id) for order_id in response.canceled],
            "not_canceled": {
                str(order_id): reason for order_id, reason in response.not_canceled.items()
            },
        }

    @staticmethod
    def _open_order_to_dict(order: OpenOrder) -> dict[str, Any]:
        """Convert an SDK OpenOrder model to the legacy dict interface."""
        return {
            "id": order.id,
            "market": str(order.market),
            "asset_id": str(order.asset_id),
            "owner": order.owner,
            "maker_address": order.maker_address,
            "side": str(order.side),
            "price": str(order.price),
            "original_size": str(order.original_size),
            "size_matched": str(order.size_matched),
            "outcome": order.outcome,
            "order_type": order.order_type,
            "status": order.status,
            "associate_trades": list(order.associate_trades),
            "created_at": order.created_at.isoformat(),
            "expiration": order.expires_at.isoformat() if order.expires_at else None,
        }

    async def place_order(
        self,
        token_id: str,
        side: str,
        price: float,
        size: float,
    ) -> dict[str, Any]:
        """Place a limit order.

        Args:
            token_id: Outcome token ID
            side: "BUY" or "SELL"
            price: Order price (0-1)
            size: Order size in shares

        Returns:
            Order response dict compatible with ExecutorService and venues.
        """
        if not self.has_private_key or not self.has_credentials:
            raise ValueError("API credentials required")

        normalized_side = side.upper()
        if normalized_side not in ("BUY", "SELL"):
            raise ValueError(f"Invalid order side: {side}")
        order_side: Literal["BUY", "SELL"] = "BUY" if normalized_side == "BUY" else "SELL"

        await self._rate_limiter.acquire(EndpointType.CLOB_ORDER_POST)
        secure = await self._get_secure_client()
        response = await secure.place_limit_order(
            token_id=token_id,
            price=price,
            size=size,
            side=order_side,
        )

        if isinstance(response, AcceptedOrder):
            return {
                "success": True,
                "orderID": str(response.order_id),
                "status": str(response.status),
                "makingAmount": str(response.making_amount),
                "takingAmount": str(response.taking_amount),
                "tradeIDs": list(response.trade_ids),
                "transactionsHashes": [str(tx) for tx in response.transactions_hashes],
            }

        return {
            "success": False,
            "errorMsg": response.message,
            "errorCode": str(response.code),
        }

    async def cancel_order(self, order_id: str) -> dict[str, Any]:
        """Cancel an order."""
        if not self.has_private_key or not self.has_credentials:
            raise ValueError("API credentials required")

        await self._rate_limiter.acquire(EndpointType.CLOB_ORDER_DELETE)
        secure = await self._get_secure_client()
        response = await secure.cancel_order(order_id=order_id)
        return self._cancel_response_to_dict(response)

    async def cancel_all_orders(self) -> dict[str, Any]:
        """Cancel all open orders."""
        if not self.has_private_key or not self.has_credentials:
            raise ValueError("API credentials required")

        await self._rate_limiter.acquire(EndpointType.CLOB_CANCEL_ALL)
        secure = await self._get_secure_client()
        response = await secure.cancel_all()
        return self._cancel_response_to_dict(response)

    async def get_orders(self) -> list[dict[str, Any]]:
        """Get user's open orders."""
        if not self.has_private_key or not self.has_credentials:
            raise ValueError("API credentials required")

        await self._rate_limiter.acquire(EndpointType.CLOB_GENERAL)
        secure = await self._get_secure_client()
        orders: list[dict[str, Any]] = []
        async for order in secure.list_open_orders().iter_items():
            orders.append(self._open_order_to_dict(order))
        return orders

    # =========================================================================
    # Gamma API Methods (market data - no auth required)
    # =========================================================================

    async def get_events(
        self,
        limit: int = 100,
        offset: int = 0,
        closed: bool = False,
        order: str = "id",
        ascending: bool = False,
    ) -> list[dict[str, Any]]:
        """Get events from Gamma API."""
        await self._rate_limiter.acquire(EndpointType.GAMMA_EVENTS)

        params: dict[str, Any] = {
            "limit": limit,
            "offset": offset,
            "closed": str(closed).lower(),
            "order": order,
            "ascending": str(ascending).lower(),
        }

        response = await self._http_client.get(
            f"{self._gamma_url}/events",
            params=params,
        )
        response.raise_for_status()
        return response.json()

    async def get_event(self, event_id: str) -> dict[str, Any]:
        """Get a single event by ID."""
        await self._rate_limiter.acquire(EndpointType.GAMMA_EVENTS)

        response = await self._http_client.get(f"{self._gamma_url}/events/{event_id}")
        response.raise_for_status()
        return response.json()

    async def get_markets(
        self,
        limit: int = 100,
        offset: int = 0,
        closed: bool = False,
    ) -> list[dict[str, Any]]:
        """Get markets from Gamma API."""
        await self._rate_limiter.acquire(EndpointType.GAMMA_MARKETS)

        params: dict[str, Any] = {
            "limit": limit,
            "offset": offset,
            "closed": str(closed).lower(),
        }

        response = await self._http_client.get(
            f"{self._gamma_url}/markets",
            params=params,
        )
        response.raise_for_status()
        return response.json()

    async def get_market(self, market_id: str) -> dict[str, Any]:
        """Get a single market by ID."""
        await self._rate_limiter.acquire(EndpointType.GAMMA_MARKETS)

        response = await self._http_client.get(f"{self._gamma_url}/markets/{market_id}")
        response.raise_for_status()
        return response.json()

    async def search_markets(self, query: str) -> list[dict[str, Any]]:
        """Search markets."""
        await self._rate_limiter.acquire(EndpointType.GAMMA_SEARCH)

        response = await self._http_client.get(
            f"{self._gamma_url}/search",
            params={"query": query},
        )
        response.raise_for_status()
        return response.json()

    # =========================================================================
    # Data API Methods (user data)
    # =========================================================================

    async def get_positions(self, address: str | None = None) -> list[dict[str, Any]]:
        """Get positions for an address."""
        addr = address or self._address
        if not addr:
            raise ValueError("Address required")

        positions: list[dict[str, Any]] = []
        params = {"user": addr}
        while True:
            await self._rate_limiter.acquire(EndpointType.DATA_POSITIONS)
            response = await self._http_client.get(f"{self._data_url}/positions", params=params)
            response.raise_for_status()
            page = response.json()
            positions.extend(page["data"] or [])
            cursor = page.get("pagination", {}).get("next_cursor")
            if not cursor:
                return positions
            params = {"user": addr, "cursor": cursor}

    async def get_trades(
        self,
        address: str | None = None,
        market: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Get trade history."""
        await self._rate_limiter.acquire(EndpointType.DATA_TRADES)

        addr = address or self._address

        params: dict[str, Any] = {"limit": limit}
        if addr:
            params["user"] = addr
        if market:
            params["condition"] = market

        response = await self._http_client.get(
            f"{self._data_url}/trades",
            params=params,
        )
        response.raise_for_status()
        return response.json()["data"] or []

    async def get_leaderboard(self, limit: int = 100) -> list[dict[str, Any]]:
        """Get trader leaderboard."""
        await self._rate_limiter.acquire(EndpointType.DATA_GENERAL)

        response = await self._http_client.get(
            f"{self._data_url}/leaderboard",
            params={"limit": limit},
        )
        response.raise_for_status()
        return response.json()["data"] or []
