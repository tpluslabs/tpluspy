# tpluspy primer — building scripts after onboarding

Condensed, source-verified recipes for writing `tpluspy` scripts after onboarding. For deeper reference, see `docs/userguides/` (`quickstart.md`, `users.md`, `orders.md`, `asset-identifiers.md`, `clearing-engine.md`, `withdrawals.md`, `contracts.md`, `exceptions.md`).

## 1. Identity — preserve the selected account

These are fragments to compose inside an async function. Pick only the identity and endpoint path matching the account you onboarded; keep secrets inside the script. A saved Ed25519 identity needs neither the wallet-loading lines nor the optional `eth_account` import.

```python
import os
import sys
from pathlib import Path
from eth_account import Account
from tplus.client import OrderBookClient
from tplus.utils.user import DelegatedUser, User, load_user

# Resolve this path from the loaded skill when running outside the checkout root.
sys.path.insert(0, str(Path(".agents/skills/onboard/scripts").resolve()))
from onboard import load_env_file

settings = {**load_env_file(Path(".env")), **{k: v for k, v in os.environ.items() if v}}
OMS_URL = settings["TPLUS_API_BASE_URL"]

# Path A: EVM wallet in TPLUS_PRIVATE_KEY (resolves Terminal accounts AND derived accounts)
evm_pk = settings["TPLUS_PRIVATE_KEY"].strip()
wallet = Account.from_key(evm_pk if evm_pk.startswith("0x") else "0x" + evm_pk)

async with OrderBookClient(OMS_URL) as lookup:
    # Pass account_public_key="<64-hex>" only if the wallet controls multiple accounts.
    user = await lookup.resolve_evm_user(wallet)

# Path B: Local encrypted Ed25519 keyfile under ~/.tplus/users/
# user = load_user("maker")

# Path C: Low-capped Ed25519 bot signer for production hosts (keeps master/EVM key offline)
# bot_signer = load_user("bot-signer")   # registered once via add_multisig_signer(..., max_multisig_permission_level="low")
# user = DelegatedUser(account_public_key="<64-hex-account-id>", signer=bot_signer)
```

- `resolve_evm_user(wallet)` checks the wallet's own compressed secp256k1 key first (current Terminal accounts -> returns `EvmDelegatedUser`), then the legacy derived signer key, and returns the derived Ed25519 master `User` when it owns the account.
- Never pass an EVM private key to `User(private_key=...)` — `User` interprets that argument as a raw Ed25519 seed and produces a different user ID.
- Never print, echo, or commit `TPLUS_PRIVATE_KEY`, Ed25519 private keys, or `TPLUS_PASSWORD`.

## 2. Clients — OMS, MDS, and single-origin API gateway

```python
from tplus.client import MarketDataClient, OrderBookClient, TplusApiClient
from tplus._cli._context import _derive_market_data_base_url

OMS_URL = settings["TPLUS_API_BASE_URL"]
MDS_URL = settings.get("TPLUS_MARKET_DATA_BASE_URL") or _derive_market_data_base_url(OMS_URL)

# Separate OMS and MDS origins (default public deployment):
async with (
    OrderBookClient(OMS_URL, default_user=user) as oms,
    MarketDataClient(MDS_URL, default_user=user) as mds,
):
    inventory = await oms.get_user_inventory()
    trades_page = await mds.get_user_trades(limit=20)

# Single-origin API gateway fronting both OMS and MDS:
async with TplusApiClient(OMS_URL, default_user=user, use_ws_control=True) as api:
    inventory = await api.oms.get_user_inventory()
    trades_page = await api.mds.get_user_trades(limit=20)
```

