"""``/orders`` stream frames as the OMS actually serializes them.

The OMS publishes ``tplus_client::OrderEvent`` with serde's default *external*
enum tagging (``{"Removed": {...}}``); see
``tplus-rs-client/crates/tplus-client/src/order_event.rs`` and
``bin/order-management-system/src/ws_endpoints.rs::publish_order_event``. The
field sets below mirror ``orderbook_messages::events::*`` and
``orderbook_messages::actions::Order``.
"""

import pytest
from pydantic import ValidationError

from tplus.model.asset_identifier import AssetIdentifier
from tplus.model.order import (
    OrderAmendedEvent,
    OrderAmendFailedEvent,
    OrderCancelFailedEvent,
    OrderCancelledEvent,
    OrderCreatedEvent,
    OrderCreateFailedEvent,
    OrderRemovedEvent,
    OrderReplacedEvent,
    OrderReplaceFailedEvent,
    OrderTriggeredEvent,
    OrderUpdatedEvent,
    parse_order_event,
)
from tplus.model.order_trigger import TriggerAbove, TriggerBelow

USER = "0xeb886a56f9f0efa64432678cebf1270e9314a758e6eb697a606202a451e3e82e"
OPERATOR = "37ec9d1ac1b0a9f0d1d9bbbd3b0ce7c6d5e3f7a3f6b1c2d3e4f5a6b7c8d9e0f1"
ORDER_ID = "emccyT7Dl3zKq0Yf4GcYyg=="
PARENT_ORDER_ID = "Yt9ysVdGTsym5mgC83bBeg=="


def _order_wire() -> dict:
    """``orderbook_messages::actions::Order`` as the OMS serializes it."""
    return {
        "user_order": {
            "signer": "ab" * 32,
            "order_id": ORDER_ID,
            "base_asset": "1",
            "book_price_decimals": 8,
            "book_quantity_decimals": 8,
            "details": {
                "Limit": {
                    "limit_price": 250_000_000_000,
                    "quantity": 4_300_000_000,
                    "time_in_force": {"GTC": {"post_only": True}},
                }
            },
            "side": "Sell",
            "trigger": None,
            "creation_timestamp_ns": 1_756_425_599_125_000_000,
            "target": {"account": 1, "is_spot": False},
            "reduce_only": False,
            "max_trading_fees_rate": 50_000,
            "protocol_version": 1,
        },
        "signature": [1, 2, 3],
        "book_timestamp_ns": 1_756_425_599_125_500_000,
        "limit_overrides": None,
        "limit_overrides_signature": None,
        "amend_overrides": None,
        "trigger_touched": None,
        "is_liquidation": False,
        "is_auto_deleverage": False,
        "additional_signers": [],
        "limit_overrides_additional_signers": [],
        "limit_overrides_book_timestamp_ns": None,
    }


def _removed_wire() -> dict:
    return {
        "order_id": ORDER_ID,
        "asset_id": "1",
        "user_id": USER,
        "timestamp_ns": 1_756_425_600_792_000_000,
        "operator_pubkey": OPERATOR,
        "reason": "Completed",
        "filled_quantity": 43,
        "filled_amount": 1_081,
        "finalized_quantity": 43,
        "finalized_amount": 1_081,
        "book_quantity_decimals": 8,
        "initial_receive_timestamp_ns": 1_756_425_599_125_000_000,
    }


def test_externally_tagged_removed_completed():
    event = parse_order_event({"Removed": _removed_wire()})

    assert isinstance(event, OrderRemovedEvent)
    assert event.event_type == "REMOVED"
    assert event.order_id == ORDER_ID
    assert event.asset_id == AssetIdentifier("1")
    assert event.reason == "Completed"
    assert event.filled_quantity == event.finalized_quantity == 43
    assert event.initial_receive_timestamp_ns == 1_756_425_599_125_000_000


def test_externally_tagged_created_carries_the_full_book_order():
    event = parse_order_event({"Created": _order_wire()})

    assert isinstance(event, OrderCreatedEvent)
    assert event.order_id == ORDER_ID
    assert event.user_order.base_asset == AssetIdentifier("1")
    assert event.user_order.side.value == "Sell"
    assert event.user_order.details.quantity == 4_300_000_000
    assert event.signature == [1, 2, 3]
    assert event.is_liquidation is False


