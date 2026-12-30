import asyncio
import json
from contextlib import suppress
from importlib.util import find_spec
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from eth_pydantic_types import HexBytes

from tests.conftest import SEPOLIA_CHAIN_ID, USD_TOKEN
from tplus.client.oms.assetregistry import AssetRegistryClient
from tplus.client.withdrawal import WithdrawalClient
from tplus.evm.backends.base import EVMBackend
from tplus.evm.contracts import DepositVault
from tplus.evm.exceptions import ContractLogicError
from tplus.evm.managers.withdraw import (
    SEEDED_DECIMALS_CACHE,
    WithdrawalInfo,
    WithdrawalManager,
)
from tplus.exceptions import InvalidPollInterval, OmsError
from tplus.logger import get_logger
from tplus.model.approval import InnerApproval, WithdrawalApproval
from tplus.model.asset_identifier import Address32, AssetAddress, AssetIdentifier
from tplus.model.conversion import ConversionInfo
from tplus.model.types import ChainID, UserPublicKey
from tplus.model.user_event import WithdrawalSignatureAvailable
from tplus.model.withdrawal import (
    QueuedWithdrawal,
    WithdrawalApproved,
    WithdrawalAwaitingSignature,
    WithdrawalStatus,
)
from tplus.utils.amount import Amount
from tplus.utils.user import User
from tplus.utils.user.model import EvmAccount

CHAIN_ID = ChainID.evm(SEPOLIA_CHAIN_ID)
USDC = AssetAddress.from_evm_address(AssetIdentifier(USD_TOKEN).evm_address, CHAIN_ID)
MAINNET_USDC = AssetAddress.from_evm_address(AssetIdentifier(USD_TOKEN).evm_address, ChainID.evm(1))
CHAIN_SECS = 1_700_000_000
WITHDRAWER = UserPublicKey("ab" * 32)
TARGET = Address32("1111111111111111111111111111111111111111000000000000000000000000")
ONE_THOUSAND_INVENTORY = 1_000 * 10**18
ONE_THOUSAND_USDC = 1_000 * 10**6


@pytest.fixture
def anyio_backend():
    # WithdrawalManager and its websocket fixtures use asyncio tasks and queues.
    return "asyncio"


def _build_manager(decimals: int = 6) -> WithdrawalManager:
    """
    Build a manager whose collaborators are ``spec_set`` mocks, so a call to a method the
    real class does not define fails here rather than at runtime against a live service.
    """
    manager = WithdrawalManager.__new__(WithdrawalManager)
    manager.default_user = User()
    manager.account = MagicMock(spec_set=EvmAccount)
    manager.chain_id = CHAIN_ID
    manager.logger = get_logger()

    manager._decimals_cache = dict(SEEDED_DECIMALS_CACHE)

    manager._resolved_backend = MagicMock(spec_set=EVMBackend)
    manager._resolved_backend.latest_timestamp = CHAIN_SECS

    manager.vault = MagicMock(spec_set=DepositVault)
    manager.vault.get_withdrawal_count.return_value = 4
    manager.vault.get_withdrawal_quorum.return_value = 1

    manager.withdrawals = MagicMock(spec_set=WithdrawalClient)
    manager.withdrawals.init_withdrawal.return_value = None

    manager.registry_client = MagicMock(spec_set=AssetRegistryClient)
    manager.registry_client.get_asset_decimals.side_effect = lambda assets: {
        str(asset): decimals for asset in assets
    }
    return manager


@pytest.fixture
def manager():
    return _build_manager()


def _signed_request(manager: WithdrawalManager):
    return manager.withdrawals.init_withdrawal.await_args.args[0]


@pytest.mark.anyio
async def test_init_withdrawal_amount_with_decimals(manager):
    amount = Amount(amount=ONE_THOUSAND_USDC, decimals=6)

    info = await manager.init_withdrawal(USDC, amount, target=TARGET, nonce=4)

    assert _signed_request(manager).inner.amount == ONE_THOUSAND_INVENTORY
    assert info.amount == ONE_THOUSAND_INVENTORY


@pytest.mark.anyio
async def test_get_asset_decimals_caches_by_asset_key(manager):
    await manager.get_asset_decimals(USDC)
    await manager.get_asset_decimals(USDC)

    # The CE keys its decimals response by "<address>@<chain>".
    assert manager.registry_client.get_asset_decimals.await_args.args[0] == [USDC]
    assert manager.registry_client.get_asset_decimals.await_count == 1


