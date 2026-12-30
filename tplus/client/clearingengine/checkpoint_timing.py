"""Operator committee control of the CE checkpoint fallback interval."""

from collections.abc import Callable, Mapping

from tplus.client.clearingengine.base import BaseClearingEngineClient
from tplus.model.council import CouncilEnvelope, build_council_request


class SetCheckpointTimingPayload(CouncilEnvelope):
    interval_secs: int


class CheckpointTimingClient(BaseClearingEngineClient):
    async def get_interval_secs(self) -> int:
        response = await self._get("checkpoint-timing")
        return int(response["interval_secs"])

    async def set_interval_secs(
        self,
        interval_secs: int,
        signers: Mapping[str, Callable[[bytes], str]],
        threshold: int,
    ) -> None:
        """Propose a 10–3600 second interval with an operator quorum."""
        await self.post_council_request(
            "checkpoint-timing/set",
            lambda min_seq, max_seq: build_council_request(
                SetCheckpointTimingPayload,
                {"interval_secs": interval_secs},
                b"tplus.ce.set_checkpoint_timing.v1",
                interval_secs.to_bytes(8, "big"),
                signers,
                threshold,
                min_seq,
                max_seq,
            ).model_dump(mode="json"),
        )
