from decimal import Decimal

from tplus.constants import CLEARING_ENGINE_DECIMALS
from tplus.exceptions import ScaleError
from tplus.model.types import U64_MAX, U256_MAX


def to_inventory_decimals(amount: int, decimals: int, rounding: str) -> int:
    """
    Normalize from the given decimals to the T+ inventory decimals.
    """
    return convert_decimals(amount, decimals, CLEARING_ENGINE_DECIMALS, rounding)


def to_chain_decimals(amount: int, decimals: int, rounding: str) -> int:
    """
    Normalize from the T+ inventory decimals to the given decimals.
    """
    return convert_decimals(amount, CLEARING_ENGINE_DECIMALS, decimals, rounding)


def convert_decimals(amount: int, from_decimals: int, to_decimals: int, rounding: str) -> int:
    """
    Convert `amount` between units with different decimal places.
    Behaves like the Rust version: scales up or down depending on decimals,
    with optional round-down or ceiling division when scaling down.
    """
    round_value = rounding.lower()
    if round_value not in ("up", "down"):
        raise ValueError(f"Unknown rounding value '{round_value}'; expecting 'up' or 'down'.")

    if to_decimals > from_decimals:
        # Scale up: multiply
        exponent = to_decimals - from_decimals
        factor = 10**exponent
        return amount * factor

    elif to_decimals < from_decimals:
        # Scale down: divide
        exponent = from_decimals - to_decimals
        factor = 10**exponent
        if round_value == "down":
            return amount // factor
        # Ceiling division
        return (amount + factor - 1) // factor

    else:
        # Equal, no change
        return amount


def to_book_units(value: object, decimals: int, field: str, raw_method: str = "send_order") -> int:
    """A ``Decimal`` in whole units times ``10**decimals``."""
    if not isinstance(value, Decimal):
        raise ScaleError(
            field,
            value,
            f"{field} must be a Decimal in whole units; "
            f"to send book units, build the request and pass it to {raw_method}",
        )

    return _scale_whole_units(value, decimals, field, U64_MAX)


def to_inventory_units(value: object, field: str) -> int:
    """A ``Decimal`` in whole units times ``10**18``."""
    return _scale_whole_units(value, CLEARING_ENGINE_DECIMALS, field, U256_MAX)


def from_inventory_units(amount: int) -> Decimal:
    """An amount in inventory units as a ``Decimal`` in whole units."""
    return Decimal(f"{amount}E-{CLEARING_ENGINE_DECIMALS}")


def _scale_whole_units(value: object, decimals: int, field: str, max_units: int) -> int:
    """A ``Decimal`` in whole units times ``10**decimals``, refused unless whole and in range."""
    if not isinstance(value, Decimal):
        raise ScaleError(field, value, f"{field} must be a Decimal in whole units")

    scaled = _scale_exactly(value, decimals, max_units)
    if scaled is None:
        raise ScaleError(
            field, value, f"{field} {value} is not a whole number at {decimals} decimals"
        )

    if not 0 <= scaled <= max_units:
        raise ScaleError(
            field,
            value,
            f"{field} {value} does not fit u{max_units.bit_length()} at {decimals} decimals",
        )

    return scaled


def _scale_exactly(value: Decimal, decimals: int, max_units: int) -> int | None:
    """``value * 10**decimals`` in integer arithmetic, or ``None`` when it is not a whole number."""
    sign, digits, exponent = value.as_tuple()
    if not isinstance(exponent, int):
        return None

    mantissa = int("".join(f"{digit}" for digit in digits))
    if sign:
        mantissa = -mantissa

    shift = exponent + decimals
    if mantissa == 0 or shift == 0:
        return mantissa

    if shift > 0:
        # Capped: any nonzero mantissa past this shift is already out of range.
        return mantissa * 10 ** min(shift, len(f"{max_units}"))

    if -shift > len(digits):
        return None

    whole, remainder = divmod(mantissa, 10**-shift)
    return whole if remainder == 0 else None
