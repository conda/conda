# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import httpx2
import pytest

from conda._private import httpx_session
from conda._private.httpx_session import (
    CondaRoutingAuth,
    StaticCredentials,
    build_routes,
    find_route,
)
from conda.exceptions import (
    CondaHTTPError,
    CondaSSLError,
    OfflineError,
    PluginError,
    ProxyError,
)

if TYPE_CHECKING:
    from pytest import MonkeyPatch
    from pytest_mock import MockerFixture


class DummyAuth:
    def __init__(self, channel_name):
        self.channel_name = channel_name

    def __call__(self, request):
        request.headers["Authorization"] = f"Bearer {self.channel_name}"
        return request


def routes_for(channel: str):
    return build_routes([{"channel": channel, "auth": "dummy"}], lambda name: DummyAuth)


@pytest.mark.parametrize(
    "url, setting, expect_match",
    [
        (
            "https://repo.some-hostname.com/channel-name",
            "https://repo.some-hostname.com/channel-name",
            True,
        ),
        (
            "https://repo.some-hostname.com/channel-name",
            "https://repo.some-hostname.com/*",
            True,
        ),
        (
            "https://repo.some-hostname.com/channel-name",
            "https://repo.some-hostname.com/another-channel",
            False,
        ),
        (
            "https://repo.anaconda.com/pkgs/main/linux-64/repodata.json",
            "https://repo.anaconda.com/pkgs/main",
            True,
        ),
        (
            "https://repo.example.invalid/pkgs/main/linux-64/repodata.json",
            "https://repo.anaconda.com/pkgs/main",
            False,
        ),
        (
            "http://repo.anaconda.com/pkgs/main/linux-64/repodata.json",
            "https://repo.anaconda.com/pkgs/main",
            False,
        ),
        (
            "https://repo.anaconda.com:8443/pkgs/main/linux-64/repodata.json",
            "https://repo.anaconda.com/pkgs/main",
            False,
        ),
        (
            "https://repo.anaconda.com:443/pkgs/main/linux-64/repodata.json",
            "https://repo.anaconda.com/pkgs/main",
            True,
        ),
        (
            "https://repo.anaconda.com/pkgs/r/linux-64/repodata.json",
            "https://repo.anaconda.com/pkgs/main",
            False,
        ),
        (
            "https://repo.anaconda.com/pkgs/main-extra/linux-64/repodata.json",
            "https://repo.anaconda.com/pkgs/main",
            False,
        ),
        (
            "https://repo.example.invalid/a/b/linux-64/repodata.json",
            "https://repo.example.invalid/a%2Fb",
            False,
        ),
        (
            "https://repo.anaconda.com/pkgs/main/linux-64/repodata.json",
            "defaults",
            True,
        ),
        ("https://repo.some-hostname.com/channel-name", "https://*.com/*", True),
        (
            "https://repo.example.invalid/secure/repodata.json",
            "https://repo.example.invalid/secure/repodata*.json",
            True,
        ),
        (
            "https://repo.example.invalid/secure/noarch/unrelated.conda",
            "https://repo.example.invalid/secure/repodata*.json",
            False,
        ),
        (
            "https://repo.example.invalid/secure/repodata1.json",
            "https://repo.example.invalid/secure/repodata[0-9].json",
            True,
        ),
        ("https://repo.some-hostname.com/channel-name", "http://*.com/*", False),
        ("https://repo.some-hostname.com/channel-name", "*", False),
        (
            "https://repo.some-hostname.com/channel-name",
            "https://repo.some-hostname.com/channel-name/",
            True,
        ),
        (
            "https://repo.some-hostname.com/channel-name/",
            "https://repo.some-hostname.com/channel-name",
            True,
        ),
        ("https://[::1]/channel/noarch/repodata.json", "https://[::1]/channel", True),
        (
            "https://conda.anaconda.org/t/tk-123/pkg/noarch/repodata.json",
            "https://conda.anaconda.org/pkg",
            True,
        ),
        (
            "file:///tmp/repro-channel/noarch/repodata.json",
            "file:///tmp/repro-channel",
            True,
        ),
        (
            "file:///tmp/repro-channel/noarch/repodata.json",
            "file:///tmp/other-channel",
            False,
        ),
        (
            "file:///tmp/repro-channel/noarch/repodata.json",
            "file:///tmp/repro-channel/*",
            True,
        ),
    ],
)
def test_find_route(url, setting, expect_match):
    route = find_route(routes_for(setting), url)
    assert (route is not None) is expect_match


def test_build_routes_last_setting_wins():
    handlers = {"one": DummyAuth, "two": type("Other", (DummyAuth,), {})}
    routes = build_routes(
        [
            {"channel": "https://repo.example.invalid/*", "auth": "one"},
            {"channel": "https://repo.example.invalid/chan", "auth": "two"},
        ],
        handlers.get,
    )
    route = find_route(routes, "https://repo.example.invalid/chan/noarch/repodata.json")
    assert route.auth_handler is handlers["two"]


