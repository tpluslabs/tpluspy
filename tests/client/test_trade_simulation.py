from decimal import Decimal

import pytest

from tplus.client.orderbook import OrderBookClient
from tplus.model.trade_simulation import parse_trade_simulation_result

SIMULATION_RESPONSE = {
    "account_equity": "250000.0",
    "available_margin": "195000.0",
    "mm_surplus": "225000.0",
    "account_leverage": "2.0",
    "utilized_margin": "55000.0",
    "margin_required": "5000.0",
    "margin_impact": "-5000.0",
    "above_im_requirement": True,
    "trade_accepted": True,
    "positions": [],
}


def test_result_parses_without_a_rejection_reason():
    result = parse_trade_simulation_result(SIMULATION_RESPONSE)

    assert result.trade_accepted is True
    assert result.rejection_reason is None
    assert result.margin_required == Decimal("5000.0")


def test_result_exposes_the_rejection_reason():
    result = parse_trade_simulation_result(
        SIMULATION_RESPONSE
        | {"trade_accepted": False, "rejection_reason": "SPOT_OI_LONG_CAP_REACHED"}
    )

    assert result.trade_accepted is False
    assert result.rejection_reason == "SPOT_OI_LONG_CAP_REACHED"
    assert result.margin_required == Decimal("5000.0")


def _client_answering_simulations(mocker, eth_user):
    client = OrderBookClient("http://example.com", default_user=eth_user)
    request = mocker.patch.object(
        client, "_request", new=mocker.AsyncMock(return_value=SIMULATION_RESPONSE)
    )
    return client, request


@pytest.mark.anyio
async def test_init_trade_simulation_sends_the_order_flags(mocker, eth_user, expected_user_id):
    client, request = _client_answering_simulations(mocker, eth_user)

    await client.init_trade_simulation(1, "1", True, "0.04", "100", post_only=True)
    await client.init_trade_simulation(1, "1", True, "0.04", "100", immediate_or_cancel=True)

    post_only, immediate_or_cancel = (call.kwargs["json_data"] for call in request.call_args_list)
    assert request.call_args.args == ("POST", f"/account/simulate/{expected_user_id}")
    assert post_only["trade"]["post_only"] is True
    assert post_only["trade"]["immediate_or_cancel"] is False
    assert immediate_or_cancel["trade"]["post_only"] is False
    assert immediate_or_cancel["trade"]["immediate_or_cancel"] is True


@pytest.mark.anyio
async def test_init_trade_simulation_sends_both_flags_false_by_default(mocker, eth_user):
    client, request = _client_answering_simulations(mocker, eth_user)

    await client.init_trade_simulation(1, "1", True, "1", "100")

    assert request.call_args.kwargs["json_data"]["trade"] == {
        "asset": "1",
        "is_buy": True,
        "size": "1",
        "limit_price": "100",
        "trade_type": "margin",
        "post_only": False,
        "immediate_or_cancel": False,
    }


@pytest.mark.anyio
async def test_init_trade_simulation_takes_the_user_after_the_trade_type(mocker, eth_user, user):
    client, request = _client_answering_simulations(mocker, eth_user)

    await client.init_trade_simulation(1, "1", True, "1", "100", None, "margin", user.public_key)

    assert request.call_args.args == ("POST", f"/account/simulate/{user.public_key}")
    assert request.call_args.kwargs["json_data"]["trade"]["post_only"] is False
    with pytest.raises(TypeError):
        await client.init_trade_simulation(1, "1", True, "1", "100", None, "margin", None, True)
