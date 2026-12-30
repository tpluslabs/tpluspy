from tplus.model.protocol_values import ProtocolValuesFrame
from tplus.model.stream import StreamEvent

TOKEN = f"82af49447d8a07e3bd95bd0d56f35241523fbab1{'0' * 24}@00000000000000a4b1"


def test_a_protocol_values_event_parses_its_rows_and_keeps_removed_ones():
    event = StreamEvent(
        channel="protocol-values",
        data={
            "kind": "diff",
            "stream_id": "7-1",
            "sequence": 5,
            "previous_sequence": 4,
            "ce_view": 3,
            "timestamp_ns": 10,
            "state_timestamp_ns": 9,
            "valid_until_ns": 20,
            "assets": {
                "0": {
                    "total_collateralized": "5",
                    "total_trading_spot": "6",
                    "spot_margin_exposure": "-1",
                    "spot_oi": "1",
                    "total_oi": "2",
                    "long_oi": "2",
                    "short_oi": "1",
                    "quote_credits": "0",
                    "quote_liabilities": "0",
                    "total_oi_notional": None,
                    "reward_haircut": 250000,
                    "reward_balance": "4",
                },
                "2": None,
            },
            "tokens": {
                TOKEN: {
                    "asset_index": 0,
                    "vault": None,
                    "admission_cap": "100",
                    "admission_cap_1hr": "10",
                    "one_hour_admissions": "3",
                    "min_weight": None,
                    "anchor": None,
                    "ingested": None,
                    "approved_outflows": None,
                    "available": None,
                    "admitted_balance": "8",
                    "locked_admitted_balance": "0",
                    "canonical_per_representation": "1000000000000000000",
                }
            },
            "netting_offset_usage": {"1": "12"},
            "risk_parameters": {"2": None},
            "deficit_value_divisor": 1000000,
            "reward_haircut_scale": 1000000,
            "rebalancing_fee_account": None,
        },
    )

    frame = event.parse()

    assert isinstance(frame, ProtocolValuesFrame)
    assert frame.kind == "diff"
    assert frame.previous_sequence == 4
    asset = frame.assets["0"]
    assert asset is not None
    assert asset.spot_margin_exposure == -1
    assert frame.assets["2"] is None
    token = frame.tokens[TOKEN]
    assert token is not None
    assert token.one_hour_admissions == 3
    assert token.canonical_per_representation == 10**18
    assert frame.netting_offset_usage["1"] == 12