@pytest.mark.parametrize(
    ("variant", "payload", "model", "event_type"),
    [
        (
            "Replaced",
            {
                "order_id": ORDER_ID,
                "asset_id": "1",
                "user_id": USER,
                "new_quantity": 41,
                "new_price": 2_510,
                "timestamp_ns": 10,
                "authorization_revision": 10,
                "operator_pubkey": OPERATOR,
                "initial_receive_timestamp_ns": None,
            },
            OrderReplacedEvent,
            "REPLACED",
        ),
        (
            "Amended",
            {
                "order_id": ORDER_ID,
                "asset_id": "1",
                "user_id": USER,
                "new_quantity": 20,
                "remaining_quantity": 18,
                "authorization_revision": 11,
                "book_quantity_decimals": 8,
                "timestamp_ns": 11,
                "operator_pubkey": OPERATOR,
            },
            OrderAmendedEvent,
            "AMENDED",
        ),
        (
            "Triggered",
            {
                "order_id": ORDER_ID,
                "asset_id": "1",
                "user_id": USER,
                "timestamp_ns": 12,
                "quantity": 43,
                "trigger_touched": True,
                "operator_pubkey": OPERATOR,
            },
            OrderTriggeredEvent,
            "TRIGGERED",
        ),
        (
            "Canceled",
            {
                "order_id": ORDER_ID,
                "asset_id": "1",
                "user_id": USER,
                "timestamp_ns": 13,
                "operator_pubkey": OPERATOR,
                "initial_receive_timestamp_ns": 1,
            },
            OrderCancelledEvent,
            "CANCELED",
        ),
        (
            "CreateFailed",
            {"order_id": ORDER_ID, "user_id": USER, "asset_id": "1", "reason": "OrderNotFound"},
            OrderCreateFailedEvent,
            "CREATEFAILED",
        ),
        (
            "ReplaceFailed",
            {"order_id": ORDER_ID, "user_id": USER, "asset_id": "1", "reason": "OrderNotFound"},
            OrderReplaceFailedEvent,
            "REPLACEFAILED",
        ),
        (
            "AmendFailed",
            {"order_id": ORDER_ID, "user_id": USER, "asset_id": "1", "reason": "OrderNotFound"},
            OrderAmendFailedEvent,
            "AMENDFAILED",
        ),
        (
            "CancelFailed",
            {"order_id": ORDER_ID, "user_id": USER, "asset_id": "1", "reason": "OrderNotFound"},
            OrderCancelFailedEvent,
            "CANCELFAILED",
        ),
    ],
)
def test_every_rust_variant_parses(variant, payload, model, event_type):
    event = parse_order_event({variant: payload})

    assert isinstance(event, model)
    assert event.event_type == event_type
    assert event.order_id == ORDER_ID


TPLUS_ORDER_ID = "0xa1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1"


@pytest.mark.parametrize(
    ("variant", "payload", "model"),
    [
        (
            "Canceled",
            {"order_id": ORDER_ID, "asset_id": "1", "user_id": USER, "timestamp_ns": 13},
            OrderCancelledEvent,
        ),
        ("Removed", _removed_wire(), OrderRemovedEvent),
        (
            "Replaced",
            {
                "order_id": ORDER_ID,
                "asset_id": "1",
                "user_id": USER,
                "new_quantity": 41,
                "new_price": 2_510,
            },
            OrderReplacedEvent,
        ),
        (
            "Amended",
            {
                "order_id": ORDER_ID,
                "asset_id": "1",
                "user_id": USER,
                "new_quantity": 20,
                "remaining_quantity": 18,
            },
            OrderAmendedEvent,
        ),
        (
            "Triggered",
            {
                "order_id": ORDER_ID,
                "asset_id": "1",
                "user_id": USER,
                "timestamp_ns": 12,
                "quantity": 43,
                "trigger_touched": True,
            },
            OrderTriggeredEvent,
        ),
    ],
)
def test_every_lifecycle_event_keeps_the_tplus_order_id(variant, payload, model):
    """The book stamps the same id on every event of an order; each model keeps it, and a
    frame from a book that predates it parses with ``None``."""
    stamped = parse_order_event({variant: {**payload, "tplus_order_id": TPLUS_ORDER_ID}})
    assert isinstance(stamped, model)
    assert stamped.tplus_order_id == TPLUS_ORDER_ID

    legacy = parse_order_event({variant: payload})
    assert isinstance(legacy, model)
    assert legacy.tplus_order_id is None


PARENT_TPLUS_ORDER_ID = "0xb2b2b2b2b2b2b2b2b2b2b2b2b2b2b2b2"


def _child_order_wire(condition: dict) -> dict:
    """A child order's frame: the order carries its trigger, as every child order does."""
    wire = _order_wire()
    wire["user_order"]["trigger"] = {"parent_order_id": PARENT_ORDER_ID, "condition": condition}
    return wire


