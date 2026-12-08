"""The trading actions an ordered batch runs, loaded by their ``kind`` and refusing unknown keys."""

from collections.abc import Iterable
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from tplus.model.asset_identifier import AssetIdentifier
from tplus.model.order_id import UserOrderId
from tplus.model.order_params import (
    AmendOrderParams,
    LimitOrderParams,
    MarketOrderParams,
    ReplaceOrderParams,
)
from tplus.model.types import NonNegativeInt, PositiveInt, WholeUnits

FULL_BALANCE: Final = "full_balance"
"""The :class:`Transfer` amount that moves the source account's whole balance of the asset."""

FUNDING_ACCOUNT: Final = 0


class BatchAction(BaseModel):
    """The fields every action of an ordered batch shares."""

    model_config = ConfigDict(extra="forbid")

    allow_failure: bool = False
    """Run the rest of the batch when this step fails without leaving anything uncertain."""


class CreateOrderAction(BatchAction):
    """The fields every order creation action shares."""

    params: LimitOrderParams | MarketOrderParams
    wait_for_fill: bool | None = None
    """Whether the step waits for the order to fill. Defaults to waiting unless it has a trigger."""


class CreateLimitOrder(CreateOrderAction):
    """Place a limit order."""

    kind: Literal["create_limit_order"] = "create_limit_order"
    params: LimitOrderParams


class CreateMarketOrder(CreateOrderAction):
    """Place a market order."""

    kind: Literal["create_market_order"] = "create_market_order"
    params: MarketOrderParams


class AmendOrder(BatchAction):
    """Lower a resting order's quantity."""

    kind: Literal["amend_order"] = "amend_order"
    params: AmendOrderParams

    @property
    def order_id(self) -> str:
        return self.params.order_id

    @property
    def asset_id(self) -> AssetIdentifier:
        return self.params.asset_id


class ReplaceOrder(BatchAction):
    """Replace a resting order's quantity, price and trigger."""

    kind: Literal["replace_order"] = "replace_order"
    params: ReplaceOrderParams

    @property
    def order_id(self) -> str:
        return self.params.original_order_id

    @property
    def asset_id(self) -> AssetIdentifier:
        return self.params.asset_id


class CancelOrder(BatchAction):
    """Cancel one order."""

    kind: Literal["cancel_order"] = "cancel_order"
    order_id: UserOrderId
    asset_id: AssetIdentifier


class CancelOrders(BatchAction):
    """Cancel several orders in one request."""

    kind: Literal["cancel_orders"] = "cancel_orders"
    order_ids: list[UserOrderId]

    @model_validator(mode="after")
    def _require_distinct_orders(self) -> "CancelOrders":
        if not self.order_ids:
            raise ValueError("List at least one order in `order_ids`")

        if len(set(self.order_ids)) < len(self.order_ids):
            raise ValueError("List each order once in `order_ids`")

        return self


class CancelAllOrders(BatchAction):
    """Cancel every open order in every market and every sub-account."""

    kind: Literal["cancel_all_orders"] = "cancel_all_orders"


class CancelAllOrdersForAsset(BatchAction):
    """Cancel every open order in one market, in every sub-account."""

    kind: Literal["cancel_all_orders_for_asset"] = "cancel_all_orders_for_asset"
    asset_id: AssetIdentifier


class ClearPosition(BatchAction):
    """Clear a sub-account's position in an asset."""

    kind: Literal["clear_position"] = "clear_position"
    account: PositiveInt
    """A trading account; funding (``0``) holds no positions."""

    asset_index: NonNegativeInt
    nonce: NonNegativeInt | None = None
    """The signed nonce, generated when the step is sent if absent."""


class Transfer(BatchAction):
    """Move a balance between two of the user's sub-accounts, account ``0`` being funding."""

    kind: Literal["transfer"] = "transfer"
    source_index: NonNegativeInt
    target_index: NonNegativeInt
    asset: AssetIdentifier
    amount: WholeUnits | Literal["full_balance"]
    """Whole units, or :data:`FULL_BALANCE` for the balance when the step runs."""

    nonce: NonNegativeInt | None = None
    """The signed nonce, generated when the step is sent if absent."""

    @model_validator(mode="after")
    def _require_two_accounts(self) -> "Transfer":
        if self.source_index == self.target_index:
            raise ValueError("A transfer needs two different accounts")

        return self

    @model_validator(mode="after")
    def _require_token_for_funding(self) -> "Transfer":
        if self.touches_funding and self.asset.indexed:
            raise ValueError(
                "A transfer into or out of funding (account 0) needs the token address as "
                "asset, not an asset index"
            )

        return self

    @property
    def touches_funding(self) -> bool:
        return FUNDING_ACCOUNT in (self.source_index, self.target_index)


TradingAction = Annotated[
    CreateLimitOrder
    | CreateMarketOrder
    | AmendOrder
    | ReplaceOrder
    | CancelOrder
    | CancelOrders
    | CancelAllOrders
    | CancelAllOrdersForAsset
    | ClearPosition
    | Transfer,
    Field(discriminator="kind"),
]
"""One step of an ordered batch."""

TradingActionList = TypeAdapter(list[TradingAction])
"""Validates a list of actions, e.g. one loaded from JSON, picking each model by its ``kind``."""


def allow_all_failures(actions: Iterable[TradingAction]) -> list[TradingAction]:
    """Copies of ``actions`` that let the batch run past a step that left nothing uncertain."""
    return set_allow_failure(actions, True)


def allow_no_failures(actions: Iterable[TradingAction]) -> list[TradingAction]:
    """Copies of ``actions`` that each end the batch when they do not complete."""
    return set_allow_failure(actions, False)


def set_allow_failure(actions: Iterable[TradingAction], allow_failure: bool) -> list[TradingAction]:
    return [action.model_copy(update={"allow_failure": allow_failure}) for action in actions]


RequestAction = AmendOrder | ReplaceOrder | CancelOrder | CancelOrders | ClearPosition | Transfer

CancelAllAction = CancelAllOrders | CancelAllOrdersForAsset

ORDER_TARGETING_ACTIONS = (AmendOrder, ReplaceOrder, CancelOrder)


def waits_for_fill(action: CreateOrderAction) -> bool:
    can_fill_on_creation = action.params.trigger is None
    return can_fill_on_creation if action.wait_for_fill is None else action.wait_for_fill
