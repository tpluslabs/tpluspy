import time
from collections.abc import Sequence
from decimal import Decimal
from typing import TYPE_CHECKING

import anyio

from tplus.client.ordered_batch.actions import (
    AmendOrder,
    CancelAllAction,
    CancelOrder,
    CancelOrders,
    ClearPosition,
    CreateOrderAction,
    ReplaceOrder,
    RequestAction,
    TradingAction,
    Transfer,
)
from tplus.client.ordered_batch.balance import FullBalanceReader
from tplus.client.ordered_batch.cancel_all import CancelAllRun
from tplus.client.ordered_batch.limits import (
    ACTION_TIMEOUT_SECS,
    BATCH_TIMEOUT_SECS,
    MIN_POLL_INTERVAL_SECS,
    POLL_INTERVAL_SECS,
)
from tplus.client.ordered_batch.order_fill import seconds_until
from tplus.client.ordered_batch.report import ActionOutcome, ActionResult, OrderedBatchReport
from tplus.client.ordered_batch.results import (
    DEADLINE_REASON,
    StepIdentity,
    batch_cancel_result,
    failure_result,
    operation_result,
    preparation_failure,
    transfer_result,
)
from tplus.client.ordered_batch.validate import validate_ordered_batch
from tplus.exceptions import InvalidOrderedBatchError
from tplus.model.asset_identifier import AssetIdentifier
from tplus.model.order import OrderOperationResponse
from tplus.model.order_id import generate_order_id
from tplus.model.transfer import TransferSubAccountResponse
from tplus.utils.decimals import from_inventory_units

if TYPE_CHECKING:
    from tplus.client.orderbook import OrderBookClient


async def execute_ordered_batch(
    client: "OrderBookClient",
    actions: Sequence[TradingAction],
    *,
    action_timeout_secs: float = ACTION_TIMEOUT_SECS,
    batch_timeout_secs: float = BATCH_TIMEOUT_SECS,
    poll_interval_secs: float = POLL_INTERVAL_SECS,
) -> OrderedBatchReport:
    """Run ``actions`` one at a time, each only after the previous one completed.

    Args:
        client (OrderBookClient): Sends each step as its default user.
        actions (Sequence[TradingAction]): The steps, in run order.
        action_timeout_secs (float): How long one step may take.
        batch_timeout_secs (float): How long the whole batch may take.
        poll_interval_secs (float): How often to check whether a created order has filled.

    Returns:
        OrderedBatchReport: One result per action, in order.

    Raises:
        InvalidOrderedBatchError: The batch or a setting is invalid, and nothing was sent.
    """
    validate_ordered_batch(actions)
    validate_client(client)
    validate_poll_interval(poll_interval_secs)
    validate_timeouts(action_timeout_secs, batch_timeout_secs)
    batch_run = OrderedBatchRun(client, action_timeout_secs, batch_timeout_secs, poll_interval_secs)
    results = await batch_run.run_until_stopped(actions)
    unexecuted = build_unexecuted_result(actions, results)
    padding = [unexecuted.model_copy() for _ in range(len(actions) - len(results))]
    return OrderedBatchReport(results=results + padding)


