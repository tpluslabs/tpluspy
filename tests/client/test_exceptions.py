"""Tests for the structured OMS error handling."""

import json

import httpx
import pytest

from tplus.exceptions import (
    AssetDecimalsUnavailable,
    AuthError,
    NotFoundError,
    OmsError,
    OrderRejected,
    RateLimitError,
    ServerError,
    SignerRegistryUnavailable,
    from_error_body,
    is_session_rejected,
)

# ---------------------------------------------------------------------------
# from_error_body classification tests
# ---------------------------------------------------------------------------


class TestFromErrorBody:
    def test_insufficient_margin(self):
        body = {
            "code": "INSUFFICIENT_MARGIN",
            "message": "Insufficient margin for order",
            "details": {"order_id": "abc123"},
            "retryable": False,
        }
        exc = from_error_body(body, 400)
        assert isinstance(exc, OrderRejected)
        assert exc.code == "INSUFFICIENT_MARGIN"
        assert exc.order_id == "abc123"
        assert exc.retryable is False
        assert exc.status_code == 400

    def test_invalid_order(self):
        exc = from_error_body({"code": "INVALID_ORDER", "message": "bad"}, 400)
        assert isinstance(exc, OrderRejected)

    @pytest.mark.parametrize(
        "code",
        (
            "INVALID_SETTLEMENT_REQUEST",
            "SPOT_TRADE_REQUIRED",
            "TRIGGER_NOT_ALLOWED",
        ),
    )
    def test_sync_taker_validation_codes_are_order_rejections(self, code):
        exc = from_error_body({"code": code, "message": "bad"}, 400)
        assert isinstance(exc, OrderRejected)
        assert exc.code == code

    @pytest.mark.parametrize(
        "code",
        (
            "MARKET_WARMING_UP",
            "MARKET_DEGRADED",
            "MARKET_CIRCUIT_BREAKER",
        ),
    )
    def test_price_state_codes_are_retryable_order_rejections(self, code):
        body = {"code": code, "message": "not now", "retryable": True}
        exc = from_error_body(body, 503)
        assert isinstance(exc, OrderRejected)
        assert exc.code == code
        assert exc.retryable is True

    def test_unauthorized(self):
        exc = from_error_body({"code": "UNAUTHORIZED", "message": "no"}, 401)
        assert isinstance(exc, AuthError)
        assert exc.status_code == 401

    def test_market_not_found_is_not_found(self):
        # MDS emits this for unknown markets via the shared error envelope.
        exc = from_error_body({"code": "MARKET_NOT_FOUND", "message": "Market not found"}, 404)
        assert isinstance(exc, NotFoundError)
        assert exc.code == "MARKET_NOT_FOUND"

    def test_rate_limited_is_rate_limit_error(self):
        exc = from_error_body({"code": "RATE_LIMITED", "message": "slow down"}, 429)
        assert isinstance(exc, RateLimitError)

    def test_envelope_tolerates_trace_and_span_ids(self):
        body = {"code": "USER_NOT_FOUND", "message": "no user", "trace_id": "a", "span_id": "b"}
        exc = from_error_body(body, 404)
        assert isinstance(exc, NotFoundError)
        assert exc.code == "USER_NOT_FOUND"

    def test_invalid_signature(self):
        exc = from_error_body({"code": "INVALID_SIGNATURE", "message": "bad sig"}, 401)
        assert isinstance(exc, AuthError)

    def test_signer_prefix(self):
        exc = from_error_body({"code": "SIGNER_MISMATCH", "message": "wrong"}, 403)
        assert isinstance(exc, AuthError)

    def test_nonce_prefix(self):
        exc = from_error_body({"code": "NONCE_EXPIRED", "message": "old"}, 401)
        assert isinstance(exc, AuthError)

    def test_signer_registry_unavailable(self):
        exc = from_error_body(
            {
                "code": "SIGNER_REGISTRY_UNAVAILABLE",
                "message": "no signer registry here",
                "retryable": False,
            },
            503,
        )
        assert isinstance(exc, SignerRegistryUnavailable)
        assert exc.retryable is False

    def test_signer_registry_unavailable_is_catchable_as_auth_error(self):
        exc = from_error_body({"code": "SIGNER_REGISTRY_UNAVAILABLE", "message": "no"}, 503)
        assert isinstance(exc, AuthError)

    def test_asset_decimals_unavailable_is_catchable_as_server_error(self):
        exc = from_error_body({"code": "ASSET_DECIMALS_UNAVAILABLE", "message": "not yet"}, 503)
        assert isinstance(exc, AssetDecimalsUnavailable)
        assert isinstance(exc, ServerError)

    def test_rate_limited(self):
        exc = from_error_body({"code": "RATE_LIMITED", "message": "slow down"}, 429)
        assert isinstance(exc, RateLimitError)

    def test_not_found_suffix(self):
        exc = from_error_body({"code": "ORDERS_NOT_FOUND", "message": "none"}, 404)
        assert isinstance(exc, NotFoundError)

    def test_user_not_found(self):
        exc = from_error_body({"code": "USER_NOT_FOUND", "message": "gone"}, 404)
        assert isinstance(exc, NotFoundError)

    def test_internal_error(self):
        exc = from_error_body({"code": "INTERNAL_ERROR", "message": "oops"}, 500)
        assert isinstance(exc, ServerError)

    def test_ce_communication_error(self):
        exc = from_error_body({"code": "CE_COMMUNICATION_ERROR", "message": "down"}, 502)
        assert isinstance(exc, ServerError)

    def test_timeout_code(self):
        exc = from_error_body({"code": "TIMEOUT", "message": "slow"}, 504)
        assert isinstance(exc, ServerError)

    def test_unknown_code_5xx_fallback(self):
        exc = from_error_body({"code": "SOMETHING_WEIRD", "message": "huh"}, 503)
        assert isinstance(exc, ServerError)

    def test_unknown_code_429_fallback(self):
        exc = from_error_body({"code": "SOMETHING_WEIRD", "message": "huh"}, 429)
        assert isinstance(exc, RateLimitError)

    def test_unknown_code_401_fallback(self):
        exc = from_error_body({"code": "SOMETHING_WEIRD", "message": "huh"}, 401)
        assert isinstance(exc, AuthError)

    def test_unknown_code_404_fallback(self):
        exc = from_error_body({"code": "SOMETHING_WEIRD", "message": "huh"}, 404)
        assert isinstance(exc, NotFoundError)

    def test_truly_unknown_falls_to_base(self):
        exc = from_error_body({"code": "SOMETHING_WEIRD", "message": "huh"}, 400)
        assert type(exc) is OmsError

    def test_details_none(self):
        exc = from_error_body({"code": "INSUFFICIENT_MARGIN", "message": "no margin"}, 400)
        assert isinstance(exc, OrderRejected)
        assert exc.order_id is None

    def test_retryable_field(self):
        exc = from_error_body(
            {"code": "CE_COMMUNICATION_ERROR", "message": "retry", "retryable": True},
            502,
        )
        assert exc.retryable is True


