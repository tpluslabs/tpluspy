from decimal import Decimal
from enum import Enum
from typing import Any

from pydantic import BaseModel, model_validator

from tplus.model._timestamps import with_millisecond_aliases
from tplus.model.asset_identifier import AssetIdentifier


class BookLevel(BaseModel):
    """A single book level: price and total size resting at that price."""

    price: Decimal
    size: Decimal


class TickerOpenInterest(BaseModel):
    """Outstanding exposure per side, in asset quantity."""

    long: Decimal | None = None
    short: Decimal | None = None
    timestamp_ns: int
    timestamp_ms: int

    @model_validator(mode="before")
    @classmethod
    def _with_milliseconds(cls, value: Any) -> Any:
        return with_millisecond_aliases(value, (("timestamp_ns", "timestamp_ms"),))

    @property
    def total_open_interest(self) -> Decimal | None:
        """Takes the larger side rather than the sum, matching the engine's cap accounting."""
        sides = [side for side in (self.long, self.short) if side is not None]
        if not sides:
            return None

        return max(sides)


class TickerPriceState(str, Enum):
    """How far an asset's prices can be trusted."""

    WARMING_UP = "warming_up"
    READY = "ready"
    DEGRADED = "degraded"
    CIRCUIT_BREAKER = "circuit_breaker"

    def __str__(self) -> str:
        return self.value


class PriceSample(BaseModel):
    """Mark and index observed together. The displayed index may be stale."""

    asset_id: AssetIdentifier
    timestamp_ns: int
    mark_price: Decimal | None
    index_price: Decimal | None
    price_state: TickerPriceState


class PriceHistoryPage(BaseModel):
    """Newest observations first. Use next_end_timestamp_ns as the next exclusive end."""

    items: list[PriceSample]
    has_next_page: bool
    next_end_timestamp_ns: int | None


class Ticker(BaseModel):
    """24h summary for one market."""

    asset_id: AssetIdentifier
    last_price: Decimal | None = None
    mark_price: Decimal | None = None
    index_price: Decimal | None = None
    price_state: TickerPriceState = TickerPriceState.WARMING_UP
    best_bid: BookLevel | None = None
    best_ask: BookLevel | None = None
    open_interest: TickerOpenInterest | None = None
    volume_24h: Decimal
    high_24h: Decimal | None = None
    low_24h: Decimal | None = None
    price_change_24h: Decimal | None = None
    price_change_pct_24h: Decimal | None = None
    timestamp_ns: int
    timestamp_ms: int
    # When the orderbook last changed a level of the book `best_bid` and `best_ask` are read
    # from, on the orderbook's clock, since the Unix epoch. None while no book is held.
    book_timestamp_ns: int | None = None
    book_timestamp_ms: int | None = None

    @model_validator(mode="before")
    @classmethod
    def _with_milliseconds(cls, value: Any) -> Any:
        return with_millisecond_aliases(
            value,
            (("timestamp_ns", "timestamp_ms"), ("book_timestamp_ns", "book_timestamp_ms")),
        )


def parse_tickers(data: list[dict]) -> list[Ticker]:
    return [Ticker.model_validate(row) for row in data]
