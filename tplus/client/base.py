import json
import logging
import ssl
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import anyio
import httpx
import websockets
from pydantic import BaseModel, Field
from typing_extensions import Self

from tplus.exceptions import MissingClientUserError, from_error_body, from_flat_error
from tplus.logger import get_logger
from tplus.model.multisig import SignerKey
from tplus.model.types import UserPublicKey
from tplus.utils.user import User, to_user, user_manager
from tplus.utils.user.model import coerce_account_public_key

if TYPE_CHECKING:
    from tplus.types import UserLike, UserType
    from tplus.utils.user import EvmAccount

DEFAULT_TIMEOUT = 10.0
DEFAULT_HEADERS = {"Content-Type": "application/json", "Accept": "application/json"}

WebSocketConnection = AbstractAsyncContextManager[Any]


def strip_query_from_path(path: str) -> str:
    return path.split("?", 1)[0].split("#", 1)[0]


class ClientSettings(BaseModel):
    """
    Validated client settings.
    """

    base_url: str = "http://localhost:3032"
    """
    Base URL for requests.
    """

    timeout: float = DEFAULT_TIMEOUT
    """
    Requests timeout.
    """

    websocket_kwargs: dict[str, Any] = Field(default_factory=dict)
    """
    Additional kwargs to pass to websocket requests.
    """

    insecure_ssl: bool = False
    """
    Set to to not verify SSL certificates.
    """

    headers: dict[str, Any] = Field(default_factory=lambda: dict(DEFAULT_HEADERS))
    """
    HTTP headers.
    """

    @classmethod
    def from_url(cls, url: str, **kwargs) -> "ClientSettings":
        return cls(base_url=url, **kwargs)

    @property
    def parsed_base_url(self):
        return urlparse(self.base_url)

    @property
    def verify_requests(self) -> bool:
        return not self.insecure_ssl


def create_httpx_client(settings: ClientSettings) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=settings.base_url,
        timeout=settings.timeout,
        headers=settings.headers,
        verify=settings.verify_requests,
    )


def page_params(page: int | None, limit: int | None, **extra: Any) -> dict[str, Any] | None:
    """Query params for a paginated GET; drops `None`s and returns `None` if empty."""
    params: dict[str, Any] = {k: v for k, v in extra.items() if v is not None}
    if page is not None:
        params["page"] = int(page)
    if limit is not None:
        params["limit"] = int(limit)
    return params or None


