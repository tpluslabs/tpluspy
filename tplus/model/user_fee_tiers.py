from enum import Enum

from pydantic import BaseModel

from tplus.model.asset_identifier import AssetIdentifier


class TradingFeeTierSource(str, Enum):
    """Which of a market's two trading fee tier lists a selected tier comes from."""

    GLOBAL = "global"
    PER_ASSET = "per_asset"


class UserMakerFeeTier(BaseModel):
    """The trading fee tier a user's margin orders pay as maker on one market.

    `min_rolling_volume` is USD notional at 6 decimals, met when the volume of `source` is
    at least that value. `fee_rate_ppm` is ppm of the fill notional; `rebate_share_ppm` is
    ppm of the fee the taker pays on the same fill, None when the tier has no rebate.
    """

    source: TradingFeeTierSource
    min_rolling_volume: int
    fee_rate_ppm: int
    rebate_share_ppm: int | None = None


class UserTakerFeeTier(BaseModel):
    """The trading fee tier a user's margin orders pay as taker on one market."""

    source: TradingFeeTierSource
    min_rolling_volume: int
    fee_rate_ppm: int


class UserMarketFeeTiers(BaseModel):
    """A user's trading fee tiers on one market; a None side pays no fee."""

    asset_id: AssetIdentifier
    asset_volume: int
    maker: UserMakerFeeTier | None = None
    taker: UserTakerFeeTier | None = None


class UserTradingFeeTiers(BaseModel):
    """`GET /fees/user/{user_id}`: the trading fee tiers the orderbook charges a user.

    Volumes are USD notional at 6 decimals over the clearing engine's rolling 14-day window,
    refreshed at most hourly. `volume_known` is False until the OMS has received them; the
    volumes then read 0 and `as_of_ns` is None.
    """

    user_id: str
    volume_known: bool
    as_of_ns: int | None = None
    is_mm: bool
    global_volume: int
    markets: list[UserMarketFeeTiers]

    def market(self, asset_id: AssetIdentifier | str) -> UserMarketFeeTiers | None:
        """The entry for `asset_id`, None when the market is not listed."""
        key = str(asset_id)
        return next((market for market in self.markets if str(market.asset_id) == key), None)
