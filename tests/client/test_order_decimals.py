from decimal import Decimal

import pytest

from tplus.exceptions import ScaleError
from tplus.model.order import CreateOrderRequest
from tplus.model.order_trigger import OrderTrigger, TriggerAbove
from tplus.utils.limit_order import create_limit_order_ob_request_payload
from tplus.utils.user import User


@pytest.fixture(scope="session")
def book_units_order_request(market_asset) -> CreateOrderRequest:
    return create_limit_order_ob_request_payload(
        quantity=1_500,
        price=10_540_025,
        side="Buy",
        signer=User(),
        book_quantity_decimals=4,
        book_price_decimals=2,
        asset_identifier=market_asset,
        order_id="book-units",
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("method", "price_decimals", "quantity_decimals", "order_kwargs", "field_path", "expected"),
    [
        pytest.param(
            "create_limit_order",
            2,
            4,
            {"price": Decimal("105400.25"), "quantity": Decimal("0.0001")},
            ("Limit", "limit_price"),
            10_540_025,
            id="limit-price-2",
        ),
        pytest.param(
            "create_limit_order",
            2,
            4,
            {"price": Decimal("0.01"), "quantity": Decimal("0.15")},
            ("Limit", "quantity"),
            1_500,
            id="base-quantity-4",
        ),
        pytest.param(
            "create_market_order",
            2,
            4,
            {"quote_quantity": Decimal("250.5")},
            ("Market", "quantity", "QuoteAsset", "quantity"),
            25_050,
            id="quote-sized-amount-2",
        ),
        pytest.param(
            "create_market_order",
            2,
            -3,
            {"base_quantity": Decimal("5000")},
            ("Market", "quantity", "BaseAsset", "quantity"),
            5,
            id="base-quantity-negative-3",
        ),
        pytest.param(
            "create_market_order",
            2,
            4,
            {"base_quantity": Decimal("0.0001"), "max_sellable_amount": Decimal("250.5")},
            ("Market", "quantity", "BaseAsset", "max_sellable_amount"),
            25_050,
            id="max-sellable-amount-2",
        ),
        pytest.param(
            "create_market_order",
            2,
            4,
            {"quote_quantity": Decimal("0.01"), "max_sellable_quantity": Decimal("0.15")},
            ("Market", "quantity", "QuoteAsset", "max_sellable_quantity"),
            1_500,
            id="max-sellable-quantity-4",
        ),
    ],
)
async def test_create_order_scales_decimal_by_book_decimals(
    build_order_client,
    market_asset,
    method,
    price_decimals,
    quantity_decimals,
    order_kwargs,
    field_path,
    expected,
):
    client, order_book = build_order_client(price_decimals, quantity_decimals)

    await getattr(client, method)(side="Buy", asset_id=market_asset, **order_kwargs)

    field = order_book.orders[0]["order"]["details"]
    for key in field_path:
        field = field[key]

    assert field == expected


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("method", "order_kwargs", "field", "error_match"),
    [
        pytest.param(
            "create_limit_order",
            {"price": Decimal("105400.255"), "quantity": Decimal("1000")},
            "price",
            "is not a whole number",
            id="limit-fractional-price",
        ),
        pytest.param(
            "create_limit_order",
            {"price": Decimal("0.01"), "quantity": Decimal("5500")},
            "quantity",
            "is not a whole number",
            id="limit-fractional-quantity-negative-decimals",
        ),
        pytest.param(
            "create_limit_order",
            {"price": Decimal("184467440737095516.16"), "quantity": Decimal("1000")},
            "price",
            "does not fit u64",
            id="limit-price-exceeds-u64",
        ),
        pytest.param(
            "create_market_order",
            {"quote_quantity": Decimal("250.555")},
            "quote_quantity",
            "is not a whole number",
            id="market-fractional-quote-quantity",
        ),
        pytest.param(
            "create_market_order",
            {"base_quantity": Decimal("5500")},
            "base_quantity",
            "is not a whole number",
            id="market-fractional-base-quantity-negative-decimals",
        ),
        pytest.param(
            "create_market_order",
            {"base_quantity": Decimal("5000"), "max_sellable_amount": Decimal("0.001")},
            "max_sellable_amount",
            "is not a whole number",
            id="market-sub-unit-max-sellable-amount",
        ),
        pytest.param(
            "create_market_order",
            {"quote_quantity": Decimal("1.00"), "max_sellable_quantity": Decimal("5500")},
            "max_sellable_quantity",
            "is not a whole number",
            id="market-fractional-max-sellable-quantity",
        ),
        pytest.param(
            "create_market_order",
            {"quote_quantity": Decimal("184467440737095516.16")},
            "quote_quantity",
            "does not fit u64",
            id="market-quote-quantity-exceeds-u64",
        ),
        pytest.param(
            "create_market_order",
            {"base_quantity": 5000.0},
            "base_quantity",
            "must be a Decimal in whole units",
            id="market-float-base-quantity",
        ),
    ],
)
async def test_create_order_refuses_unscalable_value(
    build_order_client, market_asset, method, order_kwargs, field, error_match
):
    client, order_book = build_order_client(2, -3)

    with pytest.raises(ScaleError, match=f"^{field} .*{error_match}") as error:
        await getattr(client, method)(side="Buy", asset_id=market_asset, **order_kwargs)

    assert error.value.field == field
    assert order_book.orders == []


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("method", "order_kwargs", "raw_method"),
    [
        pytest.param(
            "create_limit_order",
            {"quantity": Decimal("0.15"), "price": 10_540_025, "side": "Buy"},
            "send_order",
            id="create-int",
        ),
        pytest.param(
            "create_limit_order",
            {"quantity": Decimal("0.15"), "price": 105_400.25, "side": "Buy"},
            "send_order",
            id="create-float",
        ),
        pytest.param(
            "create_limit_order",
            {"quantity": Decimal("0.15"), "price": True, "side": "Buy"},
            "send_order",
            id="create-bool",
        ),
        pytest.param(
            "create_limit_order",
            {
                "quantity": Decimal("0.15"),
                "price": Decimal("95000"),
                "side": "Buy",
                "trigger": OrderTrigger(
                    parent_order_id=None, trigger=TriggerAbove(price=9_500_000)
                ),
            },
            "send_order",
            id="create-trigger-int",
        ),
        pytest.param(
            "replace_order",
            {
                "original_order_id": "order-abc",
                "new_quantity": Decimal("0.15"),
                "new_price": 10_540_025,
            },
            "replace_multiple_orders",
            id="replace-int",
        ),
        pytest.param(
            "replace_order",
            {
                "original_order_id": "order-abc",
                "new_quantity": Decimal("0.15"),
                "new_price": Decimal("95000"),
                "new_trigger": TriggerAbove(price=9_500_000),
            },
            "replace_multiple_orders",
            id="replace-trigger-int",
        ),
        pytest.param(
            "amend_order",
            {"order_id": "order-abc", "new_quantity": 1_500},
            "amend_multiple_orders",
            id="amend-int",
        ),
    ],
)
async def test_to_book_units_refuses_non_decimal(
    build_order_client, market_asset, method, order_kwargs, raw_method
):
    client, order_book = build_order_client(2, 4)

    with pytest.raises(
        ScaleError,
        match=f"must be a Decimal in whole units; .*pass it to {raw_method}$",
    ):
        await getattr(client, method)(asset_id=market_asset, **order_kwargs)

    assert order_book.orders == []


@pytest.mark.anyio
async def test_send_order_posts_request_unchanged(build_order_client, book_units_order_request):
    client, order_book = build_order_client(2, 4)

    await client.send_order(book_units_order_request)

    assert order_book.orders == [book_units_order_request.model_dump(mode="json")]
