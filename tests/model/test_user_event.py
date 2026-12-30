from decimal import Decimal

import pytest

from tplus.model.user_event import (
    DepositLanded,
    InterestEpochOccurred,
    SettlementCompleted,
    SyncBookCreated,
    parse_user_event,
)


def test_parse_settlement_completed():
    """Any settlement that lands arrives as a tagged SettlementCompleted."""
    event = parse_user_event(
        {
            "SettlementCompleted": {
                "user": "ab" * 32,
                "sub_account_index": 0,
                "settler": "cd" * 32,
                "mode": "spot",
                "asset_in": "0",
                "amount_in": "100000000000000000000",
                "asset_out": "1",
                "amount_out": "1000000000000000000",
                "chain_id": "000000000000000001",
                "settlement_nonce": 4,
                "fee_collected": "25000000000000000",
                "fee_returned": "5000000000000000",
                "timestamp_ns": 1,
            }
        }
    )
    assert isinstance(event, SettlementCompleted)
    assert event.amount_in == "100000000000000000000"
    assert event.settlement_nonce == 4
    assert event.fee_collected == "25000000000000000"
    assert event.fee_returned == "5000000000000000"


class TestParseUserEvent:
    def test_interest_epoch(self):
        """
        Shows the nested payments map keeps its market and sub-account keys and
        that signed amounts arrive as decimals.
        """
        raw = {
            "InterestEpochOccurred": {
                "user": "ab" * 32,
                "payments": {
                    "1": {
                        "1": {
                            "funding_amount": "-12.5",
                            "borrow_interest_amount": "0",
                            "quote_borrow_interest_amount": "0.75",
                            "funding_rate": "0.0001",
                            "borrow_rate": "0.00002",
                            "quote_borrow_rate": "0.00003",
                        }
                    }
                },
                "timestamp_ns": 1_777_920_000_000_000_000,
            }
        }
        event = parse_user_event(raw)
        assert isinstance(event, InterestEpochOccurred)
        payment = event.payments["1"][1]
        assert payment.gross is None
        assert payment.funding_amount == Decimal("-12.5")
        assert payment.quote_borrow_interest_amount == Decimal("0.75")
        assert payment.funding_rate == Decimal("0.0001")
        assert payment.borrow_rate == Decimal("0.00002")
        assert payment.quote_borrow_rate == Decimal("0.00003")
        assert event.timestamp_ns == 1_777_920_000_000_000_000

    def test_deposit_landed(self):
        raw = {
            "DepositLanded": {
                "user": "ab" * 32,
                "asset": "01" * 32 + "@000000000000000001",
                "amount": "1500000000000000000",
                "chain_id": "000000000000000001",
                "deposit_nonce": 42,
                "timestamp_ns": 7,
            }
        }
        event = parse_user_event(raw)
        assert isinstance(event, DepositLanded)
        assert event.amount == "1500000000000000000"

    def test_sync_book_created(self):
        raw = {
            "SyncBookCreated": {
                "user": "ab" * 32,
                "asset": "200",
                "timestamp_ns": 1_789_516_800_000_000_000,
            }
        }
        event = parse_user_event(raw)
        assert isinstance(event, SyncBookCreated)
        assert event.user == "ab" * 32
        assert event.asset == "200"
        assert event.timestamp_ns == 1_789_516_800_000_000_000

    def test_unknown_variant(self):
        with pytest.raises(ValueError, match="Unknown user activity event variant"):
            parse_user_event({"Nope": {}})


@pytest.mark.parametrize("reason", ["Cancelled", {"Unsafe": {"error": "insolvent"}}])
def test_remainder_termination_decodes(reason):
    from tplus.model.user_event import TransferRemainderEnded

    event = parse_user_event(
        {
            "TransferRemainderEnded": {
                "user": "ab" * 32,
                "source_sub_account_index": 2,
                "token": "token",
                "nonce": 3,
                "progress": {"filled_principal": "4", "remaining_principal": "6"},
                "reason": reason,
                "timestamp_ns": 10,
            }
        }
    )
    assert isinstance(event, TransferRemainderEnded)
    assert event.progress.filled_principal == "4"
    assert event.reason == reason


def test_sub_account_asset_transferred_per_fill_payload():
    from tplus.model.user_event import SubAccountAssetTransferred

    event = parse_user_event(
        {
            "SubAccountAssetTransferred": {
                "user": "ab" * 32,
                "source_sub_account_index": 1,
                "target_sub_account_index": 0,
                "nonce": 3,
                "debited": {"Canonical": {"asset": 2, "amount": "4"}},
                "credited": {"Token": {"asset": "token", "amount": "8"}},
                "redemption": {"filled_principal": "4", "remaining_principal": "6"},
                "timestamp_ns": 10,
            }
        }
    )
    assert isinstance(event, SubAccountAssetTransferred)
    assert event.credited["Token"]["amount"] == "8"
    assert event.redemption is not None
    assert event.redemption.remaining_principal == "6"


