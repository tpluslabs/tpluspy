import asyncio
import json
from collections.abc import Coroutine
from decimal import Decimal
from typing import Any, TypeVar

import click

from tplus._cli._context import (
    CLIContext,
    orderbook_url_option,
    pass_cli_context,
    tplus_account_option,
)
from tplus.cli_tools import (
    echo_with_pager,
    ignore_ssl_option,
    no_pager_option,
    order_price_option,
    order_quantity_option,
    output_format_option,
    render,
)
from tplus.exceptions import OrderScaleError

T = TypeVar("T")

ORDER_OPTION_BY_FIELD = {
    "price": "--price",
    "quantity": "--quantity",
    "base_quantity": "--quantity",
}


@click.group()
def orders():
    """Manage T+ orders."""


@orders.command("place")
@orderbook_url_option()
@ignore_ssl_option()
@tplus_account_option()
@click.option("--asset", "asset_id", required=True, help="Asset index.")
@click.option(
    "--side",
    type=click.Choice(["buy", "sell"], case_sensitive=False),
    required=True,
)
@click.option(
    "--type",
    "order_type",
    type=click.Choice(["limit", "market"], case_sensitive=False),
    default="limit",
    show_default=True,
)
@order_quantity_option()
@order_price_option(help="Price in whole units, e.g. 1.5. Required for limit orders.")
@pass_cli_context
def _place(
    cli_ctx: CLIContext,
    asset_id: str,
    side: str,
    order_type: str,
    quantity: Decimal,
    price: Decimal | None,
):
    """Place a new order."""
    from tplus.model.asset_identifier import AssetIdentifier

    client = cli_ctx.orderbook_client()
    asset = AssetIdentifier(asset_id)

    if order_type == "limit":
        if price is None:
            raise click.UsageError("--price is required for limit orders.")

        response = _run_order_request(
            client.create_limit_order(quantity=quantity, price=price, side=side, asset_id=asset)
        )
    else:
        response = _run_order_request(
            client.create_market_order(side=side, base_quantity=quantity, asset_id=asset)
        )

    click.echo(response.model_dump_json(indent=2))


def _run_order_request(request: Coroutine[Any, Any, T]) -> T:
    try:
        return asyncio.run(request)
    except OrderScaleError as err:
        raise click.BadParameter(f"{err}", param_hint=ORDER_OPTION_BY_FIELD.get(err.field)) from err


@orders.command("cancel")
@orderbook_url_option()
@ignore_ssl_option()
@tplus_account_option()
@click.argument("order_id")
@click.option("--asset", "asset_id", required=True, help="Asset identifier.")
@pass_cli_context
def _cancel(cli_ctx: CLIContext, order_id: str, asset_id: str):
    """Cancel ORDER_ID."""
    from tplus.model.asset_identifier import AssetIdentifier

    client = cli_ctx.orderbook_client()
    response = asyncio.run(client.cancel_order(order_id, AssetIdentifier(asset_id)))
    click.echo(response.model_dump_json(indent=2))


@orders.command("replace")
@orderbook_url_option()
@ignore_ssl_option()
@tplus_account_option()
@click.argument("order_id")
@click.option("--asset", "asset_id", required=True, help="Asset identifier.")
@order_quantity_option(
    help="Effective lifetime-total base quantity after the replace, in whole units, e.g. 1.5."
)
@order_price_option(
    required=True, help="Effective price after the replace, in whole units, e.g. 1.5."
)
@pass_cli_context
def _replace(
    cli_ctx: CLIContext,
    order_id: str,
    asset_id: str,
    quantity: Decimal,
    price: Decimal,
):
    """Replace ORDER_ID with new parameters.

    A replacement is signed over its complete effective terms, so both --quantity and
    --price are required even when only one of them changes.
    """
    from tplus.model.asset_identifier import AssetIdentifier

    client = cli_ctx.orderbook_client()
    response, _revision = _run_order_request(
        client.replace_order(
            original_order_id=order_id,
            asset_id=AssetIdentifier(asset_id),
            new_quantity=quantity,
            new_price=price,
        )
    )
    click.echo(response.model_dump_json(indent=2))


@orders.command("transfer")
@orderbook_url_option()
@ignore_ssl_option()
@tplus_account_option()
@click.option("--source", "source_index", type=int, required=True, help="Source sub-account index.")
@click.option("--target", "target_index", type=int, required=True, help="Target sub-account index.")
@click.option("--asset", "asset_id", required=True, help="Asset identifier.")
@click.option("--amount", type=int, required=True)
@pass_cli_context
def _transfer(
    cli_ctx: CLIContext, source_index: int, target_index: int, asset_id: str, amount: int
):
    """Transfer between funding and trading accounts."""
    from tplus.model.asset_identifier import AssetIdentifier

    client = cli_ctx.orderbook_client()
    response = asyncio.run(
        client.request_transfer(source_index, target_index, AssetIdentifier(asset_id), amount)
    )
    click.echo(json.dumps(response, indent=2, default=str))


@orders.command("clear")
@orderbook_url_option()
@ignore_ssl_option()
@tplus_account_option()
@click.option("--account", "account_index", type=int, required=True, help="Sub-account index.")
@click.option("--asset", "asset_id", required=True, help="Asset identifier of the position.")
@pass_cli_context
def _clear(cli_ctx: CLIContext, account_index: int, asset_id: str):
    """Clear a position on a sub-account.

    Spot of the asset is first squashed into the position's base liabilities
    (any asset, not only USD), but only while the quote leg is exactly zero: a
    short with a quote leg is closed by trading. Once the base leg is flat, spot
    USD repays a quote loss and a quote profit is moved to spot USD. A long
    moves only a quote profit to spot USD and keeps its base. Any other open
    position is rejected with ``No settled PnL while the long is open`` or
    ``No settled PnL while the short is open``.
    """
    client = cli_ctx.orderbook_client()
    response = asyncio.run(client.request_clear_position(account_index, asset_id))
    click.echo(json.dumps(response, indent=2, default=str))


@orders.command("list")
@orderbook_url_option()
@ignore_ssl_option()
@tplus_account_option()
@output_format_option()
@no_pager_option()
@click.option("--asset", "asset_id", help="Filter by asset identifier.")
@click.option("--open-only", is_flag=True, help="Only show open orders.")
@pass_cli_context
def _list(
    cli_ctx: CLIContext,
    output_format: str,
    no_pager: bool,
    asset_id: str | None,
    open_only: bool,
):
    """List orders for the current account."""
    from tplus.model.asset_identifier import AssetIdentifier

    client = cli_ctx.orderbook_client()
    if asset_id:
        result = asyncio.run(
            client.get_user_orders_for_book(AssetIdentifier(asset_id), open_only=open_only or None)
        )
    else:
        if open_only:
            raise click.UsageError("--open-only requires --asset.")
        result, _ = asyncio.run(client.get_user_orders())

    if not result:
        click.echo("No orders found.")
        return

    if output_format == "raw":
        echo_with_pager(
            [order.model_dump_json(indent=2) for order in result],
            no_pager=no_pager,
        )
        return

    render([order.model_dump() for order in result], output_format, no_pager=no_pager)
