import pytest
from cryptography.exceptions import InvalidSignature

from tplus.model.settlement import (
    InnerSettlementRequest,
    SettlementMode,
    TxSettlementRequest,
)

CHAIN_ID = "0x000000000000aa36a7"


class TestInnerSettlementRequest:
    def test_from_raw(
        self,
        user,
        example_token,
        example_token_address32,
        example_usd_token,
        example_usd_token_address32,
    ):
        request = InnerSettlementRequest.from_raw(
            example_usd_token,
            100,
            6,
            example_token,
            100,
            18,
            user.public_key,
            CHAIN_ID,
            0,
            7,
            mode=SettlementMode.MARGIN,
        )
        assert request.asset_in == example_usd_token_address32
        assert request.amount_in == 100_000_000_000_000  # normalized
        assert request.asset_out == example_token_address32
        assert request.amount_out == 100
        assert request.chain_id == CHAIN_ID
        assert request.nonce == 7

    def test_from_raw_with_expires_at(self, user, example_token, example_usd_token):
        request = InnerSettlementRequest.from_raw(
            example_usd_token,
            100,
            6,
            example_token,
            100,
            18,
            user.public_key,
            CHAIN_ID,
            0,
            7,
            mode=SettlementMode.MARGIN,
            expires_at=1_700_000_000_000_000_000,
        )
        assert request.expires_at == 1_700_000_000_000_000_000
        assert request.settler == user.public_key

    def test_from_raw_with_max_fee(self, user, example_token, example_usd_token):
        request = InnerSettlementRequest.from_raw(
            example_usd_token,
            100,
            6,
            example_token,
            100,
            18,
            user.public_key,
            CHAIN_ID,
            0,
            7,
            max_fee=25,
        )
        assert request.max_fee == 25  # canonical units, not normalized


class TestTxSettlementRequest:
    @pytest.fixture(scope="session")
    def settlement(self, user, example_token, example_usd_token):
        return {
            "tplus_user": user.public_key,
            "sub_account_index": 0,
            "settler": user.public_key,
            **get_base_settlement_data(example_token, example_usd_token),
            "chain_id": CHAIN_ID,
            "nonce": 7,
        }

    def test_signing_payload(
        self, settlement, user, example_token_address32, example_usd_token_address32
    ):
        """
        Show we serialize to the JSON the clearing-engine expects.
        """
        settlement = TxSettlementRequest(inner=settlement, signature=[])
        actual = settlement.signing_payload()
        expected = f'{{"tplus_user":"{user.public_key}","sub_account_index":0,"settler":"{user.public_key}","mode":"margin","asset_in":"{example_token_address32}","amount_in":"11478827000000000000","asset_out":"{example_usd_token_address32}","amount_out":"2500000000000000","chain_id":"000000000000aa36a7","nonce":7,"expires_at":null,"max_fee":null,"protocol_version":3}}'
        assert actual == expected

        # Show it is the same as the inner version.
        actual = settlement.inner.signing_payload()
        assert actual == expected

    def test_bounded_signing_payload(
        self, settlement, user, example_token_address32, example_usd_token_address32
    ):
        """
        Version 3 signs the fee bound as the decimal string the wire carries.
        """
        inner = InnerSettlementRequest.model_validate({**settlement, "max_fee": 25})
        actual = TxSettlementRequest(inner=inner, signature=[]).signing_payload()
        expected = f'{{"tplus_user":"{user.public_key}","sub_account_index":0,"settler":"{user.public_key}","mode":"margin","asset_in":"{example_token_address32}","amount_in":"11478827000000000000","asset_out":"{example_usd_token_address32}","amount_out":"2500000000000000","chain_id":"000000000000aa36a7","nonce":7,"expires_at":null,"max_fee":"25","protocol_version":3}}'
        assert actual == expected

    def test_version_two_signing_payload(
        self, settlement, user, example_token_address32, example_usd_token_address32
    ):
        """
        Version 2 signs the layout without the bound, and cannot carry one.
        """
        inner = InnerSettlementRequest.model_validate({**settlement, "protocol_version": 2})
        actual = TxSettlementRequest(inner=inner, signature=[]).signing_payload()
        expected = f'{{"tplus_user":"{user.public_key}","sub_account_index":0,"settler":"{user.public_key}","mode":"margin","asset_in":"{example_token_address32}","amount_in":"11478827000000000000","asset_out":"{example_usd_token_address32}","amount_out":"2500000000000000","chain_id":"000000000000aa36a7","nonce":7,"expires_at":null,"protocol_version":2}}'
        assert actual == expected

        bounded = InnerSettlementRequest.model_validate(
            {**settlement, "protocol_version": 2, "max_fee": 25}
        )
        with pytest.raises(ValueError, match="protocol version 3"):
            bounded.signing_payload()

    def test_legacy_signing_payload(
        self, settlement, user, example_token_address32, example_usd_token_address32
    ):
        """
        Version 1 is what clients predating ``protocol_version`` signed: ``mm_pubkey``
        (since removed) serialized as null, no version field.
        """
        inner = InnerSettlementRequest.model_validate({**settlement, "protocol_version": 1})
        settlement = TxSettlementRequest(inner=inner, signature=[])
        actual = settlement.signing_payload()
        expected = f'{{"tplus_user":"{user.public_key}","sub_account_index":0,"settler":"{user.public_key}","mode":"margin","asset_in":"{example_token_address32}","amount_in":"11478827000000000000","asset_out":"{example_usd_token_address32}","amount_out":"2500000000000000","chain_id":"000000000000aa36a7","nonce":7,"expires_at":null,"mm_pubkey":null}}'
        assert actual == expected

    def test_create_signed(self, settlement, user):
        signed = TxSettlementRequest.create_signed(settlement, user)
        assert signed.signature  # truthiness

        # Show user is not required in inner dict.
        settlement = {key: value for key, value in settlement.items() if key != "tplus_user"}
        signed = TxSettlementRequest.create_signed(settlement, user)
        assert signed.inner.tplus_user == user.public_key
        assert signed.signature  # truthiness

        # Show can use model.
        settlement_model = InnerSettlementRequest.model_validate(settlement)
        signed = TxSettlementRequest.create_signed(settlement_model, user)
        assert signed.inner.tplus_user == user.public_key
        assert signed.signature  # truthiness

    def test_tampering_with_the_bound_breaks_the_signature(self, settlement, user):
        """
        A signature covers the bound it was made with: changing, removing or adding one
        afterwards no longer verifies.
        """
        bounded = TxSettlementRequest.create_signed({**settlement, "max_fee": 25}, user)
        unbounded = TxSettlementRequest.create_signed(settlement, user)
        for signed in (bounded, unbounded):
            user.vk.verify(bytes(signed.signature), signed.signing_payload().encode())

        tampered = [
            (bounded.inner.model_copy(update={"max_fee": 26}), bounded.signature),
            (bounded.inner.model_copy(update={"max_fee": None}), bounded.signature),
            (unbounded.inner.model_copy(update={"max_fee": 25}), unbounded.signature),
        ]
        for inner, signature in tampered:
            with pytest.raises(InvalidSignature):
                user.vk.verify(bytes(signature), inner.signing_payload().encode())


def get_base_settlement_data(asset_in: str, asset_out: str) -> dict:
    return {
        "asset_in": asset_in,
        "amount_in": 11478827000000000000,
        "asset_out": asset_out,
        "amount_out": 2500000000000000,
    }
