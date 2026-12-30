from typing import Any

from eth_pydantic_types import HexBytes
from pydantic import BaseModel, field_validator

from tplus.model.asset_identifier import Address32
from tplus.model.conversion import ConversionInfo
from tplus.model.settlement import SettlementMode
from tplus.model.types import ChainID, UserPublicKey


class InnerApproval(BaseModel):
    nonce: int
    signature: HexBytes


class SettlementApproval(BaseModel):
    inner: InnerApproval
    expiry: int

    chain_id: ChainID
    """The chain the signature is for."""

    vault: Address32
    """The deposit contract on ``chain_id`` that checks this approval, as a 32-byte address."""

    tplus_user: UserPublicKey
    """The user whose tokens the settlement moves."""

    sub_account_index: int
    """The sub-account the approval binds."""

    settler: UserPublicKey
    """The settler the approval binds: the request's settler, or ``tplus_user`` when it named
    none."""

    mode: SettlementMode
    """The settlement mode the approval binds."""

    asset_in: Address32
    """The token entering the deposit contract."""

    asset_out: Address32
    """The token leaving the deposit contract."""

    amount_in: int
    """The chain amount the vault takes in."""

    amount_out: int
    """The chain amount the vault sends out."""

    conversion: ConversionInfo
    """What the token-out leg became under the rate this approval was signed at."""

    reserved_fee: int | None = None
    """The rebalancing fee the settlement holds off the lock owner's balance until its
    payout, in canonical units of the outgoing asset at 1e18; the payout collects at most
    this and returns the rest. ``None`` when it reserved nothing."""


class WithdrawalApproval(BaseModel):
    """One clearing engine's approval of a withdrawal and the chain amount it pays out."""

    inner: InnerApproval
    expiry: int
    """Signature expiry, in unix seconds."""

    chain_id: ChainID
    """The chain the signature is for."""

    epoch_hash: HexBytes
    """The checkpoint epoch hash the approval is tied to."""

    amount: int
    """The chain amount the vault pays out."""

    conversion: ConversionInfo
    """What the debited canonical amount became under the rate this approval was signed at."""

    @field_validator("epoch_hash", mode="before")
    @classmethod
    def validate_epoch_hash(cls, value: Any) -> Any:
        # The clearing engine serializes the hash as a list of 32 byte values.
        if isinstance(value, list):
            return bytes(value)

        return value
