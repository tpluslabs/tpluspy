from decimal import Decimal
from enum import Enum
from typing import Any, overload

from pydantic import BaseModel, ConfigDict, Field

from tplus.model.asset_identifier import AssetIdentifier
from tplus.model.pagination import PageMeta
from tplus.utils.decimals import to_book_units


class MarketTypeFilter(str, Enum):
    """Which markets `GET /markets` keeps, by `is_spot_enabled` or `is_margin_enabled`."""

    SPOT = "spot"
    MARGIN = "margin"

    @classmethod
    def _missing_(cls, value: object) -> Any:
        if isinstance(value, str):
            val_lower = value.lower()
            for member in cls:
                if member.value == val_lower:
                    return member
        return super()._missing_(value)


class Market(BaseModel):
    asset_id: AssetIdentifier
    book_price_decimals: int
    book_quantity_decimals: int

    def to_book_price(
        self, value: Decimal, field: str = "price", raw_method: str = "send_order"
    ) -> int:
        return to_book_units(value, self.book_price_decimals, field, raw_method)

    def to_book_quantity(
        self, value: Decimal, field: str = "quantity", raw_method: str = "send_order"
    ) -> int:
        return to_book_units(value, self.book_quantity_decimals, field, raw_method)


class ChainAsset(BaseModel):
    """One token deployment of an asset."""

    chain: str
    chain_id: str
    address: str


class MarketAsset(BaseModel):
    """A market's asset; fields are None when the OMS does not know them."""

    symbol: str | None = None
    name: str | None = None
    asset_class: str | None = None
    representations: list[str] | None = None
    chain_assets: list[ChainAsset] | None = None


class FeeTierConfig(BaseModel):
    min_rolling_volume_usd: int
    taker_fee_rate: int
    maker_fee_rate: int
    maker_rebate_rate_of_taker_fee: int | None = None


class FundingFeeTier(BaseModel):
    """One funding fee tier: the discount from `min_oi_usd` of 14-day average open interest.

    `min_oi_usd` is USD at 18 decimals; `discount` is 1_000_000-scaled (`50_000` is 5%).
    """

    min_oi_usd: int
    discount: int


class MarketFeeSchedule(BaseModel):
    """Fees of a market: the trading fee tiers of the active orderbook config and the
    funding fee tiers of the clearing engine.

    `funding_fee_tiers` is the same in every market, in threshold order. It is None until
    the OMS has received the schedule, and empty when no funding discount is set.
    """

    model_config = ConfigDict(populate_by_name=True)

    global_: list[FeeTierConfig] = Field(alias="global")
    per_asset: list[FeeTierConfig]
    funding_fee_tiers: list[FundingFeeTier] | None = None


class MarketResponse(BaseModel):
    asset_id: AssetIdentifier
    book_price_decimals: int
    book_quantity_decimals: int
    max_leverage: str | None = None
    current_long_max_leverage: str | None = None
    current_short_max_leverage: str | None = None
    is_spot_enabled: bool = False
    is_margin_enabled: bool = False
    isolated_only: bool = False
    min_order_size: str | None = None
    min_order_value: Decimal | None = None
    """Minimum value (price x quantity, in quote-asset units) of a resting order: an
    untriggered GTC or GTD limit order, or a sync quote. Trigger orders, IOC and FOK limit
    orders, market orders and sync takers are exempt. Distinct from `min_order_size`, the
    quantity step. None when the OMS predates the field."""
    tick_size: str | None = None
    fee_schedule: MarketFeeSchedule | None = None
    taker_speed_bump_ns: int | None = None
    asset: MarketAsset = Field(default_factory=MarketAsset)


class MarketsPage(PageMeta):
    """One page of markets plus pagination metadata.

    Behaves like a sequence of `MarketResponse` for list-style callers.
    """

    markets: list[MarketResponse]
    total_markets: int

    def __iter__(self):
        return iter(self.markets)

    def __len__(self) -> int:
        return len(self.markets)

    @overload
    def __getitem__(self, index: int) -> MarketResponse: ...

    @overload
    def __getitem__(self, index: slice) -> list[MarketResponse]: ...

    def __getitem__(self, index: int | slice) -> MarketResponse | list[MarketResponse]:
        return self.markets[index]

    def __bool__(self) -> bool:
        return bool(self.markets)

    def __contains__(self, item: object) -> bool:
        return item in self.markets


def parse_market(data: dict) -> Market:
    return Market(
        asset_id=AssetIdentifier(data["asset_id"]),
        book_price_decimals=data["book_price_decimals"],
        book_quantity_decimals=data["book_quantity_decimals"],
    )
