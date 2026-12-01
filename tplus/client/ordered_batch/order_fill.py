from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, TypeVar

import anyio

from tplus.client.ordered_batch.actions import CreateOrderAction, waits_for_fill
from tplus.client.ordered_batch.report import ActionOutcome, ActionResult
from tplus.client.ordered_batch.results import (
    StepIdentity,
    classify_error,
    failure_result,
    fill_result,
    operation_result,
    preparation_failure,
)
from tplus.model.asset_identifier import AssetIdentifier
from tplus.model.market import Market
from tplus.model.order import (
    OperationStatus,
    OrderOperationResponse,
    OrderResponse,
    ViewOrderStatus,
)
from tplus.model.order_params import LimitOrderParams

if TYPE_CHECKING:
    from tplus.client.orderbook import OrderBookClient

PolledValue = TypeVar("PolledValue")


class CreateOrderRun:
    """The order creation steps of an ordered batch."""

    def __init__(
        self, client: "OrderBookClient", action_timeout_secs: float, poll_interval_secs: float
    ) -> None:
        self.client = client
        self.action_timeout_secs = action_timeout_secs
        self.poll_interval_secs = poll_interval_secs

    async def run_create_order(
        self, action: CreateOrderAction, order_id: str, deadline: float
    ) -> ActionResult:
        identity = StepIdentity(order_id=order_id)
        try:
            with anyio.fail_after(seconds_until(deadline)):
                market = await self.read_market_before_sending(action.params.asset_id)

        except Exception as err:
            return preparation_failure(identity, err)

        try:
            with anyio.fail_after(seconds_until(deadline)):
                response = await self.create_order(action, order_id)

        except Exception as err:
            return failure_result(identity, err)

        if response.status == OperationStatus.REJECTED:
            return operation_result(response, identity)

        if not waits_for_fill(action):
            return accepted_result(order_id, identity)

        return await self.await_fill_or_cancel(
            action, response, identity, deadline, market.book_quantity_decimals
        )

    async def read_market_before_sending(self, asset_id: AssetIdentifier) -> Market:
        """The market the client signs against."""
        return await self.client.get_market(asset_id)

    async def create_order(
        self, action: CreateOrderAction, order_id: str
    ) -> OrderOperationResponse:
        params = action.params.model_copy(update={"order_id": order_id})
        if isinstance(params, LimitOrderParams):
            return await self.client.create_limit_order_from_params(params)

        return await self.client.create_market_order_from_params(params)

    async def await_fill_or_cancel(
        self,
        action: CreateOrderAction,
        admission: OrderOperationResponse,
        identity: StepIdentity,
        deadline: float,
        book_quantity_decimals: int,
    ) -> ActionResult:
        asset_id = action.params.asset_id
        with anyio.move_on_after(seconds_until(deadline)):
            order_at_end = await self.await_end(admission, asset_id)
            return fill_result(order_at_end, identity, book_quantity_decimals)

        remainder_cancel = await self.cancel_remainder(admission.order_id, asset_id)
        return await self.resolve_unfilled_order(
            admission, asset_id, identity, remainder_cancel, book_quantity_decimals
        )

    async def resolve_unfilled_order(
        self,
        admission: OrderOperationResponse,
        asset_id: AssetIdentifier,
        identity: StepIdentity,
        remainder_cancel: ActionOutcome,
        book_quantity_decimals: int,
    ) -> ActionResult:
        """The result of an order unfilled at the deadline, once it ends after its remainder cancel."""
        result = identity.result(
            ActionOutcome.INCOMPLETE, describe_unfilled(admission.order_id, remainder_cancel)
        )
        with anyio.move_on_after(self.action_timeout_secs):
            order_at_end = await self.await_end(admission, asset_id)
            result = fill_result(order_at_end, identity, book_quantity_decimals)

        return result.model_copy(update={"remainder_cancel": remainder_cancel})

    async def await_end(
        self, admission: OrderOperationResponse, asset_id: AssetIdentifier
    ) -> OrderResponse:
        return await self.poll_until(lambda: self.read_order(admission, asset_id), has_ended)

    async def poll_until(
        self,
        read_value: Callable[[], Awaitable[PolledValue | None]],
        is_done: Callable[[PolledValue], bool],
    ) -> PolledValue:
        """The first value ``read_value`` gives that ``is_done`` accepts, read every poll interval."""
        while True:
            value = await read_value()
            if value is not None and is_done(value):
                return value

            await anyio.sleep(self.poll_interval_secs)

    async def read_order(
        self, admission: OrderOperationResponse, asset_id: AssetIdentifier
    ) -> OrderResponse | None:
        """The admitted order, or the newest under its client order ID when the OMS named none."""
        try:
            orders = await self.client.get_orders(admission.order_id, asset_id=asset_id)

        except Exception as err:
            self.client.logger.warning(f"Order {admission.order_id} read failed: {err!r}")
            return None

        if admission.tplus_order_id is None:
            return orders[-1] if orders else None

        return next(
            (order for order in orders if order.tplus_order_id == admission.tplus_order_id), None
        )

    async def cancel_remainder(self, order_id: str, asset_id: AssetIdentifier) -> ActionOutcome:
        try:
            with anyio.fail_after(self.action_timeout_secs):
                response = await self.client.cancel_order(order_id, asset_id)

        except Exception as err:
            return classify_error(err)

        return operation_result(response, StepIdentity(order_id=order_id)).outcome


def is_canceled(order: OrderResponse) -> bool:
    """Whether the book canceled the order, whatever its fills."""
    return order.status in {ViewOrderStatus.CANCELLED, ViewOrderStatus.CLOSED}


def accepted_result(order_id: str, identity: StepIdentity) -> ActionResult:
    """The result of a created order the step does not wait to fill."""
    return identity.result(
        ActionOutcome.COMPLETED,
        f"order {order_id} was accepted; the step did not wait for its fill",
    )


def describe_unfilled(order_id: str, remainder_cancel: ActionOutcome) -> str:
    if remainder_cancel == ActionOutcome.COMPLETED:
        return f"order {order_id} did not fill completely in time"

    return (
        f"order {order_id} did not fill completely in time; its remainder may still be on the book"
    )


def seconds_until(deadline: float) -> float:
    return max(deadline - anyio.current_time(), 0)


def has_ended(order: OrderResponse) -> bool:
    """Whether the order filled, or was canceled with every fill finalized."""
    if is_canceled(order):
        return not order.confirmed_filled_quantity

    return order.status == ViewOrderStatus.COMPLETED
