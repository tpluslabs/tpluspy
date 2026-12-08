from functools import cached_property
from typing import TYPE_CHECKING

from tplus.client.clearingengine.admin import AdminClient
from tplus.client.clearingengine.admin_settlement import AdminSettlementClient
from tplus.client.clearingengine.approval_durations import ApprovalDurationsClient
from tplus.client.clearingengine.assetregistry import AdminAssetRegistryClient
from tplus.client.clearingengine.backstop_target import BackstopTargetClient
from tplus.client.clearingengine.base import BaseClearingEngineClient
from tplus.client.clearingengine.cross_venue import CrossVenueClient
from tplus.client.clearingengine.fee_accounts import FeeAccountClient
from tplus.client.clearingengine.vault import VaultClient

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
