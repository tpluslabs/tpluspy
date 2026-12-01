import pytest

from tplus.model.settlement import TxSettlementRequest

SUB_ACCOUNT_INDEX = 5


@pytest.fixture(scope="session")
def settlement_request(
    user, example_token_address32, example_usd_token_address32
) -> TxSettlementRequest:
    # Inner settlement uses 32-byte asset IDs (padded EVM token addresses), not `addr@chain` vault strings.
    return TxSettlementRequest.create_signed(
        {
            "tplus_user": user.public_key,
            "sub_account_index": SUB_ACCOUNT_INDEX,
            "settler": user.public_key,
            "asset_in": example_token_address32,
            "amount_in": "1000000000000000000",
            "asset_out": example_usd_token_address32,
            "amount_out": "500000000000000000",
            "chain_id": "000000000000aa36a7",
            "nonce": 0,
        },
        user,
    )


@pytest.mark.anyio
async def test_init_settlement_uses_oms_client(mock_client, settlement_request):
    client, mock_request = mock_client
    mock_request.return_value = {
        "success": True,
        "approval": {
            "inner": {"nonce": 12, "signature": "00"},
            "expiry": 1,
            "amount_in": "1",
            "amount_out": "1",
        },
    }
    await client.init_settlement(settlement_request)

    assert mock_request.await_args.args == ("POST", "settlement/init")
    assert (
        mock_request.await_args.kwargs["json_data"]["inner"]["sub_account_index"]
        == SUB_ACCOUNT_INDEX
    )


@pytest.mark.anyio
async def test_init_settlement_surfaces_oms_failure(mock_client, settlement_request):
    client, mock_request = mock_client
    mock_request.return_value = {"success": False, "details": "invalid settlement request"}
    with pytest.raises(RuntimeError, match="invalid settlement request"):
        await client.init_settlement(settlement_request)


@pytest.mark.anyio
async def test_get_settlement_signatures_uses_oms_client(mock_client, user):
    client, mock_request = mock_client
    mock_request.return_value = [{"inner": {"nonce": 7}}]
    result = await client.get_settlement_signatures(user.public_key)

    assert mock_request.await_args.args == ("GET", f"settlement/signatures/{user.public_key}")
    assert result == [{"inner": {"nonce": 7}}]
