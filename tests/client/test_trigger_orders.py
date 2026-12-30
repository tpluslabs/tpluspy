from decimal import Decimal
from typing import Any

import pytest

from tplus.client.orderbook import OrderBookClient
from tplus.model.asset_identifier import AssetIdentifier
from tplus.model.market import Market
from tplus.model.order_trigger import OrderTrigger, TriggerAbove, TriggerBelow
from tplus.utils.limit_order import create_limit_order_ob_request_payload
from tplus.utils.replace_order import create_replace_order_ob_request_payload
from tplus.utils.user import User

FROZEN_TIME_NS = 1_760_000_000_000_000_000


class _CapturingClient(OrderBookClient):
    def __init__(self, user: User, base_url: str = "http://example.com"):
        super().__init__(default_user=user, base_url=base_url)
        self.captured: dict[str, Any] | None = None

    def _require_captured(self) -> dict[str, Any]:
        assert self.captured is not None
        return self.captured

    async def get_market(self, asset_id: AssetIdentifier) -> Market:  # type: ignore[override]
        return Market(asset_id=asset_id, book_price_decimals=2, book_quantity_decimals=3)

    async def _request(self, method, endpoint, json_data=None, params=None, **kwargs):  # type: ignore[override]
        self.captured = json_data
        return {"order_id": "stub", "status": "Received"}


@pytest.fixture
def frozen_time_ns(mocker) -> int:
    mocker.patch("time.time_ns", return_value=FROZEN_TIME_NS)
    return FROZEN_TIME_NS


def _trigger_above(price: Decimal = Decimal("95000")) -> OrderTrigger:
    return OrderTrigger(parent_order_id=None, trigger=TriggerAbove(price=price))


def _trigger_below(
    price: Decimal = Decimal("90.00"), parent_id: str | None = "parent-123"
) -> OrderTrigger:
    return OrderTrigger(parent_order_id=parent_id, trigger=TriggerBelow(price=price))


@pytest.mark.anyio
async def test_create_limit_order_threads_trigger(market_asset):
    client = _CapturingClient(user=User())

    await client.create_limit_order(
        quantity=Decimal("0.010"),
        price=Decimal("100.00"),
        side="Buy",
        asset_id=market_asset,
        order_id="caller-limit-id",
        trigger=_trigger_above(),
    )

    order = client._require_captured()["order"]
    assert order["order_id"] == "caller-limit-id"
    assert "client_order_id" not in order
    assert order["trigger"] == {
        "parent_order_id": None,
        "condition": {"PriceAbove": {"price": 9_500_000}},
    }


@pytest.mark.anyio
async def test_create_limit_order_threads_reduce_only(market_asset):
    client = _CapturingClient(user=User())

    await client.create_limit_order(
        quantity=Decimal("0.010"),
        price=Decimal("100.00"),
        side="Sell",
        asset_id=market_asset,
        reduce_only=True,
    )

    assert client._require_captured()["order"]["reduce_only"] is True


@pytest.mark.anyio
async def test_create_limit_order_without_trigger_serialises_null(market_asset):
    client = _CapturingClient(user=User())

    await client.create_limit_order(
        quantity=Decimal("0.010"),
        price=Decimal("100.00"),
        side="Buy",
        asset_id=market_asset,
    )

    order = client._require_captured()["order"]
    assert order["trigger"] is None
    assert order["details"]["Limit"]["limit_price"] == 100_00
    assert order["details"]["Limit"]["quantity"] == 10


@pytest.mark.anyio
async def test_create_market_order_threads_trigger(market_asset):
    client = _CapturingClient(user=User())

    await client.create_market_order(
        side="Sell",
        base_quantity=Decimal("0.005"),
        asset_id=market_asset,
        order_id="caller-market-id",
        trigger=_trigger_below(),
    )

    order = client._require_captured()["order"]
    assert order["order_id"] == "caller-market-id"
    assert "client_order_id" not in order
    assert order["trigger"] == {
        "parent_order_id": "parent-123",
        "condition": {"PriceBelow": {"price": 90_00}},
    }


@pytest.mark.anyio
async def test_create_market_order_without_trigger_serialises_null(market_asset):
    client = _CapturingClient(user=User())

    await client.create_market_order(
        side="Sell",
        base_quantity=Decimal("0.005"),
        asset_id=market_asset,
    )

    order = client._require_captured()["order"]
    assert order["trigger"] is None
    assert order["details"]["Market"]["quantity"]["BaseAsset"]["quantity"] == 5


@pytest.mark.anyio
async def test_create_orders_reject_oversized_order_ids(market_asset):
    client = _CapturingClient(user=User())

    with pytest.raises(ValueError, match="maximum length of 24 bytes"):
        await client.create_limit_order(
            quantity=Decimal("0.010"),
            price=Decimal("100.00"),
            side="Buy",
            asset_id=market_asset,
            order_id="a" * 25,
        )

    with pytest.raises(ValueError, match="maximum length of 24 bytes"):
        await client.create_market_order(
            side="Sell",
            base_quantity=Decimal("0.005"),
            asset_id=market_asset,
            order_id="é" * 13,
        )


