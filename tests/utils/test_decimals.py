from decimal import Context, Decimal, localcontext

import pytest

from tplus.constants import CLEARING_ENGINE_DECIMALS
from tplus.exceptions import ScaleError
from tplus.model.types import U64_MAX, U256_MAX
from tplus.utils.decimals import (
    convert_decimals,
    from_inventory_units,
    to_book_units,
    to_chain_decimals,
    to_inventory_decimals,
    to_inventory_units,
)


def test_normalize_decimals_equal():
    assert convert_decimals(12345, 6, 6, "down") == 12345


def test_normalize_decimals_scale_up():
    # from 6 decimals to 18 decimals
    amount = 12345
    result = convert_decimals(amount, 6, 18, "down")
    assert result == amount * 10**12


def test_normalize_decimals_scale_down_round_down():
    # from 18 decimals to 6 decimals, round down
    amount = 123456789000000000000  # 123.456789 tokens at 18 decimals
    result = convert_decimals(amount, 18, 6, "down")
    assert result == amount // 10**12


def test_normalize_decimals_scale_down_round_up():
    # from 18 decimals to 6 decimals, round up
    amount = 123456789000000000001  # just slightly above
    result = convert_decimals(amount, 18, 6, "up")
    expected = (amount + (10**12 - 1)) // 10**12
    assert result == expected
    # Verify it's strictly greater than floor division
    assert result == amount // 10**12 + 1


def test_normalize_to_inventory_matches_manual():
    amount = 1000
    decimals = 6
    result = to_inventory_decimals(amount, decimals, "down")
    expected = convert_decimals(amount, decimals, CLEARING_ENGINE_DECIMALS, "down")
    assert result == expected


def test_normalize_from_inventory_matches_manual():
    amount = 10**18  # 1.0 in 18-decimal units
    decimals = 6
    result = to_chain_decimals(amount, decimals, "down")
    expected = convert_decimals(amount, CLEARING_ENGINE_DECIMALS, decimals, "down")
    assert result == expected


@pytest.mark.parametrize("rounding", ["down", "up"])
def test_roundtrip_invertible(rounding):
    """
    Converting to inventory and back should give the same result
    if decimals <= INVENTORY_DECIMALS and round_down=True.
    """
    amount = 987654321
    decimals = 6
    to_inventory = to_inventory_decimals(amount, decimals, rounding)
    back = to_chain_decimals(to_inventory, decimals, rounding)

    if rounding == "down":
        assert back == amount
    else:
        # Rounding up can overshoot slightly
        assert back >= amount


@pytest.mark.parametrize(
    ("value", "decimals", "expected"),
    [
        pytest.param(Decimal("105400.25"), 2, 10_540_025, id="positive-decimals"),
        pytest.param(Decimal("5000"), -3, 5, id="negative-decimals"),
        pytest.param(Decimal("7"), 0, 7, id="zero-decimals"),
        pytest.param(Decimal("0"), 18, 0, id="zero-value"),
        pytest.param(Decimal("1.500"), 3, 1_500, id="trailing-zeros-at-scale"),
        pytest.param(Decimal("1.50000"), 3, 1_500, id="trailing-zeros-past-scale"),
        pytest.param(Decimal("1E+3"), -3, 1, id="exponent-notation"),
        pytest.param(Decimal("1E-18"), 18, 1, id="smallest-unit-at-18"),
        pytest.param(Decimal(U64_MAX), 0, U64_MAX, id="u64-max"),
    ],
)
def test_to_book_units_scales_by_decimals(value, decimals, expected):
    assert to_book_units(value, decimals, "quantity") == expected


@pytest.mark.parametrize(
    ("value", "decimals", "error_match"),
    [
        pytest.param(Decimal("0.155"), 2, "not a whole number", id="fraction-left-over"),
        pytest.param(Decimal("5500"), -3, "not a whole number", id="fraction-at-negative-decimals"),
        pytest.param(Decimal(U64_MAX + 1), 0, "does not fit u64", id="one-past-u64-max"),
        pytest.param(Decimal("-1"), 0, "does not fit u64", id="negative-value"),
        pytest.param(Decimal("NaN"), 2, "not a whole number", id="nan"),
        pytest.param(Decimal("Infinity"), 2, "not a whole number", id="infinity"),
        pytest.param(Decimal("sNaN"), 2, "not a whole number", id="signaling-nan"),
        pytest.param(
            Decimal("1.0000000000000000000000000001"),
            0,
            "not a whole number",
            id="fraction-past-default-precision",
        ),
        pytest.param(Decimal("1E-999999999"), 0, "not a whole number", id="tiny-exponent"),
        pytest.param(Decimal("1E+999999999"), 0, "does not fit u64", id="huge-exponent"),
    ],
)
def test_to_book_units_refuses_unscalable_values(value, decimals, error_match):
    with pytest.raises(ScaleError, match=error_match) as error:
        to_book_units(value, decimals, "quantity")

    assert error.value.field == "quantity"


def test_to_book_units_refuses_fraction_under_low_caller_precision():
    with localcontext(Context(prec=6)), pytest.raises(ScaleError, match="not a whole number"):
        to_book_units(Decimal("105400.255"), 2, "price")


@pytest.mark.parametrize("decimals", range(-6, 19))
def test_to_book_units_round_trips_every_unit_count(decimals):
    for units in (0, 1, 9, 10, 123_456_789, U64_MAX):
        assert to_book_units(Decimal(units).scaleb(-decimals), decimals, "quantity") == units


def test_to_inventory_units_round_trips_from_inventory_units():
    for units in (0, 1, 15 * 10**17, 123_456_789 * 10**30, U256_MAX):
        assert to_inventory_units(from_inventory_units(units), "amount") == units


@pytest.mark.parametrize(
    ("value", "error_match"),
    (
        pytest.param(10**18, "must be a Decimal in whole units$", id="int"),
        pytest.param(Decimal(f"{U256_MAX + 1}E-18"), "does not fit u256", id="past-u256-max"),
    ),
)
def test_to_inventory_units_refuses_unscalable_values(value, error_match):
    with pytest.raises(ScaleError, match=error_match) as error:
        to_inventory_units(value, "amount")

    assert error.value.field == "amount"
