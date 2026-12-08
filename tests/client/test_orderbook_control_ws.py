import asyncio
import json
import logging

import pytest
from websockets.exceptions import ConnectionClosedError

from tplus.client.orderbook import CONTROL_WS_PROTOCOL, encode_control_frame
from tplus.exceptions import RateLimitError, ServerError
from tplus.model.asset_identifier import AssetIdentifier
from tplus.model.batch_order import (
    BatchAmendOrderRequest,
    BatchCreateOrderRequest,
    BatchReplaceOrderRequest,
)
from tplus.utils.amend_order import create_amend_order_ob_request_payload
from tplus.utils.limit_order import create_limit_order_ob_request_payload
from tplus.utils.replace_order import create_replace_order_ob_request_payload

ASSET_ID = AssetIdentifier(root="200")


def build_batch(user, *order_ids: str) -> BatchCreateOrderRequest:
    return BatchCreateOrderRequest(
        orders=[
            create_limit_order_ob_request_payload(
                quantity=1,
                price=1000,
                side="Buy",
                signer=user,
                book_quantity_decimals=3,
                book_price_decimals=3,
                asset_identifier=ASSET_ID,
                order_id=order_id,
            )
            for order_id in order_ids
        ]
    )


def build_replace_batch(user, *order_ids: str) -> BatchReplaceOrderRequest:
    return BatchReplaceOrderRequest(
        replaces=[
            create_replace_order_ob_request_payload(
                original_order_id=order_id,
                asset_identifier=ASSET_ID,
                signer=user,
                new_price=1000,
                new_quantity=1,
                book_price_decimals=3,
                book_quantity_decimals=3,
            )
            for order_id in order_ids
        ]
    )


ACK = {"request": {"status": "submitted"}}


def build_create_response(order_id: str, status: str, reason: str | None = None) -> dict:
    return {
        "CreateOrderResponse": {
            "response": {"order_id": order_id, "status": status, "reason": reason},
            "asset_id": str(ASSET_ID),
        }
    }


def build_replace_response(order_id: str, status: str, reason: str | None = None) -> dict:
    return {
        "ReplaceOrderResponse": {
            "response": {"order_id": order_id, "status": status, "reason": reason},
            "asset_id": str(ASSET_ID),
        }
    }


@pytest.mark.anyio
async def test_ensure_control_ws_negotiates_v1(control_ws_client):
    await control_ws_client._ensure_control_ws()

    control_ws_client._open_ws.assert_awaited_once_with(
        "/control", ws_kwargs={"subprotocols": [CONTROL_WS_PROTOCOL]}
    )


@pytest.mark.anyio
async def test_control_ws_send_correlates_by_request_id(control_ws_client, control_ws):
    order_id = "abc"
    payload = {"CancelOrderRequest": {"cancel": {"order_id": order_id, "asset_id": str(ASSET_ID)}}}

    task = asyncio.create_task(
        control_ws_client._control_ws_send(payload, expected_order_id=order_id, timeout=0.5)
    )
    await asyncio.sleep(0)

    sent = control_ws.sent_frame()
    assert sent["data"] == payload

    control_ws.feed(
        {
            "type": "event",
            "channel": "control",
            "request_id": sent["request_id"],
            "data": {
                "CancelOrderResponse": {
                    "response": {"order_id": order_id, "status": "Received"},
                    "asset_id": str(ASSET_ID),
                }
            },
            "error": None,
        }
    )

    assert "CancelOrderResponse" in await task


@pytest.mark.anyio
async def test_control_ws_send_ignores_submitted_ack(control_ws_client, control_ws):
    payload = {"CancelOrderRequest": {"cancel": {"order_id": "oid1", "asset_id": str(ASSET_ID)}}}

    task = asyncio.create_task(
        control_ws_client._control_ws_send(payload, expected_order_id="oid1", timeout=1.0)
    )
    await asyncio.sleep(0)
    request_id = control_ws.sent_frame()["request_id"]

    # The server acks every accepted request under the same request id before the
    # terminal response, so correlating on request id alone resolves too early.
    control_ws.feed(
        {
            "type": "ack",
            "channel": "control",
            "request_id": request_id,
            "data": ACK,
            "error": None,
        }
    )
    control_ws.feed(
        {
            "type": "event",
            "channel": "control",
            "request_id": request_id,
            "data": build_create_response("oid1", "Received"),
            "error": None,
        }
    )

    assert control_ws_client._extract_operation_response(await task).status == "Received"


