"""Operator-committee signed CE fee account settings."""

from typing import Any, Literal

from tplus.client.clearingengine.base import BaseClearingEngineClient
from tplus.model.council import CouncilEnvelope, build_council_request
from tplus.model.types import UserPublicKey
from tplus.utils.operator import load_operator_signers


class SetFeeAccountPayload(CouncilEnvelope):
    fee_account: str


def build_set_fee_account_request(
    fee_account: UserPublicKey,
    operator_secrets: list[str],
    threshold: int,
    min_seq: int,
    max_seq: int,
    *,
    kind: Literal["rebalancing", "trading", "interest"] | None = None,
    trading: bool = False,
) -> dict[str, Any]:
    """Sign the fee setting with the supplied committee members.

    The value is the recipient's 32 raw bytes. The routes use distinct domains.
    ``committee_hash`` is retained in the signed envelope; the CE verifies signatures
    against its installed operator committee.
    """
    if kind is None:
        kind = "trading" if trading else "rebalancing"
    elif trading and kind != "trading":
        raise ValueError("trading=True conflicts with the requested fee account kind")
    account = UserPublicKey.__validate_user__(fee_account)
    domain = {
        "rebalancing": b"tplus.ce.set_rebalancing_fee_account.v1",
        "trading": b"tplus.ce.set_trading_fee_account.v1",
        "interest": b"tplus.ce.set_interest_fee_account.v1",
    }[kind]
    return build_council_request(
        SetFeeAccountPayload,
        {"fee_account": account},
        domain,
        bytes.fromhex(account),
        load_operator_signers(operator_secrets),
        threshold,
        min_seq,
        max_seq,
    ).model_dump(mode="json")


class FeeAccountClient(BaseClearingEngineClient):
    async def get_rebalancing_fee_account(self) -> UserPublicKey | None:
        account = await self._get("rebalancing-fee-account")
        return UserPublicKey.__validate_user__(account) if account is not None else None

    async def get_trading_fee_account(self) -> UserPublicKey | None:
        account = await self._get("trading-fee-account")
        return UserPublicKey.__validate_user__(account) if account is not None else None

    async def get_interest_fee_account(self) -> UserPublicKey | None:
        account = await self._get("interest-fee-account")
        return UserPublicKey.__validate_user__(account) if account is not None else None

    async def set_rebalancing_fee_account(
        self,
        fee_account: UserPublicKey,
        operator_secrets: list[str],
        threshold: int,
        min_seq: int,
        max_seq: int,
    ) -> None:
        await self._post(
            "rebalancing-fee-account/set",
            json_data=build_set_fee_account_request(
                fee_account,
                operator_secrets,
                threshold,
                min_seq,
                max_seq,
                kind="rebalancing",
            ),
        )

    async def set_trading_fee_account(
        self,
        fee_account: UserPublicKey,
        operator_secrets: list[str],
        threshold: int,
        min_seq: int,
        max_seq: int,
    ) -> None:
        await self._post(
            "trading-fee-account/set",
            json_data=build_set_fee_account_request(
                fee_account,
                operator_secrets,
                threshold,
                min_seq,
                max_seq,
                kind="trading",
            ),
        )

    async def set_interest_fee_account(
        self,
        fee_account: UserPublicKey,
        operator_secrets: list[str],
        threshold: int,
        min_seq: int,
        max_seq: int,
    ) -> None:
        await self._post(
            "interest-fee-account/set",
            json_data=build_set_fee_account_request(
                fee_account,
                operator_secrets,
                threshold,
                min_seq,
                max_seq,
                kind="interest",
            ),
        )
