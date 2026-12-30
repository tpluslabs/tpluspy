"""Client for the `market-data-service` (public market data + per-user endpoints)."""

import time
import warnings
from collections.abc import AsyncIterator
from typing import Any

from tplus.client.auth import AuthenticatedClient
from tplus.client.base import page_params
from tplus.exceptions import (
    MalformedBookSnapshotError,
    MissingBookSnapshotError,
    NotFoundError,
)
from tplus.model.asset_identifier import AssetIdentifier
from tplus.model.klines import (
    Interval,
    KlinesPage,
    Timebar,
    parse_klines_page,
)
from tplus.model.open_interest import OpenInterest, OpenInterestHistoryPage, parse_open_interest
from tplus.model.order import UserOrdersPage, parse_user_orders_page
from tplus.model.orderbook import DepthTop, OrderBook, OrderBookDiff
from tplus.model.payments import PaymentTotalsPage
from tplus.model.position_basis import PositionBasisResponse, parse_position_basis
from tplus.model.sub_account import SubAccountNamesResponse
from tplus.model.ticker import PriceHistoryPage, Ticker, parse_tickers
from tplus.model.trades import (
    Trade,
    TradeTotalsPage,
    UserTradesPage,
    parse_single_trade,
    parse_trades,
    parse_user_trades_page,
)
from tplus.types import UserType

DEFAULT_BASE_URL = "http://localhost:8011"
DEFAULT_MAX_KLINE_PAGES = 50
# A book snapshot frame grows with the book, past the 1 MiB at which `websockets` closes
# the stream with 1009 by default. 16 MiB is what the Rust client accepts in one frame.
BOOK_SNAPSHOT_MAX_SIZE = 16 * 1024 * 1024
# What every book snapshot frame carries: `stale` is omitted when false.
BOOK_SNAPSHOT_FIELDS = ("asks", "bids", "sequence_number")


