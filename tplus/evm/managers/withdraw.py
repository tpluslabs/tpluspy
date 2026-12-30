import asyncio
import json
import os
from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass
from itertools import groupby
from operator import attrgetter
from typing import TYPE_CHECKING, Any

import httpx
from hexbytes import HexBytes
from websockets.exceptions import ConnectionClosed

from tplus.client.clearingengine import ClearingEngineClient
from tplus.client.oms.assetregistry import AssetRegistryClient
from tplus.client.withdrawal import WithdrawalClient
from tplus.evm.contracts import DepositVault
from tplus.evm.managers.evm import ChainSigningManager
from tplus.exceptions import InvalidPollInterval, OmsError
from tplus.logger import get_logger
from tplus.model.approval import WithdrawalApproval
from tplus.model.asset_identifier import Address32, AssetAddress, AssetIdentifier
from tplus.model.types import ChainID
from tplus.model.user_event import WithdrawalSignatureAvailable, parse_user_event
from tplus.model.withdrawal import QueuedWithdrawal, WithdrawalApproved, WithdrawalRequest
from tplus.utils.address import to_evm_address
from tplus.utils.amount import Amount
from tplus.utils.user import to_user

if TYPE_CHECKING:
    from tplus.client.base import BaseClient
    from tplus.evm.backends.base import AccountLike, EVMBackend
    from tplus.types import UserLike

EVM_ROUTING_ID = 0

_MAX_NONCE_ATTEMPTS = 3

# Decimals for tokens that will never re-deploy with a different value, seeded into each
# manager's cache to skip the registry round-trip. Chain ID -> token address -> decimals.
KNOWN_DECIMALS: dict[int, dict[str, int]] = {
    1: {
        "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48": 6,  # USDC
        "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2": 18,  # WETH
    },
    42161: {
        "0xaf88d065e77c8cc2239327c5edb3a432268e5831": 6,  # USDC
        "0x82af49447d8a07e3bd95bd0d56f35241523fbab1": 18,  # WETH
    },
}


def build_seeded_decimals_cache() -> dict[str, int]:
    """``KNOWN_DECIMALS`` keyed the way :meth:`WithdrawalManager.get_asset_decimals` looks up."""
    return {
        str(AssetAddress.from_evm_address(address, chain_id)): decimals
        for chain_id, tokens in KNOWN_DECIMALS.items()
        for address, decimals in tokens.items()
    }


SEEDED_DECIMALS_CACHE = build_seeded_decimals_cache()


@dataclass
class WithdrawalInfo:
    """Information about a withdrawal tracked through init + execute."""

    asset: AssetAddress
    amount: int
    """The requested amount, in CE-internal 1e18 units."""

    nonce: int
    target: Address32
    chain_id: ChainID

    @classmethod
    def from_queued_withdrawal(cls, withdrawal: QueuedWithdrawal) -> "WithdrawalInfo":
        return cls(
            asset=withdrawal.asset,
            amount=withdrawal.amount,
            nonce=withdrawal.nonce,
            target=withdrawal.target,
            chain_id=withdrawal.asset.chain_id,
        )


