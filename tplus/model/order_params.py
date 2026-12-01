"""The terms of one order, as the order client methods take them and an ordered batch step holds them."""

import operator
from decimal import Decimal
from functools import reduce
from typing import Annotated, Any

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Discriminator,
    SerializeAsAny,
    Tag,
    TypeAdapter,
    model_validator,
)

from tplus.model.asset_identifier import AssetIdentifier
from tplus.model.limit_order import GTC, GTD, IOC
from tplus.model.order import Side, TradeTarget
from tplus.model.order_id import UserOrderId
from tplus.model.order_trigger import (
    OrderTrigger,
    TriggerAbove,
    TriggerBelow,
    TriggerCondition,
)
from tplus.model.types import NonNegativeInt, WholeUnits

PRICE_ABOVE = "PriceAbove"
PRICE_BELOW = "PriceBelow"

TRIGGER_DIRECTION_KEYS = {
    "priceabove": PRICE_ABOVE,
    "above": PRICE_ABOVE,
    "price_above": PRICE_ABOVE,
    "trigger_above_price": PRICE_ABOVE,
    "pricebelow": PRICE_BELOW,
    "below": PRICE_BELOW,
    "price_below": PRICE_BELOW,
    "trigger_below_price": PRICE_BELOW,
}
"""Each accepted spelling of a trigger direction, lowercased, and the wire key it stands for."""

TRIGGER_FORMS = (
    'Write a trigger as {"PriceAbove": {"price": "P"}}, {"above": "P"} or '
    '{"direction": "below", "price": "P"}, P in whole units like the order price'
)


def reject_unknown_keys(*models: type[BaseModel]) -> BeforeValidator:
    """A validator loading a mapping as one of ``models`` with unknown keys refused, passing anything else on."""
    forbid_extra = {"model_config": ConfigDict(extra="forbid")}
    strict_models = [type(model.__name__, (model,), forbid_extra) for model in models]
    strict_adapter: TypeAdapter[Any] = TypeAdapter(reduce(operator.or_, strict_models))
    return BeforeValidator(
        lambda value: strict_adapter.validate_python(value) if isinstance(value, dict) else value
    )


class TriggerAboveParams(TriggerAbove):
    """A :class:`TriggerAbove` whose price is in whole units like an order price."""

    model_config = ConfigDict(extra="forbid")

    price: WholeUnits


class TriggerBelowParams(TriggerBelow):
    """A :class:`TriggerBelow` whose price is in whole units like an order price."""

    model_config = ConfigDict(extra="forbid")

    price: WholeUnits


def normalize_trigger(value: dict[Any, Any]) -> dict[Any, Any]:
    """A trigger in any accepted spelling, rewritten to the wire shape ``{"PriceAbove": {"price": P}}``."""
    if value.keys() == {"direction", "price"}:
        value = {f"{value['direction']}": value["price"]}

    if len(value) != 1:
        return value

    ((key, body),) = value.items()
    direction = TRIGGER_DIRECTION_KEYS.get(f"{key}".lower())
    if direction is None:
        return value

    return {direction: body if isinstance(body, dict) else {"price": body}}


def read_trigger_direction(value: Any) -> str | None:
    """The wire key of the one direction a trigger names, or ``None`` when it names no single one."""
    keys = list(value) if isinstance(value, dict) else []
    return keys[0] if len(keys) == 1 and keys[0] in (PRICE_ABOVE, PRICE_BELOW) else None


TriggerConditionInput = Annotated[
    Annotated[TriggerAboveParams, Tag(PRICE_ABOVE)]
    | Annotated[TriggerBelowParams, Tag(PRICE_BELOW)],
    Discriminator(
        read_trigger_direction,
        custom_error_type="trigger_direction",
        custom_error_message=TRIGGER_FORMS,
    ),
]

TRIGGER_CONDITION_ADAPTER: TypeAdapter[TriggerAboveParams | TriggerBelowParams] = TypeAdapter(
    TriggerConditionInput
)


