from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock

import pytest

from tplus.client import MarketDataClient
from tplus.client.auth import AuthenticatedClient
from tplus.model.asset_identifier import AssetIdentifier
from tplus.model.klines import Interval
from tplus.model.ticker import TickerPriceState
from tplus.utils.user import User


def test_market_data_client_is_authenticated():
    # MDS is its own token authority; the client authenticates against MDS itself.
    assert isinstance(MarketDataClient(base_url="http://127.0.0.1:8011"), AuthenticatedClient)


@pytest.mark.anyio
@pytest.mark.parametrize("limit", [None, 0, 20, -1])
async def test_orderbook_snapshot_forwards_depth_limit(monkeypatch, limit):
    client = MarketDataClient(base_url="http://127.0.0.1:8011")
    get = AsyncMock(return_value={"asks": [], "bids": [], "sequence_number": 7})
    monkeypatch.setattr(client, "_get", get)
    snapshot = await client.get_orderbook_snapshot(AssetIdentifier("1"), limit=limit)
    get.assert_awaited_once_with(
        "/marketdepth/1", params=None if limit is None else {"limit": limit}, requires_auth=False
    )
    assert snapshot.sequence_number == 7


@pytest.mark.anyio
async def test_user_trades_requires_mds_auth(monkeypatch: pytest.MonkeyPatch):
    client = MarketDataClient(base_url="http://127.0.0.1:8011")
    captured: dict[str, Any] = {}

    async def fake_get(endpoint: str, **kwargs: Any) -> Any:
        captured["endpoint"] = endpoint
        captured["requires_auth"] = kwargs.get("requires_auth")
        captured["user"] = kwargs.get("user")
        return []

    monkeypatch.setattr(client, "_get", fake_get)
    user = User()
    await client.get_user_trades(user=user)

    assert captured["endpoint"] == f"/trades/user/{user.public_key}"
    assert captured["requires_auth"] is True
    assert captured["user"] is user


@pytest.mark.anyio
async def test_get_user_trades_page_sends_history_filters(monkeypatch: pytest.MonkeyPatch):
    client = MarketDataClient(base_url="http://127.0.0.1:8011")
    get = AsyncMock(return_value=[])
    monkeypatch.setattr(client, "_get", get)

    await client.get_user_trades(user=User(), start_time=100, end_time=200, side="sell", limit=5)

    assert get.call_args.kwargs["params"] == {
        "start_time": 100,
        "end_time": 200,
        "side": "sell",
        "limit": 5,
    }


@pytest.mark.anyio
async def test_get_user_orders_sends_history_filters(monkeypatch: pytest.MonkeyPatch):
    client = MarketDataClient(base_url="http://127.0.0.1:8011")
    get = AsyncMock(return_value={"orders": []})
    monkeypatch.setattr(client, "_get", get)

    await client.get_user_orders(user=User(), start_time=100, side="buy", status="cancelled")

    assert get.call_args.kwargs["params"] == {
        "start_time": 100,
        "side": "buy",
        "status": "cancelled",
    }


@pytest.mark.anyio
async def test_get_user_orders_omits_unset_filters(monkeypatch: pytest.MonkeyPatch):
    client = MarketDataClient(base_url="http://127.0.0.1:8011")
    get = AsyncMock(return_value={"orders": []})
    monkeypatch.setattr(client, "_get", get)

    await client.get_user_orders(user=User())

    assert get.call_args.kwargs["params"] is None


@pytest.mark.anyio
async def test_get_user_orders_sends_the_client_order_id(mocker):
    client = MarketDataClient(base_url="http://127.0.0.1:8011")
    get = mocker.patch.object(client, "_get", new=mocker.AsyncMock(return_value={"orders": []}))
    user = User()

    await client.get_user_orders(user=user, order_id="reused")
    await client.get_user_orders_for_asset(AssetIdentifier("2"), user=user, order_id="reused")

    assert [(call.args[0], call.kwargs["params"]) for call in get.await_args_list] == [
        (f"/orders/user/{user.public_key}", {"order_id": "reused"}),
        (f"/orders/user/{user.public_key}/2", {"order_id": "reused"}),
    ]