@pytest.mark.anyio
async def test_control_ws_send_batch_gathers_out_of_order_responses(
    control_ws_client, control_ws, control_user
):
    batch = build_batch(control_user, "oid1", "oid2")

    task = asyncio.create_task(control_ws_client._control_ws_send_batch(batch, timeout=1.0))
    await asyncio.sleep(0)

    sent = control_ws.sent_frame()
    request_id = sent["request_id"]
    assert list(sent.keys()) == ["request_id", "data"]
    assert list(sent["data"].keys()) == ["BatchCreateRequest"]

    # The ack carries no order id and must be ignored, then responses arrive reversed.
    for data in (
        ACK,
        build_create_response("oid2", "Rejected", reason="InsufficientInventory"),
        build_create_response("oid1", "Received"),
    ):
        control_ws.feed(
            {
                "type": "event",
                "channel": "control",
                "request_id": request_id,
                "data": data,
                "error": None,
            }
        )

    response = await task

    by_id = {status.order_id: status for status in response.batch_order_status}
    assert by_id["oid1"].status == "Received"
    assert by_id["oid1"].reason is None
    assert by_id["oid2"].status == "Rejected"
    assert by_id["oid2"].reason == "InsufficientInventory"


@pytest.mark.anyio
async def test_control_ws_send_replace_batch_gathers_per_item_responses(
    control_ws_client, control_ws, control_user
):
    batch = build_replace_batch(control_user, "oid1", "oid2")

    task = asyncio.create_task(control_ws_client._control_ws_send_replace_batch(batch, timeout=1.0))
    await asyncio.sleep(0)

    sent = control_ws.sent_frame()
    request_id = sent["request_id"]
    assert list(sent["data"].keys()) == ["BatchReplaceRequest"]
    wire_items = sent["data"]["BatchReplaceRequest"]["replaces"]
    assert [item["request"]["order_id"] for item in wire_items] == ["oid1", "oid2"]
    # Each item carries its own signature and signer, exactly like a single replace.
    assert all(item["signer"] and item["signature"] for item in wire_items)

    # The ack carries no order id and must be ignored; per-item replies may arrive in
    # any order, as each orderbook answers.
    for data in (
        ACK,
        build_replace_response("oid2", "Rejected", reason="OrderNotFound"),
        build_replace_response("oid1", "Received"),
    ):
        control_ws.feed(
            {
                "type": "event",
                "channel": "control",
                "request_id": request_id,
                "data": data,
                "error": None,
            }
        )

    response = await task

    assert [status.order_id for status in response.batch_order_status] == ["oid1", "oid2"]
    by_id = {status.order_id: status for status in response.batch_order_status}
    assert by_id["oid1"].status == "Received"
    assert by_id["oid1"].reason is None
    assert by_id["oid2"].status == "Rejected"
    assert by_id["oid2"].reason == "OrderNotFound"


def build_amend_response(order_id: str, status: str, reason: str | None = None) -> dict:
    return {
        "AmendOrderResponse": {
            "response": {"order_id": order_id, "status": status, "reason": reason},
            "asset_id": str(ASSET_ID),
        }
    }


@pytest.mark.anyio
async def test_control_ws_send_amend_batch_gathers_per_item_responses(
    control_ws_client, control_ws, control_user
):
    batch = BatchAmendOrderRequest(
        amends=[
            create_amend_order_ob_request_payload(
                order_id=order_id,
                asset_identifier=ASSET_ID,
                user_id=control_user.public_key,
                new_quantity=1,
                book_quantity_decimals=3,
            )
            for order_id in ("oid1", "oid2")
        ]
    )

    task = asyncio.create_task(control_ws_client._control_ws_send_amend_batch(batch, timeout=1.0))
    await asyncio.sleep(0)

    sent = control_ws.sent_frame()
    request_id = sent["request_id"]
    assert list(sent["data"].keys()) == ["BatchAmendRequest"]
    wire_items = sent["data"]["BatchAmendRequest"]["amends"]
    assert [item["request"]["order_id"] for item in wire_items] == ["oid1", "oid2"]
    # Each item is a plain amend, exactly like a single one: no signature, user-initiated.
    assert all(item["user_id"] == control_user.public_key for item in wire_items)
    assert all(item["request"]["source"] == "User" for item in wire_items)
    assert all(item["target"]["account"] == 1 for item in wire_items)

    for data in (
        ACK,
        build_amend_response("oid2", "Rejected", reason="AmendWouldIncreaseQuantity"),
        build_amend_response("oid1", "Received"),
    ):
        control_ws.feed(
            {
                "type": "event",
                "channel": "control",
                "request_id": request_id,
                "data": data,
                "error": None,
            }
        )

    response = await task

    assert [status.order_id for status in response.batch_order_status] == ["oid1", "oid2"]
    by_id = {status.order_id: status for status in response.batch_order_status}
    assert by_id["oid1"].status == "Received"
    assert by_id["oid1"].reason is None
    assert by_id["oid2"].status == "Rejected"
    assert by_id["oid2"].reason == "AmendWouldIncreaseQuantity"


