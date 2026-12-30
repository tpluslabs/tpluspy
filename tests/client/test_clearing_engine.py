import asyncio

import pytest

from tplus.model.market import FundingFeeTier
from tplus.model.multisig import WebAuthnConfig
from tplus.model.operator_settings import (
    AssetNettingTable,
    BookDecimals,
    GovernanceAuthorities,
    GovernanceAuthorityMembers,
    OracleCadence,
    OraclePauses,
    PriceRecoveryCounts,
    PriceValidity,
    PromotionTiming,
    RewardHaircuts,
    VenueFadeTable,
    WebAuthnSetting,
    XmVenueClass,
)


def test_update_governance_authorities_posts_the_sync_request(clearing_engine_client):
    asyncio.run(clearing_engine_client.update_governance_authorities())

    clearing_engine_client._post.assert_awaited_once_with("governance-authorities/update")


@pytest.mark.parametrize(
    ("get_setting", "path", "response", "expected"),
    (
        pytest.param(
            lambda client: client.checkpoint_timing.get_interval_secs(),
            "checkpoint-timing",
            {"interval_secs": 60},
            60,
            id="checkpoint-timing",
        ),
        pytest.param(
            lambda client: client.get_governance_authorities(),
            "governance-authorities",
            {"operator_committee": {"members": ["02ab"], "threshold": 1}, "risk_council": None},
            GovernanceAuthorities(
                operator_committee=GovernanceAuthorityMembers(members=["02ab"], threshold=1),
                risk_council=None,
            ),
            id="governance-authorities",
        ),
        pytest.param(
            lambda client: client.get_promotion_timing(),
            "promotion-timing",
            {"ce_promotion_delta_ms": 5_000, "ob_promotion_delta_ms": 15_000},
            PromotionTiming(ce_promotion_delta_ms=5_000, ob_promotion_delta_ms=15_000),
            id="promotion-timing",
        ),
        pytest.param(
            lambda client: client.get_price_validity(),
            "price-validity",
            {"mark_last_ttl_secs": 7_200, "impact_ttl_secs": 30},
            PriceValidity(mark_last_ttl_secs=7_200, impact_ttl_secs=30),
            id="price-validity",
        ),
        pytest.param(
            lambda client: client.get_max_impact_spread(7),
            "max-impact-spread/7",
            {"asset_index": 7, "max_spread_bps": 500},
            500,
            id="max-impact-spread",
        ),
        pytest.param(
            lambda client: client.get_price_recovery_counts(),
            "price-recovery-counts",
            {"oracle_recovery_count": 3, "impact_recovery_count": 4},
            PriceRecoveryCounts(oracle_recovery_count=3, impact_recovery_count=4),
            id="price-recovery-counts",
        ),
        pytest.param(
            lambda client: client.get_oracle_cadence(),
            "oracle-cadence",
            {"poll_interval_ms": 1_000, "skew_cap_secs": 5},
            OracleCadence(poll_interval_ms=1_000, skew_cap_secs=5),
            id="oracle-cadence",
        ),
        pytest.param(
            lambda client: client.get_oracle_pauses(),
            "oracle-pause",
            {"paused_sources": [{"asset_index": 1, "source": 1, "feed_id": "ab"}]},
            OraclePauses(paused_sources=[{"asset_index": 1, "source": 1, "feed_id": "ab"}]),
            id="oracle-pauses",
        ),
        pytest.param(
            lambda client: client.get_netting_parameters(),
            "netting-parameters",
            {"asset_pairs": [{"asset": 1, "venue": 0, "venue_asset": 1, "cost": 10_000}]},
            AssetNettingTable(
                asset_pairs=[{"asset": 1, "venue": 0, "venue_asset": 1, "cost": 10_000}]
            ),
            id="netting-parameters",
        ),
        pytest.param(
            lambda client: client.get_venue_fade_parameters(),
            "venue-fade-parameters",
            {"venues": [{"venue": 1, "horizon_secs": 2_700, "step_secs": 300, "exponent": 3}]},
            VenueFadeTable(
                venues=[{"venue": 1, "horizon_secs": 2_700, "step_secs": 300, "exponent": 3}]
            ),
            id="venue-fade-parameters",
        ),
        pytest.param(
            lambda client: client.get_book_decimals(),
            "book-decimals",
            {"assets": {"1": {"book_price_decimals": 8, "book_quantity_decimals": 8}}},
            BookDecimals(assets={"1": {"book_price_decimals": 8, "book_quantity_decimals": 8}}),
            id="book-decimals",
        ),
        pytest.param(
            lambda client: client.get_webauthn(),
            "webauthn",
            {"config": {"rp_id": "localhost", "expected_origins": ["https://localhost:3000"]}},
            WebAuthnSetting(
                config=WebAuthnConfig(
                    rp_id="localhost", expected_origins=["https://localhost:3000"]
                )
            ),
            id="webauthn-set",
        ),
        pytest.param(
            lambda client: client.get_webauthn(),
            "webauthn",
            {"config": None},
            WebAuthnSetting(config=None),
            id="webauthn-unset",
        ),
        pytest.param(
            lambda client: client.get_funding_fee_tiers(),
            "funding-fee-tiers",
            [{"min_oi_usd": f"{50_000 * 10**18}", "discount": 50_000}],
            [FundingFeeTier(min_oi_usd=50_000 * 10**18, discount=50_000)],
            id="funding-fee-tiers",
        ),
        pytest.param(
            lambda client: client.get_rebalancing_reward_haircuts(),
            "rebalancing-reward-haircuts",
            {"global": 100_000, "per_asset": {"3": 0}},
            RewardHaircuts.model_validate({"global": 100_000, "per_asset": {3: 0}}),
            id="rebalancing-reward-haircuts",
        ),
    ),
)
def test_get_settings_path_and_value(
    clearing_engine_client, mock_ce_get, get_setting, path, response, expected
):
    mock_ce_get.return_value = response

    assert asyncio.run(get_setting(clearing_engine_client)) == expected
    mock_ce_get.assert_awaited_once_with(path)


@pytest.mark.parametrize(
    ("get_setting", "path", "response", "expected"),
    (
        pytest.param(
            lambda client, user: client.cross_venue.get_venue_limit(5, user),
            "xm/venue-limit/5/{user}",
            {"limit": f"{250 * 10**18}"},
            250 * 10**18,
            id="venue-limit",
        ),
        pytest.param(
            lambda client, user: client.cross_venue.is_xm_user_allowed(XmVenueClass.CEX, 5, user),
            "xm/user-allowlist/cex/5/{user}",
            {"allowed": True},
            True,
            id="xm-user-allowlist",
        ),
    ),
)
def test_get_venue_limit_and_is_xm_user_allowed(
    clearing_engine_client, mock_ce_get, control_user, get_setting, path, response, expected
):
    mock_ce_get.return_value = response
    user = control_user.public_key

    assert asyncio.run(get_setting(clearing_engine_client, user)) == expected
    mock_ce_get.assert_awaited_once_with(path.format(user=user))