@pytest.mark.anyio
async def test_public_endpoint_is_anonymous(monkeypatch: pytest.MonkeyPatch):
    client = MarketDataClient(base_url="http://127.0.0.1:8011")
    captured: dict[str, Any] = {}

    async def fake_get(endpoint: str, **kwargs: Any) -> Any:
        captured["requires_auth"] = kwargs.get("requires_auth")
        return []

    monkeypatch.setattr(client, "_get", fake_get)
    await client.get_tickers()

    assert captured["requires_auth"] is False


@pytest.mark.anyio
async def test_get_user_position_basis_uses_authenticated_mds_route(
    monkeypatch: pytest.MonkeyPatch,
):
    client = MarketDataClient(base_url="http://127.0.0.1:8011")
    get = AsyncMock(
        return_value=[
            {
                "sub_account": 0,
                "asset_id": "1",
                "domain": "spot",
                "side": None,
                "quantity": "1.5",
                "cost": "150",
                "entry_price": None,
                "avg_acquisition_price": "100",
                "mark_price": "110",
                "unrealized_pnl": "15",
            }
        ]
    )
    monkeypatch.setattr(client, "_get", get)
    user = User()

    rows = await client.get_user_position_basis(user=user, sub_account=0)

    get.assert_awaited_once_with(
        f"/positions/user/{user.public_key}/basis",
        params={"sub_account": 0},
        requires_auth=True,
        user=user,
    )
    assert rows[0].quantity == Decimal("1.5")
    assert rows[0].avg_acquisition_price == Decimal("100")


@pytest.mark.anyio
async def test_get_user_position_basis_for_asset_uses_asset_route_and_default_user(
    monkeypatch: pytest.MonkeyPatch,
):
    user = User()
    client = MarketDataClient(base_url="http://127.0.0.1:8011", default_user=user)
    get = AsyncMock(return_value=[])
    monkeypatch.setattr(client, "_get", get)

    rows = await client.get_user_position_basis_for_asset(AssetIdentifier("2"))

    get.assert_awaited_once_with(
        f"/positions/user/{user.public_key}/basis/2",
        params=None,
        requires_auth=True,
        user=None,
    )
    assert rows == []


@pytest.mark.anyio
async def test_user_trade_totals_preserve_exact_amounts_and_require_mds_auth(monkeypatch):
    client = MarketDataClient(base_url="http://127.0.0.1:8011")
    user = User()
    row = {
        "asset_id": "10",
        "sub_account": 1,
        "side": "Buy",
        "bucket_start_ns": 0,
        "is_liquidation": False,
        "is_auto_deleverage": False,
        "quantity": "0.000000000000000001",
        "amount": "0.000000000000000000000000000000000001",
        "fees_paid": "0",
        "rebates_received": "0.001",
    }
    get = AsyncMock(
        return_value={"totals": [row], "has_next_page": True, "next_cursor": "second_key-2"}
    )
    monkeypatch.setattr(client, "_get", get)
    page = await client.get_user_trade_totals(
        user=user,
        asset_id=AssetIdentifier("10"),
        sub_account=1,
        side="Buy",
        start_timestamp_ns=0,
        end_timestamp_ns=3_600_000_000_000,
        cursor="first_key-1",
        limit=1,
    )
    get.assert_awaited_once_with(
        f"/trade-totals/user/{user.public_key}",
        params={
            "asset_id": "10",
            "sub_account": 1,
            "side": "Buy",
            "start_timestamp_ns": 0,
            "end_timestamp_ns": 3_600_000_000_000,
            "cursor": "first_key-1",
            "limit": 1,
        },
        requires_auth=True,
        user=user,
    )
    assert page.totals[0].amount == Decimal("1e-36")
    assert page.totals[0].rebates_received == Decimal("0.001")
    assert page.has_next_page and page.next_cursor == "second_key-2"

    get.reset_mock()
    get.return_value = {"totals": [], "has_next_page": False, "next_cursor": None}
    empty = await client.get_user_trade_totals(user=user)
    assert empty.totals == []
    assert empty.next_cursor is None and not empty.has_next_page
    get.assert_awaited_once_with(
        f"/trade-totals/user/{user.public_key}",
        params=None,
        requires_auth=True,
        user=user,
    )