class BaseClient:
    """
    Base client to use across T+ services.
    """

    def __init__(
        self,
        base_url: str = "http://localhost:3032",
        *,
        default_user: "UserLike | None" = None,
        client: httpx.AsyncClient | None = None,
        log_level: int = logging.INFO,
        timeout: float = DEFAULT_TIMEOUT,
        insecure_ssl: bool = False,
        headers: dict[str, Any] | None = None,
        websocket_kwargs: dict[str, Any] | None = None,
    ):
        self._settings = ClientSettings(
            base_url=base_url,
            timeout=timeout,
            insecure_ssl=insecure_ssl,
            headers=headers if headers is not None else dict(DEFAULT_HEADERS),
            websocket_kwargs=websocket_kwargs if websocket_kwargs is not None else {},
        )
        self._default_user = to_user(default_user) if default_user is not None else None
        self._client = client or create_httpx_client(self._settings)
        self.logger = get_logger(log_level=log_level)

    @classmethod
    def from_settings(cls, settings: ClientSettings, **kwargs) -> Self:
        return cls(
            base_url=settings.base_url,
            timeout=settings.timeout,
            insecure_ssl=settings.insecure_ssl,
            headers=dict(settings.headers),
            websocket_kwargs=dict(settings.websocket_kwargs),
            **kwargs,
        )

    @classmethod
    def from_client(cls, client: "BaseClient", **kwargs) -> Self:
        """A client on ``client``'s settings, user and connection; ``kwargs`` go to the constructor."""
        return cls.from_settings(
            client._settings,
            default_user=client._default_user,
            client=client._client,
            **kwargs,
        )

    def set_default_user(self, user: "UserLike | None") -> None:
        """Replace the identity used by calls that pass no ``user`` of their own.

        Args:
            user (UserLike | None): The new default signer, or ``None`` to require one
                per call.
        """
        self._default_user = to_user(user) if user is not None else None

    def _resolve_user(self, user: "UserLike | None" = None) -> User:
        """Resolve any signer argument to a :class:`User`.

        Every ``user=`` / ``default_user=`` argument in every client lands here, so an EVM
        account (Ape or ``eth_account``) works anywhere a ``User`` does.
        """
        if user is not None:
            return to_user(user)

        elif self._default_user is None:
            raise MissingClientUserError()

        return self._default_user

    def _validate_user_public_key(self, user: "UserType | None" = None) -> "UserPublicKey":
        """As :meth:`_resolve_user`, but for read-only calls that also accept a bare public key."""
        if isinstance(user, str):
            return UserPublicKey(user)

        return self._resolve_user(user).public_key

    async def get_accounts_for_signer(self, signer: "SignerKey") -> list[UserPublicKey]:
        """Look up the T+ accounts that have registered ``signer`` as an additional signer.

        Args:
            signer (SignerKey): The signer key to look up.

        Returns:
            list[UserPublicKey]: The account ids ``signer`` is registered on, possibly empty. A ``read_only``
                signer can only log in to them.
        """
        result = await self._post(
            "/multisig/signers", json_data=signer.model_dump(mode="json"), requires_auth=False
        )
        if not isinstance(result, list):
            return []

        return [UserPublicKey(str(account)) for account in result]

    async def resolve_evm_user(
        self,
        account: "str | EvmAccount",
        *,
        account_public_key: "str | UserPublicKey | None" = None,
        sub_account: int | None = None,
    ) -> User:
        """Resolve the T+ account an EVM wallet controls, the way the T+ frontend does.

        The wallet signs the T+ identity message once, and the resulting signer key is
        looked up via ``POST /multisig/signers``. The returned user acts for the account
        that comes back, co-signing requests with the wallet.

        Falls back to :meth:`tplus.utils.user.User.from_evm_account` when the wallet
        controls no account yet — that derived identity is the account tpluspy would
        create for it.

        Args:
            account (str | EvmAccount): An EVM account, or an Ape account alias.
            account_public_key (str | UserPublicKey | None): Which account to act for.
                Required only when the wallet signs for more than one.
            sub_account (int | None): Optional sub-account index.

        Returns:
            User: The user to sign as.

        Raises:
            ValueError: If the wallet signs for several accounts and none was chosen, or
                if ``account_public_key`` is not one of them.
        """
        from tplus.utils.user.evm import (
            EvmDelegatedUser,
            derive_legacy_signer_key,
            recover_signer_key,
        )
        from tplus.utils.user.model import resolve_ape_account

        account = resolve_ape_account(account)
        signature = user_manager.master_key_signature(account)
        signer_key = recover_signer_key(signature)
        accounts = await self.get_accounts_for_signer(SignerKey.secp256k1(list(signer_key)))
        if not accounts:
            legacy_key = derive_legacy_signer_key(signature)
            accounts = await self.get_accounts_for_signer(SignerKey.secp256k1(list(legacy_key)))
            if accounts:
                signer_key = legacy_key

        derived = User.from_evm_account(account, sub_account=sub_account, signature=signature)
        if not accounts:
            self.logger.debug(
                "No T+ account registers %s as a signer; using its derived identity %s.",
                account.address,
                derived.public_key,
            )
            return derived

        if account_public_key is not None:
            chosen = coerce_account_public_key(account_public_key)
            if chosen not in accounts:
                raise ValueError(f"{account.address} does not sign for account {chosen}.")

        elif derived.public_key in accounts:
            # An account tpluspy created for this wallet: its master key is the derived one.
            chosen = derived.public_key
        elif len(accounts) == 1:
            chosen = accounts[0]
        else:
            raise ValueError(
                f"{account.address} signs for several T+ accounts "
                f"({', '.join(accounts)}); pass account_public_key to choose one."
            )

        if chosen == derived.public_key:
            return derived

        return EvmDelegatedUser(chosen, account, signer_key=signer_key, sub_account=sub_account)

    async def _get(self, endpoint: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return await self._request("GET", endpoint, *args, **kwargs)

    async def _post(self, endpoint: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return await self._request("POST", endpoint, *args, **kwargs)

    async def _put(self, endpoint: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return await self._request("PUT", endpoint, *args, **kwargs)

    async def _patch(self, endpoint: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return await self._request("PATCH", endpoint, *args, **kwargs)

    async def _delete(self, endpoint: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return await self._request("DELETE", endpoint, *args, **kwargs)

    async def _request(
        self,
        method: str,
        endpoint: str,
        json_data: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        *,
        requires_auth: bool = True,
        user: "UserType | None" = None,
        headers: dict[str, str] | None = None,
        request_timeout: float | None = None,
    ) -> dict[str, Any]:
        merged_headers = None
        if headers is not None:
            merged_headers = {**self._get_request_headers(), **headers}

        response = await self._send(
            method,
            endpoint,
            json_data=json_data,
            params=params,
            headers=merged_headers,
            request_timeout=request_timeout,
        )
        return self._handle_response(response)

    def _get_request_headers(self) -> dict[str, str]:
        return dict(self._settings.headers)

    async def _send(
        self,
        method: str,
        relative_url: str,
        json_data: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        *,
        headers: dict[str, str] | None = None,
        request_timeout: float | None = None,
    ) -> httpx.Response:
        relative_url = relative_url if relative_url.startswith("/") else f"/{relative_url}"
        if json_data or params:
            self.logger.debug(
                f"Request to {method} {relative_url} with payload: {json_data} params: {params}"
            )

        merged_headers = headers if headers is not None else self._get_request_headers()

        req_kwargs: dict[str, Any] = {
            "method": method,
            "url": relative_url,
            "json": json_data,
            "params": params,
            "headers": merged_headers,
        }
        if request_timeout is not None:
            req_kwargs["timeout"] = request_timeout

        try:
            for attempt in range(4):
                response = await self._client.request(**req_kwargs)
                if response.status_code != 503 or attempt == 3:
                    return response
                # SERVER_BUSY is an admission rejection before side effects, so
                # even writes are safe to retry. Other errors/timeouts are not.
                try:
                    busy = response.json()["error"]["code"] == "SERVER_BUSY"
                    delay = float(response.headers["Retry-After"])
                except (ValueError, KeyError, TypeError):
                    return response
                if not busy or not 0 <= delay <= 5:
                    return response
                await anyio.sleep(delay)
            raise AssertionError("bounded retry loop must return")
        except httpx.TimeoutException as err:
            self.logger.error(f"Request timed out to {err.request.url!r}: {err}")
            raise

        except httpx.RequestError as err:
            self.logger.error(
                f"An error occurred while requesting {err.request.url!r}: {type(err).__name__} - {err}"
            )
            raise

    def _handle_response(self, response: httpx.Response) -> dict[str, Any]:
        if response.status_code == 204:
            return {}

        raise_for_status_with_body(response)

        if not response.content:
            return {}

        try:
            json_response = response.json()
            if json_response is None:
                self.logger.warning(
                    f"API endpoint {response.request.url!r} returned JSON null. Treating as empty dictionary."
                )
                return {}

            return json_response

        except json.JSONDecodeError as e:
            self.logger.error(
                f"Failed to decode JSON response from {response.request.url!r}. "
                f"Status: {response.status_code}. Content: {response.text[:100]}..."
            )
            raise ValueError(f"Invalid JSON received from API: {e}") from e

    def _get_websocket_url(self, path: str) -> str:
        from urllib.parse import urlunparse

        parsed = self._settings.parsed_base_url
        scheme = "wss" if parsed.scheme == "https" else "ws"
        netloc = parsed.netloc
        ws_path = path if path.startswith("/") else f"/{path}"
        return urlunparse((scheme, netloc, ws_path, "", "", ""))

    async def open_ws(
        self,
        path: str,
        ws_kwargs: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
        *,
        requires_auth: bool = True,
        user: "UserType | None" = None,
    ) -> WebSocketConnection:
        """
        Open a WebSocket connection context for the given path. Enter it with
        ``async with`` to perform the handshake and get the connection.
        """
        return await self._open_ws(
            path,
            ws_kwargs=ws_kwargs,
            extra_headers=extra_headers,
            requires_auth=requires_auth,
            user=user,
        )

    async def _open_ws(
        self,
        path: str,
        ws_kwargs: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
        *,
        requires_auth: bool = True,
        user: "UserType | None" = None,
    ) -> WebSocketConnection:
        """
        Build a WebSocket connection context for the given path with proper
        TLS/handshake settings. Returns a websockets.connect context manager.
        """
        ws_url = self._get_websocket_url(path)
        headers = extra_headers or {}

        final_kwargs = dict(self._settings.websocket_kwargs)
        if ws_kwargs:
            final_kwargs.update(ws_kwargs)

        # Merge extra headers with caller-provided headers
        if "extra_headers" in final_kwargs and final_kwargs["extra_headers"]:
            caller_headers = final_kwargs.pop("extra_headers")
            if isinstance(caller_headers, dict):
                caller_headers.update(headers)
                final_kwargs["extra_headers"] = caller_headers
            else:
                final_kwargs["extra_headers"] = list(headers.items()) + list(caller_headers)
        else:
            final_kwargs["extra_headers"] = headers

        parsed = self._settings.parsed_base_url

        # Provide Origin to be proxy/gateway friendly
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if "origin" not in final_kwargs:
            final_kwargs["origin"] = origin

        # Build SSL context (secure by default). Only set ALPN/server_hostname for HTTPS.
        if parsed.scheme == "https":
            ssl_context = ssl.create_default_context()
            if self._settings.insecure_ssl:
                ssl_context.check_hostname = False
                ssl_context.verify_mode = ssl.CERT_NONE
            try:
                ssl_context.set_alpn_protocols(["http/1.1"])  # avoid h2 for WS
            except Exception:
                pass

            server_hostname = parsed.hostname
            if server_hostname:
                return websockets.connect(
                    ws_url, **final_kwargs, ssl=ssl_context, server_hostname=server_hostname
                )
            return websockets.connect(ws_url, **final_kwargs, ssl=ssl_context)

        # Plain WS (no TLS)
        return websockets.connect(ws_url, **final_kwargs)

    CONTROL_MESSAGE_TYPES: set[str] = {
        "subscriptions",
        "ping",
        "pong",
    }

    async def _stream_ws(
        self,
        path: str,
        parser: Callable[[Any], Any],
        *,
        control_handler: Callable[[dict[str, Any]], None] | None = None,
        requires_auth: bool = True,
        user: "UserType | None" = None,
        ws_kwargs: dict[str, Any] | None = None,
    ) -> AsyncIterator[Any]:
        ws_url = self._get_websocket_url(path)
        self.logger.debug("Connecting to %s stream: %s", path, ws_url)
        websocket_cm = await self._open_ws(
            path, ws_kwargs=ws_kwargs, requires_auth=requires_auth, user=user
        )

        async with websocket_cm as websocket:
            async for message in websocket:
                try:
                    data = json.loads(message)
                    if isinstance(data, dict) and data.get("type") in self.CONTROL_MESSAGE_TYPES:
                        if control_handler is not None:
                            control_handler(data)
                        continue
                    yield parser(data)
                except json.JSONDecodeError:
                    self.logger.warning(
                        "Received non-JSON message on %s stream: %s…", path, message[:100]
                    )
                except Exception as e:
                    self.logger.error(
                        "Error processing message from %s stream: %s. Message: %s…",
                        path,
                        e,
                        message[:100],
                    )

    async def close(self) -> None:
        """
        Closes the underlying httpx async client.
        """
        self.logger.debug("Closing async HTTP client.")
        if self._client and isinstance(self._client, httpx.AsyncClient):
            await self._client.aclose()

    async def __aenter__(self):
        """
        Async context manager entry.
        """
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """
        Async context manager exit.
        """
        await self.close()


def raise_for_status_with_body(response: httpx.Response) -> None:
    """Raise a structured ``OmsError`` when the response carries the
    standardised error envelope, otherwise fall back to ``httpx.HTTPStatusError``
    for backward compatibility.
    """
    if response.is_success:
        return

    # Try to parse the standardised error envelope, or a flat `{"error": "<reason>"}`.
    flat_message = None
    try:
        data = response.json()
        if isinstance(data, dict) and isinstance(data.get("error"), dict):
            raise from_error_body(data["error"], response.status_code, response=response)
        if isinstance(data, dict) and isinstance(data.get("error"), str):
            flat_message = data["error"]
    except (json.JSONDecodeError, ValueError, KeyError):
        pass

    if flat_message is not None:
        raise from_flat_error(flat_message, response.status_code, response=response)

    # Fallback: plain httpx error with body context (pre-existing behaviour)
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as err:
        body = response.text.strip()
        msg = f"{err} | Response body: {body}" if body else str(err)
        raise httpx.HTTPStatusError(
            msg,
            request=err.request,
            response=err.response,
        ) from None