@pytest.mark.anyio
async def test_get_asset_decimals_falls_back_when_absent(manager):
    manager.registry_client.get_asset_decimals.side_effect = lambda assets: {}
    manager.get_erc20_decimals = MagicMock(return_value=6)

    assert await manager.get_asset_decimals(USDC) == 6
    manager.get_erc20_decimals.assert_called_once_with(USDC)


@pytest.mark.anyio
async def test_get_asset_decimals_falls_back_when_registry_errors(manager):
    manager.registry_client.get_asset_decimals.side_effect = httpx.ConnectError("no route")
    manager.get_erc20_decimals = MagicMock(return_value=6)

    assert await manager.get_asset_decimals(USDC) == 6


@pytest.mark.anyio
async def test_get_asset_decimals_caches_fallback_result(manager):
    manager.registry_client.get_asset_decimals.side_effect = httpx.ConnectError("no route")
    manager.get_erc20_decimals = MagicMock(return_value=6)

    await manager.get_asset_decimals(USDC)
    await manager.get_asset_decimals(USDC)

    manager.get_erc20_decimals.assert_called_once()


@pytest.mark.anyio
async def test_get_asset_decimals_uses_seeded_cache(manager):
    arbitrum_usdc = AssetAddress.from_evm_address(
        "0xaf88d065e77c8cC2239327C5EDb3A432268e5831", ChainID.evm(42161)
    )

    assert await manager.get_asset_decimals(arbitrum_usdc) == 6
    manager.registry_client.get_asset_decimals.assert_not_awaited()


def test_build_seeded_decimals_cache_keys():
    # Every seed must be keyed the way get_asset_decimals looks assets up, or it never hits.
    assert SEEDED_DECIMALS_CACHE
    for key, decimals in SEEDED_DECIMALS_CACHE.items():
        assert str(AssetAddress.from_str(key)) == key
        assert decimals in (6, 18)


@pytest.mark.skipif(find_spec("ape_tokens") is None, reason="needs the evm-ape extra")
def test_get_erc20_decimals_reads_from_chain(manager, signer, chain):
    # Deploying a token needs Ape's contract fixtures, and its `chain` fixture.
    from ape_tokens.testing import MockERC20

    token = MockERC20.deploy(signer, "U.S. Dollar Coin", "USDC", 6, sender=signer)
    asset = AssetAddress.from_evm_address(token.address, ChainID.from_parts(0, chain.chain_id))
    manager._resolved_backend = None  # the connected chain, not the mock

    assert manager.get_erc20_decimals(asset) == 6


def test_get_erc20_decimals_non_evm_asset(manager):
    solana_asset = AssetAddress.from_str(f"{'ab' * 32}@{ChainID.from_parts(1, 101)}")

    with pytest.raises(ValueError, match="non-EVM"):
        manager.get_erc20_decimals(solana_asset)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "asset",
    (
        pytest.param(
            AssetAddress.from_str(f"{'ab' * 32}@{ChainID.from_parts(1, 101)}"), id="solana"
        ),
        pytest.param(
            AssetAddress.from_evm_address(
                "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913", ChainID.evm(8453)
            ),
            id="another-evm-chain",
        ),
    ),
)
async def test_init_withdrawal_rejects_asset_on_another_chain(manager, asset):
    with pytest.raises(ValueError, match="this manager withdraws on chain"):
        await manager.init_withdrawal(asset, 1)

    manager.vault.get_withdrawal_count.assert_not_called()
    manager.withdrawals.init_withdrawal.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "poll_interval", (pytest.param(0, id="zero"), pytest.param(-1, id="negative"))
)
async def test_init_withdrawal_rejects_non_positive_poll_interval(manager, poll_interval):
    with pytest.raises(InvalidPollInterval) as error:
        await manager.init_withdrawal(
            USDC, 1, nonce=4, then_execute=True, poll_interval=poll_interval
        )

    assert error.value.poll_interval == poll_interval
    manager.withdrawals.init_withdrawal.assert_not_awaited()


@pytest.mark.anyio
async def test_init_withdrawal_raises_failed_quorum_read(manager):
    manager.vault.get_withdrawal_quorum.side_effect = ContractLogicError("execution reverted")
    with pytest.raises(ContractLogicError):
        await manager.init_withdrawal(USDC, 1, target=TARGET, nonce=4, then_execute=True)

    manager.withdrawals.open_ws.assert_not_called()
    manager.withdrawals.init_withdrawal.assert_not_awaited()


@pytest.fixture(scope="session")
def approvals():
    return [_build_approval(expiry_secs=1)]