@pytest.mark.anyio
async def test_control_ws_send_rate_limit_is_correlated_without_timeout(
    control_ws_client, control_ws
):
    payload = {"ReplaceOrderRequest": {"request": {"order_id": "oid1", "base_asset": "200"}}}

    task = asyncio.create_task(
        control_ws_client._control_ws_send(payload, expected_order_id="oid1", timeout=1.0)
    )
    await asyncio.sleep(0)

    control_ws.feed(
        {
            "type": "error",
            "channel": "control",
            "request_id": control_ws.sent_frame()["request_id"],
            "data": None,
            "error": {
                "code": "RATE_LIMITED",
                "message": "Rate limit exceeded",
                "details": {},
                "retryable": True,
            },
        }
    )

    with pytest.raises(RateLimitError) as exc_info:
        await task

    assert exc_info.value.status_code == 429
    assert exc_info.value.retryable is True


@pytest.mark.anyio
async def test_control_ws_send_cleans_pending_future_when_send_fails(
    mocker, control_ws_client, control_ws
):
    mocker.patch.object(
        control_ws, "send", new=mocker.AsyncMock(side_effect=RuntimeError("closed"))
    )

    with pytest.raises(RuntimeError, match="closed"):
        await control_ws_client._control_ws_send(
            {"CancelOrderRequest": {}}, expected_order_id="quote-1"
        )

    assert control_ws_client._pending_control == {}


def test_encode_control_frame_matches_the_dict_it_replaces(control_user):
    request = create_limit_order_ob_request_payload(
        quantity=1_000,
        price=10_500,
        side="Buy",
        signer=control_user,
        book_quantity_decimals=3,
        book_price_decimals=2,
        asset_identifier=ASSET_ID,
        order_id="frame-order",
    )

    frame = encode_control_frame("rid", {"CreateOrderRequest": request})

    assert json.loads(frame) == {
        "request_id": "rid",
        "data": {"CreateOrderRequest": request.model_dump()},
    }
    # Pydantic renders without the padding `json.dumps` adds, so the frame is smaller too.
    assert ", " not in frame


def test_encode_control_frame_passes_exclude_none_to_the_model(control_user):
    request = create_replace_order_ob_request_payload(
        original_order_id="frame-order",
        asset_identifier=ASSET_ID,
        signer=control_user,
        new_quantity=2_000,
        new_price=10_600,
        book_quantity_decimals=3,
        book_price_decimals=2,
    )

    frame = encode_control_frame("rid", {"ReplaceOrderRequest": request}, exclude_none=True)

    assert json.loads(frame) == {
        "request_id": "rid",
        "data": {"ReplaceOrderRequest": request.model_dump(exclude_none=True)},
    }


def build_cancel_response(order_id: str, status: str = "Received") -> dict:
    return {
        "CancelOrderResponse": {
            "response": {"order_id": order_id, "status": status},
            "asset_id": str(ASSET_ID),
        }
    }


@pytest.mark.anyio
async def test_cancel_orders_via_control_returns_on_submitted_ack(control_ws_client, control_ws):
    task = asyncio.create_task(
        control_ws_client.cancel_orders_via_control(["oid1", "oid2"], timeout=1.0)
    )
    await asyncio.sleep(0)

    sent = control_ws.sent_frame()
    assert sent["data"] == {"BatchCancelRequest": {"order_ids": ["oid1", "oid2"]}}

    # A bulk cancel has no terminal response of its own: the ack is the answer.
    control_ws.feed(
        {
            "type": "ack",
            "channel": "control",
            "request_id": sent["request_id"],
            "data": ACK,
            "error": None,
        }
    )

    submission = await task
    assert (submission.request_id, submission.status) == (sent["request_id"], "submitted")
    assert control_ws_client.control_responses(submission.request_id) == []


