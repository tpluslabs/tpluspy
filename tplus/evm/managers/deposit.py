import asyncio
from typing import TYPE_CHECKING, Any

from tplus.evm.contracts import DepositForwarderFactory, DepositVault
from tplus.evm.exceptions import (
    DepositAddressError,
    DepositAddressErrorCode,
    DepositAddressNoFactoryError,
    DepositAddressWrongChainError,
)
from tplus.evm.managers.evm import ChainSigningManager
from tplus.model.deposit_address import DepositAddress
from tplus.model.types import ChainID

if TYPE_CHECKING:
    from collections.abc import Iterable

    from tplus.client.base import BaseClient
    from tplus.client.clearingengine import ClearingEngineClient
    from tplus.evm.backends.base import AccountLike, EVMBackend
    from tplus.types import UserLike, UserType


class DepositManager(ChainSigningManager):
    def __init__(
        self,
        account: "AccountLike",
        default_user: "UserLike | None" = None,
        vault: DepositVault | None = None,
        chain_id: ChainID | None = None,
        clearing_engine: "ClearingEngineClient | None" = None,
        *,
        backend: "EVMBackend | None" = None,
    ):
        super().__init__(default_user if default_user is not None else account, account, backend)
        self.chain_id = chain_id or ChainID.evm(self.backend.chain_id)
        self.ce = clearing_engine
        self.vault = vault if vault else DepositVault(chain_id=self.chain_id, backend=self.backend)

    def _user_clients(self) -> "Iterable[BaseClient]":
        return (self.ce,) if self.ce is not None else ()

    async def deposit(
        self,
        token: Any,
        amount: int,
        wait: bool = False,
        user: "UserType | None" = None,
    ):
        """Deposit ``amount`` of ``token`` into the vault, credited to a T+ account.

        Credits the resolved :meth:`~tplus.evm.managers.evm.ChainSigningManager.resolve_default_user`
        unless ``user`` names another account, so a wallet's own T+ account is credited
        rather than an identity derived from it.
        """
        pubkey = await self.resolve_user_public_key(user)
        self.vault.deposit(pubkey, token, amount, sender=self.account)

        if wait:
            # The CE ingests the deposit via vault-event subscriptions; just give
            # it a moment since there is no "get deposit" API to poll.
            await asyncio.sleep(3)

    async def verify_deposit_address(
        self, deposit_address: DepositAddress, user: "UserType | None" = None
    ) -> None:
        """Check on chain that ``deposit_address`` is ``user``'s deposit address into this vault.

        ``user`` defaults to the manager's default user.

        Raises:
            DepositAddressWrongChainError: When the address is on another chain than the provider
                or the vault.
            ContractNotExists: When the vault has no deployment on the address's chain.
            DepositAddressNoFactoryError: When the address has no factory.
            DepositAddressError: When the chain refuses the address.
        """
        pubkey = await self.resolve_user_public_key(user)
        for manager_chain_id in (self.backend.chain_id, self.vault.chain_id.vm_id):
            if manager_chain_id != deposit_address.chain_id:
                raise DepositAddressWrongChainError(manager_chain_id, deposit_address.chain_id)

        if deposit_address.factory is None:
            raise DepositAddressNoFactoryError(deposit_address.address)

        vault_address = self.backend.convert_address(
            self.vault.get_address(chain_id=self.vault.chain_id, deploy_on_dev=False)
        )
        vault = DepositVault.at(vault_address, backend=self.backend)
        factory = DepositForwarderFactory.at(deposit_address.factory, backend=self.backend)
        if not vault.can_deposit(factory.address):
            raise DepositAddressError(
                DepositAddressErrorCode.FACTORY_NOT_APPROVED,
                f"Vault {vault_address} does not approve factory {factory.address} as a depositor",
            )

        factory_vault = factory.get_vault()
        if factory_vault != vault_address:
            raise DepositAddressError(
                DepositAddressErrorCode.FACTORY_VAULT_MISMATCH,
                f"Factory {factory.address} deposits into vault {factory_vault}, "
                f"not {vault_address}",
            )

        derived_address = factory.get_deposit_address(pubkey, deposit_address.index)
        if derived_address != deposit_address.address:
            raise DepositAddressError(
                DepositAddressErrorCode.ADDRESS_MISMATCH,
                f"Factory {factory.address} derives {derived_address} for user {pubkey} "
                f"index {deposit_address.index}, not {deposit_address.address}",
            )

        if not factory.beta_gate_admits(pubkey):
            raise DepositAddressError(
                DepositAddressErrorCode.BETA_GATE_BLOCKED,
                f"User {pubkey} is not on factory {factory.address}'s beta allowlist, "
                f"so deposits sent to {deposit_address.address} will not be swept",
            )
