import pytest

from tplus.evm.contracts import (
    DEV_UNIVERSE_ID,
    ZERO_ADDRESS,
    DepositForwarderFactory,
    DepositVault,
    ERC1967ProxyFactory,
    build_dev_genesis,
    encode_initialization,
    find_initialize_abi,
)
from tplus.evm.exceptions import (
    ContractNotExists,
    DepositAddressError,
    DepositAddressErrorCode,
    DepositAddressNoFactoryError,
    DepositAddressWrongChainError,
)
from tplus.evm.managers.deposit import DepositManager
from tplus.evm.managers.vault import VaultOwner
from tplus.model.deposit_address import DepositAddress


@pytest.fixture
def deploy_vault(evm_backend, signer):
    def deploy() -> DepositVault:
        return DepositVault.deploy_proxy(
            signer.address,
            signer.address,
            sender=signer,
            universe_id=DEV_UNIVERSE_ID,
            genesis=build_dev_genesis(signer.address),
            backend=evm_backend,
        )

    return deploy


@pytest.fixture
def deploy_forwarder_factory(evm_backend, signer):
    def deploy(vault_address: str) -> DepositForwarderFactory:
        beta_gate_enabled = True
        upgrade_delay_secs = 0
        implementation = DepositForwarderFactory.deploy(sender=signer, backend=evm_backend)
        proxy = ERC1967ProxyFactory.deploy(sender=signer, backend=evm_backend).deploy_proxy(
            implementation.address,
            encode_initialization(
                find_initialize_abi(DepositForwarderFactory.NAME),
                [
                    vault_address,
                    ZERO_ADDRESS,
                    signer.address,
                    beta_gate_enabled,
                    DEV_UNIVERSE_ID,
                    upgrade_delay_secs,
                ],
            ),
            sender=signer,
        )
        return DepositForwarderFactory.at(proxy, backend=evm_backend)

    return deploy


@pytest.fixture
def vault(deploy_vault):
    return deploy_vault()


@pytest.fixture
def vault_owner(evm_backend, signer, vault):
    return VaultOwner(signer, vault=vault, backend=evm_backend)


@pytest.fixture
async def forwarder_factory(deploy_forwarder_factory, vault, vault_owner, signer, user):
    forwarder_factory = deploy_forwarder_factory(vault.address)
    await vault_owner.register_depositor(forwarder_factory.address)
    forwarder_factory.contract.setBetaAllowed([user.public_key], True, sender=signer)
    return forwarder_factory


@pytest.fixture
def deposit_manager(evm_backend, signer, user, vault):
    return DepositManager(signer, default_user=user, vault=vault, backend=evm_backend)


@pytest.fixture
def build_deposit_address(evm_backend, deposit_address_index):
    def build(forwarder_factory: DepositForwarderFactory, user) -> DepositAddress:
        return DepositAddress(
            chain_id=evm_backend.chain_id,
            index=deposit_address_index,
            address=forwarder_factory.get_deposit_address(user.public_key, deposit_address_index),
            factory=forwarder_factory.address,
            retired=False,
        )

    return build


@pytest.fixture
def deposit_address(build_deposit_address, forwarder_factory, user) -> DepositAddress:
    return build_deposit_address(forwarder_factory, user)


@pytest.mark.anyio
async def test_verify_deposit_address(deposit_manager, deposit_address):
    await deposit_manager.verify_deposit_address(deposit_address)


@pytest.mark.anyio
async def test_verify_deposit_address_beta_gate_disabled(
    deposit_manager, build_deposit_address, forwarder_factory, signer, eth_user
):
    forwarder_factory.contract.disableBetaGate(sender=signer)
    deposit_address = build_deposit_address(forwarder_factory, eth_user)

    await deposit_manager.verify_deposit_address(deposit_address, user=eth_user)


@pytest.mark.anyio
async def test_verify_deposit_address_factory_not_approved(
    deposit_manager, deposit_address, forwarder_factory, vault, signer
):
    vault.setDepositorStatus(forwarder_factory.address, False, sender=signer)

    with pytest.raises(DepositAddressError, match="does not approve factory") as exc_info:
        await deposit_manager.verify_deposit_address(deposit_address)

    assert exc_info.value.code is DepositAddressErrorCode.FACTORY_NOT_APPROVED


