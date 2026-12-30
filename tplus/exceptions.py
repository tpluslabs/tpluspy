"""Structured exception hierarchy for OMS API errors.

The OMS returns errors in a standardised envelope::

    {
        "error": {
            "code": "INSUFFICIENT_MARGIN",
            "message": "Insufficient margin for order",
            "details": {"order_id": "abc123"},
            "retryable": false,
        }
    }

Each exception carries the parsed fields so callers can branch on ``code``,
inspect ``details``, or check ``retryable`` without parsing JSON themselves.
"""

import httpx


class BaseTplusException(Exception):
    """
    Base exception class.
    """


class InvalidOrderedBatchError(BaseTplusException, ValueError):
    """An ordered batch or its run settings, refused before anything is sent."""

    def __init__(self, message: str, order_id: str | None = None) -> None:
        super().__init__(message)
        self.order_id = order_id


class UnlistedUserError(BaseTplusException, ValueError):
    """A user this OMS does not list."""


class MissingBookSnapshotError(BaseTplusException):
    """A depth stream opened from the book snapshot sent a diff before any book snapshot."""

    def __init__(self, sequence_number: int) -> None:
        super().__init__(
            f"depth diff at sequence {sequence_number} arrived before any book snapshot: "
            "the service did not start the stream from the book snapshot"
        )
        self.sequence_number = sequence_number


class MalformedBookSnapshotError(BaseTplusException, ValueError):
    """A book snapshot frame on a depth stream lacks a field every book snapshot carries."""

    def __init__(self, missing: list[str]) -> None:
        super().__init__(f"book snapshot frame without {', '.join(missing)}")
        self.missing = missing


class UnreadableBalanceError(BaseTplusException, ValueError):
    """A balance the OMS returned without a usable value."""

    def __init__(self, message: str, asset_key: str) -> None:
        super().__init__(message)
        self.asset_key = asset_key


class UnreadableWithdrawalReplyError(BaseTplusException, ValueError):
    """An OMS reply that does not say whether the withdrawal exists."""

    def __init__(self, reply: object) -> None:
        super().__init__(
            f"Withdrawal outcome unknown: unreadable OMS reply {reply!r}. "
            "Check withdrawal status before retrying."
        )
        self.reply = reply


class MissingClientUserError(BaseTplusException):
    """
    Raised when a user is not specified in a client when required.
    """

    def __init__(self, context: str | None = None):
        message = "User required. Create client with a default user or specify user in request."
        if context is not None:
            message = f"{message}. Context: {context}"

        super().__init__(message)


class ScaleError(BaseTplusException, ValueError):
    """A whole-units amount that is not a ``Decimal`` or does not scale to integer units."""

    def __init__(self, field: str, value: object, message: str):
        self.field = field
        self.value = value
        super().__init__(message)


class InvalidPollInterval(BaseTplusException, ValueError):
    """A poll interval that is not a positive number of seconds."""

    def __init__(self, poll_interval: float):
        self.poll_interval = poll_interval
        super().__init__(f"poll_interval must be greater than 0 seconds, got {poll_interval}.")


class OmsError(httpx.HTTPStatusError):
    """Base class for OMS API errors with structured error response.

    Inherits from ``httpx.HTTPStatusError`` so existing ``except HTTPStatusError``
    blocks continue to work. The ``.response`` attribute is available for
    backward compatibility (carries the HTTP status code).
    """

    def __init__(
        self,
        code: str,
        message: str,
        status_code: int,
        details: dict | None = None,
        retryable: bool | None = None,
        *,
        response: httpx.Response | None = None,
    ):
        self.code = code
        self.message = message  # type: ignore[assignment]  # shadows HTTPStatusError.message
        self.status_code = status_code
        self.details = details
        self.retryable = retryable

        # Build a minimal response so .response.status_code works even when
        # constructed without a real response (e.g. in tests).
        if response is None:
            response = httpx.Response(status_code=status_code)
        super().__init__(f"[{code}] {message}", request=httpx.Request("GET", ""), response=response)


class OrderRejected(OmsError):
    """Order was rejected (create/replace/cancel)."""

    @property
    def order_id(self) -> str | None:
        return self.details.get("order_id") if self.details else None


class AuthError(OmsError):
    """Authentication/authorization failure."""

    pass


class SignerRegistryUnavailable(AuthError):
    pass


class RateLimitError(OmsError):
    """Rate limit exceeded."""

    pass


class NotFoundError(OmsError):
    """Resource not found."""

    pass


class ServerError(OmsError):
    """Server-side error (5xx)."""

    pass


class AssetDecimalsUnavailable(ServerError):
    """The clearing engine has not yet published decimals for the requested assets."""

    pass


# ---------------------------------------------------------------------------
# Code -> exception class mapping
# ---------------------------------------------------------------------------

# Prefixes / exact codes that map to each subclass.  Checked in order;
# first match wins.
_AUTH_CODES = frozenset(
    {
        "UNAUTHORIZED",
        "INVALID_SIGNATURE",
    }
)
_AUTH_PREFIXES = ("SIGNER_", "NONCE_")

