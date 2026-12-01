from decimal import Decimal
from http import HTTPStatus

import httpx
from pydantic import BaseModel

from tplus.client.ordered_batch.actions import ORDER_TARGETING_ACTIONS, RequestAction
from tplus.client.ordered_batch.report import ActionOutcome, ActionResult
from tplus.exceptions import OmsError, OrderScaleError
from tplus.model.batch_order import BatchCancelResponse, CancelAllOrdersResponse
from tplus.model.order import (
    OperationStatus,
    OrderOperationResponse,
    OrderResponse,
    ViewOrderStatus,
)
from tplus.model.transfer import TransferSubAccountResponse

UNANSWERED_REASON = "no response before the action deadline"
UNEXPLAINED_REFUSAL_REASON = "refused without a reason"
DEADLINE_REASON = "the batch deadline passed before this step was sent"
OPEN_AFTER_CANCEL_REASON = "orders the cancel dispatched were still open at the step deadline"
REFUSAL_503_CODES = frozenset({"WARMING_UP", "SERVER_BUSY", "RISK_PARAMS_UNAVAILABLE"})
"""503 codes the OMS answers before acting."""


class StepIdentity(BaseModel):
    """What one step is sent with, carried into its result whatever the outcome."""

    order_id: str | None = None
    revision: int | None = None
    nonce: int | None = None
    amount: int | None = None

    @classmethod
    def before_preparation(cls, action: RequestAction) -> "StepIdentity":
        """The identity of a step known before it is prepared."""
        if isinstance(action, ORDER_TARGETING_ACTIONS):
            return cls(order_id=action.order_id)

        return cls()

    def result(self, outcome: ActionOutcome, reason: str | None = None, **fields) -> ActionResult:
        return ActionResult(
            outcome=outcome, reason=reason, **self.model_dump(exclude_none=True), **fields
        )


def fill_result(
    order: OrderResponse, identity: StepIdentity, book_quantity_decimals: int
) -> ActionResult:
    filled_quantity = total_filled_quantity(order)
    if order.status == ViewOrderStatus.COMPLETED or has_spent_its_quote(
        order, book_quantity_decimals
    ):
        return identity.result(ActionOutcome.COMPLETED)

    if filled_quantity:
        return identity.result(
            ActionOutcome.PARTIAL_FILL,
            f"order {order.order_id} was canceled after a partial fill",
            filled_quantity=filled_quantity,
        )

    return identity.result(
        ActionOutcome.FAILED, f"order {order.order_id} was canceled before it filled"
    )


def total_filled_quantity(order: OrderResponse) -> Decimal:
    """Everything the order filled, finalized or not."""
    return order.finalized_filled_quantity + order.confirmed_filled_quantity


def has_spent_its_quote(order: OrderResponse, book_quantity_decimals: int) -> bool:
    """Whether a quote-sized order's unfilled quote is short of one quantity step at its fill price."""
    filled_book_quantity = total_filled_quantity(order).scaleb(book_quantity_decimals)
    if order.quantity is not None or order.amount is None or not filled_book_quantity:
        return False

    filled_amount = order.finalized_filled_amount + order.confirmed_filled_amount
    return (order.amount - filled_amount) * filled_book_quantity < filled_amount


def operation_result(response: OrderOperationResponse, identity: StepIdentity) -> ActionResult:
    if response.status == OperationStatus.REJECTED:
        return identity.result(ActionOutcome.FAILED, response.reason or UNEXPLAINED_REFUSAL_REASON)

    return identity.result(ActionOutcome.COMPLETED)


def batch_cancel_result(response: BatchCancelResponse) -> ActionResult:
    if response.dispatched == 0:
        return ActionResult(
            outcome=ActionOutcome.NO_EFFECT, reason="none of the orders is open", dispatched=0
        )

    return ActionResult(
        outcome=ActionOutcome.QUEUED,
        reason=describe_undispatched(response.failures),
        dispatched=response.dispatched,
    )


def partial_cancel_all_result(response: CancelAllOrdersResponse) -> ActionResult:
    """A cancel of every open order that some markets did not dispatch."""
    return ActionResult(
        outcome=ActionOutcome.QUEUED, reason=describe_undispatched(response.failures)
    )


def describe_undispatched(failures: list[str] | None) -> str | None:
    return f"markets not canceled: {', '.join(failures)}" if failures else None


def transfer_result(response: TransferSubAccountResponse, identity: StepIdentity) -> ActionResult:
    if response.state == "queued":
        return identity.result(
            ActionOutcome.QUEUED,
            "the transfer was accepted and has a queued remainder",
            matures_at_ns=response.queued.matures_at_ns if response.queued else None,
        )

    return identity.result(ActionOutcome.COMPLETED)


def classify_error(err: Exception) -> ActionOutcome:
    """``failed`` for an answer the server sends before acting, else ``uncertain``."""
    return ActionOutcome.FAILED if is_refusal(err) else ActionOutcome.UNCERTAIN


def is_refusal(err: Exception) -> bool:
    """Any HTTP 4xx answer, or a 503 that turns away new work."""
    if not isinstance(err, httpx.HTTPStatusError):
        return False

    turns_away_work = isinstance(err, OmsError) and err.code in REFUSAL_503_CODES
    unavailable = err.response.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    return err.response.is_client_error or (unavailable and turns_away_work)


def preparation_failure(identity: StepIdentity, err: Exception) -> ActionResult:
    """The result of a step that failed before its request was sent."""
    return identity.result(
        ActionOutcome.FAILED,
        f"could not prepare the step, nothing was sent: {describe_error(err)}",
    )


def failure_result(identity: StepIdentity, err: Exception) -> ActionResult:
    """The step's result when preparing or sending its request raised ``err``."""
    if isinstance(err, OrderScaleError):
        return preparation_failure(identity, err)

    return identity.result(classify_error(err), describe_error(err))


def describe_error(err: Exception) -> str:
    if isinstance(err, OmsError):
        return describe_oms_error(err)

    if isinstance(err, TimeoutError):
        return UNANSWERED_REASON

    if isinstance(err, httpx.HTTPStatusError):
        response = err.response
        return f"{response.status_code} {response.reason_phrase}"

    return f"{err}" or type(err).__name__


def describe_oms_error(err: OmsError) -> str:
    reason = (err.details or {}).get("reason")
    summary = f"[{err.code}] {err.message}"
    return f"{summary}: {reason}" if isinstance(reason, str) else summary
