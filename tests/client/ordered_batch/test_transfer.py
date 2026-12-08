from decimal import Decimal

import pytest

from tplus.client.ordered_batch import (
    FULL_BALANCE,
    FUNDING_ACCOUNT,
    ActionOutcome,
    ClearPosition,
    Transfer,
    execute_ordered_batch,
)
from tplus.model.asset_identifier import USD
from tplus.model.transfer import QueuedTransferAcceptance, TransferSubAccountResponse

TRANSFER_NONCE = 21
TRANSFER_AMOUNT = Decimal("5")
UNSCALABLE_TRANSFER_AMOUNT = Decimal("1E-19")
MATURES_AT_NS = 1_700_000_000_500_000_000
REDEEMABLE_BALANCE = "7.5"
NONCE_AHEAD_OF_CLOCK = 10**15


@pytest.fixture
def get_asset_config(client, mocker, usd_token_asset):
    listing = {"admission_cap": "0"}
    registry = {f"{USD}": {f"{usd_token_asset}": listing}}
    return mocker.patch.object(
        client.assets, "get_asset_config", new=mocker.AsyncMock(return_value=registry)
    )


@pytest.fixture
def get_user_inventory(client, mocker):
    return mocker.patch.object(client, "get_user_inventory", new=mocker.AsyncMock())


@pytest.fixture(scope="session")
def build_inventory(trading_account):
    def build(**account_overrides) -> dict:
        account = {"spot_token_balances": {}, "spot_canonical_balances": {f"{USD}": "0"}}
        return {"accounts": {f"{trading_account}": {**account, **account_overrides}}}

    return build


@pytest.fixture
def request_transfer(client, mocker):
    completed = TransferSubAccountResponse(success=True, state="completed")
    return mocker.patch.object(
        client,
        "request_transfer",
        new=mocker.AsyncMock(return_value=completed.model_dump(mode="json")),
    )


@pytest.fixture
def user_client(build_client, user):
    return build_client(default_user=user)


@pytest.fixture(scope="session")
def redeemable_balance() -> str:
    """A canonical balance as the OMS shows it."""
    return REDEEMABLE_BALANCE


@pytest.fixture(scope="session")
def matures_at_ns() -> int:
    return MATURES_AT_NS


@pytest.fixture(scope="session")
def transfer_amount() -> Decimal:
    return TRANSFER_AMOUNT


@pytest.fixture(scope="session")
def unscalable_transfer_amount() -> Decimal:
    return UNSCALABLE_TRANSFER_AMOUNT


@pytest.fixture(scope="session")
def other_trading_account(trading_account) -> int:
    return trading_account + 1


@pytest.fixture(scope="session")
def transfer_nonce() -> int:
    return TRANSFER_NONCE


@pytest.mark.anyio
async def test_execute_ordered_batch_queued_transfer_is_queued(
    client,
    request_transfer,
    trading_account,
    transfer_amount,
    transfer_nonce,
    matures_at_ns,
    other_trading_account,
):
    request_transfer.return_value = TransferSubAccountResponse(
        success=True, state="queued", queued=QueuedTransferAcceptance(matures_at_ns=matures_at_ns)
    ).model_dump(mode="json")
    transfer = Transfer(
        source_index=trading_account,
        target_index=other_trading_account,
        asset=USD,
        amount=transfer_amount,
        nonce=transfer_nonce,
    )

    report = await execute_ordered_batch(client, [transfer])

    result = report.results[0]
    assert (result.outcome, result.matures_at_ns) == (ActionOutcome.QUEUED, matures_at_ns)
    assert (result.nonce, result.amount) == (transfer_nonce, transfer_amount)
    assert request_transfer.call_args.args[3] == transfer_amount