@pytest.mark.anyio
async def test_init_withdrawal_rejects_non_evm_target(manager):
    target = Address32("11" * 32)

    with pytest.raises(ValueError, match="is not an EVM address"):
        await manager.init_withdrawal(USDC, 1, target=target)

    manager.vault.get_withdrawal_count.assert_not_called()
    manager.withdrawals.init_withdrawal.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize("explicit_target", (False, True), ids=("default", "explicit"))
@pytest.mark.parametrize(
    "root_address",
    (
        pytest.param("0x0A2c84E944f97F4A4f60221E6fb5d5dBAe49C7AA", id="0x0"),
        pytest.param("0x00000000219ab540356cBB839Cbe05303d7705Fa", id="0x00"),
    ),
)
async def test_execute_withdrawal_pays_zero_prefixed_root_account(
    manager, approvals, root_address, explicit_target
):
    manager.account.address = root_address
    target = root_address if explicit_target else None

    info = await manager.init_withdrawal(USDC, ONE_THOUSAND_INVENTORY, target=target, nonce=4)
    await manager.execute_withdrawal(info, approvals, user=manager.default_user)

    _, _, target, _, _, _ = manager.vault.withdraw.call_args.args
    assert target == root_address


@pytest.mark.anyio
async def test_execute_withdrawal_uses_approval_amount(manager, approvals):
    info = WithdrawalInfo(
        asset=USDC,
        amount=ONE_THOUSAND_INVENTORY,
        nonce=4,
        target=TARGET,
        chain_id=CHAIN_ID,
    )

    await manager.execute_withdrawal(info, approvals)

    withdrawal, _, _, _, epoch_hash, _ = manager.vault.withdraw.call_args.args
    assert withdrawal["amount"] == ONE_THOUSAND_USDC
    assert epoch_hash == bytes([3] * 32)
    assert withdrawal["nonce"] == 4


def _approval_row(
    signature_count: int = 1, nonce: int = 4, *, expiry_secs: int = 9_999_999_999
) -> QueuedWithdrawal:
    approvals = [
        _build_approval(signature=bytes([index]), expiry_secs=expiry_secs, nonce=nonce)
        for index in range(signature_count)
    ]
    return _build_queued_row(nonce, WithdrawalApproved(type="approved", approvals=approvals))


def _build_awaiting_row(nonce: int) -> QueuedWithdrawal:
    return _build_queued_row(nonce, WithdrawalAwaitingSignature(type="awaiting_signature"))


def _build_queued_row(
    nonce: int, status: WithdrawalStatus, asset: AssetAddress = USDC
) -> QueuedWithdrawal:
    return QueuedWithdrawal(
        user=WITHDRAWER,
        asset=asset,
        amount=ONE_THOUSAND_INVENTORY,
        nonce=nonce,
        target=TARGET,
        status=status,
    )


def _build_approval(
    signature: bytes = b"\x00", expiry_secs: int = 9_999_999_999, nonce: int = 4
) -> WithdrawalApproval:
    return WithdrawalApproval(
        inner=InnerApproval(nonce=nonce, signature=HexBytes(signature)),
        expiry=expiry_secs,
        chain_id=CHAIN_ID,
        epoch_hash=HexBytes(bytes([3] * 32)),
        amount=ONE_THOUSAND_USDC,
        conversion=ConversionInfo(
            canonical_per_representation=10**18,
            state_id="0x00",
            canonical_amount=ONE_THOUSAND_INVENTORY,
            representation_amount=ONE_THOUSAND_INVENTORY,
            chain_amount=ONE_THOUSAND_USDC,
            representation_remainder=0,
        ),
    )


@pytest.fixture
def status_timeout(make_oms_error):
    return make_oms_error("TIMEOUT", 504, retryable=True)


@pytest.fixture
def withdrawal_signature_available(manager):
    event = WithdrawalSignatureAvailable(
        user=manager.default_user.public_key,
        asset=USDC.address,
        amount="1",
        chain_id=CHAIN_ID,
        withdrawal_nonce=4,
        valid_until_secs=9_999_999_999,
        timestamp_ns=1,
    )
    return json.dumps({type(event).__name__: event.model_dump(mode="json")})


@pytest.fixture
def instant_reconnect(mocker):
    yield_to_loop = asyncio.sleep

    async def skip_delay(_delay):
        await yield_to_loop(0)

    return mocker.patch.object(asyncio, "sleep", side_effect=skip_delay)


