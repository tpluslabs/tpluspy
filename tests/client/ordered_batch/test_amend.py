from decimal import Decimal

import pytest

from tplus.client.ordered_batch import (
    ActionOutcome,
    AmendOrder,
    ReplaceOrder,
    TradingAction,
    execute_ordered_batch,
)
from tplus.model.order import (
    OperationStatus,
    OrderOperationResponse,
)
from tplus.model.order_params import (
    AmendOrderParams,
    ReplaceOrderParams,
)

REPLACE_TIMESTAMP_NS = 1_700_000_000_000_000_000


@pytest.fixture(scope="session")
def received_resting_order(resting_order_id) -> OrderOperationResponse:
    """The OMS accepting a change to the resting order."""
    return OrderOperationResponse(order_id=resting_order_id, status=OperationStatus.RECEIVED)


@pytest.fixture
def amend_order(client, mocker, get_market, received_resting_order):
    return mocker.patch.object(
        client, "amend_order", new=mocker.AsyncMock(return_value=received_resting_order)
    )


@pytest.fixture
def replace_order(client, mocker, get_market, received_resting_order):
    return mocker.patch.object(
        client,
        "replace_order",
        new=mocker.AsyncMock(return_value=(received_resting_order, REPLACE_TIMESTAMP_NS)),
    )


@pytest.mark.anyio
async def test_execute_ordered_batch_amend_after_replace_expects_its_revision(
    client,
    replace_order,
    amend_order,
    market_asset,
    resting_order_id,
    price_trigger,
    other_market_asset,
):
    actions: list[TradingAction] = [
        ReplaceOrder(
            params=ReplaceOrderParams(
                original_order_id=resting_order_id,
                asset_id=market_asset,
                new_quantity=Decimal("0.4"),
                new_price=Decimal("101"),
                new_trigger=price_trigger,
            )
        ),
        AmendOrder(
            params=AmendOrderParams(
                order_id=resting_order_id, asset_id=market_asset, new_quantity=Decimal("0.3")
            )
        ),
        AmendOrder(
            params=AmendOrderParams(
                order_id=resting_order_id,
                asset_id=other_market_asset,
                new_quantity=Decimal("0.3"),
            )
        ),
    ]

    report = await execute_ordered_batch(client, actions)

    replace_revision = report.results[0].revision
    first_amend, other_market_amend = amend_order.call_args_list
    assert replace_revision is not None
    assert report.results[1].outcome == ActionOutcome.COMPLETED
    assert replace_order.call_args.kwargs["new_trigger"] == price_trigger
    assert replace_order.call_args.kwargs["request_timestamp_ns"] == replace_revision
    assert first_amend.kwargs["expected_authorization_revision"] == replace_revision
    assert other_market_amend.kwargs["expected_authorization_revision"] is None
