import json
from decimal import Decimal

import pytest
import websockets

from tplus.client import MarketDataClient
from tplus.exceptions import MalformedBookSnapshotError, MissingBookSnapshotError
from tplus.model.asset_identifier import AssetIdentifier
from tplus.model.orderbook import OrderBook, OrderBookDiff

ASSET = AssetIdentifier("7")


def _ws(mocker, client, frames):
    socket = mocker.MagicMock()
    socket.__aiter__.return_value = [json.dumps(frame) for frame in frames]
    connection = mocker.AsyncMock()
    connection.__aenter__.return_value = socket
    return mocker.patch.object(client, "_open_ws", mocker.AsyncMock(return_value=connection))


@pytest.mark.anyio
async def test_depth_stream_from_snapshot_yields_each_book_snapshot_and_each_diff(mocker):
    client = MarketDataClient(base_url="http://example.com")
    open_ws = _ws(
        mocker,
        client,
        [
            {"type": "subscriptions", "channels": [{"name": "depth"}]},
            {"snapshot": True, "asks": [], "bids": [], "sequence_number": 0, "stale": True},
            {
                "snapshot": True,
                "asks": [["101", "6"]],
                "bids": [["99", "1"]],
                "sequence_number": 40,
            },
            {"bids": [["99", "0"]], "asks": [], "sequence_number": 41},
            {"bids": [], "asks": [], "sequence_number": 41, "stale": True},
        ],
    )

    items = [item async for item in client.stream_depth_from_snapshot(ASSET)]

    assert open_ws.call_args.args == ("/marketdepth/diff/7?snapshot=true",)
    assert open_ws.call_args.kwargs["requires_auth"] is False
    assert [type(item) for item in items] == [OrderBook, OrderBook, OrderBookDiff, OrderBookDiff]
    assert items[0] == OrderBook(asks=[], bids=[], sequence_number=0, stale=True)
    assert items[1].asks == [[Decimal("101"), Decimal("6")]]
    assert items[1].bids == [[Decimal("99"), Decimal("1")]]
    assert (items[1].sequence_number, items[1].stale) == (40, False)
    assert items[2].bids == [[Decimal("99"), Decimal("0")]]
    assert items[3] == OrderBookDiff(bids=[], asks=[], sequence_number=41, stale=True, reset=False)
    await client.close()


@pytest.mark.anyio
async def test_depth_stream_from_snapshot_refuses_a_diff_before_any_book_snapshot(mocker):
    """An MDS that ignores `snapshot=true` sends diffs alone: there is no book to apply them to."""
    client = MarketDataClient(base_url="http://example.com")
    _ws(
        mocker,
        client,
        [
            {"type": "subscriptions", "channels": [{"name": "depth"}]},
            {"bids": [["99", "1"]], "asks": [], "sequence_number": 41},
            {"bids": [["98", "1"]], "asks": [], "sequence_number": 42},
        ],
    )

    items = []
    with pytest.raises(MissingBookSnapshotError, match="sequence 41"):
        async for item in client.stream_depth_from_snapshot(ASSET):
            items.append(item)

    assert items == []
    await client.close()


@pytest.mark.anyio
async def test_depth_stream_from_snapshot_refuses_a_book_snapshot_without_its_levels(mocker):
    """Read with the model's defaults, it would be an empty book that claims to be fresh."""
    client = MarketDataClient(base_url="http://example.com")
    _ws(
        mocker,
        client,
        [
            {"type": "subscriptions", "channels": [{"name": "depth"}]},
            {"snapshot": True, "asks": [["101", "6"]], "sequence_number": 40},
        ],
    )

    items = []
    with pytest.raises(MalformedBookSnapshotError, match="bids"):
        async for item in client.stream_depth_from_snapshot(ASSET):
            items.append(item)

    assert items == []
    await client.close()


@pytest.mark.anyio
async def test_depth_stream_from_snapshot_receives_a_book_snapshot_past_one_mebibyte(anyio_backend):
    if anyio_backend != "asyncio":
        pytest.skip("websockets runs on asyncio")
    asks = [[str(price), "1"] for price in range(1, 80_001)]
    book = json.dumps({"snapshot": True, "asks": asks, "bids": [], "sequence_number": 7})
    assert len(book) > 2**20

    async def send_book(websocket):
        await websocket.send(book)

    async with websockets.serve(send_book, "127.0.0.1", 0) as server:
        port = next(iter(server.sockets)).getsockname()[1]
        client = MarketDataClient(base_url=f"http://127.0.0.1:{port}")
        items = [item async for item in client.stream_depth_from_snapshot(ASSET)]
        await client.close()

    assert [(type(item), len(item.asks), item.sequence_number) for item in items] == [
        (OrderBook, 80_000, 7)
    ]


@pytest.mark.anyio
async def test_a_receive_limit_set_on_the_client_replaces_the_default_one(mocker):
    client = MarketDataClient(base_url="http://example.com", websocket_kwargs={"max_size": None})
    open_ws = _ws(mocker, client, [])

    assert [item async for item in client.stream_depth_from_snapshot(ASSET)] == []

    assert open_ws.call_args.kwargs["ws_kwargs"] == {"max_size": None}
    await client.close()


def test_the_snapshot_parameter_stays_the_query_of_the_stream_url():
    client = MarketDataClient(base_url="https://example.com")

    url = client._get_websocket_url("/marketdepth/diff/7?snapshot=true")

    assert url == "wss://example.com/marketdepth/diff/7?snapshot=true"
