# Withdrawals

Withdrawals route through the clearing engine: Funding tokens are locked, the CE
collects threshold signatures, and you (or any caller) replay those
signatures to the on-chain deposit vault.

## Amount units

Two different units are in play. The CE request carries the amount in
CE-internal 1e18 units, but the CE converts it to the asset's native chain
decimals (rounding down) before signing the vault approval. The on-chain
`vault.withdraw(...)` call must use that converted value or the digest will not
match and the transaction reverts with `InvalidSignature()`.

Each approval carries that signed chain amount as `amount`, and
{py:class}`tplus.evm.managers.withdraw.WithdrawalManager` `execute_withdrawal()` uses
it. `WithdrawalInfo.amount` is the 1e18 request amount. Pass a
{py:class}`tplus.utils.amount.Amount` to `init_withdrawal()` to give the amount
in native decimals; a plain `int` is read as 1e18 units.

`max_fee=` bounds the rebalancing fee the withdrawal may reserve, in 1e18 units
of the asset, and is signed with the request. The CE refuses a request quoted
above it with nothing locked, and fails the withdrawal, returning the locked
amount and the held fee, if the approval at its checkpoint prices above it.
Left `None`, the request accepts whatever the protocol reserves; `0` admits only
a fee-free approval.

## 1. Initialize

Build a {py:class}`tplus.model.withdrawal.WithdrawalRequest` and submit it
through the OMS-facing {py:class}`tplus.client.withdrawal.WithdrawalClient`:

```{code-block} python
from tplus.client import ClearingEngineClient, OrderBookClient, WithdrawalClient
from tplus.model.withdrawal import WithdrawalRequest
from tplus.utils.user import load_user

user = load_user("alice")
withdrawals = WithdrawalClient(default_user=user, base_url="http://127.0.0.1:8000")
oms = OrderBookClient(default_user=user, base_url="http://127.0.0.1:8000")
ce = ClearingEngineClient.from_local(user)

request = WithdrawalRequest(...)  # see the model for required fields
await withdrawals.init_withdrawal(request)
```

Once accepted, the request locks concrete tokens on Funding (account 0).
There is no chain-withdrawal delay or cancel operation. If the balance is on
account 1, first use `OrderBookClient.request_transfer(1, 0,
token_identifier, amount)`, `amount` a `Decimal` in whole units, and wait for its
actual token credit. A nonzero trading token balance for that token must cover the
entire amount; otherwise the request is
refused. Only a zero token balance selects native redemption, whose gross debit
includes the fee.
A queued transfer response is acceptance, not completion.

## 2. Signature delivery and status

`WithdrawalManager.init_withdrawal(..., then_execute=True)` reads the vault's
`withdrawalQuorum()`, subscribes before initialization and waits for a successful
acknowledgement. It then reads withdrawal status after initialization, at
once on a signature hint or reconnect, and every `poll_interval` until a row
holds at least the withdrawal quorum of matching approvals, or `poll_timeout`
passes. A status read that fails with a retryable error is retried. It uses the
native amount carried by the approval.

For a manual recovery read:

```{code-block} python
rows = await withdrawals.get_withdrawal_status(user.public_key)
for row in rows:
    print(row)  # awaiting_signature or approved, grouped by signed payload
```

Withdrawals execute in nonce order. The vault accepts any nonce at or above its
withdrawal count and then moves the count past it, so executing a higher nonce
makes every lower queued one unusable until it expires. `then_execute=True`
therefore executes each lower queued withdrawal first, as soon as it is approved,
and waits for the ones still awaiting signatures. An approval is passed over only
once the chain's latest block is past its expiry.

Without a `nonce`, `init_withdrawal` starts at the vault's withdrawal count. The
clearing engine refuses a nonce below the next one it hands out as stale, which
happens while an earlier withdrawal is still queued; `init_withdrawal` then moves to
the lowest accepted nonce, which the refusal carries as `details.next_nonce`. A stale
nonce the caller chose is raised as is.

When the clearing engine does not answer in time, `WithdrawalManager.init_withdrawal`
raises `TimeoutError` and executes nothing; `WithdrawalClient.init_withdrawal` raises
`OmsError` with code `TIMEOUT_UNKNOWN_STATE`. A reply that neither confirms nor
refuses the withdrawal raises `UnreadableWithdrawalReplyError`, and it may exist too.

A timeout after submission does not mean the withdrawal failed. Check its
status before submitting another, or call `execute_approved_withdrawals()` to
execute every approved withdrawal, lowest nonce first. A successful subscription frame must have nonempty channels
and no errors; a rejected frame does not authorize initialization.

## 3. Cancel a transfer remainder

```{code-block} python
from tplus.model.withdrawal import CancelTransferRequest

request = CancelTransferRequest.create_signed(
    signer=user, source=1, token=token_address, nonce=transfer_nonce,
)
await oms.cancel_transfer(request)
```

`await oms.get_queued_transfers(user.public_key)` reads delayed/fillable transfer intents.
Cancellation retains prior fills and ends only the unfilled remainder. Transfers
do not expire. An expired chain withdrawal approval releases its token lock once
the chain shows the withdrawal was not executed by its deadline; the account-events
stream then carries a `WithdrawalExpired` event for that withdrawal.

## On-chain replay (EVM)

With the `evm` extra installed you can replay the approvals against the
deposit vault directly. See [Contracts](./contracts.md) for a full example
of `vault.withdraw(...)`.