- The MDS default matches `onboard.py`: replace the `oms.`/`oms-` host prefix with `mds.`/`mds-`. For any other separate MDS host, set `TPLUS_MARKET_DATA_BASE_URL` explicitly. The gateway path needs only `OMS_URL`.
- **`OrderBookClient(base_url, default_user=..., use_ws_control=False)`**: OMS API — orders, inventory, positions, solvency, margin, trade simulation, markets, transfers, account multisig, and `/orders` + `/trades/user/events/{user_id}` + `/account/events/{user_id}` streams. Pass `use_ws_control=True` to submit order mutations over `/control`.
- **`MarketDataClient(base_url, default_user=...)`**: MDS API — public depth, klines, tickers, public trades, and authenticated user trade history (`get_user_trades`, `get_user_trades_for_asset`).
- **`TplusApiClient(base_url, default_user=..., use_ws_control=False)`**: single-origin gateway exposing `.oms` and `.mds` with independent bearer tokens.
- **`ClearingEngineClient(base_url, default_user=...)`**: direct CE admin/deposit/withdrawal/settlement APIs (onchain helpers need `pip install "tpluspy[evm]"`).

## 3. `tplus` CLI cheatsheet (local or derived Ed25519 accounts only)

The `tplus` command is installed in the workspace's virtual environment by the client setup (fallback: `python -m tplus._cli ...`). It reads local encrypted Ed25519 keyfiles only — it **cannot** represent an `EvmDelegatedUser` (Terminal wallet account). It does **not** load `.env`; export only non-secret variables (never `source .env`):

```bash
export TPLUS_API_BASE_URL=https://oms.tplus.cx   # OMS URL; MDS derives oms->mds (override: TPLUS_MARKET_DATA_BASE_URL)
export TPLUS_ACCOUNT=onboard                     # or pass --tplus-account onboard AFTER the subcommand
tplus accounts show onboard                      # confirm public user ID
```

- **No local account needed:**
  - `tplus env --output-format json`
  - `tplus params list --output-format json --no-pager` *(add `--oms` if `tpluspy[evm-ape]` is installed)*
  - `tplus assets list --output-format json --no-pager` *(add `--oms` if `tpluspy[evm-ape]` is installed)*
  - `tplus markets depth <asset_id>` / `tplus markets klines <asset_id>` / `tplus stream depth <asset_id>`
- **With a local account (`TPLUS_ACCOUNT` or `--tplus-account ALIAS` after the leaf command):**
  - `tplus markets list --output-format json --no-pager` / `tplus markets symbol-map`
  - `tplus balance` *(pass `--tplus-account onboard` after `balance`, not before)*
  - `tplus orders transfer --source 0 --target 1 --asset "$TOKEN" --amount 10` *(whole-unit decimal)*
  - `tplus orders list --output-format json --no-pager` / `tplus orders cancel <order_id> --asset <asset_id>`
  - `tplus trades list --output-format json --no-pager` *(queries MDS; no `--limit` flag)*
  - `tplus stream orders` / `tplus stream user-trades`
  - `tplus batch validate <file.json>` / `tplus batch run <file.json>` *(needed for `post_only` or margin `is_spot: false` orders; `tplus orders place` only submits spot GTC/market orders on account 1)*

CLI gaps: no `positions` command, no trade-simulation command, and no account multisig commands — use `tpluspy` below.

## 4. Verified task → SDK call table

