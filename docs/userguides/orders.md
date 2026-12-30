# Orders

The {py:class}`tplus.client.OrderBookClient` is an async REST + WebSocket
client targeting the T+ OMS. Once you have a [user](./users.md) and a
running OMS endpoint you can place, replace, cancel, and stream orders.

## Initialising a client

```{code-block} python
import asyncio

from tplus.client import OrderBookClient
from tplus.utils.user import load_user

async def main():
    user = load_user("alice")
    async with OrderBookClient(user, base_url="http://127.0.0.1:8000") as client:
        ...
```

The async-context-manager form ensures HTTP and WebSocket connections are
closed cleanly. Pass `use_ws_control=True` to route create / replace / cancel
calls over a persistent `/control` WebSocket instead of HTTP. `/control` is deprecated,
replaced by `/stream`: prefer `use_ws_stream=True`.

Pass `use_ws_stream=True` instead to use the `/stream` WebSocket: one socket for the
same control requests and for the event channels you subscribe to.

```python
async with OrderBookClient(user, base_url="http://127.0.0.1:8000", use_ws_stream=True) as client:
    await client.subscribe_stream(["orders", "user-trades"])
    async for event in client.stream_events():
        print(event.channel, event.parse())
```

The channels are listed in `tplus.model.stream.STREAM_CHANNELS`. A socket starts with no
subscription, and events from before a subscription are not replayed. Only one
`stream_events` iterator may be active per client; close it before starting another.
The client buffers up to 1,024 events. A full buffer closes the socket and raises
`ConnectionError` with a resync message. Other disconnects also raise `ConnectionError`;
a server resync error raises `OmsError`, preserving its code, message and details.
After any of these errors, re-fetch REST state and subscribe again.
Reads stay with the connection that acknowledged the latest subscription request,
including when it closes before iteration starts. Iteration yields its buffered events
and raises its disconnect error. A successful subscription request
on a new connection binds subsequent iterators to that connection's fresh queue.

## Markets

Markets are addressed via {py:class}`tplus.model.asset_identifier.AssetIdentifier`.
This is a t+-specific identifier — either a registry index or an
`address@chain_id` string where `chain_id` is the **9-byte t+ form**, *not* a
raw EVM chain id. There is no symbol/ticker form. See
[Asset identifiers](./asset-identifiers.md) for the full breakdown.

```{code-block} python
from tplus.model.asset_identifier import AssetIdentifier, AssetAddress

asset = AssetIdentifier(200)  # by registry index

# An on-chain token on Arbitrum (chain id 42161 → 9-byte hex 00000000000000a4b1).
# Use AssetAddress.from_evm_address to avoid hand-encoding the chain id:
token = AssetAddress.from_evm_address(
    "0x62622E77D1349Face943C6e7D5c01C61465FE1dc",
    chain_id=42161,
)
```

Create or fetch a market (per-asset cache included):

```{code-block} python
await client.create_market(asset)            # idempotent
market = await client.get_market(asset)
print(market.book_price_decimals, market.book_quantity_decimals)
```

## Prices and quantities

Every order method that takes a price or quantity (`max_sellable_amount`,
`max_sellable_quantity` and trigger prices included) accepts only a `Decimal` in whole units:
`Decimal("105400.25")` is the price of one base unit in the quote asset, `Decimal("0.15")` is
0.15 base units. The client scales it by the market's `book_price_decimals` or
`book_quantity_decimals`.

Any other type, `int` included, is refused. A `Decimal` that does not scale to a whole `u64`
raises `ScaleError` before anything is signed or sent; nothing is rounded.

To send book units, build the request with
`tplus.utils.limit_order.create_limit_order_ob_request_payload` and send it with
`client.send_order(request)`. A replace or an amend built in book units goes through
`client.replace_multiple_orders` or `client.amend_multiple_orders`.

## Limit orders

```{code-block} python
from decimal import Decimal

from tplus.model.limit_order import GTC, GTD, IOC

resp = await client.create_limit_order(
    asset_id=asset,
    quantity=Decimal("5"),
    price=Decimal("10.00"),
    side="Buy",
    time_in_force=GTC(),  # or IOC(), GTD(expiry_ns=...)
)
print(resp.order_id)
```

