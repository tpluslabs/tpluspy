import asyncio
import contextlib
import json

import pytest

from tplus.client.orderbook import CONTROL_WS_PROTOCOL, OrderBookClient
from tplus.exceptions import OmsError
from tplus.model.order import OrderEvent
from tplus.model.stream import StreamEvent


@pytest.fixture
async def stream_ws_client(mocker, control_ws, control_user, anyio_backend):
    """An ``OrderBookClient`` whose `/stream` websocket is ``control_ws``."""
    if anyio_backend != "asyncio":
        pytest.skip("OrderBookClient control channel uses asyncio internals")

    connection = mocker.AsyncMock()
    connection.__aenter__.return_value = control_ws
    client = OrderBookClient("http://example.com", default_user=control_user, use_ws_stream=True)
    mocker.patch.object(client, "_open_ws", new=mocker.AsyncMock(return_value=connection))
    try:
        yield client
    finally:
        await client.close()


async def answer(control_ws, frame_type: str, *, index: int = 0, **fields) -> dict:
    """Answer the ``index``-th request sent with a `stream` frame; returns that request."""
    while len(control_ws.sent) <= index:
        await asyncio.sleep(0)
    sent = control_ws.sent_frame(index)
    control_ws.feed(
        {"type": frame_type, "channel": "stream", "request_id": sent["request_id"], **fields}
    )
    return sent


@pytest.mark.anyio
async def test_stream_client_connects_to_stream_and_sends_control_there(stream_ws_client):
    assert stream_ws_client.uses_ws_control
    await stream_ws_client._ensure_control_ws()

    stream_ws_client._open_ws.assert_awaited_once_with(
        "/stream", ws_kwargs={"subprotocols": [CONTROL_WS_PROTOCOL]}
    )


@pytest.mark.anyio
async def test_subscribe_and_unsubscribe_return_the_acked_subscriptions(
    stream_ws_client, control_ws
):
    task = asyncio.create_task(stream_ws_client.subscribe_stream(["orders", "user-trades"]))
    sent = await answer(control_ws, "ack", data={"subscriptions": ["orders", "user-trades"]})
    assert sent["data"] == {"subscribe": {"channels": ["orders", "user-trades"]}}
    assert await task == ["orders", "user-trades"]

    task = asyncio.create_task(stream_ws_client.unsubscribe_stream(["orders"]))
    sent = await answer(control_ws, "ack", index=1, data={"subscriptions": ["user-trades"]})
    assert sent["data"] == {"unsubscribe": {"channels": ["orders"]}}
    assert await task == ["user-trades"]


@pytest.mark.anyio
@pytest.mark.parametrize("reconnect_before_read", [False, True])
async def test_a_disconnect_after_subscribe_ack_is_visible_to_the_first_iterator(
    stream_ws_client, control_ws, mocker, reconnect_before_read
):
    old_ws = mocker.AsyncMock()
    old_ws.closed = False

    def acknowledge_and_close(payload):
        sent = json.loads(payload)
        old_ws.__aiter__.return_value = [
            json.dumps(
                {
                    "type": "ack",
                    "channel": "stream",
                    "request_id": sent["request_id"],
                    "data": {"subscriptions": ["orders"]},
                }
            ),
            json.dumps({"type": "event", "channel": "orders", "data": {"sequence": "old"}}),
        ]

    old_ws.send.side_effect = acknowledge_and_close
    old_connection = mocker.AsyncMock()
    old_connection.__aenter__.return_value = old_ws
    new_connection = mocker.AsyncMock()
    new_connection.__aenter__.return_value = control_ws
    connect = mocker.patch.object(
        stream_ws_client,
        "_open_ws",
        new=mocker.AsyncMock(side_effect=[old_connection, new_connection]),
    )

    assert await stream_ws_client.subscribe_stream(["orders"]) == ["orders"]
    old_ws.close.assert_awaited_once()
    if reconnect_before_read:
        await stream_ws_client._ensure_control_ws()
    expected_connections = 2 if reconnect_before_read else 1

    events = stream_ws_client.stream_events()
    assert (await asyncio.wait_for(anext(events), timeout=1)).data == {"sequence": "old"}
    with pytest.raises(ConnectionError):
        await asyncio.wait_for(anext(events), timeout=1)
    assert connect.await_count == expected_connections

    subscribing = asyncio.create_task(stream_ws_client.subscribe_stream(["orders"]))
    await answer(control_ws, "ack", data={"subscriptions": ["orders"]})
    assert await subscribing == ["orders"]
    control_ws.feed({"type": "event", "channel": "orders", "data": {"sequence": "new"}})
    replacement = stream_ws_client.stream_events()
    assert (await asyncio.wait_for(anext(replacement), timeout=1)).data == {"sequence": "new"}
    await replacement.aclose()