| Task | Call |
| --- | --- |
| Resolve EVM wallet account | `user = await oms.resolve_evm_user(wallet, account_public_key=None)` |
| Inventory & `is_mm` | `await oms.get_user_inventory()` |
| Margin breakdown (with positions) | `await oms.get_user_margin_info(sub_account=1, include_positions=True)` |
| Solvency | `await oms.get_user_solvency()` |
| Positions (paginated) | `page = await oms.get_user_positions_page(limit=1000)` (`page.positions`, `page.next_page`) |
| Open orders (all books) | `orders, raw = await oms.get_user_orders(page=0, limit=1000, open_only=True)` |
| Open orders (one book) | `await oms.get_user_orders_for_book(asset, page=0, limit=1000, open_only=True)` |
| Recent trade history (**MDS**) | `page = await mds.get_user_trades(limit=50)` (`page.trades`, `page.next_page`) |
| Markets (paginated) | `page = await oms.get_markets(page=0, limit=1000)` (`page.markets`, `page.next_page`) |
| Single market metadata | `await oms.get_market(asset)` |
| Orderbook snapshot (**MDS**) | `await mds.get_orderbook_snapshot(asset, limit=-1)` (`-1` for full book) |
| Account multisig config | `await oms.get_multisig_config()` |
| Add `low`-capped bot signer | `await oms.add_multisig_signer(bot_signer, weight=1, max_multisig_permission_level="low")` |
| Funding account transfer (`0 -> 1`) | `await oms.request_transfer(source_index=0, target_index=1, transfer_asset=AssetIdentifier(token), transfer_amount=Decimal("10"))` |
| Non-mutating trade simulation | `await oms.init_trade_simulation(sub_account=1, asset_id=asset, is_buy=True, size="...", limit_price="...", trade_type="margin")` |
| Place margin post-only limit order | `await oms.create_limit_order(asset_id=asset, side="Buy", price=Decimal("..."), quantity=Decimal("..."), time_in_force=GTC(post_only=True), target=TradeTarget.margin_account_margin_trade(), order_id=generate_order_id())` |
| Cancel / replace / amend | `await oms.cancel_order(order_id, asset)` / `await oms.replace_order(...)` / `await oms.amend_order(...)` |
| Stream order / fill events | `oms.stream_orders()` / `oms.stream_user_trade_events()` (`Confirmed` → `Finalized` / `Rollbacked`) |

## 5. DMM-equivalent recipes (current `tpluspy` APIs)

### A. Add a `low`-capped bot signer (explicit human approval)

```python
from tplus.utils.user import DelegatedUser, UserManager

bot_signer = UserManager().generate("bot-signer")  # run interactively; stores encrypted keyfile
# Read the account's thresholds and obtain authorization for this weight first.
low_weight = (await oms.get_multisig_config())["thresholds"]["low"]
await oms.add_multisig_signer(bot_signer, weight=low_weight, max_multisig_permission_level="low")
bot_user = DelegatedUser(user.public_key, bot_signer)
```

### B. Funding account transfer `0 -> 1` (live mutation; whole-unit `Decimal`)

```python
from decimal import Decimal
from tplus.model.asset_identifier import AssetIdentifier

# Copy exact "<32-byte-hex>@<9-byte-hex>" token ID from GET /registry/assets or inventory["accounts"]["0"]["spot_token_balances"].
# Omit target_account_type for existing trading account 1 (created automatically on first deposit).
result = await oms.request_transfer(
    source_index=0,
    target_index=1,
    transfer_asset=AssetIdentifier(token_id),
    transfer_amount=Decimal("10"),
)
```

### C. Read-only readiness check & non-mutating trade simulation

```python
import time
from decimal import ROUND_CEILING, Decimal
import httpx
from tplus.model.asset_identifier import AssetIdentifier

asset = AssetIdentifier(2)  # choose an active native market from await oms.get_markets()

async with httpx.AsyncClient(base_url=OMS_URL) as pub:
    server_ns = int((await pub.get("/time")).raise_for_status().json()["server_time_ns"])
    skew_ms = (time.time_ns() - server_ns) / 1_000_000
    assert abs(skew_ms) < 1000, f"clock skew too large: {skew_ms:.1f} ms"
    ready = (await pub.get(f"/market/{asset}/ready")).raise_for_status().json()
    assert ready.get("ready") is True, f"market not ready: {ready}"

market = await oms.get_market(asset)
depth = await mds.get_orderbook_snapshot(asset)
assert depth.bids and not depth.stale, "depth missing or stale"

margin = await oms.get_user_margin_info(sub_account=1, include_positions=True)
acct1 = margin.accounts[1]
assert acct1.above_im_requirement and not acct1.margin_calls

# The simulation runs order create's checks: size a multiple of the quantity step
# (`min_order_size`), and size * price at least `min_order_value`.
best_bid = Decimal(str(depth.bids[0][0]))
step = Decimal(market.min_order_size)
steps = (market.min_order_value / best_bid / step).to_integral_value(ROUND_CEILING)
sim = await oms.init_trade_simulation(
    sub_account=1,
    asset_id=asset,
    is_buy=True,
    size=format(steps * step, "f"),
    limit_price=str(best_bid),
    trade_type="margin",
)
assert sim.trade_accepted, f"simulation rejected ({sim.rejection_reason}): {sim}"
```

