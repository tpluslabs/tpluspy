"""Typed user-activity events emitted by the OMS on `/account/events/{user_id}`.

Each variant is a separate model. The wire JSON looks like a tagged enum:
`{"DepositLanded": { ... }}` or `{"WithdrawalCompleted": { ... }}`.

Use `parse_user_event(item)` to dispatch into the right model.

Note: liquidation fills are surfaced via the `is_liquidation` flag on
`UserTrade` / `Trade` (on the trades streams) — not as a dedicated event
here, to avoid double-counting.
"""

from decimal import Decimal
from typing import Any, cast

from pydantic import BaseModel, ConfigDict, Field

from tplus.model.asset_identifier import Address32
from tplus.model.transfer import TradingAccountKind
from tplus.model.types import ChainID


class DepositLanded(BaseModel):
    """An on-chain deposit has been ingested into the user's inventory."""

    model_config = ConfigDict(populate_by_name=True)

    user: str
    asset: str
    amount: str  # U256 in INVENTORY_DECIMALS (1e18) — string-encoded by serde
    chain_id: ChainID = Field(alias="chain_id")
    deposit_nonce: int = Field(alias="deposit_nonce")
    timestamp_ns: int = Field(alias="timestamp_ns")


class WithdrawalCompleted(BaseModel):
    """An on-chain withdrawal has been ingested into the user's inventory."""

    model_config = ConfigDict(populate_by_name=True)

    user: str
    asset: str
    amount: str
    chain_id: ChainID = Field(alias="chain_id")
    withdrawal_nonce: int = Field(alias="withdrawal_nonce")
    timestamp_ns: int = Field(alias="timestamp_ns")


class WithdrawalExpired(BaseModel):
    """A withdrawal's approval expired unused and its locked amount was returned."""

    user: str
    asset: str
    amount: str  # U256 in INVENTORY_DECIMALS (1e18).
    chain_id: ChainID
    withdrawal_nonce: int
    timestamp_ns: int


class SettlementCompleted(BaseModel):
    """An on-chain settlement has been ingested into the user's sub-account.

    Any settlement, sync or not: `amount_out` of `asset_out` left the
    sub-account and `amount_in` of `asset_in` came in, both in
    `INVENTORY_DECIMALS` (1e18) as base-10 strings.
    """

    model_config = ConfigDict(populate_by_name=True)

    user: str
    sub_account_index: int
    settler: str
    mode: str
    asset_in: str
    amount_in: str
    asset_out: str
    amount_out: str
    chain_id: ChainID
    settlement_nonce: int
    fee_collected: str
    """The rebalancing fee this ingestion collected for the fee account, in canonical units
    of `asset_out` at 1e18 as a base-10 string; "0" when it moved nothing."""
    fee_returned: str
    """What the approval's hold returned to the balance it was held off, in the same units;
    "0" when it moved nothing."""
    timestamp_ns: int


class PositionCleared(BaseModel):
    """A margin position was cleared via the clear-position flow.

    Realized PnL was moved to/from the spot balance and the position was
    removed from the sub-account. Distinct from "closing a position" by
    trading the base back to zero exposure.
    """

    model_config = ConfigDict(populate_by_name=True)

    user: str
    sub_account_index: int
    asset: str
    timestamp_ns: int


class RedemptionProgress(BaseModel):
    filled_principal: str
    remaining_principal: str


class SubAccountAssetTransferred(BaseModel):
    """One committed transfer or redemption fill, with the actual debit and credit."""

    user: str
    source_sub_account_index: int
    target_sub_account_index: int
    nonce: int
    debited: dict
    credited: dict
    conversion: dict | None = None
    fee: dict | None = None
    reward: dict | None = None
    redemption: RedemptionProgress | None = None
    timestamp_ns: int


class TransferRemainderEnded(BaseModel):
    user: str
    source_sub_account_index: int
    token: str
    nonce: int
    progress: RedemptionProgress
    reason: str | dict
    timestamp_ns: int