@pytest.mark.anyio
async def test_a_refused_subscription_raises_the_servers_error(stream_ws_client, control_ws):
    task = asyncio.create_task(stream_ws_client.subscribe_stream(["nope"]))
    await answer(
        control_ws,
        "error",
        error={"code": "INVALID_REQUEST", "message": "Unknown channel `nope`"},
    )

    with pytest.raises(OmsError, match="Unknown channel `nope`"):
        await task


@pytest.mark.anyio
async def test_stream_events_yields_channel_events_and_skips_control_frames(
    stream_ws_client, control_ws
):
    failed = {
        "CreateFailed": {
            "order_id": "o1",
            "user_id": "ab" * 32,
            "asset_id": "200",
            "reason": "InvalidOrder",
        }
    }
    control_ws.feed({"type": "welcome", "channel": "control", "data": {"type": "stream"}})
    control_ws.feed({"type": "event", "channel": "control", "data": {"unrelated": {}}})
    control_ws.feed({"type": "event", "channel": "orders", "timestamp_ns": 5, "data": failed})
    control_ws.feed({"type": "event", "channel": "at_risk", "data": {"asset_identifier": "200"}})

    events = stream_ws_client.stream_events()
    first = await asyncio.wait_for(anext(events), timeout=1)
    second = await asyncio.wait_for(anext(events), timeout=1)

    assert first == StreamEvent(channel="orders", data=failed, timestamp_ns=5)
    assert isinstance(first.parse(), OrderEvent)
    assert second.channel == "at_risk"
    assert second.parse() == {"asset_identifier": "200"}


@pytest.mark.anyio
async def test_stream_events_raises_once_the_connection_has_closed(stream_ws_client, mocker):
    ws = mocker.AsyncMock()
    ws.closed = False
    ws.__aiter__.return_value = [json.dumps({"type": "event", "channel": "orders", "data": {}})]
    connection = mocker.AsyncMock()
    connection.__aenter__.return_value = ws
    mocker.patch.object(stream_ws_client, "_open_ws", new=mocker.AsyncMock(return_value=connection))

    events = stream_ws_client.stream_events()
    assert (await asyncio.wait_for(anext(events), timeout=1)).channel == "orders"
    with pytest.raises(ConnectionError):
        await asyncio.wait_for(anext(events), timeout=1)


@pytest.mark.anyio
async def test_stream_calls_need_the_stream_socket(control_user):
    client = OrderBookClient("http://example.com", default_user=control_user, use_ws_control=True)

    with pytest.raises(RuntimeError, match="use_ws_stream=True"):
        await client.subscribe_stream(["orders"])
    with pytest.raises(RuntimeError, match="use_ws_stream=True"):
        await anext(client.stream_events())
    await client.close()


@pytest.mark.anyio
async def test_stream_events_allows_one_iterator_and_releases_it_on_close(
    stream_ws_client, control_ws
):
    control_ws.feed({"type": "event", "channel": "orders", "data": {"sequence": 1}})
    events = stream_ws_client.stream_events()
    assert (await asyncio.wait_for(anext(events), timeout=1)).data == {"sequence": 1}

    with pytest.raises(RuntimeError, match="Only one stream_events iterator"):
        await anext(stream_ws_client.stream_events())

    await events.aclose()
    control_ws.feed({"type": "event", "channel": "orders", "data": {"sequence": 2}})
    replacement = stream_ws_client.stream_events()
    assert (await asyncio.wait_for(anext(replacement), timeout=1)).data == {"sequence": 2}
    await replacement.aclose()


