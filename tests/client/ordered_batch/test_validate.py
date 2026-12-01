import pytest

from tplus.client.ordered_batch import (
    CancelOrder,
    validate_ordered_batch,
)
from tplus.exceptions import InvalidOrderedBatchError


def test_validate_ordered_batch_refuses_canceling_an_order_created_later(
    create_sell, market_asset, order_id
):
    cancel = CancelOrder(order_id=order_id, asset_id=market_asset)

    with pytest.raises(InvalidOrderedBatchError, match="exist before the batch starts"):
        validate_ordered_batch([cancel, create_sell])


def test_validate_ordered_batch_accepts_the_same_order_id_in_another_market(
    create_sell, order_id, other_market_asset
):
    other_market_cancel = CancelOrder(order_id=order_id, asset_id=other_market_asset)

    validate_ordered_batch([create_sell, other_market_cancel])
