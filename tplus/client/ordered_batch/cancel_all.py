import time

import anyio

from tplus.client.ordered_batch.actions import CancelAllAction, CancelAllOrdersForAsset
from tplus.client.ordered_batch.order_fill import CreateOrderRun, seconds_until
from tplus.client.ordered_batch.report import ActionOutcome, ActionResult
from tplus.client.ordered_batch.results import (
    OPEN_AFTER_CANCEL_REASON,
    StepIdentity,
    failure_result,
    partial_cancel_all_result,
)
from tplus.model.asset_identifier import AssetIdentifier
from tplus.model.batch_order import CancelAllOrdersResponse
from tplus.model.order import OrderResponse

OPEN_ORDERS_PAGE_LIMIT = 1_000
"""The most orders one OMS order page holds."""


class CancelAllRun(CreateOrderRun):
    """The cancel-all steps of an ordered batch."""

    async def run_cancel_all(self, action: CancelAllAction, deadline: float) -> ActionResult:
        created_before_ns = time.time_ns()
        try:
            with anyio.fail_after(seconds_until(deadline)):
                response = await self.submit_cancel_all(action)

        except Exception as err:
            return failure_result(StepIdentity(), err)

        if response.failures:
            return partial_cancel_all_result(response)

        asset_id = action.asset_id if isinstance(action, CancelAllOrdersForAsset) else None
        return await self.await_cancels(asset_id, created_before_ns, deadline)

    async def submit_cancel_all(self, action: CancelAllAction) -> CancelAllOrdersResponse:
        if isinstance(action, CancelAllOrdersForAsset):
            return await self.client.cancel_all_orders_for_asset(action.asset_id)

        return await self.client.cancel_all_orders()

    async def await_cancels(
        self, asset_id: AssetIdentifier | None, created_before_ns: int, deadline: float
    ) -> ActionResult:
        """``completed`` once no order created before the cancel is open, ``incomplete`` at ``deadline``."""
        with anyio.move_on_after(seconds_until(deadline)):
            await self.poll_until(
                lambda: self.read_open_orders(asset_id),
                lambda orders: all(order.timestamp_ns >= created_before_ns for order in orders),
            )
            return ActionResult(outcome=ActionOutcome.COMPLETED)

        return ActionResult(outcome=ActionOutcome.INCOMPLETE, reason=OPEN_AFTER_CANCEL_REASON)

    async def read_open_orders(
        self, asset_id: AssetIdentifier | None
    ) -> list[OrderResponse] | None:
        """The user's open orders, in ``asset_id``'s market or every market."""
        try:
            orders, page = await self.client.get_user_orders(
                open_only=True, limit=OPEN_ORDERS_PAGE_LIMIT
            )

        except Exception as err:
            self.client.logger.warning(f"Open order read failed: {err!r}")
            return None

        if page.get("has_next_page"):
            self.client.logger.warning("Open orders exceed one page, reading again")
            return None

        return [order for order in orders if asset_id is None or order.base_asset == asset_id]
