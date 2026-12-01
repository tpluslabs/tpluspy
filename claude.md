# tpluspy

Python client library for the T+ ecosystem. Provides:

- Async REST + WebSocket clients for `tplus-core`'s order-management system, orderbook, and clearing engine.
- Pydantic v2 models for the t+ wire protocol.
- Ed25519 user-key signing (load/create/manage local keyfiles).
- Optional EVM contract layer for on-chain interactions (vaults, registry, deposits, approvals) — runs on either web3.py or Ape.

The Rust workspace it talks to lives at <https://github.com/tpluslabs/tplus-core> (currently vendored one directory up at `../` while the two trees still cohabit a single repo; eventually `tpluspy` will split into its own repo).

## ⚠ The EVM extras boundary — read this first

`tpluspy` ships in tiers, and the split matters for **both users and contributors**:

- **Core install (`pip install tpluspy`)** — only the httpx-based REST/WS clients, Pydantic models, and Ed25519 user signing. No `web3`, `eth-account`, `eip712`, `hexbytes`, `ape`, `eth-ape`, `ape-tokens`. Using anything in `tplus.evm` that actually touches a chain raises a clear "install `tpluspy[evm]`" error (the modules now *import* fine — backend resolution is lazy — but calling a contract needs a backend).
- **`pip install "tpluspy[evm]"`** — adds **web3.py** (`web3`, `eth-account`, `eip712`, `eth-keys`, `hexbytes`) plus `click`. This is the web3-only backend; enough for everything in `tplus.evm` against a plain JSON-RPC node (set `WEB3_PROVIDER_URI`, read by `web3.auto`).
- **`pip install "tpluspy[evm-ape]"`** — `tpluspy[evm]` **plus Ape** (`eth-ape`, `ape-tokens`). When Ape is installed and connected to a network, `tplus.evm` auto-detects it and uses it as the backend, so `ape console` / `ape run` work exactly as before.

`tplus.evm.contracts` (`Registry`/`DepositVault`/`CredentialManager`, the `registry`/`vault`/`credential_manager` singletons) and `tplus.evm.managers` are backend-neutral — the *same* API on either backend; only the chain I/O library differs. The backend lives behind `tplus.evm.backends` (`EVMBackend` ABC, `Web3Backend`, `ApeBackend`); resolve it with `tplus.evm.get_backend()` and override with `tplus.evm.use_web3(...)` / `tplus.evm.use_ape()`.

If the user's task only involves talking to a running `tplus-core` (placing orders, reading inventory, streaming trades, signing requests with their T+ key), the **core install is enough** — don't suggest an EVM extra and don't reach for `web3`/`ape` imports. If the task touches chain state, require `[evm]` (or `[evm-ape]` if they want Ape).

When developing the library, treat `tplus/evm/` (and anything that imports `web3`/`eth_account`/`ape`/`hexbytes`/`eip712`) as optional. Never import those at module top-level from non-EVM code paths — guard with local imports inside the EVM-only branches, or keep the dependency contained inside `tplus/evm/`. Inside `tplus/evm/`, only `tplus.evm.backends.web3` may import `web3` and only `tplus.evm.backends.ape` / `tplus.evm.backends._ape_project` may import `ape` — both lazily, inside functions, so `import tplus.evm.contracts` works with neither library installed.

______________________________________________________________________

# For users of the library

This section is what Claude should reach for when a user is **using** `tpluspy` to build something.

## First time here? Run the onboarding skill

If a user has just cloned this repo and wants to get started — connect their
wallet/EVM key to T+, find out whether they already have a T+ account and see
what's in it, or create a new frontend-compatible account — use the onboarding
skill: [`.claude/skills/onboard/SKILL.md`](.claude/skills/onboard/SKILL.md).
Codex CLI discovers the same skill through
[`.agents/skills/onboard`](.agents/skills/onboard); run `/skills` and choose
`onboard`, or type `$onboard onboard me to T+`.

It derives the user's T+ identity from the EVM key in `TPLUS_PRIVATE_KEY` (the
same derivation the T+ frontend does on wallet login), looks it up via
`POST /multisig/signers`, dumps the account state if it exists, and otherwise
generates account-creation scripts.

