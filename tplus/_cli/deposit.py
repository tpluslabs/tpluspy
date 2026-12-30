import asyncio
from typing import TYPE_CHECKING

import click
from ape.cli import ConnectedProviderCommand, account_option

from tplus._cli._context import (
    CLIContext,
    clearing_url_option,
    orderbook_url_option,
    pass_cli_context,
    tplus_account_option,
)
from tplus.cli_tools import (
    chain_id_option,
    ignore_ssl_option,
    tplus_network_option,
    vault_address_option,
)
from tplus.model.deposit_address import MAX_DEPOSIT_ADDRESS_INDEX, DepositAddress
from tplus.model.types import ChainID

if TYPE_CHECKING:
    from ape.types.address import AddressType

    from tplus.evm.contracts import DepositVault


def _convert_address(ctx: click.Context, param: click.Parameter, value: str) -> "AddressType":
    from ape import convert
    from ape.types.address import AddressType

    return convert(value, AddressType)


@click.command("deposit", cls=ConnectedProviderCommand)
@tplus_network_option()
@clearing_url_option()
@ignore_ssl_option()
@tplus_account_option()
@account_option()
@click.argument("token")
@click.option("--amount", type=int, required=True)
@click.option("--wait/--no-wait", default=False, help="Wait for CE to ingest the deposit.")
@pass_cli_context
def deposit(cli_ctx: CLIContext, account, token: str, amount: int, wait: bool):
    """Deposit AMOUNT of TOKEN into the vault."""
    from tplus.evm.managers.deposit import DepositManager

    try:
        ce = cli_ctx.clearing_engine_client()
    except click.UsageError:
        ce = None

    manager = DepositManager(
        account=account,
        default_user=cli_ctx.load_user(),
        clearing_engine=ce,
    )
    asyncio.run(manager.deposit(token, amount, wait=wait))
    click.echo(f"Deposited {amount} of {token}.")


@click.command("verify-deposit-address", cls=ConnectedProviderCommand)
@tplus_network_option()
@orderbook_url_option()
@ignore_ssl_option()
@vault_address_option()
@tplus_account_option()
@account_option()
@click.argument("address", callback=_convert_address)
@click.option(
    "--factory",
    required=True,
    callback=_convert_address,
    help="The factory the deposit sweeper lists for the address.",
)
@click.option(
    "--index",
    type=click.IntRange(min=0, max=MAX_DEPOSIT_ADDRESS_INDEX),
    required=True,
    help="Which of your deposit addresses it is, counted from 0.",
)
@chain_id_option(evm=True, help="The chain ID the deposit sweeper lists for the address.")
@pass_cli_context
def verify_deposit_address(
    cli_ctx: CLIContext,
    account,
    address: "AddressType",
    factory: "AddressType",
    index: int,
    chain_id: int,
    vault_address: str | None,
):
    """Check on chain that ADDRESS is your deposit address into the vault."""
    from tplus.evm.managers.deposit import DepositManager

    vault = _resolve_vault(cli_ctx, ChainID.evm(chain_id), vault_address)
    manager = DepositManager(account=account, default_user=cli_ctx.load_user(), vault=vault)
    deposit_address = DepositAddress(
        chain_id=chain_id,
        index=index,
        address=address,
        factory=factory,
        retired=False,
    )
    asyncio.run(manager.verify_deposit_address(deposit_address))
    click.echo(f"{address} is your deposit address into vault {vault.address}.")


def _resolve_vault(
    cli_ctx: CLIContext, chain_id: ChainID, vault_address: str | None
) -> "DepositVault":
    from tplus.evm.contracts import DepositVault

    if vault_address is None:
        vault_address = _fetch_registry_vault_address(cli_ctx, chain_id)

    return DepositVault(chain_id=chain_id, address=vault_address)


def _fetch_registry_vault_address(cli_ctx: CLIContext, chain_id: ChainID) -> str:
    client = cli_ctx.orderbook_client(anonymous=True)
    vaults = asyncio.run(client.assets.get_vaults())
    chain_vaults = [vault for vault in vaults if vault.chain_id == chain_id]
    if len(chain_vaults) != 1:
        raise click.UsageError(
            f"The registry lists {len(chain_vaults)} vaults on chain {chain_id.vm_id}, "
            "pass --vault-address."
        )

    return chain_vaults[0].evm_address
