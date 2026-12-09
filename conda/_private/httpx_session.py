# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""Internal httpx2 client with channel configuration resolved ahead of time.

``build_routes`` turns ``context.channel_settings`` into URL routes once. Channel
names are expanded to their base URLs with ``Channel`` at build time, so the
request path only does string comparisons and never constructs ``Channel``
objects.

Static credentials (netrc, anaconda.org tokens), proxies, TLS settings, and
timeouts are also captured at build time. Auth handler plugins stay lazy: the
route stores the handler class and the instance runs on every request so it
can refresh tokens.

Call ``clear_client`` after changing the context; nothing is invalidated
automatically.
"""

from __future__ import annotations

import os
import posixpath
import ssl
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from fnmatch import fnmatch
from logging import getLogger
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import httpx2

from .. import CondaError
from ..base.context import context
from ..common.url import split_anaconda_token
from ..exceptions import CondaHTTPError, CondaSSLError, OfflineError, ProxyError
from ..gateways.connection import _basic_auth_str
from ..gateways.connection.session import _validate_plugin_headers

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Iterable, Mapping

    from requests.auth import AuthBase

log = getLogger(__name__)

DEFAULT_PORTS = {"http": 80, "https": 443, "ftp": 21}
GLOB_CHARS = frozenset("*?[")


@dataclass(frozen=True)
class UrlParts:
    """Comparable URL components; path is not percent-decoded."""

    scheme: str
    host: str
    port: int | None
    path: str

    @classmethod
    def from_url(cls, url: str) -> UrlParts:
        url, _ = split_anaconda_token(url)
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        port = parts.port
        if port == DEFAULT_PORTS.get(scheme):
            port = None
        return cls(scheme, (parts.hostname or "").lower(), port, parts.path)

    @property
    def netloc_path(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        netloc = f"{host}:{self.port}" if self.port else host
        return netloc + self.path


@dataclass(frozen=True)
class ChannelRoute:
    """A channel_settings entry resolved to a URL prefix or a URL glob.

    Args:
        channel_name: Passed to the auth handler constructor; the original
            ``channel`` value from channel_settings.
        auth_handler: Resolved plugin class, or None for default auth.
        prefix: Exact match; request path must equal or extend ``prefix.path``
            on a ``/`` boundary.
        pattern: Glob match against ``netloc + path``; scheme must still match.
    """

    channel_name: str
    auth_handler: type[AuthBase] | None
    scheme: str
    prefix: UrlParts | None = None
    pattern: str | None = None

    def matches(self, url: UrlParts) -> bool:
        if url.scheme != self.scheme:
            return False
        if self.pattern is not None:
            return fnmatch(url.netloc_path, self.pattern)
        prefix = self.prefix
        if prefix is None or (prefix.host, prefix.port) != (url.host, url.port):
            return False
        base = prefix.path.rstrip("/")
        return url.path.rstrip("/") == base or url.path.startswith(base + "/")


def _routes_for_setting(
    channel: str, auth_handler: type[AuthBase] | None
) -> Iterable[ChannelRoute]:
    parsed = urlsplit(channel)
    if not parsed.scheme:
        # Channel name (including multichannels such as "defaults"): expand
        # to every base URL now so requests never call Channel().
        from ..models.channel import Channel

        for base_url in Channel(channel.rstrip("/")).base_urls:
            if base_url:
                prefix = UrlParts.from_url(base_url)
                yield ChannelRoute(channel, auth_handler, prefix.scheme, prefix)
        return

    pattern = (parsed.netloc or "") + parsed.path
    # IPv6 literal brackets are not glob syntax.
    netloc = (parsed.netloc or "").replace(f"[{parsed.hostname}]", "")
    if any(char in GLOB_CHARS for char in netloc + parsed.path):
        yield ChannelRoute(
            channel, auth_handler, parsed.scheme.lower(), pattern=pattern
        )
    else:
        prefix = UrlParts.from_url(channel)
        yield ChannelRoute(channel, auth_handler, prefix.scheme, prefix)


def build_routes(
    channel_settings: Iterable[Mapping[str, str]],
    get_auth_handler: Callable[[str], type[AuthBase] | None],
) -> tuple[ChannelRoute, ...]:
    """Resolve channel_settings into routes, highest precedence first.

    Later settings take precedence over earlier ones, matching ``get_session``.
    """
    routes: list[ChannelRoute] = []
    for settings in channel_settings:
        channel = settings.get("channel")
        if not channel:
            continue
        name = (settings.get("auth") or "").strip()
        handler = get_auth_handler(name) if name else None
        routes.extend(_routes_for_setting(channel, handler))
    return tuple(reversed(routes))


def find_route(routes: Iterable[ChannelRoute], url: str) -> ChannelRoute | None:
    parts = UrlParts.from_url(url)
    return next((route for route in routes if route.matches(parts)), None)


@dataclass(frozen=True)
class StaticCredentials:
    """Credentials that come from files on disk, read once at build time."""

    netrc: Mapping[str, tuple[str, str]] = field(default_factory=dict)
    # (url_prefix, token), longest prefix first
    anaconda_tokens: tuple[tuple[str, str], ...] = ()

    @classmethod
    def load(cls) -> StaticCredentials:
        tokens: tuple[tuple[str, str], ...] = ()
        if context.add_anaconda_token:
            from ..gateways.anaconda_client import read_binstar_tokens

            tokens = tuple(
                sorted(
                    (
                        (url.rstrip("/"), tk)
                        for url, tk in read_binstar_tokens().items()
                    ),
                    key=lambda item: len(item[0]),
                    reverse=True,
                )
            )
        return cls(netrc=_load_netrc(), anaconda_tokens=tokens)

    def add_anaconda_token(self, url: str) -> str:
        """Insert ``/t/<token>`` after the matching token URL.

        Keeps the token-in-path wire format that ``CondaHttpAuth`` uses.
        """
        clean_url, token = split_anaconda_token(url)
        if token:
            return url
        for prefix, token in self.anaconda_tokens:
            rest = clean_url[len(prefix) :]
            if clean_url.startswith(prefix) and (not rest or rest[0] == "/"):
                log.debug("Adding anaconda token for url <%s>", clean_url)
                return f"{prefix}/t/{token}{rest}"
        return url

    def basic_auth(self, url: httpx2.URL) -> tuple[str, str] | None:
        if url.username or url.password:
            return url.username, url.password
        return self.netrc.get(url.host)


def _load_netrc() -> dict[str, tuple[str, str]]:
    from netrc import NetrcParseError, netrc

    if netrc_file := os.environ.get("NETRC"):
        candidates = [netrc_file]
    else:
        candidates = [os.path.expanduser(f"~/{name}") for name in (".netrc", "_netrc")]
    for path in candidates:
        if not os.path.exists(path):
            continue
        try:
            hosts = netrc(path).hosts
        except (NetrcParseError, OSError) as err:
            log.debug("Ignoring unreadable netrc %s: %s", path, err)
            return {}
        return {
            host: (login or "", password or "")
            for host, (login, _, password) in hosts.items()
        }
    return {}


class _RequestsRequestAdapter:
    """Presents an httpx2 request with the parts of the ``requests.PreparedRequest`` API that auth handlers use."""

    def __init__(self, request: httpx2.Request):
        self.url = str(request.url)
        self.headers = request.headers
        self.hooks: dict[str, list[Callable]] = {"response": []}

    def register_hook(self, event: str, hook: Callable) -> None:
        self.hooks.setdefault(event, []).append(hook)


class CondaRoutingAuth(httpx2.Auth):
    """Selects auth per request from the precomputed routes."""

    def __init__(
        self, routes: tuple[ChannelRoute, ...], credentials: StaticCredentials
    ):
        self.routes = routes
        self.credentials = credentials
        self._handlers: dict[ChannelRoute, AuthBase] = {}
        self._lock = threading.Lock()

    def _handler_for(self, route: ChannelRoute) -> AuthBase:
        with self._lock:
            if (handler := self._handlers.get(route)) is None:
                handler = self._handlers[route] = route.auth_handler(route.channel_name)
            return handler

    def auth_flow(
        self, request: httpx2.Request
    ) -> Generator[httpx2.Request, httpx2.Response, None]:
        route = find_route(self.routes, str(request.url))
        if route is None or route.auth_handler is None:
            self._apply_default_auth(request)
            yield request
            return

        adapter = _RequestsRequestAdapter(request)
        self._handler_for(route)(adapter)
        if adapter.url != str(request.url):
            request.url = httpx2.URL(adapter.url)
        response = yield request
        for hook in adapter.hooks.get("response", ()):
            hook(response)

    def _apply_default_auth(self, request: httpx2.Request) -> None:
        url = self.credentials.add_anaconda_token(str(request.url))
        if url != str(request.url):
            request.url = httpx2.URL(url)
        if "Authorization" not in request.headers and (
            auth := self.credentials.basic_auth(request.url)
        ):
            request.headers["Authorization"] = _basic_auth_str(*auth)


def _plugin_headers(target: httpx2.URL, headers):
    """Merge request-header plugin output beneath explicit per-call headers."""
    if target.scheme not in ("http", "https"):
        return headers
    netloc = target.netloc.decode("ascii")
    pm = context.plugin_manager
    session_headers = pm.get_cached_session_headers(host=netloc)
    request_headers = pm.get_cached_request_headers(host=netloc, path=target.path)
    _validate_plugin_headers(session_headers)
    _validate_plugin_headers(request_headers)
    return {**session_headers, **request_headers, **dict(headers or {})}


class CondaHttpxClient(httpx2.Client):
    """Adds plugin request headers beneath explicit per-call headers."""

    def build_request(self, method, url, *, headers=None, **kwargs) -> httpx2.Request:
        headers = _plugin_headers(self._merge_url(url), headers)
        return super().build_request(method, url, headers=headers, **kwargs)


class CondaAsyncHttpxClient(httpx2.AsyncClient):
    """Async counterpart of ``CondaHttpxClient``."""

    def build_request(self, method, url, *, headers=None, **kwargs) -> httpx2.Request:
        headers = _plugin_headers(self._merge_url(url), headers)
        return super().build_request(method, url, headers=headers, **kwargs)


def _offline_error(request: httpx2.Request) -> OfflineError:
    return OfflineError(
        f"Offline transport called with url {request.url}.\n"
        "This command is using a remote connection in offline mode."
    )


class _OfflineTransport(httpx2.BaseTransport):
    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        raise _offline_error(request)


class _AsyncOfflineTransport(httpx2.AsyncBaseTransport):
    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        raise _offline_error(request)


def build_ssl_context() -> ssl.SSLContext:
    verify = context.ssl_verify
    if verify == "truststore":
        try:
            import truststore
        except ImportError:
            raise CondaError(
                "The `ssl_verify: truststore` setting requires the `truststore` "
                "package to be installed."
            )
        ctx = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    elif verify is False:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    elif isinstance(verify, str):
        if os.path.isdir(verify):
            ctx = ssl.create_default_context(capath=verify)
        else:
            ctx = ssl.create_default_context(cafile=verify)
    else:
        import certifi

        ctx = ssl.create_default_context(cafile=certifi.where())

    if context.client_ssl_cert:
        ctx.load_cert_chain(context.client_ssl_cert, context.client_ssl_cert_key)
    return ctx


def proxy_mount_key(key: str) -> str:
    """Convert a requests-style proxies key into an httpx2 mount pattern."""
    return key if "://" in key else f"{key}://"


def _build_auth() -> CondaRoutingAuth:
    routes = build_routes(
        context.channel_settings, context.plugin_manager.get_auth_handler
    )
    return CondaRoutingAuth(routes, StaticCredentials.load())


def _h2_available() -> bool:
    try:
        import h2  # noqa: F401
    except ImportError:
        return False
    return True


def _client_kwargs(
    transport_cls: type,
    offline_cls: type,
    transport,
    http2: bool | None,
    limits: httpx2.Limits | None,
) -> dict:
    """Keyword arguments shared by the sync and async clients."""
    kwargs: dict = {
        "auth": _build_auth(),
        "headers": {"User-Agent": context.user_agent},
        "follow_redirects": True,
    }
    if transport is not None:
        kwargs["transport"] = transport
        return kwargs

    if http2 is None:
        http2 = _h2_available()
    ssl_context = build_ssl_context()
    transport_kwargs = {"limits": limits} if limits is not None else {}

    def make_transport(proxy: str | None = None):
        if context.offline:
            return offline_cls()
        return transport_cls(
            verify=ssl_context,
            proxy=proxy,
            http2=http2,
            retries=context.remote_max_retries,
            **transport_kwargs,
        )

    kwargs.update(
        timeout=httpx2.Timeout(
            context.remote_read_timeout_secs,
            connect=context.remote_connect_timeout_secs,
        ),
        transport=make_transport(),
        mounts={
            proxy_mount_key(key): make_transport(proxy)
            for key, proxy in context.proxy_servers.items()
        },
    )
    return kwargs


def build_client(
    transport: httpx2.BaseTransport | None = None,
    *,
    http2: bool | None = None,
    limits: httpx2.Limits | None = None,
    **kwargs,
) -> CondaHttpxClient:
    """Build a client from the current context.

    Args:
        transport: Replaces every network transport, including proxy mounts.
            Used by tests and by callers that need their own transport; conda's
            auth and plugin headers still apply.
        http2: Negotiate HTTP/2 via ALPN. Defaults to True when ``h2`` is installed.
        limits: Connection pool limits for the network transports.
        **kwargs: Passed to ``httpx2.Client``.
    """
    return CondaHttpxClient(
        **_client_kwargs(
            httpx2.HTTPTransport, _OfflineTransport, transport, http2, limits
        ),
        **kwargs,
    )


def build_async_client(
    transport: httpx2.AsyncBaseTransport | None = None,
    *,
    http2: bool | None = None,
    limits: httpx2.Limits | None = None,
    **kwargs,
) -> CondaAsyncHttpxClient:
    """Build an async client from the current context.

    Not cached: an async client belongs to the event loop that uses it. Use it
    as ``async with build_async_client() as client``. Arguments are the same as
    ``build_client``.
    """
    return CondaAsyncHttpxClient(
        **_client_kwargs(
            httpx2.AsyncHTTPTransport, _AsyncOfflineTransport, transport, http2, limits
        ),
        **kwargs,
    )


def origin_of(url: str | httpx2.URL) -> str:
    """Return ``scheme://host[:port]`` for ``url``, without token or default port."""
    parts = UrlParts.from_url(str(url))
    host = f"[{parts.host}]" if ":" in parts.host else parts.host
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{host}{port}"


