"""Market and Event data models."""

from pydantic import BaseModel, ConfigDict, Field

from polybot.utils.time import UTCDateTime


class Tag(BaseModel):
    """Tag/category for markets."""

    id: str
    label: str
    slug: str | None = None


class Market(BaseModel):
    """Polymarket market (binary outcome)."""

    id: str = Field(description="Market condition ID")
    question: str = Field(description="Market question")
    slug: str | None = None
    description: str | None = None

    # Outcome tokens
    outcome_yes_token: str = Field(description="YES outcome token ID")
    outcome_no_token: str = Field(description="NO outcome token ID")

    # Prices (0-1)
    yes_price: float | None = None
    no_price: float | None = None

    # Volume and liquidity
    volume: float | None = None
    volume_24h: float | None = None
    liquidity: float | None = None

    # Order book & contract constraints from Gamma
    tick_size: float | None = None
    min_order_size: float | None = None
    neg_risk: bool = False
    neg_risk_market_id: str | None = None

    # Taker fee schedule from Gamma ``feeSchedule`` (None = unknown, 0.0 = no fees)
    fee_rate: float | None = None
    fee_exponent: float | None = None

    # Status
    active: bool = True
    closed: bool = False
    resolved: bool = False
    resolution: str | None = None  # "YES", "NO", or None

    # Timestamps
    end_date: UTCDateTime | None = None
    created_at: UTCDateTime | None = None
    updated_at: UTCDateTime | None = None

    # Relationships
    event_id: str | None = None
    tags: list[str] = Field(default_factory=list)

    model_config = ConfigDict(from_attributes=True)

    @property
    def spread(self) -> float | None:
        """Calculate bid-ask spread."""
        if self.yes_price is not None and self.no_price is not None:
            return abs(1 - self.yes_price - self.no_price)
        return None

    @property
    def implied_probability(self) -> float | None:
        """Get implied probability from YES price."""
        return self.yes_price


class Event(BaseModel):
    """Polymarket event (collection of markets)."""

    id: str = Field(description="Event ID")
    title: str = Field(description="Event title")
    slug: str | None = None
    description: str | None = None

    # Status
    active: bool = True
    closed: bool = False

    # Timestamps
    end_date: UTCDateTime | None = None
    created_at: UTCDateTime | None = None

    # Related markets
    markets: list[Market] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)

    # Volume
    volume: float | None = None
    liquidity: float | None = None

    model_config = ConfigDict(from_attributes=True)


class MarketSnapshot(BaseModel):
    """Point-in-time snapshot of market prices."""

    market_id: str
    token_id: str
    timestamp: UTCDateTime
    bid: float
    ask: float
    mid: float
    spread: float
    volume: float | None = None

    model_config = ConfigDict(from_attributes=True)
