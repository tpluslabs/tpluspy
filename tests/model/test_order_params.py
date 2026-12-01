import json
import re
from decimal import Decimal

import pytest
from pydantic import ValidationError

from tplus.model.order import Side
from tplus.model.order_params import LimitOrderParams, MarketOrderParams, ReplaceOrderParams
from tplus.model.order_trigger import TriggerAbove, TriggerBelow


@pytest.mark.parametrize(
    "price",
    [pytest.param(10_025, id="int"), pytest.param(100.25, id="float")],
)
def test_limit_order_params_refuses_a_json_number_price(limit_order_params_json, price):
    with pytest.raises(ValidationError, match="as a string in JSON"):
        LimitOrderParams.model_validate_json(
            json.dumps({**limit_order_params_json, "price": price})
        )


@pytest.mark.parametrize(
    ("new_trigger", "direction"),
    [
        pytest.param({"PriceAbove": {"price": "95000"}}, TriggerAbove, id="wire"),
        pytest.param({"PriceBelow": "95000"}, TriggerBelow, id="bare-price"),
        pytest.param({"ABOVE": "95000"}, TriggerAbove, id="alias-any-case"),
        pytest.param({"price_below": {"price": "95000"}}, TriggerBelow, id="snake-case"),
        pytest.param({"trigger_above_price": "95000"}, TriggerAbove, id="read-back-name"),
        pytest.param({"direction": "below", "price": "95000"}, TriggerBelow, id="direction-field"),
    ],
)
def test_replace_order_params_reads_every_trigger_spelling(
    replace_order_params_json, new_trigger, direction
):
    params = ReplaceOrderParams.model_validate_json(
        json.dumps({**replace_order_params_json, "new_trigger": new_trigger})
    )

    assert isinstance(params.new_trigger, direction)
    assert params.new_trigger.price == Decimal("95000")


@pytest.mark.parametrize(
    ("new_trigger", "reason"),
    [
        pytest.param(
            {"PriceAbove": "1", "PriceBelow": "1"}, "Write a trigger as", id="both-directions"
        ),
        pytest.param({"price": "1"}, "Write a trigger as", id="no-direction"),
        pytest.param({"sideways": "1"}, "Write a trigger as", id="unknown-direction"),
        pytest.param(
            {"direction": "above", "price": "1", "note": "x"}, "Write a trigger as", id="extra-key"
        ),
        pytest.param({"PriceAbove": {"price": "1", "typo": 2}}, "Extra inputs", id="inner-key"),
        pytest.param("above", "Input should be an object", id="not-a-mapping"),
        pytest.param({"PriceAbove": 95000}, "as a string in JSON", id="int"),
        pytest.param({"PriceAbove": 95000.5}, "as a string in JSON", id="float"),
        pytest.param({"PriceAbove": True}, "as a string in JSON", id="bool"),
        pytest.param({"PriceAbove": "0"}, "greater than 0", id="not-positive"),
    ],
)
def test_replace_order_params_refuses_an_unclear_trigger(
    replace_order_params_json, new_trigger, reason
):
    with pytest.raises(ValidationError, match=f"(?s)new_trigger.*{re.escape(reason)}"):
        ReplaceOrderParams.model_validate_json(
            json.dumps({**replace_order_params_json, "new_trigger": new_trigger})
        )


@pytest.mark.parametrize(
    ("size_fields", "error_match"),
    [
        pytest.param((), "exactly one of base_quantity or quote_quantity", id="neither"),
        pytest.param(
            ("base_quantity", "quote_quantity"),
            "exactly one of base_quantity or quote_quantity",
            id="both",
        ),
        pytest.param(
            ("quote_quantity", "max_sellable_amount"),
            "max_sellable_amount requires base_quantity",
            id="amount-cap-on-quote-size",
        ),
    ],
)
def test_market_order_params_refuses_an_invalid_size(
    market_asset, order_quantity, size_fields, error_match
):
    sizes = dict.fromkeys(size_fields, order_quantity)

    with pytest.raises(ValidationError, match=error_match):
        MarketOrderParams(asset_id=market_asset, side=Side.BUY, **sizes)