@pytest.mark.parametrize(
    ("condition", "model"),
    [
        ({"PriceAbove": {"price": 10_500_000_000}}, TriggerAbove),
        ({"PriceBelow": {"price": 9_500_000_000}}, TriggerBelow),
    ],
)
def test_created_of_an_order_with_a_trigger_parses(condition, model):
    """The OMS writes a trigger as ``{"parent_order_id", "condition": {"PriceAbove" | "PriceBelow":
    ...}}``; the order parses with the right condition and writes the same trigger back."""
    event = parse_order_event({"Created": _child_order_wire(condition)})
    assert isinstance(event, OrderCreatedEvent)
    trigger = event.user_order.trigger
    assert trigger is not None
    assert trigger.parent_order_id == PARENT_ORDER_ID
    assert type(trigger.trigger) is model
    (price,) = (fields["price"] for fields in condition.values())
    assert trigger.trigger.price == price
    assert event.user_order.model_dump()["trigger"] == {
        "parent_order_id": PARENT_ORDER_ID,
        "condition": condition,
    }


@pytest.mark.parametrize(
    "trigger",
    [
        {"parent_order_id": PARENT_ORDER_ID, "condition": {"PriceSideways": {"price": 1}}},
        {"parent_order_id": PARENT_ORDER_ID, "condition": {"PriceAbove": {}}},
        {"parent_order_id": PARENT_ORDER_ID},
    ],
)
def test_created_with_a_malformed_trigger_is_refused(trigger):
    """An unknown condition, a condition without its price and a trigger without a condition
    do not parse as a trigger."""
    wire = _order_wire()
    wire["user_order"]["trigger"] = trigger
    with pytest.raises(ValidationError):
        parse_order_event({"Created": wire})


def test_created_names_the_parent_order_by_order_id():
    """A child order's ``Created`` event names its parent order by order id next to its own; an
    order without a parent, and a frame from an OMS that predates the field, parse with
    ``None``."""
    child = parse_order_event(
        {
            "Created": {
                **_child_order_wire({"PriceAbove": {"price": 10_500_000_000}}),
                "tplus_order_id": TPLUS_ORDER_ID,
                "parent_tplus_order_id": PARENT_TPLUS_ORDER_ID,
            }
        }
    )
    assert isinstance(child, OrderCreatedEvent)
    assert child.tplus_order_id == TPLUS_ORDER_ID
    assert child.parent_tplus_order_id == PARENT_TPLUS_ORDER_ID

    no_parent = parse_order_event(
        {
            "Created": {
                **_order_wire(),
                "tplus_order_id": PARENT_TPLUS_ORDER_ID,
                "parent_tplus_order_id": None,
            }
        }
    )
    assert isinstance(no_parent, OrderCreatedEvent)
    assert no_parent.tplus_order_id == PARENT_TPLUS_ORDER_ID
    assert no_parent.parent_tplus_order_id is None

    legacy = parse_order_event({"Created": _order_wire()})
    assert isinstance(legacy, OrderCreatedEvent)
    assert legacy.tplus_order_id is None
    assert legacy.parent_tplus_order_id is None


def test_a_failure_names_its_market_and_reason():
    event = parse_order_event(
        {
            "CancelFailed": {
                "order_id": ORDER_ID,
                "user_id": USER,
                "asset_id": "1",
                "reason": "OrderNotFound",
            }
        }
    )

    assert isinstance(event, OrderCancelFailedEvent)
    assert event.asset_id == AssetIdentifier("1")
    assert event.reason == "OrderNotFound"


def test_legacy_internally_tagged_shape_still_parses():
    removed = parse_order_event({"type": "removed", **_removed_wire()})
    assert isinstance(removed, OrderRemovedEvent)

    updated = parse_order_event(
        {
            "type": "updated",
            "order_id": ORDER_ID,
            "status": "Partial",
            "filled_quantity": 2,
            "remaining_quantity": 41,
            "update_timestamp_ns": 5,
        }
    )
    assert isinstance(updated, OrderUpdatedEvent)

    snake = parse_order_event({"type": "replace_failed", "order_id": ORDER_ID, "user_id": USER})
    assert isinstance(snake, OrderReplaceFailedEvent)


def test_unknown_or_malformed_frames_raise():
    with pytest.raises(ValueError, match="Unknown order event type"):
        parse_order_event({"type": "exploded"})
    with pytest.raises(ValueError, match="Invalid order event structure"):
        parse_order_event({"Exploded": {"order_id": ORDER_ID}})
    with pytest.raises(ValueError, match="Invalid order event structure"):
        parse_order_event({"Removed": "not-an-object"})
    with pytest.raises(ValueError, match="Invalid order event structure"):
        parse_order_event({"Removed": {}, "Created": {}})
    with pytest.raises(ValueError, match="Invalid order event structure"):
        parse_order_event([])


def test_removed_missing_required_field_raises_validation_error():
    payload = _removed_wire()
    del payload["reason"]
    with pytest.raises(ValueError):
        parse_order_event({"Removed": payload})
