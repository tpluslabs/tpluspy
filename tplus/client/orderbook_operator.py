from typing import Any

from tplus.client.base import BaseClient


class OrderbookOperatorClient(BaseClient):
    """Client for an orderbook's operator port."""

    async def get_book_settings(self) -> dict[str, Any]:
        """The orderbook's own whitelist, blacklist, fee tiers and taker speed bump in force."""
        return await self._get("admin/book-settings")
