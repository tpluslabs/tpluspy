from enum import Enum

from tplus.exceptions import BaseTplusException


class ContractNotExists(Exception):
    """
    The contract was not deployed to this network.
    """


class BackendNotAvailable(Exception):
    """
    No EVM backend available. Install ``tpluspy[evm]`` or ``tpluspy[evm-ape]``.
    """


class ContractLogicError(Exception):
    """
    A contract call/transaction reverted.

    ``message`` carries the revert string or, for custom errors, the 4-byte
    selector (e.g. ``"0x7939f424"``).
    """

    def __init__(self, message: str = "", *, data: str | None = None):
        self.message = message
        self.data = data
        super().__init__(message)


class SettlementError(Exception):
    """
    Raised when the clearing engine returns a settlement error.
    """


class SettlementApprovalTimeout(Exception):
    """
    Raised when waiting for a settlement approval times out.
    """

    def __init__(self, timeout: int, expected_nonce: int):
        self.timeout = timeout
        self.expected_nonce = expected_nonce
        message = (
            f"Settlement approval timeout after {timeout}s. Expected nonce: {expected_nonce}. "
            "Check server logs. Possible issues: "
            "1. Do you have a client running? e.g. arbitrum-client or threshold-client. "
            "2. Are you using a settler that is approved on the vault? "
            "3. Your settler account does not have enough credits in the CE."
        )
        super().__init__(message)


class DepositAddressErrorCode(str, Enum):
    """Why the chain refuses a deposit address."""

    FACTORY_NOT_APPROVED = "DEPOSIT_FACTORY_NOT_APPROVED"
    FACTORY_VAULT_MISMATCH = "DEPOSIT_FACTORY_VAULT_MISMATCH"
    ADDRESS_MISMATCH = "DEPOSIT_ADDRESS_MISMATCH"
    BETA_GATE_BLOCKED = "DEPOSIT_BETA_GATE_BLOCKED"


class DepositAddressWrongChainError(BaseTplusException, ValueError):
    """A deposit address on another chain than the manager's provider."""

    def __init__(self, provider_chain_id: int, chain_id: int):
        self.provider_chain_id = provider_chain_id
        self.chain_id = chain_id
        super().__init__(
            f"Manager is on chain {provider_chain_id}, not the deposit address's chain {chain_id}"
        )


class DepositAddressNoFactoryError(BaseTplusException, ValueError):
    """A deposit address with no factory to verify it against."""

    def __init__(self, address: str):
        self.address = address
        super().__init__(f"Deposit address {address} has no factory, so it cannot be verified")


class DepositAddressError(BaseTplusException):
    """The chain's refusal of a deposit address."""

    def __init__(self, code: DepositAddressErrorCode, message: str):
        self.code = code
        self.message = message
        super().__init__(f"{code.value}: {message}")