@pytest.fixture
def vault_approving_every_factory(mocker, vault):
    return mocker.patch.object(vault, "can_deposit", return_value=True)


@pytest.mark.anyio
async def test_verify_deposit_address_factory_not_approved_on_managers_chain(
    deposit_manager,
    deposit_address,
    forwarder_factory,
    vault,
    signer,
    vault_approving_every_factory,
):
    vault.setDepositorStatus(forwarder_factory.address, False, sender=signer)

    with pytest.raises(DepositAddressError, match="does not approve factory") as exc_info:
        await deposit_manager.verify_deposit_address(deposit_address)

    assert exc_info.value.code is DepositAddressErrorCode.FACTORY_NOT_APPROVED
    vault_approving_every_factory.assert_not_called()


@pytest.mark.anyio
async def test_verify_deposit_address_factory_vault_mismatch(
    deposit_manager,
    build_deposit_address,
    deploy_forwarder_factory,
    deploy_vault,
    vault_owner,
    user,
):
    other_vault_factory = deploy_forwarder_factory(deploy_vault().address)
    await vault_owner.register_depositor(other_vault_factory.address)
    other_vault_address = build_deposit_address(other_vault_factory, user)

    with pytest.raises(DepositAddressError, match="deposits into vault") as exc_info:
        await deposit_manager.verify_deposit_address(other_vault_address)

    assert exc_info.value.code is DepositAddressErrorCode.FACTORY_VAULT_MISMATCH


@pytest.mark.anyio
async def test_verify_deposit_address_address_mismatch(
    deposit_manager, deposit_address, deposit_address_index
):
    other_index = deposit_address.model_copy(update={"index": deposit_address_index + 1})

    with pytest.raises(DepositAddressError, match="derives") as exc_info:
        await deposit_manager.verify_deposit_address(other_index)

    assert exc_info.value.code is DepositAddressErrorCode.ADDRESS_MISMATCH


@pytest.mark.anyio
async def test_verify_deposit_address_beta_gate_blocked(
    deposit_manager, build_deposit_address, forwarder_factory, eth_user
):
    unlisted_deposit_address = build_deposit_address(forwarder_factory, eth_user)

    with pytest.raises(DepositAddressError, match="beta allowlist") as exc_info:
        await deposit_manager.verify_deposit_address(unlisted_deposit_address, user=eth_user)

    assert exc_info.value.code is DepositAddressErrorCode.BETA_GATE_BLOCKED


@pytest.mark.parametrize(
    "update,error_type,match",
    (
        pytest.param(
            {"chain_id": 1},
            DepositAddressWrongChainError,
            "not the deposit address's chain 1",
            id="other-chain",
        ),
        pytest.param(
            {"factory": None},
            DepositAddressNoFactoryError,
            "has no factory, so it cannot be verified",
            id="no-factory",
        ),
    ),
)
@pytest.mark.anyio
async def test_verify_deposit_address_unverifiable(
    deposit_manager, deposit_address, update, error_type, match
):
    unverifiable = deposit_address.model_copy(update=update)

    with pytest.raises(error_type, match=match):
        await deposit_manager.verify_deposit_address(unverifiable)


@pytest.mark.anyio
async def test_verify_deposit_address_vault_on_other_chain(
    evm_backend, signer, user, vault, deposit_address
):
    other_chain_vault = DepositVault(chain_id=1, address=vault.address, backend=evm_backend)
    manager = DepositManager(
        signer, default_user=user, vault=other_chain_vault, backend=evm_backend
    )

    with pytest.raises(DepositAddressWrongChainError, match="Manager is on chain 1"):
        await manager.verify_deposit_address(deposit_address)


@pytest.fixture
def deploy_contract_spy(mocker, evm_backend):
    return mocker.spy(evm_backend, "deploy_contract")


@pytest.mark.anyio
async def test_verify_deposit_address_no_vault_deploys_nothing(
    evm_backend, signer, user, deposit_address, deploy_contract_spy
):
    manager = DepositManager(signer, default_user=user, backend=evm_backend)
    deploy_count = deploy_contract_spy.call_count

    with pytest.raises(ContractNotExists, match="DepositVault not deployed"):
        await manager.verify_deposit_address(deposit_address)

    assert deploy_contract_spy.call_count == deploy_count
