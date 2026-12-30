import asyncio
import json
import os
from typing import Any

import httpx
import pytest

from tplus.client import BlockchainClient
from tplus.client.clearingengine import ClearingEngineClient
from tplus.client.clearingengine.base import BaseClearingEngineClient
from tplus.client.orderbook import OrderBookClient
from tplus.client.orderbook_operator import OrderbookOperatorClient
from tplus.model.market import MarketResponse
from tplus.types import UserLike
from tplus.utils.user import User, to_user
from tplus.utils.user.manager import PASSWORD_ENV_VAR

ORDER_BOOK_URL = "http://test"
AUTH_TOKEN = "tok"
AUTH_TOKEN_EXPIRY_NS = 9_999_999_999_999_999_999
NONCE_PATH_PREFIX = "/nonce/"
AUTH_PATH = "/auth"
ADD_SIGNER_PATH = "/multisig/add-signer"
CREATE_ORDER_PATH = "/orders/create"


class ControlWS:
    """Stands in for the `/control` websocket: records sends, replays fed frames."""

    def __init__(self) -> None:
        self._inbound: asyncio.Queue[str] = asyncio.Queue()
        self.sent: list[str] = []
        self.closed = False

    async def send(self, data: str) -> None:
        self.sent.append(data)

    def feed(self, frame: dict[str, Any]) -> None:
        self._inbound.put_nowait(json.dumps(frame))

    def sent_frame(self, index: int = 0) -> dict[str, Any]:
        return json.loads(self.sent[index])

    def __aiter__(self) -> "ControlWS":
        return self

    async def __anext__(self) -> str:
        return await self._inbound.get()

    async def close(self) -> None:
        self.closed = True


@pytest.fixture
def token_cache_password(mocker):
    return mocker.patch.dict(os.environ, {PASSWORD_ENV_VAR: "example-password"})


@pytest.fixture
def blockchain_client(mocker):
    """A BlockchainClient with its HTTP ``_post`` mocked out."""
    client = BlockchainClient(base_url="http://127.0.0.1:8080")
    mocker.patch.object(client, "_post", new=mocker.AsyncMock(return_value={}))
    return client


@pytest.fixture
def clearing_engine_client(mocker):
    """A ClearingEngineClient with its HTTP ``_post`` mocked out."""
    client = ClearingEngineClient(base_url="http://127.0.0.1:3032")
    mocker.patch.object(client, "_post", new=mocker.AsyncMock(return_value={}))
    return client


@pytest.fixture
def mock_ce_get(mocker):
    """Every clearing engine client's ``_get``, shared across its sub-clients."""
    return mocker.patch.object(BaseClearingEngineClient, "_get", new=mocker.AsyncMock())


@pytest.fixture
def mock_book_settings_get(mocker):
    return mocker.patch.object(
        OrderbookOperatorClient,
        "_get",
        new=mocker.AsyncMock(return_value={"taker_speed_bump_ns": 0}),
    )


@pytest.fixture
def control_ws() -> ControlWS:
    return ControlWS()


@pytest.fixture(scope="session")
def control_user() -> User:
    return User()


@pytest.fixture
async def control_ws_client(mocker, control_ws, control_user, anyio_backend):
    """An ``OrderBookClient`` whose `/control` websocket is :func:`control_ws`."""
    if anyio_backend != "asyncio":
        pytest.skip("OrderBookClient control channel uses asyncio internals")

    connection = mocker.AsyncMock()
    connection.__aenter__.return_value = control_ws
    client = OrderBookClient("http://example.com", default_user=control_user, use_ws_control=True)
    mocker.patch.object(client, "_open_ws", new=mocker.AsyncMock(return_value=connection))
    yield client
    await client.close()


