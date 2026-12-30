"""Clearing engine settings as their unsigned `GET` routes return them."""

from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from tplus.model.multisig import WebAuthnConfig


class XmVenueClass(str, Enum):
    """Whether a cross-margin venue is decentralized or centralized."""

    DEX = "dex"
    CEX = "cex"


class RewardHaircuts(BaseModel):
    """Rebalancing reward haircuts in parts per million. `per_asset` overrides `global_`."""

    model_config = ConfigDict(populate_by_name=True)

    global_: int = Field(alias="global")
    per_asset: dict[int, int]


class PromotionTiming(BaseModel):
    ce_promotion_delta_ms: int
    ob_promotion_delta_ms: int


class PriceValidity(BaseModel):
    mark_last_ttl_secs: int
    impact_ttl_secs: int


class PriceRecoveryCounts(BaseModel):
    oracle_recovery_count: int
    impact_recovery_count: int


class OracleCadence(BaseModel):
    poll_interval_ms: int
    skew_cap_secs: int


class GovernanceAuthorityMembers(BaseModel):
    """One authority's signers, compressed hex keys or risk council `0x` addresses."""

    members: list[str]
    threshold: int


class GovernanceAuthorities(BaseModel):
    """Each authority's members and threshold, `None` until read from chain."""

    operator_committee: GovernanceAuthorityMembers | None
    risk_council: GovernanceAuthorityMembers | None


class OraclePauses(BaseModel):
    """The oracle sources paused, each `{asset_index, source, feed_id}`."""

    paused_sources: list[dict[str, Any]]


class AssetNettingTable(BaseModel):
    """The netting rows in force, one per asset and venue pair."""

    asset_pairs: list[dict[str, Any]]


class VenueFadeTable(BaseModel):
    """The fade curves in force, each `{venue, horizon_secs, step_secs, exponent}`."""

    venues: list[dict[str, Any]]


class BookDecimals(BaseModel):
    """The book price and size decimals in force, by asset identifier."""

    assets: dict[str, dict[str, Any]]


class WebAuthnSetting(BaseModel):
    """The WebAuthn relying party in force, `None` until set."""

    config: WebAuthnConfig | None