# Statuses classified as an ``AuthError`` when the body carries no known code.
UNAUTHENTICATED_STATUS_CODES = frozenset({401, 403})

# The status of a refusal that logging in again can cure. See ``is_session_rejected``.
SESSION_REJECTED_STATUS = 401
# The codes the OMS and the MDS give that refusal.
_SESSION_REJECTED_CODES = frozenset(
    {"UNAUTHORIZED", "TOKEN_EXPIRED", "TOKEN_EVICTED", "TOKEN_REVOKED"}
)

_RATE_LIMIT_CODES = frozenset({"RATE_LIMITED"})

_NOT_FOUND_SUFFIXES = ("_NOT_FOUND",)

_SERVER_CODES = frozenset(
    {
        "INTERNAL_ERROR",
        "CE_COMMUNICATION_ERROR",
        "TIMEOUT",
        "TIMEOUT_UNKNOWN_STATE",
    }
)

_ORDER_PREFIXES = (
    "INSUFFICIENT_MARGIN",
    "INVALID_ORDER",
    "INVALID_SETTLEMENT_REQUEST",
    "SPOT_TRADE_REQUIRED",
    "TRIGGER_NOT_ALLOWED",
    "ORDER_REJECTED",
    "DUPLICATE_ORDER",
    "SELF_TRADE",
    "REDUCE_ONLY",
    "POST_ONLY",
    "FOK_",
    "IOC_",
    "MARKET_WARMING_UP",
    "MARKET_DEGRADED",
    "MARKET_CIRCUIT_BREAKER",
)


def is_unauthenticated_status(status_code: int) -> bool:
    return status_code in UNAUTHENTICATED_STATUS_CODES


def is_session_rejected(response: httpx.Response) -> bool:
    """Whether ``response`` refuses the session token itself, before the request ran.

    Only then can a new login help. The OMS and the MDS answer a missing or unknown
    token with ``401`` and the code ``UNAUTHORIZED``, an expired one with
    ``TOKEN_EXPIRED``, one evicted by the per-user token cap with
    ``TOKEN_EVICTED`` and one whose signing key was removed or lowered with
    ``TOKEN_REVOKED``; the last three fall back to ``UNAUTHORIZED`` once the service
    has forgotten why the token stopped working. The API gateway
    answers ``401`` ``GATEWAY_ROUTE_CHANGED`` when the user moved to another OMS,
    and states that the request was not executed. Every other refusal would be
    repeated with a new token: a ``403`` is a missing permission, and the other
    ``401`` codes are about the request's own signature.
    """
    if response.status_code != SESSION_REJECTED_STATUS:
        return False

    try:
        error = response.json()["error"]
        code = error["code"]
    except (ValueError, KeyError, TypeError):
        return False

    if code in _SESSION_REJECTED_CODES:
        return True

    details = error.get("details")
    return (
        code == "GATEWAY_ROUTE_CHANGED"
        and isinstance(details, dict)
        and details.get("request_executed") is False
    )


def _classify(code: str, status_code: int) -> type[OmsError]:
    """Return the most specific ``OmsError`` subclass for *code*."""
    if code == "SIGNER_REGISTRY_UNAVAILABLE":
        return SignerRegistryUnavailable
    if code == "ASSET_DECIMALS_UNAVAILABLE":
        return AssetDecimalsUnavailable
    if code in _AUTH_CODES or any(code.startswith(p) for p in _AUTH_PREFIXES):
        return AuthError
    if code in _RATE_LIMIT_CODES:
        return RateLimitError
    if any(code.endswith(s) for s in _NOT_FOUND_SUFFIXES):
        return NotFoundError
    if code in _SERVER_CODES:
        return ServerError
    if any(code.startswith(p) for p in _ORDER_PREFIXES):
        return OrderRejected
    # Fall back based on HTTP status code ranges
    if 500 <= status_code <= 599:
        return ServerError
    if status_code == 429:
        return RateLimitError
    if is_unauthenticated_status(status_code):
        return AuthError
    if status_code == 404:
        return NotFoundError
    # Default
    return OmsError


def from_flat_error(
    message: str,
    status_code: int,
    *,
    response: httpx.Response | None = None,
) -> OmsError:
    """Build an ``OmsError`` from a flat ``{"error": "<reason>"}`` body, classified by status."""
    cls = _classify("", status_code)
    return cls(code="UNKNOWN", message=message, status_code=status_code, response=response)


def from_error_body(
    body: dict,
    status_code: int,
    *,
    response: httpx.Response | None = None,
) -> OmsError:
    """Build an ``OmsError`` (or subclass) from a parsed error envelope.

    *body* is the **inner** ``error`` dict (i.e. ``response_json["error"]``).
    """
    code = body.get("code", "UNKNOWN")
    message = body.get("message", "")
    details = body.get("details")
    retryable = body.get("retryable")

    cls = _classify(code, status_code)
    return cls(
        code=code,
        message=message,
        status_code=status_code,
        details=details,
        retryable=retryable,
        response=response,
    )
