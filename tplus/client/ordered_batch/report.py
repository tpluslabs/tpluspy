from decimal import Decimal
from enum import Enum
from typing import Annotated

from pydantic import BaseModel, PlainSerializer

InventoryAmount = Annotated[int, PlainSerializer(str, when_used="json")]
"""An amount in inventory units (1e18), written as a base-10 string in JSON."""


class ActionOutcome(str, Enum):
    """What happened to one step of an ordered batch."""

    COMPLETED = "completed"
    """The server confirmed the step's effect."""

    QUEUED = "queued"
    """The server accepted the step, and its effect lands later."""

    PARTIAL_FILL = "partial_fill"
    """A created order ended with only part of it filled."""

    INCOMPLETE = "incomplete"
    """A created order, or the orders a cancel-all dispatched, had not ended by the step deadline."""

    NO_EFFECT = "no_effect"
    """There was nothing to act on."""

    FAILED = "failed"
    """The step took no effect."""

    UNCERTAIN = "uncertain"
    """No clear answer arrived. The step may have taken effect."""

    UNEXECUTED = "unexecuted"
    """Not sent: an earlier step stopped the batch, or the batch deadline passed."""


NOTHING_UNCERTAIN_OUTCOMES = frozenset(
    {
        ActionOutcome.FAILED,
        ActionOutcome.NO_EFFECT,
        ActionOutcome.QUEUED,
        ActionOutcome.PARTIAL_FILL,
    }
)
"""Outcomes of a step that did not fully take effect but left nothing to reconcile."""


class ActionResult(BaseModel):
    """The outcome of one step, with what is needed to reconcile it by hand."""

    outcome: ActionOutcome
    reason: str | None = None
    order_id: str | None = None
    """The order a create, amend, replace or cancel acted on."""

    revision: int | None = None
    """The authorization revision an amend or replace moves the order to when it applies."""

    filled_quantity: Decimal | None = None
    """Everything a partly filled order filled, in the book's quantity units."""

    nonce: int | None = None
    """The signed nonce a transfer or position clear was sent with."""

    amount: InventoryAmount | None = None
    """The amount a transfer was sent with, in inventory units (1e18)."""

    matures_at_ns: int | None = None
    """The earliest time a queued transfer's remainder can fill."""

    dispatched: int | None = None
    """For a cancel of several orders, how many the OMS dispatched to the book."""

    remainder_cancel: ActionOutcome | None = None
    """The outcome of canceling the remainder of an order unfilled at the step deadline."""

    def leaves_nothing_uncertain(self) -> bool:
        """Whether the step did not fully take effect and left nothing to reconcile."""
        return self.outcome in NOTHING_UNCERTAIN_OUTCOMES


class OrderedBatchReport(BaseModel):
    """One :class:`ActionResult` per action of the batch, in the order given."""

    results: list[ActionResult]
