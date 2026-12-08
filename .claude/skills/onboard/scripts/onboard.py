#!/usr/bin/env python3
"""Resolve and inspect a Tplus account without moving funds.

Use an EVM wallet from TPLUS_PRIVATE_KEY or an existing local Ed25519 account
with --tplus-account. Wallet accounts are resolved through the SDK's current
and legacy signer lookup. A new wallet gets a deterministic master key for its
first deposit. Private keys are never printed or written to the result.
"""

import argparse
import asyncio
import json
import logging
import os
import re
import sys
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

import httpx

# --- Import THIS repo's tpluspy, not a stale `pip install tpluspy` -----------
# Running `python3 path/to/onboard.py` puts the SCRIPT's directory on sys.path[0]
# (not the cwd), so a globally-installed — possibly older — tpluspy would shadow
# the source that ships with this repo and whose client API this skill targets.
# (E.g. PyPI tpluspy 0.0.7 exposes `OrderBookClient(user=...)`; the repo source
# exposes `OrderBookClient(base_url=..., default_user=...)` — incompatible.)
# This file lives at <tpluspy>/.claude/skills/onboard/scripts/onboard.py, so
# parents[4] is the package root containing `tplus/`. Prepend it.
_REPO_TPLUSPY = Path(__file__).resolve().parents[4]
if (_REPO_TPLUSPY / "tplus" / "__init__.py").exists():
    sys.path.insert(0, str(_REPO_TPLUSPY))

from tplus._cli._context import _derive_market_data_base_url  # noqa: E402
from tplus.client import MarketDataClient, TplusApiClient  # noqa: E402
from tplus.client.orderbook import OrderBookClient  # noqa: E402
from tplus.exceptions import NotFoundError  # noqa: E402
from tplus.utils.user import EvmDelegatedUser, User, load_user  # noqa: E402
from tplus.utils.user.evm import recover_signer_key  # noqa: E402
from tplus.utils.user.model import coerce_account_public_key, sign_master_key_message  # noqa: E402

# Absolute paths so commands we print are copy-pasteable from any cwd.
_THIS = Path(__file__).resolve()
_CREATE_ACCOUNT = _THIS.parent / "create_account.py"

EVM_KEY_ENV = "TPLUS_PRIVATE_KEY"
BASE_URL_ENV = "TPLUS_API_BASE_URL"

# Public derived keys written back to .env (never private material).
PUBLIC_KEY_ENV = "TPLUS_PUBLIC_KEY"
SIGNER_PUBKEY_ENV = "TPLUS_FRONTEND_SECP256K1_PUBLIC_KEY"

# Marker the calling agent can scan for to find the machine-readable result.
RESULT_MARKER = "=== ONBOARD_RESULT_JSON ==="