class _EventConnection:
    def __init__(self, messages, entered, acknowledge=True):
        self.messages = messages
        self.entered = entered
        self.acknowledge = acknowledge

    async def __aenter__(self):
        self.entered.set()
        return self

    async def __aexit__(self, *_args):
        return False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.acknowledge:
            self.acknowledge = False
            return '{"type": "subscriptions", "channels": ["user_events"], "errors": ""}'
        item = await self.messages.get()
        if item is None:
            raise StopAsyncIteration

        if isinstance(item, Exception):
            raise item

        return item


@pytest.mark.anyio
async def test_withdrawal_signature_available_before_init_response_is_not_lost(
    manager, withdrawal_signature_available
):
    entered = asyncio.Event()
    messages = asyncio.Queue()
    consumed = asyncio.Event()

    class Connection(_EventConnection):
        async def __anext__(self):
            item = await super().__anext__()
            if "WithdrawalSignatureAvailable" in json.loads(item):
                consumed.set()
            return item

    manager.withdrawals.open_ws.return_value = Connection(messages, entered)

    async def init(_request):
        assert entered.is_set(), "init must follow subscription handshake"
        await messages.put(withdrawal_signature_available)
        await consumed.wait()

    manager.withdrawals.init_withdrawal.side_effect = init
    manager.withdrawals.get_withdrawal_status.return_value = [_approval_row()]
    manager.execute_withdrawal = AsyncMock()
    await manager.init_withdrawal(
        USDC, 1, target=TARGET, nonce=4, then_execute=True, poll_timeout=1
    )
    manager.execute_withdrawal.assert_awaited_once()
    assert manager.withdrawals.get_withdrawal_status.await_count == 1


@pytest.mark.anyio
async def test_reconnect_resynchronises_status(manager, instant_reconnect):
    messages = asyncio.Queue()
    entered = asyncio.Event()
    connections = 0

    async def connect(*args, **kwargs):
        nonlocal connections
        connections += 1
        return _EventConnection(messages, entered)

    manager.withdrawals.open_ws.side_effect = connect

    async def status(_user):
        if connections == 1:
            messages.put_nowait(None)
            return []

        return [_approval_row()]

    manager.withdrawals.get_withdrawal_status.side_effect = status
    manager.execute_withdrawal = AsyncMock()
    await manager.init_withdrawal(
        USDC, 1, target=TARGET, nonce=4, then_execute=True, poll_interval=10, poll_timeout=1
    )
    assert connections == 2
    assert manager.withdrawals.get_withdrawal_status.await_count == 2
    manager.execute_withdrawal.assert_awaited_once()


@pytest.mark.anyio
async def test_init_withdrawal_raises_outcome_unknown_without_approval(manager):
    manager.withdrawals.open_ws.return_value = _EventConnection(asyncio.Queue(), asyncio.Event())
    manager.withdrawals.get_withdrawal_status.return_value = []
    with pytest.raises(TimeoutError, match="outcome unknown"):
        await manager.init_withdrawal(
            USDC,
            1,
            target=TARGET,
            nonce=4,
            then_execute=True,
            poll_interval=0.001,
            poll_timeout=0.02,
        )

    manager.vault.withdraw.assert_not_called()


@pytest.mark.anyio
async def test_init_withdrawal_returns_after_executing_when_the_event_stream_dies(manager):
    """The event stream fails with a non-network error after it subscribed, and the executed withdrawal still returns."""
    messages: asyncio.Queue = asyncio.Queue()
    messages.put_nowait(RuntimeError("gateway answered 502 during the event stream"))
    manager.withdrawals.open_ws.return_value = _EventConnection(messages, asyncio.Event())
    manager.withdrawals.get_withdrawal_status.side_effect = [[], [_approval_row()]]
    manager.execute_withdrawal = AsyncMock()

    info = await manager.init_withdrawal(
        USDC, 1, target=TARGET, nonce=4, then_execute=True, poll_interval=0.001, poll_timeout=1
    )

    manager.execute_withdrawal.assert_awaited_once()
    assert info.nonce == 4


@pytest.mark.anyio
async def test_init_withdrawal_rereads_status_every_poll_interval(manager):
    """With no `WithdrawalSignatureAvailable`, only a `poll_interval` re-read finds the approval."""
    manager.withdrawals.open_ws.return_value = _EventConnection(asyncio.Queue(), asyncio.Event())
    manager.withdrawals.get_withdrawal_status.side_effect = [[], [_approval_row()]]
    manager.execute_withdrawal = AsyncMock()
    await manager.init_withdrawal(
        USDC, 1, target=TARGET, nonce=4, then_execute=True, poll_interval=0.001, poll_timeout=1
    )

    assert manager.withdrawals.get_withdrawal_status.await_count == 2
    manager.execute_withdrawal.assert_awaited_once()


