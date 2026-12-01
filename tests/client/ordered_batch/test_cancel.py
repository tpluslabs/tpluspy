import pytest

from tests.client.ordered_batch.constants import (
    SHORT_ACTION_TIMEOUT_SECS,
)
from tplus.client.ordered_batch import (
    ActionOutcome,
    CancelAllOrders,
    CancelAllOrdersForAsset,
    CancelOrders,
    execute_ordered_batch,
)
from tplus.client.ordered_batch.limits import MIN_POLL_INTERVAL_SECS
from tplus.model.batch_order import (
    BatchCancelResponse,
    BatchCancelStatus,
    CancelAllOrdersResponse,
)

FAR_FUTURE_NS = 2**63


@pytest.fixture
def get_user_orders(client, mocker):
    return mocker.patch.object(client, "get_user_orders", new=mocker.AsyncMock())


@pytest.fixture
def cancel_all_orders_for_asset(client, mocker):
    accepted = CancelAllOrdersResponse(status=BatchCancelStatus.ACCEPTED)
    return mocker.patch.object(
        client, "cancel_all_orders_for_asset", new=mocker.AsyncMock(return_value=accepted)
    )


@pytest.fixture
def cancel_all_orders(client, mocker):
    accepted = CancelAllOrdersResponse(status=BatchCancelStatus.ACCEPTED)
    return mocker.patch.object(
        client, "cancel_all_orders", new=mocker.AsyncMock(return_value=accepted)
    )


@pytest.fixture
def cancel_orders(client, mocker):
    return mocker.patch.object(client, "cancel_orders", new=mocker.AsyncMock())


@pytest.mark.anyio
async def test_execute_ordered_batch_cancel_orders_none_open_has_no_effect(
    client, cancel_orders, resting_order_id
):
    cancel_orders.return_value = BatchCancelResponse(
        status=BatchCancelStatus.ACCEPTED, dispatched=0
    )

    report = await execute_ordered_batch(client, [CancelOrders(order_ids=[resting_order_id])])

    assert (report.results[0].outcome, report.results[0].dispatched) == (
        ActionOutcome.NO_EFFECT,
        0,
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("for_asset", "open_order_created_ns", "outcomes"),
    [
        pytest.param(
            False,
            FAR_FUTURE_NS,
            [ActionOutcome.COMPLETED, ActionOutcome.COMPLETED],
            id="later-order-open",
        ),
        pytest.param(
            True, 10, [ActionOutcome.INCOMPLETE, ActionOutcome.UNEXECUTED], id="earlier-order-open"
        ),
    ],
)
async def test_execute_ordered_batch_cancel_all_waits_for_earlier_orders_to_go(
    client,
    cancel_all_orders,
    cancel_all_orders_for_asset,
    get_user_orders,
    request_clear_position,
    build_order,
    clear_position,
    market_asset,
    for_asset,
    open_order_created_ns,
    outcomes,
):
    open_order = build_order(timestamp_ns=open_order_created_ns)
    get_user_orders.return_value = ([open_order], {})
    cancel_all = CancelAllOrdersForAsset(asset_id=market_asset) if for_asset else CancelAllOrders()

    report = await execute_ordered_batch(
        client,
        [cancel_all, clear_position],
        action_timeout_secs=SHORT_ACTION_TIMEOUT_SECS,
        poll_interval_secs=MIN_POLL_INTERVAL_SECS,
    )

    assert [result.outcome for result in report.results] == outcomes
