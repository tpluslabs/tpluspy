import pytest

from tests.client.ordered_batch.constants import (
    PRICE_DECIMALS,
    QUANTITY_DECIMALS,
)
from tplus.client.ordered_batch import (
    ClearPosition,
    CreateLimitOrder,
)
from tplus.model.asset_identifier import AssetIdentifier
from tplus.model.market import Market
from tplus.model.order import (
    OrderResponse,
    Side,
    TradeTarget,
    ViewOrderStatus,
)
from tplus.model.order_params import (
    LimitOrderParams,
)
from tplus.model.order_trigger import TriggerAbove
from tplus.utils.decimals import to_book_units

RESTING_ORDER_ID = "order-9"
OTHER_MARKET_ASSET_INDEX = 201


@pytest.fixture(scope="session")
def resting_order_id() -> str:
    return RESTING_ORDER_ID


@pytest.fixture(scope="session")
def other_market_asset() -> AssetIdentifier:
    return AssetIdentifier(OTHER_MARKET_ASSET_INDEX)


@pytest.fixture(scope="session")
def build_order(order_id, market_asset, order_price, order_quantity):
    def build(**overrides) -> OrderResponse:
        fields = {
            "order_id": order_id,
            "base_asset": market_asset,
            "side": Side.SELL,
            "limit_price": to_book_units(order_price, PRICE_DECIMALS, "price"),
            "quantity": to_book_units(order_quantity, QUANTITY_DECIMALS, "quantity"),
            "amount": None,
            "max_sellable_amount": None,
            "max_sellable_quantity": None,
            "finalized_filled_quantity": 0,
            "confirmed_filled_quantity": 0,
            "finalized_filled_amount": 0,
            "confirmed_filled_amount": 0,
            "finalized_trading_fees_amount": 0,
            "confirmed_trading_fees_amount": 0,
            "good_until_timestamp_ns": None,
            "timestamp_ns": 10,
            "status": ViewOrderStatus.OPEN,
            "trigger_above_price": None,
            "trigger_below_price": None,
            "last_update_timestamp_ns": 10,
        }
        return OrderResponse.model_validate({**fields, **overrides})

    return build


@pytest.fixture(scope="session")
def margin_target(trading_account):
    return TradeTarget(account=trading_account, is_spot=False)


@pytest.fixture(scope="session")
def sell_params(market_asset, order_id, margin_target, order_price, order_quantity):
    return LimitOrderParams(
        asset_id=market_asset,
        side=Side.SELL,
        quantity=order_quantity,
        price=order_price,
        order_id=order_id,
        target=margin_target,
    )


@pytest.fixture(scope="session")
def create_sell(sell_params):
    return CreateLimitOrder(params=sell_params)


@pytest.fixture(scope="session")
def price_trigger(trigger_price):
    return TriggerAbove(price=trigger_price)


@pytest.fixture(scope="session")
def clear_position(trading_account, market_asset_index):
    return ClearPosition(account=trading_account, asset_index=market_asset_index, nonce=1)


@pytest.fixture
def get_market(client, mocker, market_asset):
    market = Market(
        asset_id=market_asset,
        book_price_decimals=PRICE_DECIMALS,
        book_quantity_decimals=QUANTITY_DECIMALS,
    )
    return mocker.patch.object(client, "get_market", new=mocker.AsyncMock(return_value=market))


@pytest.fixture
def request_clear_position(client, mocker):
    return mocker.patch.object(
        client, "request_clear_position", new=mocker.AsyncMock(return_value={"success": True})
    )
