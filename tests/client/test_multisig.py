import json
from typing import Any

import pytest

from tplus.client.orderbook import OrderBookClient
from tplus.model.types import U64_MAX
from tplus.types import UserType
from tplus.utils.user import DelegatedUser, User


@pytest.mark.anyio
async def test_get_multisig_config_fetches_authenticated_user(
    build_oms_client, mock_oms, auth_token
):
    user = User()
    expected = {
        "master_weight": 2,
        "signers": [],
        "thresholds": {"low": 1, "medium": 1, "high": 2},
    }
    oms = mock_oms.with_multisig_config(user, expected)
    client = build_oms_client(oms, user)

    assert await client.get_multisig_config() == expected
    (nonce_request,) = oms.nonce_requests(user)
    (auth_request,) = oms.auth_requests()
    (config_request,) = oms.multisig_config_requests(user)
    assert oms.requests == [nonce_request, auth_request, config_request]
    assert config_request.headers["Authorization"] == f"Bearer {auth_token}"
    assert config_request.headers["User-Id"] == user.public_key

    await client.close()


@pytest.mark.anyio
async def test_get_multisig_config_returns_default_when_not_stored():
    user = User()

    class DummyClient(OrderBookClient):
        async def _request(
            self,
            method: str,
            endpoint: str,
            json_data: dict[str, Any] | None = None,
            params: dict[str, Any] | None = None,
            *,
            requires_auth: bool = True,
            user: UserType | None = None,
            headers: dict[str, str] | None = None,
            request_timeout: float | None = None,
        ) -> dict[str, Any]:
            _ = method, endpoint, json_data, params, requires_auth, user, headers, request_timeout
            from tplus.exceptions import NotFoundError

            raise NotFoundError(
                code="MULTISIG_CONFIG_NOT_FOUND",
                message="Multisig config not found",
                status_code=404,
            )

    client = DummyClient("http://example.com", default_user=user)

    assert await client.get_multisig_config() == {
        "master_weight": 1,
        "signers": [],
        "thresholds": {"low": 1, "medium": 1, "high": 1},
    }

    await client.close()


@pytest.mark.anyio
async def test_add_multisig_signer_authenticates_before_fetching_request_nonce(
    build_oms_client, mock_oms, auth_token
):
    user = User()
    signer = User()
    oms = mock_oms.with_added_multisig_signer().with_nonces(
        {"value": "auth-nonce"}, {"value": "request-nonce", "ce_nonce": 7}
    )
    client = build_oms_client(oms, user)

    assert await client.add_multisig_signer(signer) == {"added": True}
    auth_nonce_request, request_nonce_request = oms.nonce_requests(user)
    (auth_request,) = oms.auth_requests()
    (add_request,) = oms.add_signer_requests()
    assert oms.requests == [auth_nonce_request, auth_request, request_nonce_request, add_request]
    assert request_nonce_request.headers["Authorization"] == f"Bearer {auth_token}"
    assert add_request.headers["Authorization"] == f"Bearer {auth_token}"
    add_payload = json.loads(add_request.content)
    assert add_payload["inner"] == {
        "user": user.public_key,
        "oms_nonce": "request-nonce",
        "ce_nonce": 7,
        "signer": {"Ed25519": signer.public_key_vec},
        "weight": 1,
        "session_duration_ns": U64_MAX,
    }
    assert add_payload["additional_signers"] == []
    user.vk.verify(
        bytes(add_payload["signature"]),
        json.dumps(add_payload["inner"], separators=(",", ":")).encode(),
    )

    await client.close()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "max_multisig_permission_level", [None, "read_only", "low", "medium", "high"]
)
async def test_add_multisig_signer_signs_max_multisig_permission_level_only_when_given(
    build_oms_client, max_multisig_permission_level, mock_oms
):
    user = User()
    signer = User()
    oms = mock_oms.with_added_multisig_signer().with_nonces({"value": "nonce", "ce_nonce": 7})
    client = build_oms_client(oms, user)

    kwargs = (
        {}
        if max_multisig_permission_level is None
        else {"max_multisig_permission_level": max_multisig_permission_level}
    )
    assert await client.add_multisig_signer(signer, **kwargs) == {"added": True}
    (add_request,) = oms.add_signer_requests()
    add_payload = json.loads(add_request.content)

    expected_inner: dict[str, Any] = {
        "user": user.public_key,
        "oms_nonce": "nonce",
        "ce_nonce": 7,
        "signer": {"Ed25519": signer.public_key_vec},
        "weight": 1,
        "session_duration_ns": U64_MAX,
    }
    if max_multisig_permission_level is not None:
        expected_inner["max_multisig_permission_level"] = max_multisig_permission_level
    assert add_payload["inner"] == expected_inner
    # The clearing engine verifies against the fields in declaration order,
    # with the level last.
    assert list(add_payload["inner"]) == list(expected_inner)
    user.vk.verify(
        bytes(add_payload["signature"]),
        json.dumps(add_payload["inner"], separators=(",", ":")).encode(),
    )

    await client.close()


@pytest.mark.anyio
async def test_add_multisig_signer_supports_delegated_authorizer(build_oms_client, mock_oms):
    account = User()
    credential = User()
    delegated = DelegatedUser(account.public_key, credential)
    signer = User()
    oms = mock_oms.with_added_multisig_signer().with_nonces(
        {"value": "auth-nonce"}, {"value": "request-nonce", "ce_nonce": 8}
    )
    client = build_oms_client(oms, delegated)

    assert await client.add_multisig_signer(signer) == {"added": True}
    (auth_request,) = oms.auth_requests()
    (add_request,) = oms.add_signer_requests()
    auth_payload = json.loads(auth_request.content)
    add_payload = json.loads(add_request.content)
    assert auth_payload["user_id"] == account.public_key
    assert auth_payload["signature"] == []
    assert add_payload["inner"]["user"] == account.public_key
    assert add_payload["inner"]["signer"] == {"Ed25519": signer.public_key_vec}
    assert add_payload["signature"] == []
    assert add_payload["additional_signers"][0]["signer"] == {"Ed25519": credential.public_key_vec}
    credential.vk.verify(
        bytes(add_payload["additional_signers"][0]["signature"]),
        json.dumps(add_payload["inner"], separators=(",", ":")).encode(),
    )

    await client.close()


@pytest.mark.anyio
async def test_add_multisig_signer_rejects_delegated_signer():
    user = User()
    delegated_signer = DelegatedUser(User().public_key, User())
    client = OrderBookClient(default_user=user)

    with pytest.raises(ValueError, match="signer must be a master-key User"):
        await client.add_multisig_signer(delegated_signer)

    await client.close()


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"weight": 0}, "weight must be greater than zero"),
        ({"weight": -1}, "weight must be greater than zero"),
        ({"session_duration_ns": -1}, "session_duration_ns must be between"),
        ({"session_duration_ns": 0}, "session_duration_ns must be between"),
        ({"session_duration_ns": U64_MAX + 1}, "session_duration_ns must be between"),
        ({"max_multisig_permission_level": "Low"}, "max_multisig_permission_level must be one of"),
        (
            {"max_multisig_permission_level": "admin"},
            "max_multisig_permission_level must be one of",
        ),
    ],
)
async def test_add_multisig_signer_validates_config(kwargs, message):
    client = OrderBookClient(default_user=User())

    with pytest.raises(ValueError, match=message):
        await client.add_multisig_signer(User(), **kwargs)

    await client.close()
