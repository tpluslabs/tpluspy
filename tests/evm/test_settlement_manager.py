from unittest.mock import MagicMock

import pytest

from tplus.evm.managers.settle import SettlementInfo, SettlementManager
from tplus.logger import get_logger
from tplus.model.approval import SettlementApproval
from tplus.model.types import ChainID
from tplus.utils.amount import Amount
from tplus.utils.user import User


def _approval(nonce: int) -> SettlementApproval:
    return SettlementApproval.model_validate(
        {
            "inner": {"nonce": nonce, "signature": "00"},
            "expiry": 1,
            "chain_id": "000000000000aa36a7",
            "vault": "4444444444444444444444444444444444444444444444444444444444444444",
            "tplus_user": "5555555555555555555555555555555555555555555555555555555555555555",
            "sub_account_index": 0,
            "settler": "5555555555555555555555555555555555555555555555555555555555555555",
            "mode": "spot",
            "asset_in": "6666666666666666666666666666666666666666666666666666666666666666",
            "asset_out": "7777777777777777777777777777777777777777777777777777777777777777",
            "amount_in": "1000000",
            "amount_out": "500000",
            "conversion": {
                "canonical_per_representation": "1000000000000000000",
                "state_id": "0x00",
                "canonical_amount": "500000",
                "representation_amount": "500000",
                "chain_amount": "500000",
                "representation_remainder": "0",
            },
        }
    )


def _build_manager(approvals: list[SettlementApproval]) -> SettlementManager:
    manager = SettlementManager.__new__(SettlementManager)
    manager.default_user = User(sub_account=3)
    manager.chain_id = ChainID.evm(11155111)
    manager.logger = get_logger()
    manager._approval_handling_tasks = {}
    manager.init_requests = []

    vault = MagicMock()
    vault.settlementCounts.side_effect = [approval.inner.nonce for approval in approvals]
    manager.vault = vault
    manager.settlement_vault = vault

    queue = list(approvals)

    async def fake_init(request):
        manager.init_requests.append(request)
        return queue.pop(0)

    manager._init_settlement = fake_init  # type: ignore[method-assign]
    return manager


@pytest.fixture(scope="session")
def settle_args(example_token_address32, usd_token_asset):
    return {
        "asset_in": example_token_address32,
        "amount_in": Amount(amount=1_000_000, decimals=6),
        "asset_out": usd_token_asset.address,
        "amount_out": Amount(amount=500_000, decimals=6),
    }


@pytest.fixture
def manager():
    return _build_manager([_approval(42)])


@pytest.fixture
def back_to_back_manager():
    return _build_manager([_approval(7), _approval(8)])


@pytest.mark.anyio
async def test_init_settlement_signs_with_expected_nonce(manager, settle_args):
    info, result = await manager.init_settlement(**settle_args)

    assert isinstance(info, SettlementInfo)
    assert info.nonce == 42
    assert result.inner.nonce == 42
    assert manager.init_requests[0].inner.nonce == 42
    manager.vault.settlementCounts.assert_called_once_with(
        manager.default_user.public_key,
        manager.default_user.sub_account,
    )


@pytest.mark.anyio
async def test_back_to_back_settlements_get_distinct_nonces(back_to_back_manager, settle_args):
    first_info, _ = await back_to_back_manager.init_settlement(**settle_args)
    second_info, _ = await back_to_back_manager.init_settlement(**settle_args)

    assert first_info.nonce == 7
    assert second_info.nonce == 8
    assert [request.inner.nonce for request in back_to_back_manager.init_requests] == [7, 8]


@pytest.mark.anyio
@pytest.mark.parametrize("explicit", [True, False])
async def test_funding_settlement_rejected_before_nonce_lookup(manager, settle_args, explicit):
    if explicit:
        settle_args = {**settle_args, "account_index": 0}
    else:
        manager.default_user = User(sub_account=0)
    with pytest.raises(ValueError, match="settlement account must be a trading account"):
        await manager.init_settlement(**settle_args)
    manager.vault.settlementCounts.assert_not_called()
    assert manager.init_requests == []


@pytest.mark.anyio
@pytest.mark.parametrize(("selected", "expected"), [(None, 1), (2, 2)])
async def test_settlement_default_and_explicit_trading_account(
    manager, settle_args, selected, expected
):
    manager.default_user = User()
    info, _ = await manager.init_settlement(**settle_args, account_index=selected)
    assert info.account_index == expected
    manager.vault.settlementCounts.assert_called_once_with(
        manager.default_user.public_key, expected
    )
