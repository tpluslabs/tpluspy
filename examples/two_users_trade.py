import asyncio
import logging
import os
from decimal import Decimal

from tplus.client import TplusApiClient
from tplus.model.asset_identifier import AssetIdentifier
from tplus.utils.user import User

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger("TwoUsersTradeExample")

# ---------------------------------------------------------------------------
# Configuration – the gateway finds each user's OMS and paired MDS.
# ---------------------------------------------------------------------------
API_BASE_URL = os.getenv("TPLUS_API_BASE_URL", "http://127.0.0.1:8085")

# Use a simple index-based asset. 200 is the default that ships with the
# docker-compose setup. Replace it with your own if necessary.
ASSET_ID_STR = os.getenv("ASSET_ID", "200")


async def main() -> None:
    # -----------------------------------------------------------------------
    # Bootstrap – create two independent users & corresponding API clients
    # -----------------------------------------------------------------------
    asset_id = AssetIdentifier(ASSET_ID_STR)

    user_a = User()
    user_b = User()

    logger.info("User A pk=%s", user_a.public_key)
    logger.info("User B pk=%s", user_b.public_key)
    logger.info("Connecting to gateway at %s", API_BASE_URL)

    async with (
        TplusApiClient(API_BASE_URL, default_user=user_a) as client_a,
        TplusApiClient(API_BASE_URL, default_user=user_b, use_ws_control=True) as client_b,
    ):
        # The market must already exist; `client_a.oms.create_market(asset_id)` starts it when user A
        # holds a balance of the asset.
        # Prices and quantities are `Decimal` whole units; the client scales them by the
        # market's decimals.
        # -------------------------------------------------------------------
        # 1) USER A places a LIMIT SELL at a fixed price
        # -------------------------------------------------------------------
        quantity = Decimal("0.01")  # e.g. 0.01 ETH
        price = Decimal("3400")  # e.g. 3 400 USDC
        limit_response = await client_a.create_limit_order(
            quantity=quantity,
            price=price,
            side="Sell",
            asset_id=asset_id,
        )
        logger.info("Limit order response (User A): %s", limit_response)

        # -------------------------------------------------------------------
        # 2) USER B places a MARKET BUY for the same base quantity
        # -------------------------------------------------------------------
        market_response = await client_b.create_market_order(
            side="Buy",
            base_quantity=quantity,
            asset_id=asset_id,
        )
        logger.info("Market order response (User B): %s", market_response)

        # -------------------------------------------------------------------
        # Optionally query each user's trades/orders afterwards
        # -------------------------------------------------------------------
        user_a_orders, _ = await client_a.get_user_orders()
        logger.info("User A now has %d orders", len(user_a_orders))
        logger.info("User A orders: %s", user_a_orders)
        user_b_orders, _ = await client_b.get_user_orders()
        logger.info("User B now has %d orders", len(user_b_orders))
        logger.info("User B orders: %s", user_b_orders)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Interrupted by user – exiting.")
