# AGENTS.md — tpluspy

Guidance for AI agents (Codex and others) working in this package. The fuller,
Claude-oriented guide is [`claude.md`](claude.md); the canonical user docs live in
[`docs/userguides/`](docs/userguides/). Prefer those over reconstructing behaviour
from memory, and cite them.

`tpluspy` is the Python client for the T+ ecosystem: async REST + WebSocket
clients for the OMS/orderbook and clearing engine, Pydantic v2 wire models,
Ed25519 user-key signing, and an optional Ape-based EVM layer.

## First time here? Onboard the user — start here

Use the onboarding skill for account setup and the path to a validated quote:
[`.claude/skills/onboard/SKILL.md`](.claude/skills/onboard/SKILL.md).
Claude Code exposes `/onboard`; Codex CLI discovers the same skill through
[`.agents/skills/onboard`](.agents/skills/onboard): choose `onboard` from `/skills`
or enter `$onboard onboard me to Tplus`. Launch from the user's workspace with
the skill linked there, or from this package root. Keep `.env` and generated
trading scripts in the user's workspace.

The skill is the workflow authority; follow its steps and completion criteria.
The helper resolves current and legacy EVM wallet accounts with the SDK, or
loads a saved Ed25519 identity with `--tplus-account ALIAS`. It reads
`TPLUS_API_BASE_URL` from `.env`; wallet mode also needs `TPLUS_PRIVATE_KEY`.
Never replace an existing account with a newly derived identity. Use
`--account-public-key USER_ID` when a wallet controls several accounts.

`onboard.py` prints its result after `=== ONBOARD_RESULT_JSON ===`.
`lookup_failed` is not evidence of absence; resolve the error before any deposit.
`existing_account` confirms existence; report any failed account reads honestly.
`no_account` permits preparing a first deposit to the selected User ID, with a
preview and the user's authorization before execution. Full onboarding continues
through Funding account transfer, signer setup, readiness and trade simulation,
and the agreed quote/cancel validation; account lookup alone is not completion.

Wallet mode needs `eth-account` and `eth-keys`; account creation also needs
`web3`. Install `pip install -e ".[evm]"` from this package for those dependencies.
The [primer](.claude/skills/onboard/reference/tpluspy-primer.md) covers client
selection, identity reuse and the trading steps.

## Secret handling

- Never read, print, echo, or commit `TPLUS_PRIVATE_KEY` or any derived private
  key. The scripts consume `.env` themselves; confirm presence only, never values.
- Public keys (T+ account id, secp signer) and addresses are safe to show.
- Secrets live in `.env` (gitignored); non-credential config may have defaults.

## Hard rules for this package

- **The `[evm]` extra is load-bearing.** Core install ships only the httpx
  clients, Pydantic models, and Ed25519 signing. `ape`/`eth-ape`/`hexbytes` are
  not installed. Never import `ape`/`hexbytes` at module top-level outside
  `tplus/evm/`. Anything touching vaults/registry/deposits needs
  `pip install "tpluspy[evm]"`.
- **Use the SDK signing paths.** Master-key requests use Ed25519 over compact
  JSON; wallet-backed additional signers use `EvmDelegatedUser.signing_parts()`.
  Resolve wallet accounts through `resolve_evm_user`; do not implement request
  signatures with generic Ethereum tooling such as `sign_typed_data`.
- **Async-first, Pydantic v2, Python 3.10+.** Raise the specific exception from
  `tplus.exceptions`; don't swallow into bare `Exception`.
- **Don't run the test suite in agent sessions** unless asked; the user runs tests.

## The `tplus` CLI — surface it to the user

tpluspy ships a `tplus` CLI; for many goals it's faster than a script. The `tplus`
command exists after `pip install -e .` (otherwise `python -m tplus._cli ...`); it
honors `TPLUS_API_BASE_URL` as the single URL (orderbook = that host; market-data
derived `oms`->`mds`) and auths from its own keystore. It does not load `.env`.
The import below is for an onboarded Ed25519 master key; a delegated wallet
account stays on the SDK path. Run the import in the user's terminal and verify
the public User ID before using the alias:

```bash
export TPLUS_API_BASE_URL=https://oms.tplus.cx   # the only URL the CLI needs (per-service vars override)
python .agents/skills/onboard/scripts/onboard.py --register-cli-account   # import key (encrypted; never printed)
tplus accounts show onboard
export TPLUS_ACCOUNT=onboard
```

- No account needed: `tplus params list`, `tplus markets depth <asset>`, `tplus markets klines <asset>`, `tplus --help`.
- As the account: `tplus markets list`, `tplus balance`, `tplus orders list`, `tplus trades list`, `tplus stream user-trades`.

Full cheatsheet: `.agents/skills/onboard/reference/tpluspy-primer.md`
(same file as `.claude/skills/onboard/reference/tpluspy-primer.md`).

## Anchor objects

```python
from tplus.utils.user import User, load_user
from tplus.client import OrderBookClient, MarketDataClient, ClearingEngineClient
```

`OrderBookClient(base_url=…, default_user=user)` for orders/inventory/positions;
`MarketDataClient(base_url=…)` for public data (no auth); `ClearingEngineClient`
for deposits/withdrawals/settlements. All T+ URLs derive from
`TPLUS_API_BASE_URL`. See `claude.md` and `docs/userguides/` for the full surface.
