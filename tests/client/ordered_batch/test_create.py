from decimal import Decimal

import httpx
import pytest

from tests.client.ordered_batch.constants import (
    PRICE_DECIMALS,
    QUANTITY_DECIMALS,
    SHORT_ACTION_TIMEOUT_SECS,
)
from tplus.client.ordered_batch import (
    ActionOutcome,
    CreateLimitOrder,
    CreateMarketOrder,
    allow_all_failures,
    execute_ordered_batch,
)
from tplus.client.ordered_batch.limits import MIN_POLL_INTERVAL_SECS
from tplus.model.order import (
    OperationStatus,
    OrderOperationResponse,
    OrderResponse,
    Side,
    ViewOrderStatus,
)
from tplus.model.order_params import (
    MarketOrderParams,
)
from tplus.model.order_trigger import OrderTrigger

SIGNING_TIME_NS = 1_700_000_000_250_000_000
UNSCALABLE_PRICE = Decimal("100.255")
BUY_QUOTE_QUANTITY = Decimal("250.5")
BUY_FILL_PRICE = Decimal("25.07")
ADMITTED_TPLUS_ORDER_ID = "0x00000003000000020000011f71fb04cb"
REUSING_TPLUS_ORDER_ID = "0x00000003000000020000011f71fb04cc"


@pytest.fixture
def cancel_order(client, mocker):
    return mocker.patch.object(client, "cancel_order", new=mocker.AsyncMock())


@pytest.fixture
def get_orders(client, mocker):
    return mocker.patch.object(client, "get_orders", new=mocker.AsyncMock())


@pytest.fixture(scope="session")
def received_order(order_id) -> OrderOperationResponse:
    """The OMS accepting a request for the order under test."""
    return OrderOperationResponse(order_id=order_id, status=OperationStatus.RECEIVED)


@pytest.fixture
def create_market_order(client, mocker, get_market, received_order):
    return mocker.patch.object(
        client, "create_market_order", new=mocker.AsyncMock(return_value=received_order)
    )


@pytest.fixture
def create_limit_order(client, mocker, get_market, received_order):
    return mocker.patch.object(
        client, "create_limit_order", new=mocker.AsyncMock(return_value=received_order)
    )


@pytest.fixture
def freeze_signing_time(mocker):
    return mocker.patch("time.time_ns", return_value=SIGNING_TIME_NS)


@pytest.fixture(scope="session")
def buy_params(market_asset, order_id):
    return MarketOrderParams(
        asset_id=market_asset, side=Side.BUY, quote_quantity=BUY_QUOTE_QUANTITY, order_id=order_id
    )


@pytest.fixture(scope="session")
def trigger_sell_params(sell_params, price_trigger):
    order_trigger = OrderTrigger(parent_order_id=None, trigger=price_trigger)
    return sell_params.model_copy(update={"trigger": order_trigger})


@pytest.fixture(scope="session")
def create_trigger_sell(trigger_sell_params):
    return CreateLimitOrder(params=trigger_sell_params)


@pytest.mark.anyio
async def test_execute_ordered_batch_server_error_without_envelope_is_uncertain(
    client, create_limit_order, request_clear_position, create_sell, clear_position, order_id
):
    request = httpx.Request("POST", "http://example.com/orders/create")
    bad_gateway = httpx.Response(502, text="<html>502 Bad Gateway</html>", request=request)
    create_limit_order.side_effect = httpx.HTTPStatusError(
        "502", request=request, response=bad_gateway
    )

    report = await execute_ordered_batch(client, allow_all_failures([create_sell, clear_position]))

    assert [result.outcome for result in report.results] == [
        ActionOutcome.UNCERTAIN,
        ActionOutcome.UNEXECUTED,
    ]
    assert report.results[0].order_id == order_id
    request_clear_position.assert_not_awaited()


