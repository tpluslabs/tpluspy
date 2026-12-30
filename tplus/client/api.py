"""Unified client for the T+ API gateway (one origin fronting OMS + MDS)."""

from typing import Any

from tplus.client.auth import Auth, AuthenticatedClient
from tplus.client.market_data import MarketDataClient
from tplus.client.orderbook import OrderBookClient

DEFAULT_BASE_URL = "http://localhost:8080"
OMS_SERVICE = "Oms"
MDS_SERVICE = "Mds"


class TplusApiClient(AuthenticatedClient):
    """Client for the T+ API gateway.

    The gateway is a reverse proxy exposing both the OMS and the MDS behind one
    origin. OMS and MDS are separate token authorities, so the service namespaces
    share one HTTP connection but maintain independent auth sessions:

    - ``.oms`` — :class:`OrderBookClient` (orders, inventory, positions, margin).
    - ``.mds`` — :class:`MarketDataClient` (klines, depth, tickers, user trades).

    It is a **drop-in replacement** for either sub-client: any method not defined
    on the facade itself is proxied to ``.oms`` first, then ``.mds`` (OMS is the
    primary trading surface), so code written against one sub-client keeps working
    when swapped to this facade. Use ``.oms`` / ``.mds`` explicitly to disambiguate
    when both define the same name.

    Pass ``use_ws_control=True`` to submit OMS order mutations over its persistent
    ``/control`` WebSocket. Closing the facade also closes that control connection
    and the shared HTTP connection. Pass ``use_ws_stream=True`` to use the ``/stream``
    WebSocket instead, which also carries the event channels subscribed with
    ``oms.subscribe_stream``.
    ``/control`` is deprecated, replaced by ``/stream``: prefer ``use_ws_stream=True``.
    """

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        *,
        use_ws_control: bool = False,
        use_ws_stream: bool = False,
        **kwargs,
    ) -> None:
        super().__init__(base_url, **kwargs)
        self._auth_service = OMS_SERVICE
        self.oms = OrderBookClient.from_client(
            self, use_ws_control=use_ws_control, use_ws_stream=use_ws_stream
        )
        self.mds = MarketDataClient.from_client(
            self,
            auth=Auth(cache_dir=self._auth.cache_dir),
            auth_path_prefix="/market-data",
        )
        self.mds._auth_service = MDS_SERVICE
        self._pair_tokens_with(self.mds)
        self.oms._pair_tokens_with(self.mds)

    async def close(self) -> None:
        await self.oms.close()

    def __getattr__(self, name: str) -> Any:
        # Only reached when normal lookup fails, so real inherited attributes
        # (_client, _auth, oms, mds, close, …) never hit this path.
        if name.startswith("_"):
            raise AttributeError(name)

        for sub_client in ("oms", "mds"):
            # __dict__ avoids re-entering __getattr__ before __init__ assigns them.
            client = self.__dict__.get(sub_client)
            if client is not None and hasattr(client, name):
                return getattr(client, name)

        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")
