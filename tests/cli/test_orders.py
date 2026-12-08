from decimal import Decimal

import pytest

from tplus._cli import cli
from tplus.client.orderbook import OrderBookClient
from tplus.exceptions import from_error_body
from tplus.model.asset_identifier import AssetIdentifier
from tplus.model.market import Market
from tplus.model.order import OperationStatus, OrderOperationResponse, OrderResponse, Side

from .conftest import PRIVATE_KEY_HEX

ASSET_ID = "1"
ORDER_ID = "order-abc"
ORDERBOOK_URL = "http://orderbook.test"
BELOW_MINIMUM_CODE = "ORDER_BELOW_MINIMUM_SIZE"
BELOW_MINIMUM_MESSAGE = "The order is worth less than the minimum order size"


@pytest.fixture
def trader(runner, user_dir, monkeypatch):
    runner.invoke(cli, ["accounts", "add", "trader"], input=f"{PRIVATE_KEY_HEX}\n")
    monkeypatch.setenv("TPLUS_ACCOUNT", "trader")
    monkeypatch.setenv("TPLUS_ORDERBOOK_BASE_URL", ORDERBOOK_URL)


@pytest.fixture(scope="session")
def place_limit_order_args():
    return [
        "orders",
        "place",
        "--asset",
        ASSET_ID,
        "--side",
        "buy",
        "--type",
        "limit",
        "--quantity",
        "5",
        "--price",
        "100",
    ]


@pytest.fixture(scope="session")
def operation_response() -> OrderOperationResponse:
    return OrderOperationResponse(order_id=ORDER_ID, status=OperationStatus.RECEIVED)


@pytest.fixture(scope="session")
def open_order() -> OrderResponse:
    zero = Decimal("0")
    return OrderResponse(
        order_id=ORDER_ID,
        base_asset=AssetIdentifier(ASSET_ID),
        side=Side.BUY,
        limit_price=Decimal("100"),
        quantity=Decimal("5"),
        amount=None,
        max_sellable_amount=None,
        max_sellable_quantity=None,
        finalized_filled_quantity=zero,
        confirmed_filled_quantity=zero,
        finalized_filled_amount=zero,
        confirmed_filled_amount=zero,
        finalized_trading_fees_amount=zero,
        confirmed_trading_fees_amount=zero,
        good_until_timestamp_ns=None,
        timestamp_ns=0,
        status="Open",
        trigger_above_price=None,
        trigger_below_price=None,
        last_update_timestamp_ns=None,
    )


@pytest.fixture(scope="session")
def market() -> Market:
    return Market(
        asset_id=AssetIdentifier(ASSET_ID), book_price_decimals=2, book_quantity_decimals=4
    )


@pytest.fixture
def mock_orderbook_client(mocker, operation_response, open_order):
    client = mocker.AsyncMock(spec=OrderBookClient)
    client.create_limit_order.return_value = operation_response
    client.create_market_order.return_value = operation_response
    client.replace_order.return_value = (operation_response, 0)
    client.cancel_order.return_value = operation_response
    client.get_user_orders_for_book.return_value = [open_order]
    mocker.patch("tplus._cli._context.CLIContext.orderbook_client", return_value=client)
    return client


def test_orders_place_list_cancel(runner, mock_orderbook_client):
    asset = AssetIdentifier(ASSET_ID)
    place = runner.invoke(
        cli,
        [
            "orders",
            "place",
            "--asset",
            ASSET_ID,
            "--side",
            "buy",
            "--type",
            "limit",
            "--quantity",
            "0.0005",
            "--price",
            "1.05",
        ],
    )
    assert place.exit_code == 0, place.output
    assert ORDER_ID in place.output
    mock_orderbook_client.create_limit_order.assert_awaited_once_with(
        quantity=Decimal("0.0005"), price=Decimal("1.05"), side="buy", asset_id=asset
    )

    market = runner.invoke(
        cli,
        [
            "orders",
            "place",
            "--asset",
            ASSET_ID,
            "--side",
            "sell",
            "--type",
            "market",
            "--quantity",
            "7",
        ],
    )
    assert market.exit_code == 0, market.output
    mock_orderbook_client.create_market_order.assert_awaited_once_with(
        side="sell", base_quantity=Decimal("7"), asset_id=asset
    )

    replaced = runner.invoke(
        cli,
        ["orders", "replace", ORDER_ID, "--asset", ASSET_ID, "--quantity", "6", "--price", "1.50"],
    )
    assert replaced.exit_code == 0, replaced.output
    mock_orderbook_client.replace_order.assert_awaited_once_with(
        original_order_id=ORDER_ID,
        asset_id=asset,
        new_quantity=Decimal("6"),
        new_price=Decimal("1.50"),
    )

    listed = runner.invoke(cli, ["orders", "list", "--asset", ASSET_ID, "--open-only"])
    assert listed.exit_code == 0, listed.output
    assert ORDER_ID in listed.output
    mock_orderbook_client.get_user_orders_for_book.assert_awaited_once_with(asset, open_only=True)

    cancel = runner.invoke(cli, ["orders", "cancel", ORDER_ID, "--asset", ASSET_ID])
    assert cancel.exit_code == 0, cancel.output
    assert ORDER_ID in cancel.output
    mock_orderbook_client.cancel_order.assert_awaited_once_with(ORDER_ID, asset)


@pytest.mark.parametrize("value", ["abc", "1.5f", "1e3", "-1", "nan", "1."])
def test_orders_place_rejects_non_decimal(runner, mock_orderbook_client, value):
    argv = ["orders", "place", "--asset", ASSET_ID, "--side", "buy", "--quantity", "1"]

    result = runner.invoke(cli, [*argv, "--price", value])

    assert result.exit_code == 2
    assert f"{value!r} is not a decimal number in whole units, e.g. 1.5" in result.output
    mock_orderbook_client.create_limit_order.assert_not_awaited()


def test_orders_place_off_tick_price(runner, mock_orderbook_client, market):
    mock_orderbook_client.create_limit_order.side_effect = lambda **kwargs: market.to_book_price(
        kwargs["price"]
    )
    argv = ["orders", "place", "--asset", ASSET_ID, "--side", "buy", "--quantity", "12"]

    result = runner.invoke(cli, [*argv, "--price", "1.055"])

    assert result.exit_code == 2
    assert "Error: Invalid value for --price: " in result.output
    assert "price 1.055 is not a whole number at 2 decimals" in result.output
    assert "Traceback" not in result.output


@pytest.fixture
def mock_create_limit_order_below_minimum(mocker):
    error = from_error_body(
        {"code": BELOW_MINIMUM_CODE, "message": BELOW_MINIMUM_MESSAGE, "retryable": False},
        status_code=400,
    )
    return mocker.patch.object(OrderBookClient, "create_limit_order", side_effect=error)


def test_cli_server_error_is_click_error(
    runner, trader, place_limit_order_args, mock_create_limit_order_below_minimum
):
    place = runner.invoke(cli, place_limit_order_args)

    assert place.exit_code == 1
    assert f"Error: [{BELOW_MINIMUM_CODE}] {BELOW_MINIMUM_MESSAGE}" in place.output
    assert "Traceback" not in place.output
    assert mock_create_limit_order_below_minimum.await_count == 1


def test_orders_transfer_unscalable_amount(runner, trader):
    argv = ["orders", "transfer", "--source", "0", "--target", "1", "--asset", ASSET_ID]

    result = runner.invoke(cli, [*argv, "--amount", "0.0000000000000000001"])

    assert result.exit_code == 2
    assert "Invalid value for --amount" in result.output
    assert "Traceback" not in result.output