@pytest.mark.parametrize("setting", [{}, {"channel": None}, {"channel": ""}])
def test_build_routes_skips_missing_channel(setting):
    assert build_routes([setting], lambda name: DummyAuth) == ()


def test_find_route_does_not_construct_channel(mocker: MockerFixture):
    routes = routes_for("defaults")
    spy = mocker.patch("conda.models.channel.Channel")
    find_route(routes, "https://repo.anaconda.com/pkgs/main/noarch/repodata.json")
    spy.assert_not_called()


def make_client(routes=(), credentials=StaticCredentials(), handler=None):
    seen: list[httpx2.Request] = []

    def respond(request):
        seen.append(request)
        return httpx2.Response(200)

    client = httpx2.Client(
        auth=CondaRoutingAuth(routes, credentials),
        transport=httpx2.MockTransport(handler or respond),
    )
    return client, seen


def test_plugin_handler_runs_per_request():
    client, seen = make_client(routes_for("https://repo.example.invalid/chan"))
    client.get("https://repo.example.invalid/chan/noarch/repodata.json")
    client.get("https://repo.example.invalid/chan/linux-64/repodata.json")
    assert [r.headers["Authorization"] for r in seen] == [
        "Bearer https://repo.example.invalid/chan"
    ] * 2


def test_plugin_response_hook_called():
    calls = []

    class HookAuth(DummyAuth):
        def __call__(self, request):
            request.register_hook("response", calls.append)
            return request

    routes = build_routes(
        [{"channel": "https://repo.example.invalid/*", "auth": "x"}],
        lambda name: HookAuth,
    )
    client, _ = make_client(routes)
    client.get("https://repo.example.invalid/chan")
    assert len(calls) == 1 and calls[0].status_code == 200


def test_default_auth_uses_netrc():
    credentials = StaticCredentials(netrc={"repo.example.invalid": ("user", "pw")})
    client, seen = make_client(credentials=credentials)
    client.get("https://repo.example.invalid/chan")
    client.get("https://other.example.invalid/chan")
    assert seen[0].headers["Authorization"] == "Basic dXNlcjpwdw=="
    assert "Authorization" not in seen[1].headers


@pytest.mark.parametrize(
    "url, expected",
    [
        (
            "https://conda.anaconda.org/chan/noarch/repodata.json",
            "https://conda.anaconda.org/t/tk-1/chan/noarch/repodata.json",
        ),
        (
            "https://conda.anaconda.org/t/tk-2/chan/noarch/repodata.json",
            "https://conda.anaconda.org/t/tk-2/chan/noarch/repodata.json",
        ),
        (
            "https://conda.anaconda.org.evil/chan",
            "https://conda.anaconda.org.evil/chan",
        ),
    ],
)
def test_add_anaconda_token(url, expected):
    credentials = StaticCredentials(
        anaconda_tokens=(("https://conda.anaconda.org", "tk-1"),)
    )
    assert credentials.add_anaconda_token(url) == expected


def test_client_injects_plugin_headers(mocker: MockerFixture):
    pm = mocker.patch.object(httpx_session, "context").plugin_manager
    pm.get_cached_session_headers.return_value = {"X-Session": "s"}
    pm.get_cached_request_headers.return_value = {"X-Request": "r", "X-Both": "plugin"}
    seen = []
    client = httpx_session.CondaHttpxClient(
        transport=httpx2.MockTransport(lambda r: seen.append(r) or httpx2.Response(200))
    )
    client.get("https://repo.example.invalid/chan", headers={"X-Both": "caller"})
    assert seen[0].headers["X-Session"] == "s"
    assert seen[0].headers["X-Request"] == "r"
    assert seen[0].headers["X-Both"] == "caller"
    pm.get_cached_request_headers.assert_called_once_with(
        host="repo.example.invalid", path="/chan"
    )


def test_client_rejects_forbidden_plugin_headers(mocker: MockerFixture):
    pm = mocker.patch.object(httpx_session, "context").plugin_manager
    pm.get_cached_session_headers.return_value = {"Host": "evil"}
    pm.get_cached_request_headers.return_value = {}
    client = httpx_session.CondaHttpxClient(
        transport=httpx2.MockTransport(lambda r: httpx2.Response(200))
    )
    with pytest.raises(PluginError):
        client.get("https://repo.example.invalid/chan")


def test_offline_client_raises(monkeypatch: MonkeyPatch):
    monkeypatch.setenv("CONDA_OFFLINE", "true")
    from conda.base.context import reset_context

    reset_context()
    with httpx_session.build_client() as client, pytest.raises(OfflineError):
        client.get("https://repo.example.invalid/chan")


def test_get_client_cached_until_cleared():
    httpx_session.clear_client()
    first = httpx_session.get_client()
    assert httpx_session.get_client() is first
    httpx_session.clear_client()
    assert first.is_closed
    assert httpx_session.get_client() is not first
    httpx_session.clear_client()