### D. Passive post-only margin quote & terminal cancel proof (live mutation)

```python
import asyncio
from decimal import Decimal
from tplus.client import OrderBookClient
from tplus.model.limit_order import GTC
from tplus.model.order import TradeTarget
from tplus.model.order_id import generate_order_id

TERMINAL = {"Cancelled", "Closed", "Completed"}
order_id = generate_order_id()  # fresh <= 24-byte ID; persist before sending

async with OrderBookClient(OMS_URL, default_user=user, use_ws_control=True) as oms:
    # Choose passive_price well below best bid and passive_price * qty >= 5 quote units.
    created = await oms.create_limit_order(
        asset_id=asset,
        side="Buy",
        price=Decimal(passive_price),
        quantity=Decimal(test_qty),
        time_in_force=GTC(post_only=True),
        target=TradeTarget.margin_account_margin_trade(),
        order_id=order_id,
    )
    assert created.status == "Received", f"rejected: {created}"

    live = await oms.get_order(order_id)
    print("Quote read-back:", live.order_id, live.tplus_order_id, live.status)
    await oms.cancel_order(order_id, asset)
    for _ in range(20):
        state = await oms.get_order(order_id)
        if state.status in TERMINAL or state.removal_reason is not None:
            break
        await asyncio.sleep(0.25)
    else:
        raise RuntimeError(f"{order_id} did not reach terminal state")

    # Confirm absence across all open-order pages
    page = 0
    while True:
        batch = await oms.get_user_orders_for_book(asset, page=page, limit=1000, open_only=True)
        assert all(o.order_id != order_id for o in batch)
        if len(batch) < 1000:
            break
        page += 1
```

If submission or cancellation times out, the outcome is unknown. Reconcile the persisted client order ID with `get_order` and the lookup APIs before retrying; never assume a timeout means no order was admitted. Resume cancellation and terminal/open-order verification for any admitted order. Use the same approved parameters for simulation and the live drill.

## 6. Things that bite

- **Asset identifiers are not tickers:** Use a registry index (`AssetIdentifier(2)`) or `<32-byte-hex>@<9-byte-chain-hex>` built with `AssetAddress.from_evm_address("0x...", chain_id=42161)` / `ChainID.evm(42161)`. A market's symbol is in its `asset` field (`tplus markets symbol-map`).
- **Whole-unit `Decimal` everywhere in current `tpluspy`:** Order prices, order quantities, and `request_transfer(..., transfer_amount=...)` all require `Decimal` whole units (`ScaleError` on `int`). Onchain `DepositVault.deposit` uses token chain decimals; raw REST transfers use 18-decimal integer strings.
- **`TradeTarget` defaults to spot (`is_spot=True`):** Pass `TradeTarget.margin_account_margin_trade()` explicitly for margin orders.
- **Order IDs & resting minimum:** Client order IDs are capped at 24 UTF-8 bytes (`generate_order_id()`) and retained for 420 s; resting `GTC`/`GTD` orders require `price * quantity >= 5` quote units.
- **Fill finality:** `status == "Received"` is orderbook admission only. Watch `oms.stream_user_trade_events()` for `Confirmed` → `Finalized` (or `Rollbacked`).
- **Errors:** Structured API refusals raise subclasses of `tplus.exceptions.OmsError` (`AuthError`, `NotFoundError`, `OrderRejected`, `RateLimitError`, `ServerError`), which also inherit from `httpx.HTTPStatusError`.
