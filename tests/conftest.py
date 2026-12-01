import importlib.util
from decimal import Decimal

import pytest
from eth_account import Account

from tplus.client.orderbook import OrderBookClient
from tplus.exceptions import OmsError, from_error_body
from tplus.model.asset_identifier import AssetAddress, AssetIdentifier
from tplus.model.order import Side
from tplus.model.types import UserPublicKey
from tplus.utils.user import User

# Parametrize ``@pytest.mark.anyio`` tests over the backends that are actually
# installed. Without this override, pytest-anyio's default fixture also runs
# the ``trio`` variant -- which fails with ``ModuleNotFoundError: trio`` when
# trio isn't on the path (e.g. running tests without the ``[test]`` extra).
_BACKENDS = ["asyncio"]
if importlib.util.find_spec("trio") is not None:
    _BACKENDS.append("trio")

# Signature vector cross-checked against the T+ frontend (viem `signMessage`) for this key.
# The frontend does not turn it into a user_id, so ETH_USER_ID pins tpluspy's own derivation.
ETH_KEY = "0x" + "11" * 32
ETH_USER_ID = "d8fdbbe4236696e7dc81a6872ccb94515839c5bc49b99eeeef46f52202cd3af7"

# Ed25519 vector: PRIVATE_KEY_HEX signing SIGNED_MESSAGE yields EXPECTED_SIG_HEX.
PRIVATE_KEY_HEX = "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60"
PUBLIC_KEY_HEX = "d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"
SIGNED_MESSAGE = "testmessage"
EXPECTED_SIG_HEX = (
    "8ac3a00dd2fd15fc8d15da0c9d6be551402a252e3bf3e7cb96898a33a431cca"
    "26028f5fc0593d9d36909fce914bacb9c0d845146274f74a99f558cac5a4ffc02"
)
PASSWORD = "hunter2"

# Matches the operator secret in the CE's ce.toml config.
OPERATOR_SECRET = "afa3fd40eafd3703780358990983f75930c87744455bf18a472012a04ae521ff"
CE_URL = "http://127.0.0.1:3032"
OMS_URL = "https://127.0.0.1:8000"
USD_TOKEN = "a0b86991c6218b36c1d19d4a2e9eb0ce3606eb48000000000000000000000000@000000000000000001"
ORDER_ID = "order-1"
MARKET_ASSET_INDEX = 200
TRADING_ACCOUNT = 1
TRIGGER_PRICE = Decimal("105")
ORDER_PRICE = Decimal("100.25")
ORDER_QUANTITY = Decimal("0.5")

EXAMPLE_TOKEN = "0x58372ab62269A52fA636aD7F200d93999595DCAF"
EXAMPLE_TOKEN_HEX = EXAMPLE_TOKEN.removeprefix("0x")
EXAMPLE_TOKEN_ADDRESS32 = EXAMPLE_TOKEN_HEX.lower().ljust(64, "0")
EXAMPLE_USD_TOKEN = "0x62622E77D1349Face943C6e7D5c01C61465FE1dc"
EXAMPLE_USD_TOKEN_ADDRESS32 = EXAMPLE_USD_TOKEN.removeprefix("0x").lower().ljust(64, "0")
SEPOLIA_CHAIN_ID = 11_155_111


@pytest.fixture(scope="session")
def user() -> User:
    return User()


@pytest.fixture(scope="session")
def eth_account():
    return Account.from_key(ETH_KEY)


@pytest.fixture(scope="session")
def eth_user(eth_account) -> User:
    """The T+ user derived from :func:`eth_account`."""
    return User.from_eth_account(eth_account)


@pytest.fixture(scope="session")
def expected_user_id() -> UserPublicKey:
    return UserPublicKey(ETH_USER_ID)


@pytest.fixture(scope="session")
def private_key_hex() -> str:
    return PRIVATE_KEY_HEX


@pytest.fixture(scope="session")
def public_key_hex() -> str:
    return PUBLIC_KEY_HEX


@pytest.fixture(scope="session")
def signed_message() -> str:
    return SIGNED_MESSAGE


@pytest.fixture(scope="session")
def expected_sig_hex() -> str:
    return EXPECTED_SIG_HEX


@pytest.fixture(scope="session")
def password() -> str:
    return PASSWORD


@pytest.fixture(scope="session")
def usd_token() -> str:
    """USDC on Ethereum, a token address a transfer into or out of funding names."""
    return USD_TOKEN


