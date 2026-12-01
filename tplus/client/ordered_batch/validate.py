from collections.abc import Sequence

from tplus.client.ordered_batch.actions import (
    ORDER_TARGETING_ACTIONS,
    CancelOrders,
    CreateOrderAction,
    TradingAction,
)
from tplus.client.ordered_batch.limits import MAX_ACTIONS
from tplus.exceptions import InvalidOrderedBatchError
from tplus.model.asset_identifier import AssetIdentifier


def validate_ordered_batch(actions: Sequence[TradingAction]) -> None:
    """Refuse a batch that cannot run as written, before any request is sent.

    Raises:
        InvalidOrderedBatchError: The batch is empty, too long, or has a step that cannot run.
    """
    if not actions:
        raise InvalidOrderedBatchError("An ordered batch needs at least one action")

    if len(actions) > MAX_ACTIONS:
        raise InvalidOrderedBatchError(
            f"An ordered batch takes at most {MAX_ACTIONS} actions, got {len(actions)}"
        )

    created_orders = collect_created_orders(actions)
    for action in actions:
        validate_order_targets(action, created_orders)


def collect_created_orders(actions: Sequence[TradingAction]) -> set[tuple[AssetIdentifier, str]]:
    """The market and client order ID of every order the batch creates with an explicit client order ID."""
    created_orders: set[tuple[AssetIdentifier, str]] = set()
    for action in actions:
        if isinstance(action, CreateOrderAction) and action.params.order_id:
            created_order = (action.params.asset_id, action.params.order_id)
            if created_order in created_orders:
                raise InvalidOrderedBatchError(
                    f"Order {action.params.order_id} is created twice",
                    order_id=action.params.order_id,
                )

            created_orders.add(created_order)

    return created_orders


def validate_order_targets(
    action: TradingAction, created_orders: set[tuple[AssetIdentifier, str]]
) -> None:
    for market, order_id in targeted_orders(action):
        created_in_batch = any(
            created_id == order_id and (market is None or market == created_market)
            for created_market, created_id in created_orders
        )
        if created_in_batch:
            raise InvalidOrderedBatchError(
                f"Order {order_id} is created in the batch; target only orders that exist "
                "before the batch starts",
                order_id=order_id,
            )


def targeted_orders(action: TradingAction) -> list[tuple[AssetIdentifier | None, str]]:
    """The orders ``action`` targets, each with its market when the action names one."""
    if isinstance(action, CancelOrders):
        return [(None, order_id) for order_id in action.order_ids]

    if isinstance(action, ORDER_TARGETING_ACTIONS):
        return [(action.asset_id, action.order_id)]

    return []