class WithdrawalSignatureAvailable(BaseModel):
    """A refresh hint, never proof of a current or complete approval."""

    user: str
    asset: Address32  # Token address on chain_id.
    amount: str  # Token units normalized to 1e18.
    chain_id: ChainID
    withdrawal_nonce: int
    valid_until_secs: int
    timestamp_ns: int


class CalledVenue(BaseModel):
    """One called venue and the moment its own offsets lapse.

    Deadlines are per venue: each venue's grace period comes from its own
    `margin_call_timeout_ns` in the netting table, and a venue called later
    than another keeps its own later deadline while the first keeps its
    original. There is no account-level deadline — take `min` over these if you
    want a single "act by".
    """

    model_config = ConfigDict(populate_by_name=True)

    venue: int
    deadline_ns: int


class MarginCallUpdated(BaseModel):
    """A sub-account's margin-call state changed.

    Emitted when the clearing engine opens, keeps, or clears a margin call:
    `called_venues` lists the called venues with their own deadlines, and is
    empty when the call cleared. See the `margin_calls` field on the margin
    endpoint for the current state; this event is the notification that it
    moved.
    """

    model_config = ConfigDict(populate_by_name=True)

    user: str
    sub_account_index: int
    called_venues: list[CalledVenue] = []
    timestamp_ns: int


class GrossInterestPayment(BaseModel):
    """Borrow interest and any protocol credit included in signed funding, in USD."""

    borrow_interest_paid: Decimal = Field(ge=0)
    borrow_interest_received: Decimal = Field(ge=0)
    quote_borrow_interest_paid: Decimal = Field(ge=0)
    quote_borrow_interest_received: Decimal = Field(ge=0)
    protocol_funding_credit: Decimal = Field(default=Decimal(0), ge=0)


class InterestPayment(BaseModel):
    """One market's interest flows on one sub-account for an epoch.

    Amounts are USD decimals: negative when the account paid, positive when it
    earned. Each rate is the market's rate for the epoch that its amount comes
    from, as a fraction (`0.0001` is 0.01%); the funding rate is positive when
    longs pay shorts, negative when shorts pay longs.
    """

    model_config = ConfigDict(populate_by_name=True)

    funding_amount: Decimal
    borrow_interest_amount: Decimal
    quote_borrow_interest_amount: Decimal
    funding_rate: Decimal
    borrow_rate: Decimal
    quote_borrow_rate: Decimal
    # Older receipts do not separate borrowing from lending or identify protocol credits.
    gross: GrossInterestPayment | None = None


class InterestEpochOccurred(BaseModel):
    """The clearing engine applied an interest epoch that moved this user's balances.

    `payments` is keyed by canonical asset index as a decimal string, then by
    sub-account index; only sub-accounts the epoch touched appear. Accounts the epoch left alone
    get no event.
    """

    model_config = ConfigDict(populate_by_name=True)

    user: str
    payments: dict[str, dict[int, InterestPayment]]
    timestamp_ns: int


class SyncBookCreated(BaseModel):
    """A sync book was made for this market maker on ``asset``.

    Sent once per new book, whether the market maker or an operator asked for it; not sent
    when the market maker already had one there. Delivery is best effort, like every
    account event: ``POST /sync_book/create`` for the market says whether a book exists.
    """

    model_config = ConfigDict(populate_by_name=True)

    user: str
    asset: str
    timestamp_ns: int


class WithdrawalRequested(BaseModel):
    """The clearing engine accepted a withdrawal request and locked its amount.

    ``withdrawal_nonce`` is the nonce the clearing engine resolved, also when the request
    omitted it; the withdrawal's later events carry the same ``chain_id`` and nonce.
    """

    user: str
    asset: str
    amount: str  # U256 in INVENTORY_DECIMALS (1e18).
    chain_id: ChainID
    withdrawal_nonce: int
    timestamp_ns: int


