import time
from typing import Any, Literal

from pydantic import BaseModel


class ProtocolAssetValues(BaseModel):
    """Totals of one asset index across every account, at 18 decimals, in the asset's base
    units unless a field says otherwise."""

    total_collateralized: int
    """Collateralized spot of every trading account, settlement locks included; held to the
    asset's collateral cap."""

    total_trading_spot: int
    """Spot of every trading account, collateralized or not."""

    spot_margin_exposure: int
    """Signed net spot-margin exposure; spot OI is its absolute value."""

    spot_oi: int
    total_oi: int
    """The greater of long and short OI."""

    long_oi: int
    short_oi: int
    quote_credits: int
    """USD that every margin position in this asset holds against its base."""

    quote_liabilities: int
    """USD that every margin position in this asset owes against its base."""

    total_oi_notional: int | None
    """Total OI in USD at the more conservative valid mark or oracle price; ``None`` when OI is
    not zero and neither price is valid."""

    reward_haircut: int
    """Effective reward haircut, out of ``ProtocolValuesFrame.reward_haircut_scale``."""

    reward_balance: int
    """Canonical spot balance available to pay rewards, shared by this asset's tokens."""


class ProtocolTokenValues(BaseModel):
    """One token, in its own units at 18 decimals. A ``None`` leaves a bot unable to compute an
    actionable admission from this observation."""

    asset_index: int | None
    """Asset index the token is admitted in; ``None`` once it is no longer configured."""

    vault: str | None
    """Vault on the token's chain, as ``<address>@<chain>``."""

    admission_cap: int | None
    admission_cap_1hr: int | None
    one_hour_admissions: int | None
    """Hourly usage after redemptions and settlement payouts from admitted backing."""

    min_weight: int | None
    """Minimum weight target under ``asset_index``; a weight, not a percentage."""

    anchor: int | None
    """Vault balance an outgoing approval left the token to be brought back to."""

    ingested: int | None
    approved_outflows: int | None
    available: int | None
    admitted_balance: int
    locked_admitted_balance: int
    canonical_per_representation: int | None
    """Canonical units per representation unit, scaled by 1e18."""


class ProtocolValuesFrame(BaseModel):
    """``GET /protocol/values`` and each event of the ``protocol-values`` ``/stream`` channel.

    A ``snapshot`` replaces the whole baseline. A ``diff`` replaces its listed rows, removes
    the ``None`` ones and leaves the others. ``unavailable`` discards the baseline until the
    next snapshot, as does a new ``stream_id``, a ``previous_sequence`` other than the last
    ``sequence`` held, or passing ``valid_until_ns``.
    """

    kind: Literal["snapshot", "diff", "unavailable"]
    stream_id: str
    sequence: int
    previous_sequence: int | None
    ce_view: int | None
    timestamp_ns: int
    """OMS publication time."""

    state_timestamp_ns: int
    """Latest clearing engine time the observation carries."""

    valid_until_ns: int
    """Stop acting on this observation after this time."""

    assets: dict[str, ProtocolAssetValues | None]
    """Keyed by decimal asset index."""

    tokens: dict[str, ProtocolTokenValues | None]
    """Keyed by the token address, chain included."""

    netting_offset_usage: dict[str, int | None]
    """Offset quantity every account holds on each venue asset, at 18 decimals."""

    risk_parameters: dict[str, dict[str, Any] | None]
    """The OMS's risk parameters of each asset index, as it serves them."""

    deficit_value_divisor: int
    """Divisor in the deficit value `D² / (deficit_value_divisor × A)`,
    where A is the rebalancing anchor and D is the deficit.
    The divisor is 40, or 0 when unavailable."""

    reward_haircut_scale: int
    """A full reward haircut; 0 when unavailable."""

    rebalancing_fee_account: str | None


def parse_protocol_values_frame(data: dict) -> ProtocolValuesFrame:
    return ProtocolValuesFrame.model_validate(data)


RATE_SCALE = 10**18
"""``canonical_per_representation`` of a token worth one canonical unit."""


class AdmissionPreviewError(ValueError):
    """An observation that cannot preview an admission: unavailable or expired, without the
    token or its asset, or with a value the preview needs left null (the token is not
    admissible, has no vault or conversion rate, or cannot be priced)."""


