import asyncio
import contextlib
import json
import time
import uuid
from collections.abc import AsyncIterator, Callable, Iterable, Mapping
from decimal import Decimal
from functools import cached_property
from typing import TYPE_CHECKING, Any

import httpx
from pydantic import BaseModel

from tplus.client.auth import AuthenticatedClient
from tplus.client.base import page_params
from tplus.client.oms.assetregistry import AssetRegistryClient
from tplus.client.websocket import resolve_rejected_status_code
from tplus.exceptions import NotFoundError, from_error_body
from tplus.model.asset_identifier import AssetIdentifier
from tplus.model.batch_order import (
    BatchAmendOrderRequest,
    BatchAmendOrderRequestResponse,
    BatchCancelRequest,
    BatchCancelResponse,
    BatchCancelSubmission,
    BatchCreateOrderRequest,
    BatchCreateOrderRequestResponse,
    BatchReplaceOrderRequest,
    BatchReplaceOrderRequestResponse,
    CancelAllAfterResponse,
    CancelAllOrdersResponse,
    SingleOrderStatusFromBatch,
    parse_batch_amend_response,
    parse_batch_order_response,
    parse_batch_replace_response,
)
from tplus.model.chain_address import ChainAddress
from tplus.model.close_all_positions_preview import (
    CloseAllPreviewResponse,
    parse_close_all_preview,
)
from tplus.model.control import ControlOrderResponse, ControlWSFrame
from tplus.model.intent import (
    IntentAggregateUpdate,
    IntentReport,
    parse_intent_aggregate_update,
)
from tplus.model.limit_order import GTC, GTD, IOC
from tplus.model.market import (
    Market,
    MarketResponse,
    MarketsPage,
    MarketTypeFilter,
    parse_market,
)
from tplus.model.market_order import (
    MarketBaseQuantity,
    MarketQuoteQuantity,
)
from tplus.model.order import (
    CreateOrderRequest,
    OrderEvent,
    OrderOperationResponse,
    OrderResponse,
    TradeTarget,
    parse_order_event,
    parse_orders,
)
from tplus.model.order_id import generate_order_id, validate_order_id
from tplus.model.order_params import (
    AmendOrderParams,
    LimitOrderParams,
    MarketOrderParams,
    ReplaceOrderParams,
    validate_slippage_caps,
)
from tplus.model.order_trigger import OrderTrigger, TriggerAbove, TriggerBelow
from tplus.model.position import (
    PositionResponse,
    PositionUpdate,
    UserPositionsPage,
    parse_position_update,
    parse_positions_page,
)
from tplus.model.replace_order import ReplaceOrderRequestPayload
from tplus.model.representation_rate import RepresentationPreviewResponse
from tplus.model.settlement import TxSettlementRequest
from tplus.model.stream import StreamEvent
from tplus.model.sub_account import RenameSubAccountResponse
from tplus.model.sync_book import CreateSyncBookResponse
from tplus.model.sync_fill import SyncFillEvent, parse_sync_fill_event
from tplus.model.sync_order import SyncTimeInForce
from tplus.model.trade_simulation import (
    TradeSimulationResult,
    parse_trade_simulation_result,
)
from tplus.model.trades import (
    UserTrade,
    parse_single_user_trade,
    parse_user_trades,
)
from tplus.model.transfer import TradingAccountKind
from tplus.model.types import MULTISIG_PERMISSION_LEVELS, U64_MAX, MultisigPermissionLevel
from tplus.model.user_event import UserActivityEvent, parse_user_event
from tplus.model.user_fee_tiers import UserTradingFeeTiers
from tplus.model.user_margin import (
    UserMarginInfo,
    parse_user_margin_info,
)
from tplus.model.user_solvency import (
    UserSolvency,
    parse_user_solvency,
)
from tplus.model.withdrawal import CancelTransferRequest
from tplus.types import UserType
from tplus.utils.amend_order import create_amend_order_ob_request_payload
from tplus.utils.decimals import to_inventory_units
from tplus.utils.limit_order import (
    create_limit_order_ob_request_payload,
    create_sync_quote_order_ob_request_payload,
    create_sync_taker_order_ob_request_payload,
)
from tplus.utils.market_order import (
    create_market_order_ob_request_payload,
)
from tplus.utils.replace_order import (
    create_replace_order_ob_request_payload,
)
from tplus.utils.signing import (
    create_cancel_order_ob_request_payload,
)
from tplus.utils.user import DelegatedUser, User, to_user

CONTROL_WS_MAX_ATTEMPTS = 5
# The OMS waits on the clearing engine, then up to 20 s for the orderbook to start a market and
# up to 20 s for it to become active.
MARKET_CREATE_TIMEOUT = 60.0
# The handshake already re-authenticated and retried a 401, and a 403 is a
# permission refusal: neither gets better with more attempts.
CONTROL_WS_MAX_ATTEMPTS_BY_STATUS = {401: 1, 403: 1}
CONTROL_WS_PROTOCOL = "tplus.ws.v1"
_STREAM_EVENT_QUEUE_CAPACITY = 1024
CONTROL_WS_ERROR_STATUS = {
    "RATE_LIMITED": 429,
    "SERVER_BUSY": 503,
    "UNAUTHORIZED": 401,
}
MARKETS_PAGE_LIMIT = 1000

if TYPE_CHECKING:
    import websockets

    from tplus.types import UserLike


def compute_remaining(order: OrderResponse) -> int:
    # Deprecated: server-side open filtering is now supported; retained for backward compatibility.
    finalized = int(order.finalized_filled_quantity or 0)
    confirmed = int(order.confirmed_filled_quantity or 0)
    total_qty = int(order.quantity or 0)
    return max(0, total_qty - finalized - confirmed)


def encode_control_frame(
    request_id: str, payload: "Mapping[str, Any]", *, exclude_none: bool = False
) -> str:
    """One ``/control`` frame, serializing the request model straight to JSON.

    Going through ``model_dump()`` and then ``json.dumps()`` walks the whole request
    twice; pydantic renders it once.
    """
    ((variant, request),) = payload.items()
    body = (
        request.model_dump_json(exclude_none=exclude_none)
        if isinstance(request, BaseModel)
        else json.dumps(request)
    )
    return f'{{"request_id":{json.dumps(request_id)},"data":{{{json.dumps(variant)}:{body}}}}}'


def _batch_item_key(request_id: str, variant: str, asset_id: str, order_id: str) -> str:
    """The pending-control key of one batch item: its batch's request id and its order."""
    return f"item:{request_id}:{variant}:{asset_id}:{order_id}"


# How many bulk cancels a control connection keeps the per-order responses of; the
# oldest are dropped so a long-running bot does not grow.
_CONTROL_HISTORY_LIMIT = 1000


