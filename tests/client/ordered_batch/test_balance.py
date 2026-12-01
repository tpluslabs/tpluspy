import pytest

from tplus.client.ordered_batch.balance import find_asset_index, read_balance
from tplus.exceptions import UnreadableBalanceError

ONE_INVENTORY_UNIT = 10**18


@pytest.fixture(scope="session")
def build_registry(usd_token_asset):
    def build(listings: dict[str, str]) -> dict[str, dict[str, dict]]:
        return {
            asset_index: {f"{usd_token_asset}": {"admission_cap": admission_cap}}
            for asset_index, admission_cap in listings.items()
        }

    return build


@pytest.mark.parametrize(
    ("listings", "expected"),
    [
        pytest.param({"2": "1", "3": "9"}, "3", id="highest-cap"),
        pytest.param({"10": "9", "2": "9"}, "2", id="tie-lowest-index"),
        pytest.param({"10": "9", "2": "1"}, "10", id="numeric-not-lexical"),
        pytest.param({}, None, id="unlisted"),
    ],
)
def test_find_asset_index_picks_the_clearing_engine_index(
    build_registry, usd_token_asset, listings, expected
):
    assert find_asset_index(build_registry(listings), usd_token_asset) == expected


def test_find_asset_index_refuses_an_unreadable_cap(build_registry, usd_token_asset):
    with pytest.raises(ValueError, match="lots"):
        find_asset_index(build_registry({"2": "lots"}), usd_token_asset)


@pytest.mark.parametrize(
    ("asset_key", "rendered_balance", "expected"),
    [
        pytest.param("1", "7.5", 0, id="unlisted"),
        pytest.param("0", "7.5", 15 * ONE_INVENTORY_UNIT // 2, id="decimal"),
        pytest.param("0", "1E+2", 100 * ONE_INVENTORY_UNIT, id="exponent"),
        pytest.param("0", "0.0000000000000000019", 1, id="sub-precision"),
    ],
)
def test_read_balance_in_inventory_units(asset_key, rendered_balance, expected):
    assert read_balance({"0": rendered_balance}, asset_key) == expected


@pytest.mark.parametrize(
    ("rendered_balance", "reason"),
    [
        pytest.param(None, "no value", id="null"),
        pytest.param("-1", "negative", id="negative"),
        pytest.param("lots", "unreadable", id="unreadable"),
    ],
)
def test_read_balance_refuses_an_unusable_value(rendered_balance, reason):
    with pytest.raises(UnreadableBalanceError, match=reason):
        read_balance({"0": rendered_balance}, "0")