@pytest.mark.anyio
async def test_execute_ordered_batch_closed_order_is_a_partial_fill(
    client, create_limit_order, get_orders, build_order, create_sell, margin_target, order_id
):
    get_orders.return_value = [
        build_order(status=ViewOrderStatus.CLOSED, canceled=True, finalized_filled_quantity=2)
    ]

    report = await execute_ordered_batch(
        client, [create_sell], poll_interval_secs=MIN_POLL_INTERVAL_SECS
    )

    result = report.results[0]
    assert (result.outcome, result.filled_quantity) == (ActionOutcome.PARTIAL_FILL, 2)
    assert result.order_id == order_id
    assert create_limit_order.call_args.kwargs["target"] == margin_target


@pytest.mark.anyio
async def test_execute_ordered_batch_trigger_order_completes_on_acceptance(
    client, create_limit_order, get_orders, cancel_order, create_trigger_sell, order_id
):
    report = await execute_ordered_batch(client, [create_trigger_sell])

    result = report.results[0]
    assert (result.outcome, result.reason) == (
        ActionOutcome.COMPLETED,
        f"order {order_id} was accepted; the step did not wait for its fill",
    )
    get_orders.assert_not_awaited()
    cancel_order.assert_not_awaited()


@pytest.mark.anyio
async def test_execute_ordered_batch_wait_for_fill_false_advances(
    client, create_limit_order, request_clear_position, create_sell, clear_position
):
    non_waiting_sell = create_sell.model_copy(update={"wait_for_fill": False})

    report = await execute_ordered_batch(client, [non_waiting_sell, clear_position])

    assert [result.outcome for result in report.results] == [
        ActionOutcome.COMPLETED,
        ActionOutcome.COMPLETED,
    ]


@pytest.mark.anyio
async def test_execute_ordered_batch_trigger_order_with_wait_for_fill_waits(
    client, create_limit_order, get_orders, build_order, create_trigger_sell
):
    get_orders.return_value = [build_order(status=ViewOrderStatus.COMPLETED)]
    waiting_sell = create_trigger_sell.model_copy(update={"wait_for_fill": True})

    report = await execute_ordered_batch(
        client, [waiting_sell], poll_interval_secs=MIN_POLL_INTERVAL_SECS
    )

    assert (report.results[0].outcome, report.results[0].reason) == (ActionOutcome.COMPLETED, None)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("method", "step_type", "params_fixture"),
    [
        pytest.param(
            "create_limit_order_from_params", CreateLimitOrder, "trigger_sell_params", id="limit"
        ),
        pytest.param(
            "create_market_order_from_params", CreateMarketOrder, "buy_params", id="market"
        ),
    ],
)
async def test_execute_ordered_batch_create_step_signs_the_client_request(
    request, build_order_client, freeze_signing_time, method, step_type, params_fixture
):
    params = request.getfixturevalue(params_fixture)
    client, order_book = build_order_client(PRICE_DECIMALS, QUANTITY_DECIMALS)

    await getattr(client, method)(params)
    await execute_ordered_batch(client, [step_type(params=params, wait_for_fill=False)])

    client_order, step_order = order_book.orders
    assert step_order == client_order


@pytest.mark.anyio
async def test_execute_ordered_batch_unscalable_price_is_not_sent(
    build_order_client, sell_params, order_id
):
    client, order_book = build_order_client(PRICE_DECIMALS, QUANTITY_DECIMALS)
    unscalable_sell = sell_params.model_copy(update={"price": UNSCALABLE_PRICE})

    report = await execute_ordered_batch(client, [CreateLimitOrder(params=unscalable_sell)])

    assert (report.results[0].outcome, report.results[0].reason) == (
        ActionOutcome.FAILED,
        "could not prepare the step, nothing was sent: "
        f"price {UNSCALABLE_PRICE} is not a whole number at {PRICE_DECIMALS} book decimals",
    )
    assert report.results[0].order_id == order_id
    assert order_book.orders == []


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("filled_quantity", "outcome"),
    [
        pytest.param(Decimal("9.9920"), ActionOutcome.COMPLETED, id="remainder-below-one-step"),
        pytest.param(Decimal("9.9910"), ActionOutcome.PARTIAL_FILL, id="remainder-above-one-step"),
    ],
)
async def test_execute_ordered_batch_quote_sized_order_one_step_boundary(
    client, create_market_order, get_orders, build_order, buy_params, filled_quantity, outcome
):
    get_orders.return_value = [
        build_order(
            side=Side.BUY,
            status=ViewOrderStatus.CLOSED,
            quantity=None,
            amount=BUY_QUOTE_QUANTITY,
            finalized_filled_quantity=filled_quantity,
            finalized_filled_amount=filled_quantity * BUY_FILL_PRICE,
        )
    ]

    report = await execute_ordered_batch(
        client, [CreateMarketOrder(params=buy_params)], poll_interval_secs=MIN_POLL_INTERVAL_SECS
    )

    assert report.results[0].outcome == outcome