class ProtocolRegistry:
    """Thread-safe record of the HTTP version each origin last answered with."""

    def __init__(self):
        self._versions: dict[str, str] = {}
        self._lock = threading.Lock()

    def record(self, origin: str, http_version: str) -> None:
        with self._lock:
            self._versions[origin] = http_version

    def get(self, origin: str) -> str | None:
        with self._lock:
            return self._versions.get(origin)

    def clear(self) -> None:
        with self._lock:
            self._versions.clear()


protocol_registry = ProtocolRegistry()


@contextmanager
def httpx_http_errors(url: str, repodata_fn: str | None = None):
    """Translate httpx2 exceptions into the conda exceptions requests code raises.

    Args:
        url: The URL being fetched, used in messages.
        repodata_fn: When set, apply ``conda_http_errors`` semantics (404 means
            ``RepodataIsEmpty`` / ``UnavailableInvalidChannel``) with ``url``
            being the subdir URL.
    """
    try:
        yield
    except httpx2.ProxyError as e:
        raise ProxyError() from e
    except httpx2.HTTPStatusError as e:
        status_code = e.response.status_code
        if repodata_fn is not None and status_code == 404:
            from ..gateways.repodata import RepodataIsEmpty, UnavailableInvalidChannel
            from ..models.channel import Channel

            error = (
                UnavailableInvalidChannel
                if url.endswith("/noarch") and not context.allow_non_channel_urls
                else RepodataIsEmpty
            )
            raise error(
                Channel(posixpath.dirname(url)), status_code, response=e.response
            ) from e
        raise _conda_http_error(url, e, e.response) from e
    except httpx2.TransportError as e:
        if isinstance(e.__cause__ or e.__context__, ssl.SSLError) or "SSL" in str(e):
            raise CondaSSLError(
                "Encountered an SSL error. Most likely a certificate verification "
                f"issue.\n\nException: {e}"
            ) from e
        raise _conda_http_error(url, e, None) from e


def _conda_http_error(
    url: str, error: Exception, response: httpx2.Response | None
) -> CondaHTTPError:
    from ..gateways.connection.download import http_error_help_message

    status_code = response.status_code if response is not None else None
    try:
        elapsed = response.elapsed if response is not None else None
    except RuntimeError:  # response not read yet
        elapsed = None
    return CondaHTTPError(
        http_error_help_message(url, status_code),
        url,
        status_code,
        response.reason_phrase if response is not None else None,
        elapsed,
        response,
        caused_by=error,
    )


_client: CondaHttpxClient | None = None
_client_lock = threading.Lock()


def get_client() -> CondaHttpxClient:
    """Return the process-wide client, building it on first use."""
    global _client
    with _client_lock:
        if _client is None:
            _client = build_client()
        return _client


def clear_client() -> None:
    """Close the cached client and forget learned protocols.

    The next ``get_client`` rebuilds from context.
    """
    global _client
    with _client_lock:
        if _client is not None:
            _client.close()
        _client = None
    protocol_registry.clear()