@pytest.mark.anyio
async def test_open_interest_history_preserves_measurement_time_and_sides(monkeypatch):
    client = MarketDataClient(base_url="http://127.0.0.1:8011")
    get = AsyncMock(
        return_value={
            "items": [
                {"asset_id": "7", "long": "0.000000000000000001", "short": "0", "timestamp_ns": 10}
            ],
            "has_next_page": False,
            "next_end_timestamp_ns": None,
        }
    )
    monkeypatch.setattr(client, "_get", get)
    result = await client.get_open_interest_history(
        AssetIdentifier("7"), start_timestamp_ns=0, end_timestamp_ns=11, limit=1
    )
    get.assert_awaited_once_with(
        "/openinterest/7/history",
        params={"start_timestamp_ns": 0, "end_timestamp_ns": 11, "limit": 1},
        requires_auth=False,
    )
    assert result.items[0].timestamp_ns == 10
    assert result.items[0].long == Decimal("0.000000000000000001")
    assert result.items[0].short == 0
    assert not result.has_next_page
    assert result.next_end_timestamp_ns is None


@pytest.mark.anyio
async def test_price_history_keeps_stale_index_and_absent_mark(monkeypatch):
    client = MarketDataClient(base_url="http://127.0.0.1:8011")
    get = AsyncMock(
        return_value={
            "items": [
                {
                    "asset_id": "7",
                    "mark_price": None,
                    "index_price": "0.000000000000000001",
                    "price_state": "degraded",
                    "timestamp_ns": 10,
                }
            ],
            "has_next_page": False,
            "next_end_timestamp_ns": None,
        }
    )
    monkeypatch.setattr(client, "_get", get)
    result = await client.get_price_history(
        AssetIdentifier("7"), interval=Interval.MONTH_1, start_timestamp_ns=0, end_timestamp_ns=11
    )
    get.assert_awaited_once_with(
        "/prices/7/history",
        params={"interval": "1M", "start_timestamp_ns": 0, "end_timestamp_ns": 11},
        requires_auth=False,
    )
    assert result.items[0].price_state == TickerPriceState.DEGRADED
    assert result.items[0].index_price == Decimal("1e-18")
    assert result.items[0].mark_price is None
    assert result.next_end_timestamp_ns is None


@pytest.mark.anyio
async def test_payment_totals_preserve_incomplete_receipts_and_decimal_precision(monkeypatch):
    client = MarketDataClient(base_url="http://127.0.0.1:8011")
    user = User()
    row = {
        "asset_id": "7",
        "sub_account": 0,
        "bucket_start_ns": 0,
        "receipt_count": 2,
        "gross_receipt_count": 1,
        "funding_amount": "-10000000000000000000000000000.000000000000000001",
        "borrow_interest_amount": "0",
        "quote_borrow_interest_amount": "0",
        "gross": None,
    }
    get = AsyncMock(return_value={"totals": [row], "has_next_page": True, "next_cursor": "older"})
    monkeypatch.setattr(client, "_get", get)
    page = await client.get_user_payment_totals(
        user=user, asset_id=AssetIdentifier("7"), sub_account=0, cursor="newer", limit=1
    )
    get.assert_awaited_once_with(
        f"/payment-totals/user/{user.public_key}",
        params={"asset_id": "7", "sub_account": 0, "cursor": "newer", "limit": 1},
        requires_auth=True,
        user=user,
    )
    assert page.totals[0].funding_amount == Decimal(
        "-10000000000000000000000000000.000000000000000001"
    )
    assert page.totals[0].gross is None
    assert page.next_cursor == "older"