class OrderedBatchRun(CancelAllRun):
    """One run of an ordered batch."""

    def __init__(
        self,
        client: "OrderBookClient",
        action_timeout_secs: float,
        batch_timeout_secs: float,
        poll_interval_secs: float,
    ) -> None:
        super().__init__(client, action_timeout_secs, poll_interval_secs)
        self.batch_timeout_secs = batch_timeout_secs
        self.revisions: dict[tuple[AssetIdentifier, str], int | None] = {}

    async def run_until_stopped(self, actions: Sequence[TradingAction]) -> list[ActionResult]:
        """Results of the actions run so far."""
        batch_deadline = anyio.current_time() + self.batch_timeout_secs
        results: list[ActionResult] = []
        for action in actions:
            timeout_secs = min(self.action_timeout_secs, batch_deadline - anyio.current_time())
            if timeout_secs <= 0:
                break

            result = await self.run_action(action, timeout_secs)
            results.append(result)
            if stops_batch(result, action.allow_failure):
                break

        return results

    async def run_action(self, action: TradingAction, timeout_secs: float) -> ActionResult:
        deadline = anyio.current_time() + timeout_secs
        if isinstance(action, CreateOrderAction):
            order_id = action.params.order_id or generate_order_id()
            return await self.run_create_order(action, order_id, deadline)

        if isinstance(action, CancelAllAction):
            return await self.run_cancel_all(action, deadline)

        try:
            with anyio.fail_after(timeout_secs):
                identity = await self.identify(action)

        except Exception as err:
            return preparation_failure(StepIdentity.before_preparation(action), err)

        return await self.run_request_action(action, identity, deadline)

    async def identify(self, action: RequestAction) -> StepIdentity:
        match action:
            case AmendOrder() | ReplaceOrder():
                return await self.identify_order_change(action.order_id, action.params.asset_id)

            case CancelOrder():
                return StepIdentity(order_id=action.order_id)

            case ClearPosition():
                return StepIdentity(nonce=self.resolve_nonce(action))

            case Transfer():
                return await self.identify_transfer(action)

            case _:
                return StepIdentity()

    async def identify_order_change(self, order_id: str, asset_id: AssetIdentifier) -> StepIdentity:
        await self.read_market_before_sending(asset_id)
        return StepIdentity(order_id=order_id, revision=time.time_ns())

    async def identify_transfer(self, action: Transfer) -> StepIdentity:
        amount = await self.resolve_transfer_amount(action)
        return StepIdentity(amount=amount, nonce=self.resolve_nonce(action) if amount else None)

    def resolve_nonce(self, action: ClearPosition | Transfer) -> int:
        return self.client.resolve_user_action_nonce(action.nonce)

    async def run_request_action(
        self, action: RequestAction, identity: StepIdentity, deadline: float
    ) -> ActionResult:
        try:
            with anyio.fail_after(seconds_until(deadline)):
                return await self.submit_action(action, identity)

        except Exception as err:
            return failure_result(identity, err)

    async def submit_action(self, action: RequestAction, identity: StepIdentity) -> ActionResult:
        match action:
            case AmendOrder():
                return await self.submit_amend_order(action, identity)

            case ReplaceOrder():
                return await self.submit_replace_order(action, identity)

            case CancelOrder():
                return await self.submit_cancel_order(action, identity)

            case CancelOrders():
                return await self.submit_cancel_orders(action)

            case ClearPosition():
                return await self.submit_clear_position(action, identity)

            case Transfer():
                return await self.submit_transfer(action, identity)

    async def submit_amend_order(self, action: AmendOrder, identity: StepIdentity) -> ActionResult:
        params = action.params.model_copy(
            update={"expected_authorization_revision": self.expected_revision(action)}
        )
        response = await self.client.amend_order_from_params(
            params, request_timestamp_ns=identity.revision
        )
        return self.record_order_change(response, action, identity)

    def expected_revision(self, action: AmendOrder) -> int | None:
        """The step's own expected revision, or the one an earlier step of this batch moved to."""
        if action.params.expected_authorization_revision is not None:
            return action.params.expected_authorization_revision

        return self.revisions.get((action.asset_id, action.order_id))

    async def submit_replace_order(
        self, action: ReplaceOrder, identity: StepIdentity
    ) -> ActionResult:
        response, _ = await self.client.replace_order_from_params(
            action.params, request_timestamp_ns=identity.revision
        )
        return self.record_order_change(response, action, identity)

    def record_order_change(
        self,
        response: OrderOperationResponse,
        action: AmendOrder | ReplaceOrder,
        identity: StepIdentity,
    ) -> ActionResult:
        """The amend or replace's result, remembering the revision an applied one moved to."""
        result = operation_result(response, identity)
        if result.outcome == ActionOutcome.COMPLETED:
            self.revisions[(action.asset_id, action.order_id)] = identity.revision

        return result

    async def submit_cancel_order(
        self, action: CancelOrder, identity: StepIdentity
    ) -> ActionResult:
        return operation_result(
            await self.client.cancel_order(action.order_id, action.asset_id), identity
        )

    async def submit_cancel_orders(self, action: CancelOrders) -> ActionResult:
        return batch_cancel_result(await self.client.cancel_orders(action.order_ids))

    async def submit_clear_position(
        self, action: ClearPosition, identity: StepIdentity
    ) -> ActionResult:
        await self.client.request_clear_position(
            action.account, action.asset_index, nonce=identity.nonce
        )
        return identity.result(ActionOutcome.COMPLETED)

    async def submit_transfer(self, action: Transfer, identity: StepIdentity) -> ActionResult:
        if not identity.amount:
            return ActionResult(
                outcome=ActionOutcome.NO_EFFECT,
                reason=f"account {action.source_index} holds no balance of asset {action.asset}",
            )

        response = await self.client.request_transfer(
            action.source_index,
            action.target_index,
            action.asset,
            identity.amount,
            nonce=identity.nonce,
        )
        return transfer_result(TransferSubAccountResponse.model_validate(response), identity)

    async def resolve_transfer_amount(self, action: Transfer) -> Decimal:
        if isinstance(action.amount, Decimal):
            return action.amount

        full_balance = await FullBalanceReader(self.client).read(
            action.source_index, action.target_index, action.asset
        )
        return from_inventory_units(full_balance)


def build_unexecuted_result(
    actions: Sequence[TradingAction], results: list[ActionResult]
) -> ActionResult:
    """The result of a step the batch did not send."""
    batch_stopped_by_step = bool(results) and stops_batch(
        results[-1], actions[len(results) - 1].allow_failure
    )
    reason = None if batch_stopped_by_step else DEADLINE_REASON
    return ActionResult(outcome=ActionOutcome.UNEXECUTED, reason=reason)


def validate_poll_interval(poll_interval_secs: float) -> None:
    if poll_interval_secs < MIN_POLL_INTERVAL_SECS:
        raise InvalidOrderedBatchError(f"Poll at least {MIN_POLL_INTERVAL_SECS} seconds apart")


def validate_timeouts(action_timeout_secs: float, batch_timeout_secs: float) -> None:
    if min(action_timeout_secs, batch_timeout_secs) <= 0:
        raise InvalidOrderedBatchError(
            "Give the action and batch timeouts a positive number of seconds"
        )


def validate_client(client: "OrderBookClient") -> None:
    if client.uses_ws_control:
        raise InvalidOrderedBatchError(
            "Run an ordered batch with a client created without use_ws_control"
        )


def stops_batch(result: ActionResult, allow_failure: bool) -> bool:
    if result.outcome == ActionOutcome.COMPLETED:
        return False

    return not (allow_failure and result.leaves_nothing_uncertain())