@pytest.mark.anyio
async def test_init_withdrawal_skips_row_below_quorum(manager):
    manager.vault.get_withdrawal_quorum.return_value = 2
    manager.withdrawals.open_ws.return_value = _EventConnection(asyncio.Queue(), asyncio.Event())
    manager.withdrawals.get_withdrawal_status.return_value = [_approval_row()]
    with pytest.raises(TimeoutError, match="outcome unknown"):
        await manager.init_withdrawal(
            USDC,
            1,
            target=TARGET,
            nonce=4,
            then_execute=True,
            poll_interval=0.001,
            poll_timeout=0.02,
        )

    manager.vault.withdraw.assert_not_called()


@pytest.mark.anyio
async def test_init_withdrawal_submits_at_quorum(manager):
    manager.vault.get_withdrawal_quorum.return_value = 2
    manager.withdrawals.open_ws.return_value = _EventConnection(asyncio.Queue(), asyncio.Event())
    manager.withdrawals.get_withdrawal_status.side_effect = [
        [_approval_row()],
        [_approval_row(signature_count=2)],
    ]
    await manager.init_withdrawal(
        USDC, 1, target=TARGET, nonce=4, then_execute=True, poll_interval=0.001, poll_timeout=1
    )

    *_, signatures = manager.vault.withdraw.call_args.args
    assert len(signatures) == 2
    manager.vault.get_withdrawal_quorum.assert_called_once()


def _read_executed_nonces(manager: WithdrawalManager) -> list[int]:
    return [call.args[0]["nonce"] for call in manager.vault.withdraw.call_args_list]


@pytest.mark.anyio
async def test_init_withdrawal_executes_lower_nonces_first(manager):
    manager.withdrawals.open_ws.return_value = _EventConnection(asyncio.Queue(), asyncio.Event())
    manager.withdrawals.get_withdrawal_status.side_effect = [
        [_build_awaiting_row(4), _approval_row(nonce=5)],
        [_approval_row(nonce=5), _approval_row(nonce=4)],
    ]
    await manager.init_withdrawal(
        USDC, 1, target=TARGET, nonce=5, then_execute=True, poll_interval=0.001, poll_timeout=1
    )

    assert _read_executed_nonces(manager) == [4, 5]


@pytest.mark.anyio
async def test_execute_approved_withdrawals_stops_at_first_unapproved(manager):
    manager.withdrawals.get_withdrawal_status.return_value = [
        _approval_row(nonce=6),
        _approval_row(nonce=3),
        _build_awaiting_row(5),
        _build_queued_row(5, _approval_row(nonce=5).status, asset=MAINNET_USDC),
        _approval_row(nonce=4),
    ]
    withdrawals = await manager.execute_approved_withdrawals(User())

    assert [info.nonce for info in withdrawals] == [4]
    assert _read_executed_nonces(manager) == [4]


@pytest.mark.anyio
async def test_init_withdrawal_signature_available_ends_wait_between_reads(
    manager, withdrawal_signature_available
):
    messages = asyncio.Queue()
    manager.withdrawals.open_ws.return_value = _EventConnection(messages, asyncio.Event())

    async def status(_user):
        if manager.withdrawals.get_withdrawal_status.await_count == 1:
            asyncio.get_running_loop().call_later(
                0.01, messages.put_nowait, withdrawal_signature_available
            )
            return []

        return [_approval_row()]

    manager.withdrawals.get_withdrawal_status.side_effect = status
    manager.execute_withdrawal = AsyncMock()
    await manager.init_withdrawal(
        USDC, 1, target=TARGET, nonce=4, then_execute=True, poll_interval=10, poll_timeout=1
    )

    assert manager.withdrawals.get_withdrawal_status.await_count == 2
    manager.execute_withdrawal.assert_awaited_once()


@pytest.mark.anyio
async def test_init_withdrawal_raises_non_retryable_status_error(manager, make_oms_error):
    manager.withdrawals.open_ws.return_value = _EventConnection(asyncio.Queue(), asyncio.Event())
    manager.withdrawals.get_withdrawal_status.side_effect = make_oms_error("INVALID_REQUEST", 400)
    with pytest.raises(OmsError, match="INVALID_REQUEST"):
        await manager.init_withdrawal(
            USDC, 1, target=TARGET, nonce=4, then_execute=True, poll_interval=0.001, poll_timeout=1
        )

    assert manager.withdrawals.get_withdrawal_status.await_count == 1
    manager.vault.withdraw.assert_not_called()