def parse_trigger_condition_param(value: Any) -> Any:
    """Load a trigger mapping in any accepted spelling, passing a built trigger on."""
    if not isinstance(value, dict):
        return value

    return TRIGGER_CONDITION_ADAPTER.validate_python(normalize_trigger(value))


TriggerConditionParam = Annotated[TriggerCondition, BeforeValidator(parse_trigger_condition_param)]


class OrderTriggerParams(OrderTrigger):
    """An :class:`OrderTrigger` with an optional parent and a condition naming its direction."""

    parent_order_id: UserOrderId | None = None
    trigger: TriggerConditionParam


class TradeTargetParams(TradeTarget):
    """A :class:`TradeTarget` taking its account as a non-negative integer."""

    account: NonNegativeInt = 1


TargetParam = Annotated[TradeTarget, reject_unknown_keys(TradeTargetParams)]
TriggerParam = Annotated[OrderTrigger, reject_unknown_keys(OrderTriggerParams)]
TimeInForceParam = Annotated[SerializeAsAny[GTC | GTD | IOC], reject_unknown_keys(GTC, GTD, IOC)]


class OrderParams(BaseModel):
    """The terms of one order, refusing unknown keys."""

    model_config = ConfigDict(extra="forbid")


class LimitOrderParams(OrderParams):
    """The order terms of :meth:`~tplus.client.orderbook.OrderBookClient.create_limit_order`."""

    quantity: WholeUnits
    price: WholeUnits
    side: Side
    time_in_force: TimeInForceParam | None = None
    asset_id: AssetIdentifier
    order_id: UserOrderId | None = None
    target: TargetParam | None = None
    max_trading_fees_rate: int | None = None
    trigger: TriggerParam | None = None
    reduce_only: bool = False


class MarketOrderParams(OrderParams):
    """The order terms of :meth:`~tplus.client.orderbook.OrderBookClient.create_market_order`."""

    side: Side
    base_quantity: WholeUnits | None = None
    quote_quantity: WholeUnits | None = None
    fill_or_kill: bool = False
    asset_id: AssetIdentifier
    order_id: UserOrderId | None = None
    target: TargetParam | None = None
    max_trading_fees_rate: int | None = None
    trigger: TriggerParam | None = None
    max_sellable_amount: WholeUnits | None = None
    max_sellable_quantity: WholeUnits | None = None

    @model_validator(mode="after")
    def _require_one_size(self) -> "MarketOrderParams":
        if (self.base_quantity is None) == (self.quote_quantity is None):
            raise ValueError("Give exactly one of base_quantity or quote_quantity")

        return self

    @model_validator(mode="after")
    def _pair_slippage_caps(self) -> "MarketOrderParams":
        validate_slippage_caps(
            self.base_quantity,
            self.quote_quantity,
            self.max_sellable_amount,
            self.max_sellable_quantity,
        )
        return self


class ReplaceOrderParams(OrderParams):
    """The order terms of :meth:`~tplus.client.orderbook.OrderBookClient.replace_order`."""

    original_order_id: UserOrderId
    asset_id: AssetIdentifier
    new_quantity: WholeUnits
    new_price: WholeUnits
    new_trigger: TriggerConditionParam | None = None


class AmendOrderParams(OrderParams):
    """The order terms of :meth:`~tplus.client.orderbook.OrderBookClient.amend_order`."""

    order_id: UserOrderId
    asset_id: AssetIdentifier
    new_quantity: WholeUnits
    expected_authorization_revision: NonNegativeInt | None = None


def validate_slippage_caps(
    base_quantity: Decimal | None,
    quote_quantity: Decimal | None,
    max_sellable_amount: Decimal | None,
    max_sellable_quantity: Decimal | None,
) -> None:
    """Refuse a market order slippage cap that does not pair with the order's size."""
    if max_sellable_amount is not None and base_quantity is None:
        raise ValueError("max_sellable_amount requires base_quantity")

    if max_sellable_quantity is not None and quote_quantity is None:
        raise ValueError("max_sellable_quantity requires quote_quantity")
