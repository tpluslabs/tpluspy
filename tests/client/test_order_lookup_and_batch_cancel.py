from decimal import Decimal

import pytest

from tplus.model.asset_identifier import AssetIdentifier
from tplus.model.batch_order import BatchCancelStatus
from tplus.model.order import OrderResponse, Side


@pytest.fixture(scope="session")
def book_order():
    return OrderResponse(
        order_id="order-1",
        base_asset=AssetIdentifier("200"),
        side=Side.BUY,
        limit_price=Decimal("100"),
        quantity=Decimal("5"),
        amount=None,
        max_sellable_amount=None,
        max_sellable_quantity=None,
        finalized_filled_quantity=Decimal(0),
        confirmed_filled_quantity=Decimal(0),
        finalized_filled_amount=Decimal(0),
        confirmed_filled_amount=Decimal(0),
        finalized_trading_fees_amount=Decimal(0),
        confirmed_trading_fees_amount=Decimal(0),
        good_until_timestamp_ns=None,
        timestamp_ns=1_700_000_000_000_000_000,
        status="Open",
        trigger_above_price=None,
        trigger_below_price=None,
        last_update_timestamp_ns=None,
    )


@pytest.fixture(scope="session")
def ended_book_order(book_order):
    return book_order.model_copy(
        update={
            "tplus_order_id": "0xa1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1",
            "status": "Completed",
        }
    )


@pytest.fixture(scope="session")
def live_book_order(book_order):
    return book_order.model_copy(update={"tplus_order_id": "0xb2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2"})


@pytest.mark.anyio
async def test_get_order_looks_up_by_query(mock_client, book_order):
    client, request = mock_client
    request.return_value = book_order.model_dump(mode="json")

    order = await client.get_order("order-1")

    assert request.call_args.args[:2] == ("GET", "/orders/lookup")
    assert request.call_args.kwargs["params"] == {"order_id": "order-1"}
    assert order == book_order


@pytest.mark.anyio
async def test_get_order_reads_the_tplus_order_id(mock_client, live_book_order):
    client, request = mock_client
    request.return_value = live_book_order.model_dump(mode="json")

    order = await client.get_order("order-1")

    assert request.call_args.args[:2] == ("GET", "/orders/lookup")
    assert order == live_book_order


@pytest.mark.anyio
async def test_get_order_reads_the_parent_order_id(mock_client, book_order):
    """A child order's view names its parent order by order id; an order without a parent
    reads ``None``."""
    client, request = mock_client
    request.return_value = {
        **book_order.model_dump(mode="json"),
        "parent_id": "parent-1",
        "tplus_order_id": "0xb2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2",
        "parent_tplus_order_id": "0xa1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1",
    }

    child = await client.get_order("order-1")

    assert child.parent_id == "parent-1"
    assert child.parent_tplus_order_id == "0xa1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1"

    request.return_value = {
        **book_order.model_dump(mode="json"),
        "tplus_order_id": "0xa1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1",
        "parent_tplus_order_id": None,
    }

    assert (await client.get_order("order-1")).parent_tplus_order_id is None


@pytest.mark.anyio
async def test_get_orders_returns_every_order(mock_client, ended_book_order, live_book_order):
    client, request = mock_client
    request.return_value = [
        ended_book_order.model_dump(mode="json"),
        live_book_order.model_dump(mode="json"),
    ]

    orders = await client.get_orders("order-1", asset_id=AssetIdentifier("200"))

    assert request.call_args.args[:2] == ("GET", "/orders/lookup/all")
    assert request.call_args.kwargs["params"] == {"order_id": "order-1", "asset_id": "200"}
    assert orders == [ended_book_order, live_book_order]


@pytest.mark.anyio
async def test_get_orders_returns_an_empty_list_for_an_unknown_id(mock_client):
    client, request = mock_client
    request.return_value = []

    assert await client.get_orders("order-1") == []
    assert request.call_args.args[:2] == ("GET", "/orders/lookup/all")
    assert request.call_args.kwargs["params"] == {"order_id": "order-1"}


@pytest.mark.anyio
async def test_cancel_orders_sends_one_batch(mock_client):
    client, request = mock_client
    request.return_value = {"status": "partial", "dispatched": 1, "failures": ["200"]}

    response = await client.cancel_orders(["order-1", "order-2"])

    assert request.call_args.args[:2] == ("DELETE", "/orders/cancel-batch")
    assert request.call_args.kwargs["json_data"] == {"order_ids": ["order-1", "order-2"]}
    assert (response.status, response.dispatched, response.failures) == (
        BatchCancelStatus.PARTIAL,
        1,
        ["200"],
    )


@pytest.mark.anyio
async def test_cancel_all_names_the_sub_account_only_when_given(mock_client):
    client, request = mock_client
    request.return_value = {"status": "accepted"}

    await client.cancel_all_orders()
    assert request.call_args.args[:2] == ("DELETE", "/orders/cancel-all")
    assert request.call_args.kwargs["params"] is None

    await client.cancel_all_orders(sub_account=2)
    assert request.call_args.kwargs["params"] == {"sub_account": 2}

    await client.cancel_all_orders_for_asset(AssetIdentifier("200"), sub_account=2)
    assert request.call_args.args[:2] == ("DELETE", "/orders/cancel-all/200")
    assert request.call_args.kwargs["params"] == {"sub_account": 2}


@pytest.mark.anyio
async def test_cancel_all_after_posts_the_countdown(mock_client):
    client, request = mock_client
    request.return_value = {"deadline_ms": 1234}

    response = await client.cancel_all_after(2, 30_000)

    assert request.call_args.args[:2] == ("POST", "/orders/cancel-all/after")
    assert request.call_args.kwargs["json_data"] == {"sub_account": 2, "timeout_ms": 30_000}
    assert response.deadline_ms == 1234