@pytest.mark.anyio
async def test_init_withdrawal_retries_a_timed_out_status_read(manager, status_timeout):
    """With no `WithdrawalSignatureAvailable` after init, only the `poll_interval` retry reads the approval."""
    manager.withdrawals.open_ws.return_value = _EventConnection(asyncio.Queue(), asyncio.Event())
    manager.withdrawals.get_withdrawal_status.side_effect = [
        status_timeout,
        [_approval_row()],
    ]
    manager.execute_withdrawal = AsyncMock()
    await manager.init_withdrawal(
        USDC,
        1,
        target=TARGET,
        nonce=4,
        then_execute=True,
        poll_interval=0.001,
        poll_timeout=1,
    )
    assert manager.withdrawals.get_withdrawal_status.await_count == 2
    manager.execute_withdrawal.assert_awaited_once()


@pytest.mark.anyio
async def test_repeated_status_timeouts_are_bounded_by_poll_timeout(manager, status_timeout):
    manager.withdrawals.open_ws.return_value = _EventConnection(asyncio.Queue(), asyncio.Event())
    manager.withdrawals.get_withdrawal_status.side_effect = status_timeout
    with pytest.raises(TimeoutError, match="outcome unknown"):
        await manager.init_withdrawal(
            USDC,
            1,
            target=TARGET,
            nonce=4,
            then_execute=True,
            poll_interval=0.001,
            poll_timeout=0.03,
        )
    assert manager.withdrawals.get_withdrawal_status.await_count >= 2
    manager.vault.withdraw.assert_not_called()


@pytest.mark.anyio
async def test_init_waits_for_subscription_acknowledgement(manager):
    messages = asyncio.Queue()
    entered = asyncio.Event()
    manager.withdrawals.open_ws.return_value = _EventConnection(
        messages, entered, acknowledge=False
    )
    manager.withdrawals.get_withdrawal_status.return_value = [_approval_row()]
    manager.execute_withdrawal = AsyncMock()
    task = asyncio.create_task(
        manager.init_withdrawal(
            USDC,
            1,
            target=TARGET,
            nonce=4,
            then_execute=True,
            poll_timeout=1,
        )
    )
    try:
        await entered.wait()
        await messages.put('{"type": "heartbeat"}')
        await asyncio.sleep(0)
        manager.withdrawals.init_withdrawal.assert_not_awaited()
        manager.withdrawals.get_withdrawal_status.assert_not_awaited()
        await messages.put('{"type": "subscriptions", "channels": ["user_events"], "errors": ""}')
        await task
        manager.withdrawals.init_withdrawal.assert_awaited_once()
    finally:
        if not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


@pytest.mark.anyio
async def test_subscription_timeout_reports_not_submitted(manager):
    manager.withdrawals.open_ws.return_value = _EventConnection(
        asyncio.Queue(),
        asyncio.Event(),
        acknowledge=False,
    )
    with pytest.raises(TimeoutError, match="nothing was submitted"):
        await manager.init_withdrawal(
            USDC, 1, target=TARGET, nonce=4, then_execute=True, poll_timeout=0.02
        )
    manager.withdrawals.init_withdrawal.assert_not_awaited()
    manager.withdrawals.get_withdrawal_status.assert_not_awaited()
    manager.vault.withdraw.assert_not_called()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "frame",
    [
        '{"type":"subscriptions","channels":[],"errors":"unauthorized"}',
        '{"type":"subscriptions","channels":[],"errors":""}',
        '{"type":"subscriptions","channels":["user_events"],"errors":"unauthorized"}',
    ],
)
async def test_rejected_subscription_never_submits_withdrawal(manager, frame):
    messages = asyncio.Queue()
    await messages.put(frame)
    manager.withdrawals.open_ws.return_value = _EventConnection(
        messages,
        asyncio.Event(),
        acknowledge=False,
    )
    with pytest.raises(TimeoutError, match="nothing was submitted"):
        await manager.init_withdrawal(
            USDC, 1, target=TARGET, nonce=4, then_execute=True, poll_timeout=0.02
        )
    manager.withdrawals.init_withdrawal.assert_not_awaited()
    manager.withdrawals.get_withdrawal_status.assert_not_awaited()
    manager.vault.withdraw.assert_not_called()


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("live_signatures", "expected_withdrawals"),
    [
        pytest.param(2, [(4, CHAIN_SECS), (5, CHAIN_SECS + 1)], id="live-quorum"),
        pytest.param(1, [], id="live-below-quorum"),
        pytest.param(0, [(5, CHAIN_SECS + 1)], id="expired-only"),
    ],
)
async def test_execute_approved_withdrawals_checks_all_approval_groups(
    manager, live_signatures, expected_withdrawals
):
    manager.vault.get_withdrawal_quorum.return_value = 2
    rows = [_approval_row(signature_count=2, nonce=4, expiry_secs=CHAIN_SECS - 1)]
    if live_signatures:
        rows.append(_approval_row(signature_count=live_signatures, nonce=4, expiry_secs=CHAIN_SECS))
    rows.append(_approval_row(signature_count=2, nonce=5, expiry_secs=CHAIN_SECS + 1))
    manager.withdrawals.get_withdrawal_status.return_value = rows

    executed = await manager.execute_approved_withdrawals(User())

    submitted = [
        (call.args[0]["nonce"], call.args[3]) for call in manager.vault.withdraw.call_args_list
    ]
    assert submitted == expected_withdrawals
    assert [info.nonce for info in executed] == [nonce for nonce, _ in expected_withdrawals]