class AdmissionPreview(BaseModel):
    """One token amount's admission room and reward. Token amounts are in the token's own
    (representation) units and the reward in canonical credits of its native asset, all at
    18 decimals."""

    asset_index: int
    headroom: int
    """The largest amount admitted now: the lesser of the total and hourly headroom."""

    total_headroom: int
    hourly_headroom: int
    deficit: int
    """The deficit below the token's rebalancing anchor; zero with no anchor open."""

    canonical_amount: int
    """The canonical units the amount converts to, rounded down as the clearing engine does."""

    admitted: bool
    """Whether the amount fits within ``headroom`` and converts to at least one canonical
    unit."""

    reward: int
    """The reward after the asset's haircut, capped at the reward balance; zero when the
    amount is not admitted."""

    ce_view: int | None
    state_timestamp_ns: int
    valid_until_ns: int
    """The preview must not be acted on after this time."""


def admission_preview(
    frame: ProtocolValuesFrame, token: str, amount: int, now_ns: int | None = None
) -> AdmissionPreview:
    """Preview a Funding account transfer of ``amount`` of ``token`` (``<address>@<chain>``,
    a key of ``frame.tokens``) into a trading account, from one observation: a
    ``GET /protocol/values`` snapshot, or a ``protocol-values`` stream baseline with its
    diffs applied. ``now_ns`` defaults to the current time.

    It returns the room both admission caps leave, whether the clearing engine would admit
    the amount, and its rebalancing reward; the formula is in the public docs,
    https://docs.tplus.cx/funds/rebalancing#quotes-and-live-state. An amount that is not a
    positive ``int`` raises.

    The preview reserves neither capacity nor reward: the clearing engine checks and prices
    again when it acts. It does not know who sends the transfer; the default trading account
    of the rebalancing fee account earns no reward for its own admissions.
    """
    if (
        frame.kind == "unavailable"
        or not frame.deficit_value_divisor
        or not frame.reward_haircut_scale
    ):
        raise AdmissionPreviewError("protocol values are unavailable")
    # bool is an int subclass, and a float would fail AdmissionPreview's validation instead.
    if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
        raise AdmissionPreviewError(f"the amount {amount!r} is not a positive integer")
    now_ns = time.time_ns() if now_ns is None else now_ns
    if now_ns > frame.valid_until_ns:
        raise AdmissionPreviewError(
            f"protocol values expired at {frame.valid_until_ns}, now {now_ns}"
        )
    row = frame.tokens.get(token)
    if row is None:
        raise AdmissionPreviewError(f"protocol values have no token {token}")
    if row.vault is None:
        raise AdmissionPreviewError("protocol values have no vault")
    asset_index = _required(row.asset_index, "asset_index")
    admission_cap = _required(row.admission_cap, "admission_cap")
    admission_cap_1hr = _required(row.admission_cap_1hr, "admission_cap_1hr")
    one_hour_admissions = _required(row.one_hour_admissions, "one_hour_admissions")
    ingested = _required(row.ingested, "ingested")
    rate = _required(row.canonical_per_representation, "canonical_per_representation")
    asset = frame.assets.get(str(asset_index))
    if asset is None:
        raise AdmissionPreviewError(f"protocol values have no asset {asset_index}")

    total_headroom = max(admission_cap - row.admitted_balance - row.locked_admitted_balance, 0)
    hourly_headroom = max(admission_cap_1hr - one_hour_admissions, 0)
    headroom = min(total_headroom, hourly_headroom)
    deficit = 0 if row.anchor is None else max(row.anchor - ingested, 0)
    canonical_amount = amount * rate // RATE_SCALE
    admitted = amount <= headroom and canonical_amount > 0
    reward = 0
    if admitted and row.anchor:
        scale = frame.reward_haircut_scale
        retained = max(scale - asset.reward_haircut, 0)
        reward = min(
            asset.reward_balance,
            (deficit**2 - max(deficit - amount, 0) ** 2)
            * retained
            // (frame.deficit_value_divisor * row.anchor * scale),
        )
    return AdmissionPreview(
        asset_index=asset_index,
        headroom=headroom,
        total_headroom=total_headroom,
        hourly_headroom=hourly_headroom,
        deficit=deficit,
        canonical_amount=canonical_amount,
        admitted=admitted,
        reward=reward,
        ce_view=frame.ce_view,
        state_timestamp_ns=frame.state_timestamp_ns,
        valid_until_ns=frame.valid_until_ns,
    )


def _required(value: int | None, field: str) -> int:
    if value is None:
        raise AdmissionPreviewError(f"protocol values have no {field}")
    return value