# ---------------------------------------------------------------------------
# raise_for_status_with_body tests
# ---------------------------------------------------------------------------


class TestRaiseForStatusWithBody:
    def test_success_does_not_raise(self):
        from tplus.client.base import raise_for_status_with_body

        resp = httpx.Response(200, request=httpx.Request("GET", "http://x"), text="{}")
        raise_for_status_with_body(resp)  # should not raise

    def test_structured_error_raises_oms_error(self):
        from tplus.client.base import raise_for_status_with_body

        body = json.dumps(
            {
                "error": {
                    "code": "INSUFFICIENT_MARGIN",
                    "message": "Insufficient margin for order",
                    "details": {"order_id": "abc"},
                    "retryable": False,
                }
            }
        )
        resp = httpx.Response(400, request=httpx.Request("POST", "http://x"), text=body)
        with pytest.raises(OrderRejected) as exc_info:
            raise_for_status_with_body(resp)
        assert exc_info.value.code == "INSUFFICIENT_MARGIN"
        assert exc_info.value.order_id == "abc"

    def test_unstructured_error_raises_http_status_error(self):
        from tplus.client.base import raise_for_status_with_body

        resp = httpx.Response(
            500, request=httpx.Request("GET", "http://x"), text="Internal Server Error"
        )
        with pytest.raises(httpx.HTTPStatusError):
            raise_for_status_with_body(resp)

    def test_non_dict_json_falls_back(self):
        from tplus.client.base import raise_for_status_with_body

        resp = httpx.Response(404, request=httpx.Request("GET", "http://x"), text="[]")
        with pytest.raises(httpx.HTTPStatusError):
            raise_for_status_with_body(resp)

    def test_error_key_not_dict_falls_back(self):
        from tplus.client.base import raise_for_status_with_body

        resp = httpx.Response(
            400, request=httpx.Request("GET", "http://x"), text='{"error": "just a string"}'
        )
        with pytest.raises(httpx.HTTPStatusError):
            raise_for_status_with_body(resp)


# ---------------------------------------------------------------------------
# OmsError hierarchy tests
# ---------------------------------------------------------------------------


class TestOmsErrorHierarchy:
    def test_order_rejected_is_oms_error(self):
        assert issubclass(OrderRejected, OmsError)

    def test_auth_error_is_oms_error(self):
        assert issubclass(AuthError, OmsError)

    def test_rate_limit_error_is_oms_error(self):
        assert issubclass(RateLimitError, OmsError)

    def test_not_found_error_is_oms_error(self):
        assert issubclass(NotFoundError, OmsError)

    def test_server_error_is_oms_error(self):
        assert issubclass(ServerError, OmsError)

    def test_str_format(self):
        exc = OmsError(code="TEST", message="test msg", status_code=400)
        assert str(exc) == "[TEST] test msg"

    def test_catching_base_catches_subclass(self):
        exc = OrderRejected(
            code="INSUFFICIENT_MARGIN",
            message="no",
            status_code=400,
            details={"order_id": "x"},
        )
        with pytest.raises(OmsError):
            raise exc


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (401, {"error": {"code": "UNAUTHORIZED"}}, True),
        (
            401,
            {"error": {"code": "GATEWAY_ROUTE_CHANGED", "details": {"request_executed": False}}},
            True,
        ),
        # The gateway does not say the request was left unexecuted.
        (
            401,
            {"error": {"code": "GATEWAY_ROUTE_CHANGED", "details": {"request_executed": True}}},
            False,
        ),
        (401, {"error": {"code": "GATEWAY_ROUTE_CHANGED"}}, False),
        # About the request's own signature, not the session.
        (401, {"error": {"code": "INVALID_SIGNATURE"}}, False),
        (401, {"error": "expired"}, False),
        (401, None, False),
        # A missing permission, whatever the code.
        (403, {"error": {"code": "UNAUTHORIZED"}}, False),
        (403, {"error": {"code": "WRONG_AUTHORIZATION"}}, False),
    ],
)
def test_is_session_rejected(status, body, expected):
    if body is None:
        response = httpx.Response(status, text="refused")
    else:
        response = httpx.Response(status, json=body)

    assert is_session_rejected(response) is expected