@pytest.mark.anyio
async def test_init_withdrawal_rejects_nonce_below_withdrawal_count(manager):
    with pytest.raises(ValueError, match="below the vault's withdrawal count 4"):
        await manager.init_withdrawal(USDC, 1, target=TARGET, nonce=3, then_execute=True)

    manager.withdrawals.init_withdrawal.assert_not_called()


@pytest.mark.anyio
async def test_execute_approved_withdrawals_executes_approval_at_its_expiry_second(manager):
    approvals = [_build_approval(expiry_secs=CHAIN_SECS)]
    manager.withdrawals.get_withdrawal_status.return_value = [
        _build_queued_row(4, WithdrawalApproved(type="approved", approvals=approvals)),
    ]
    await manager.execute_approved_withdrawals(User())

    assert _read_executed_nonces(manager) == [4]


@pytest.mark.anyio
async def test_execute_approved_withdrawals_stops_at_failed_execution(manager):
    manager.withdrawals.get_withdrawal_status.return_value = [
        _approval_row(nonce=4),
        _approval_row(nonce=5),
        _approval_row(nonce=6),
    ]
    manager.vault.withdraw.side_effect = [None, RuntimeError("Expired"), None]
    with pytest.raises(RuntimeError, match="Expired"):
        await manager.execute_approved_withdrawals(User())

    assert _read_executed_nonces(manager) == [4, 5]


def _build_stale_nonce_error(nonce: int, lowest_accepted: int) -> OmsError:
    reason = f"withdrawal nonce {nonce} is stale; must be >= {lowest_accepted}"
    return OmsError(
        "CE_REJECTED",
        "Withdrawal rejected by clearing engine",
        400,
        details={"reason": reason, "next_nonce": lowest_accepted},
    )


def _read_submitted_nonces(manager: WithdrawalManager) -> list[int]:
    return [
        call.args[0].inner.nonce for call in manager.withdrawals.init_withdrawal.await_args_list
    ]


@pytest.mark.anyio
async def test_init_withdrawal_defaults_to_the_vault_withdrawal_count(manager):
    info = await manager.init_withdrawal(USDC, 1, target=TARGET)

    assert _read_submitted_nonces(manager) == [4]
    assert info.nonce == 4


@pytest.mark.anyio
async def test_init_withdrawal_moves_a_stale_default_nonce_to_the_lowest_accepted(manager):
    manager.withdrawals.init_withdrawal.side_effect = [_build_stale_nonce_error(4, 6), None]
    info = await manager.init_withdrawal(USDC, 1, target=TARGET)

    assert _read_submitted_nonces(manager) == [4, 6]
    assert info.nonce == 6


@pytest.mark.anyio
async def test_init_withdrawal_accepts_the_reply_naming_the_signed_nonce(manager):
    manager.withdrawals.init_withdrawal.side_effect = [_build_stale_nonce_error(4, 6), 6]
    info = await manager.init_withdrawal(USDC, 1, target=TARGET)

    assert info.nonce == 6


@pytest.mark.anyio
async def test_init_withdrawal_raises_a_reply_naming_another_nonce(manager):
    manager.withdrawals.open_ws.return_value = _EventConnection(asyncio.Queue(), asyncio.Event())
    manager.withdrawals.init_withdrawal.return_value = 5
    with pytest.raises(RuntimeError, match="accepted withdrawal nonce 5, not the signed nonce 4"):
        await manager.init_withdrawal(USDC, 1, target=TARGET, then_execute=True, poll_timeout=1)

    manager.vault.withdraw.assert_not_called()


