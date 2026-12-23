"""Pydantic schemas for API requests and responses."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from polybot.models.position import PositionSide

# =============================================================================
# Market Schemas
# =============================================================================


class MarketResponse(BaseModel):
    """Market data response."""

    id: str
    question: str
    slug: str | None = None
    description: str | None = None
    outcome_yes_token: str
    outcome_no_token: str
    yes_price: float | None = None
    no_price: float | None = None
    spread: float | None = None
    volume_24h: float | None = None
    liquidity: float | None = None
    active: bool = True
    closed: bool = False
    end_date: datetime | None = None
    tags: list[str] = Field(default_factory=list)


class MarketListResponse(BaseModel):
    """List of markets response."""

    markets: list[MarketResponse]
    total: int
    offset: int
    limit: int


class OrderBookLevel(BaseModel):
    """Single level in orderbook."""

    price: float
    size: float


class OrderBookResponse(BaseModel):
    """Orderbook response."""

    market_id: str
    token_id: str
    bids: list[OrderBookLevel]
    asks: list[OrderBookLevel]
    best_bid: float | None = None
    best_ask: float | None = None
    spread: float | None = None
    timestamp: datetime


# =============================================================================
# Strategy Schemas
# =============================================================================


class StrategyConfig(BaseModel):
    """Strategy configuration."""

    enabled: bool
    shadow: bool = False  # Shadow mode: generate signals but don't execute
    config: dict[str, Any] = Field(default_factory=dict)


class StrategyResponse(BaseModel):
    """Strategy status response."""

    name: str
    description: str
    enabled: bool
    shadow: bool = False
    running: bool
    positions: int
    signals_sent: int
    config: dict[str, Any] = Field(default_factory=dict)


class StrategyListResponse(BaseModel):
    """List of strategies response."""

    strategies: list[StrategyResponse]


class StrategyToggleRequest(BaseModel):
    """Request to toggle strategy."""

    enabled: bool


class ShadowToggleRequest(BaseModel):
    """Request to toggle shadow mode for a strategy."""

    shadow: bool


class StrategyUpdateRequest(BaseModel):
    """Request to update strategy config."""

    config: dict[str, Any]


# =============================================================================
# Order Schemas
# =============================================================================


class OrderCreate(BaseModel):
    """Request to create an order."""

    market_id: str
    token_id: str
    side: str = Field(pattern="^(BUY|SELL)$")
    price: float = Field(ge=0, le=1)
    size: float = Field(gt=0)
    order_type: str = Field(default="GTC", pattern="^(GTC|GTD|FOK|IOC)$")


class OrderResponse(BaseModel):
    """Order response."""

    id: str
    market_id: str
    token_id: str
    side: str
    price: float
    size: float
    order_type: str
    status: str
    filled_size: float
    average_fill_price: float | None = None
    strategy: str | None = None
    created_at: datetime
    updated_at: datetime | None = None


class OrderListResponse(BaseModel):
    """List of orders response."""

    orders: list[OrderResponse]
    total: int


# =============================================================================
# Position Schemas
# =============================================================================


class PositionResponse(BaseModel):
    """Position response."""

    id: int
    market_id: str
    token_id: str
    side: str
    direction: PositionSide
    outcome: Literal["YES", "NO"] | None
    size: float
    entry_price: float
    current_price: float | None = None
    status: str
    realized_pnl: float
    unrealized_pnl: float | None = None
    strategy: str | None = None
    opened_at: datetime
    closed_at: datetime | None = None


class PositionListResponse(BaseModel):
    """List of positions response."""

    positions: list[PositionResponse]
    total: int
    total_value: float
    total_pnl: float


class PositionCloseRequest(BaseModel):
    """Request to close a position."""

    price: float | None = None  # Optional limit price


# =============================================================================
# Analytics Schemas
# =============================================================================


class PerformanceSummary(BaseModel):
    """Performance summary response."""

    total_trades: int
    total_wins: int
    total_losses: int
    win_rate: float
    total_pnl: float
    total_volume: float
    total_fees: float
    avg_daily_pnl: float
    best_day: float
    worst_day: float


class DailyStatsResponse(BaseModel):
    """Daily statistics response."""

    date: datetime
    strategy: str | None = None
    trades: int
    wins: int
    losses: int
    pnl: float
    volume: float
    fees: float


class AnalyticsHistoryResponse(BaseModel):
    """Analytics history response."""

    days: list[DailyStatsResponse]
    summary: PerformanceSummary


class PriceCandle(BaseModel):
    """OHLCV price candle."""

    time: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float | None = None


class PriceHistoryResponse(BaseModel):
    """Price history response."""

    market_id: str
    interval: str
    candles: list[PriceCandle]


# =============================================================================
# Settings Schemas
# =============================================================================


class RiskSettings(BaseModel):
    """Risk management settings."""

    max_position_size_usd: float
    max_total_exposure_usd: float
    daily_loss_limit_usd: float
    max_open_orders: int


class SettingsResponse(BaseModel):
    """Settings response."""

    risk: RiskSettings
    strategies: dict[str, StrategyConfig]


class SettingsUpdateRequest(BaseModel):
    """Request to update settings."""

    risk: RiskSettings | None = None
    strategies: dict[str, StrategyConfig] | None = None


# =============================================================================
# System Schemas
# =============================================================================


class ServiceStatus(BaseModel):
    """Service status."""

    name: str
    status: str
    pid: int | None = None
    error: str | None = None


class SystemStatusResponse(BaseModel):
    """System status response."""

    services: list[ServiceStatus]
    healthy: bool
    uptime_seconds: float


class RiskStatusResponse(BaseModel):
    """Risk status response."""

    daily_pnl: float
    total_exposure: float
    open_orders: int
    open_positions: int
    risk_limits: dict[str, float]


# =============================================================================
# WebSocket Schemas
# =============================================================================


class WSMessage(BaseModel):
    """WebSocket message."""

    type: str
    data: dict[str, Any]
    timestamp: datetime = Field(default_factory=datetime.utcnow)


class WSSubscribeRequest(BaseModel):
    """WebSocket subscription request."""

    channels: list[str]  # "prices", "orders", "positions", "events"
    market_ids: list[str] | None = None


# =============================================================================
# Strategy Logs Schemas
# =============================================================================


class StrategyLogEntry(BaseModel):
    """Strategy log entry response."""

    id: int
    strategy: str
    timestamp: datetime
    log_type: str
    level: str
    message: str
    market_id: str | None = None
    token_id: str | None = None
    price: float | None = None
    size: float | None = None
    action: str | None = None
    reason: str | None = None
    confidence: float | None = None
    metadata: dict[str, Any] | None = None


class StrategyLogsResponse(BaseModel):
    """Strategy logs list response."""

    logs: list[StrategyLogEntry]
    total: int
    limit: int
    offset: int


class StrategyRunSummary(BaseModel):
    """Strategy run session summary."""

    id: int | None = None
    strategy: str
    start_time: datetime
    end_time: datetime | None = None
    duration_seconds: int | None = None
    scans_performed: int = 0
    signals_generated: int = 0
    entries: int = 0
    exits: int = 0
    errors: int = 0
    status: str = "running"
    config: dict[str, Any] | None = None


class StrategyRunsResponse(BaseModel):
    """Strategy runs list response."""

    runs: list[StrategyRunSummary]
    total: int


class ScanSummary(BaseModel):
    """Scan summary for a time period."""

    minute: datetime
    scan_count: int
    opportunities: int
    signals: int
    avg_scan_duration_ms: float | None = None


class ScanSummariesResponse(BaseModel):
    """Scan summaries response."""

    strategy: str
    hours: int
    summaries: list[ScanSummary]