@pytest.mark.anyio
async def test_stream_events_releases_its_iterator_on_cancellation(stream_ws_client, control_ws):
    events = stream_ws_client.stream_events()
    waiting = asyncio.create_task(anext(events))
    await asyncio.sleep(0)
    waiting.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await waiting

    control_ws.feed({"type": "event", "channel": "orders", "data": {}})
    replacement = stream_ws_client.stream_events()
    assert (await asyncio.wait_for(anext(replacement), timeout=1)).channel == "orders"
    await replacement.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize("channel", ["positions", "control"])
async def test_stream_events_preserves_the_servers_resync_error(
    stream_ws_client, control_ws, channel
):
    events = stream_ws_client.stream_events()
    waiting = asyncio.create_task(anext(events))
    await asyncio.sleep(0)
    control_ws.feed(
        {
            "type": "error",
            "channel": channel,
            "request_id": None,
            "error": {
                "code": "RESYNC_REQUIRED",
                "message": "Client lagged; resync required",
                "details": {"lagged": 7},
                "retryable": True,
            },
        }
    )

    with pytest.raises(OmsError, match="Client lagged") as raised:
        await asyncio.wait_for(waiting, timeout=1)
    assert raised.value.code == "RESYNC_REQUIRED"
    assert raised.value.details == {"lagged": 7}
    assert raised.value.retryable is True
    assert control_ws.closed


@pytest.mark.anyio
async def test_a_slow_stream_consumer_has_a_bounded_queue_and_is_told_to_resync(
    stream_ws_client, control_ws
):
    await stream_ws_client._ensure_control_ws()
    reader = stream_ws_client._control_ws_task
    capacity = stream_ws_client._stream_events.maxsize
    assert capacity > 0
    events = stream_ws_client.stream_events()
    waiting = asyncio.create_task(anext(events))
    await asyncio.sleep(0)
    for sequence in range(capacity + 1):
        control_ws.feed({"type": "event", "channel": "orders", "data": {"sequence": sequence}})

    await asyncio.wait_for(waiting, timeout=1)
    await asyncio.wait_for(reader, timeout=1)
    assert control_ws.closed
    assert stream_ws_client._stream_events.qsize() <= capacity
    with pytest.raises(ConnectionError, match="consumer fell behind; resync required"):
        for _ in range(capacity + 1):
            await asyncio.wait_for(anext(events), timeout=1)


@pytest.mark.anyio
@pytest.mark.parametrize("active_consumer", [False, True])
async def test_reconnect_keeps_stale_events_and_errors_out_of_the_new_connection(
    stream_ws_client, control_ws, mocker, active_consumer
):
    old_ws = mocker.AsyncMock()
    old_ws.closed = False
    old_ws.__aiter__.return_value = [
        json.dumps({"type": "event", "channel": "orders", "data": {"sequence": "old"}})
    ]
    old_connection = mocker.AsyncMock()
    old_connection.__aenter__.return_value = old_ws
    new_connection = mocker.AsyncMock()
    new_connection.__aenter__.return_value = control_ws
    mocker.patch.object(
        stream_ws_client,
        "_open_ws",
        new=mocker.AsyncMock(side_effect=[old_connection, new_connection]),
    )

    if active_consumer:
        old_events = stream_ws_client.stream_events()
        assert (await asyncio.wait_for(anext(old_events), timeout=1)).data == {"sequence": "old"}
    else:
        await stream_ws_client._ensure_control_ws()
    if reader := stream_ws_client._control_ws_task:
        await asyncio.wait_for(reader, timeout=1)

    subscribing = asyncio.create_task(stream_ws_client.subscribe_stream(["orders"]))
    await answer(control_ws, "ack", data={"subscriptions": ["orders"]})
    assert await subscribing == ["orders"]

    if active_consumer:
        with pytest.raises(ConnectionError):
            await asyncio.wait_for(anext(old_events), timeout=1)

    control_ws.feed({"type": "event", "channel": "orders", "data": {"sequence": "new"}})
    events = stream_ws_client.stream_events()
    assert (await asyncio.wait_for(anext(events), timeout=1)).data == {"sequence": "new"}
    await events.aclose()