def test_build_client_with_transport_applies_channel_auth(mocker: MockerFixture):
    class Denied(Exception):
        pass

    class RaisingAuth(DummyAuth):
        def __call__(self, request):
            super().__call__(request)

            def raise_on_403(response, **kwargs):
                if response.status_code == 403:
                    raise Denied(self.channel_name)

            request.register_hook("response", raise_on_403)
            return request

    ctx = mocker.patch.object(httpx_session, "context")
    ctx.channel_settings = [{"channel": "https://repo.example.invalid/*", "auth": "x"}]
    ctx.plugin_manager.get_auth_handler.return_value = RaisingAuth
    ctx.plugin_manager.get_cached_session_headers.return_value = {}
    ctx.plugin_manager.get_cached_request_headers.return_value = {}
    ctx.add_anaconda_token = False
    ctx.user_agent = "conda/test"

    status = 200
    seen = []

    def respond(request):
        seen.append(request)
        return httpx2.Response(status)

    client = httpx_session.build_client(transport=httpx2.MockTransport(respond))
    assert client.get("https://repo.example.invalid/main/repodata.json").is_success
    assert seen[-1].headers["Authorization"] == "Bearer https://repo.example.invalid/*"
    assert seen[-1].headers["User-Agent"] == "conda/test"

    status = 403
    with pytest.raises(Denied):
        client.get("https://repo.example.invalid/main/repodata.json")


def test_async_client_applies_auth_headers_and_user_agent(mocker: MockerFixture):
    ctx = mocker.patch.object(httpx_session, "context")
    ctx.channel_settings = [{"channel": "https://repo.example.invalid/*", "auth": "x"}]
    ctx.plugin_manager.get_auth_handler.return_value = DummyAuth
    ctx.plugin_manager.get_cached_session_headers.return_value = {"X-Session": "s"}
    ctx.plugin_manager.get_cached_request_headers.return_value = {}
    ctx.add_anaconda_token = False
    ctx.user_agent = "conda/test"
    seen = []

    async def respond(request):
        seen.append(request)
        return httpx2.Response(200)

    async def main():
        transport = httpx2.MockTransport(respond)
        async with httpx_session.build_async_client(transport=transport) as client:
            return await client.get("https://repo.example.invalid/main/x")

    assert asyncio.run(main()).is_success
    assert seen[0].headers["Authorization"] == "Bearer https://repo.example.invalid/*"
    assert seen[0].headers["User-Agent"] == "conda/test"
    assert seen[0].headers["X-Session"] == "s"


def test_offline_async_client_raises(monkeypatch: MonkeyPatch):
    monkeypatch.setenv("CONDA_OFFLINE", "true")
    from conda.base.context import reset_context

    reset_context()

    async def main():
        async with httpx_session.build_async_client() as client:
            await client.get("https://repo.example.invalid/chan")

    with pytest.raises(OfflineError):
        asyncio.run(main())


@pytest.mark.parametrize(
    "url,expected",
    [
        (
            "https://Repo.example.invalid:443/t/tk-1/main",
            "https://repo.example.invalid",
        ),
        ("http://repo.example.invalid:8080/main", "http://repo.example.invalid:8080"),
        ("https://[::1]:8443/main", "https://[::1]:8443"),
    ],
)
def test_origin_of(url, expected):
    assert httpx_session.origin_of(url) == expected


def test_protocol_registry_cleared_with_client():
    httpx_session.protocol_registry.record("https://a.invalid", "HTTP/2")
    assert httpx_session.protocol_registry.get("https://a.invalid") == "HTTP/2"
    httpx_session.clear_client()
    assert httpx_session.protocol_registry.get("https://a.invalid") is None


def raise_in_errors(url, exc, repodata_fn=None):
    with httpx_session.httpx_http_errors(url, repodata_fn):
        raise exc


def status_error(url, status):
    request = httpx2.Request("GET", url)
    response = httpx2.Response(status, request=request)
    return httpx2.HTTPStatusError("err", request=request, response=response)


@pytest.mark.parametrize("status", [401, 403, 404, 500])
def test_httpx_http_errors_status(status):
    url = "https://repo.example.invalid/main/noarch/pkg.msgpack.zst"
    with pytest.raises(CondaHTTPError) as info:
        raise_in_errors(url, status_error(url, status))
    assert info.value._kwargs["status_code"] == status
    # fetch_shards_index inspects the cause's response status
    assert info.value._caused_by.response.status_code == status


def test_httpx_http_errors_repodata_404():
    from conda.gateways.repodata import RepodataIsEmpty

    url = "https://repo.example.invalid/main/linux-64/repodata_shards.msgpack.zst"
    with pytest.raises(RepodataIsEmpty):
        raise_in_errors(url, status_error(url, 404), "repodata_shards.msgpack.zst")


@pytest.mark.parametrize(
    "exc,expected",
    [
        (httpx2.ProxyError("nope"), ProxyError),
        (httpx2.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED]"), CondaSSLError),
        (httpx2.ReadTimeout("slow"), CondaHTTPError),
    ],
)
def test_httpx_http_errors_transport(exc, expected):
    with pytest.raises(expected):
        raise_in_errors("https://repo.example.invalid/x", exc)