class MockOms:
    """An OMS HTTP API that answers the nonce and ``/auth`` handshake and records every request.

    Set up responses with the ``with_*`` methods, which know each endpoint's path and chain.
    """

    def __init__(self):
        self._routes: dict[str, Any] = {}
        self._nonces: list[dict[str, Any]] = [{"value": "n"}]
        self.requests: list[httpx.Request] = []

    def with_nonces(self, *nonces: dict[str, Any]) -> "MockOms":
        """The nth nonce request gets the nth nonce, and every later one gets the last."""
        self._nonces = list(nonces)
        return self

    def with_multisig_config(self, user: UserLike, config: dict[str, Any]) -> "MockOms":
        self._routes[_multisig_config_path(user)] = config
        return self

    def with_added_multisig_signer(self, response: dict[str, Any] | None = None) -> "MockOms":
        self._routes[ADD_SIGNER_PATH] = response or {"added": True}
        return self

    def with_market(self, market: MarketResponse) -> "MockOms":
        self._routes[f"/market/{market.asset_id}"] = market.model_dump(mode="json")
        return self

    def with_created_order(self, response: dict[str, Any] | None = None) -> "MockOms":
        self._routes[CREATE_ORDER_PATH] = response or {"order_id": "stub", "status": "Received"}
        return self

    @property
    def paths(self) -> list[str]:
        return [request.url.path for request in self.requests]

    @property
    def orders(self) -> list[dict[str, Any]]:
        return [json.loads(request.content) for request in self._requests_to(CREATE_ORDER_PATH)]

    def nonce_requests(self, user: UserLike) -> list[httpx.Request]:
        return self._requests_to(_nonce_path(user))

    def auth_requests(self) -> list[httpx.Request]:
        return self._requests_to(AUTH_PATH)

    def multisig_config_requests(self, user: UserLike) -> list[httpx.Request]:
        return self._requests_to(_multisig_config_path(user))

    def add_signer_requests(self) -> list[httpx.Request]:
        return self._requests_to(ADD_SIGNER_PATH)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path.startswith(NONCE_PATH_PREFIX):
            return httpx.Response(200, json=self._next_nonce())

        if path == AUTH_PATH:
            return httpx.Response(
                200, json={"token": AUTH_TOKEN, "expiry_ns": AUTH_TOKEN_EXPIRY_NS}
            )

        if path in self._routes:
            return httpx.Response(200, json=self._routes[path])

        return httpx.Response(404)

    def _requests_to(self, path: str) -> list[httpx.Request]:
        return [request for request in self.requests if request.url.path == path]

    def _next_nonce(self) -> dict[str, Any]:
        nonce_count = sum(path.startswith(NONCE_PATH_PREFIX) for path in self.paths)
        return self._nonces[min(nonce_count, len(self._nonces)) - 1]


def _nonce_path(user: UserLike) -> str:
    return f"{NONCE_PATH_PREFIX}{to_user(user).public_key}"


def _multisig_config_path(user: UserLike) -> str:
    return f"/multisig/config/{to_user(user).public_key}"


@pytest.fixture
def mock_oms() -> MockOms:
    return MockOms()


@pytest.fixture(scope="session")
def auth_token() -> str:
    return AUTH_TOKEN


@pytest.fixture(scope="session")
def build_oms_client():
    def build(oms: MockOms, user: UserLike) -> OrderBookClient:
        http_client = httpx.AsyncClient(
            base_url=ORDER_BOOK_URL, transport=httpx.MockTransport(oms.handle)
        )
        return OrderBookClient(ORDER_BOOK_URL, default_user=user, client=http_client)

    return build


@pytest.fixture(scope="session")
def build_order_client(market_asset, build_oms_client):
    def build(price_decimals: int, quantity_decimals: int) -> tuple[OrderBookClient, MockOms]:
        market = MarketResponse(
            asset_id=market_asset,
            book_price_decimals=price_decimals,
            book_quantity_decimals=quantity_decimals,
        )
        order_book = MockOms().with_market(market).with_created_order()
        return build_oms_client(order_book, User()), order_book

    return build