The flow reads two values from `.env`: `TPLUS_PRIVATE_KEY` (your EVM key) and
`TPLUS_API_BASE_URL` — the T+ OMS base URL. **Production is
`https://oms.tplus.cx`.** This is the *sole* T+ URL; every other T+ service URL
derives from it by host substitution (e.g. market data at `https://mds.tplus.cx`),
so don't introduce per-service base-URL vars.

After onboarding, the agent-facing primer at
[`.claude/skills/onboard/reference/tpluspy-primer.md`](.claude/skills/onboard/reference/tpluspy-primer.md)
is the jumping-off point for building scripts against the account. (The onboarding
key derivation uses `eth_account` personal-sign **only** to reproduce the
frontend's login signature — it is not a T+ request-signing path; see "Signing
model" below.)

## Where the canonical docs live

Before answering anything non-trivial, prefer the user guides in `docs/userguides/` over reconstructing behaviour from memory. They are the source of truth and stay current with the code. Always cite or link the relevant page so users can read more.

| Topic                                                | Read first                                                                     |
| ---------------------------------------------------- | ------------------------------------------------------------------------------ |
| Install + first order                                | [`docs/userguides/quickstart.md`](docs/userguides/quickstart.md)               |
| User keys, signing, sub-accounts                     | [`docs/userguides/users.md`](docs/userguides/users.md)                         |
| **Asset identifiers — index vs. `address@chain_id`** | [`docs/userguides/asset-identifiers.md`](docs/userguides/asset-identifiers.md) |
| Placing / replacing / cancelling / streaming orders  | [`docs/userguides/orders.md`](docs/userguides/orders.md)                       |
| Clearing engine (deposits, settlements, etc.)        | [`docs/userguides/clearing-engine.md`](docs/userguides/clearing-engine.md)     |
| Withdrawals                                          | [`docs/userguides/withdrawals.md`](docs/userguides/withdrawals.md)             |
| EVM contracts (`[evm]` web3.py / `[evm-ape]` Ape)    | [`docs/userguides/contracts.md`](docs/userguides/contracts.md)                 |
| Exception hierarchy                                  | [`docs/userguides/exceptions.md`](docs/userguides/exceptions.md)               |

API reference pages live in `docs/methoddocs/` (autodoc'd from the source).

## Install

```shell
pip install tpluspy              # core: REST/WS clients + Ed25519 signing only
pip install "tpluspy[evm]"       # adds web3.py for on-chain work
pip install "tpluspy[evm-ape]"   # adds Ape on top of [evm]
```

Pick the core install for pure tplus API work. Pick `[evm]` (web3.py) whenever the task involves t+ contracts, vaults, the asset registry, or deposits/withdrawals that touch chain; pick `[evm-ape]` instead if the user works in Ape. Both expose the same `tplus.evm` API. The web3.py backend reads its node URL from `WEB3_PROVIDER_URI` (or `tplus.evm.use_web3(rpc_url=...)`); the Ape backend is auto-detected when Ape is connected.

## The anchor objects

Almost every workflow starts by constructing one of these:

```python
from tplus.utils.user import User, load_user, UserManager
from tplus.client import OrderBookClient, ClearingEngineClient, MarketDataClient
```

- `User` — the signing identity. `User()` mints an ephemeral keypair; `load_user("name")` loads a stored, password-encrypted keyfile; `UserManager` enumerates / saves / sets defaults.
- **An EVM account can be a T+ user.** Pass an Ape `AccountAPI` or an `eth_account` account anywhere a `User` is accepted (`default_user=`, per-call `user=`, `signer=`). Everything funnels through `tplus.utils.user.to_user`, which resolves it via `UserManager.load_from_evm_account`: the T+ identity is derived from one EIP-191 signature and held per address. `load_user_from_ape_account(alias_or_account)` returns the `User` itself. `load_user` is keyfile-only, so Ape aliases and keyfile names can't collide.
- **That derivation is not the frontend's account id.** The T+ frontend registers the wallet's *own* secp256k1 key as an additional signer and finds the account id via `POST /multisig/signers`; the account's Ed25519 master is random and carries weight 0. `await client.resolve_evm_user(account)` does that lookup and returns an `EvmDelegatedUser` that co-signs with the wallet under EIP-191. Reserve `User.from_evm_account` / passing the account directly for tpluspy-created accounts.
- `OrderBookClient(base_url=..., default_user=...)` — talks to the OMS/orderbook (orders, user trades/inventory/positions/margin, `/market` + `/markets`, order/user-trade streams). The signing identity is `default_user=` (keyword); per-call `user=` overrides it.
- `MarketDataClient(base_url=..., default_user=...)` — client for the `market-data-service`: public market data (klines, order-book depth, public trades, 24h tickers, and their WS streams — unauthenticated) plus per-user trade history (`get_user_trades*`, which authenticates against MDS with its own token). Default base URL `http://localhost:8011`.
- `ClearingEngineClient(base_url=..., default_user=...)` — talks to the CE directly (deposits, withdrawals, settlements, vaults, asset registry, decimals, admin). Sub-APIs are exposed as cached properties: `client.deposits`, `client.withdrawals`, `client.settlements`, `client.vaults`, `client.assets`, `client.decimals`, `client.admin`. There's also `ClearingEngineClient.from_local(user)` for `127.0.0.1:3032`.

Both clients are async; use `async with` to get automatic cleanup:

```python
async with OrderBookClient(base_url="http://127.0.0.1:8000", default_user=user) as client:
    ...
```

## Common task → call

| Task                          | Call                                                                                                           |
| ----------------------------- | -------------------------------------------------------------------------------------------------------------- |
| Load my stored user           | `user = load_user("alice")` (prompts for password if needed)                                                   |
| Use my Ape/EVM account        | pass it as `default_user=` / `user=` / `signer=`, or `load_user_from_ape_account("me")`                        |
| Create an ephemeral user      | `user = User()`                                                                                                |
| List stored users             | `UserManager().list()`                                                                                         |
| Get a market                  | `await client.get_market(AssetIdentifier(200))`                                                                |
| Fetch the book                | `await md_client.get_orderbook_snapshot(asset_id)` *(MarketDataClient)*                                         |
| K-lines / 24h ticker          | `await md_client.get_klines(asset_id)` / `await md_client.get_ticker(asset_id)` / `get_tickers()`              |
| Public trades                 | `await md_client.get_trades()` / `get_trades_for_asset(asset_id)`                                              |
| Place a limit order           | `await client.create_limit_order(quantity=Decimal("5"), price=Decimal("10.00"), side="Sell", time_in_force=GTC(), asset_id=asset_id)` |
| Place a market order          | `await client.create_market_order(side="Buy", base_quantity=Decimal("10"), asset_id=asset_id)`                 |
| Cancel an order               | `await client.cancel_order(order_id, asset_id)`                                                                |
| Replace an order              | `await client.replace_order(original_order_id, asset_id, new_quantity=..., new_price=...)`                     |
| Batch send                    | `await client.send_multiple_orders([req1, req2, ...])`                                                         |
| My open orders for a book     | `await client.get_open_orders_for_book(asset_id)`                                                              |
| All my orders                 | `orders, raw = await client.get_user_orders()`                                                                 |
| My trades                     | `await md_client.get_user_trades(user=user)` / `get_user_trades_for_asset(asset_id, user=user)` *(MarketDataClient, bearer-authed)* |
| My inventory                  | `await client.get_user_inventory()`                                                                            |
| My margin breakdown           | `await client.get_user_margin_info(include_positions=True)`                                                    |
| My solvency                   | `await client.get_user_solvency()`                                                                             |
| Preview "close all positions" | `await client.get_close_all_positions_preview(sub_account_index=1)`                                            |
| Transfer between sub-accounts | `await client.request_transfer(source, target, asset, amount, target_account_type)`; kind builders (`isolated`, `cross_margin`) live in `tplus.model.transfer`; account zero is funding. |
| Run steps in order, each after the last completed | `await execute_ordered_batch(client, actions)` (`tplus.client.ordered_batch`; per-action `allow_failure`, default `False`, or `allow_all_failures`/`allow_no_failures`; client side, not atomic; CLI `tplus batch run`) |
| Stream order events           | `async for ev in client.stream_orders(): ...`                                                                  |
| Stream my positions           | `async for update in client.stream_user_positions(): ...`                                                      |
| Stream finalized trades       | `async for t in md_client.stream_finalized_trades(): ...` *(MarketDataClient)*                                  |
| Stream depth diffs            | `async for d in md_client.stream_depth(asset_id): ...` *(MarketDataClient)*                                     |
| Stream klines                 | `async for k in md_client.stream_klines(asset_id): ...` *(MarketDataClient)*                                    |
| Stream **my** trade events    | `async for t in client.stream_user_trade_events(): ...`                                                        |
| Deposit (CE)                  | `ClearingEngineClient(...).deposits...` (see `examples/deposit.py`)                                            |
| Withdraw (CE)                 | `ClearingEngineClient(...).withdrawals...`                                                                     |
| Settle (CE)                   | `ClearingEngineClient(...).settlements...` (see `examples/settlement.py`)                                      |

## Asset identifiers

**Read [`docs/userguides/asset-identifiers.md`](docs/userguides/asset-identifiers.md) for the canonical reference, and prefer pointing users there.**

Quick rules so Claude doesn't get this wrong:

- `AssetIdentifier` is a t+-specific format — **not** a ticker/symbol. `AssetIdentifier("BTC-PERP")` does not work. Never invent a symbol form.

- Accepted forms:

  1. **Registry index** — `AssetIdentifier(200)` or `AssetIdentifier("200")`.
  2. **`address@chain_id` string** — where `chain_id` is the **t+ 9-byte chain ID (18 hex chars)**, *not* a raw EVM chain id like `42161`. The format is `<routing_id:1B><vm_id:8B>`. So Arbitrum (`42161` = `0xa4b1`) is `00000000000000a4b1`. Hand-encoding is error-prone — use the helpers below.

  Over JSON the backend sends both forms as plain strings (`"200"` or `"<address>@<chain>"`).

- Helpers (use these):

  ```python
  from tplus.model.asset_identifier import AssetIdentifier, AssetAddress
  from tplus.model.types import ChainID

  AssetIdentifier(200)
  AssetAddress.from_evm_address("0xToken...", chain_id=42161)  # builds the @<9-byte hex> for you
  ChainID.evm(42161)  # ChainID('00000000000000a4b1')
  ChainID.from_parts(routing_id=1, vm_id=101)  # non-EVM routing
  ```

- **Use `AssetAddress` vs. `ChainAddress` by semantic role**, not by typing convenience. They are the same type (`AssetAddress` is a `TypeAlias` for `ChainAddress` re-exported from `tplus.model.asset_identifier`), but the name carries meaning at the call site:

  - `AssetAddress` — anywhere the value is a tradable asset (constructing `AssetIdentifier`, identifying tokens in settlement requests, decimals lookups, etc.).
  - `ChainAddress` — anywhere the value is a non-asset chain-scoped address: registered deposit vaults, the asset registry, the credential manager, MM/settler EOAs. Concrete signals: `ClearingEngineClient.vaults.get()` returns `list[ChainAddress]`; `set_credential_manager_address(...)` takes `ChainAddress`. Don't rename these to `AssetAddress`.

  When in doubt, ask "is this thing tradable?" — yes → `AssetAddress`, no → `ChainAddress`. Apply this in code, docs, and examples consistently.

- Most client methods accept `AssetIdentifier | str` and coerce; the string must still be one of the forms above. Build the identifier once and pass the object through, rather than re-stringifying it on each call.

## Quantities, prices, decimals

All on-the-wire quantities and prices are **integers in the book's native units**. The book's price/quantity decimals come from `Market` (`book_price_decimals`, `book_quantity_decimals`) and `OrderBookClient` caches them per asset. Order methods take prices, trigger prices and quantities as `Decimal` in whole units and scale them; to send book units, build the request and pass it to `send_order`. Internal inventory values are normalized to 1e18 (`INVENTORY_DECIMALS`).

## Time-in-force

`from tplus.model.limit_order import GTC, GTD, IOC` — pass an instance to `create_limit_order(..., time_in_force=GTC())`.

## Signing model

T+ uses its own **contract-defined signing scheme** across the board: Ed25519 over compact JSON (no spaces, sorted keys), produced by `User.sign()`. Every order, replace, transfer, approval, and settlement request carries this signature; cancels are not signed. On-chain payloads use a t+-specific structured-message variant of the same idea, also defined by the t+ contracts. There is no separate "wallet signing" path: an EVM-derived user signs requests with Ed25519 like any other. The wallet signature is only the seed the Ed25519 key is derived from.

## EVM extra (web3.py or Ape)

**Requires `pip install "tpluspy[evm]"`** (web3.py) **or `pip install "tpluspy[evm-ape]"`** (Ape). Without an EVM extra, calling into `tplus.evm` against a chain raises a clear "install `tpluspy[evm]`" error.

web3.py backend — point it at a node via `WEB3_PROVIDER_URI` (or `tplus.evm.use_web3(rpc_url=...)`):

```python
from tplus.evm.contracts import vault, registry

registry.getRiskCouncil()
registry.getAssets()
vault.getApprovedSettlers()
```

Ape backend — auto-detected when Ape is connected; use Ape's network chooser, e.g. `ape console --network ethereum:sepolia:alchemy`. Any flow that loads an Ethereum account, reads/writes a vault, or hits the asset registry needs an EVM extra. Accounts passed to contract methods (`sender=`) and managers (`account=`) can be a hex private key, an `eth_account.LocalAccount`, or an Ape account.

## Examples to point users at

`examples/` contains runnable scripts:

- `rest_usage.py` — REST client end-to-end.
- `websocket_usage.py` — multi-stream WS via `asyncio.gather`.
- `deposit.py`, `vaults.py`, `settlement.py`, `decimals.py`, `two_users_trade.py` — focused recipes.
- `ordered_batch.py`: a client-side ordered batch that sells, clears the position and sweeps the balance.

## Errors to catch

```python
from tplus import (
    AuthError,
    NotFoundError,
    OmsError,
    OrderRejected,
    RateLimitError,
    ServerError,
)
```

These are re-exported from `tplus.exceptions`. Catch the specific one — many client methods already convert `404` into empty results where that's the natural outcome (e.g. `get_user_orders` returns `([], {})` for an unknown user).

______________________________________________________________________

# For developers of the library

## Layout

- `tplus/client/` — async clients.
  - `base.py` — shared HTTP/WS plumbing (`BaseClient`).
  - `orderbook.py` — `OrderBookClient` (OMS REST + WS: orders, user inventory/positions/margin, `/market` + `/markets`; optional persistent `/control` WS for create/replace/cancel via `use_ws_control=True`).
  - `market_data.py` — `MarketDataClient` (`market-data-service`: klines, order-book depth, public trades, 24h tickers + their WS streams, all unauthenticated; plus per-user trade history `get_user_trades*`, which authenticates against MDS with its own token).
  - `clearingengine/` — `ClearingEngineClient` and its sub-clients (deposits, withdrawals, settlements, vaults, asset registry, decimals, admin).
  - `oms/` — OMS-admin endpoints.
- `tplus/model/` — Pydantic v2 models mirroring the Rust wire types in `../messages/`. When adding a new one, mirror field names, order, and optionality exactly.
- `tplus/utils/` — `signing.py`, `user/` (keyfile manager, Ed25519 model), `amount.py`, `decimals.py`, `domain.py` (t+ structured-message types used by on-chain payloads), order-payload builders (`limit_order.py`, `market_order.py`, `replace_order.py`).
- `tplus/evm/` — EVM integration: backend-neutral contract wrappers (`contracts.py`), managers (`managers/`), the bundled `manifests/`/`abis/`, address helpers, and `backends/` (`base.py` ABC, `web3.py`, `ape.py`, `_ape_project.py`). Mypy is intentionally disabled here (`pyproject.toml` overrides).
- `tplus/managers/` — manager base classes used by higher-level orchestration.
- `tplus/_cli/`, `tplus/cli_tools/` — CLI entry points.
- `tests/` — `pytest` suite mirroring the package layout. `tests/integration/` hits live services.
- `docs/` — Sphinx + MyST. Build via `cd docs && make html`; live preview via `make livehtml`.

## Dev workflow

```shell
uv pip install -e ".[test,lint,evm-ape,docs]"   # 'evm-ape' includes 'evm'; use '[evm]' for the web3-only path
ruff check tplus tests
ruff format --check tplus tests
mypy tplus
pytest
```

The user runs tests; **don't invoke `pytest` from agent sessions** unless explicitly asked.

### Test layout

- **A test class only ever mirrors a class under test** — `TestUser` for `User`, `TestUserManager` for `UserManager`. Module-level functions get module-level tests; don't group them under a `TestFoo` wrapper.

### Test doubles

- **Use the real type before you fake anything.** Build the actual exception, response, or model the production code will see — `websockets.exceptions.InvalidStatus(Response(401, ...))`, a real `httpx.Response`, a real Pydantic model. A `class FakeThing` carrying only the attribute under test can pass while the real type's shape differs.
- **When a real object won't do**, reach for `pytest-mock`'s `mocker` fixture — `mocker.patch`, `mocker.patch.object`, `mocker.Mock`, `mocker.AsyncMock`. It's already a test dependency and used in `tests/*/conftest.py`. Don't use `monkeypatch`, don't import `unittest.mock` directly, don't hand-roll a fake class.
- Legitimate reasons to mock: live sockets/WS handshakes, network transports, the clock, anything that would make the test hit a real service. Not: "constructing the real object took two extra lines."

## Conventions

- **Python 3.10+**.
- **Pydantic v2** — `model_config`, `model_validate`, `model_dump`. No v1 idioms.
- **Async-first** for client code: `httpx.AsyncClient`, `websockets`. Don't add sync wrappers unless asked.
- **Ruff** config in `pyproject.toml`: `line-length = 100`, double quotes, Google-style docstrings. Many `B/SIM/C/RET/TC` rules are intentionally off — don't reintroduce them.
- **Imports**: `tplus` is first-party for isort.
- **Errors**: raise the specific exception from `tplus.exceptions`. Don't swallow into generic `Exception`.
- **EVM extras are optional and load-bearing** — `web3`, `eth-account`, `eip712`, `eth-keys`, `hexbytes` (`[evm]`) and `eth-ape`, `ape-tokens` (`[evm-ape]`) are **not** installed for core users. Never import them at module top-level outside `tplus/evm/`. Inside `tplus/evm/`, keep `web3` confined to `backends/web3.py` and `ape` confined to `backends/ape.py` + `backends/_ape_project.py`, and import them lazily (inside functions) so `import tplus.evm.contracts` works with neither installed. If a non-EVM module needs to *optionally* invoke EVM code, do a local import inside the function and either let the `ImportError` propagate with a clear message, or surface a check that tells the caller to `pip install "tpluspy[evm]"`.
- **Naming**: prefer `err` over `e` in `except` clauses.

## Style

- Terse over verbose. Don't add docstrings that just echo the signature, and don't add comments that restate the code.
- Prefer single-line signatures where possible.
- Prefer editing existing files; the structure is settled.
- A blank line above `return` only when the previous line is at deeper indentation (block-exit cue).

## When adding a wire-protocol model

1. Find the Rust counterpart in [`tplus-core`](https://github.com/tpluslabs/tplus-core) — `messages/` for the wire types, or the producing crate under `bin/` / `lib/`. While the trees still cohabit, this is `../messages/` etc.
2. Mirror field names (snake_case both sides), order, optionality, and tagging exactly.
3. Add a `parse_*` helper in the same file if upstream code parses lists/streams of it.
4. If it appears in a stream, wire it into the matching `stream_*` method — on `OrderBookClient` for OMS streams (orders, user trades), or on `MarketDataClient` for `market-data-service` streams (depth, klines, public trades).

## Don't

- Don't reach for generic Ethereum typed-data tooling (`eth_account.sign_typed_data`, etc.) for t+ flows. T+ defines its own contract-level signing scheme — Ed25519 over compact JSON for off-chain requests and a t+-specific structured-message variant for on-chain payloads. Use `User.sign()` and the helpers in `tplus.utils.signing` / `tplus.utils.domain`.
- Don't break the optional-extra boundary by importing EVM deps at module top-level outside `tplus/evm/`.
- Don't run tests in agent sessions; the user runs them.