class WithdrawalManager(ChainSigningManager):
    """
    Integrates the clearing-engine client with the vault contract to abstract
    away the full withdrawal lifecycle.
    """

    def __init__(
        self,
        default_user: "UserLike",
        account: "AccountLike | None" = None,
        clearing_engine: ClearingEngineClient | None = None,
        withdrawal_client: WithdrawalClient | None = None,
        chain_id: ChainID | None = None,
        vault: DepositVault | None = None,
        registry_client: AssetRegistryClient | None = None,
        *,
        backend: "EVMBackend | None" = None,
    ):
        super().__init__(default_user, account, backend)
        self.ce: ClearingEngineClient = clearing_engine or ClearingEngineClient(
            "http://127.0.0.1:3032", default_user=self.default_user
        )
        if withdrawal_client is not None:
            self.withdrawals = withdrawal_client
        else:
            oms_base_url = os.getenv("API_BASE_URL", "https://127.0.0.1:8000")
            oms_insecure_ssl = getattr(self.ce._settings, "insecure_ssl", False)
            self.withdrawals = WithdrawalClient(
                default_user=self.default_user,
                base_url=oms_base_url,
                insecure_ssl=oms_insecure_ssl,
            )
        self.registry_client = registry_client or AssetRegistryClient.from_client(self.withdrawals)
        self.chain_id = chain_id or ChainID.evm(self.backend.chain_id)
        self.vault = vault or DepositVault(chain_id=self.chain_id, backend=self.backend)
        self.logger = get_logger()
        self._decimals_cache: dict[str, int] = dict(SEEDED_DECIMALS_CACHE)

    def _user_clients(self) -> Iterable["BaseClient"]:
        # OMS first: it is the signer registry the T+ frontend resolves accounts against.
        return (self.withdrawals, self.ce, self.registry_client)

    async def get_asset_decimals(self, asset: AssetAddress) -> int:
        """
        The asset's native chain decimals, read from the registry snapshot the CE
        publishes. This is the same source the CE uses when signing withdrawal approvals.

        Falls back to the token's own ``decimals()`` when the registry is unreachable or
        holds no entry for the asset.
        """
        key = str(asset)
        if key in self._decimals_cache:
            return self._decimals_cache[key]

        try:
            decimals = (await self.registry_client.get_asset_decimals([asset])).get(key)
        except httpx.HTTPError as err:
            self.logger.warning(f"Registry decimals lookup failed for '{key}': {err}")
            decimals = None

        if decimals is None:
            decimals = self.get_erc20_decimals(asset)

        self._decimals_cache[key] = int(decimals)
        return self._decimals_cache[key]

    def get_erc20_decimals(self, asset: AssetAddress) -> int:
        """Read ``decimals()`` off the token contract itself."""
        if asset.chain_id.routing_id != EVM_ROUTING_ID:
            raise ValueError(f"Cannot read decimals on-chain for non-EVM asset '{asset}'.")

        return self.backend.get_erc20(asset.evm_address).call("decimals")

    async def init_withdrawal(
        self,
        asset: AssetAddress,
        amount: int | Amount,
        target: Address32 | str | None = None,
        user: "UserLike | None" = None,
        nonce: int | None = None,
        then_execute: bool = False,
        poll_interval: float = 2.0,
        poll_timeout: float = 60.0,
        max_fee: int | None = None,
    ) -> WithdrawalInfo:
        """
        Submit a withdrawal to the clearing engine.

        If ``then_execute`` is True, read status on each signature hint and every
        ``poll_interval``, and execute this withdrawal and every lower queued one on-chain,
        lowest nonce first, each as soon as it holds the vault's withdrawal quorum of approvals.

        Args:
            asset: The asset to withdraw.
            nonce: ``None`` starts at the vault's withdrawal count and, when the clearing
                engine refuses it as stale, moves to the lowest nonce it accepts.
            amount: An ``int`` is a CE-internal 1e18-normalized amount. An
                :class:`~tplus.utils.amount.Amount` is a native-decimals amount and is
                normalized here instead.
            max_fee: The most the withdrawal may reserve for its rebalancing fee, in
                CE-internal 1e18 units of the asset. The CE refuses a request quoted above
                it and fails the withdrawal if its approval prices above it; ``None``
                accepts whatever the protocol reserves.
        """
        if asset.chain_id != self.chain_id:
            raise ValueError(
                f"Asset '{asset}' is on chain {asset.chain_id}; "
                f"this manager withdraws on chain {self.chain_id}."
            )

        if poll_interval <= 0:
            raise InvalidPollInterval(poll_interval)

        if target is None:
            # Defaults to root account.
            target = self.account.address
            self.logger.info(f"Withdrawing to the root account {self.account.address}.")

        target = Address32.from_evm_address(target)

        user = to_user(user) if user is not None else await self.resolve_default_user()

        withdrawal_count = None
        if nonce is None or then_execute:
            withdrawal_count = self.vault.get_withdrawal_count(user)

        # A caller's own nonce is sent as given; the default follows the clearing engine.
        follows_engine_nonce = nonce is None
        if nonce is None:
            nonce = withdrawal_count
        elif withdrawal_count is not None and nonce < withdrawal_count:
            raise ValueError(
                f"Nonce {nonce} is below the vault's withdrawal count {withdrawal_count}; "
                "nothing was submitted."
            )

        if isinstance(amount, Amount):
            request_amount = amount.to_inventory_amount("down")
        else:
            request_amount = amount

        def sign(request_nonce: int) -> WithdrawalRequest:
            return WithdrawalRequest.create_signed(
                signer=user,
                asset=asset,
                amount=request_amount,
                nonce=request_nonce,
                target=target,
                max_fee=max_fee,
            )

        if not then_execute:
            return await self._submit_withdrawal(sign, nonce, follows_engine_nonce)

        quorum = self.vault.get_withdrawal_quorum()

        # Wait for the server to acknowledge the subscription before submitting init.
        ready = asyncio.get_running_loop().create_future()
        changed = asyncio.Event()
        watcher = asyncio.create_task(
            self._watch_signature_hints(user, None, ready, changed, poll_interval)
        )
        try:
            try:
                await asyncio.wait_for(ready, poll_timeout)
            except asyncio.TimeoutError as err:
                raise TimeoutError(
                    "Withdrawal event stream unavailable; nothing was submitted."
                ) from err

            info = await self._submit_withdrawal(sign, nonce, follows_engine_nonce)
            try:
                await asyncio.wait_for(
                    self._execute_through_nonce(
                        user, withdrawal_count, info.nonce, quorum, changed, poll_interval
                    ),
                    poll_timeout,
                )
            except asyncio.TimeoutError as err:
                raise TimeoutError(
                    f"Withdrawal outcome unknown (chain={self.chain_id}, nonce={info.nonce}); it "
                    "may be waiting on a lower nonce's approval. Check withdrawal status, then "
                    "run `execute_approved_withdrawals()`."
                ) from err
        finally:
            await self._stop_signature_hint_watcher(watcher)

        return info

    async def _submit_withdrawal(
        self, sign: Callable[[int], WithdrawalRequest], nonce: int, follows_engine_nonce: bool
    ) -> WithdrawalInfo:
        """Submit the request signed at `nonce`.

        With `follows_engine_nonce`, a nonce the clearing engine refuses as stale is replaced by
        the lowest one it accepts: the vault's count lags the nonces it already handed out.
        """
        attempts_left = _MAX_NONCE_ATTEMPTS
        while True:
            request = sign(nonce)
            attempts_left -= 1
            try:
                accepted = await self.withdrawals.init_withdrawal(request)
            except OmsError as err:
                if err.code == "TIMEOUT_UNKNOWN_STATE":
                    # Another caller's withdrawal may hold this nonce, so it is not claimed.
                    raise TimeoutError(
                        f"Withdrawal outcome unknown (chain={self.chain_id}, nonce={nonce}): the "
                        "clearing engine did not answer in time. Check withdrawal status before "
                        "retrying."
                    ) from err

                accepted_nonce = _read_lowest_accepted_nonce(err, nonce)
                if not follows_engine_nonce or not attempts_left or accepted_nonce is None:
                    raise

                nonce = accepted_nonce
            else:
                # An OMS that names the withdrawal's nonce must name the signed one.
                if accepted is not None and accepted != nonce:
                    raise RuntimeError(
                        f"The clearing engine accepted withdrawal nonce {accepted}, "
                        f"not the signed nonce {nonce}; nothing was executed."
                    )

                return WithdrawalInfo(
                    asset=request.inner.asset,
                    amount=request.inner.amount,
                    nonce=nonce,
                    target=request.inner.target,
                    chain_id=self.chain_id,
                )

    async def _execute_through_nonce(
        self,
        user: "UserLike",
        lowest_nonce: int,
        nonce: int,
        quorum: int,
        changed: asyncio.Event,
        poll_interval: float,
    ) -> None:
        """Execute each queued withdrawal up to `nonce` as soon as it is approved, in nonce order."""
        user_pubkey = to_user(user).public_key
        while True:
            changed.clear()
            try:
                rows = await self.withdrawals.get_withdrawal_status(user_pubkey)
            except OmsError as err:
                if not err.retryable:
                    raise

                rows = []

            # A lower approved withdrawal does not wait for this one's approval.
            approved_withdrawals = self._find_approved_withdrawals(
                rows, lowest_nonce, nonce, quorum
            )
            executed = await self._execute_in_nonce_order(approved_withdrawals, user)
            if executed:
                if executed[-1].nonce == nonce:
                    return

                lowest_nonce = executed[-1].nonce + 1
                continue

            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(changed.wait(), poll_interval)

    async def _stop_signature_hint_watcher(self, watcher: asyncio.Task) -> None:
        watcher.cancel()
        (outcome,) = await asyncio.gather(watcher, return_exceptions=True)
        if isinstance(outcome, Exception):
            self.logger.warning(f"Withdrawal event stream stopped: {outcome}")

    async def _watch_signature_hints(self, user, nonce, ready, changed, reconnect_delay):
        """Set `changed` on each signature hint for `nonce`; None watches every nonce."""
        while True:
            try:
                connection = await self.withdrawals.open_ws(
                    f"/account/events/{user.public_key}", user=user
                )
                async with connection as websocket:
                    subscribed = False
                    async for message in websocket:
                        try:
                            payload = json.loads(message)
                            if isinstance(payload, dict) and payload.get("type") == "subscriptions":
                                if payload.get("errors") or not payload.get("channels"):
                                    continue
                                subscribed = True
                                if not ready.done():
                                    ready.set_result(None)
                                changed.set()  # Resynchronize after every acknowledged connection.
                                continue
                            if not subscribed:
                                continue
                            event = parse_user_event(payload)
                        except (ValueError, TypeError):
                            continue
                        if (
                            isinstance(event, WithdrawalSignatureAvailable)
                            and event.user == user.public_key
                            and event.chain_id == self.chain_id
                            and nonce in (None, event.withdrawal_nonce)
                        ):
                            changed.set()
            except (ConnectionClosed, OSError, httpx.HTTPError) as err:
                self.logger.warning(f"Withdrawal event stream disconnected: {err}")
            except Exception as err:
                if not ready.done():
                    ready.set_exception(err)
                raise
            await asyncio.sleep(reconnect_delay)

    async def execute_approved_withdrawals(
        self, user: "UserLike | None" = None
    ) -> list[WithdrawalInfo]:
        """Execute the user's queued withdrawals on this chain, lowest nonce first.

        Stops at the first withdrawal without a complete approval, and passes over expired ones.

        Returns:
            list[WithdrawalInfo]: The withdrawals executed, in nonce order.
        """
        user = to_user(user) if user is not None else await self.resolve_default_user()
        rows = await self.withdrawals.get_withdrawal_status(user.public_key)
        approved_withdrawals = self._find_approved_withdrawals(
            rows, self.vault.get_withdrawal_count(user), None, self.vault.get_withdrawal_quorum()
        )
        return await self._execute_in_nonce_order(approved_withdrawals, user)

    async def _execute_in_nonce_order(
        self,
        approved_withdrawals: list[tuple[WithdrawalInfo, list[WithdrawalApproval]]],
        user: "UserLike",
    ) -> list[WithdrawalInfo]:
        executed: list[WithdrawalInfo] = []
        for info, approvals in approved_withdrawals:
            try:
                await self.execute_withdrawal(info, approvals, user=user)
            except Exception:
                # The earlier ones are final on-chain; the error alone does not say which.
                executed_nonces = ", ".join(f"{done.nonce}" for done in executed) or "none"
                self.logger.error(
                    f"Withdrawal nonce {info.nonce} failed; already executed: {executed_nonces}."
                )
                raise

            self.logger.info(f"Executed withdrawal nonce {info.nonce}.")
            executed.append(info)

        return executed

    async def _wait_for_approvals(
        self,
        user_pubkey: str,
        nonce: int,
        quorum: int,
        changed: asyncio.Event,
        poll_interval: float,
    ) -> list[WithdrawalApproval]:
        approved_withdrawals = await self._wait_for_approved_withdrawals(
            user_pubkey, nonce, nonce, quorum, changed, poll_interval
        )
        return approved_withdrawals[-1][1]

    async def _wait_for_approved_withdrawals(
        self,
        user_pubkey: str,
        lowest_nonce: int,
        nonce: int,
        quorum: int,
        changed: asyncio.Event,
        poll_interval: float,
    ) -> list[tuple[WithdrawalInfo, list[WithdrawalApproval]]]:
        while True:
            changed.clear()
            try:
                rows = await self.withdrawals.get_withdrawal_status(user_pubkey)
            except OmsError as err:
                if not err.retryable:
                    raise

                rows = []

            approved_withdrawals = self._find_approved_withdrawals(
                rows, lowest_nonce, nonce, quorum
            )
            if approved_withdrawals and approved_withdrawals[-1][0].nonce == nonce:
                return approved_withdrawals

            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(changed.wait(), poll_interval)

    def _find_approved_withdrawals(
        self,
        rows: list[QueuedWithdrawal],
        lowest_nonce: int,
        highest_nonce: int | None,
        quorum: int,
    ) -> list[tuple[WithdrawalInfo, list[WithdrawalApproval]]]:
        """Select a live quorum per nonce, stopping at the first nonce still awaiting one."""
        queued_rows = sorted(
            (
                row
                for row in rows
                if row.asset.chain_id == self.chain_id
                and lowest_nonce <= row.nonce
                and (highest_nonce is None or row.nonce <= highest_nonce)
            ),
            key=attrgetter("nonce"),
        )
        chain_secs = None
        approved_withdrawals = []
        for _, nonce_rows in groupby(queued_rows, key=attrgetter("nonce")):
            awaiting_quorum = False
            for row in nonce_rows:
                approvals = self._read_row_approvals(row)
                if approvals:
                    # The vault only refuses once its block time is past the expiry.
                    if chain_secs is None:
                        chain_secs = self.backend.latest_timestamp
                    if all(approval.expiry < chain_secs for approval in approvals):
                        continue
                    if _is_complete_approval(approvals, quorum):
                        approved_withdrawals.append(
                            (WithdrawalInfo.from_queued_withdrawal(row), approvals)
                        )
                        break
                awaiting_quorum = True
            else:
                if awaiting_quorum:
                    break

        return approved_withdrawals

    def _read_row_approvals(self, row: QueuedWithdrawal) -> list[WithdrawalApproval] | None:
        """The approvals of an approved status row on this manager's chain."""
        if not isinstance(row.status, WithdrawalApproved):
            return None

        approvals = row.status.approvals
        if any(
            approval.chain_id != self.chain_id or approval.inner.nonce != row.nonce
            for approval in approvals
        ):
            return None

        return approvals

    async def execute_withdrawal(
        self,
        info: WithdrawalInfo,
        approvals: list[WithdrawalApproval],
        user: "UserLike | None" = None,
        target: str | None = None,
        **kwargs,
    ) -> Any:
        """Execute an approved withdrawal on-chain.

        The vault call uses the chain amount the approvals signed, not the 1e18-normalized
        ``info.amount`` the CE request carried.

        Args:
            info: The :class:`WithdrawalInfo` returned by :meth:`init_withdrawal`.
            approvals: All withdrawal approvals whose inner nonce
                matches the withdrawal. Each contributes one admin signature
                toward the contract-enforced withdrawal quorum.
        """
        if not approvals:
            raise ValueError("At least one approval is required.")

        user = to_user(user) if user is not None else await self.resolve_default_user()
        kwargs.setdefault("sender", self.account)
        kwargs.setdefault("required_confirmations", 0)

        first = approvals[0]
        resolved_target = target
        if resolved_target is None:
            resolved_target = to_evm_address(info.target)

        asset_address = (
            info.asset.evm_address
            if isinstance(info.asset, AssetIdentifier | AssetAddress)
            else info.asset
        )

        withdrawal = {
            "tokenAddress": asset_address,
            "amount": first.amount,
            "nonce": info.nonce,
        }

        signatures = [approval.inner.signature for approval in approvals]

        return self.vault.withdraw(
            withdrawal,
            HexBytes(user.public_key),
            resolved_target,
            first.expiry,
            first.epoch_hash,
            signatures,
            **kwargs,
        )


def _read_lowest_accepted_nonce(err: OmsError, refused_nonce: int) -> int | None:
    """The lowest nonce the clearing engine accepts, from its refusal of `refused_nonce`."""
    if err.code != "CE_REJECTED" or not isinstance(err.details, dict):
        return None

    next_nonce = err.details.get("next_nonce")
    # `bool` is an `int` subclass.
    if type(next_nonce) is not int or next_nonce <= refused_nonce:
        return None

    return next_nonce


def _is_complete_approval(approvals: list[WithdrawalApproval], quorum: int) -> bool:
    """At least `quorum` approvals, all signing one amount, expiry and epoch hash."""
    signed_payloads = {
        (approval.amount, approval.expiry, approval.epoch_hash) for approval in approvals
    }
    return len(approvals) >= quorum and len(signed_payloads) == 1
