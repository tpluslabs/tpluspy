---
name: onboard
description: Onboard a user to Tplus from an EVM wallet key or a saved Ed25519 CLI keyfile. Resolves existing Terminal wallet accounts, derived accounts, or local Ed25519 accounts; inspects OMS and MDS state; previews and optionally submits a first onchain deposit; optionally configures the tplus CLI; and guides human-approved continuation through signer separation, Funding account transfer, readiness checks, trade simulation, and a passive quote/cancel drill. Common triggers include "onboard me", "set up tplus", "do I have a tplus account", and "get me started with tpluspy".
---

# Tplus onboarding

Guide a user from their project workspace to a verified Tplus account and, when requested, through trading readiness (Funding account transfer, optional `low`-capped bot signer, read-only checks, trade simulation, and a user-approved passive quote/cancel drill).

- **Scope boundary:** This skill does **not** grant designated market maker (DMM, `is_mm`) status, dedicated OMS/MDS infrastructure, IP allowlisting, settler/sync-book approval, or cross-venue margin (XVM). Those are separate Tplus operational provisions.
- **Authorization:** Respect authorization already given in this session. Before an action outside that scope, show its exact parameters and obtain authorization. Never broadcast an onchain transaction, execute a Funding account transfer, add/change an account multisig signer, or submit/cancel a live order without authorization covering its parameters (chain, contract/token, asset ID, side, price, quantity, thresholds). A quote-and-cancel drill can be authorized together.

## Secret-handling rules (every run)

- **Never** read, print, echo, log, or commit `TPLUS_PRIVATE_KEY`, any Ed25519 private key, or `TPLUS_PASSWORD`.
- **Never** run `source .env` or `cat .env`. The scripts read `.env` directly; confirm key presence only (e.g., `grep -q '^TPLUS_PRIVATE_KEY=' .env`), never print values.
- Public keys (Tplus user ID, compressed secp256k1 signer key) and EVM addresses are safe to display.
- Ask the user to run interactive key-import or keystore-unlock prompts in their own terminal rather than pasting passwords into chat.

## Prerequisites & skill location

- Work from the user's project workspace (for example `~/tap-to-boost`), keeping `.env` and generated trading scripts there. Do not change into the library checkout to onboard. The helpers resolve their SDK source from their own location and read `.env` from the working directory.
- Resolve `SKILL_DIR` from the loaded `SKILL.md`. The documented workspace links both `.claude/skills/onboard` and `.agents/skills/onboard` to the skill in its `tpluspy` subdirectory. Running from the package root also works.
- Use Python 3.10+ with the workspace's virtual environment active. If dependencies are missing, resolve `TPLUSPY_DIR` from the skill's real location (`<TPLUSPY_DIR>/.claude/skills/onboard`):
  - Lookup/inspection (local `--tplus-account`): `python -m pip install -e "$TPLUSPY_DIR"`
  - Lookup/inspection (EVM wallet): install the client as above, plus `python -m pip install eth-account eth-keys`.
  - Lookup + onchain account creation (`create_account.py`): `python -m pip install -e "${TPLUSPY_DIR}[evm]"` (installs `eth-account`, `eth-keys`, and `web3`; use `[evm-ape]` only for Ape-based CLI commands such as `tplus deposit`).

## Step 1 — Choose identity & verify `.env`

Confirm `TPLUS_API_BASE_URL` (the OMS URL, e.g. `https://oms.tplus.cx`, or a single-origin API gateway URL) and which identity the user wants:

1. **EVM wallet key (default):** User adds `TPLUS_PRIVATE_KEY=0x<32-byte-hex>` and `TPLUS_API_BASE_URL=...` to `.env` themselves. The script uses `OrderBookClient.resolve_evm_user(...)`, which finds existing Terminal wallet accounts (`evm_delegated`, via the wallet's own compressed secp256k1 key), legacy signer accounts, or derived accounts (`derived_master`).
2. **Existing saved Ed25519 keyfile (recommended for institutional / standalone setups):** Pass `--tplus-account ALIAS` (from `tplus accounts generate` or `tplus accounts add`). Only `TPLUS_API_BASE_URL` is needed to inspect; no EVM key is required.

Endpoint overrides when needed:
- Separate custom MDS host: pass `--market-data-base-url URL` or set `TPLUS_MARKET_DATA_BASE_URL` (default derives MDS from `TPLUS_API_BASE_URL` by swapping `oms.`/`oms-` to `mds.`/`mds-`).
- Single-origin API gateway fronting both OMS and MDS: pass `--gateway` (uses `TplusApiClient` with independent OMS and MDS bearer tokens).

## Step 2 — Resolve & inspect the account

```bash
# Use the SKILL_DIR resolved above; the documented workspace supports:
SKILL_DIR=.agents/skills/onboard
python "$SKILL_DIR/scripts/onboard.py"
# Common options:
#   --env-file <path>                 # if .env is not in cwd
#   --tplus-account <ALIAS>           # inspect a saved Ed25519 keyfile instead of TPLUS_PRIVATE_KEY
#   --account-public-key <USER_ID>    # pick one account when the wallet controls several
#   --market-data-base-url <URL>      # explicit MDS URL (mutually exclusive with --gateway)
#   --gateway                         # base URL fronts both OMS and MDS
#   --trades-limit 20                 # MDS recent trades page size
#   --no-write-env                    # do not write public derived keys to .env on no_account
```

Parse the JSON block after `=== ONBOARD_RESULT_JSON ===` and branch strictly on `status`:

| `status` | Exit | Meaning | Action |
| --- | --- | --- | --- |
| `missing_base_url` | `4` | `TPLUS_API_BASE_URL` unset | Ask the user for their OMS or gateway URL and have them add it to `.env`. |
| `missing_key` | `3` | `TPLUS_PRIVATE_KEY` unset and no `--tplus-account` | Have the user add `TPLUS_PRIVATE_KEY` to `.env` themselves, or re-run with `--tplus-account ALIAS`. |
| `lookup_failed` | `5` | Endpoint error, auth/server error, or multi-account / invalid `--account-public-key` | Report `error` plainly. If `error` lists several candidate account IDs, ask the user which one to use and re-run with `--account-public-key <USER_ID>`. **Never treat `lookup_failed` as `no_account` and never create an account.** |
| `existing_account` | `0` | Resolved user ID exists on OMS | Go to **Step 3a**. |
| `no_account` | `0` | OMS returned `USER_NOT_FOUND` for the selected user ID | Go to **Step 3b**. |

Key JSON fields:
- `tplus_public_key`: resolved 64-hex Tplus user ID (`derived_tplus_public_key` is reported separately when resolving an EVM wallet).
- `account_mode`: `local_master` (saved keyfile), `derived_master` (EVM-derived Ed25519 master key), or `evm_delegated` (wallet is a registered additional signer on an existing Terminal account).

## Step 3a — Summarize an existing account

`result["account"]` contains `multisig_config`, `inventory`, `solvency`, `margin`, `positions` (paginated), `open_orders` (paginated, open only), `recent_trades` (`{"trades": [...], "has_next_page": ..., "next_page": ...}` from MDS), and `markets` (paginated; each market's `asset` holds the symbol, name, asset class and representations the OMS reports). Any unavailable section is an `{"error": "..."}` object — report errors honestly.

1. Summarize in plain language:
   - User ID (`tplus_public_key`), `account_mode`, and `is_mm` status (`inventory.get("is_mm")`).
   - Funding account (`0`) token balances (`spot_token_balances`) vs. trading account (`1`+) native balances (`spot_canonical_balances`).
   - Margin health (`account_equity`, trading capacity in wire field `available_margin`, `maintenance_margin_surplus`, `above_im_requirement`, `margin_calls`).
   - Open positions, open orders, recent trades, and account multisig (`master_weight`, `thresholds`, `signers`).
   - Compact **Markets** table listing `asset_id`, symbol (or `asset <id>` if unavailable — never infer symbols from prices), `book_price_decimals`, `book_quantity_decimals`, `max_leverage`, `tick_size`, and `min_order_size`.
2. **Stop here if the user only asked to check or inspect their account.**
3. Otherwise, offer optional `tplus` CLI setup (if `account_mode` is `derived_master` or `local_master`) and continue to **Steps 4–6** using `reference/tpluspy-primer.md`.

## Step 3b — Create a new account (`no_account`)

A Tplus account has no offchain registration route; its first onchain deposit creates state in the **Funding account (`0`)** and initializes default cross-margin trading account `1` empty.

- If `--tplus-account ALIAS` was used: either fund that exact `tplus_public_key` directly (deposit guide) or pass `--tplus-account ALIAS` to `create_account.py` below. **Note:** `create_account.py --tplus-account ALIAS` unlocks that encrypted keyfile when executing to sign the initial account multisig config and registers the depositor EVM wallet's compressed secp256k1 key as a weight-1 uncapped signer (`1/1/1/1` default). If the user wants a single-key Ed25519 account with no EVM signer, use a plain `DepositVault.deposit(user, token, amount)` call instead.
- If using an EVM wallet (`TPLUS_PRIVATE_KEY`), `create_account.py` uses the SDK-derived Ed25519 master key and registers the wallet's own compressed secp256k1 key as a signer (compatible with Terminal login and `resolve_evm_user`).

Prerequisites for `create_account.py`:
- `web3`, `eth-account`, `eth-keys` installed (`python -m pip install -e ".[evm]"`).
- The depositor EVM address must be an **approved depositor** on the target chain's deposit contract (`canDeposit == true`; if false, ask the Tplus deployment operator to approve the address).
- The depositor EVM address must hold both the deposit token **and** the chain's gas token (e.g., ETH on Arbitrum).

**Defaults warning:** `create_account.py` defaults to `--chain-id 42161` (Arbitrum One), `https://arb1.arbitrum.io/rpc`, `--amount 10` (alias `--amount-usdc`), multisig `1/1/1/1`, and the first asset-`0` (USD) token registered on that chain. It does **not** infer chain or testnet from `TPLUS_API_BASE_URL`. Pass `--chain-id`, `--rpc-url` (or set `TPLUS_ONCHAIN_ARBITRUM_RPC_URL` / `ARBITRUM_RPC_URL` / `RPC_URL`), and `--token 0x...` explicitly for other chains or non-mainnet environments.

1. **Preview (dry-run — moves no funds):**
   ```bash
   python "$SKILL_DIR/scripts/create_account.py" --env-file .env
   # Add --chain-id, --rpc-url, --token, --amount, --tplus-account, or --master-weight / --*-threshold as needed
   ```
   Verify every printed line with the user: `chain_id`, `rpc_url`, `vault`, `token` (symbol + address), `amount_atomic`, `deposit_count=0`, `can_deposit=True`, `balance_atomic`, `gas_balance_wei > 0`, and multisig thresholds.
2. **Execute only after user authorization, preserving every option from the preview** (`--env-file`, identity, chain, RPC, token, amount and thresholds):
   ```bash
   python "$SKILL_DIR/scripts/create_account.py" --env-file .env --execute
   ```
3. **Confirm ingestion:** Wait for the target chain's confirmation policy, then re-run the original `onboard.py` command with the same identity and endpoint options to confirm `status == "existing_account"` and continue to **Step 3a**.

## Optional — Set up the `tplus` CLI

The `tplus` CLI reads local encrypted Ed25519 keyfiles under `~/.tplus/users/`. It supports `derived_master` and `local_master` accounts only — it **cannot** represent an `evm_delegated` Terminal account (use `tpluspy` with `resolve_evm_user` or a `DelegatedUser` instead).

A `local_master` already has a CLI alias: use that alias without importing again. For a `derived_master`, have the user run the import interactively in their own terminal (never paste passwords into chat):

```bash
python "$SKILL_DIR/scripts/onboard.py" --register-cli-account          # default alias: onboard
# or choose an unused alias if 'onboard' already belongs to another user ID:
python "$SKILL_DIR/scripts/onboard.py" --register-cli-account my-acct
```

The CLI does **not** load `.env`. Export only non-secret settings (never `source .env`), then verify the imported user ID:

```bash
export TPLUS_API_BASE_URL=https://oms.tplus.cx
export TPLUS_ACCOUNT=onboard
tplus accounts show onboard    # must match tplus_public_key
```

CLI rules:
- Put `--tplus-account <ALIAS>` **after** the leaf command (e.g., `tplus balance --tplus-account onboard`), or export `TPLUS_ACCOUNT`.
- No account needed: `tplus env`, `tplus params list` (add `--oms` if `tpluspy[evm-ape]` is installed), `tplus assets list` (add `--oms` if Ape is installed), `tplus markets depth <id>`, `tplus markets klines <id>`, `tplus stream depth <id>`.
- Needs a local account alias: `tplus markets list`, `tplus markets symbol-map`, `tplus balance`, `tplus orders list`, `tplus orders transfer`, `tplus trades list`, `tplus stream orders`, `tplus stream user-trades`, `tplus batch validate` / `tplus batch run`.

## Step 4 — Operator provisions & signer separation (before automated trading)

1. **Operator provisions (if needed):** Remind the user that DMM status (`is_mm`), dedicated OMS/MDS, IP allowlisting, settler/sync-book approval, and XVM are coordinated with Tplus separately.
   - **Dedicated OMS timing:** User ownership binds permanently to the first OMS that processes an order request or opens `/control` or `/stream` for a user ID with a token that is not read-only (other OMS instances return `421 MANAGED_BY_ANOTHER_OMS`). Request dedicated OMS before any write or `/control`/`/stream` connect on a shared OMS, or use a separate test key first.
2. **Optional `low`-capped bot signer (explicit user approval required):** Keep the master or EVM wallet key off automated trading hosts by registering a `low`-capped Ed25519 signer (orders, transfers and position clears; no withdrawals or replacement of the account multisig) and acting through `DelegatedUser(account_id, bot_signer)`. Choose an authorized signer weight that meets the account's Low threshold, then read back the signer and verify a request using that identity. A Low-capped signer may add another signer capped at Low. See `reference/tpluspy-primer.md`.

## Step 5 — Funding account transfer (`0 -> 1`, requires explicit human approval)

Deposited funds in Funding account (`0`) earn no margin value and cannot trade until moved into default cross-margin trading account `1`:

1. Read `inventory["accounts"]["0"]["spot_token_balances"]` (and `GET /registry/assets` if needed) to identify the exact qualified token ID (`<32-byte-hex>@<9-byte-hex>`).
2. Confirm token ID, destination (`1`), and whole-unit `Decimal` amount with the user.
3. Submit via `OrderBookClient.request_transfer(source_index=0, target_index=1, transfer_asset=AssetIdentifier(token), transfer_amount=Decimal("..."))` — **omit `target_account_type`** because trading account `1` already exists after first deposit — or via CLI `tplus orders transfer --source 0 --target 1 --asset "$TOKEN" --amount ...` for local/derived accounts.
4. Re-read `get_user_inventory()` and confirm the native balance appears under `accounts["1"]["spot_canonical_balances"]`.

## Step 6 — Readiness validation, trade simulation & optional quote drill

Use `reference/tpluspy-primer.md` for verified SDK snippets.

### 6a. Read-only validation & non-mutating simulation (safe to run first)
1. **Clock sync:** `GET /time` -> verify `abs(local_time_ns - server_time_ns) < 1 s` (orders > 5 s ahead or > 5 min behind reject with `REQUEST_TOO_OLD`).
2. **Market readiness:** `oms.get_market(asset)` (`book_price_decimals`, `book_quantity_decimals`) and `GET /market/{asset}/ready` (`ready == True`).
3. **MDS depth freshness:** `mds.get_orderbook_snapshot(asset)` -> verify `not depth.stale` and note best bid/ask.
4. **Margin health:** `oms.get_user_margin_info(sub_account=1, include_positions=True)` -> verify `above_im_requirement == True` and `margin_calls == []`.
5. **Trade simulation (SDK/API only; no CLI command):** `oms.init_trade_simulation(sub_account=1, asset_id=asset, is_buy=True, size="...", limit_price="...", trade_type="margin")` with `size` a multiple of the market's `min_order_size` and `size * limit_price >= min_order_value` -> verify `trade_accepted == True`; on `False`, report `rejection_reason`.

### 6b. Optional live passive quote & cancel drill (explicit human approval required)
Only after Step 6a passes and the user approves the exact market, off-market passive price, and quantity:
- Use `OrderBookClient(oms_url, default_user=user, use_ws_control=True)` (or `TplusApiClient(base_url, default_user=user, use_ws_control=True)` behind a gateway).
- Rules: generate a fresh `<= 24`-byte order ID with `generate_order_id()` (never reuse within 420 s); pass `target=TradeTarget.margin_account_margin_trade()` explicitly (default `TradeTarget` is spot); use `GTC(post_only=True)` well below best bid with `price * quantity >= 5` quote units (`Decimal` whole units).
- Confirm `status == "Received"` and `tplus_order_id` (on timeout, reconcile via `oms.get_order(order_id)` before retrying).
- Cancel via `oms.cancel_order(order_id, asset)`, poll `oms.get_order(order_id)` until terminal (`Cancelled` / `Closed` / `Completed` or `removal_reason is not None`), and confirm absence across all open-order pages (`oms.get_user_orders_for_book(asset, open_only=True)`).

### 6c. Remaining pre-production checks (outside this interactive drill)
Remind the user that enabling automated quoting also requires:
- A small controlled fill against an independent counterparty (self-trade prevention blocks self-matches), verifying `Confirmed` -> `Finalized` (and `Rollbacked` handling) on `/trades/user/events/{user_id}` and reconciling positions, balances, and fees.
- Full depth snapshot (`limit=-1`) + diff resync handling (`stale`, `reset`, sequence gaps), session token reuse (< 25 live tokens per user per service), rate-limit / `1013` recovery, and kill-switch safe stop (`DELETE /orders/cancel-all?max_ts=...` + paginated open-order and position reconciliation).

## Completion report

Report the selected User ID and deployment, each completed milestone and its read-back evidence, and any blocker or unrun gate. A confirmed deposit is not proof of a Funding account transfer, a successful simulation is not a live quote, and `Received` is not fill finality. For full onboarding, continue through the agreed quote/cancel drill rather than stopping after the account report. If the user requested only inspection, summarize that scope and stop.
