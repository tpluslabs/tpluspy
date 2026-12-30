import pytest

from tplus.client.orderbook import OrderBookClient
from tplus.model.user_fee_tiers import TradingFeeTierSource
from tplus.utils.user import User

RESPONSE = {
    "user_id": "",
    "volume_known": True,
    "as_of_ns": 1765720800000000000,
    "is_mm": False,
    "global_volume": 150000000000000,
    "markets": [
        {
            "asset_id": "200",
            "asset_volume": 12500000000,
            "maker": {
                "source": "global",
                "min_rolling_volume": 100000000000000,
                "fee_rate_ppm": 0,
                "rebate_share_ppm": 250000,
            },
            "taker": {
                "source": "per_asset",
                "min_rolling_volume": 0,
                "fee_rate_ppm": 150,
            },
        },
        {"asset_id": "201", "asset_volume": 0, "maker": None, "taker": None},
    ],
}


@pytest.mark.anyio
async def test_get_user_fee_tiers_reads_the_users_route(mocker):
    user = User()
    user_id = user.public_key
    client = OrderBookClient("http://example.com", default_user=user)
    get = mocker.patch.object(
        client, "_get", mocker.AsyncMock(return_value={**RESPONSE, "user_id": user_id})
    )

    tiers = await client.get_user_fee_tiers()

    assert get.call_args.args == (f"/fees/user/{user_id}",)
    assert tiers.user_id == user_id
    assert tiers.volume_known
    assert tiers.global_volume == 150000000000000
    btc = tiers.market("200")
    assert btc is not None
    assert btc.maker is not None and btc.maker.source is TradingFeeTierSource.GLOBAL
    assert btc.maker.rebate_share_ppm == 250000
    assert btc.taker is not None and btc.taker.source is TradingFeeTierSource.PER_ASSET
    assert btc.taker.fee_rate_ppm == 150
    eth = tiers.market("201")
    assert eth is not None and eth.maker is None and eth.taker is None
    assert tiers.market("999") is None
    await client.close()
