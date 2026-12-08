"""Operator-committee signed CE backstop target setting."""

from typing import Any

from tplus.client.clearingengine.base import BaseClearingEngineClient
from tplus.model.council import CouncilEnvelope, build_council_request
from tplus.model.types import UserPublicKey
from tplus.utils.operator import load_operator_signers


class SetBackstopTargetPayload(CouncilEnvelope):
    user: str | None


def build_set_backstop_target_request(
    user: UserPublicKey | None,
    operator_secrets: list[str],
    threshold: int,
    min_seq: int,
    max_seq: int,
) -> dict[str, Any]:
    """Sign the backstop user with the supplied committee members, or its clearing when
    ``user`` is ``None``.

    The signed value is ``0x00`` to clear, and ``0x01`` followed by the user's 32 raw bytes
    to set.
    """
    account = None if user is None else UserPublicKey.__validate_user__(user)
    value = b"\x00" if account is None else b"\x01" + bytes.fromhex(account)
    return build_council_request(
        SetBackstopTargetPayload,
        {"user": account},
        b"tplus.ce.set_backstop_target.v1",
        value,
        load_operator_signers(operator_secrets),
        threshold,
        min_seq,
        max_seq,
    ).model_dump(mode="json")


class BackstopTargetClient(BaseClearingEngineClient):
    async def get_backstop_target(self) -> UserPublicKey | None:
        # An unset target is JSON ``null``, which ``_get`` returns as ``{}``.
        user = await self._get("backstop-target")
        return UserPublicKey.__validate_user__(user) if user else None

    async def set_backstop_target(
        self,
        user: UserPublicKey | None,
        operator_secrets: list[str],
        threshold: int,
    ) -> None:
        """Set the backstop user, or clear it (disabling the post-liquidation transfer)
        when ``user`` is ``None``."""
        await self.post_council_request(
            "backstop-target/set",
            lambda min_seq, max_seq: build_set_backstop_target_request(
                user, operator_secrets, threshold, min_seq, max_seq
            ),
        )
