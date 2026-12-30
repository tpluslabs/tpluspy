from tplus.client.auth import AuthenticatedClient
from tplus.exceptions import UnreadableWithdrawalReplyError
from tplus.model.withdrawal import (
    QueuedWithdrawal,
    ResumeWithdrawalsRequest,
    WithdrawalRequest,
)

# OMS `CE_WITHDRAWAL_QUEUE_READ_WAIT` is 15s; default httpx client timeout is 10s — queue polls would ReadTimeout early.
_QUEUE_HTTP_TIMEOUT_SEC = 30.0


class WithdrawalClient(AuthenticatedClient):
    """OMS-facing APIs for withdrawal lifecycle operations."""

    def __init__(
        self,
        base_url: str = "http://localhost:8000",
        **kwargs,
    ) -> None:
        super().__init__(base_url, **kwargs)

    async def init_withdrawal(self, withdrawal: dict | WithdrawalRequest) -> int | None:
        """Submit a withdrawal request.

        Returns the withdrawal's nonce, as the clearing engine resolved it; ``None`` when the
        OMS reply does not carry it. Raises :class:`~tplus.exceptions.OmsError` with code
        ``TIMEOUT_UNKNOWN_STATE`` when the clearing engine did not answer in time, and
        :class:`~tplus.exceptions.UnreadableWithdrawalReplyError` when the reply neither
        confirms nor refuses the withdrawal: in both cases it may or may not exist.
        """
        if isinstance(withdrawal, dict):
            withdrawal = WithdrawalRequest.model_validate(withdrawal)

        json_data = withdrawal.model_dump(mode="json")
        response = await self._post("withdrawal/init", json_data=json_data)
        if not isinstance(response, dict):
            raise UnreadableWithdrawalReplyError(response)

        if response.get("success") is False:
            reason = response.get("details") or "Withdrawal initialization failed"
            raise RuntimeError(str(reason))

        nonce = response.get("nonce")
        # `bool` is an `int` subclass.
        is_nonce = nonce is None or (type(nonce) is int and nonce >= 0)
        if response.get("success") is not True or not is_nonce:
            raise UnreadableWithdrawalReplyError(response)

        return nonce

    async def resume_withdrawals(self, request: dict | ResumeWithdrawalsRequest) -> None:
        """Lift ``request.inner.target_user``'s withdrawal suspension.

        The request is signed by the authenticated user; any user may lift any
        other user's suspension. Raises ``RuntimeError`` with the CE reason when
        the clearing engine refuses the request.
        """
        if isinstance(request, dict):
            request = ResumeWithdrawalsRequest.model_validate(request)
        json_data = request.model_dump(mode="json")
        response = await self._post("withdrawal/resume", json_data=json_data)
        if isinstance(response, dict) and response.get("success") is False:
            reason = response.get("details") or "Resuming withdrawals failed"
            raise RuntimeError(str(reason))

    async def get_withdrawal_status(self, user: str) -> list[QueuedWithdrawal]:
        result = await self._get(
            f"withdrawal/status/{user}", request_timeout=_QUEUE_HTTP_TIMEOUT_SEC
        )
        if isinstance(result, list):
            return [QueuedWithdrawal.model_validate(row) for row in result]
        if isinstance(result, dict) and "error" in result:
            raise RuntimeError(result["error"])
        self.logger.error(f"Unknown result format for withdrawal queue response: {result}.")
        raise ValueError("Expected an array of withdrawal status rows")
