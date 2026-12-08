from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel

from tplus.model.asset_identifier import AssetIdentifier
from tplus.model.ticker import BookLevel


class OrderBook(BaseModel):
    # [price, quantity] pairs, decimal-exact as the service sends them: two adjacent prices
    # that a float would merge stay apart.
    asks: list[list[Decimal]] = []
    bids: list[list[Decimal]] = []
    sequence_number: int = 0
    # The depth may not reflect the book, until a snapshot or diff comes without the flag.
    stale: bool = False


# Model for WebSocket Depth Stream Diff updates
class OrderBookDiff(BaseModel):
    # [price, quantity] pairs, decimal-exact; a zero quantity removes the level at that price.
    bids: list[list[Decimal]]
    asks: list[list[Decimal]]
    sequence_number: int
    # The book was replaced: drop every level held and fetch the book again.
    reset: bool = False
    # The depth this diff builds may not reflect the book, until a diff comes without the flag:
    # an ordinary one after the orderbook's next full book, or a reset.
    stale: bool = False


class DepthTop(BaseModel):
    """Best bid and ask of a depth the market data service holds, from a top-of-book stream."""

    asset_id: AssetIdentifier
    best_bid: BookLevel | None = None
    best_ask: BookLevel | None = None
    timestamp_ns: int
    timestamp_ms: int


# Model for individual Price Level Updates (Potentially for a different stream?)
class PriceLevelUpdate(BaseModel):
    asset_id: AssetIdentifier
    side: Literal["Ask", "Bid"]
    price_level: Decimal
    quantity: Decimal


def parse_price_level_update(data: dict[str, Any]) -> PriceLevelUpdate:
    """Parses a dictionary into a PriceLevelUpdate object."""
    # Basic validation could be added here (e.g., check types, keys)
    try:
        return PriceLevelUpdate(
            asset_id=AssetIdentifier(data["asset_id"]),
            side=data["side"],  # Assuming 'Ask' or 'Bid'
            price_level=Decimal(data["price_level"]),
            quantity=Decimal(data["quantity"]),
        )
    except (KeyError, ValueError, TypeError) as e:
        # Log the error and the problematic data
        # Consider raising a custom parsing error
        print(f"Error parsing PriceLevelUpdate: {e}. Data: {data}")
        raise ValueError(f"Invalid PriceLevelUpdate data received: {data}") from e
