import pytest

from tplus.model.protocol_values import (
    AdmissionPreviewError,
    ProtocolValuesFrame,
    admission_preview,
)

TOKEN = f"a0b86991c6218b36c1d19d4a2e9eb0ce3606eb48{'0' * 24}@0000000000000001"
NOW = 1_000


def frame(
    reward_haircut: int = 0, reward_balance: str = "100", kind: str = "snapshot", **token
) -> ProtocolValuesFrame:
    """Anchor 1,000 over 600 ingested: a deficit of 400. Total room 5,000, hourly 2,000."""
    row = {
        "asset_index": 3,
        "vault": "0xvault@1",
        "admission_cap": "10000",
        "admission_cap_1hr": "2500",
        "one_hour_admissions": "500",
        "min_weight": None,
        "anchor": "1000",
        "ingested": "600",
        "approved_outflows": "0",
        "available": "600",
        "admitted_balance": "4000",
        "locked_admitted_balance": "1000",
        "canonical_per_representation": "1000000000000000000",
    } | token
    return ProtocolValuesFrame.model_validate(
        {
            "kind": kind,
            "stream_id": "feed",
            "sequence": 1,
            "previous_sequence": None,
            "ce_view": 7,
            "timestamp_ns": 900,
            "state_timestamp_ns": 800,
            "valid_until_ns": 2_000,
            "assets": {
                "3": {
                    "total_collateralized": "0",
                    "total_trading_spot": "0",
                    "spot_margin_exposure": "0",
                    "spot_oi": "0",
                    "total_oi": "0",
                    "long_oi": "0",
                    "short_oi": "0",
                    "quote_credits": "0",
                    "quote_liabilities": "0",
                    "total_oi_notional": "0",
                    "reward_haircut": reward_haircut,
                    "reward_balance": reward_balance,
                }
            },
            "tokens": {TOKEN: row},
            "netting_offset_usage": {},
            "risk_parameters": {},
            "deficit_value_divisor": 40,
            "reward_haircut_scale": 1_000_000,
            "rebalancing_fee_account": None,
        }
    )


def test_closing_the_deficit_earns_its_full_value():
    got = admission_preview(frame(), TOKEN, 400, NOW)
    assert (got.total_headroom, got.hourly_headroom, got.headroom) == (5_000, 2_000, 2_000)
    assert got.deficit == 400
    assert got.admitted
    assert got.canonical_amount == 400
    assert got.reward == 4
    assert (got.asset_index, got.ce_view, got.state_timestamp_ns, got.valid_until_ns) == (
        3,
        7,
        800,
        2_000,
    )


def test_only_the_deficit_is_rewarded():
    # (400² − 200²) / 40,000 = 3. Closing the rest adds only 1.
    assert admission_preview(frame(), TOKEN, 200, NOW).reward == 3
    assert admission_preview(frame(), TOKEN, 1_000, NOW).reward == 4


def test_the_haircut_and_the_reward_balance_cap_the_reward():
    assert admission_preview(frame(reward_haircut=500_000), TOKEN, 400, NOW).reward == 2
    assert admission_preview(frame(500_000, "1"), TOKEN, 400, NOW).reward == 1


def test_an_amount_above_either_headroom_is_refused_whole():
    hourly = admission_preview(frame(), TOKEN, 2_001, NOW)
    assert not hourly.admitted
    assert hourly.reward == 0

    total = admission_preview(frame(admission_cap="4500"), TOKEN, 400, NOW)
    assert total.total_headroom == 0
    assert not total.admitted
    assert total.reward == 0


def test_no_anchor_means_no_reward():
    got = admission_preview(frame(anchor=None), TOKEN, 400, NOW)
    assert got.deficit == 0
    assert got.admitted
    assert got.reward == 0


def test_an_amount_converting_to_no_canonical_unit_is_refused():
    half = frame(canonical_per_representation=str(10**18 // 2))
    atom = admission_preview(half, TOKEN, 1, NOW)
    assert atom.canonical_amount == 0
    assert not atom.admitted
    assert atom.reward == 0

    two_atoms = admission_preview(half, TOKEN, 2, NOW)
    assert two_atoms.canonical_amount == 1
    assert two_atoms.admitted


@pytest.mark.parametrize("amount", [0, -1, 0.5, 400.0, True])
def test_an_amount_that_is_not_a_positive_integer_is_an_error(amount):
    with pytest.raises(AdmissionPreviewError, match="not a positive integer"):
        admission_preview(frame(), TOKEN, amount, NOW)


@pytest.mark.parametrize(
    ("observation", "token", "now_ns", "message"),
    [
        (frame(), TOKEN, 2_001, "expired"),
        (frame(), "0xother@1", NOW, "no token"),
        (frame(kind="unavailable"), TOKEN, NOW, "unavailable"),
        (frame(ingested=None), TOKEN, NOW, "no ingested"),
    ],
)
def test_an_unusable_observation_is_an_error(observation, token, now_ns, message):
    with pytest.raises(AdmissionPreviewError, match=message):
        admission_preview(observation, token, 400, now_ns)
