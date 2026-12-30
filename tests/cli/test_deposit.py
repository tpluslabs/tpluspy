import pytest

pytest.importorskip("ape")

from tplus._cli import cli
from tplus.model.chain_address import ChainAddress
from tplus.model.deposit_address import DepositAddress


@pytest.fixture(scope="session")
def deposit_address():
    return "0xab12cd34ef56ab12cd34ef56ab12cd34ef56ab12"


@pytest.fixture(scope="session")
def factory_address():
    return "0x12ab34cd56ef12ab34cd56ef12ab34cd56ef12ab"


@pytest.fixture(scope="session")
def vault_address():
    return "0x34cd56ef12ab34cd56ef12ab34cd56ef12ab34cd"


@pytest.fixture(scope="session")
def sweeper_chain_id():
    return 42_161


@pytest.fixture
def mock_deposit_manager(chain_id_evm, mocker):
    manager = mocker.Mock()
    manager.backend.chain_id = chain_id_evm
    manager.verify_deposit_address = mocker.AsyncMock()
    return mocker.patch("tplus.evm.managers.deposit.DepositManager", return_value=manager)


@pytest.fixture
def mock_registry_vaults(chain_id_evm, sweeper_chain_id, vault_address, mocker):
    other_chain_vault_address = "0x56ef12ab34cd56ef12ab34cd56ef12ab34cd56ef"
    client = mocker.Mock()
    client.assets.get_vaults = mocker.AsyncMock(
        return_value=[
            ChainAddress.from_evm_address(other_chain_vault_address, chain_id_evm),
            ChainAddress.from_evm_address(vault_address, sweeper_chain_id),
        ]
    )
    mocker.patch("tplus._cli._context.CLIContext.orderbook_client", return_value=client)
    return client


@pytest.mark.usefixtures("settler_user", "mock_registry_vaults")
def test_verify_deposit_address(
    runner,
    ape_account,
    deposit_address,
    factory_address,
    vault_address,
    sweeper_chain_id,
    deposit_address_index,
    mock_deposit_manager,
):
    result = runner.invoke(
        cli,
        [
            "verify-deposit-address",
            deposit_address,
            "--factory",
            factory_address,
            "--index",
            f"{deposit_address_index}",
            "--chain-id",
            f"{sweeper_chain_id}",
            "--network",
            "ethereum:local:test",
            "--account",
            ape_account,
        ],
    )

    assert result.exit_code == 0, result.output
    vault = mock_deposit_manager.call_args.kwargs["vault"]
    assert vault.address.lower() == vault_address
    assert vault.chain_id.vm_id == sweeper_chain_id
    mock_deposit_manager.return_value.verify_deposit_address.assert_awaited_once_with(
        DepositAddress(
            chain_id=sweeper_chain_id,
            index=deposit_address_index,
            address=deposit_address,
            factory=factory_address,
            retired=False,
        )
    )
    assert "is your deposit address" in result.output