@pytest.mark.anyio
async def test_execute_ordered_batch_unscalable_transfer_amount_is_not_sent(
    user_client, trading_account, unscalable_transfer_amount, other_trading_account
):
    client, request = user_client
    transfer = Transfer(
        source_index=trading_account,
        target_index=other_trading_account,
        asset=USD,
        amount=unscalable_transfer_amount,
    )

    report = await execute_ordered_batch(client, [transfer])

    result = report.results[0]
    assert (result.outcome, result.reason) == (
        ActionOutcome.FAILED,
        "could not prepare the step, nothing was sent: "
        f"transfer_amount {unscalable_transfer_amount} is not a whole number at 18 decimals",
    )
    request.assert_not_awaited()


@pytest.mark.anyio
async def test_execute_ordered_batch_full_balance_of_an_empty_balance_has_no_effect(
    client,
    get_user_inventory,
    build_inventory,
    request_transfer,
    trading_account,
    transfer_nonce,
    other_trading_account,
):
    get_user_inventory.return_value = build_inventory()
    sweep = Transfer(
        source_index=trading_account,
        target_index=other_trading_account,
        asset=USD,
        amount=FULL_BALANCE,
        nonce=transfer_nonce,
    )

    report = await execute_ordered_batch(client, [sweep])

    assert report.results[0].outcome == ActionOutcome.NO_EFFECT
    request_transfer.assert_not_awaited()


@pytest.mark.anyio
async def test_execute_ordered_batch_generates_a_nonce_above_an_explicit_one(
    client,
    request_transfer,
    request_clear_position,
    trading_account,
    transfer_amount,
    market_asset_index,
    other_trading_account,
):
    transfer = Transfer(
        source_index=trading_account,
        target_index=other_trading_account,
        asset=USD,
        amount=transfer_amount,
        nonce=NONCE_AHEAD_OF_CLOCK,
    )
    clear = ClearPosition(account=trading_account, asset_index=market_asset_index)

    await execute_ordered_batch(client, [transfer, clear])

    assert request_clear_position.call_args.kwargs["nonce"] > NONCE_AHEAD_OF_CLOCK


@pytest.mark.anyio
async def test_execute_ordered_batch_full_balance_between_trading_accounts_skips_canonical(
    client,
    get_user_inventory,
    build_inventory,
    get_asset_config,
    request_transfer,
    usd_token_asset,
    trading_account,
    redeemable_balance,
    other_trading_account,
):
    get_user_inventory.return_value = build_inventory(
        spot_canonical_balances={f"{USD}": redeemable_balance}
    )
    sweep = Transfer(
        source_index=trading_account,
        target_index=other_trading_account,
        asset=usd_token_asset,
        amount=FULL_BALANCE,
    )

    report = await execute_ordered_batch(client, [sweep])

    assert report.results[0].outcome == ActionOutcome.NO_EFFECT
    request_transfer.assert_not_awaited()


@pytest.mark.anyio
async def test_execute_ordered_batch_full_balance_redeem_index(
    client,
    get_user_inventory,
    build_inventory,
    get_asset_config,
    request_transfer,
    usd_token_asset,
    trading_account,
    transfer_nonce,
    redeemable_balance,
):
    token = f"{usd_token_asset}"
    get_asset_config.return_value = {
        "10": {token: {"admission_cap": "1"}},
        "2": {token: {"admission_cap": "9"}},
        "3": {token: {"admission_cap": "9"}},
    }
    get_user_inventory.return_value = build_inventory(
        spot_canonical_balances={"10": "1", "2": redeemable_balance, "3": "1"}
    )
    sweep = Transfer(
        source_index=trading_account,
        target_index=FUNDING_ACCOUNT,
        asset=usd_token_asset,
        amount=FULL_BALANCE,
        nonce=transfer_nonce,
    )

    report = await execute_ordered_batch(client, [sweep])

    swept_amount = Decimal(redeemable_balance)
    assert report.results[0].outcome == ActionOutcome.COMPLETED
    assert (report.results[0].amount, report.results[0].nonce) == (swept_amount, transfer_nonce)
    assert request_transfer.call_args.args[3] == swept_amount
