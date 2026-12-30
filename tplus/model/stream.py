from collections.abc import Callable
from typing import Any

from pydantic import BaseModel

from tplus.model.intent import parse_intent_aggregate_update
from tplus.model.order import parse_order_event
from tplus.model.position import parse_position_update
from tplus.model.protocol_values import parse_protocol_values_frame
from tplus.model.sync_fill import parse_sync_fill_event
from tplus.model.trades import parse_single_user_trade
from tplus.model.user_event import parse_user_event

STREAM_CHANNELS = (
    "orders",
    "user-trades",
    "user-finalized-trades",
    "account-stats",
    "user-events",
    "positions",
    "pending-fills",
    "at_risk",
    "intent",
    "protocol-values",
)
"""The channels a ``/stream`` socket can subscribe to."""

_PARSERS: dict[str, Callable[[Any], Any]] = {
    "orders": parse_order_event,
    "user-trades": parse_single_user_trade,
    "user-finalized-trades": parse_single_user_trade,
    "user-events": parse_user_event,
    "positions": parse_position_update,
    "intent": parse_intent_aggregate_update,
    "pending-fills": parse_sync_fill_event,
    "protocol-values": parse_protocol_values_frame,
}


class StreamEvent(BaseModel):
    """One event off the OMS ``/stream`` WebSocket.

    ``channel`` is the name the event's stream was subscribed with. A ``pending-fills``
    event parses as a ``SyncSettlementApproved`` or, when it carries ``reason``, a
    ``SyncFillFailure``.
    """

    channel: str
    data: Any = None
    timestamp_ns: int | None = None

    def parse(self) -> Any:
        """``data`` as the model its own stream yields, or as it is where there is none.

        ``account-stats`` and ``at_risk`` have no model.
        """
        parser = _PARSERS.get(self.channel)
        return self.data if parser is None else parser(self.data)