class OrderBookClient(AuthenticatedClient):
    """Client for HTTP + WebSocket interactions with the OMS.

    Order prices, trigger prices and quantities: a ``Decimal`` is in whole units
    (``Decimal("105400.25")`` quote per base unit, ``Decimal("0.15")`` base units) and is scaled
    by the market's ``book_price_decimals`` or ``book_quantity_decimals``. Any other type, or a
    value that does not scale to a whole ``u64``, raises :class:`~tplus.exceptions.ScaleError`.
    To send book units, build the request yourself and pass it to :meth:`send_order`.
    :class:`~tplus.model.order_trigger.TriggerAbove` and ``TriggerBelow`` take only a ``Decimal``
    or an ``int``. An ``int`` trigger price is book units for a prebuilt request, and these methods
    refuse it.

    Transfer and token liability repayment amounts are a ``Decimal`` in whole units, scaled to
    inventory units (``10**18``). Any other type, or a value that does not scale to a whole
    ``u256``, raises :class:`~tplus.exceptions.ScaleError`.

    Extra keyword-arguments for the underlying ``websockets.connect`` call can
    be supplied via *websocket_kwargs*; this lets tests tweak
    ``close_timeout`` (and other knobs) without modifying global defaults.

    ``use_ws_control=True`` sends order mutations over the ``/control`` WebSocket, which is
    deprecated, replaced by ``/stream``: pass ``use_ws_stream=True`` instead, which sends the
    same requests over ``/stream``.
    """

    def __init__(
        self,
        base_url: str = "http://localhost:3032",
        *,
        use_ws_control: bool = False,
        use_ws_stream: bool = False,
        **kwargs,
    ) -> None:
        super().__init__(base_url, **kwargs)
        # Cache Market details per asset to avoid repeated GET /market calls
        self._market_cache: dict[str, Market] = {}
        # When True, create/replace/cancel are sent via WS /control instead of HTTP
        if not isinstance(use_ws_control, bool):
            raise TypeError("use_ws_control must be a bool")
        if not isinstance(use_ws_stream, bool):
            raise TypeError("use_ws_stream must be a bool")
        # `/stream` carries the control channel too, so it replaces the `/control` socket.
        self._use_ws_stream: bool = use_ws_stream
        self._use_ws_control: bool = use_ws_control or use_ws_stream
        self._control_ws_path: str = "/stream" if use_ws_stream else "/control"
        # Events off `/stream`, then the error that ended the connection.
        self._stream_events: asyncio.Queue[StreamEvent | Exception] = asyncio.Queue(
            maxsize=_STREAM_EVENT_QUEUE_CAPACITY
        )
        self._subscribed_stream_events: asyncio.Queue[StreamEvent | Exception] | None = None
        self._stream_events_active = False
        # WS control connection state
        self._control_ws: websockets.WebSocketClientProtocol | None = None
        self._control_ws_task: asyncio.Task | None = None
        self._control_ws_lock: asyncio.Lock = asyncio.Lock()
        self._pending_control: dict[str, asyncio.Future] = {}
        self._pending_control_batches: dict[str, list[asyncio.Future]] = {}
        # Per-order responses of a bulk cancel, by request id: the server acks the
        # batch once and streams the outcomes afterwards, with nothing awaiting them.
        self._control_responses: dict[str, list[ControlOrderResponse]] = {}
        # Optional user callback for control channel state updates
        self._on_control_state: Callable[[str], None] | None = None
        self._last_user_action_nonce: int = 0

    @property
    def uses_ws_control(self) -> bool:
        """Whether create, replace, amend and cancel go over the ``/control`` WebSocket.

        Or over ``/stream`` with ``use_ws_stream=True``; ``/control`` is deprecated, replaced by
        ``/stream``.
        """
        return self._use_ws_control

    @cached_property
    def assets(self) -> AssetRegistryClient:
        """
        Public registry snapshot APIs served by OMS.
        """
        return AssetRegistryClient.from_client(self)

    async def create_market(self, asset_id: AssetIdentifier | str) -> dict[str, Any]:
        """Create a market for ``asset_id``, as the authenticated user.

        The endpoint is idempotent -- calling it for an already-existing
        market simply returns the current configuration. Starting a market
        needs the user to hold a balance of the asset, and costs fifty
        ordinary requests of the user's rate budget.

        Args:
            asset_id: Asset to create the market for. Strings are coerced
                to :class:`AssetIdentifier`.

        Returns:
            The OMS response describing the (possibly pre-existing) market.
        """
        if isinstance(asset_id, str):
            asset_id = AssetIdentifier(asset_id)
        message_dict = {"asset_id": asset_id.model_dump()}
        self.logger.debug(f"Creating Market for Asset {asset_id}")
        return await self._post(
            "/market/create", json_data=message_dict, request_timeout=MARKET_CREATE_TIMEOUT
        )

    async def get_market(self, asset_id: AssetIdentifier) -> Market:
        """Fetch a market description with simple per-asset caching.

        Args:
            asset_id: Asset whose market to fetch.

        Returns:
            The :class:`Market` describing the book's price/quantity decimals.

        Raises:
            ValueError: If the OMS response is missing required fields.
        """
        key = str(asset_id)
        if (cached := self._market_cache.get(key)) is not None:
            return cached

        response = await self._get(f"/market/{asset_id}", requires_auth=False)

        if "asset_id" not in response:
            raise ValueError(f"Invalid market data: {response}")

        market = parse_market(response)
        self._market_cache[key] = market
        return market

    async def get_market_details(self, asset_id: AssetIdentifier) -> MarketResponse:
        """Fetch a market's full description, including its fee schedule, from the OMS.

        Unlike :meth:`get_market`, which caches the decimals used to scale orders, this
        reads the OMS every time, so it sees values that change, such as the fee tiers.

        Args:
            asset_id: Asset whose market to fetch.
        """
        response = await self._get(f"/market/{asset_id}", requires_auth=False)
        return MarketResponse.model_validate(response)

    async def get_markets(
        self,
        *,
        page: int | None = None,
        limit: int | None = None,
        market_type: MarketTypeFilter | str | None = None,
    ) -> MarketsPage:
        """Fetch one page of markets.

        Args:
            page: Zero-based page to fetch. Defaults to the first page.
            limit: Markets per page. Defaults to a page big enough to hold them all.
            market_type: Keep only ``spot`` or ``margin`` markets; the server filters
                before paging. Defaults to every market.

        Returns:
            The :class:`MarketsPage` of active markets.

        Raises:
            ValueError: If ``market_type`` is neither ``spot`` nor ``margin``, in any case.
        """
        params = page_params(
            page if page is not None else 0,
            limit if limit is not None else MARKETS_PAGE_LIMIT,
            market_type=MarketTypeFilter(market_type).value if market_type is not None else None,
        )
        response = await self._get("/markets", params=params, requires_auth=False)
        return MarketsPage.model_validate(response)

    async def create_market_order(
        self,
        side: str,
        base_quantity: Decimal | None = None,
        quote_quantity: Decimal | None = None,
        fill_or_kill: bool = False,
        asset_id: AssetIdentifier | None = None,
        order_id: str | None = None,
        target: TradeTarget | None = None,
        max_trading_fees_rate: int | None = None,
        trigger: OrderTrigger | None = None,
        max_sellable_amount: Decimal | None = None,
        max_sellable_quantity: Decimal | None = None,
        user: "UserLike | None" = None,
    ) -> OrderOperationResponse:
        """Create a market order.

        Either ``base_quantity`` or ``quote_quantity`` should be supplied (not both).

        Prices, trigger prices and quantities are ``Decimal`` in whole units.

        Args:
            side: ``"Buy"`` or ``"Sell"``.
            base_quantity: Quantity of the base asset.
            quote_quantity: Quantity of the quote asset.
            fill_or_kill: If True, the entire order must fill or be cancelled.
            asset_id: Asset to trade.
            order_id: Optional caller-supplied order id. When omitted, tpluspy
                preserves its legacy generated id behavior.
            target: Optional sub-account / collateral target for the trade.
            max_trading_fees_rate: Optional maximum trading fee rate the
                caller is willing to pay (basis points; book-specific).
            trigger: Optional :class:`OrderTrigger` for conditional activation.
            max_sellable_amount: Slippage cap on quote spent. Pairs with
                ``base_quantity``.
            max_sellable_quantity: Slippage cap on base sold. Pairs with
                ``quote_quantity``.
        Returns:
            The :class:`OrderOperationResponse` from the OMS.

        Note:
            When ``use_ws_control=True`` was passed to the constructor, the
            request is sent over a persistent ``/control`` WebSocket; otherwise
            it is sent as ``POST /orders/create``.
        """
        user = self._resolve_user(user=user)
        # TODO: Fix the signature of this method so that `asset_id` is required.
        asset_id_unwrapped: AssetIdentifier = asset_id  # type: ignore

        validate_slippage_caps(
            base_quantity, quote_quantity, max_sellable_amount, max_sellable_quantity
        )

        order_id = validate_order_id(order_id or generate_order_id())
        market = await self.get_market(asset_id_unwrapped)
        base_qty_model = (
            MarketBaseQuantity(
                quantity=market.to_book_quantity(base_quantity, "base_quantity"),
                max_sellable_amount=(
                    market.to_book_price(max_sellable_amount, "max_sellable_amount")
                    if max_sellable_amount is not None
                    else None
                ),
            )
            if base_quantity is not None
            else None
        )
        quote_qty_model = (
            MarketQuoteQuantity(
                quantity=market.to_book_price(quote_quantity, "quote_quantity"),
                max_sellable_quantity=(
                    market.to_book_quantity(max_sellable_quantity, "max_sellable_quantity")
                    if max_sellable_quantity is not None
                    else None
                ),
            )
            if quote_quantity is not None
            else None
        )

        ob_request_payload = create_market_order_ob_request_payload(
            side=side,
            signer=user,
            book_quantity_decimals=market.book_quantity_decimals,
            book_price_decimals=market.book_price_decimals,
            asset_identifier=asset_id_unwrapped,
            order_id=order_id,
            base_quantity=base_qty_model,
            quote_quantity=quote_qty_model,
            fill_or_kill=fill_or_kill,
            trigger=trigger.to_book_units(market) if trigger is not None else None,
            target=target,
            max_trading_fees_rate=max_trading_fees_rate,
        )
        self.logger.debug(
            f"Sending Market Order (Asset {asset_id}): BaseQty={base_quantity}, QuoteQty={quote_quantity}, Side={side}, FOK={fill_or_kill}, OrderID={order_id}"
        )
        return await self.send_order(ob_request_payload, user=user)

    async def create_market_order_from_params(
        self, params: MarketOrderParams, user: "UserLike | None" = None
    ) -> OrderOperationResponse:
        """Create the market order ``params`` describes, as :meth:`create_market_order` does."""
        return await self.create_market_order(**dict(params), user=user)

    async def create_limit_order(
        self,
        quantity: Decimal,
        price: Decimal,
        side: str,
        time_in_force: GTC | GTD | IOC | None = None,
        asset_id: AssetIdentifier | None = None,
        order_id: str | None = None,
        target: TradeTarget | None = None,
        max_trading_fees_rate: int | None = None,
        trigger: OrderTrigger | None = None,
        user: "UserLike | None" = None,
        reduce_only: bool = False,
    ) -> OrderOperationResponse:
        """Create a limit order.

        Prices, trigger prices and quantities are ``Decimal`` in whole units.

        Args:
            quantity: Order quantity of the base asset.
            price: Limit price in the quote asset per base unit.
            side: ``"Buy"`` or ``"Sell"``.
            time_in_force: One of :class:`GTC`, :class:`IOC`, or :class:`GTD`.
                Defaults to GTC if omitted.
            asset_id: Asset to trade.
            order_id: Optional caller-supplied order id. When omitted, tpluspy
                preserves its legacy generated id behavior.
            target: Optional sub-account / collateral target for the trade.
            max_trading_fees_rate: Optional maximum trading fee rate the
                caller is willing to pay.
            trigger: Optional :class:`OrderTrigger` for conditional activation.
            reduce_only: When true, the order may only reduce an existing position.
        Returns:
            The :class:`OrderOperationResponse` from the OMS.

        Note:
            When ``use_ws_control=True`` was passed to the constructor, the
            request is sent over a persistent ``/control`` WebSocket; otherwise
            it is sent as ``POST /orders/create``.
        """
        user = self._resolve_user(user=user)
        # TODO: Fix the signature if this method such that `asset_id` is required.
        order_id, signed_message = await self.prepare_limit_order_request(
            asset_id,
            price,
            quantity,
            side,
            target,
            time_in_force,
            order_id=order_id,
            max_trading_fees_rate=max_trading_fees_rate,
            trigger=trigger,
            user=user,
            reduce_only=reduce_only,
        )

        self.logger.debug(
            f"Sending Limit Order (Asset {asset_id}): Qty={quantity}, Price={price}, Side={side}, OrderID={order_id}"
        )
        return await self.send_order(signed_message, user=user)

    async def create_limit_order_from_params(
        self, params: LimitOrderParams, user: "UserLike | None" = None
    ) -> OrderOperationResponse:
        """Create the limit order ``params`` describes, as :meth:`create_limit_order` does."""
        return await self.create_limit_order(**dict(params), user=user)

    async def send_order(
        self, create_order_request: CreateOrderRequest, user: "UserLike | None" = None
    ) -> OrderOperationResponse:
        """Send one signed order built in book units, unchanged.

        Args:
            create_order_request: The signed request, for example from
                :func:`~tplus.utils.limit_order.create_limit_order_ob_request_payload`.
            user: The user authenticating the REST request. Defaults to the client's user.

        Returns:
            The :class:`OrderOperationResponse` from the OMS.

        Note:
            When ``use_ws_control=True`` was passed to the constructor, the request is sent
            over the ``/control`` WebSocket; otherwise it is sent as ``POST /orders/create``.
        """
        user = self._resolve_user(user=user)
        if self._use_ws_control:
            payload = {"CreateOrderRequest": create_order_request}
            ws_resp = await self._control_ws_send(
                payload, expected_order_id=create_order_request.order.order_id, timeout=15.0
            )
            return self._extract_operation_response(ws_resp)

        resp = await self._post(
            "/orders/create", json_data=create_order_request.model_dump(), user=user
        )
        return OrderOperationResponse.model_validate(resp)

    async def prepare_limit_order_request(
        self,
        asset_id,
        price: Decimal,
        quantity: Decimal,
        side,
        target,
        time_in_force,
        max_trading_fees_rate: int | None = None,
        trigger: OrderTrigger | None = None,
        order_id: str | None = None,
        user: "UserLike | None" = None,
        reduce_only: bool = False,
    ):
        """Build and sign one limit order without sending it, for :meth:`send_multiple_orders`.

        Prices, trigger prices and quantities are ``Decimal`` in whole units.
        """
        user = self._resolve_user(user=user)
        asset_id_unwrapped: AssetIdentifier = asset_id  # type: ignore
        order_id = validate_order_id(order_id or generate_order_id())
        market = await self.get_market(asset_id_unwrapped)
        signed_message = create_limit_order_ob_request_payload(
            quantity=market.to_book_quantity(quantity),
            price=market.to_book_price(price),
            side=side,
            signer=user,
            book_quantity_decimals=market.book_quantity_decimals,
            book_price_decimals=market.book_price_decimals,
            asset_identifier=asset_id_unwrapped,
            order_id=order_id,
            time_in_force=time_in_force,
            target=target,
            max_trading_fees_rate=max_trading_fees_rate,
            trigger=trigger.to_book_units(market) if trigger is not None else None,
            reduce_only=reduce_only,
        )
        return order_id, signed_message

    async def create_sync_taker_order(
        self,
        quantity: Decimal,
        price: Decimal,
        side: str,
        asset_id: AssetIdentifier,
        order_id: str | None = None,
        target: TradeTarget | None = None,
        user: "UserLike | None" = None,
    ) -> OrderOperationResponse:
        """Create a sync taker: an IOC limit order routed across one sync book and the main book.

        The orderbook picks the sync book that would fill the most of the order, then walks
        that book and the main book together by price, the main book winning equal-price ties;
        sync liquidity is not taken first, and execution can run main, then sync, then main
        again. The sync-book leg is never settled in the CE inventory: the clearing engine
        derives a settlement from it (the market's own token against USD on that token's
        chain, under a vault settlement nonce it picks), with that market maker as settler,
        locks the caller's inventory and approves it; the maker receives the approval on
        ``/sync/pending-fills`` and executes it through its registered executor. The
        main-book share fills as regular fills.

        Prices and quantities are ``Decimal`` in whole units.

        Args:
            quantity: Order quantity of the base asset.
            price: Limit price in the quote asset per base unit.
            side: ``"Buy"`` or ``"Sell"``.
            asset_id: Asset to trade.
            order_id: Optional caller-supplied order id.
            target: Trade target; defaults to spot on the default cross-margin account (1).
                Sync takers must select a nonzero account.
        """
        user = self._resolve_user(user=user)
        order_id = validate_order_id(order_id or generate_order_id())
        market = await self.get_market(asset_id)
        signed_message = create_sync_taker_order_ob_request_payload(
            quantity=market.to_book_quantity(quantity),
            price=market.to_book_price(price),
            side=side,
            signer=user,
            book_quantity_decimals=market.book_quantity_decimals,
            book_price_decimals=market.book_price_decimals,
            asset_identifier=asset_id,
            order_id=order_id,
            target=target,
        )
        self.logger.debug(
            f"Sending Sync Taker Order (Asset {asset_id}): Qty={quantity}, Price={price}, Side={side}, OrderID={order_id}"
        )
        resp = await self._post("/orders/create", json_data=signed_message.model_dump(), user=user)
        return OrderOperationResponse.model_validate(resp)

    async def create_sync_book(
        self, asset_id: AssetIdentifier, user: "UserLike | None" = None
    ) -> CreateSyncBookResponse:
        """Create the caller's sync book on one market (``POST /sync_book/create``).

        The caller must be registered as a market maker. Quotes posted afterwards with
        :meth:`create_sync_quote_order` rest in this book only. A market maker holds at most
        one sync book per market: the reply's ``status`` is ``CREATED`` when this call made
        it and ``ALREADY_EXISTED`` when the caller already had one, left untouched.
        """
        user = self._resolve_user(user=user)
        resp = await self._post(
            "/sync_book/create", json_data={"asset_id": str(asset_id)}, user=user
        )
        return CreateSyncBookResponse.model_validate(resp)

    async def create_sync_quote_order(
        self,
        quantity: Decimal,
        price: Decimal,
        side: str,
        asset_id: AssetIdentifier,
        order_id: str | None = None,
        target: TradeTarget | None = None,
        time_in_force: SyncTimeInForce | None = None,
        user: "UserLike | None" = None,
    ) -> OrderOperationResponse:
        """Post a market maker's quote in its own sync book (see :meth:`create_sync_book`).

        ``time_in_force`` is :class:`~tplus.model.sync_order.SyncGTC` (the default) or
        :class:`~tplus.model.sync_order.SyncGTD`.

        Prices and quantities are ``Decimal`` in whole units.
        """
        user = self._resolve_user(user=user)
        order_id = validate_order_id(order_id or generate_order_id())
        market = await self.get_market(asset_id)
        signed_message = create_sync_quote_order_ob_request_payload(
            quantity=market.to_book_quantity(quantity),
            price=market.to_book_price(price),
            side=side,
            signer=user,
            book_quantity_decimals=market.book_quantity_decimals,
            book_price_decimals=market.book_price_decimals,
            asset_identifier=asset_id,
            order_id=order_id,
            target=target,
            time_in_force=time_in_force,
        )
        resp = await self._post("/orders/create", json_data=signed_message.model_dump(), user=user)
        return OrderOperationResponse.model_validate(resp)

    async def send_multiple_orders(self, create_order_requests: list[CreateOrderRequest]):
        """Create several orders in one request (``POST /orders/batch-create``).

        Over the control WebSocket the server acks once and streams one
        ``CreateOrderResponse`` per order; they are gathered into the same response shape.
        There, a batch naming one market and client order id twice raises
        :class:`ValueError` before anything is sent.
        """
        request = BatchCreateOrderRequest(orders=create_order_requests)
        if self._use_ws_control:
            return await self._control_ws_send_batch(request)

        batch_order_response_data = await self._request(
            "POST", "/orders/batch-create", json_data=request.model_dump()
        )
        return parse_batch_order_response(batch_order_response_data)

    async def prepare_replace_order_request(
        self,
        original_order_id: str,
        asset_id: AssetIdentifier,
        new_quantity: Decimal,
        new_price: Decimal,
        new_trigger: TriggerAbove | TriggerBelow | None = None,
        user: "UserLike | None" = None,
        additional_signers: "list[UserLike] | None" = None,
    ) -> ReplaceOrderRequestPayload:
        """Build and sign one replace without sending it, for :meth:`replace_multiple_orders`.

        Takes the same arguments as :meth:`replace_order`; see there for their meaning.

        Prices, trigger prices and quantities are ``Decimal`` in whole units.
        """
        user = self._resolve_user(user=user)
        validate_order_id(original_order_id)
        market = await self.get_market(asset_id)
        return create_replace_order_ob_request_payload(
            original_order_id=original_order_id,
            asset_identifier=asset_id,
            signer=user,
            new_price=market.to_book_price(new_price, "new_price", "replace_multiple_orders"),
            new_quantity=market.to_book_quantity(
                new_quantity, "new_quantity", "replace_multiple_orders"
            ),
            new_trigger=(
                new_trigger.to_book_units(market, "replace_multiple_orders")
                if new_trigger is not None
                else None
            ),
            book_price_decimals=market.book_price_decimals,
            book_quantity_decimals=market.book_quantity_decimals,
            additional_signers=additional_signers,
        )

    async def replace_multiple_orders(
        self,
        replace_requests: list[ReplaceOrderRequestPayload],
        user: "UserLike | None" = None,
    ) -> BatchReplaceOrderRequestResponse:
        """Replace up to 50 open orders in one request (``PATCH /orders/batch-replace``).

        Each item is validated and authorized like a single :meth:`replace_order`, so one
        rejected item never stops the others. The OMS groups the items by market and sends
        one message per orderbook, so a refresh of many quotes costs one round-trip per
        market. Results come back one per item, in submission order. A batch naming the
        same order id twice is rejected as a whole. Over the control WebSocket the server
        acks once and streams one ``ReplaceOrderResponse`` per item; they are gathered into
        the same response shape.
        """
        request = BatchReplaceOrderRequest(replaces=replace_requests)
        if self._use_ws_control:
            return await self._control_ws_send_replace_batch(request)

        response_data = await self._request(
            "PATCH", "/orders/batch-replace", json_data=request.model_dump(), user=user
        )
        return parse_batch_replace_response(response_data)

    async def cancel_order(
        self, order_id: str, asset_id: AssetIdentifier, user: "UserLike | None" = None
    ) -> OrderOperationResponse:
        """Cancel a previously submitted order.

        Args:
            order_id: ID returned by the original create call.
            asset_id: Asset the order belongs to.

        Returns:
            The :class:`OrderOperationResponse` from the OMS.
        """
        user = self._resolve_user(user=user)
        validate_order_id(order_id)
        request = create_cancel_order_ob_request_payload(
            order_id=order_id, asset_identifier=asset_id, signer=user
        )
        self.logger.debug(f"Sending Cancel Order Request: OrderID={order_id}, Asset={asset_id}")
        if self._use_ws_control:
            payload = {"CancelOrderRequest": request}
            ws_resp = await self._control_ws_send(payload, expected_order_id=order_id, timeout=10.0)
            return self._extract_operation_response(ws_resp)
        resp = await self._delete("/orders/cancel", json_data=request.model_dump(), user=user)
        return OrderOperationResponse.model_validate(resp)

    async def get_orders(
        self,
        order_id: str,
        asset_id: AssetIdentifier | None = None,
        user: "UserLike | None" = None,
    ) -> list[OrderResponse]:
        """Every order the user holds under a client order ID (``GET /orders/lookup/all``).

        Live and recently ended orders, sorted by market, then within a market the ended
        orders that used the ID before, in the order the book admitted them, and the order
        holding the ID now last, so within one market the last one is the live or newest
        incarnation (the ended ones by admission time, ``tplus_order_id`` breaking a tie).
        ``asset_id`` restricts the lookup to one market. An ID the OMS does not hold
        returns an empty list.
        """
        validate_order_id(order_id)
        params = {"order_id": order_id}
        if asset_id is not None:
            params["asset_id"] = str(asset_id)
        response: Any = await self._get("/orders/lookup/all", params=params, user=user)
        if not isinstance(response, list):
            raise ValueError(
                f"Expected a list of orders from /orders/lookup/all, got: {response!r}"
            )
        return [OrderResponse.model_validate(order) for order in response]

    async def get_order(self, order_id: str, user: "UserLike | None" = None) -> OrderResponse:
        """Look up one of the user's orders by ID (``GET /orders/lookup``).

        The order holding the ID now, the last one :meth:`get_orders` lists.
        """
        validate_order_id(order_id)
        response = await self._get("/orders/lookup", params={"order_id": order_id}, user=user)
        return OrderResponse.model_validate(response)

    async def cancel_orders(
        self, order_ids: list[str], user: "UserLike | None" = None
    ) -> BatchCancelResponse:
        """Cancel several orders in one request (``DELETE /orders/cancel-batch``).

        Always goes over REST: the control channel answers a bulk cancel with a bare
        ``submitted`` ack instead of this dispatch outcome. Use
        :meth:`cancel_orders_via_control` for that channel.
        """
        request = BatchCancelRequest(order_ids=[validate_order_id(oid) for oid in order_ids])
        response = await self._delete(
            "/orders/cancel-batch", json_data=request.model_dump(), user=user
        )
        return BatchCancelResponse.model_validate(response)

    async def cancel_all_orders(
        self, user: "UserLike | None" = None, *, sub_account: int | None = None
    ) -> CancelAllOrdersResponse:
        """Cancel every open order of the user in every market, answering before they land.

        With ``sub_account``, only that sub-account's orders: the others stay open. The OMS
        refuses 0, the Funding account, and a sub-account the user does not have, and
        cancels nothing.
        """
        response = await self._delete(
            "/orders/cancel-all", params=page_params(None, None, sub_account=sub_account), user=user
        )
        return CancelAllOrdersResponse.model_validate(response)

    async def cancel_all_orders_for_asset(
        self,
        asset_id: AssetIdentifier,
        user: "UserLike | None" = None,
        *,
        sub_account: int | None = None,
    ) -> CancelAllOrdersResponse:
        """Cancel every open order of the user in one market, answering before they land.

        ``sub_account`` limits it as in :meth:`cancel_all_orders`.
        """
        response = await self._delete(
            f"/orders/cancel-all/{asset_id}",
            params=page_params(None, None, sub_account=sub_account),
            user=user,
        )
        return CancelAllOrdersResponse.model_validate(response)

    async def cancel_all_after(
        self, sub_account: int, timeout_ms: int, user: "UserLike | None" = None
    ) -> CancelAllAfterResponse:
        """Arm, re-arm or (``timeout_ms=0``) disarm a sub-account's cancel-all countdown.

        Unless armed again within ``timeout_ms`` (5,000 to 600,000), the OMS cancels every
        open order of the sub-account. The countdown does not survive an OMS restart; a
        stopping OMS cancels the orders of every sub-account with one armed.
        """
        response = await self._post(
            "/orders/cancel-all/after",
            json_data={"sub_account": sub_account, "timeout_ms": timeout_ms},
            user=user,
        )
        return CancelAllAfterResponse.model_validate(response)

    async def cancel_orders_via_control(
        self,
        order_ids: list[str],
        *,
        request_id: str | None = None,
        timeout: float = 10.0,
    ) -> BatchCancelSubmission:
        """Cancel several orders with one ``BatchCancelRequest`` on the ``/control`` channel.

        Returns once the OMS acknowledges the batch as ``submitted``. The per-order
        ``CancelOrderResponse`` events arrive afterwards on this connection and are
        collected under the returned ``request_id``; see :meth:`control_responses`.
        An ID the OMS does not own is dropped silently and never answered. A batch the
        OMS refuses outright, such as with ``SERVER_BUSY``, raises the matching
        :class:`~tplus.exceptions.OmsError` instead of an acknowledgement.

        ``request_id`` is the envelope's correlation id; one is generated when omitted.
        Requires ``use_ws_control=True``.
        """
        request = BatchCancelRequest(order_ids=[validate_order_id(oid) for oid in order_ids])
        if not self._use_ws_control:
            raise RuntimeError("cancel_orders_via_control needs use_ws_control=True")
        await self._ensure_control_ws()
        if not self._control_ws:
            raise RuntimeError("WS control not connected")
        request_id = request_id or uuid.uuid4().hex
        self._control_responses[request_id] = []
        while len(self._control_responses) > _CONTROL_HISTORY_LIMIT:
            self._control_responses.pop(next(iter(self._control_responses)))
        try:
            ack = await self._control_ws_send_ack(
                {"BatchCancelRequest": request}, request_id=request_id, timeout=timeout
            )
        except BaseException:
            self._control_responses.pop(request_id, None)
            raise
        status = ack.get("request", {}).get("status") if isinstance(ack, dict) else None
        return BatchCancelSubmission(request_id=request_id, status=str(status))

    def control_responses(self, request_id: str) -> list[ControlOrderResponse]:
        """The per-order responses received so far for a bulk cancel's ``request_id``."""
        return list(self._control_responses.get(request_id, []))

    async def wait_control_responses(
        self, request_id: str, count: int, *, timeout: float = 10.0
    ) -> list[ControlOrderResponse]:
        """Wait until ``count`` per-order responses have arrived for ``request_id``.

        Raises :class:`asyncio.TimeoutError` with whatever arrived still readable through
        :meth:`control_responses`, so a caller can assert that a dropped ID stays silent.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while len(self._control_responses.get(request_id, [])) < count:
            if loop.time() >= deadline:
                received = len(self._control_responses.get(request_id, []))
                raise asyncio.TimeoutError(
                    f"{received} of {count} responses for request {request_id} within {timeout}s"
                )
            await asyncio.sleep(0.05)
        return self.control_responses(request_id)

    async def replace_order(
        self,
        original_order_id: str,
        asset_id: AssetIdentifier,
        new_quantity: Decimal,
        new_price: Decimal,
        new_trigger: TriggerAbove | TriggerBelow | None = None,
        user: "UserLike | None" = None,
        additional_signers: "list[UserLike] | None" = None,
        request_timestamp_ns: int | None = None,
    ) -> tuple[OrderOperationResponse, int]:
        """Replace an existing open order, signing its complete terms, quantity and price both.

        Prices, trigger prices and quantities are ``Decimal`` in whole units.

        Args:
            original_order_id: ID of the order to replace. Must still be open.
            asset_id: Asset the order belongs to.
            new_quantity: Effective lifetime-total quantity of the base asset, filled part
                included.
            new_price: Effective limit price in the quote asset per base unit.
            new_trigger: Effective trigger state. ``None`` means the order has no trigger; a
                replacement on a trigger order must restate the trigger to keep it.
            additional_signers: Optional cosigners that also sign the replace payload.
            request_timestamp_ns: The order's revision once the replace applies. Defaults to now.

        Returns:
            The :class:`OrderOperationResponse` from the OMS, and the replacement's
            ``timestamp_ns``: the authorization revision the order now rests on, which a later
            :meth:`amend_order` must quote as ``expected_authorization_revision``.
        """
        user = self._resolve_user(user=user)
        validate_order_id(original_order_id)
        market = await self.get_market(asset_id)
        signed_message = create_replace_order_ob_request_payload(
            original_order_id=original_order_id,
            asset_identifier=asset_id,
            signer=user,
            new_price=market.to_book_price(new_price, "new_price", "replace_multiple_orders"),
            new_quantity=market.to_book_quantity(
                new_quantity, "new_quantity", "replace_multiple_orders"
            ),
            new_trigger=(
                new_trigger.to_book_units(market, "replace_multiple_orders")
                if new_trigger is not None
                else None
            ),
            book_price_decimals=market.book_price_decimals,
            book_quantity_decimals=market.book_quantity_decimals,
            additional_signers=additional_signers,
            request_timestamp_ns=request_timestamp_ns,
        )
        self.logger.debug(
            f"Sending Replace Order for original OrderID {original_order_id} (Asset {asset_id}): "
            f"New Qty={new_quantity}, New Price={new_price}"
        )
        if self._use_ws_control:
            payload = {"ReplaceOrderRequest": signed_message}
            ws_resp = await self._control_ws_send(
                payload,
                expected_order_id=original_order_id,
                timeout=15.0,
                exclude_none=True,
            )
            result = self._extract_operation_response(ws_resp)
        else:
            resp = await self._patch(
                "/orders/replace",
                json_data=signed_message.model_dump(exclude_none=True),
                user=user,
            )
            result = OrderOperationResponse.model_validate(resp)
        return result, signed_message.request.timestamp_ns

    async def replace_order_from_params(
        self,
        params: ReplaceOrderParams,
        user: "UserLike | None" = None,
        additional_signers: "list[UserLike] | None" = None,
        request_timestamp_ns: int | None = None,
    ) -> tuple[OrderOperationResponse, int]:
        """Replace an order with the terms ``params`` describes, as :meth:`replace_order` does."""
        return await self.replace_order(
            **dict(params),
            user=user,
            additional_signers=additional_signers,
            request_timestamp_ns=request_timestamp_ns,
        )

    async def amend_order(
        self,
        order_id: str,
        asset_id: AssetIdentifier,
        new_quantity: Decimal,
        expected_authorization_revision: int | None = None,
        user: "User | None" = None,
        request_timestamp_ns: int | None = None,
    ) -> OrderOperationResponse:
        """Lower a resting order's lifetime-total quantity, without signing new terms.

        Prices and quantities are ``Decimal`` in whole units.

        Args:
            order_id: ID of the order to amend. Must still be open.
            asset_id: Asset the order belongs to.
            new_quantity: New lifetime-total quantity of the base asset, filled part included.
            expected_authorization_revision: The timestamp of the order's last replace or
                amend, or ``None`` for its original terms. A stale revision is refused.
            request_timestamp_ns: The order's revision once the amend applies. Defaults to now.

        Returns:
            The :class:`OrderOperationResponse` from the OMS.
        """
        user = self._resolve_user(user=user)
        payload = await self.prepare_amend_order_request(
            order_id,
            asset_id,
            new_quantity,
            expected_authorization_revision=expected_authorization_revision,
            user=user,
            request_timestamp_ns=request_timestamp_ns,
        )
        self.logger.debug(
            f"Sending Amend Order for OrderID {order_id} (Asset {asset_id}): New Qty={new_quantity}"
        )
        if self._use_ws_control:
            ws_resp = await self._control_ws_send(
                {"AmendOrderRequest": payload}, expected_order_id=order_id, timeout=15.0
            )
            return self._extract_operation_response(ws_resp)
        resp = await self._patch("/orders/amend", json_data=payload, user=user)
        return OrderOperationResponse.model_validate(resp)

    async def amend_order_from_params(
        self,
        params: AmendOrderParams,
        user: "User | None" = None,
        request_timestamp_ns: int | None = None,
    ) -> OrderOperationResponse:
        """Amend an order to the terms ``params`` describes, as :meth:`amend_order` does."""
        return await self.amend_order(
            **dict(params), user=user, request_timestamp_ns=request_timestamp_ns
        )

    async def prepare_amend_order_request(
        self,
        order_id: str,
        asset_id: AssetIdentifier,
        new_quantity: Decimal,
        expected_authorization_revision: int | None = None,
        user: "User | None" = None,
        request_timestamp_ns: int | None = None,
    ) -> dict[str, Any]:
        """Build one amend without sending it, for :meth:`amend_multiple_orders`.

        Takes the same arguments as :meth:`amend_order`; see there for their meaning.

        Prices and quantities are ``Decimal`` in whole units.
        """
        user = self._resolve_user(user=user)
        validate_order_id(order_id)
        market = await self.get_market(asset_id)
        return create_amend_order_ob_request_payload(
            order_id=order_id,
            asset_identifier=asset_id,
            user_id=user.public_key,
            new_quantity=market.to_book_quantity(
                new_quantity, "new_quantity", "amend_multiple_orders"
            ),
            book_quantity_decimals=market.book_quantity_decimals,
            expected_authorization_revision=expected_authorization_revision,
            request_timestamp_ns=request_timestamp_ns,
        )

    async def amend_multiple_orders(
        self,
        amend_requests: list[dict[str, Any]],
        user: "UserLike | None" = None,
    ) -> BatchAmendOrderRequestResponse:
        """Lower the quantity of up to 50 open orders in one request (``PATCH /orders/batch-amend``).

        Each item is validated and authorized like a single :meth:`amend_order`, so one
        rejected item never stops the others. The OMS groups the items by market and sends
        one message per orderbook, so shrinking many quotes costs one round-trip per
        market. Results come back one per item, in submission order. A batch naming the
        same order id twice is rejected as a whole. Over the control WebSocket the server
        acks once and streams one ``AmendOrderResponse`` per item; they are gathered into
        the same response shape. Build the items with :meth:`prepare_amend_order_request`.
        """
        request = BatchAmendOrderRequest(amends=amend_requests)
        if self._use_ws_control:
            return await self._control_ws_send_amend_batch(request)

        response_data = await self._request(
            "PATCH", "/orders/batch-amend", json_data=request.model_dump(), user=user
        )
        return parse_batch_amend_response(response_data)

    def parse_user_trades(self, trades_data: list[dict[str, Any]]) -> list[UserTrade]:
        """Parse user trade data into UserTrade objects."""
        return parse_user_trades(trades_data)

    # User trades and public market data (klines, depth, public trades, tickers) live on
    # MarketDataClient; the OMS only retains the live user-trade WS streams below.

    async def get_user_position_for_asset(
        self,
        asset_id: AssetIdentifier,
        user: UserType | None = None,
        *,
        sub_account: int | None = None,
    ) -> list[PositionResponse]:
        """
        Get positions for the authenticated user on a single asset.
        Returns an empty list if the user is not yet known to the OMS.
        """
        public_key = self._validate_user_public_key(user=user)
        endpoint = f"/positions/{public_key}/{asset_id}"
        params = {"sub_account": sub_account} if sub_account is not None else None
        try:
            data = await self._get(endpoint, params=params, user=user)
        except NotFoundError:
            return []
        return parse_positions_page(data).positions

    async def get_user_positions(
        self,
        user: UserType | None = None,
        *,
        sub_account: int | None = None,
        page: int | None = None,
        limit: int | None = None,
    ) -> list[PositionResponse]:
        """
        Get open positions for the authenticated user.
        Returns empty list if user is not yet known to the OMS.
        """
        page_result = await self.get_user_positions_page(
            sub_account=sub_account, page=page, limit=limit, user=user
        )
        return page_result.positions

    async def get_user_positions_page(
        self,
        *,
        sub_account: int | None = None,
        page: int | None = None,
        limit: int | None = None,
        user: UserType | None = None,
    ) -> UserPositionsPage:
        """Fetch one page of user positions with pagination metadata (`has_next_page`, etc.)."""
        public_key = self._validate_user_public_key(user=user)
        endpoint = f"/positions/{public_key}"
        params = page_params(page, limit, sub_account=sub_account)
        try:
            data = await self._get(endpoint, params=params, user=user)
        except NotFoundError:
            return parse_positions_page([])
        return parse_positions_page(data)

    async def get_user_orders(
        self,
        user: UserType | None = None,
        *,
        page: int | None = None,
        limit: int | None = None,
        open_only: bool | None = None,
    ) -> tuple[list[OrderResponse], dict[str, Any]]:
        """
        Get orders for the authenticated user, newest first, only the open ones with ``open_only``.
        Returns `(orders, raw_page)` where `raw_page` carries pagination metadata.
        Returns empty results if user is not yet known to the OMS.
        """
        public_key = self._validate_user_public_key(user=user)
        endpoint = f"/orders/user/{public_key}"
        self.logger.debug(f"Getting Orders for user {public_key}")
        try:
            response_data = await self._get(
                endpoint, params=page_params(page, limit, open_only=open_only), user=user
            )
        except NotFoundError:
            return [], {}

        if isinstance(response_data, dict) and "error" in response_data:
            self.logger.error(
                f"Received error when fetching user orders: {response_data['error']}. Check authentication."
            )
            return [], {}

        if isinstance(response_data, dict):
            return parse_orders(response_data.get("orders", [])), response_data
        if isinstance(response_data, list):
            return parse_orders(response_data), {"orders": response_data}

        self.logger.error(
            f"Unexpected response type when fetching user orders: {type(response_data).__name__}."
        )
        return [], {}

    async def get_user_orders_for_book(
        self,
        asset_id: AssetIdentifier,
        *,
        page: int | None = None,
        limit: int | None = None,
        open_only: bool | None = None,
        user: UserType | None = None,
    ) -> list[OrderResponse]:
        """
        Get orders for a specific asset for the authenticated user (async).
        Handles 404 with empty list as "no orders" gracefully.
        """
        public_key = self._validate_user_public_key(user=user)
        endpoint = f"/orders/user/{public_key}/{asset_id}"
        params_dict: dict[str, Any] | None = None
        if page is not None or limit is not None or open_only is not None:
            params_dict = {
                "page": 0 if page is None else int(page),
                "limit": 1000 if limit is None else int(limit),
            }
            if open_only is not None:
                params_dict["open_only"] = bool(open_only)
        self.logger.debug(f"Getting Orders for user {public_key}, asset {asset_id}")
        try:
            response_data = await self._get(endpoint, params=params_dict, user=user)

            if isinstance(response_data, dict) and "error" in response_data:
                self.logger.error(
                    f"Received error when fetching orders for book {asset_id}: {response_data['error']}"
                )
                return []
            if not isinstance(response_data, list):
                self.logger.error(
                    f"Unexpected response type for book orders {asset_id}. Expected list, got {type(response_data).__name__}."
                )
                return []

        except NotFoundError:
            # Structured 404 from the new error format -- treat as "no orders".
            self.logger.debug(
                f"Received NotFoundError for {endpoint} (User: {public_key}, Asset: {asset_id}). "
                f"Treating as empty order list."
            )
            return []

        except httpx.HTTPStatusError as e:
            if e.response.status_code == 404 and e.request.url.path == endpoint:
                try:
                    content = e.response.json()
                    if isinstance(content, list) and not content:
                        self.logger.debug(
                            f"Received 404 with empty list for {endpoint} (User: {public_key}, Asset: {asset_id}). "
                            f"This is expected if the user has no orders for this asset yet. Treating as success with no orders."
                        )
                        return []
                    else:
                        self.logger.warning(
                            f"Received 404 for {endpoint} (User: {public_key}, Asset: {asset_id}), "
                            f"but response body was not an empty list as expected for 'no orders'. Body: {e.response.text[:200]}"
                        )
                except json.JSONDecodeError:
                    self.logger.warning(
                        f"Received 404 for {endpoint} (User: {public_key}, Asset: {asset_id}), "
                        f"but response body was not valid JSON. Body: {e.response.text[:200]}"
                    )
            raise e

        parsed_orders = parse_orders(response_data)
        return parsed_orders

    async def get_open_orders_for_book(
        self, asset_id: AssetIdentifier, *, limit: int = 1000, max_pages: int = 50
    ) -> list[OrderResponse]:
        """Return open orders directly from server (source of truth)."""
        page = 0
        open_orders: list[OrderResponse] = []
        while page < max_pages:
            parsed = await self.get_user_orders_for_book(
                asset_id, page=page, limit=limit, open_only=True
            )
            open_orders.extend(parsed)
            if len(parsed) < limit:
                break
            page += 1
        return open_orders

    # ------------------------------------------------------------------
    # Optional persistent WebSocket control channel for create/replace/cancel
    # ------------------------------------------------------------------
    async def _ensure_control_ws(self) -> None:
        if not self._use_ws_control:
            return
        if self._control_ws and not getattr(self._control_ws, "closed", False):
            return
        async with self._control_ws_lock:
            if self._control_ws and not getattr(self._control_ws, "closed", False):
                return
            # Finish the old connection's cleanup before starting another reader.
            if self._control_ws_task is not None:
                await self._control_ws_task
            attempt = 0
            delay = 0.5
            while True:
                try:
                    websocket_cm = await self._open_ws(
                        self._control_ws_path, ws_kwargs={"subprotocols": [CONTROL_WS_PROTOCOL]}
                    )
                    self._control_ws = await websocket_cm.__aenter__()  # type: ignore[attr-defined]
                    if self._use_ws_stream:
                        self._stream_events = asyncio.Queue(maxsize=_STREAM_EVENT_QUEUE_CAPACITY)
                    callback = self._on_control_state
                    if callback is not None:
                        try:
                            callback("connected")
                        except Exception:
                            pass
                    self._control_ws_task = asyncio.create_task(self._control_ws_reader())
                    break
                except Exception as err:
                    attempt += 1
                    rejected_status_code = resolve_rejected_status_code(err)
                    max_attempts = CONTROL_WS_MAX_ATTEMPTS
                    if rejected_status_code is not None:
                        max_attempts = CONTROL_WS_MAX_ATTEMPTS_BY_STATUS.get(
                            rejected_status_code, CONTROL_WS_MAX_ATTEMPTS
                        )

                    if attempt >= max_attempts:
                        raise

                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 5.0)

    async def _control_ws_reader(self) -> None:
        stream_error: Exception | None = None
        stream_events = self._stream_events
        try:
            ws = self._control_ws
            if ws is None:
                return
            async for message in ws:
                try:
                    frame = ControlWSFrame.parse(message)
                    if frame.is_heartbeat:
                        continue

                    if (
                        self._use_ws_stream
                        and frame.request_id is None
                        and frame.error is not None
                        and (
                            frame.channel not in (None, "control")
                            or frame.error.get("code") == "RESYNC_REQUIRED"
                        )
                    ):
                        stream_error = self._control_ws_error(frame.error)
                        break

                    if frame.type == "event" and frame.channel not in (None, "control"):
                        stream_events.put_nowait(StreamEvent.model_validate(frame.model_dump()))
                        continue

                    # A bulk cancel is answered by its ack alone, so the ack completes
                    # that request; every other ack precedes the response its request
                    # awaits and is skipped.
                    if frame.is_ack:
                        if self._resolve_ack(frame) and frame.channel == "stream":
                            self._subscribed_stream_events = stream_events
                        continue

                    # Admission errors are raised before any order response exists,
                    # so the request id is the only thing they can be routed on.
                    if frame.request_id is not None and not frame.is_ack:
                        if frame.error is not None and self._reject_request(frame):
                            continue

                        if self._resolve_request(frame):
                            continue

                    payload = frame.order_payload
                    if payload is not None and not self._resolve_order(frame.request_id, payload):
                        self._collect_response(frame.request_id, payload)
                except asyncio.QueueFull as err:
                    stream_error = ConnectionError(
                        "The /stream consumer fell behind; resync required"
                    )
                    raise stream_error from err
                except Exception as err:
                    # Ignore malformed messages; futures will timeout
                    self.logger.debug(f"Control WS reader parse error: {err}")
            if stream_error is not None:
                raise stream_error
        except Exception as e:
            # Fail all pending futures on connection drop
            for _, fut in list(self._pending_control.items()):
                if not fut.done():
                    fut.set_exception(e)
            self._pending_control.clear()
            for futures in self._pending_control_batches.values():
                for fut in futures:
                    if not fut.done():
                        fut.set_exception(e)
            self._pending_control_batches.clear()
            self._control_responses.clear()
        finally:
            try:
                if self._control_ws and not getattr(self._control_ws, "closed", False):
                    await self._control_ws.close()
            except Exception:
                pass
            self._control_ws = None
            self._control_ws_task = None
            if self._use_ws_stream:
                # Subscriptions end with the socket: the consumer must subscribe again.
                if stream_events.full():
                    stream_events.get_nowait()
                stream_events.put_nowait(
                    stream_error or ConnectionError("The /stream connection closed")
                )
            callback = self._on_control_state
            if callback is not None:
                try:
                    callback("disconnected")
                except Exception:
                    pass

    def _reject_request(self, frame: ControlWSFrame) -> bool:
        """Fail whatever awaits *frame*, returning whether anything was awaiting it.

        That is a single request's response, a bulk cancel's ``submitted`` ack, or
        every per-order response of a batch.
        """
        exc = self._control_ws_error(frame.error or {})
        for key in (f"request:{frame.request_id}", f"ack:{frame.request_id}"):
            fut = self._pending_control.pop(key, None)
            if fut is not None and not fut.done():
                fut.set_exception(exc)
                return True

        batch = self._pending_control_batches.pop(frame.request_id or "", [])
        for batch_fut in batch:
            if not batch_fut.done():
                batch_fut.set_exception(exc)

        return bool(batch)

    def _resolve_ack(self, frame: ControlWSFrame) -> bool:
        """Complete a request waiting for the ``submitted`` ack itself, if any."""
        fut = self._pending_control.pop(f"ack:{frame.request_id}", None)
        if fut is None or fut.done():
            return False
        fut.set_result(frame.data)
        return True

    def _collect_response(self, request_id: str | None, payload: dict[str, Any]) -> None:
        """Keep a per-order response nothing awaited under the bulk cancel it answers, if any."""
        responses = self._control_responses.get(request_id or "")
        if responses is None:
            self.logger.debug(
                f"Dropping a control response that answers no pending request: request_id={request_id}"
            )
            return
        response = ControlOrderResponse.from_payload(payload)
        if response is not None:
            responses.append(response)

    def _resolve_request(self, frame: ControlWSFrame) -> bool:
        """Complete the future awaiting *frame*, returning whether one was awaiting it."""
        fut = self._pending_control.pop(f"request:{frame.request_id}", None)
        if fut is None or fut.done():
            return False

        if frame.data is None:
            fut.set_exception(ValueError(f"Control WS response missing data: {frame}"))
        else:
            fut.set_result(frame.data)

        return True

    def _resolve_order(self, request_id: str | None, payload: dict[str, Any]) -> bool:
        """Complete the batch item *payload* answers, returning whether one was pending.

        A batch's request id fans out into one terminal response per submitted order, so
        an item is keyed by the request id and the order: the order tells a batch's items
        apart, the request id tells apart two batches that name one order.
        """
        if request_id is None:
            return False
        key_parts = self._control_response_order_id(payload)
        if key_parts is None:
            return False

        variant, asset_id, order_id = key_parts
        fut = self._pending_control.pop(
            _batch_item_key(request_id, variant, asset_id, order_id), None
        )
        if fut is not None and not fut.done():
            fut.set_result(payload)
            return True
        return False

    @staticmethod
    def _control_ws_error(error: dict[str, Any]) -> Exception:
        code = str(error.get("code", "UNKNOWN"))
        status_code = CONTROL_WS_ERROR_STATUS.get(code, 400)
        return from_error_body(error, status_code)

    def _control_response_order_id(self, data: dict[str, Any]) -> tuple[str, str, str] | None:
        if not isinstance(data, dict) or len(data) != 1:
            return None
        variant, content = next(iter(data.items()))
        if not isinstance(content, dict):
            return None
        response = content.get("response")
        if not isinstance(response, dict):
            return None
        oid = response.get("order_id")
        asset_id = (
            data.get("asset_id")
            if isinstance(data.get("asset_id"), str)
            else content.get("asset_id")
        )
        if oid is None or asset_id is None:
            return None
        return str(variant), str(asset_id), str(oid)

    async def _control_ws_send(
        self,
        payload: dict[str, Any],
        *,
        expected_order_id: str,
        timeout: float = 5.0,
        exclude_none: bool = False,
    ) -> dict[str, Any]:
        await self._ensure_control_ws()
        # If connection couldn't be established, fallback
        if not self._control_ws:
            raise RuntimeError("WS control not connected")
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        if len(payload) != 1:
            raise ValueError("Invalid WS control payload shape")
        request_id = uuid.uuid4().hex
        key = f"request:{request_id}"
        self._pending_control[key] = fut
        try:
            await self._control_ws.send(
                encode_control_frame(request_id, payload, exclude_none=exclude_none)
            )
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            # Ensure cleanup if the send raised or the wait timed out.
            self._pending_control.pop(key, None)
            if not fut.done():
                fut.cancel()

    async def subscribe_stream(self, channels: Iterable[str], *, timeout: float = 5.0) -> list[str]:
        """Start receiving *channels* (see ``STREAM_CHANNELS``) on the ``/stream`` WebSocket.

        Needs ``use_ws_stream=True``. Returns every channel subscribed once the request is
        applied. An unknown channel, or ``intent`` for a user who is not a market maker,
        refuses the whole request. Read the events with :meth:`stream_events`.
        """
        return await self._stream_subscription("subscribe", channels, timeout)

    async def unsubscribe_stream(
        self, channels: Iterable[str], *, timeout: float = 5.0
    ) -> list[str]:
        """Stop receiving *channels* on ``/stream``; returns the channels still subscribed."""
        return await self._stream_subscription("unsubscribe", channels, timeout)

    async def _stream_subscription(
        self, action: str, channels: Iterable[str], timeout: float
    ) -> list[str]:
        if not self._use_ws_stream:
            raise RuntimeError("Stream subscriptions need use_ws_stream=True")
        data = await self._control_ws_send_ack(
            {action: {"channels": list(channels)}}, timeout=timeout
        )
        return list(data["subscriptions"])

    async def _control_ws_send_ack(
        self,
        payload: dict[str, Any],
        *,
        request_id: str | None = None,
        timeout: float = 5.0,
    ) -> dict[str, Any]:
        await self._ensure_control_ws()
        if not self._control_ws:
            raise RuntimeError("WS control not connected")
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        request_id = request_id or uuid.uuid4().hex
        key = f"ack:{request_id}"
        self._pending_control[key] = fut
        try:
            await self._control_ws.send(encode_control_frame(request_id, payload))
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._pending_control.pop(key, None)
            if not fut.done():
                fut.cancel()

    async def stream_events(self) -> AsyncIterator[StreamEvent]:
        """Yield the events of the channels subscribed with :meth:`subscribe_stream`.

        One iterator may be active per client; close it before starting another.
        Raises ``ConnectionError`` on disconnect or when its bounded queue fills,
        or the server's ``OmsError`` when it requires a resync. Its subscriptions
        are gone: re-fetch REST state and subscribe again.
        Reads stay with the connection that acknowledged the latest subscription request,
        even if it closed before iteration began. Subscribe again after reconnecting.
        """
        if not self._use_ws_stream:
            raise RuntimeError("Stream events need use_ws_stream=True")
        if self._stream_events_active:
            raise RuntimeError("Only one stream_events iterator may be active per client")
        self._stream_events_active = True
        try:
            events = self._subscribed_stream_events
            if events is None:
                await self._ensure_control_ws()
                events = self._stream_events
            while True:
                event = await events.get()
                if isinstance(event, Exception):
                    if self._subscribed_stream_events is events:
                        self._subscribed_stream_events = None
                    raise event
                yield event
        finally:
            self._stream_events_active = False

    async def _control_ws_send_batch(
        self, request: BatchCreateOrderRequest, *, timeout: float = 15.0
    ) -> BatchCreateOrderRequestResponse:
        """Send a batch-create over the ``/control`` WebSocket.

        The server acks once with ``submitted`` and then streams one
        ``CreateOrderResponse`` event per order. We register a future per order id
        and gather all per-order outcomes into the same
        :class:`BatchCreateOrderRequestResponse` shape the REST path returns.

        Raises :class:`ValueError` before sending when two orders share a market and
        client order id: the OMS would answer both under the batch's request id, so their
        replies could not be told apart.
        """
        dumped = request.model_dump()
        items = [
            (order["order"]["base_asset"], order["order"]["order_id"]) for order in dumped["orders"]
        ]
        seen: set[tuple[str, str]] = set()
        for asset_id, order_id in items:
            if (asset_id, order_id) in seen:
                raise ValueError(
                    f"Batch create names order {order_id} on market {asset_id} more than once"
                )
            seen.add((asset_id, order_id))
        statuses = await self._control_ws_send_batch_items(
            "BatchCreateRequest",
            dumped,
            items,
            "CreateOrderResponse",
            timeout=timeout,
        )
        return BatchCreateOrderRequestResponse(batch_order_status=statuses)

    async def _control_ws_send_replace_batch(
        self, request: BatchReplaceOrderRequest, *, timeout: float = 15.0
    ) -> BatchReplaceOrderRequestResponse:
        """Send a batch-replace over the ``/control`` WebSocket.

        Same ack-then-stream shape as :meth:`_control_ws_send_batch`, with one
        ``ReplaceOrderResponse`` event per item.
        """
        dumped = request.model_dump()
        statuses = await self._control_ws_send_batch_items(
            "BatchReplaceRequest",
            dumped,
            [
                (replace["request"]["base_asset"], replace["request"]["order_id"])
                for replace in dumped["replaces"]
            ],
            "ReplaceOrderResponse",
            timeout=timeout,
        )
        return BatchReplaceOrderRequestResponse(batch_order_status=statuses)

    async def _control_ws_send_amend_batch(
        self, request: BatchAmendOrderRequest, *, timeout: float = 15.0
    ) -> BatchAmendOrderRequestResponse:
        """Send a batch-amend over the ``/control`` WebSocket.

        Same ack-then-stream shape as :meth:`_control_ws_send_batch`, with one
        ``AmendOrderResponse`` event per item.
        """
        dumped = request.model_dump()
        statuses = await self._control_ws_send_batch_items(
            "BatchAmendRequest",
            dumped,
            [
                (amend["request"]["base_asset"], amend["request"]["order_id"])
                for amend in dumped["amends"]
            ],
            "AmendOrderResponse",
            timeout=timeout,
        )
        return BatchAmendOrderRequestResponse(batch_order_status=statuses)

    async def _control_ws_send_batch_items(
        self,
        wire_tag: str,
        dumped: dict[str, Any],
        items: list[tuple[str, str]],
        response_variant: str,
        *,
        timeout: float,
    ) -> list[SingleOrderStatusFromBatch]:
        """Send ``{wire_tag: dumped}`` and gather one ``response_variant`` per item.

        ``items`` lists each item's ``(asset_id, order_id)``; a future is registered per
        item under the batch's request id and the order, and the per-item outcomes are
        returned in submission order.
        """
        await self._ensure_control_ws()
        if not self._control_ws:
            raise RuntimeError("WS control not connected")

        loop = asyncio.get_running_loop()
        request_id = uuid.uuid4().hex
        pending: list[tuple[str, asyncio.Future]] = [
            (
                _batch_item_key(request_id, response_variant, asset_id, order_id),
                loop.create_future(),
            )
            for asset_id, order_id in items
        ]
        try:
            for key, fut in pending:
                self._pending_control[key] = fut
            self._pending_control_batches[request_id] = [fut for _, fut in pending]
            await self._control_ws.send(
                json.dumps(
                    {
                        "request_id": request_id,
                        "data": {wire_tag: dumped},
                    }
                )
            )
            results = await asyncio.wait_for(
                asyncio.gather(*(fut for _, fut in pending)), timeout=timeout
            )
        finally:
            self._pending_control_batches.pop(request_id, None)
            for key, _ in pending:
                self._pending_control.pop(key, None)

        statuses: list[SingleOrderStatusFromBatch] = []
        for data in results:
            _, content = next(iter(data.items()))
            response = content["response"]
            statuses.append(
                SingleOrderStatusFromBatch(
                    order_id=response["order_id"],
                    status=response["status"],
                    reason=response.get("reason"),
                    tplus_order_id=response.get("tplus_order_id"),
                )
            )
        return statuses

    def _extract_operation_response(self, data: dict[str, Any]) -> OrderOperationResponse:
        if not isinstance(data, dict) or len(data) != 1:
            raise ValueError(f"Unexpected WS control response shape: {data}")
        variant, content = next(iter(data.items()))
        if not isinstance(content, dict):
            raise ValueError(f"Unexpected WS control response content: {content}")
        response = content.get("response")
        if not isinstance(response, dict):
            raise ValueError(f"Missing 'response' in WS control payload: {content}")
        return OrderOperationResponse.model_validate(response)

    async def close(self) -> None:
        # Close control WS first
        try:
            if self._control_ws_task:
                self._control_ws_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await self._control_ws_task
            if self._control_ws and not getattr(self._control_ws, "closed", False):
                with contextlib.suppress(Exception):
                    await self._control_ws.close()
        finally:
            self._control_ws = None
            self._control_ws_task = None
        await super().close()

    async def get_user_inventory(self, user: UserType | None = None) -> dict[str, Any]:
        """
        Get inventory for the authenticated user (async).
        Returns empty dict if user is not yet known to the OMS.
        """
        public_key = self._validate_user_public_key(user=user)
        endpoint = f"/inventory/user/{public_key}"
        self.logger.debug(f"Getting Inventory for user {public_key}")
        try:
            return await self._get(endpoint, user=user)
        except NotFoundError:
            return {}

    async def get_user_fee_tiers(self, user: UserType | None = None) -> UserTradingFeeTiers:
        """The trading fee tiers the orderbook charges the user's margin orders (async).

        ``GET /fees/user/{user_id}``: per market with an active orderbook, margin trading and
        trading fee tiers, the maker and taker tier with their rates, and the qualifying
        volumes (USD notional at 6 decimals) that select them.
        """
        public_key = self._validate_user_public_key(user=user)
        endpoint = f"/fees/user/{public_key}"
        self.logger.debug(f"Getting trading fee tiers for user {public_key}")
        return UserTradingFeeTiers.model_validate(await self._get(endpoint, user=user))

    async def get_multisig_config(self, user: UserType | None = None) -> dict[str, Any]:
        """
        Get the user's multisig config from OMS.
        Returns the default single-signer config if no explicit config is stored.
        """
        public_key = self._validate_user_public_key(user=user)
        endpoint = f"/multisig/config/{public_key}"
        self.logger.debug(f"Getting multisig config for user {public_key}")
        try:
            return await self._get(endpoint, user=user)
        except NotFoundError:
            return {
                "master_weight": 1,
                "signers": [],
                "thresholds": {"low": 1, "medium": 1, "high": 1},
            }

    async def add_multisig_signer(
        self,
        signer: "UserLike",
        *,
        weight: int = 1,
        session_duration_ns: int = U64_MAX,
        max_multisig_permission_level: MultisigPermissionLevel | None = None,
        user: "UserLike | None" = None,
    ) -> dict[str, Any]:
        """Register an Ed25519 additional signer on an account.

        The resolved ``user`` authorizes the config mutation, which requires
        the permission level requested for the new signer: high unless
        ``max_multisig_permission_level`` is ``"low"`` or ``"medium"``.
        ``max_multisig_permission_level`` caps the signer at ``"read_only"``
        (logging in to read the account), ``"low"`` (orders, position clears, sub-account
        transfers), ``"medium"`` (also settlements) or ``"high"``; the clearing
        engine rejects any action above the cap that carries the signer's
        signature. A capped ``user`` can only add signers capped from ``"low"``
        up to its own level, and only signers not already on the account. When
        omitted the field is left out of the signed request and the signer is
        uncapped.

        ``signer`` is the key that will subsequently co-sign requests for that
        account. ``session_duration_ns`` becomes the signer's maximum signing
        window, measured from registration: the clearing engine rejects orders
        whose creation timestamp falls more than this many nanoseconds after
        the signer was registered (it is not an absolute session expiry, and
        it is currently enforced against order-creation timestamps only). The
        default, the maximum u64 value, leaves the window effectively
        unlimited.
        """
        user = self._resolve_user(user=user)
        signer = to_user(signer)
        if isinstance(signer, DelegatedUser):
            raise ValueError("signer must be a master-key User or LocalUser, not DelegatedUser")
        if weight <= 0:
            raise ValueError("weight must be greater than zero")
        if not 1 <= session_duration_ns <= U64_MAX:
            raise ValueError(f"session_duration_ns must be between 1 and {U64_MAX}")
        if (
            max_multisig_permission_level is not None
            and max_multisig_permission_level not in MULTISIG_PERMISSION_LEVELS
        ):
            raise ValueError(
                f"max_multisig_permission_level must be one of {', '.join(MULTISIG_PERMISSION_LEVELS)}"
            )

        # Authentication consumes a nonce, so complete it before fetching the
        # nonce embedded in and signed over the add-signer request.
        await self._ensure_auth(user=user)
        nonce_data = await self._get(
            f"/nonce/{user.public_key}",
            requires_auth=False,
            user=user,
        )
        inner = {
            "user": user.public_key,
            "oms_nonce": str(nonce_data["value"]),
            "ce_nonce": int(nonce_data["ce_nonce"]),
            "signer": {"Ed25519": signer.public_key_vec},
            "weight": weight,
            "session_duration_ns": session_duration_ns,
        }
        # Last, and only when set: the clearing engine verifies the signature
        # against the fields in this order, and omits an unset level.
        if max_multisig_permission_level is not None:
            inner["max_multisig_permission_level"] = max_multisig_permission_level
        signing_payload = json.dumps(inner, separators=(",", ":"))
        signature, additional_signers = user.signing_parts(signing_payload)
        payload = {
            "inner": inner,
            "signature": signature,
            "additional_signers": [
                additional.model_dump(mode="json") for additional in additional_signers
            ],
        }
        return await self._post(
            "/multisig/add-signer",
            json_data=payload,
            user=user,
        )

    async def stream_orders(self, user: UserType | None = None) -> AsyncIterator[OrderEvent]:
        """Stream order events for the authenticated user.

        Args:
            user: Optional User or public key. If not provided, the default user is used.

        Yields:
            :class:`OrderEvent` records as they arrive on the WebSocket.

        Deprecated endpoint: ``/orders`` is deprecated, replaced by the ``/stream`` channel
        ``orders``: use ``use_ws_stream=True`` with :meth:`subscribe_stream` and
        :meth:`stream_events`.
        """
        async for event in self._stream_ws("/orders", parse_order_event, user=user):
            yield event

    async def stream_user_positions(
        self, user: UserType | None = None
    ) -> AsyncIterator[PositionUpdate]:
        """Stream complete position snapshots for the authenticated user.

        Deprecated endpoint: ``/positions/ws/{user_id}`` is deprecated, replaced by the ``/stream`` channel
        ``positions``: use ``use_ws_stream=True`` with :meth:`subscribe_stream` and
        :meth:`stream_events`.
        """
        user_id = self._validate_user_public_key(user=user)
        path = f"/positions/ws/{user_id}"
        async for update in self._stream_ws(path, parse_position_update, user=user):
            yield update

    async def stream_user_trade_events(
        self, user: UserType | None = None
    ) -> AsyncIterator[UserTrade]:
        """
        Stream **all** trade events (``Confirmed``, ``Finalized``, ``Rollbacked``) for a specific user.

        Args:
            user: Optional User or public key. If not provided, the default user is used.
        Yields:
            :class:`tplus.model.trades.UserTrade` objects with detailed order-side information.

        Deprecated endpoint: ``/trades/user/events/{user_id}`` is deprecated, replaced by the ``/stream`` channel
        ``user-trades``: use ``use_ws_stream=True`` with :meth:`subscribe_stream` and
        :meth:`stream_events`.
        """
        user_id = self._validate_user_public_key(user=user)
        path = f"/trades/user/events/{user_id}"
        async for trade in self._stream_ws(path, parse_single_user_trade, user=user):
            yield trade

    async def stream_user_finalized_trades(
        self, user: UserType | None = None
    ) -> AsyncIterator[UserTrade]:
        """
        Stream **finalized** trades for a specific user.

        Args:
            user: Optional User or public key. If not provided, the default user is used.
        Yields:
            :class:`tplus.model.trades.UserTrade` instances containing only finalized trades.

        Deprecated endpoint: ``/trades/user/{user_id}`` is deprecated, replaced by the ``/stream`` channel
        ``user-finalized-trades``: use ``use_ws_stream=True`` with :meth:`subscribe_stream` and
        :meth:`stream_events`.
        """
        user_id = self._validate_user_public_key(user=user)
        path = f"/trades/user/{user_id}"
        async for trade in self._stream_ws(path, parse_single_user_trade, user=user):
            yield trade

    async def stream_user_trades(self, user: UserType | None = None) -> AsyncIterator[UserTrade]:
        """
        [DEPRECATED] Use stream_user_trade_events or stream_user_finalized_trades instead.
        This method streams finalized trades for a specific user.

        Deprecated endpoint: ``/trades/user/{user_id}`` is deprecated, replaced by the ``/stream`` channel
        ``user-finalized-trades``: use ``use_ws_stream=True`` with :meth:`subscribe_stream` and
        :meth:`stream_events`.
        """
        async for trade in self.stream_user_finalized_trades(user=user):
            yield trade

    async def stream_sync_fills(self, user: UserType | None = None) -> AsyncIterator[SyncFillEvent]:
        """Stream the outcome of sync taker fills on ``/sync/pending-fills``.

        A settler (maker) receives :class:`SyncSettlementApproved` for every sync fill against
        its resting orders and executes it on chain. A fill the CE refuses, or whose approval
        expires unexecuted, reaches **both** parties as :class:`SyncFillFailure`, each
        seeing only its own orders. A successful settlement is not on this stream: the taker
        gets :class:`SettlementCompleted` on :meth:`stream_user_events`, like any settlement. A
        sync leg emits no trade and carries no trading fee. A fill the CE never applies (dropped
        on arrival during a failover, a freeze or a reconciliation) gets no event: past the
        10 s approval window, no approval and no on-chain execution means it did not settle.
        Messages are one-shot broadcasts: subscribe before quoting.

        Deprecated endpoint: ``/sync/pending-fills`` is deprecated, replaced by the ``/stream`` channel
        ``pending-fills``: use ``use_ws_stream=True`` with :meth:`subscribe_stream` and
        :meth:`stream_events`.
        There both event kinds carry ``channel: "pending-fills"``: one with ``reason`` is a
        failure.
        """
        async for event in self._stream_ws("/sync/pending-fills", parse_sync_fill_event, user=user):
            yield event

    async def cancel_transfer(self, request: dict | CancelTransferRequest) -> dict:
        """Cancel only the unfilled remainder identified by user, source, token and nonce."""
        request = CancelTransferRequest.model_validate(request)
        return await self._post(
            "account/transfer/cancel", json_data=request.model_dump(mode="json")
        )

    async def get_queued_transfers(self, user: str) -> list[dict]:
        result = await self._get(f"account/transfer/queue/{user}", request_timeout=30.0)
        if not isinstance(result, list):
            raise ValueError("Expected an array of queued transfers")
        return result

    async def stream_user_events(
        self, user: UserType | None = None
    ) -> AsyncIterator[UserActivityEvent]:
        """Stream typed user-activity events on `/account/events/{user_id}`.

        Each event is one of the `UserActivityEvent` models (`DepositLanded`,
        `WithdrawalRequested`, `WithdrawalApproved`, `WithdrawalCompleted`,
        `SubAccountAssetTransferred`, `MultisigConfigChanged` and the others), carrying the
        context the FE needs to render notifications without diffing balance state.
        Liquidation fills surface as
        `is_liquidation=True` on the user-trades stream rather than here.

        Args:
            user: Optional User or public key. If not provided, the default user is used.

        Deprecated endpoint: ``/account/events/{user_id}`` is deprecated, replaced by the ``/stream`` channel
        ``user-events``: use ``use_ws_stream=True`` with :meth:`subscribe_stream` and
        :meth:`stream_events`.
        """
        user_id = self._validate_user_public_key(user=user)
        path = f"/account/events/{user_id}"
        async for event in self._stream_ws(path, parse_user_event, user=user):
            yield event

    async def get_user_solvency(self, user: UserType | None = None) -> UserSolvency:
        """
        Get solvency for the authenticated user (async).
        Returns empty solvency if user is not yet known to the OMS.
        """
        public_key = self._validate_user_public_key(user=user)
        endpoint = f"/solvency/user/{public_key}"

        self.logger.debug(f"Getting Solvency for user {public_key}")
        try:
            response_data = await self._get(endpoint, user=user)
        except NotFoundError:
            response_data = {"accounts": {}}

        if not isinstance(response_data, dict):
            raise Exception("Invalid response from get_user_solvency.")

        parsed_data: UserSolvency = parse_user_solvency(response_data)
        return parsed_data

    async def get_close_all_positions_preview(
        self,
        sub_account_index: int,
        user: UserType | None = None,
    ) -> CloseAllPreviewResponse:
        """
        Preview unsigned orders to close all margin positions in a sub-account.

        GET /positions/close-all/{user_id}/{sub_account_index}

        Args:
            sub_account_index: Sub-account index (e.g. 1 for cross-margin).
            user: User or hex public key; defaults to the authenticated user.

        Returns:
            CloseAllPreviewResponse with unsigned orders and any per-asset errors.
        """
        uid = self._validate_user_public_key(user=user)
        endpoint = f"/positions/close-all/{uid}/{sub_account_index}"

        self.logger.debug(
            f"Getting close-all preview for user {uid}, sub_account={sub_account_index}"
        )
        response_data = await self._get(endpoint, user=user)

        if not isinstance(response_data, dict):
            raise Exception("Invalid response from get_close_all_preview.")

        return parse_close_all_preview(response_data)

    async def get_user_margin_info(
        self,
        sub_account: int | None = None,
        include_positions: bool = False,
        user: UserType | None = None,
        now_ns: int | None = None,
        *,
        sub_accounts: list[int] | None = None,
    ) -> UserMarginInfo:
        """
        Get detailed margin breakdown for the authenticated user (async).

        Returns margin metrics for each sub-account including:
        - Account equity: Total portfolio value at mark prices (no margin risk adjustments applied)
        - Available margin: IM surplus - how much margin is available for new positions
        - Utilized margin: Total margin currently consumed by existing positions
        - Maintenance margin surplus: Distance from liquidation (MM surplus)
        - Account leverage: total_notional / equity
        - Per-position breakdown (optional)

        The endpoint uses min(oracle, LTP) pricing for surplus calculations,
        matching the solvency check conjunction over both price types.

        Args:
            sub_account: Optional sub-account index to include. If None, returns
                info for all sub-accounts.
            include_positions: If True, includes per-position breakdown
                with size and notional value for each position.
            user: Optional User or public key. Falls back to the default user.
            sub_accounts: Deprecated compatibility alias. It may contain at
                most one index because the OMS endpoint accepts one filter.
            now_ns: Debug-only clock override. Margin has time-dependent terms
                (a locked venue's netting offset decays with the lock's age), so
                tests pin "now" to assert exact numbers. Ignored by release
                binaries.

        Returns:
            UserMarginInfo containing margin breakdown per sub-account.

        Raises:
            Exception: If the API response is invalid.
        """
        public_key = self._validate_user_public_key(user=user)
        endpoint = f"/margin/user/{public_key}"

        if sub_account is not None and sub_accounts is not None:
            raise ValueError("Specify either sub_account or sub_accounts, not both")
        if sub_accounts is not None:
            if len(sub_accounts) > 1:
                raise ValueError("GET /margin/user accepts at most one sub-account filter")
            sub_account = sub_accounts[0] if sub_accounts else None

        params: dict[str, Any] = {}
        if sub_account is not None:
            params["sub_account"] = sub_account
        if include_positions:
            params["include_positions"] = include_positions
        if now_ns is not None:
            params["now_ns"] = now_ns

        self.logger.debug(
            f"Getting Margin Info for user {public_key}, "
            f"sub_account={sub_account}, include_positions={include_positions}"
        )
        response_data = await self._get(endpoint, params=params if params else None, user=user)

        if not isinstance(response_data, dict):
            raise ValueError("Invalid response from get_user_margin_info")

        parsed_data: UserMarginInfo = parse_user_margin_info(response_data)
        return parsed_data

    async def report_intent(
        self,
        asset_id: AssetIdentifier,
        *,
        watching: bool,
        quantity: Decimal | str | int = 0,
        user: UserType | None = None,
    ) -> dict[str, Any]:
        """Report pre-trade intent for an asset (``POST /intent``).

        Tells the OMS what this user is looking at and how much of it they are
        contemplating, feeding the anonymous per-asset aggregate market makers
        subscribe to via :meth:`stream_intent`.

        Replace, not accumulate: this supersedes the user's previous report for
        the same asset, so going from 5 to 10 moves the aggregate by +5. Pass
        ``watching=False, quantity=0`` to withdraw.

        Reports lapse after 60s server-side — call again to stay counted.

        Not an order: nothing is matched, reserved, or margin-checked.
        """
        report = IntentReport(asset_id=asset_id, watching=watching, quantity=Decimal(str(quantity)))
        self.logger.debug(f"Reporting intent: {report}")
        return await self._post(
            "/intent",
            json_data={
                "asset_id": str(report.asset_id),
                "watching": report.watching,
                "quantity": str(report.quantity),
            },
            user=user,
        )

    async def stream_intent(
        self, user: UserType | None = None
    ) -> AsyncIterator[IntentAggregateUpdate]:
        """Stream the aggregated pre-trade intent feed (``GET /intent/ws``).

        Market makers only: the OMS refuses the upgrade with 403 unless the
        authenticated user is flagged ``is_mm``.

        One update per asset that moved, once per 100ms window; an asset that
        did not move is not sent. Each update carries running totals alongside
        the window's delta, so there is no snapshot to fetch on connect.

        The payload is market-wide and anonymous — it says demand exists, not
        whose it is.
        """
        async for update in self._stream_ws("/intent/ws", parse_intent_aggregate_update, user=user):
            yield update

    async def set_mds_export(self, enabled: bool, user: UserType | None = None) -> dict[str, Any]:
        """Set whether the user's trade history is exported to the market-data service.

        Export is on by default; pass ``enabled=False`` to opt out.
        """
        public_key = self._validate_user_public_key(user=user)
        return await self._put(
            f"/account/{public_key}/mds-export",
            json_data={"enabled": enabled},
            user=user,
        )

    async def rename_sub_account(
        self, account_index: int, name: str, user: UserType | None = None
    ) -> RenameSubAccountResponse:
        """Give a sub-account a human-readable name.

        Unless the user has opted out of market-data export, the name is also served
        back by :meth:`MarketDataClient.get_sub_account_names`.
        """
        public_key = self._validate_user_public_key(user=user)
        response_data = await self._patch(
            f"/account/{public_key}/sub-account/{account_index}/name",
            json_data={"name": name},
            user=user,
        )
        return RenameSubAccountResponse.model_validate(response_data)

    async def init_trade_simulation(
        self,
        sub_account: int,
        asset_id: AssetIdentifier | str,
        is_buy: bool,
        size: int | str,
        limit_price: int | str,
        pending_transfers: list[dict[str, Any]] | None = None,
        trade_type: str = "margin",
        user: UserType | None = None,
        *,
        post_only: bool = False,
        immediate_or_cancel: bool = False,
    ) -> TradeSimulationResult:
        """Simulate a trade and return projected margin state without executing it.

        POST /account/simulate/{user_id}

        Args:
            sub_account: Sub-account index to simulate against.
            asset_id: Asset to trade.
            is_buy: True for buy, False for sell.
            size: Trade size as an integer or decimal string.
            limit_price: Limit price as an integer or decimal string.
            pending_transfers: Optional trading account transfers into ``sub_account`` to apply
                before the trade, each ``{"source_sub_account": <trading account index>,
                "asset": <canonical asset>, "amount": <decimal string>}``.
            trade_type: ``"margin"`` (default) or ``"spot"``.
            user: Optional User or public key. Falls back to the default user.
            post_only: Check the trade as a post-only order. Whether its price would cross
                the book is not checked.
            immediate_or_cancel: Check the trade as an order that cannot rest: an
                immediate-or-cancel or fill-or-kill order, or a market order simulated at
                its expected price. The minimum order value does not apply to it. Not
                allowed together with ``post_only``.

        Returns:
            TradeSimulationResult with projected equity, available margin,
            leverage, and per-position details. ``trade_accepted`` tells whether order
            create would accept the same order on its risk checks; when it would not,
            ``rejection_reason`` is the error code order create would return. Neither
            flag changes a projected field.
        """
        if trade_type not in ("margin", "spot"):
            raise ValueError('trade_type must be "margin" or "spot"')
        public_key = self._validate_user_public_key(user=user)
        asset = str(asset_id) if isinstance(asset_id, AssetIdentifier) else asset_id
        payload = {
            "sub_account": sub_account,
            "trade": {
                "asset": asset,
                "is_buy": is_buy,
                "size": str(size),
                "limit_price": str(limit_price),
                "trade_type": trade_type,
                "post_only": post_only,
                "immediate_or_cancel": immediate_or_cancel,
            },
            "pending_transfers": pending_transfers or [],
        }

        self.logger.debug(
            f"Simulating margin trade for user {public_key}, sub_account={sub_account}"
        )
        response_data = await self._request(
            "POST", f"/account/simulate/{public_key}", json_data=payload
        )
        if not isinstance(response_data, dict):
            raise Exception("Invalid response from init_trade_simulation.")
        return parse_trade_simulation_result(response_data)

    async def request_transfer(
        self,
        source_index: int,
        target_index: int,
        transfer_asset: AssetIdentifier,
        transfer_amount: Decimal,
        target_account_type: TradingAccountKind | None = None,
        nonce: int | None = None,
        user: "UserLike | None" = None,
    ) -> dict[str, Any]:
        """Move ``transfer_amount``, a ``Decimal`` in whole units, between two sub-accounts."""
        user = self._resolve_user(user=user)
        payload = self._build_transfer_request(
            source_index,
            target_index,
            transfer_asset,
            to_inventory_units(transfer_amount, "transfer_amount"),
            target_account_type,
            nonce=nonce,
            user=user,
        )

        return await self._send_transfer_request(payload)

    async def _send_transfer_request(self, payload):
        self.logger.debug(f"Sending transfer request. Payload is: {payload}")
        response_data = await self._post("/account/transfer/sub-account", json_data=payload)
        return response_data

    def _build_transfer_request(
        self,
        source_index,
        target_index,
        transfer_asset,
        transfer_amount,
        target_account_type: TradingAccountKind | None = None,
        nonce: int | None = None,
        user: "UserLike | None" = None,
    ):
        user = self._resolve_user(user=user)
        inner = {
            "user": user.public_key,
            "source_index": source_index,
            "target_index": target_index,
            "transfer_asset": str(transfer_asset),
            "transfer_amount": str(transfer_amount),
            "target_account_type": target_account_type,
            "nonce": self.resolve_user_action_nonce(nonce),
        }
        self.logger.debug(f"Transfer request: {inner}")
        signing_payload = json.dumps(inner, separators=(",", ":"))
        signature, additional_signers = user.signing_parts(signing_payload)
        payload = {
            "inner": inner,
            "signature": signature,
            "additional_signers": [signer.model_dump(mode="json") for signer in additional_signers],
        }
        return payload

    async def request_token_liability_repayment(
        self,
        source_index: int,
        token: str,
        amount: Decimal,
        nonce: int | None = None,
        user: "UserLike | None" = None,
    ) -> dict[str, Any]:
        """Repay funding token liability of ``amount``, a ``Decimal`` in whole units."""
        payload = self._build_token_liability_repayment(
            source_index, token, to_inventory_units(amount, "amount"), nonce=nonce, user=user
        )
        return await self._post("/account/transfer/token-liability-repayment", json_data=payload)

    def _build_token_liability_repayment(
        self,
        source_index: int,
        token: str,
        amount: int,
        nonce: int | None = None,
        user: "UserLike | None" = None,
    ) -> dict[str, Any]:
        user = self._resolve_user(user=user)
        inner = {
            "user": user.public_key,
            "repayment": {
                "source": "Funding" if source_index == 0 else {"Trading": source_index},
                "asset": str(token),
                "amount": str(amount),
            },
            "nonce": self.resolve_user_action_nonce(nonce),
        }
        signature, additional_signers = user.signing_parts(json.dumps(inner, separators=(",", ":")))
        return {
            "inner": inner,
            "signature": signature,
            "additional_signers": [signer.model_dump(mode="json") for signer in additional_signers],
        }

    async def request_clear_position(
        self,
        account: int,
        asset: AssetIdentifier | int | str,
        nonce: int | None = None,
        user: "UserLike | None" = None,
    ) -> dict[str, Any]:
        """Clear a margin position via the OMS.

        Flat positions settle against spot USD. If base credits or liabilities
        are worth less than $20 at the oracle price, a long first moves its
        base credits to spot and a short repays as much as possible from
        spot. Both then settle against spot USD. Unpaid base liabilities remain.
        Other longs can only move net quote credits to spot USD. Other shorts
        can use spot to repay base liabilities only if both quote amounts are zero.
        """
        user = self._resolve_user(user=user)
        payload = self._build_clear_position_request(account, asset, nonce=nonce, user=user)

        response_data = await self._send_clear_position_request(payload)
        return response_data

    def _build_clear_position_request(
        self,
        account: int,
        asset: AssetIdentifier | int | str,
        nonce: int | None = None,
        user: "UserLike | None" = None,
    ) -> dict:
        """Same signing rules as CE: compact JSON of inner, ed25519 over UTF-8 bytes."""
        user = self._resolve_user(user=user)
        inner = {
            "user": user.public_key,
            "account": account,
            "asset": int(str(asset)),
            "nonce": self.resolve_user_action_nonce(nonce),
        }

        self.logger.debug(f"Preparing clear position request: {inner}")
        signing_payload = json.dumps(inner, separators=(",", ":"))
        signature, additional_signers = user.signing_parts(signing_payload)
        payload = {
            "inner": inner,
            "signature": signature,
            "additional_signers": [signer.model_dump(mode="json") for signer in additional_signers],
        }
        return payload

    def resolve_user_action_nonce(self, nonce: int | None) -> int:
        """``nonce``, or a generated one; later generated nonces stay above either."""
        if nonce is None:
            return self.next_user_action_nonce()

        self._last_user_action_nonce = max(self._last_user_action_nonce, nonce)
        return nonce

    def next_user_action_nonce(self) -> int:
        now_ms = time.time_ns() // 1_000_000
        self._last_user_action_nonce = max(
            self._last_user_action_nonce + 1,
            now_ms,
        )
        return self._last_user_action_nonce

    async def _send_clear_position_request(self, payload):
        self.logger.debug(f"Sending clear position request. Payload is: {payload}")
        response_data = await self._post("/account/transfer/clear-position", json_data=payload)
        return response_data

    async def init_settlement(self, request: dict | TxSettlementRequest) -> dict[str, Any]:
        """Initialize a settlement via the OMS, returning the CE approval.

        Args:
            request: A signed :class:`~tplus.model.settlement.TxSettlementRequest`
                (or an equivalent dict).

        Returns:
            The approval returned by the clearing engine.
        """
        if isinstance(request, dict):
            request = TxSettlementRequest.model_validate(request)

        data = request.model_dump(mode="json", exclude_none=True)
        response = await self._post("settlement/init", json_data=data)
        if isinstance(response, dict) and response.get("success") is False:
            reason = response.get("details") or "Settlement initialization failed"
            raise RuntimeError(str(reason))

        if isinstance(response, dict):
            approval = response.get("approval")
            if isinstance(approval, dict):
                return approval

        raise RuntimeError("Settlement initialization succeeded but no approval was returned")

    async def preview_settlement_representation(
        self, asset: str | ChainAddress, canonical_amount: int
    ) -> RepresentationPreviewResponse:
        """
        Preview the token amount a canonical settlement would pay out
        (`POST /settlement/representation-preview`). Non-binding: approval re-resolves CE state.
        """
        json_data = {"asset": str(asset), "canonical_amount": str(canonical_amount)}
        response = await self._post("settlement/representation-preview", json_data=json_data)
        return RepresentationPreviewResponse.model_validate(response)

    async def get_settlement_signatures(self, user: str) -> list[dict]:
        """Get CE-approved settlement signatures for ``user``.

        This happens after settlement initialization.

        Args:
            user (str): The settler.

        Returns:
            A list of approval dictionaries containing signatures, nonces, and expirys.
        """
        prefix = "settlement/signatures"
        result = await self._get(f"{prefix}/{user}")
        if isinstance(result, list):
            return result

        if isinstance(result, dict) and "error" in result:
            raise RuntimeError(result["error"])

        raise RuntimeError(f"Unknown result format for {prefix} response: {result}.")