@pytest.mark.anyio
async def test_execute_ordered_batch_unfilled_order_waits_for_its_end_after_cancel(
    client,
    create_limit_order,
    get_orders,
    cancel_order,
    build_order,
    create_sell,
    received_order,
):
    open_order = build_order()
    closed_order = build_order(
        status=ViewOrderStatus.CLOSED, canceled=True, finalized_filled_quantity=2
    )
    stale_views = iter([open_order])

    def read_orders(*args, **kwargs) -> list[OrderResponse]:
        if not cancel_order.await_count:
            return [open_order]

        return [next(stale_views, closed_order)]

    get_orders.side_effect = read_orders
    cancel_order.return_value = received_order

    report = await execute_ordered_batch(
        client,
        [create_sell],
        action_timeout_secs=SHORT_ACTION_TIMEOUT_SECS,
        poll_interval_secs=MIN_POLL_INTERVAL_SECS,
    )

    result = report.results[0]
    assert (result.outcome, result.remainder_cancel) == (
        ActionOutcome.PARTIAL_FILL,
        ActionOutcome.COMPLETED,
    )


@pytest.mark.anyio
async def test_execute_ordered_batch_incomplete_order_stops_an_allow_failure_batch(
    client,
    create_limit_order,
    get_orders,
    cancel_order,
    request_clear_position,
    build_order,
    create_sell,
    clear_position,
    received_order,
):
    get_orders.return_value = [build_order()]
    cancel_order.return_value = received_order

    report = await execute_ordered_batch(
        client,
        allow_all_failures([create_sell, clear_position]),
        action_timeout_secs=SHORT_ACTION_TIMEOUT_SECS,
        poll_interval_secs=MIN_POLL_INTERVAL_SECS,
    )

    assert [result.outcome for result in report.results] == [
        ActionOutcome.INCOMPLETE,
        ActionOutcome.UNEXECUTED,
    ]
    request_clear_position.assert_not_awaited()


@pytest.mark.anyio
async def test_execute_ordered_batch_reused_order_id(
    client, create_limit_order, get_orders, build_order, create_sell, order_id
):
    create_limit_order.return_value = OrderOperationResponse(
        order_id=order_id,
        status=OperationStatus.RECEIVED,
        tplus_order_id=ADMITTED_TPLUS_ORDER_ID,
    )
    get_orders.return_value = [
        build_order(
            status=ViewOrderStatus.CLOSED,
            canceled=True,
            finalized_filled_quantity=2,
            tplus_order_id=ADMITTED_TPLUS_ORDER_ID,
        ),
        build_order(status=ViewOrderStatus.COMPLETED, tplus_order_id=REUSING_TPLUS_ORDER_ID),
    ]

    report = await execute_ordered_batch(
        client, [create_sell], poll_interval_secs=MIN_POLL_INTERVAL_SECS
    )

    assert report.results[0].outcome == ActionOutcome.PARTIAL_FILL


@pytest.mark.anyio
async def test_execute_ordered_batch_unreadable_market_keeps_the_order_id(
    client, get_market, create_limit_order, create_sell, order_id
):
    get_market.side_effect = httpx.ConnectError("market read failed")

    report = await execute_ordered_batch(client, [create_sell])

    assert (report.results[0].outcome, report.results[0].order_id) == (
        ActionOutcome.FAILED,
        order_id,
    )
    create_limit_order.assert_not_awaited()
