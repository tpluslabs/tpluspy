from decimal import Decimal

import pytest

from tplus.model.types import ChainID
from tplus.model.user_inventory import (
    MarginReservation,
    ReservedMarginSide,
    SettlementLock,
    SpotReservation,
    TokenReservation,
    UserAccount,
    UserInventory,
    parse_user_inventory,
)


def test_parse_funding_account_preserves_token_balances(example_token_address32):
    token = f"{example_token_address32}@000000000000007a69"
    inventory = parse_user_inventory(
        {
            "accounts": {
                "0": {
                    "kind": "funding",
                    "spot_token_balances": {token: "12.5"},
                    "token_liabilities": {},
                },
            },
            "is_mm": False,
        }
    )

    assert set(inventory.accounts) == {0}
    funding = inventory.accounts[0]
    assert funding.kind == "funding"
    assert funding.spot_token_balances == {token: Decimal("12.5")}
    assert funding.spot_canonical_balances.spot_account_balance == {}
    assert funding.margin.margin_positions == {}
    assert funding.settlement_locks is None
    assert inventory.is_mm is False


def test_parse_trading_account_reads_noncollateralized_balances():
    inventory = parse_user_inventory(
        {
            "accounts": {
                "1": {
                    "kind": "cross_margin",
                    "spot_token_balances": {},
                    "spot_canonical_balances": {"3": "30"},
                    "noncollateralized_balances": {"3": "10"},
                    "margin_positions": {},
                },
            },
            "is_mm": False,
        }
    )

    account = inventory.accounts[1]
    assert account.noncollateralized_balances == {"3": Decimal("10")}
    assert account.spot_canonical_balances.spot_account_balance == {"3": Decimal("30")}


def test_parse_trading_account_settlement_locks():
    token = "62622e77d1349face943c6e7d5c01c61465fe1dc000000000000000000000000@000000000000007a69"
    inventory = parse_user_inventory(
        {
            "accounts": {
                "1": {
                    "kind": "cross_margin",
                    "spot_token_balances": {},
                    "spot_canonical_balances": {},
                    "margin_positions": {},
                    "settlement_locks": [
                        {
                            "chain_id": "000000000000000001",
                            "nonce": 3,
                            "expiry_ns": 1700000000000000000,
                            "reserved": {"type": "spot", "asset": "9", "amount": None},
                        },
                        {
                            "chain_id": "000000000000007a69",
                            "nonce": 1,
                            "expiry_ns": 1700000000000000001,
                            "reserved": {"type": "token", "token": token, "amount": "1.5"},
                        },
                        {
                            "chain_id": "000000000000007a69",
                            "nonce": 2,
                            "expiry_ns": 1700000000000000002,
                            "reserved": {
                                "type": "margin",
                                "asset": "200",
                                "base": {"credits": "100", "liabilities": "0"},
                                "quote": {"credits": None, "liabilities": None},
                            },
                        },
                    ],
                },
                "2": {
                    "kind": "isolated:200",
                    "spot_token_balances": {},
                    "spot_canonical_balances": {},
                    "margin_positions": {},
                    "settlement_locks": [],
                },
            },
            "is_mm": False,
        }
    )

    assert inventory.accounts[1].settlement_locks == [
        SettlementLock(
            chain_id=ChainID.evm(1),
            nonce=3,
            expiry_ns=1700000000000000000,
            reserved=SpotReservation(type="spot", asset="9", amount=None),
        ),
        SettlementLock(
            chain_id=ChainID.evm(31337),
            nonce=1,
            expiry_ns=1700000000000000001,
            reserved=TokenReservation(type="token", token=token, amount=Decimal("1.5")),
        ),
        SettlementLock(
            chain_id=ChainID.evm(31337),
            nonce=2,
            expiry_ns=1700000000000000002,
            reserved=MarginReservation(
                type="margin",
                asset="200",
                base=ReservedMarginSide(credits=Decimal(100), liabilities=Decimal(0)),
                quote=ReservedMarginSide(credits=None, liabilities=None),
            ),
        ),
    ]
    assert inventory.accounts[2].settlement_locks == []


@pytest.mark.parametrize("model", [UserInventory, UserAccount])
@pytest.mark.parametrize("mode", ["validation", "serialization"])
def test_inventory_models_generate_a_json_schema(model, mode):
    schema = model.model_json_schema(mode=mode)

    chain_id = schema["$defs"]["SettlementLock"]["properties"]["chain_id"]
    assert chain_id["type"] == "string"