class MarketDataClient(AuthenticatedClient):
    """Klines, order-book depth, public trades and 24h tickers (REST + WS streams).

    Public endpoints are anonymous; per-user trade history authenticates against
    MDS itself (its own nonce/token handshake, separate from the OMS token).
    """

    _login_service: str = "mds"

    def __init__(self, base_url: str = DEFAULT_BASE_URL, **kwargs: Any) -> None:
        super().__init__(base_url, **kwargs)

    async def get_orderbook_snapshot(
        self, asset_id: AssetIdentifier, limit: int | None = None
    ) -> OrderBook:
        """Fetch a depth snapshot. Omitting ``limit`` uses the server default.

        Pass ``limit=-1`` when seeding a book from depth diffs so older servers
        also return the full book. A positive limit selects that many levels per side.
        """
        params = {"limit": limit} if limit is not None else None
        response = await self._get(f"/marketdepth/{asset_id}", params=params, requires_auth=False)
        if not isinstance(response, dict):
            raise ValueError(f"Invalid response for order book snapshot: {response}")

        try:
            return OrderBook(**response)
        except TypeError as err:
            raise ValueError(f"Could not parse order book snapshot: {response}") from err

    async def get_sync_book_snapshot(self, asset_id: AssetIdentifier, mm_pubkey: str) -> OrderBook:
        """Depth of `mm_pubkey`'s sync book on `asset_id`, apart from the market's own depth.

        Empty with `stale=True` until the orderbook has published that sync book.
        Cluster-internal, as the two sync-book streams: the market data service serves it
        directly and the API gateway does not route it. `mm_pubkey` is 64 lowercase hex
        characters; keep it away from end users.
        """
        path = f"/internal/syncdepth/{asset_id}/{mm_pubkey}"
        response = await self._get(path, requires_auth=False)
        if not isinstance(response, dict):
            raise ValueError(f"Invalid response for sync book snapshot: {response}")

        try:
            return OrderBook(**response)
        except TypeError as err:
            raise ValueError(f"Could not parse sync book snapshot: {response}") from err

    async def get_klines(
        self,
        asset_id: AssetIdentifier,
        page: int | None = None,
        limit: int | None = None,
        end_timestamp_ns: int | None = None,
        interval: Interval | str | None = None,
    ) -> KlinesPage:
        """A page of k-line (candlestick) data for `asset_id`, with pagination metadata.

        `interval` asks for wider candlesticks, e.g. `Interval.HOUR_4`. A raw string is
        passed through, so the suffixed forms (`4h`, `1d`) also work.
        """
        params = page_params(
            page,
            limit,
            end_timestamp_ns=end_timestamp_ns,
            interval=str(interval) if interval is not None else None,
        )
        response = await self._get(f"/klines/{asset_id}", params=params, requires_auth=False)
        if not isinstance(response, dict | list):
            raise ValueError(f"Invalid response from get_klines: {response}")

        return parse_klines_page(response)

    async def iter_klines(
        self,
        asset_id: AssetIdentifier,
        limit: int | None = None,
        end_timestamp_ns: int | None = None,
        interval: Interval | str | None = None,
        max_pages: int | None = DEFAULT_MAX_KLINE_PAGES,
    ) -> AsyncIterator[Timebar]:
        """Every candlestick for `asset_id`, newest first; pins `end_timestamp_ns` so pages cannot slide.

        `max_pages` bounds reads taken, not history reached: a clamped window resumes at its cutoff.
        `None` lifts the bound and walks the asset's whole history.
        """
        end_timestamp_ns = end_timestamp_ns if end_timestamp_ns is not None else time.time_ns()
        page = 0
        reads = 0
        while max_pages is None or reads < max_pages:
            result = await self.get_klines(
                asset_id,
                page=page,
                limit=limit,
                end_timestamp_ns=end_timestamp_ns,
                interval=interval,
            )
            reads += 1
            for timebar in result.items:
                yield timebar

            if result.has_next_page:
                page += 1
                continue

            # The clamped end of a window too wide to read whole; the rest is older still.
            cutoff = result.truncated_before_ns
            if cutoff is None or cutoff > end_timestamp_ns or cutoff == 0:
                return

            end_timestamp_ns = cutoff - 1
            page = 0

    async def get_ticker(self, asset_id: AssetIdentifier) -> Ticker:
        """24h ticker for `asset_id`."""
        response = await self._get(f"/ticker/{asset_id}", requires_auth=False)
        return Ticker.model_validate(response)

    async def get_tickers(self) -> list[Ticker]:
        """24h tickers for all markets."""
        response = await self._get("/tickers", requires_auth=False)
        if not isinstance(response, list):
            raise ValueError(f"Invalid response from get_tickers: {response}")

        return parse_tickers(response)

    async def get_open_interest(self, asset_id: AssetIdentifier) -> OpenInterest:
        """Open interest for `asset_id`, `None` until the market first reports it."""
        response = await self._get(f"/openinterest/{asset_id}", requires_auth=False)
        return OpenInterest.model_validate(response)

    async def get_price_history(
        self,
        asset_id: AssetIdentifier,
        *,
        interval: Interval | str | None = None,
        start_timestamp_ns: int | None = None,
        end_timestamp_ns: int | None = None,
        limit: int | None = None,
    ) -> PriceHistoryPage:
        """Get the latest mark, index and price state per UTC interval of one minute or wider."""
        params = page_params(
            None,
            limit,
            interval=str(interval) if interval is not None else None,
            start_timestamp_ns=start_timestamp_ns,
            end_timestamp_ns=end_timestamp_ns,
        )
        data = await self._get(f"/prices/{asset_id}/history", params=params, requires_auth=False)
        return PriceHistoryPage.model_validate(data)

    async def get_open_interest_history(
        self,
        asset_id: AssetIdentifier,
        *,
        start_timestamp_ns: int | None = None,
        end_timestamp_ns: int | None = None,
        limit: int | None = None,
    ) -> OpenInterestHistoryPage:
        """Get per-minute measurements, newest first. Start inclusive, end exclusive."""
        params = page_params(
            None, limit, start_timestamp_ns=start_timestamp_ns, end_timestamp_ns=end_timestamp_ns
        )
        data = await self._get(
            f"/openinterest/{asset_id}/history", params=params, requires_auth=False
        )
        return OpenInterestHistoryPage.model_validate(data)

    async def get_all_open_interest(self) -> list[OpenInterest]:
        """Open interest for every market, one row per listed market."""
        response = await self._get("/openinterest", requires_auth=False)
        if not isinstance(response, list):
            raise ValueError(f"Invalid response from get_all_open_interest: {response}")

        return parse_open_interest(response)

    async def get_trades(self, page: int | None = None, limit: int | None = None) -> list[Trade]:
        """Finalized trades across all markets."""
        response = await self._get("/trades", params=page_params(page, limit), requires_auth=False)
        if not isinstance(response, list):
            raise ValueError(f"Invalid response from get_trades: {response}")

        return parse_trades(response)

    async def get_trades_for_asset(
        self, asset_id: AssetIdentifier, page: int | None = None, limit: int | None = None
    ) -> list[Trade]:
        """Finalized trades for `asset_id`."""
        response = await self._get(
            f"/trades/{asset_id}", params=page_params(page, limit), requires_auth=False
        )
        if not isinstance(response, list):
            raise ValueError(f"Invalid response from get_trades_for_asset: {response}")

        return parse_trades(response)

    async def get_user_trades(
        self,
        user: UserType | None = None,
        *,
        page: int | None = None,
        limit: int | None = None,
        start_time: int | None = None,
        end_time: int | None = None,
        side: str | None = None,
        sub_account: int | None = None,
        status: str | None = None,
    ) -> UserTradesPage:
        """
        Trades for `user`, newest first; empty unless the user's data is exported to MDS.

        Omitted `limit` uses the MDS default; supplied limits must be positive. Values above 1,000
        warn and are capped at 1,000. To read more, call again with the same
        filters and capped limit and the returned `next_page`. One request per call.

        `start_time`/`end_time` are inclusive nanosecond Unix timestamps; `side` is
        `"buy"` or `"sell"`, matching the caller's role in the fill.
        """
        return await self._get_user_trades(
            user=user,
            page=page,
            limit=limit,
            start_time=start_time,
            end_time=end_time,
            side=side,
            sub_account=sub_account,
            status=status,
        )

    async def get_user_trades_for_asset(
        self,
        asset_id: AssetIdentifier,
        user: UserType | None = None,
        *,
        page: int | None = None,
        limit: int | None = None,
        start_time: int | None = None,
        end_time: int | None = None,
        side: str | None = None,
        sub_account: int | None = None,
        status: str | None = None,
    ) -> UserTradesPage:
        """
        Trades for `user` on `asset_id`, newest first.

        Uses the same limit, warning, and paging behavior as `get_user_trades`.

        `start_time`/`end_time` are inclusive nanosecond Unix timestamps; `side` is
        `"buy"` or `"sell"`, matching the caller's role in the fill.
        """
        return await self._get_user_trades(
            asset_id=asset_id,
            user=user,
            page=page,
            limit=limit,
            start_time=start_time,
            end_time=end_time,
            side=side,
            sub_account=sub_account,
            status=status,
        )

    async def _get_user_trades(
        self,
        *,
        asset_id: AssetIdentifier | None = None,
        page: int | None = None,
        limit: int | None = None,
        sub_account: int | None = None,
        start_time: int | None = None,
        end_time: int | None = None,
        side: str | None = None,
        status: str | None = None,
        user: UserType | None = None,
    ) -> UserTradesPage:
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, int):
                raise TypeError("limit must be a positive integer")
            if limit <= 0:
                raise ValueError("limit must be a positive integer")
            if limit > 1000:
                warnings.warn(
                    "limit exceeds 1,000; returning at most 1,000 user-history rows. "
                    "Paginate with limit=1000, the same filters, and page=next_page to retrieve more.",
                    UserWarning,
                    stacklevel=3,
                )
                limit = 1000
        public_key = self._validate_user_public_key(user=user)
        endpoint = f"/trades/user/{public_key}"
        if asset_id is not None:
            endpoint = f"{endpoint}/{asset_id}"

        params = page_params(
            page,
            limit,
            sub_account=sub_account,
            start_time=start_time,
            end_time=end_time,
            side=side,
            status=status,
        )
        try:
            data = await self._get(endpoint, params=params, requires_auth=True, user=user)
        except NotFoundError:
            return parse_user_trades_page([])

        return parse_user_trades_page(data)

    async def get_user_payment_totals(
        self,
        user: UserType | None = None,
        *,
        asset_id: AssetIdentifier | None = None,
        sub_account: int | None = None,
        start_timestamp_ns: int | None = None,
        end_timestamp_ns: int | None = None,
        cursor: str | None = None,
        limit: int | None = None,
    ) -> PaymentTotalsPage:
        """Read committed funding and interest totals since collection began.

        Omit both bounds for cumulative totals. Supply two UTC hour boundaries
        at most 31 days apart for hourly rows. The end is exclusive. Export gaps remain uncovered.
        Pass next_cursor as cursor with the same filters. Amounts may change
        between requests. Restart without a cursor to refresh earlier rows.
        """
        public_key = self._validate_user_public_key(user=user)
        data = await self._get(
            f"/payment-totals/user/{public_key}",
            params=page_params(
                None,
                limit,
                cursor=cursor,
                asset_id=str(asset_id) if asset_id is not None else None,
                sub_account=sub_account,
                start_timestamp_ns=start_timestamp_ns,
                end_timestamp_ns=end_timestamp_ns,
            ),
            requires_auth=True,
            user=user,
        )
        return PaymentTotalsPage.model_validate(data)

    async def get_user_trade_totals(
        self,
        user: UserType | None = None,
        *,
        asset_id: AssetIdentifier | None = None,
        sub_account: int | None = None,
        side: str | None = None,
        start_timestamp_ns: int | None = None,
        end_timestamp_ns: int | None = None,
        cursor: str | None = None,
        limit: int | None = None,
    ) -> TradeTotalsPage:
        """Read committed trade totals since collection began.

        Omit both bounds for cumulative totals. Supply two UTC hour boundaries
        at most 31 days apart for hourly rows. The end is exclusive. Export gaps remain uncovered.
        Pass next_cursor as cursor with the same filters. Amounts may change
        between requests. Restart without a cursor to refresh earlier rows.
        """
        public_key = self._validate_user_public_key(user=user)
        data = await self._get(
            f"/trade-totals/user/{public_key}",
            params=page_params(
                None,
                limit,
                cursor=cursor,
                asset_id=str(asset_id) if asset_id is not None else None,
                sub_account=sub_account,
                side=side,
                start_timestamp_ns=start_timestamp_ns,
                end_timestamp_ns=end_timestamp_ns,
            ),
            requires_auth=True,
            user=user,
        )
        return TradeTotalsPage.model_validate(data)

    async def get_user_orders(
        self,
        user: UserType | None = None,
        *,
        page: int | None = None,
        limit: int | None = None,
        sub_account: int | None = None,
        start_time: int | None = None,
        end_time: int | None = None,
        side: str | None = None,
        status: str | None = None,
        order_id: str | None = None,
    ) -> UserOrdersPage:
        """
        Orders for `user`, newest first; empty unless the user's data is exported to MDS.

        `start_time`/`end_time` are inclusive nanosecond Unix timestamps; `side` is
        `"buy"` or `"sell"`; `status` is one of `pending`, `open`, `partial`, `cancelled`, `closed`,
        `completed`, both case-insensitive. `order_id`, matched exactly, keeps every order placed
        under that client order id, one per order that reused it, told apart by `tplus_order_id`.
        """
        return await self._get_user_orders(
            user=user,
            page=page,
            limit=limit,
            sub_account=sub_account,
            start_time=start_time,
            end_time=end_time,
            side=side,
            status=status,
            order_id=order_id,
        )

    async def get_user_orders_for_asset(
        self,
        asset_id: AssetIdentifier,
        user: UserType | None = None,
        *,
        page: int | None = None,
        limit: int | None = None,
        sub_account: int | None = None,
        start_time: int | None = None,
        end_time: int | None = None,
        side: str | None = None,
        status: str | None = None,
        order_id: str | None = None,
    ) -> UserOrdersPage:
        """
        Orders for `user` on `asset_id`, newest first.

        `start_time`/`end_time` are inclusive nanosecond Unix timestamps; `side` is
        `"buy"` or `"sell"`; `status` is one of `pending`, `open`, `partial`, `cancelled`, `closed`,
        `completed`, both case-insensitive. `order_id`, matched exactly, keeps every order placed
        under that client order id, one per order that reused it, told apart by `tplus_order_id`.
        """
        return await self._get_user_orders(
            asset_id=asset_id,
            user=user,
            page=page,
            limit=limit,
            sub_account=sub_account,
            start_time=start_time,
            end_time=end_time,
            side=side,
            status=status,
            order_id=order_id,
        )

    async def _get_user_orders(
        self,
        *,
        asset_id: AssetIdentifier | None = None,
        page: int | None = None,
        limit: int | None = None,
        sub_account: int | None = None,
        start_time: int | None = None,
        end_time: int | None = None,
        side: str | None = None,
        status: str | None = None,
        order_id: str | None = None,
        user: UserType | None = None,
    ) -> UserOrdersPage:
        public_key = self._validate_user_public_key(user=user)
        endpoint = f"/orders/user/{public_key}"
        if asset_id is not None:
            endpoint = f"{endpoint}/{asset_id}"

        params = page_params(
            page,
            limit,
            sub_account=sub_account,
            start_time=start_time,
            end_time=end_time,
            side=side,
            status=status,
            order_id=order_id,
        )
        try:
            data = await self._get(endpoint, params=params, requires_auth=True, user=user)
        except NotFoundError:
            return parse_user_orders_page([])

        return parse_user_orders_page(data)

    async def get_user_position_basis(
        self,
        user: UserType | None = None,
        *,
        sub_account: int | None = None,
    ) -> list[PositionBasisResponse]:
        """Trade-derived position-basis estimates for `user`.

        This is not authoritative inventory state: non-trade flows, fees, and
        both self-trade legs are not preserved by the current MDS history.
        """
        return await self._get_user_position_basis(user=user, sub_account=sub_account)

    async def get_user_position_basis_for_asset(
        self,
        asset_id: AssetIdentifier,
        user: UserType | None = None,
        *,
        sub_account: int | None = None,
    ) -> list[PositionBasisResponse]:
        """Trade-derived position-basis estimates for `user` on `asset_id`.

        This has the same coverage limitations as :meth:`get_user_position_basis`.
        """
        return await self._get_user_position_basis(
            asset_id=asset_id,
            user=user,
            sub_account=sub_account,
        )

    async def _get_user_position_basis(
        self,
        *,
        asset_id: AssetIdentifier | None = None,
        sub_account: int | None = None,
        user: UserType | None = None,
    ) -> list[PositionBasisResponse]:
        public_key = self._validate_user_public_key(user=user)
        endpoint = f"/positions/user/{public_key}/basis"
        if asset_id is not None:
            endpoint = f"{endpoint}/{asset_id}"

        try:
            data = await self._get(
                endpoint,
                params=page_params(None, None, sub_account=sub_account),
                requires_auth=True,
                user=user,
            )
        except NotFoundError:
            return []

        if not isinstance(data, list):
            raise ValueError(f"Invalid response from get_user_position_basis: {data}")

        return parse_position_basis(data)

    async def get_sub_account_names(self, user: UserType | None = None) -> SubAccountNamesResponse:
        """Names `user` gave their sub-accounts, lowest index first.

        Unnamed sub-accounts are absent, as is every sub-account of a user who has
        opted out of market-data export. Names are set on the OMS and reach MDS
        shortly after, so a name read back immediately may still be the previous one.
        """
        public_key = self._validate_user_public_key(user=user)
        data = await self._get(f"/sub-accounts/user/{public_key}", requires_auth=True, user=user)
        return SubAccountNamesResponse.model_validate(data)

    async def clear_db(self) -> None:
        """Wipe the persistence store. Test/debug only (`debug-admin-endpoint` feature);
        raises `ServerError` (503) until the store has connected."""
        await self._post("/debug/clear-db", requires_auth=False)

    async def stream_finalized_trades(self) -> AsyncIterator[Trade]:
        """Finalized trades."""
        async for trade in self._stream_ws("/trades", parse_single_trade, requires_auth=False):
            yield trade

    async def stream_depth(self, asset_id: AssetIdentifier) -> AsyncIterator[OrderBookDiff]:
        """Order-book diff updates for `asset_id`."""
        path = f"/marketdepth/diff/{asset_id}"
        async for diff in self._stream_ws(path, lambda d: OrderBookDiff(**d), requires_auth=False):
            yield diff

    async def stream_depth_from_snapshot(
        self, asset_id: AssetIdentifier
    ) -> AsyncIterator[OrderBook | OrderBookDiff]:
        """The book snapshot of `asset_id`, then each change to it: no REST read is needed.

        An `OrderBook` is the book to hold in place of any held before: the first item,
        and each replacement of the book (this stream sends no `reset`). An `OrderBookDiff`
        numbered the book's `sequence_number` plus one changes its levels; one with no
        levels at the book's own number changes `stale` alone. Any other number means
        frames were lost: open the stream again.

        Raises `MissingBookSnapshotError` when the first frame is not a book snapshot:
        a service that does not start the stream from the book snapshot sends diffs
        alone, with no book to apply them to. Raises `MalformedBookSnapshotError`, or
        the model's validation error, for a book snapshot frame that cannot be read:
        holding it as the book would hold a wrong one.
        """

        def parse(frame: dict) -> dict | OrderBookDiff:
            # A book snapshot is read in the loop below, where a failure ends the stream.
            return frame if frame.get("snapshot") else OrderBookDiff(**frame)

        path = f"/marketdepth/diff/{asset_id}?snapshot=true"
        settings = self._settings.websocket_kwargs
        ws_kwargs = {"max_size": settings.get("max_size", BOOK_SNAPSHOT_MAX_SIZE)}
        book_held = False
        async for item in self._stream_ws(path, parse, requires_auth=False, ws_kwargs=ws_kwargs):
            if isinstance(item, dict):
                missing = [key for key in BOOK_SNAPSHOT_FIELDS if key not in item]
                if missing:
                    raise MalformedBookSnapshotError(missing)
                item = OrderBook.model_validate(item)
                book_held = True
            elif not book_held:
                raise MissingBookSnapshotError(item.sequence_number)
            yield item

    async def stream_sync_book_depth(
        self, asset_id: AssetIdentifier, mm_pubkey: str
    ) -> AsyncIterator[OrderBookDiff]:
        """Depth diffs of `mm_pubkey`'s sync book on `asset_id`. Cluster-internal."""
        path = f"/internal/syncdepth/diff/{asset_id}/{mm_pubkey}"
        async for diff in self._stream_ws(path, lambda d: OrderBookDiff(**d), requires_auth=False):
            yield diff

    async def stream_sync_book_depth_top(
        self, asset_id: AssetIdentifier, mm_pubkey: str
    ) -> AsyncIterator[DepthTop]:
        """Top of `mm_pubkey`'s sync book on `asset_id`, then each change. Cluster-internal.

        Both sides are `None` once the sync book stops.
        """
        path = f"/internal/syncdepth/top/{asset_id}/{mm_pubkey}"
        async for top in self._stream_ws(path, DepthTop.model_validate, requires_auth=False):
            yield top

    async def stream_klines(self, asset_id: AssetIdentifier) -> AsyncIterator[Timebar]:
        """Candlestick (kline) updates for `asset_id`."""
        async for kline in self._stream_ws(
            f"/klines/diff/{asset_id}", Timebar.model_validate, requires_auth=False
        ):
            yield kline

    async def stream_ticker(self, asset_id: AssetIdentifier) -> AsyncIterator[Ticker]:
        """24h ticker updates for `asset_id`, one per aggregator tick that changed it."""
        async for ticker in self._stream_ws(
            f"/ticker/ws/{asset_id}", Ticker.model_validate, requires_auth=False
        ):
            yield ticker

    async def stream_tickers(self) -> AsyncIterator[list[Ticker]]:
        """Every market's 24h ticker, pushed as one list per aggregator tick.

        A tick carries only the markets that changed, so a list is not a snapshot
        of every listed market.
        """
        async for tickers in self._stream_ws("/tickers/ws", parse_tickers, requires_auth=False):
            yield tickers
