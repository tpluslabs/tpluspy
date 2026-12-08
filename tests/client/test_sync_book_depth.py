import json
from decimal import Decimal

import pytest

from tplus.client import MarketDataClient
from tplus.model.asset_identifier import AssetIdentifier
from tplus.model.orderbook import DepthTop, OrderBookDiff

MM = "a1" * 32
ASSET = AssetIdentifier("7")


def _ws(mocker, client, frames):
    socket = mocker.MagicMock()
    socket.__aiter__.return_value = [json.dumps(frame) for frame in frames]
    connection = mocker.AsyncMock()
    connection.__aenter__.return_value = socket
    return mocker.patch.object(client, "_open_ws", mocker.AsyncMock(return_value=connection))


@pytest.mark.anyio
async def test_sync_book_snapshot_is_read_under_the_market_and_its_market_maker(mocker):
    client = MarketDataClient(base_url="http://example.com")
    get = mocker.patch.object(
        client,
        "_get",
        mocker.AsyncMock(
            return_value={"asks": [["101", "6"]], "bids": [], "sequence_number": 4, "stale": True}
        ),
    )

    book = await client.get_sync_book_snapshot(ASSET, MM)

    assert get.call_args.args == (f"/internal/syncdepth/7/{MM}",)
    assert get.call_args.kwargs == {"requires_auth": False}
    assert book.asks == [[Decimal("101"), Decimal("6")]]
    assert book.bids == []
    assert book.sequence_number == 4
    assert book.stale
    await client.close()


@pytest.mark.anyio
async def test_sync_book_depth_stream_yields_its_diffs(mocker):
    client = MarketDataClient(base_url="http://example.com")
    open_ws = _ws(
        mocker,
        client,
        [
            {"type": "subscriptions", "channels": [{"name": "sync-book-depth"}]},
            {"bids": [], "asks": [], "sequence_number": 4, "reset": True},
            {"bids": [], "asks": [["101", "6"]], "sequence_number": 5},
        ],
    )

    diffs = [diff async for diff in client.stream_sync_book_depth(ASSET, MM)]

    assert open_ws.call_args.args == (f"/internal/syncdepth/diff/7/{MM}",)
    assert open_ws.call_args.kwargs["requires_auth"] is False
    assert all(isinstance(diff, OrderBookDiff) for diff in diffs)
    assert [diff.reset for diff in diffs] == [True, False]
    assert diffs[1].asks == [[Decimal("101"), Decimal("6")]]
    await client.close()


@pytest.mark.anyio
async def test_sync_book_depth_top_stream_yields_the_top_then_its_changes(mocker):
    client = MarketDataClient(base_url="http://example.com")
    open_ws = _ws(
        mocker,
        client,
        [
            {"type": "subscriptions", "channels": [{"name": "sync-book-depth-top"}]},
            {
                "asset_id": "7",
                "best_bid": None,
                "best_ask": {"price": "101", "size": "6"},
                "timestamp_ns": 2_000_000,
                "timestamp_ms": 2,
            },
            {
                "asset_id": "7",
                "best_bid": None,
                "best_ask": None,
                "timestamp_ns": 3_000_000,
                "timestamp_ms": 3,
            },
        ],
    )

    tops = [top async for top in client.stream_sync_book_depth_top(ASSET, MM)]

    assert open_ws.call_args.args == (f"/internal/syncdepth/top/7/{MM}",)
    assert all(isinstance(top, DepthTop) for top in tops)
    assert tops[0].best_ask is not None
    assert tops[0].best_ask.price == Decimal("101")
    assert tops[1].best_bid is None and tops[1].best_ask is None
    await client.close()