# Some gateways reject the default httpx/urllib User-Agent.
BROWSERISH_HEADERS = {
    "Accept": "application/json",
    "Content-Type": "application/json",
    "User-Agent": "Mozilla/5.0",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Resolve and inspect a Tplus account.")
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument(
        "--key-env", default=EVM_KEY_ENV, help="Env var holding the EVM private key."
    )
    parser.add_argument(
        "--base-url-env", default=BASE_URL_ENV, help="Env var holding the Tplus API base URL."
    )
    parser.add_argument(
        "--write-env",
        dest="write_env",
        action="store_true",
        default=True,
        help="Write the public identity fields back to .env (default).",
    )
    parser.add_argument("--no-write-env", dest="write_env", action="store_false")
    identity = parser.add_mutually_exclusive_group()
    identity.add_argument("--tplus-account", metavar="ALIAS", help="Use a saved Ed25519 account.")
    identity.add_argument(
        "--account-public-key",
        metavar="USER_ID",
        help="Select an account controlled by the wallet.",
    )
    endpoints = parser.add_mutually_exclusive_group()
    endpoints.add_argument(
        "--market-data-base-url", help="MDS URL; overrides TPLUS_MARKET_DATA_BASE_URL."
    )
    endpoints.add_argument(
        "--gateway", action="store_true", help="The base URL fronts both OMS and MDS."
    )
    parser.add_argument("--trades-limit", type=int, default=20)
    parser.add_argument(
        "--register-cli-account",
        nargs="?",
        const="onboard",
        default=None,
        metavar="ALIAS",
        help=(
            "Import the derived Tplus key into the local `tplus` CLI keystore under ALIAS "
            "(default 'onboard') so `tplus balance --tplus-account ALIAS` authenticates as this "
            "account. The private key is never printed. Set TPLUS_PASSWORD to import without "
            "an interactive keystore-password prompt."
        ),
    )
    args = parser.parse_args()
    if args.tplus_account and args.register_cli_account:
        parser.error("--tplus-account already selects a CLI keyfile; omit --register-cli-account")
    return args


# --------------------------------------------------------------------------- #
# env handling
# --------------------------------------------------------------------------- #
def load_env_file(path: Path) -> dict[str, str]:
    """Load values from a .env file. Uses python-dotenv if available, else a
    minimal parser. os.environ takes precedence at the call site (see resolve)."""
    try:
        from dotenv import dotenv_values

        return {k: v for k, v in dotenv_values(path).items() if v is not None}
    except ModuleNotFoundError:
        values: dict[str, str] = {}
        if path.exists():
            for raw in path.read_text().splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                line = line.removeprefix("export ").strip()
                key, _, val = line.partition("=")
                values[key.strip()] = val.strip().strip('"').strip("'")
        return values


def update_env_file(path: Path, updates: dict[str, str]) -> list[str]:
    """Idempotently set KEY=VALUE lines in .env. Returns the keys written."""
    existing = path.read_text().splitlines() if path.exists() else []
    replaced: set[str] = set()
    key_re = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=")
    for idx, line in enumerate(existing):
        match = key_re.match(line)
        if match and match.group(1) in updates:
            existing[idx] = f"{match.group(1)}={updates[match.group(1)]}"
            replaced.add(match.group(1))

    missing = [k for k in updates if k not in replaced]
    if missing:
        if existing and existing[-1].strip():
            existing.append("")
        existing.append("# Tplus onboarding — public identity fields (no secrets)")
        existing.extend(f"{k}={updates[k]}" for k in missing)

    path.write_text("\n".join(existing) + "\n")
    return list(updates.keys())


# --------------------------------------------------------------------------- #
# derivation
# --------------------------------------------------------------------------- #
def normalize_hexkey(value: str) -> str:
    value = value.strip()
    return value if value.startswith("0x") else "0x" + value


def derive_identity(evm_private_key: str) -> dict[str, Any]:
    from eth_account import Account

    wallet = Account.from_key(normalize_hexkey(evm_private_key))
    signature = sign_master_key_message(wallet)
    user = User.from_evm_account(wallet, signature=signature)
    signer_key = recover_signer_key(signature)
    return {
        "evm_account": wallet,
        "evm_address": wallet.address,
        "tplus_user": user,
        "tplus_public_key": user.public_key,
        "frontend_secp256k1_public_key": "0x" + signer_key.hex(),
    }


# --------------------------------------------------------------------------- #
# account inspection
# --------------------------------------------------------------------------- #
def to_jsonable(obj: Any) -> Any:
    dump = getattr(obj, "model_dump", None)
    if callable(dump):
        try:
            return dump(mode="json")
        except TypeError:
            return dump()
    if isinstance(obj, list):
        return [to_jsonable(o) for o in obj]
    if isinstance(obj, dict):
        return {k: to_jsonable(v) for k, v in obj.items()}
    return obj


async def inspect_account(
    base_url: str,
    user: User,
    trades_limit: int,
    *,
    market_data_url: str,
    gateway: bool = False,
) -> dict[str, Any]:
    """Read account state from OMS and trade history from MDS."""
    out: dict[str, Any] = {}

    async def safe(name: str, coro: Any) -> None:
        try:
            out[name] = to_jsonable(await coro)
        except Exception as err:  # noqa: BLE001 - report each unavailable section
            out[name] = {"error": f"{type(err).__name__}: {err}"}

    options = dict(default_user=user, log_level=logging.WARNING, headers=BROWSERISH_HEADERS)
    async with AsyncExitStack() as stack:
        if gateway:
            api = await stack.enter_async_context(TplusApiClient(base_url, **options))
            oms, mds = api.oms, api.mds
        else:
            oms = await stack.enter_async_context(OrderBookClient(base_url, **options))
            mds = await stack.enter_async_context(MarketDataClient(market_data_url, **options))
        await safe("multisig_config", oms.get_multisig_config())
        await safe("inventory", oms.get_user_inventory())
        await safe("solvency", oms.get_user_solvency())
        await safe("margin", oms.get_user_margin_info(include_positions=True))
        try:
            positions = await oms.get_user_positions_page(limit=1000)
            out["positions"] = to_jsonable(positions.positions)
            while positions.next_page is not None:
                positions = await oms.get_user_positions_page(page=positions.next_page, limit=1000)
                out["positions"].extend(to_jsonable(positions.positions))
        except Exception as err:  # noqa: BLE001
            out["positions"] = {"error": f"{type(err).__name__}: {err}"}
        try:
            page = 0
            out["open_orders"] = []
            while page is not None:
                orders, raw = await oms.get_user_orders(page=page, limit=1000, open_only=True)
                out["open_orders"].extend(to_jsonable(orders))
                page = raw.get("next_page")
        except Exception as err:  # noqa: BLE001
            out["open_orders"] = {"error": f"{type(err).__name__}: {err}"}
        await safe("recent_trades", mds.get_user_trades(limit=trades_limit))
        try:
            markets = await oms.get_markets(limit=1000)
            out["markets"] = [to_jsonable(market) for market in markets.markets]
            while markets.next_page is not None:
                markets = await oms.get_markets(page=markets.next_page, limit=1000)
                out["markets"].extend(to_jsonable(market) for market in markets.markets)
        except Exception as err:  # noqa: BLE001
            out["markets"] = {"error": f"{type(err).__name__}: {err}"}

    return out


def _count(value: Any) -> str:
    if isinstance(value, list):
        return str(len(value))
    if isinstance(value, dict) and "error" in value:
        return f"error ({value['error']})"
    return "n/a"


def print_account_summary(account: dict[str, Any]) -> None:
    cfg = account.get("multisig_config")
    if isinstance(cfg, dict) and "error" not in cfg:
        signers = cfg.get("signers")
        n_signers = len(signers) if isinstance(signers, list) else "?"
        print(
            f"  multisig      : {n_signers} signer(s), master_weight={cfg.get('master_weight')}, "
            f"thresholds={cfg.get('thresholds', 'n/a')}"
        )
    print(f"  positions     : {_count(account.get('positions'))}")
    print(f"  open_orders   : {_count(account.get('open_orders'))}")
    trades = account.get("recent_trades")
    print(
        f"  recent_trades : {_count(trades.get('trades', trades) if isinstance(trades, dict) else trades)}"
    )
    markets = account.get("markets")
    print(f"  markets       : {_count(markets)}")
    if isinstance(markets, list):
        for market in markets:
            if not isinstance(market, dict):
                continue
            asset_id = market.get("asset_id")
            symbol = (market.get("asset") or {}).get("symbol") or "symbol unavailable"
            price_decimals = market.get("book_price_decimals")
            quantity_decimals = market.get("book_quantity_decimals")
            print(
                f"    - {asset_id}: {symbol}, price_decimals={price_decimals}, "
                f"quantity_decimals={quantity_decimals}"
            )
    inv = account.get("inventory")
    if isinstance(inv, dict) and "error" not in inv:
        print(f"  inventory keys: {', '.join(inv.keys()) or '(empty)'}")
    print("  (full detail in the JSON block below)")


# --------------------------------------------------------------------------- #
# entry
# --------------------------------------------------------------------------- #
def emit(result: dict[str, Any]) -> None:
    print("\n" + RESULT_MARKER)
    print(json.dumps(result, indent=2, default=str))


def register_cli_account(user: User, alias: str) -> str:
    """Import only a master key belonging to the resolved account."""
    from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

    from tplus.utils.user.manager import UserManager

    if isinstance(user, EvmDelegatedUser):
        raise ValueError(
            "This wallet is an additional signer, not the account's Ed25519 master key. "
            "Use resolve_evm_user in the SDK; the CLI keystore cannot represent this signer."
        )
    if not os.environ.get("TPLUS_PASSWORD") and not sys.stdin.isatty():
        raise ValueError("Run CLI key import in your own terminal for the hidden password prompt.")
    mgr = UserManager()
    if alias in set(mgr.usernames):
        if mgr.load(alias).public_key != user.public_key:
            raise ValueError(
                f"CLI alias '{alias}' belongs to a different user; choose another alias."
            )
        return alias
    seed = user.sk.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    mgr.add(alias, seed)
    return alias


def _verify_client_api() -> None:
    """Fail loudly if an incompatible tpluspy (e.g. stale PyPI build) was imported."""
    import inspect

    import tplus
    from tplus.client.base import BaseClient

    if "default_user" not in inspect.signature(BaseClient.__init__).parameters:
        raise SystemExit(
            f"Incompatible tpluspy imported from {getattr(tplus, '__file__', None)!r}.\n"
            f"This skill targets the tpluspy in this repo: {_REPO_TPLUSPY}\n"
            f"Install it with `pip install -e '{_REPO_TPLUSPY}'` (or run with that "
            f"environment active) and re-run."
        )


async def main() -> None:
    args = parse_args()
    _verify_client_api()
    file_values = load_env_file(args.env_file)

    def resolve(name: str) -> str:
        return (os.environ.get(name) or file_values.get(name) or "").strip()

    base_url = resolve(args.base_url_env)
    result: dict[str, Any] = {"status": None, "env_file": str(args.env_file), "base_url": base_url}
    if not base_url:
        result["status"] = "missing_base_url"
        print(f"Set {args.base_url_env} to the OMS or API gateway URL in {args.env_file}.")
        emit(result)
        sys.exit(4)

    ident = None
    try:
        if args.tplus_account:
            user = load_user(args.tplus_account)
            result["account_mode"] = "local_master"
            result["cli_account"] = args.tplus_account
        else:
            evm_key = resolve(args.key_env)
            if not evm_key:
                result["status"] = "missing_key"
                print(
                    f"Add {args.key_env} to {args.env_file} yourself, or use --tplus-account ALIAS."
                )
                print("Do not paste private keys into chat.")
                emit(result)
                sys.exit(3)
            ident = derive_identity(evm_key)
            user = ident["tplus_user"]
            result["evm_address"] = ident["evm_address"]
            result["derived_tplus_public_key"] = user.public_key

        async with OrderBookClient(
            base_url, headers=BROWSERISH_HEADERS, log_level=logging.WARNING
        ) as oms:
            if ident is not None:
                user = await oms.resolve_evm_user(
                    ident["evm_account"], account_public_key=args.account_public_key
                )
                if args.account_public_key and user.public_key != coerce_account_public_key(
                    args.account_public_key
                ):
                    raise ValueError("The requested account was not found for this wallet.")
                delegated = isinstance(user, EvmDelegatedUser)
                result["account_mode"] = "evm_delegated" if delegated else "derived_master"
                result["frontend_secp256k1_public_key"] = (
                    "0x" + user.signer_key.hex()
                    if delegated
                    else ident["frontend_secp256k1_public_key"]
                )
            result["tplus_public_key"] = user.public_key
            try:
                await oms._request("GET", f"/nonce/{user.public_key}", requires_auth=False)
                result["status"] = "existing_account"
            except NotFoundError as err:
                if err.code != "USER_NOT_FOUND" or isinstance(user, EvmDelegatedUser):
                    raise
                result["status"] = "no_account"
    except ImportError as err:
        raise SystemExit(
            "Wallet onboarding needs eth-account and eth-keys: pip install eth-account eth-keys"
        ) from err
    except (httpx.HTTPError, TimeoutError, OSError, ValueError) as err:
        result["status"] = "lookup_failed"
        result["error"] = f"{type(err).__name__}: {err}"
        print(f"Account lookup did not complete: {result['error']}")
        print(
            "Check the endpoint; if the wallet controls several accounts, use --account-public-key USER_ID."
        )
        emit(result)
        sys.exit(5)

    print(f"Tplus User ID (public): {user.public_key} ({result['account_mode']})")
    if args.register_cli_account:
        try:
            result["cli_account"] = register_cli_account(user, args.register_cli_account)
            print(f"CLI alias '{result['cli_account']}' matches this User ID.")
        except Exception as err:  # noqa: BLE001 - optional local import does not block inspection
            result["cli_account_error"] = f"{type(err).__name__}: {err}"
            print(f"CLI key import incomplete: {result['cli_account_error']}")

    market_data_url = (
        base_url
        if args.gateway
        else args.market_data_base_url
        or resolve("TPLUS_MARKET_DATA_BASE_URL")
        or _derive_market_data_base_url(base_url)
    )
    result["market_data_base_url"] = market_data_url
    if result["status"] == "existing_account":
        account = await inspect_account(
            base_url, user, args.trades_limit, market_data_url=market_data_url, gateway=args.gateway
        )
        result["account"] = account
        print_account_summary(account)
        print(
            "Continue with SKILL.md: Funding account transfer, readiness checks, then the approved quote drill."
        )
    else:
        result["account"] = None
        print(
            "The selected User ID is not yet known to this deployment. A first deposit creates its state."
        )
        if args.write_env:
            updates = {PUBLIC_KEY_ENV: user.public_key}
            if ident is not None:
                updates[SIGNER_PUBKEY_ENV] = result["frontend_secp256k1_public_key"]
            update_env_file(args.env_file, updates)
            print("Wrote public identity fields to the env file; no private key was written.")
        if args.tplus_account:
            print(
                "Deposit to this exact User ID using the deposit guide; do not derive a replacement identity."
            )
        else:
            print(f"Preview account creation: python {_CREATE_ACCOUNT} --env-file {args.env_file}")
            print("Confirm chain, token, deposit contract and amount before adding --execute.")

    if result.get("cli_account"):
        alias = result["cli_account"]
        print(f"CLI: export TPLUS_API_BASE_URL={base_url}")
        print(f"     export TPLUS_ACCOUNT={alias}")
        print(f"Verify: tplus accounts show {alias}")
        print("Read: tplus balance | tplus orders list")
        if args.gateway:
            print(
                "Use TplusApiClient.mds for trade history through the gateway, or configure a direct CLI MDS URL."
            )
        else:
            print(f"     export TPLUS_MARKET_DATA_BASE_URL={market_data_url}")
            print("History: tplus trades list")
    emit(result)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:  # noqa: BLE001
        print(f"error={type(exc).__name__}: {exc}", file=sys.stderr)
        raise
