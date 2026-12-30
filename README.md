# TPlus Python Client Utilities

Python clients for interacting with tplus.

## Install

To install, use either `pip` or `uv pip`:

```shell
uv pip install -e .
```

## Onboarding with an agent

This checkout includes the onboarding skill for Claude Code (`/onboard`) and
Codex CLI (`/skills` → `onboard`, or `$onboard onboard me to Tplus`). Launch the
agent from a workspace such as `~/tap-to-boost`, with the skill linked into its
`.claude/skills/onboard` and `.agents/skills/onboard` directories as shown in the
setup guide below. Launching from this package root also works.

It resolves an existing wallet account or uses a saved Ed25519 account, guides
first-deposit setup when needed, and continues through funding, signer setup,
readiness and an agreed quote/cancel drill. See
[Onboard with an agent](https://docs.tplus.cx/agents/onboard) and the
[skill](.claude/skills/onboard/SKILL.md).

Scripts read `TPLUS_API_BASE_URL` from `.env`; wallet mode also reads
`TPLUS_PRIVATE_KEY`. To use a saved Ed25519 identity, tell the agent its local
alias (`--tplus-account ALIAS`). Never paste private keys into chat.

## CLI

`tpluspy` installs a `tplus` command for interacting with T+ services from the
shell — managing local accounts, placing orders, deposits/withdrawals, and
on-chain registry/vault operations. Run `tplus --help` for the full command
tree.

For a comprehensive guide covering every subcommand, global options, and the
local dev bootstrap flow, see [docs/userguides/cli.md](docs/userguides/cli.md).

## Usage Example

### REST and WebSocket Client (`tplus.client`)

Use `TplusApiClient` when a gateway fronts OMS and MDS:

```python
from tplus.client import TplusApiClient
from tplus.utils.user import User

async with TplusApiClient("https://api.example.com", default_user=User()) as client:
    inventory = await client.oms.get_user_inventory()
    history = await client.mds.get_user_trades()
```

Both services use that same URL. The gateway resolves the user's owning OMS and
paired MDS; the client retains separate tokens and uses `/market-data/nonce/...`
and `/market-data/auth` for MDS authentication. A REST request refused with
`401` and the code `UNAUTHORIZED`, or with the gateway's `GATEWAY_ROUTE_CHANGED`,
and a WebSocket handshake refused with `401`, refresh only that service's token
and retry once. Every other refusal propagates to the caller, such as a `403`
for a missing permission or a routing failure such as `503`.

Pass `use_ws_stream=True` to submit order mutations over the OMS `/stream`
WebSocket (`use_ws_control=True` uses `/control`, which is deprecated, replaced by
`/stream`). Exiting the facade's context closes that socket and the shared HTTP
connection. TLS certificates are validated by default. The examples
[`rest_usage.py`](examples/rest_usage.py) and
[`two_users_trade.py`](examples/two_users_trade.py) take the gateway URL from
`TPLUS_API_BASE_URL` (local e2e default: `http://127.0.0.1:8085`).

`OrderBookClient` and `MarketDataClient` remain available for direct service
connections. Administrative CE and OMS clients still need their direct service
addresses. The CLI retains its existing per-service configuration.

The `tpluspy` library also provides an asynchronous client (`OrderBookClient`) for interacting with the `tplus-core` REST API and WebSocket streams.

#### Initialization

To use the client, first initialize it with a `User` object (for signing requests) and the base URL of your `tplus-core` instance:

```python
import asyncio
from tplus.client import OrderBookClient
from tplus.utils.user import User

API_BASE_URL = "http://127.0.0.1:8000"  # Replace with your API URL
user = User()


async def run_client():
    # Use async context manager for automatic cleanup
    async with OrderBookClient(API_BASE_URL, default_user=user) as client:
        print("Client initialized.")
        # ... use client methods ...


asyncio.run(run_client())
```

#### Use EVM accounts as T+ accounts

An EVM account can back a T+ account: it signs one fixed message and the T+ identity is derived from that signature, so the same wallet always maps to the same T+ account (the one the T+ frontend derives on wallet login).

Pass the account itself anywhere a `User` is accepted, whether that is `default_user=`, a per-call `user=`, or a `signer=`:

```python
from ape import accounts

account = accounts.load("me")

async with OrderBookClient(API_BASE_URL, default_user=account) as client:
    await client.get_user_inventory()  # signs as the T+ user behind the account
    await client.create_limit_order(..., user=account)  # per-call override
```

An `eth_account` signer works the same way, with no `[evm]` extra:

```python
from eth_account import Account

client = OrderBookClient(API_BASE_URL, default_user=Account.from_key("0x..."))
```

Use `load_user_from_ape_account` to hold the `User` itself, for example to read its public key or to pick a sub-account. `load_user` loads stored keyfiles by name, so Ape aliases and keyfile names occupy separate namespaces and cannot collide:

```python
from tplus.utils.user import load_user_from_ape_account

user = load_user_from_ape_account("me")  # by Ape alias (needs the `evm` extra)
user = load_user_from_ape_account(account)  # an already-loaded Ape account
```

The result is a normal T+ `User` and signs every request the same way.

#### REST API Usage

The client offers async methods for common REST endpoints:

**Fetching Data:**

```python
# Read the best 50 levels per side for asset index 200
from tplus.client import MarketDataClient
from tplus.model.asset_identifier import AssetIdentifier

example_asset = AssetIdentifier(200)
md_client = MarketDataClient("http://localhost:8011", default_user=user)
orderbook = await md_client.get_orderbook_snapshot(example_asset, limit=50)
print(f"Snapshot Sequence: {orderbook.sequence_number}")

# Get Klines for an asset
klines = await md_client.get_klines(example_asset)
print(f"Klines: {klines}")

# Get Market Details for an asset
market_details = await client.get_market(example_asset)
print(
    f"Market Details: Price Decimals={market_details.book_price_decimals}, Quantity Decimals={market_details.book_quantity_decimals}"
)

# Get orders for the user
user_orders, _ = await client.get_user_orders()
print(f"User Orders: {user_orders}")

# Get trades for the user and asset (per-user trades live on the market-data-service)
user_asset_trades = await md_client.get_user_trades_for_asset(example_asset, user=user)
print(f"User Asset Trades: {user_asset_trades}")

# Get user inventory
inventory = await client.get_user_inventory()
print(f"Inventory: {inventory}")
```

Public MDS trades, candlesticks and tickers expose millisecond timestamp fields
alongside the existing nanoseconds. `Ticker.open_interest.timestamp_ms` uses the
open-interest measurement time; `KlinesPage.truncated_before_ms` is optional.
The client derives missing aliases from nanoseconds for older server responses.
REST parsers and public WebSocket models expose the same fields.

**Creating Orders:**

Pass order prices, trigger prices and quantities as `Decimal` in whole units:
`Decimal("105400.25")` is the price of one base unit in the quote asset and `Decimal("0.15")` is
0.15 base units. The client scales them by the market's `book_price_decimals` and
`book_quantity_decimals`. Any other type, or a value that does not scale to a whole `u64`, raises
`ScaleError`. To send book units, build the request yourself and pass it to `send_order`, or
to `replace_multiple_orders` or `amend_multiple_orders` for a replace or an amend. `TriggerAbove`
and `TriggerBelow` take only a `Decimal` or an `int`, the book units of a prebuilt request, and
refuse any other type when built.

Each order method also takes its order terms as one model from `tplus.model.order_params`, the same
one an ordered batch step holds: `create_limit_order_from_params(LimitOrderParams(...))`, and
likewise `create_market_order_from_params`, `replace_order_from_params` and
`amend_order_from_params`.

```python
# Ensure example_asset is defined (e.g., from "Fetching Data" section)
from decimal import Decimal

from tplus.model.asset_identifier import AssetIdentifier

example_asset = AssetIdentifier(200)

# Create a Market for an asset (idempotent)
market_creation_response = await client.create_market(asset_id=example_asset)
print(f"Market Creation Response: {market_creation_response}")

# Create a Market Order for a specific asset
market_response = await client.create_market_order(
    asset_id=example_asset,
    base_quantity=Decimal("10"),  # whole base units
    side="Buy",
    fill_or_kill=False,
)
print(f"Market Order Response: {market_response}")

# Create a Limit Order for a specific asset
# Good-Till-Cancelled limit order
from tplus.model.limit_order import GTC

limit_response = await client.create_limit_order(
    asset_id=example_asset,
    quantity=Decimal("5"),
    price=Decimal("10.00"),
    side="Sell",
    time_in_force=GTC(),
)
print(f"Limit Order Response: {limit_response}")

# Cancel an Order
# Order ID should be obtained from an order creation response.
order_id_to_cancel = "actual-order-id-from-api"  # Replace with a real order ID
cancel_response = await client.cancel_order(order_id=order_id_to_cancel, asset_id=example_asset)
print(f"Cancel Order Response: {cancel_response}")

# Replace an Order
# Original Order ID should be from an existing, open order.
original_order_id_to_replace = "actual-original-order-id"  # Replace with a real order ID
replace_response, revision = await client.replace_order(
    original_order_id=original_order_id_to_replace,
    asset_id=example_asset,
    new_quantity=Decimal("6"),  # Effective lifetime-total quantity
    new_price=Decimal("10.50"),  # Effective limit price
)
print(f"Replace Order Response: {replace_response}")
# `revision` is the replacement's timestamp_ns; a later amend_order must quote it as
# expected_authorization_revision.

# Replace several open orders in one request (up to 50). Each item is signed on its own;
# the OMS sends one message per market and returns one status per item, in order.
batch_replace_response = await client.replace_multiple_orders(
    [
        await client.prepare_replace_order_request(
            original_order_id=oid,
            asset_id=example_asset,
            new_quantity=Decimal("6"),
            new_price=price,
        )
        for oid, price in [("order-a", Decimal("10.50")), ("order-b", Decimal("10.40"))]
    ]
)
for status in batch_replace_response.batch_order_status:
    print(f"{status.order_id}: {status.status} {status.reason or ''}")
```

See `examples/rest_usage.py` for a runnable demonstration.

#### Ordered batches (client side)

`execute_ordered_batch` runs your trading actions one at a time, starting each only after the
previous one completed.

**The batch runs in your client, as one OMS request per step.** It is not atomic: completed steps
stay done when a later step fails. An `uncertain` step may have taken effect, so check your orders
and balances before running anything again. A refused transfer or position clear may or may not
have used its signed nonce, so check balances before rerunning one.
A batch takes up to 50 steps; each step gets 30 seconds (including the wait for a fill), within 5
minutes for the whole batch, and an unfilled order's remainder cancel and the wait for it to end get
30 seconds each more. An invalid batch, or a client created with `use_ws_control`, is refused before
anything is sent.

```python
from decimal import Decimal

from tplus.client.ordered_batch import (
    FULL_BALANCE,
    ClearPosition,
    CreateLimitOrder,
    Transfer,
    execute_ordered_batch,
)
from tplus.model.asset_identifier import AssetIdentifier
from tplus.model.order import Side, TradeTarget
from tplus.model.order_params import LimitOrderParams

example_asset = AssetIdentifier(200)
usd_token = AssetIdentifier(
    "a0b86991c6218b36c1d19d4a2e9eb0ce3606eb48000000000000000000000000@000000000000000001"
)
report = await execute_ordered_batch(
    client,
    [
        CreateLimitOrder(
            params=LimitOrderParams(
                asset_id=example_asset,
                side=Side.SELL,
                quantity=Decimal("5"),
                price=Decimal("100"),
                target=TradeTarget(account=1, is_spot=False),
            )
        ),
        ClearPosition(account=1, asset_index=200),
        Transfer(source_index=1, target_index=0, asset=usd_token, amount=FULL_BALANCE),
    ],
)
for result in report.results:
    print(result.model_dump_json(exclude_none=True))
```

From the CLI, the same batch is a JSON list of steps tagged by `kind`, an order step's terms
under `params`:

```json
[
  {
    "kind": "create_limit_order",
    "params": {
      "asset_id": "200",
      "side": "Sell",
      "quantity": "5",
      "price": "100",
      "target": {"account": 1, "is_spot": false}
    }
  },
  {"kind": "clear_position", "account": 1, "asset_index": 200},
  {
    "kind": "transfer",
    "source_index": 1,
    "target_index": 0,
    "asset": "a0b86991c6218b36c1d19d4a2e9eb0ce3606eb48000000000000000000000000@000000000000000001",
    "amount": "full_balance"
  }
]
```

```shell
tplus batch validate batch.json                       # checks the file, sends nothing
tplus batch run batch.json                            # runs it, exits 1 when the batch did not run to the end
tplus batch run batch.json --allow-failures          # sets allow_failure on every step
tplus batch run batch.json --no-allow-failures       # clears allow_failure on every step
```

See `examples/ordered_batch.py` for a runnable demonstration.

##### Steps

| `kind` | Fields | Completed when |
| --- | --- | --- |
| `create_limit_order` | `params` (`LimitOrderParams`), `wait_for_fill`? | the order filled completely, or the book accepted it when the step does not wait |
| `create_market_order` | `params` (`MarketOrderParams`), `wait_for_fill`? | the order filled completely, or one sized by `quote_quantity` once its unfilled quote is short of one quantity step at its average fill price, or the book accepted it when the step does not wait |
| `amend_order` | `params` (`AmendOrderParams`) | the book applied it |
| `replace_order` | `params` (`ReplaceOrderParams`) | the book applied it |
| `cancel_order` | `order_id`, `asset_id` | the book removed the order |
| `cancel_orders` | `order_ids` (at least one) | never: `queued` once dispatched, `no_effect` when none is open |
| `cancel_all_orders` | none (every market and every sub-account) | no order created before the step is open; `queued` when a market was not dispatched |
| `cancel_all_orders_for_asset` | `asset_id` (every sub-account) | no order in the market created before the step is open; `queued` when the market was not dispatched |
| `clear_position` | `account`, `asset_index`, `nonce`? | the clearing engine applied it |
| `transfer` | `source_index`, `target_index`, `asset`, `amount` (whole units, or `full_balance`), `nonce`? | the destination was credited |

Every step also takes `allow_failure` (default `false`). Unknown keys are refused. An order step's
`params` are the order terms of the matching client method (`create_limit_order`,
`create_market_order`, `amend_order`, `replace_order`), so prices and quantities are whole-unit
decimals, written as strings in JSON. `target` is `{"account": N, "is_spot": bool}`, account 1 spot
when absent. `new_trigger` is `{"PriceAbove": {"price": "P"}}` or
`{"PriceBelow": {"price": "P"}}` with P in whole units like the order price; `{"above": "P"}`,
`{"price_below": "P"}`, `{"trigger_above_price": "P"}` (any case) and
`{"direction": "below", "price": "P"}` work too. A create step's `trigger` is
`{"condition": <the same>}`, with an optional `parent_order_id`. `wait_for_fill` chooses whether a
create step waits for its order to fill; a trigger order does not wait by default, any other order
does. A missing `order_id` or `nonce` is
generated when the step is sent. A transfer into or out of funding (account 0) names the token by
address, never an asset index. A full-balance transfer moves the balance shown when its step runs,
to 18 decimals. An amend with no expected revision uses the revision an earlier step of the batch
moved the order to.
Sync orders are not batch steps, because they settle after matching.

##### Outcomes

| Outcome | Meaning | Batch runs on |
| --- | --- | --- |
| `completed` | the server confirmed the effect | yes |
| `queued` | accepted, the effect lands later (a queued transfer, dispatched cancels) | with `allow_failure` |
| `partial_fill` | the book canceled the order after a partial fill; `filled_quantity` stays | with `allow_failure` |
| `incomplete` | not filled by the step deadline nor ended by the end of the wait after its remainder cancel (`remainder_cancel` is that cancel's outcome), or orders a cancel-all dispatched still open at the step deadline | no |
| `no_effect` | nothing to act on (an empty balance, a cancel of several orders none of which is open) | with `allow_failure` |
| `failed` | refused (a `Rejected` answer, HTTP 4xx, or a 503 `WARMING_UP`, `SERVER_BUSY` or `RISK_PARAMS_UNAVAILABLE`), or not sent because preparing it failed (a balance or market read, or a price or quantity that does not scale to the book's units), or a created order the book canceled before any fill | with `allow_failure` |
| `uncertain` | no clear answer (any other HTTP 5xx, a transport error, a timeout, an unreadable answer); may have taken effect | no |
| `unexecuted` | not sent: an earlier step stopped the batch, or the batch deadline passed | |

Each result also carries what is needed to reconcile it by hand: `order_id`, `revision`, `nonce`,
`amount` (whole units, as a string), `filled_quantity`, `matures_at_ns`, `dispatched`.

#### WebSocket Streaming

To maintain a local orderbook, subscribe to the depth stream and buffer its diffs before calling
`await md_client.get_orderbook_snapshot(example_asset, limit=-1)`, the complete book, as when `limit`
is omitted. Follow the [depth synchronization guide](https://docs.tplus.cx/guides/market-data-client#raw-depth-sync)
for sequence gaps and resets.

```python
from tplus.model.asset_identifier import AssetIdentifier
from tplus.model.orderbook import OrderBookDiff
from tplus.model.trades import Trade

example_asset = AssetIdentifier(200)

# Stream Order Book Diffs
async for diff_update in md_client.stream_depth(example_asset):
    if isinstance(diff_update, OrderBookDiff):
        print(
            f"[Depth] Seq={diff_update.sequence_number}, Asks={len(diff_update.asks)}, Bids={len(diff_update.bids)}"
        )

# Stream Finalized Trades
async for trade in md_client.stream_finalized_trades():
    if isinstance(trade, Trade):
        print(f"[Trade] ID: {trade.trade_id}, Price: {trade.price}, Qty: {trade.quantity}")
# Add logic to handle the trade

# Other available streams:
# client.stream_orders() -> OrderEvent
# client.stream_klines(asset_id) -> Timebar
```

#### Deprecated OMS WebSocket endpoints

The OMS `/control` socket and the separate OMS event streams are deprecated,
replaced by `/stream` (they work unchanged; no removal date is set). Use
`OrderBookClient(use_ws_stream=True)`: order mutations go over `/stream`, and
`subscribe_stream([...])` with `stream_events()` replaces the per-stream methods:

| Deprecated | Endpoint | `/stream` channel |
| --- | --- | --- |
| `use_ws_control=True` | `/control` | control requests (`use_ws_stream=True`) |
| `stream_orders` | `/orders` | `orders` |
| `stream_user_trade_events` | `/trades/user/events/{user_id}` | `user-trades` |
| `stream_user_finalized_trades`, `stream_user_trades` | `/trades/user/{user_id}` | `user-finalized-trades` |
| `stream_user_positions` | `/positions/ws/{user_id}` | `positions` |
| `stream_user_events` | `/account/events/{user_id}` | `user-events` |
| `stream_sync_fills` | `/sync/pending-fills` | `pending-fills` |

`account-stats` and `at_risk` have no per-stream method here; read them on
`/stream` too. `stream_intent` (`/intent/ws`) is not deprecated: intent aggregates
per OMS, and `/stream` is refused on an OMS that does not manage the user. The
market-data streams are not affected.

See `examples/websocket_usage.py` for a runnable demonstration using `asyncio.gather` to run multiple streams concurrently.

#### Token Recovery

When a bearer token stops working before it actually expires (e.g. from a service restart), both transports recover on their own. A REST response rejected with `401` and the code `UNAUTHORIZED`, or a WebSocket handshake rejected with `401`, re-authenticates and retries once; a second rejection is raised to the caller. A `403` is a missing permission and is raised as it is. Requests rejected concurrently share a single re-authentication.

### Contracts

To interact with the on-chain T+ contracts (or sign T+ settlement messages),
install one of the EVM extras:

```shell
pip install "tpluspy[evm]"        # web3.py backend (no Ape)
pip install "tpluspy[evm-ape]"    # adds the Ape backend on top of [evm]
```

The Python API is identical either way. With the **web3.py** backend, point it
at a node via `WEB3_PROVIDER_URI` (read by `web3.auto`) — or call
`tplus.evm.use_web3(rpc_url=...)`:

```shell
export WEB3_PROVIDER_URI="https://arb1.arbitrum.io/rpc"
```

```python
from tplus.evm.contracts import registry, vault

registry.admin()
vault.getApprovedSettlers()
```

With the **Ape** backend, just use `ape console` / `ape run` as usual; it's
auto-detected whenever Ape is connected to a network:

```shell
ape console --network ethereum:sepolia:alchemy
```

```python
In [1]: from tplus.evm.contracts import registry
In [2]: registry.getAssets()
Out[2]: [
    getAssets_return(
        assetAddress=HexBytes("0x000000000000000000000000f08a50178dfcde18524640ea6618a1f965821715"),
        chainId=11155111,
        maxDeposits=100,
    )
]
In [3]: registry.admin()
Out[3]: '0x467a95fC5359edE5d5dDc4f10A1F4B680694858E'
```

See [`docs/userguides/contracts.md`](docs/userguides/contracts.md) for the full
guide, including accounts, settlements, and the higher-level managers.

#### Deposit addresses

`DepositManager.verify_deposit_address` is a client-side check against the chain, run before you
send funds to a deposit address from the deposit sweeper. It checks, in order, that the manager is
on the address's chain, that the address has a factory, that the vault approves the factory as a
depositor, that the factory deposits into this vault, that the factory derives the address for the
user and index, and that the factory's beta gate admits the user. A refusal raises
`DepositAddressError` with a `code`, and a wrong chain or a missing factory raises
`DepositAddressWrongChainError` or `DepositAddressNoFactoryError`. From the CLI, run
`tplus verify-deposit-address`. See
[`examples/verify_deposit_address.py`](examples/verify_deposit_address.py).
