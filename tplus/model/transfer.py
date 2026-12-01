from typing import Literal

from pydantic import BaseModel

from tplus.model.asset_identifier import AssetIdentifier

TradingAccountKind = str | dict[str, dict[str, int]]


def cross_margin() -> TradingAccountKind:
    return "CrossMargin"


def isolated(asset: AssetIdentifier | int | str) -> TradingAccountKind:
    return {"Isolated": {"asset": int(str(asset))}}


class QueuedTransferAcceptance(BaseModel):
    """A transfer accepted whose destination is not credited yet."""

    matures_at_ns: int
    """The earliest time its remainder can fill, in nanoseconds since the Unix epoch."""


class TransferSubAccountResponse(BaseModel):
    """The OMS answer to a sub-account transfer (``POST /account/transfer/sub-account``)."""

    success: bool
    state: Literal["completed", "queued"]
    """``completed`` once the destination is credited, ``queued`` when it is not yet."""

    queued: QueuedTransferAcceptance | None = None