@pytest.mark.anyio
async def test_cancel_orders_via_control_collects_per_order_responses(
    control_ws_client, control_ws
):
    task = asyncio.create_task(
        control_ws_client.cancel_orders_via_control(["oid1", "oid2", "ghost"], timeout=1.0)
    )
    await asyncio.sleep(0)
    request_id = control_ws.sent_frame()["request_id"]
    control_ws.feed(
        {"type": "ack", "channel": "control", "request_id": request_id, "data": ACK, "error": None}
    )
    submission = await task

    # The OMS streams one CancelOrderResponse per dispatched id under the batch's
    # request id, and nothing at all for an id it does not own.
    for order_id in ("oid2", "oid1"):
        control_ws.feed(
            {
                "type": "event",
                "channel": "control",
                "request_id": request_id,
                "data": build_cancel_response(order_id),
                "error": None,
            }
        )

    responses = await control_ws_client.wait_control_responses(submission.request_id, 2)
    assert sorted(r.order_id for r in responses) == ["oid1", "oid2"]
    assert all(r.message == "CancelOrderResponse" for r in responses)
    assert all(r.status == "Received" for r in responses)

    with pytest.raises(asyncio.TimeoutError):
        await control_ws_client.wait_control_responses(submission.request_id, 3, timeout=0.2)
    assert len(control_ws_client.control_responses(submission.request_id)) == 2


@pytest.mark.anyio
async def test_bulk_cancel_keeps_its_responses_after_reconnect_cleanup(
    control_ws_client, control_ws, mocker
):
    disconnect = asyncio.Event()

    async def finish_disconnect():
        await disconnect.wait()
        raise ConnectionClosedError(None, None)

    old_ws = mocker.MagicMock()
    old_ws.closed = True
    old_ws.__aiter__.side_effect = lambda: old_ws
    old_ws.__anext__ = mocker.AsyncMock(side_effect=finish_disconnect)
    control_ws_client._control_ws = old_ws
    control_ws_client._control_ws_task = asyncio.create_task(control_ws_client._control_ws_reader())

    cancelling = asyncio.create_task(
        control_ws_client.cancel_orders_via_control(["oid1"], timeout=1.0)
    )
    await asyncio.sleep(0)
    disconnect.set()

    async def sent_request_id():
        while not control_ws.sent:
            await asyncio.sleep(0)
        return control_ws.sent_frame()["request_id"]

    request_id = await asyncio.wait_for(sent_request_id(), timeout=1)
    control_ws.feed({"type": "ack", "channel": "control", "request_id": request_id, "data": ACK})
    control_ws.feed(
        {
            "type": "event",
            "channel": "control",
            "request_id": request_id,
            "data": build_cancel_response("oid1"),
        }
    )

    submission = await asyncio.wait_for(cancelling, timeout=1)
    assert submission.status == "submitted"
    assert [response.order_id for response in control_ws_client.control_responses(request_id)] == [
        "oid1"
    ]


@pytest.mark.anyio
async def test_cancel_orders_via_control_needs_ws_mode(control_user):
    from tplus.client.orderbook import OrderBookClient

    client = OrderBookClient("http://example.com", default_user=control_user)
    with pytest.raises(RuntimeError, match="use_ws_control"):
        await client.cancel_orders_via_control(["oid1"])
    await client.close()


@pytest.mark.anyio
async def test_cancel_orders_via_control_raises_on_admission_error(control_ws_client, control_ws):
    task = asyncio.create_task(control_ws_client.cancel_orders_via_control(["oid1"], timeout=1.0))
    await asyncio.sleep(0)

    # An OMS refusal arrives correlated by request id before any ack, and must fail
    # the call at once rather than let it wait for an ack that never comes.
    control_ws.feed(
        {
            "type": "error",
            "channel": "control",
            "request_id": control_ws.sent_frame()["request_id"],
            "data": None,
            "error": {
                "code": "SERVER_BUSY",
                "message": "OMS is busy",
                "details": {},
                "retryable": True,
            },
        }
    )

    with pytest.raises(ServerError) as exc_info:
        await task

    assert (exc_info.value.code, exc_info.value.status_code) == ("SERVER_BUSY", 503)
    assert control_ws_client._pending_control == {}


@pytest.mark.anyio
async def test_cancel_orders_via_control_uses_the_given_request_id(control_ws_client, control_ws):
    task = asyncio.create_task(
        control_ws_client.cancel_orders_via_control(["oid1"], request_id="abc", timeout=1.0)
    )
    await asyncio.sleep(0)
    assert control_ws.sent_frame()["request_id"] == "abc"

    control_ws.feed(
        {"type": "ack", "channel": "control", "request_id": "abc", "data": ACK, "error": None}
    )
    assert (await task).request_id == "abc"


def build_amend_batch(user, order_id: str) -> BatchAmendOrderRequest:
    return BatchAmendOrderRequest(
        amends=[
            create_amend_order_ob_request_payload(
                order_id=order_id,
                asset_identifier=ASSET_ID,
                user_id=user.public_key,
                new_quantity=1,
                book_quantity_decimals=3,
            )
        ]
    )