`quantity` and `price` follow [Prices and quantities](#prices-and-quantities).

## Market orders

Market orders accept either a base or quote quantity:

```{code-block} python
resp = await client.create_market_order(
    asset_id=asset,
    side="Sell",
    base_quantity=Decimal("10"),  # XOR with quote_quantity
    fill_or_kill=False,
)
```

## Stop-loss / take-profit triggers

`create_limit_order` and `create_market_order` accept an optional
`trigger=...` that defers activation until the book's price crosses
a threshold. `TriggerAbove` fires when the price crosses up through
the level; `TriggerBelow` fires on the way down. Trigger prices are `Decimal`
in whole units, scaled by `book_price_decimals` like the order price. The trigger models take
only a `Decimal` or an `int` (book units, for a prebuilt request) and refuse any other type when
built.

```{code-block} python
from tplus.model.order_trigger import OrderTrigger, TriggerAbove, TriggerBelow

# Stop-loss: fire a market sell when price drops below 95.00.
await client.create_market_order(
    asset_id=asset,
    side="Sell",
    base_quantity=Decimal("10"),
    trigger=OrderTrigger(
        parent_order_id=None,
        trigger=TriggerBelow(price=Decimal("95.00")),
    ),
)

# Take-profit limit: rest a sell at 110.00, activated after price
# crosses up through 105.00.
await client.create_limit_order(
    asset_id=asset,
    quantity=Decimal("10"),
    price=Decimal("110.00"),
    side="Sell",
    trigger=OrderTrigger(
        parent_order_id=None,
        trigger=TriggerAbove(price=Decimal("105.00")),
    ),
)
```

## Replace and cancel

A replacement is signed over the **complete effective terms** the order will have once it is
installed — it is not a patch over the order's current state. Both `new_quantity` and
`new_price` are therefore required, even when only one of them changes, and `new_quantity` is
the **lifetime-total** quantity (the whole order line as originally signed), not the remaining
unfilled part.

Nothing is inferred server-side: the OMS, orderbook and clearing engine all derive the same
effective order from the same signed bytes. To change one field, read the order first and pass
its current value for the other, so the signed terms stay an explicit decision rather than
something resolved from a possibly-stale view.

```{code-block} python
replaced, revision = await client.replace_order(
    original_order_id=resp.order_id,
    asset_id=asset,
    new_quantity=Decimal("6"),      # effective lifetime-total quantity
    new_price=Decimal("10.50"),     # effective limit price
)
# `revision` is the replacement's timestamp_ns; quote it as expected_authorization_revision
# on a later amend_order.

await client.cancel_order(order_id=resp.order_id, asset_id=asset)
```

A replacement on a trigger order must also restate its trigger via `new_trigger` — omitting it
means "this order has no trigger", not "leave the trigger alone".

## Batch creates

```{code-block} python
from tplus.model.batch_order import BatchCreateOrderRequest

# Build CreateOrderRequest objects via prepare_limit_order_request, then:
batch = await client.send_multiple_orders(create_order_requests=[req1, req2, req3])
```

## Reading state

User-scoped state comes from the OMS `OrderBookClient`; public market data
(klines, order-book depth, public trades, tickers) comes from a separate
`MarketDataClient` that talks to the read-only `market-data-service`:

```{code-block} python
from tplus.client import MarketDataClient

md = MarketDataClient("http://127.0.0.1:8011", default_user=user)   # market-data-service URL
# Payment totals use the MDS session. Gross amounts may be unavailable.
payments = await md.get_user_payment_totals(asset_id=asset, sub_account=1)
if payments.has_next_page:
    older = await md.get_user_payment_totals(
        asset_id=asset, sub_account=1, cursor=payments.next_cursor
    )
snapshot = await md.get_orderbook_snapshot(asset, limit=50)
klines = await md.get_klines(asset, limit=200)
ticker = await md.get_ticker(asset)
# The displayed index may be stale. Check each observation's price_state.
prices = await md.get_price_history(asset, interval="1h", limit=100)
if prices.has_next_page:
    older_prices = await md.get_price_history(
        asset, interval="1h", end_timestamp_ns=prices.next_end_timestamp_ns
    )
history = await md.get_open_interest_history(asset, limit=100)
if history.has_next_page:
    older = await md.get_open_interest_history(asset, end_timestamp_ns=history.next_end_timestamp_ns)

trades = await md.get_user_trades_for_asset(asset, user=user)   # per-user trades: authed against MDS
orders, _ = await client.get_user_orders()
open_orders = await client.get_open_orders_for_book(asset)
inventory = await client.get_user_inventory()
margin = await client.get_user_margin_info(include_positions=True)
solvency = await client.get_user_solvency()
```

For a local orderbook built from `stream_depth`, start buffering the stream before taking the
full snapshot with `await md.get_orderbook_snapshot(asset, limit=-1)`. A limited snapshot cannot seed
it: a later diff can expose a price outside its levels. See the [depth synchronization guide](https://docs.tplus.cx/guides/market-data-client#raw-depth-sync).

`md.stream_depth_from_snapshot(asset)` needs neither the buffer nor the REST book snapshot: it yields
the book as an `OrderBook` first, then each `OrderBookDiff`, and a replaced book as a new
`OrderBook`. It accepts book snapshot frames up to 16 MiB; a `max_size` in the client's
`websocket_kwargs` replaces that limit. A stream whose first frame is a diff, as a service that
does not start it from the book snapshot sends, raises `MissingBookSnapshotError`.

`await md.get_user_trades()` returns the latest user-history rows using the MDS default page size.
Use the existing optional `limit`, `page`, and filters for other reads:

```{code-block} python
page = await md.get_user_trades(limit=500, start_time=start_ns, end_time=end_ns)
if page.has_next_page:
    older = await md.get_user_trades(
        limit=500, page=page.next_page, start_time=start_ns, end_time=end_ns
    )
```

Both user-trade methods return a list-like `UserTradesPage` containing
`HistoricalUserTrade` rows and continuation metadata. A row may combine fills.
A supplied `limit` must be a positive integer. Asking for 2,500 emits a Python
`UserWarning` and requests at most 1,000 rows. Keep the same capped limit and
filters when requesting another page. Neither method follows pages automatically.

If the user has not yet been seen by the OMS, the listing endpoints return
empty results rather than raising.

## Streaming

Order and user-trade streams are on `OrderBookClient`; market-data streams
(depth, klines, public trades) are on `MarketDataClient`. The OMS streams below
(`/orders`, `/positions/ws/{user_id}`, `/trades/user/events/{user_id}`) are
deprecated, replaced by the `/stream` channels `orders`, `positions` and
`user-trades`: subscribe to them with `use_ws_stream=True`, `subscribe_stream` and
`stream_events` (see above).

```{code-block} python
async for event in client.stream_orders():
    # One of OrderCreatedEvent / OrderReplacedEvent / OrderAmendedEvent /
    # OrderTriggeredEvent / OrderCancelledEvent / OrderRemovedEvent or the
    # *FailedEvent rejections; `event.event_type` is the upper-cased variant.
    # Fills are NOT reported here -- use stream_user_trade_events().
    ...

async for update in client.stream_user_positions():
    ...

async for trade in client.stream_user_trade_events():
    ...

# market data — via MarketDataClient (the market-data-service)
async for trade in md.stream_finalized_trades():
    ...

async for diff in md.stream_depth(asset):
    ...

async for kline in md.stream_klines(asset):
    ...
```

## Closing positions

Preview an unsigned set of orders that would close every position in a
sub-account:

```{code-block} python
preview = await client.get_close_all_positions_preview(sub_account_index=1)
for order in preview.orders:
    ...
```

## Sub-account transfers

The amount is a `Decimal` in whole units, scaled to inventory units (`10**18`).

```{code-block} python
from decimal import Decimal

await client.request_transfer(1, 2, asset, Decimal("1.5"))
```

When the destination is a new sub-account, `target_account_type` sets its kind:

```{code-block} python
from tplus.model.transfer import isolated

await client.request_transfer(
    1, 3, asset, Decimal("1.5"),
    target_account_type=isolated(asset),
)
```

`cross_margin()` covers the other kind. Trading account indices must be nonzero.

## Errors

OMS errors are raised as subclasses of {py:class}`tplus.exceptions.OmsError`
(itself a subclass of `httpx.HTTPStatusError`). See [Exceptions](./exceptions.md).