@pytest.fixture(scope="session")
def usd_token_asset(usd_token) -> AssetIdentifier:
    """:func:`usd_token` as an asset identifier."""
    return AssetIdentifier(usd_token)


@pytest.fixture(scope="session")
def market_asset_index() -> int:
    """The asset index of a market to trade in tests."""
    return MARKET_ASSET_INDEX


@pytest.fixture(scope="session")
def market_asset(market_asset_index) -> AssetIdentifier:
    return AssetIdentifier(market_asset_index)


@pytest.fixture(scope="session")
def order_id() -> str:
    return ORDER_ID


@pytest.fixture(scope="session")
def trading_account() -> int:
    """The default trading account."""
    return TRADING_ACCOUNT


@pytest.fixture(scope="session")
def trigger_price() -> Decimal:
    """A trigger price in whole units."""
    return TRIGGER_PRICE


@pytest.fixture(scope="session")
def order_price() -> Decimal:
    """A limit price in whole units."""
    return ORDER_PRICE


@pytest.fixture(scope="session")
def order_quantity() -> Decimal:
    """An order quantity in whole units."""
    return ORDER_QUANTITY


@pytest.fixture(scope="session")
def limit_order_params_json(order_id, market_asset_index, order_price, order_quantity) -> dict:
    """A limit order's terms as a batch file writes them."""
    return {
        "asset_id": f"{market_asset_index}",
        "side": Side.SELL.value,
        "quantity": f"{order_quantity}",
        "price": f"{order_price}",
        "order_id": order_id,
    }


@pytest.fixture(scope="session")
def replace_order_params_json(order_id, market_asset_index, order_price, order_quantity) -> dict:
    """A replace's terms as a batch file writes them, before its trigger."""
    return {
        "original_order_id": order_id,
        "asset_id": f"{market_asset_index}",
        "new_quantity": f"{order_quantity}",
        "new_price": f"{order_price}",
    }


@pytest.fixture(scope="session")
def operator_secret() -> str:
    return OPERATOR_SECRET


@pytest.fixture(scope="session")
def ce_url() -> str:
    return CE_URL


@pytest.fixture(scope="session")
def example_token() -> str:
    """The test ERC-20 the first Sepolia registry listed at asset index 1."""
    return EXAMPLE_TOKEN


@pytest.fixture(scope="session")
def example_token_hex() -> str:
    return EXAMPLE_TOKEN_HEX


@pytest.fixture(scope="session")
def example_token_address32() -> str:
    return EXAMPLE_TOKEN_ADDRESS32


@pytest.fixture(scope="session")
def example_token_sepolia_asset() -> AssetAddress:
    return AssetAddress.from_evm_address(EXAMPLE_TOKEN, SEPOLIA_CHAIN_ID)


@pytest.fixture(scope="session")
def example_usd_token() -> str:
    """The test ERC-20 the first Sepolia registry listed at asset index 0, the USD asset."""
    return EXAMPLE_USD_TOKEN


@pytest.fixture(scope="session")
def example_usd_token_address32() -> str:
    return EXAMPLE_USD_TOKEN_ADDRESS32


@pytest.fixture
def build_client(mocker):
    """Build a client, an ``OrderBookClient`` by default, with its transport mocked out.

    Returns a factory yielding ``(client, request)``, where ``request`` is the mock
    standing in for :meth:`BaseClient._request`. Calls arrive as
    ``(method, endpoint)`` positionally with the body in the ``json_data`` keyword.
    """

    def build(client_type=OrderBookClient, **kwargs):
        client = client_type("http://example.com", **kwargs)
        request = mocker.patch.object(
            client,
            "_request",
            new=mocker.AsyncMock(return_value={"order_id": "oid", "status": "Received"}),
        )
        return client, request

    return build


@pytest.fixture
def mock_client(build_client):
    """The default ``(client, request)`` pair, for tests needing no client kwargs."""
    return build_client()


@pytest.fixture
def client(mock_client):
    """The default client, for tests that never inspect the request."""
    return mock_client[0]


@pytest.fixture(scope="session", params=_BACKENDS)
def anyio_backend(request):
    return request.param


@pytest.fixture(scope="session")
def make_oms_error():
    def build(code: str, status_code: int, retryable: bool = False, message: str = "") -> OmsError:
        return from_error_body(
            {"code": code, "message": message, "retryable": retryable}, status_code
        )

    return build