def test_withdrawal_expired_decodes():
    from tplus.model.user_event import WithdrawalExpired

    event = parse_user_event(
        {
            "WithdrawalExpired": {
                "user": "ab" * 32,
                "asset": "01" * 32 + "@000000000000000001",
                "amount": "10",
                "chain_id": "000000000000000001",
                "withdrawal_nonce": 3,
                "timestamp_ns": 10,
            }
        }
    )
    assert isinstance(event, WithdrawalExpired)
    assert event.amount == "10"
    assert event.withdrawal_nonce == 3


def test_signature_hint_decodes():
    from tplus.model.user_event import WithdrawalSignatureAvailable

    event = parse_user_event(
        {
            "WithdrawalSignatureAvailable": {
                "user": "ab" * 32,
                "asset": "11" * 32,
                "amount": "10",
                "chain_id": "000000000000000001",
                "withdrawal_nonce": 3,
                "valid_until_secs": 123,
                "timestamp_ns": 10,
            }
        }
    )
    assert isinstance(event, WithdrawalSignatureAvailable)
    assert event.asset == "11" * 32
    assert event.withdrawal_nonce == 3
    payload = event.model_dump()
    payload["asset"] = "not-an-address"
    with pytest.raises(ValueError):
        parse_user_event({"WithdrawalSignatureAvailable": payload})


def test_gross_interest_payments_keep_opposing_flows_and_legacy_absence():
    import json
    from pathlib import Path

    fixture = Path(__file__).parents[1] / "fixtures" / "mds-user-activities.json"
    epoch = next(v for v in json.loads(fixture.read_text()) if "InterestEpochOccurred" in v)
    event = parse_user_event(epoch)
    assert isinstance(event, InterestEpochOccurred)
    payment = event.payments["7"][1]
    gross = payment.gross
    assert gross is not None
    assert payment.funding_amount == Decimal("-12.5")
    assert gross.protocol_funding_credit == Decimal("2.5")
    assert payment.funding_amount - gross.protocol_funding_credit == Decimal("-15")
    assert payment.borrow_interest_amount == (
        gross.borrow_interest_received - gross.borrow_interest_paid
    )
    assert payment.quote_borrow_interest_amount == (
        gross.quote_borrow_interest_received - gross.quote_borrow_interest_paid
    )
    assert event.payments["7"][2].gross is None
    tiny = event.payments["9"][1]
    assert tiny.funding_amount == Decimal("0.000000000000000001")
    assert tiny.gross is not None
    assert tiny.gross.protocol_funding_credit == 0
    assert tiny.gross.borrow_interest_paid == tiny.gross.borrow_interest_received == 1


def test_parse_account_request_events_from_the_shared_fixture():
    """Every account request kind that the history feed and the stream carry parses."""
    import json
    from pathlib import Path

    from tplus.model.user_event import (
        MultisigConfigChanged,
        SubAccountCreated,
        TransferIntentQueued,
        WithdrawalApproved,
    )

    fixture = Path(__file__).parents[1] / "fixtures" / "mds-user-activities.json"
    kinds = {
        "WithdrawalRequested",
        "WithdrawalApproved",
        "TransferIntentQueued",
        "SubAccountCreated",
        "MultisigConfigChanged",
    }
    parsed = {
        variant: parse_user_event(item)
        for item in json.loads(fixture.read_text())
        if (variant := next(iter(item))) in kinds
    }
    assert {variant: type(event).__name__ for variant, event in parsed.items()} == {
        kind: kind for kind in kinds
    }
    # The asserts on the type narrow the union for mypy.
    approved = parsed["WithdrawalApproved"]
    assert isinstance(approved, WithdrawalApproved) and approved.withdrawal_nonce == 14
    queued = parsed["TransferIntentQueued"]
    assert isinstance(queued, TransferIntentQueued)
    assert queued.nonce == 15 and queued.progress.remaining_principal == "10"
    created = parsed["SubAccountCreated"]
    assert isinstance(created, SubAccountCreated)
    assert created.kind == {"Isolated": {"asset": 7}}
    changed = parsed["MultisigConfigChanged"]
    assert isinstance(changed, MultisigConfigChanged)
    assert changed.change == "signer_added" and changed.config_nonce == 3