@pytest.mark.anyio
async def test_create_market_order_threads_max_sellable_amount(market_asset):
    client = _CapturingClient(user=User())

    await client.create_market_order(
        side="Buy",
        base_quantity=Decimal("0.005"),
        asset_id=market_asset,
        max_sellable_amount=Decimal("10000.00"),
    )

    base_asset = client._require_captured()["order"]["details"]["Market"]["quantity"]["BaseAsset"]
    assert base_asset == {"quantity": 5, "max_sellable_amount": 1_000_000}


@pytest.mark.anyio
async def test_create_market_order_threads_max_sellable_quantity(market_asset):
    client = _CapturingClient(user=User())

    await client.create_market_order(
        side="Sell",
        quote_quantity=Decimal("100.00"),
        asset_id=market_asset,
        max_sellable_quantity=Decimal("0.050"),
    )

    quote_asset = client._require_captured()["order"]["details"]["Market"]["quantity"]["QuoteAsset"]
    assert quote_asset == {"quantity": 10_000, "max_sellable_quantity": 50}


@pytest.mark.anyio
async def test_create_market_order_rejects_mismatched_max_sellable(market_asset):
    client = _CapturingClient(user=User())

    with pytest.raises(ValueError, match="max_sellable_quantity requires quote_quantity"):
        await client.create_market_order(
            side="Buy",
            base_quantity=Decimal("0.005"),
            asset_id=market_asset,
            max_sellable_quantity=Decimal("0.050"),
        )

    with pytest.raises(ValueError, match="max_sellable_amount requires base_quantity"):
        await client.create_market_order(
            side="Sell",
            quote_quantity=Decimal("100.00"),
            asset_id=market_asset,
            max_sellable_amount=Decimal("10.00"),
        )


@pytest.mark.anyio
async def test_prepare_limit_order_request_threads_trigger(market_asset):
    client = _CapturingClient(user=User())

    _, signed = await client.prepare_limit_order_request(
        market_asset,
        Decimal("100.00"),
        Decimal("0.010"),
        "Buy",
        None,
        None,
        None,
        _trigger_above(price=Decimal("123.45")),
    )

    assert signed.model_dump()["order"]["trigger"] == {
        "parent_order_id": None,
        "condition": {"PriceAbove": {"price": 123_45}},
    }


@pytest.mark.anyio
async def test_prepare_limit_order_request_threads_reduce_only(market_asset):
    client = _CapturingClient(user=User())

    _, signed = await client.prepare_limit_order_request(
        market_asset,
        Decimal("100.00"),
        Decimal("0.010"),
        "Sell",
        None,
        None,
        reduce_only=True,
    )

    assert signed.order.reduce_only is True


@pytest.mark.anyio
async def test_prepare_limit_order_request_uses_caller_order_id(market_asset):
    client = _CapturingClient(user=User())

    order_id, signed = await client.prepare_limit_order_request(
        market_asset,
        Decimal("100.00"),
        Decimal("0.010"),
        "Buy",
        None,
        None,
        order_id="caller-limit-id",
    )

    assert order_id == "caller-limit-id"
    assert signed.order.order_id == "caller-limit-id"
    assert not hasattr(signed.order, "client_order_id")
    assert "client_order_id" not in signed.order.signable_part()


def test_create_limit_order_ob_request_payload_refuses_whole_unit_trigger(market_asset):
    with pytest.raises(ValueError, match="trigger_price 95000 is not in book units"):
        create_limit_order_ob_request_payload(
            quantity=1_500,
            price=10_540_025,
            side="Buy",
            signer=User(),
            book_quantity_decimals=4,
            book_price_decimals=2,
            asset_identifier=market_asset,
            order_id="whole-unit-trigger",
            trigger=_trigger_above(),
        )


@pytest.mark.anyio
async def test_prepare_limit_order_request_signs_like_book_units(market_asset, frozen_time_ns):
    user = User()
    client = _CapturingClient(user=user)

    _, limit = await client.prepare_limit_order_request(
        market_asset,
        Decimal("95000"),
        Decimal("0.010"),
        "Buy",
        target=None,
        time_in_force=None,
        order_id="same-order",
        trigger=_trigger_above(price=Decimal("96000")),
    )
    book_limit = create_limit_order_ob_request_payload(
        quantity=10,
        price=9_500_000,
        side="Buy",
        signer=user,
        book_quantity_decimals=3,
        book_price_decimals=2,
        asset_identifier=market_asset,
        order_id="same-order",
        trigger=OrderTrigger(parent_order_id=None, trigger=TriggerAbove(price=9_600_000)),
    )

    assert limit.order.signable_part() == book_limit.order.signable_part()
    assert limit.signature == book_limit.signature


@pytest.mark.anyio
async def test_prepare_replace_order_request_signs_like_book_units(market_asset, frozen_time_ns):
    user = User()
    client = _CapturingClient(user=user)

    replace = await client.prepare_replace_order_request(
        "same-order",
        market_asset,
        Decimal("0.010"),
        Decimal("95000"),
        new_trigger=TriggerBelow(price=Decimal("94000")),
    )
    book_replace = create_replace_order_ob_request_payload(
        original_order_id="same-order",
        asset_identifier=market_asset,
        signer=user,
        new_price=9_500_000,
        new_quantity=10,
        book_price_decimals=2,
        book_quantity_decimals=3,
        new_trigger=TriggerBelow(price=9_400_000),
    )

    assert replace.request.model_dump_json() == book_replace.request.model_dump_json()
    assert replace.signature == book_replace.signature
