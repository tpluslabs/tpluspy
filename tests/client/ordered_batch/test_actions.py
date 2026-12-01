import json

import pytest
from pydantic import ValidationError

from tplus.client.ordered_batch import FULL_BALANCE, FUNDING_ACCOUNT, TradingActionList, Transfer
from tplus.model.asset_identifier import USD


@pytest.mark.parametrize(
    ("step_fields", "params_fields"),
    [
        pytest.param({"targte": {"account": 2, "is_spot": False}}, {}, id="step-key"),
        pytest.param({}, {"targte": {"account": 2, "is_spot": False}}, id="params-key"),
        pytest.param({}, {"target": {"acount": 2, "is_spot": False}}, id="target-key"),
        pytest.param(
            {}, {"time_in_force": {"GTC": {"post_only": True, "typo": 1}}}, id="time-in-force-key"
        ),
        pytest.param(
            {},
            {"trigger": {"condition": {"PriceAbove": {"price": "1", "typo": 2}}}},
            id="trigger-key",
        ),
    ],
)
def test_trading_action_list_rejects_an_unknown_key(
    limit_order_params_json, step_fields, params_fields
):
    step = {
        "kind": "create_limit_order",
        "params": {**limit_order_params_json, **params_fields},
        **step_fields,
    }

    with pytest.raises(ValidationError, match="(?i)extra"):
        TradingActionList.validate_json(json.dumps([step]))


@pytest.mark.parametrize(
    "trigger_price", [pytest.param(2, id="int"), pytest.param(2.0, id="float")]
)
def test_trading_action_list_refuses_a_number_trigger_price(limit_order_params_json, trigger_price):
    trigger = {"condition": {"PriceAbove": {"price": trigger_price}}}
    step = {
        "kind": "create_limit_order",
        "params": {**limit_order_params_json, "trigger": trigger},
    }

    with pytest.raises(ValidationError, match="as a string in JSON"):
        TradingActionList.validate_json(json.dumps([step]))


@pytest.mark.parametrize("account", [pytest.param(True, id="bool"), pytest.param(2.0, id="float")])
def test_trading_action_list_refuses_a_non_integer_target_account(limit_order_params_json, account):
    step = {
        "kind": "create_limit_order",
        "params": {**limit_order_params_json, "target": {"account": account}},
    }

    with pytest.raises(ValidationError, match="expected an integer"):
        TradingActionList.validate_json(json.dumps([step]))


@pytest.mark.parametrize(
    ("source_index", "target_index"),
    [
        pytest.param(1, FUNDING_ACCOUNT, id="into-funding"),
        pytest.param(FUNDING_ACCOUNT, 1, id="out-of-funding"),
    ],
)
def test_transfer_rejects_an_index_asset_with_funding(source_index, target_index):
    with pytest.raises(ValidationError, match="needs the token address"):
        Transfer(
            source_index=source_index, target_index=target_index, asset=USD, amount=FULL_BALANCE
        )