@pytest.mark.anyio
async def test_init_withdrawal_raises_a_stale_nonce_the_caller_chose(manager):
    manager.withdrawals.init_withdrawal.side_effect = _build_stale_nonce_error(4, 6)
    with pytest.raises(OmsError, match="CE_REJECTED"):
        await manager.init_withdrawal(USDC, 1, target=TARGET, nonce=4)

    assert _read_submitted_nonces(manager) == [4]


@pytest.mark.anyio
async def test_init_withdrawal_raises_a_rejection_that_is_not_a_stale_nonce(manager):
    manager.withdrawals.init_withdrawal.side_effect = OmsError(
        "CE_REJECTED", "Withdrawal rejected", 400, details={"reason": "insufficient balance"}
    )
    with pytest.raises(OmsError, match="CE_REJECTED"):
        await manager.init_withdrawal(USDC, 1, target=TARGET)

    assert _read_submitted_nonces(manager) == [4]


@pytest.mark.anyio
@pytest.mark.parametrize("next_nonce", [True, 4, 3, "6"])
async def test_init_withdrawal_raises_a_stale_nonce_without_a_higher_one(manager, next_nonce):
    manager.withdrawals.init_withdrawal.side_effect = _build_stale_nonce_error(4, next_nonce)
    with pytest.raises(OmsError, match="CE_REJECTED"):
        await manager.init_withdrawal(USDC, 1, target=TARGET)

    assert _read_submitted_nonces(manager) == [4]


@pytest.mark.anyio
@pytest.mark.parametrize("then_execute", [False, True])
async def test_init_withdrawal_raises_an_unanswered_init(manager, then_execute):
    manager.withdrawals.open_ws.return_value = _EventConnection(asyncio.Queue(), asyncio.Event())
    manager.withdrawals.init_withdrawal.side_effect = [
        _build_stale_nonce_error(4, 6),
        OmsError("TIMEOUT_UNKNOWN_STATE", "Timed out", 504),
    ]
    with pytest.raises(TimeoutError, match="nonce=6.*did not answer in time"):
        await manager.init_withdrawal(
            USDC, 1, target=TARGET, then_execute=then_execute, poll_timeout=1
        )

    manager.vault.withdraw.assert_not_called()


@pytest.mark.anyio
async def test_init_withdrawal_stops_following_stale_nonces_after_three_attempts(manager):
    manager.withdrawals.init_withdrawal.side_effect = [
        _build_stale_nonce_error(nonce, nonce + 1) for nonce in (4, 5, 6)
    ]
    with pytest.raises(OmsError, match="CE_REJECTED"):
        await manager.init_withdrawal(USDC, 1, target=TARGET)

    assert _read_submitted_nonces(manager) == [4, 5, 6]


@pytest.mark.anyio
async def test_init_withdrawal_executes_through_the_nonce_the_clearing_engine_accepted(manager):
    manager.withdrawals.open_ws.return_value = _EventConnection(asyncio.Queue(), asyncio.Event())
    manager.withdrawals.init_withdrawal.side_effect = [_build_stale_nonce_error(4, 5), None]
    # Nonce 6 is approved too, but it is not this caller's to execute.
    manager.withdrawals.get_withdrawal_status.return_value = [
        _approval_row(nonce=4),
        _approval_row(nonce=5),
        _approval_row(nonce=6),
    ]
    info = await manager.init_withdrawal(
        USDC, 1, target=TARGET, then_execute=True, poll_interval=0.001, poll_timeout=1
    )

    assert info.nonce == 5
    assert _read_executed_nonces(manager) == [4, 5]


@pytest.mark.anyio
async def test_init_withdrawal_executes_a_lower_nonce_before_its_own_is_approved(manager):
    manager.withdrawals.open_ws.return_value = _EventConnection(asyncio.Queue(), asyncio.Event())
    executed_at_each_read = []

    async def status(_user):
        executed_at_each_read.append(_read_executed_nonces(manager))
        if len(executed_at_each_read) == 1:
            return [_approval_row(nonce=4), _build_awaiting_row(5)]
        return [_approval_row(nonce=5)]

    manager.withdrawals.get_withdrawal_status.side_effect = status
    await manager.init_withdrawal(
        USDC, 1, target=TARGET, nonce=5, then_execute=True, poll_interval=0.001, poll_timeout=1
    )

    assert executed_at_each_read == [[], [4]]
    assert _read_executed_nonces(manager) == [4, 5]
