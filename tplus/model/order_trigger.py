from decimal import Decimal
from typing import Annotated, Any

from pydantic import BaseModel, SerializeAsAny, Strict, model_serializer, model_validator
from typing_extensions import Self

from tplus.exceptions import OrderScaleError
from tplus.model.market import Market
from tplus.model.order_id import UserOrderId
from tplus.utils.decimals import to_book_units


class PriceTrigger(BaseModel):
    """A trigger price, a ``Decimal`` in whole units for client methods or ``int`` book units."""

    price: Annotated[Decimal, Strict()] | Annotated[int, Strict()]

    def to_book_units(self, market: Market, raw_method: str = "send_order") -> Self:
        price = to_book_units(self.price, market.book_price_decimals, "trigger_price", raw_method)
        return self.model_copy(update={"price": price})

    def get_book_price(self) -> int:
        if not isinstance(self.price, int):
            raise OrderScaleError(
                "trigger_price",
                self.price,
                f"trigger_price {self.price} is not in book units; "
                "pass the trigger to a client order method to scale it",
            )

        return self.price


class TriggerAbove(PriceTrigger):
    @model_validator(mode="before")
    @classmethod
    def _from_wire(cls, data: Any) -> Any:
        # The form `serialize_model` writes, as an order read back from the OMS carries it.
        if isinstance(data, dict) and set(data) == {"PriceAbove"}:
            return data["PriceAbove"]
        return data

    @model_serializer
    def serialize_model(self) -> dict[str, dict[str, Any]]:
        data = {
            "price": self.get_book_price(),
        }
        return {"PriceAbove": data}


class TriggerBelow(PriceTrigger):
    @model_validator(mode="before")
    @classmethod
    def _from_wire(cls, data: Any) -> Any:
        # The form `serialize_model` writes, as an order read back from the OMS carries it.
        if isinstance(data, dict) and set(data) == {"PriceBelow"}:
            return data["PriceBelow"]
        return data

    @model_serializer
    def serialize_model(self) -> dict[str, dict[str, Any]]:
        data = {
            "price": self.get_book_price(),
        }
        return {"PriceBelow": data}


# Keep `SerializeAsAny`, each trigger must use its own serializer or a below-trigger signs as above.
TriggerCondition = SerializeAsAny[TriggerAbove | TriggerBelow]


class OrderTrigger(BaseModel):
    parent_order_id: UserOrderId | None
    trigger: TriggerCondition

    @model_validator(mode="before")
    @classmethod
    def _from_wire(cls, data: Any) -> Any:
        # On the wire the condition is under `condition` (see `serialize_model`).
        if isinstance(data, dict) and "condition" in data and "trigger" not in data:
            data = {**data, "trigger": data["condition"]}
            del data["condition"]
        return data

    def to_book_units(self, market: Market, raw_method: str = "send_order") -> Self:
        return self.model_copy(update={"trigger": self.trigger.to_book_units(market, raw_method)})

    @model_serializer
    def serialize_model(self) -> dict[str, dict[str, Any] | str | None]:
        return {
            "parent_order_id": self.parent_order_id,
            "condition": self.trigger.serialize_model(),
        }
