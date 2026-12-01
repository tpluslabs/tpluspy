import pytest

from tplus.client.withdrawal import WithdrawalClient
from tplus.exceptions import OmsError, ServerError
from tplus.model.withdrawal import CancelTransferRequest, QueuedWithdrawal, WithdrawalRequest


@pytest.fixture
def mock_withdrawal_client(build_client):
    return build_client(client_type=WithdrawalClient)


@pytest.fixture(scope="session")
def withdrawal_request(user, example_token_sepolia_asset) -> WithdrawalRequest:
    return WithdrawalRequest.create_signed(
        signer=user,
        asset=example_token_sepolia_asset,
        amount=100,
        nonce=7,
    )


@pytest.mark.anyio
async def test_init_withdrawal_uses_oms_client(mock_withdrawal_client, withdrawal_request):
    client, mock_request = mock_withdrawal_client
    mock_request.return_value = {"success": True}
    await client.init_withdrawal(withdrawal_request)

    assert mock_request.await_args.args == ("POST", "withdrawal/init")
    assert mock_request.await_args.kwargs["json_data"]["inner"]["nonce"] == 7


@pytest.mark.anyio
async def test_init_withdrawal_ignores_timeout_unknown_state(
    mock_withdrawal_client, withdrawal_request
):
    client, mock_request = mock_withdrawal_client
    mock_request.side_effect = ServerError(
        code="TIMEOUT_UNKNOWN_STATE", message="Timed out", status_code=504
    )
    await client.init_withdrawal(withdrawal_request)


@pytest.mark.anyio
async def test_init_withdrawal_propagates_other_oms_errors(
    mock_withdrawal_client, withdrawal_request
):
    client, mock_request = mock_withdrawal_client
    mock_request.side_effect = OmsError(
        code="CE_COMMUNICATION_ERROR", message="down", status_code=502
    )
    with pytest.raises(OmsError, match="CE_COMMUNICATION_ERROR"):
        await client.init_withdrawal(withdrawal_request)


@pytest.mark.anyio
async def test_init_withdrawal_surfaces_oms_failure(mock_withdrawal_client, withdrawal_request):
    client, mock_request = mock_withdrawal_client
    mock_request.return_value = {"success": False, "details": "nonce mismatch"}
    with pytest.raises(RuntimeError, match="nonce mismatch"):
        await client.init_withdrawal(withdrawal_request)


@pytest.mark.anyio
async def test_get_withdrawal_status_uses_oms_client(
    mock_withdrawal_client, user, example_token_sepolia_asset
):
    client, mock_request = mock_withdrawal_client
    payload = {
        "user": user.public_key,
        "asset": f"{example_token_sepolia_asset}",
        "amount": "250",
        "nonce": 9,
        "target": "00" * 32,
        "status": {"type": "awaiting_signature"},
    }
    mock_request.return_value = [payload]
    queued = await client.get_withdrawal_status(user.public_key)

    assert mock_request.await_args.args == ("GET", f"withdrawal/status/{user.public_key}")
    assert queued == [QueuedWithdrawal.model_validate(payload)]


@pytest.mark.anyio
async def test_cancel_transfer_uses_oms_client(mock_client, user, example_token_sepolia_asset):
    client, mock_request = mock_client
    cancel_request = CancelTransferRequest.create_signed(
        signer=user,
        source=2,
        token=example_token_sepolia_asset,
        nonce=4,
    )
    await client.cancel_transfer(cancel_request)

    assert mock_request.await_args.args == ("POST", "account/transfer/cancel")
    assert mock_request.await_args.kwargs["json_data"]["inner"]["nonce"] == 4
    assert cancel_request.inner.source == 2
    assert list(cancel_request.inner.model_dump()) == ["user", "source", "token", "nonce"]


@pytest.mark.anyio
async def test_get_queued_transfers_uses_oms_client(mock_client, user):
    client, mock_request = mock_client
    rows = [{"source_index": 2, "nonce": 1, "filled_principal": "5"}]
    mock_request.return_value = rows

    assert await client.get_queued_transfers(user.public_key) == rows
    assert mock_request.await_args.args == ("GET", f"account/transfer/queue/{user.public_key}")