class WithdrawalApproved(BaseModel):
    """A checkpoint approved the withdrawal and the clearing engine leader signed it.

    Collect the signatures from ``GET /withdrawal/status/{user_id}``; each carries the expiry
    it can be executed on chain until.
    """

    user: str
    asset: str
    amount: str  # U256 in INVENTORY_DECIMALS (1e18).
    chain_id: ChainID
    withdrawal_nonce: int
    timestamp_ns: int


class TransferIntentQueued(BaseModel):
    """The clearing engine queued a transfer request instead of filling it at once.

    Its fills (``SubAccountAssetTransferred``) and its end (``TransferRemainderEnded``)
    carry the same source account and ``nonce``.
    """

    user: str
    source_sub_account_index: int
    target_sub_account_index: int
    asset: str
    amount: str  # U256, in the debited balance's units as signed.
    nonce: int
    progress: RedemptionProgress
    matures_at_ns: int
    timestamp_ns: int


class SubAccountCreated(BaseModel):
    """A transfer created this trading account; its transfer follows with the same nonce."""

    user: str
    sub_account_index: int
    kind: TradingAccountKind
    nonce: int
    timestamp_ns: int


class MultisigConfigChanged(BaseModel):
    """A request changed the account multisig config.

    ``change`` is ``"signer_added"`` or ``"config_replaced"``; ``config`` is the whole
    config after the change, and ``config_nonce`` increases with every change. The initial
    config a deposit installs emits no event.
    """

    user: str
    change: str
    config_nonce: int
    config: dict[str, Any]
    timestamp_ns: int


UserActivityEvent = (
    DepositLanded
    | WithdrawalCompleted
    | WithdrawalExpired
    | SettlementCompleted
    | PositionCleared
    | SubAccountAssetTransferred
    | TransferRemainderEnded
    | WithdrawalSignatureAvailable
    | MarginCallUpdated
    | InterestEpochOccurred
    | SyncBookCreated
    | WithdrawalRequested
    | WithdrawalApproved
    | TransferIntentQueued
    | SubAccountCreated
    | MultisigConfigChanged
)


_VARIANTS: dict[str, type[BaseModel]] = {
    "DepositLanded": DepositLanded,
    "WithdrawalCompleted": WithdrawalCompleted,
    "WithdrawalExpired": WithdrawalExpired,
    "SettlementCompleted": SettlementCompleted,
    "PositionCleared": PositionCleared,
    "SubAccountAssetTransferred": SubAccountAssetTransferred,
    "TransferRemainderEnded": TransferRemainderEnded,
    "WithdrawalSignatureAvailable": WithdrawalSignatureAvailable,
    "MarginCallUpdated": MarginCallUpdated,
    "InterestEpochOccurred": InterestEpochOccurred,
    "SyncBookCreated": SyncBookCreated,
    "WithdrawalRequested": WithdrawalRequested,
    "WithdrawalApproved": WithdrawalApproved,
    "TransferIntentQueued": TransferIntentQueued,
    "SubAccountCreated": SubAccountCreated,
    "MultisigConfigChanged": MultisigConfigChanged,
}


def parse_user_event(item: dict[str, Any]) -> UserActivityEvent:
    """Dispatch a `UserActivityEvent` JSON object into the right model.

    Wire shape: `{"DepositLanded": {...}}` (serde-default tagged-enum form).
    Returns the inner model. Raises ValueError on unknown / malformed input.
    """
    if not isinstance(item, dict) or len(item) != 1:
        raise ValueError(f"Invalid user activity event: {item!r}")
    (variant, payload) = next(iter(item.items()))
    cls = _VARIANTS.get(variant)
    if cls is None:
        raise ValueError(f"Unknown user activity event variant: {variant!r}")
    return cast(UserActivityEvent, cls.model_validate(payload))
