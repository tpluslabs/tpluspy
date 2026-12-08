import asyncio
import importlib.util
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest

from tplus.utils.user import EvmDelegatedUser, User, UserManager
from tplus.utils.user.evm import derive_legacy_signer_key, recover_signer_key
from tplus.utils.user.model import sign_master_key_message

SCRIPTS = Path(__file__).resolve().parents[1] / ".claude/skills/onboard/scripts"
WALLET_ACCOUNT = "cd" * 32
OTHER_ACCOUNT = "ef" * 32


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def onboard():
    return load_script("onboard")


@pytest.fixture
def sandbox(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    manager = UserManager()
    monkeypatch.setattr("tplus.utils.user.user_manager", manager)
    monkeypatch.setattr("tplus.client.base.user_manager", manager)
    for name in (
        "TPLUS_PRIVATE_KEY",
        "TPLUS_API_BASE_URL",
        "TPLUS_MARKET_DATA_BASE_URL",
        "TPLUS_PASSWORD",
    ):
        monkeypatch.delenv(name, raising=False)
    return tmp_path


@pytest.fixture
def run_onboard(onboard, sandbox, monkeypatch, capsys, eth_account):
    def run(accounts_by_key, known_users, *flags, failure=None):
        requests = []

        def handler(request):
            requests.append(request)
            path = request.url.path
            if failure and failure[0] == path:
                return httpx.Response(
                    failure[1], json={"error": {"code": failure[2], "message": "Unavailable"}}
                )
            if path == "/multisig/signers":
                signer = bytes(json.loads(request.read())["Secp256k1"])
                return httpx.Response(200, json=accounts_by_key.get(signer, []))
            if "/nonce/" in path:
                if path.rsplit("/", 1)[1] not in known_users:
                    return httpx.Response(
                        404, json={"error": {"code": "USER_NOT_FOUND", "message": "Unknown user"}}
                    )
                return httpx.Response(200, json={"value": "123"})
            if path in ("/auth", "/market-data/auth"):
                return httpx.Response(200, json={"token": "test-session", "expiry_ns": 2**63 - 1})
            if path.startswith("/multisig/config/"):
                return httpx.Response(
                    200,
                    json={
                        "master_weight": 1,
                        "thresholds": {"low": 1, "medium": 2, "high": 3},
                        "signers": [],
                    },
                )
            if path.startswith(("/inventory/user/", "/solvency/user/")):
                return httpx.Response(200, json={"accounts": {}})
            if path.startswith("/margin/user/"):
                return httpx.Response(
                    503, json={"error": {"code": "WARMING_UP", "message": "Not ready"}}
                )
            if path.startswith("/trades/user/"):
                return httpx.Response(
                    200, json={"trades": [], "has_next_page": True, "next_page": 1}
                )
            key = (
                "markets"
                if path == "/markets"
                else "positions"
                if path.startswith("/positions/")
                else "orders"
            )
            assert path == "/markets" or path.startswith(("/positions/", "/orders/user/")), path
            if key == "orders":
                assert request.url.params["open_only"] == "true"
            page = int(request.url.params.get("page", 0))
            return httpx.Response(
                200,
                json={
                    key: [],
                    f"total_{key}": 0,
                    "page": page,
                    "limit": 1000,
                    "total_pages": 2,
                    "cursor_size": 0,
                    "has_next_page": page == 0,
                    "next_page": 1 if page == 0 else None,
                },
            )

        def client(settings):
            return httpx.AsyncClient(
                base_url=settings.base_url, transport=httpx.MockTransport(handler)
            )

        monkeypatch.setattr("tplus.client.base.create_httpx_client", client)
        env_file = sandbox / ".env"
        env_file.write_text(
            "TPLUS_API_BASE_URL=https://oms.test\nTPLUS_PRIVATE_KEY=" + eth_account.key.hex() + "\n"
        )
        before = env_file.read_text()
        monkeypatch.setattr(sys, "argv", ["onboard.py", "--env-file", str(env_file), *flags])
        exit_code = 0
        try:
            asyncio.run(onboard.main())
        except SystemExit as err:
            assert isinstance(err.code, int)
            exit_code = err.code
        output = capsys.readouterr().out
        assert eth_account.key.hex() not in output
        result = json.loads(output.split(onboard.RESULT_MARKER)[1])
        return result, exit_code, requests, before, env_file.read_text()

    return run


@pytest.mark.parametrize("legacy", [False, True])
def test_wallet_accounts_use_resolved_identity_and_mds(run_onboard, eth_account, legacy):
    signature = sign_master_key_message(eth_account)
    key = derive_legacy_signer_key(signature) if legacy else recover_signer_key(signature)
    result, code, requests, _, _ = run_onboard({key: [WALLET_ACCOUNT]}, {WALLET_ACCOUNT})
    assert code == 0
    assert result["status"] == "existing_account"
    assert result["account_mode"] == "evm_delegated"
    assert result["tplus_public_key"] == WALLET_ACCOUNT
    assert result["tplus_public_key"] != result["derived_tplus_public_key"]
    assert result["account"]["recent_trades"]["next_page"] == 1
    assert "error" in result["account"]["margin"]
    assert result["account"]["open_orders"] == []
    assert result["account"]["markets"] == []
    assert result["account"]["positions"] == []
    assert any(
        r.url.host == "mds.test" and r.url.path == f"/trades/user/{WALLET_ACCOUNT}"
        for r in requests
    )
    auth_payloads = [json.loads(r.read()) for r in requests if r.url.path == "/auth"]
    assert auth_payloads
    assert all(p["user_id"] == WALLET_ACCOUNT and p["additional_signers"] for p in auth_payloads)
    assert len([r for r in requests if r.url.path.startswith("/orders/user/")]) == 2


def test_plain_deposit_account_is_found_without_additional_signer(run_onboard, eth_user):
    result, code, _, _, _ = run_onboard({}, {eth_user.public_key})
    assert code == 0
    assert result["status"] == "existing_account"
    assert result["account_mode"] == "derived_master"


def test_new_identity_only_after_definitive_absence(run_onboard):
    result, code, _, before, after = run_onboard({}, set())
    assert code == 0
    assert result["status"] == "no_account"
    assert after.startswith(before)
    assert f"TPLUS_PUBLIC_KEY={result['tplus_public_key']}" in after


@pytest.mark.parametrize(
    "failure_path,status,error",
    [
        ("/multisig/signers", 503, "WARMING_UP"),
        ("nonce", 503, "WARMING_UP"),
        ("nonce", 404, "NOT_FOUND"),
    ],
)
def test_failed_lookup_never_becomes_new_account(
    run_onboard, eth_user, failure_path, status, error
):
    path = f"/nonce/{eth_user.public_key}" if failure_path == "nonce" else failure_path
    result, code, _, before, after = run_onboard({}, set(), failure=(path, status, error))
    assert code == 5
    assert result["status"] == "lookup_failed"
    assert before == after


def test_multiple_wallet_accounts_require_explicit_selection(run_onboard, eth_account):
    key = recover_signer_key(sign_master_key_message(eth_account))
    accounts = {key: [WALLET_ACCOUNT, OTHER_ACCOUNT]}
    result, code, _, before, after = run_onboard(accounts, {WALLET_ACCOUNT, OTHER_ACCOUNT})
    assert code == 5
    assert result["status"] == "lookup_failed"
    assert WALLET_ACCOUNT in result["error"] and OTHER_ACCOUNT in result["error"]
    assert before == after
    result, code, _, _, _ = run_onboard(
        accounts, {WALLET_ACCOUNT, OTHER_ACCOUNT}, "--account-public-key", OTHER_ACCOUNT
    )
    assert code == 0
    assert result["tplus_public_key"] == OTHER_ACCOUNT


def test_explicit_unknown_account_does_not_fall_back_to_derived(run_onboard):
    result, code, _, before, after = run_onboard({}, set(), "--account-public-key", OTHER_ACCOUNT)
    assert code == 5
    assert result["status"] == "lookup_failed"
    assert before == after


def test_gateway_uses_mds_auth_namespace(run_onboard, eth_user):
    result, code, requests, _, _ = run_onboard({}, {eth_user.public_key}, "--gateway")
    assert code == 0
    assert result["account"]["recent_trades"]["trades"] == []
    assert {r.url.host for r in requests} == {"oms.test"}
    assert any(r.url.path == "/market-data/auth" for r in requests)


def test_local_master_keeps_selected_identity(run_onboard, monkeypatch):
    monkeypatch.setenv("TPLUS_PASSWORD", "test-password")
    user = UserManager().generate("mm-trader")
    result, code, requests, _, _ = run_onboard(
        {}, {user.public_key}, "--tplus-account", "mm-trader"
    )
    assert code == 0
    assert result["tplus_public_key"] == user.public_key
    assert result["account_mode"] == "local_master"
    assert not any(r.url.path == "/multisig/signers" for r in requests)


def test_cli_import_never_exports_a_delegated_identity(onboard, sandbox, eth_account):
    with pytest.raises(ValueError, match="additional signer"):
        onboard.register_cli_account(EvmDelegatedUser(WALLET_ACCOUNT, eth_account), "onboard")
    assert list(UserManager().usernames) == []


def test_cli_import_checks_alias_identity(onboard, sandbox, monkeypatch):
    monkeypatch.setenv("TPLUS_PASSWORD", "test-password")
    user = User()
    assert onboard.register_cli_account(user, "onboard") == "onboard"
    assert onboard.register_cli_account(user, "onboard") == "onboard"
    with pytest.raises(ValueError, match="different user"):
        onboard.register_cli_account(User(), "onboard")
    assert UserManager().load("onboard").public_key == user.public_key


def test_cli_import_reports_password_requirement(onboard, sandbox, monkeypatch):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    with pytest.raises(ValueError, match="own terminal"):
        onboard.register_cli_account(User(), "onboard")
    assert list(UserManager().usernames) == []


@pytest.fixture
def create_account(monkeypatch):
    monkeypatch.setitem(sys.modules, "web3", MagicMock())
    return load_script("create_account")


def test_new_deposit_registers_current_wallet_signer(create_account, eth_account, eth_user):
    identity = create_account.derive_identity(eth_account.key.hex())
    signature = sign_master_key_message(eth_account)
    assert identity["tplus_public_key"] == eth_user.public_key
    assert identity["secp_public_key"] == recover_signer_key(signature)
    assert identity["secp_public_key"] != derive_legacy_signer_key(signature)
    signable, onchain = create_account.build_signer_config(identity["secp_public_key_hex"])
    assert bytes(signable[0]["key"]) == identity["secp_public_key"][1:]
    assert onchain[0][0] == identity["secp_public_key"][1:]


@pytest.mark.parametrize("execute", [False, True])
def test_deposit_preserves_local_identity_and_requires_execute(
    create_account, sandbox, monkeypatch, eth_account, execute
):
    user = UserManager().generate("mm-trader", password="test-password")
    if execute:
        monkeypatch.setenv("TPLUS_PASSWORD", "test-password")
    monkeypatch.setattr(
        "tplus.utils.user.manager.getpass", lambda _: pytest.fail("Unexpected password prompt")
    )
    env_file = sandbox / ".env"
    env_file.write_text(
        "TPLUS_API_BASE_URL=https://oms.test\nTPLUS_PRIVATE_KEY=" + eth_account.key.hex()
    )
    token_address = "0x" + "33" * 20
    vault_address = "0x" + "22" * 20
    monkeypatch.setattr(
        create_account, "registry_addresses", lambda base, chain, token: (vault_address, token)
    )
    vault, token = MagicMock(), MagicMock()
    vault.functions.depositCounts.return_value.call.return_value = 0
    vault.functions.canDeposit.return_value.call.return_value = True
    token.functions.decimals.return_value.call.return_value = 6
    token.functions.symbol.return_value.call.return_value = "USDC"
    token.functions.balanceOf.return_value.call.return_value = 20_000_000
    token.functions.allowance.return_value.call.return_value = 0
    chain = create_account.Web3.return_value
    chain.eth.chain_id = 42161
    chain.eth.get_balance.return_value = 1_000_000_000_000_000
    chain.eth.contract.side_effect = [vault, token]
    send = MagicMock(return_value="0xtransaction")
    monkeypatch.setattr(create_account, "sign_and_send", send)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "create_account.py",
            "--env-file",
            str(env_file),
            "--tplus-account",
            "mm-trader",
            "--token",
            token_address,
            "--amount",
            "12.5",
            *(["--execute"] if execute else []),
        ],
    )
    create_account.main()
    vault.functions.depositCounts.assert_any_call(bytes.fromhex(user.public_key))
    assert send.call_count == (2 if execute else 0)
    if execute:
        deposit_args = vault.functions.deposit.call_args.args
        assert deposit_args[0] == bytes.fromhex(user.public_key)
        assert deposit_args[1] == token_address
        assert deposit_args[2] == 12_500_000
        assert deposit_args[7][0][0] == recover_signer_key(sign_master_key_message(eth_account))[1:]
    else:
        vault.functions.deposit.assert_not_called()
        token.functions.approve.assert_not_called()
