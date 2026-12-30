from functools import cached_property
from typing import TYPE_CHECKING, Any, cast

from tplus.client.clearingengine.admin import AdminClient
from tplus.client.clearingengine.admin_settlement import AdminSettlementClient
from tplus.client.clearingengine.approval_durations import ApprovalDurationsClient
from tplus.client.clearingengine.assetregistry import AdminAssetRegistryClient
from tplus.client.clearingengine.backstop_target import BackstopTargetClient
from tplus.client.clearingengine.base import BaseClearingEngineClient
from tplus.client.clearingengine.checkpoint_timing import CheckpointTimingClient
from tplus.client.clearingengine.cross_venue import CrossVenueClient
from tplus.client.clearingengine.fee_accounts import FeeAccountClient
from tplus.client.clearingengine.vault import VaultClient
from tplus.model.market import FundingFeeTier
from tplus.model.operator_settings import (
    AssetNettingTable,
    BookDecimals,
    GovernanceAuthorities,
    OracleCadence,
    OraclePauses,
    PriceRecoveryCounts,
    PriceValidity,
    PromotionTiming,
    RewardHaircuts,
    VenueFadeTable,
    WebAuthnSetting,
)

if TYPE_CHECKING:
    from tplus.types import UserLike


class ClearingEngineClient(BaseClearingEngineClient):
    """
    APIs targeting the clearing engine ("CE") directly. Most of the APIs are
    permission-less; however some require signing, such as settlements and withdrawal flows.
    """

    @classmethod
    def from_local(cls, user: "UserLike", port: int = 3032, **kwargs):
        return cls(base_url=f"http://127.0.0.1:{port}", default_user=user, **kwargs)

    async def update_governance_authorities(self):
        """
        Request that the CE sync its operator committee and risk council from chain.
        """
        await self._post("governance-authorities/update")

    async def get_governance_authorities(self) -> GovernanceAuthorities:
        return GovernanceAuthorities.model_validate(await self._get("governance-authorities"))

    async def get_funding_fee_tiers(self) -> list[FundingFeeTier]:
        """The funding fee tiers in force, in threshold order."""
        tiers = cast(list[dict[str, Any]], await self._get("funding-fee-tiers"))
        return [FundingFeeTier.model_validate(tier) for tier in tiers]

    async def get_rebalancing_reward_haircuts(self) -> RewardHaircuts:
        return RewardHaircuts.model_validate(await self._get("rebalancing-reward-haircuts"))

    async def get_promotion_timing(self) -> PromotionTiming:
        """The CE and orderbook promotion deltas in force, defaults included."""
        return PromotionTiming.model_validate(await self._get("promotion-timing"))

    async def get_price_validity(self) -> PriceValidity:
        return PriceValidity.model_validate(await self._get("price-validity"))

    async def get_max_impact_spread(self, asset_index: int) -> int:
        """The impact spread cap in force on a market, in basis points."""
        response = await self._get(f"max-impact-spread/{asset_index}")
        return int(response["max_spread_bps"])

    async def get_price_recovery_counts(self) -> PriceRecoveryCounts:
        return PriceRecoveryCounts.model_validate(await self._get("price-recovery-counts"))

    async def get_oracle_cadence(self) -> OracleCadence:
        return OracleCadence.model_validate(await self._get("oracle-cadence"))

    async def get_oracle_pauses(self) -> OraclePauses:
        return OraclePauses.model_validate(await self._get("oracle-pause"))

    async def get_webauthn(self) -> WebAuthnSetting:
        return WebAuthnSetting.model_validate(await self._get("webauthn"))

    async def get_book_decimals(self) -> BookDecimals:
        return BookDecimals.model_validate(await self._get("book-decimals"))

    async def get_netting_parameters(self) -> AssetNettingTable:
        return AssetNettingTable.model_validate(await self._get("netting-parameters"))

    async def get_venue_fade_parameters(self) -> VenueFadeTable:
        return VenueFadeTable.model_validate(await self._get("venue-fade-parameters"))

    @cached_property
    def admin_settlements(self) -> AdminSettlementClient:
        """
        APIs related to settlements.
        """
        return AdminSettlementClient.from_client(self)

    @cached_property
    def approval_durations(self) -> ApprovalDurationsClient:
        """Per-chain withdrawal and settlement approval durations, set by the operator council."""
        return ApprovalDurationsClient.from_client(self)

    @cached_property
    def checkpoint_timing(self) -> CheckpointTimingClient:
        return CheckpointTimingClient.from_client(self)

    @cached_property
    def assets(self) -> AdminAssetRegistryClient:
        """
        Admin APIs related to registered assets.
        """
        return AdminAssetRegistryClient.from_client(self)

    @cached_property
    def backstop_target(self) -> BackstopTargetClient:
        """The signed backstop user setting and its current replicated value."""
        return BackstopTargetClient.from_client(self)

    @cached_property
    def fee_accounts(self) -> FeeAccountClient:
        """Signed fee recipient settings and their current replicated values."""
        return FeeAccountClient.from_client(self)

    @cached_property
    def vaults(self) -> VaultClient:
        """
        APIs related to vaults.
        """
        return VaultClient.from_client(self)

    @cached_property
    def cross_venue(self) -> CrossVenueClient:
        """
        User-facing cross-venue (Hyperliquid) margin APIs.
        """
        return CrossVenueClient.from_client(self)

    @cached_property
    def admin(self) -> AdminClient:
        """
        APIs related to the admin clearing-engine.
        """
        return AdminClient.from_client(self)