def feed_event(control_ws, request_id: str, data: dict) -> None:
    control_ws.feed(
        {
            "type": "event",
            "channel": "control",
            "request_id": request_id,
            "data": data,
            "error": None,
        }
    )


@pytest.mark.anyio
async def test_two_batches_naming_one_order_each_get_their_own_reply(
    control_ws_client, control_ws, control_user
):
    first = asyncio.create_task(
        control_ws_client._control_ws_send_amend_batch(
            build_amend_batch(control_user, "oid1"), timeout=1.0
        )
    )
    await asyncio.sleep(0)
    second = asyncio.create_task(
        control_ws_client._control_ws_send_amend_batch(
            build_amend_batch(control_user, "oid1"), timeout=1.0
        )
    )
    await asyncio.sleep(0)
    first_id = control_ws.sent_frame(0)["request_id"]
    second_id = control_ws.sent_frame(1)["request_id"]

    # The book applies the first amend and refuses the second as stale; the first
    # batch's reply arrives while both are in flight.
    feed_event(control_ws, first_id, build_amend_response("oid1", "Received"))
    feed_event(
        control_ws,
        second_id,
        build_amend_response("oid1", "Rejected", reason="StaleAuthorizationRevision"),
    )

    first_status = (await first).batch_order_status[0]
    second_status = (await second).batch_order_status[0]
    assert (first_status.status, first_status.reason) == ("Received", None)
    assert (second_status.status, second_status.reason) == (
        "Rejected",
        "StaleAuthorizationRevision",
    )


@pytest.mark.anyio
async def test_a_finished_batch_leaves_another_batchs_pending_items(
    control_ws_client, control_ws, control_user
):
    first = asyncio.create_task(
        control_ws_client._control_ws_send_amend_batch(
            build_amend_batch(control_user, "oid1"), timeout=0.05
        )
    )
    await asyncio.sleep(0)
    second = asyncio.create_task(
        control_ws_client._control_ws_send_amend_batch(
            build_amend_batch(control_user, "oid1"), timeout=1.0
        )
    )
    await asyncio.sleep(0)
    second_id = control_ws.sent_frame(1)["request_id"]

    # The first batch gives up on its own item and must not take the second's with it.
    with pytest.raises(asyncio.TimeoutError):
        await first
    feed_event(control_ws, second_id, build_amend_response("oid1", "Received"))

    assert (await second).batch_order_status[0].status == "Received"


@pytest.mark.anyio
async def test_a_reply_settles_only_its_own_requests_item(
    caplog, control_ws_client, control_ws, control_user
):
    task = asyncio.create_task(
        control_ws_client._control_ws_send_amend_batch(
            build_amend_batch(control_user, "oid1"), timeout=1.0
        )
    )
    await asyncio.sleep(0)
    request_id = control_ws.sent_frame()["request_id"]

    # A reply to another request naming the same order, a late one for instance.
    with caplog.at_level(logging.DEBUG, logger="tplus"):
        feed_event(control_ws, "another-request", build_amend_response("oid1", "Rejected"))
        feed_event(control_ws, request_id, build_amend_response("oid1", "Received"))

        assert (await task).batch_order_status[0].status == "Received"

    dropped = [r for r in caplog.records if "another-request" in r.message]
    assert [r.levelno for r in dropped] == [logging.DEBUG], caplog.text


@pytest.mark.anyio
async def test_a_batch_create_naming_one_order_twice_is_refused_before_sending(
    control_ws_client, control_ws, control_user
):
    batch = build_batch(control_user, "oid1", "oid2", "oid1")

    with pytest.raises(ValueError, match="oid1"):
        await control_ws_client._control_ws_send_batch(batch, timeout=1.0)

    assert control_ws.sent == []
    assert control_ws_client._pending_control == {}
    assert control_ws_client._pending_control_batches == {}


@pytest.mark.anyio
async def test_a_failed_batch_send_leaves_nothing_registered(
    mocker, control_ws_client, control_ws, control_user
):
    mocker.patch.object(
        control_ws, "send", new=mocker.AsyncMock(side_effect=ConnectionClosedError(None, None))
    )

    with pytest.raises(ConnectionClosedError):
        await control_ws_client._control_ws_send_batch(
            build_batch(control_user, "oid1", "oid2"), timeout=1.0
        )

    assert control_ws_client._pending_control == {}
    assert control_ws_client._pending_control_batches == {}
