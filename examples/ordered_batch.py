"""Sell a margin position, clear it and sweep the margin USD balance to funding, as one batch."""

import asyncio
import logging
import os
from decimal import Decimal

from tplus.client import OrderBookClient
from tplus.client.ordered_batch import (
    FULL_BALANCE,
    FUNDING_ACCOUNT,
    ClearPosition,
    CreateLimitOrder,
    Transfer,
    allow_no_failures,
    execute_ordered_batch,
)
from tplus.model.asset_identifier import AssetIdentifier
from tplus.model.order import Side, TradeTarget
from tplus.model.order_params import LimitOrderParams
from tplus.utils.user import User

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(levelname)s - [%(name)s] %(message)s"
)
logger = logging.getLogger("OrderedBatchExample")

# Replace with your running OMS URL.
API_BASE_URL = "http://127.0.0.1:8000"

# The asset index whose position to sell and clear. See docs/userguides/asset-identifiers.md.
EXAMPLE_ASSET_INDEX = 200
EXAMPLE_ASSET = AssetIdentifier(EXAMPLE_ASSET_INDEX)
# The USD token your OMS lists (`GET /registry/assets`), here USDC on Ethereum.
USD_TOKEN = AssetIdentifier(
    "a0b86991c6218b36c1d19d4a2e9eb0ce3606eb48000000000000000000000000@000000000000000001"
)
MARGIN_ACCOUNT = 1
SELL_QUANTITY = Decimal("5")
SELL_PRICE = Decimal("100")


async def main() -> None:
    user = User(os.environ["OMS_KEY"])
    async with OrderBookClient(API_BASE_URL, default_user=user) as client:
        actions = allow_no_failures(
            [
                CreateLimitOrder(
                    params=LimitOrderParams(
                        asset_id=EXAMPLE_ASSET,
                        side=Side.SELL,
                        quantity=SELL_QUANTITY,
                        price=SELL_PRICE,
                        target=TradeTarget(account=MARGIN_ACCOUNT, is_spot=False),
                    )
                ),
                ClearPosition(account=MARGIN_ACCOUNT, asset_index=EXAMPLE_ASSET_INDEX),
                Transfer(
                    source_index=MARGIN_ACCOUNT,
                    target_index=FUNDING_ACCOUNT,
                    asset=USD_TOKEN,
                    amount=FULL_BALANCE,
                ),
            ]
        )
        report = await execute_ordered_batch(client, actions)

    for index, result in enumerate(report.results):
        logger.info("step %d: %s", index, result.model_dump_json(exclude_none=True))


if __name__ == "__main__":
    asyncio.run(main())
