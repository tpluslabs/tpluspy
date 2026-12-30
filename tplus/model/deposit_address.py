from eth_pydantic_types import Address
from pydantic import BaseModel, Field

from tplus.model.types import NonNegativeInt

MAX_DEPOSIT_ADDRESS_INDEX = 2**32 - 1


class DepositAddress(BaseModel):
    """A deposit address the deposit sweeper watches for a user."""

    chain_id: int
    index: NonNegativeInt = Field(le=MAX_DEPOSIT_ADDRESS_INDEX)
    """Which of the user's deposit addresses this is, counted from 0."""
    address: Address
    factory: Address | None
    """The factory whose ``addressOf(user, index)`` it is, null if the sweeper does not sweep it."""
    retired: bool
    """No longer handed out, though deposits sent to it are still swept and credited."""
