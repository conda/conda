# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""
Strongly related to subdir_data / test_subdir_data.
"""

from __future__ import annotations

import datetime
import json
import math
import subprocess
import sys
import time
from pathlib import Path
from textwrap import dedent
from typing import TYPE_CHECKING

import pytest

from conda.base.constants import REPODATA_FN
from conda.base.context import context, reset_context
from conda.exceptions import (
    CondaDependencyError,
    CondaHTTPError,
    CondaSSLError,
    ProxyError,
    UnavailableInvalidChannel,
)
from conda.gateways.connection import (
    HTTPError,
    InvalidSchema,
    RequestsProxyError,
    Response,
    SSLError,
)
from conda.gateways.repodata import (
    ETAG_KEY,
    FORMAT_JSON,
    FORMAT_SHARDS,
    CondaRepoInterface,
    RepodataCache,
    RepodataFetch,
    RepodataIsEmpty,
    RepodataState,
    conda_http_errors,
    get_cache_control_max_age,
)
from conda.models.channel import Channel

if TYPE_CHECKING:
    from socket import socket

    from pytest import MonkeyPatch
    from pytest_mock import MockerFixture


def test_save(tmp_path):
    """Check regular cache save, load operations."""
    TEST_DATA = "{}"
    cache = RepodataCache(tmp_path / "lockme", "repodata.json")
    cache.save(TEST_DATA)

    assert cache.load() == TEST_DATA

    state = dict(cache.state)

    json_stat = cache.cache_path_json.stat()

    time.sleep(0.1)  # may be necessary on Windows for time.time_ns() to advance

    # update last-checked-timestamp in metadata file
    cache.refresh()

    # repodata.json's mtime should be equal
    json_stat2 = cache.cache_path_json.stat()
    assert json_stat.st_mtime_ns == json_stat2.st_mtime_ns

    state2 = dict(cache.state)

    assert state2 != state

    # force reload repodata, metadata file from disk
    cache.load()
    state3 = dict(cache.state)

    assert state3 == state2


@pytest.mark.parametrize(
    "url,expected",
    (
        ("https://user:password@example.com/win-64", "https://example.com/win-64"),
        (
            "https://conda.anaconda.org/t/token/win-64",
            "https://conda.anaconda.org/t/<TOKEN>/win-64",
        ),
    ),
)
def test_cache_state_does_not_store_credentials(tmp_path, url, expected):
    cache = RepodataCache(tmp_path / "cache", "repodata.json")
    cache.state["url"] = url

    cache.save("{}")
    state = json.loads(cache.cache_path_state.read_text())
    assert state["url"] == expected

    cache.refresh()
    state = json.loads(cache.cache_path_state.read_text())
    assert state["url"] == expected


def test_stale(tmp_path, mocker: MockerFixture):
    """RepodataCache should understand cache-control and modified time versus now."""
    TEST_DATA = "{}"
    now_ns = 1_800_000_000 * 10**9
    mocker.patch("conda.gateways.repodata.time.time_ns", return_value=now_ns)
    cache = RepodataCache(tmp_path / "cacheme", "repodata.json")
    last_modified = "Thu, 26 Jan 2023 19:34:01 GMT"
    cache.state.mod = last_modified
    cache_control = "public, max-age=30"
    cache.state.cache_control = cache_control
    etag = '"unambiguous-etag"'
    cache.state.etag = etag
    cache.save(TEST_DATA)

    cache.load()
    assert not cache.stale()
    assert cache.timeout() == 30

    # backdate
    cache.state["refresh_ns"] = now_ns - (60 * 10**9)  # type: ignore
    cache.cache_path_state.write_text(json.dumps(dict(cache.state)))
    assert cache.load() == TEST_DATA
    assert cache.stale()
    assert cache.timeout() == -30

    # lesser backdate.
    # excercise stale paths.
    original_ttl = context.local_repodata_ttl
    try:
        cache.state["refresh_ns"] = now_ns - (31 * 10**9)  # type: ignore
        for ttl, expected, timeout in (
            (0, True, -31),
            (1, True, -1),
            (60, False, 29),
        ):
            # < 1 means max-age: 0; 1 means use cache header; >1 means use
            # local_repodata_ttl
            context.local_repodata_ttl = ttl  # type: ignore
            assert cache.stale() is expected
            assert cache.timeout() == timeout
    finally:
        context.local_repodata_ttl = original_ttl

    # since state's mtime_ns matches repodata.json stat(), these will be preserved
    assert cache.state.mod == last_modified
    assert cache.state.cache_control == cache_control
    assert cache.state.etag == etag

    # XXX rewrite state without replacing repodata.json, assert still stale...

    # mismatched mtime empties cache headers
    state = dict(cache.state)
    assert state[ETAG_KEY]
    assert cache.state.etag
    state["mtime_ns"] = 0
    cache.cache_path_state.write_text(json.dumps(state))
    cache.load_state()
    assert not cache.state.mod
    assert not cache.state.etag

    # if we don't match stat then load_state will clear the test "mod" value
    json_stat = cache.cache_path_json.stat()

    # check type problems
    json_types = (None, True, False, 0, 0.5, math.nan, {}, "a string")
    for example in json_types:
        cache.state["cache_control"] = example
        cache.stale()

        # change wrongly-typed mod to empty string
        cache.cache_path_state.write_text(
            json.dumps(
                {
                    "mod": example,
                    "mtime_ns": json_stat.st_mtime_ns,
                    "size": json_stat.st_size,
                }
            )
        )
        state = cache.load_state()
        assert state.mod == "" or isinstance(example, str)

    # preserve correct mod
    cache.cache_path_state.write_text(
        json.dumps(
            {
                "mod": "some",
                "mtime_ns": json_stat.st_mtime_ns,
                "size": json_stat.st_size,
            }
        )
    )
    state = cache.load_state()
    assert state.mod == "some"


def test_repodata_state_has_format():
    # wrong has_zst format
    state = RepodataState(
        "", "", "", dict={"has_zst": {"last_checked": "Tuesday", "value": 0}}
    )
    value, dt = state.has_format("zst")
    assert value is False
    assert isinstance(dt, datetime.datetime)
    assert "has_zst" not in state

    # no has_zst information
    state = RepodataState("", "", "")
    value, dt = state.has_format("zst")
    assert value is True
    assert dt is None  # is this non-datetime type what we want?

    state.set_has_format("zst", True)
    value, dt = state.has_format("zst")
    assert value is True
    assert isinstance(dt, datetime.datetime)
    assert "has_zst" in state

    state.set_has_format("zst", False)
    value, dt = state.has_format("zst")
    assert value is False
    assert isinstance(dt, datetime.datetime)
    assert "has_zst" in state


def test_coverage_conda_http_errors(monkeypatch: MonkeyPatch):
    class Response:
        def __init__(self, status_code):
            self.status_code = status_code

    with (
        pytest.raises(ProxyError),
        conda_http_errors("https://conda.anaconda.org", "repodata.json"),
    ):
        raise RequestsProxyError()

    with (
        pytest.raises(CondaDependencyError),
        conda_http_errors("https://conda.anaconda.org", "repodata.json"),
    ):
        raise InvalidSchema("SOCKS")

    with (
        pytest.raises(InvalidSchema),
        conda_http_errors("https://conda.anaconda.org", "repodata.json"),
    ):
        raise InvalidSchema("shoes")  # not a SOCKS problem

    with (
        pytest.raises(CondaSSLError),
        conda_http_errors("https://conda.anaconda.org", "repodata.json"),
    ):
        raise SSLError()

    # strange url-ends-with-noarch-specific behavior
    with (
        pytest.raises(UnavailableInvalidChannel),
        conda_http_errors("https://conda.anaconda.org/noarch", "repodata.json"),
    ):
        raise HTTPError(response=Response(404))

    monkeypatch.setenv("CONDA_ALLOW_NON_CHANNEL_URLS", "1")
    reset_context()
    with (
        pytest.raises(RepodataIsEmpty),
        conda_http_errors("https://conda.anaconda.org/noarch", "repodata.json"),
    ):
        raise HTTPError(response=Response(404))

    # 403 should have context-aware error messages (unlike 404)
    # Test 403 on anaconda.org channel
    with (
        pytest.raises(CondaHTTPError, match="do not have permission"),
        conda_http_errors("https://conda.anaconda.org/noarch", "repodata.json"),
    ):
        raise HTTPError(response=Response(403))

    # Test 403 with a token - should trigger a different message
    with (
        pytest.raises(CondaHTTPError, match="insufficient permissions"),
        conda_http_errors(
            "/t/dh-73683400-b3ee-4f87-ade8-37de6d395bdb/conda-forge/noarch",
            "repodata.json",
        ),
    ):
        raise HTTPError(response=Response(403))

    # Test 403 on non-anaconda URL
    monkeypatch.setenv("CONDA_ALLOW_NON_CHANNEL_URLS", "1")
    reset_context()
    with (
        pytest.raises(CondaHTTPError, match="do not have permission"),
        conda_http_errors("https://example.org/main/linux-64", "repodata.json"),
    ):
        context.channel_alias.location = "xyzzy"
        raise HTTPError(response=Response(403))

    reset_context()

    # A variety of helpful error messages should follow
    with (
        pytest.raises(CondaHTTPError, match="invalid credentials"),
        conda_http_errors("https://conda.anaconda.org/noarch", "repodata.json"),
    ):
        raise HTTPError(response=Response(401))

    # A (random uuid) token should trigger a different message.
    with (
        pytest.raises(CondaHTTPError, match="token"),
        conda_http_errors(
            "/t/dh-73683400-b3ee-4f87-ade8-37de6d395bdb/conda-forge/noarch",
            "repodata.json",
        ),
    ):
        raise HTTPError(response=Response(401))

    # monkeypatch plus reset context to restore state
    monkeypatch.setenv("CONDA_ALLOW_NON_CHANNEL_URLS", "1")
    reset_context()
    with (
        pytest.raises(CondaHTTPError, match="The credentials"),
        conda_http_errors("https://conda.anaconda.org/noarch", "repodata.json"),
    ):
        context.channel_alias.location = "xyzzy"
        raise HTTPError(response=Response(401))

    reset_context()

    # was the context reset properly?
    assert context.channel_alias.location != "xyzzy"

    # Oh no
    with (
        pytest.raises(CondaHTTPError, match="A 500-type"),
        conda_http_errors("https://repo.anaconda.com/main/linux-64", "repodata.json"),
    ):
        raise HTTPError(response=Response(500))

    # Ask to unblock URL
    with (
        pytest.raises(CondaHTTPError, match="blocked"),
        conda_http_errors("https://repo.anaconda.com/main/linux-64", "repodata.json"),
    ):
        raise HTTPError(response=Response(418))

    # Just an error
    with (
        pytest.raises(CondaHTTPError, match="An HTTP error"),
        conda_http_errors("https://example.org/main/linux-64", "repodata.json"),
    ):
        raise HTTPError(response=Response(418))

    # Don't know how to configure "context.channel_alias not in url"


def test_ssl_unavailable_error_message():
    try:
        # OpenSSL appears to be unavailable
        with (
            pytest.raises(CondaSSLError, match="unavailable"),
            conda_http_errors("https://conda.anaconda.org", "repodata.json"),
        ):
            sys.modules["ssl"] = None  # type: ignore
            raise SSLError()
    finally:
        del sys.modules["ssl"]


def test_repodata_fetch_formats(
    package_server: socket,
    tmp_path: Path,
    temp_package_cache: Path,
    package_repository_base: Path,
):
    """
    Test that repodata fetch can return parsed or Path.
    """
    assert temp_package_cache.exists()

    host, port = package_server.getsockname()
    base = f"http://{host}:{port}/test"
    channel_url = f"{base}/osx-64"

    # we always check for *and create* a writable cache dir before fetch
    cache_path_base = tmp_path / "fetch_formats" / "xyzzy"
    cache_path_base.parent.mkdir(exist_ok=True)

    channel = Channel(channel_url)

    fetch = RepodataFetch(
        cache_path_base, channel, REPODATA_FN, repo_interface_cls=CondaRepoInterface
    )

    assert isinstance(fetch.cache_path_state, Path)  # coverage

    a, state = fetch.fetch_latest_parsed()
    b, state = fetch.fetch_latest_path()

    assert a == json.loads(b.read_text())

    assert isinstance(state, RepodataState)


@pytest.mark.parametrize("cache_mode", ["OFFLINE", "USE_INDEX_CACHE"])
def test_repodata_fetch_path_without_cached_metadata(
    tmp_path: Path, monkeypatch: MonkeyPatch, cache_mode: str
):
    monkeypatch.setenv(f"CONDA_{cache_mode}", "true")
    reset_context()
    fetch = RepodataFetch(
        tmp_path / "cache",
        Channel("https://example.invalid/noarch"),
        REPODATA_FN,
        repo_interface_cls=CondaRepoInterface,
    )

    path, state = fetch.fetch_latest_path()
    del fetch

    assert json.loads(path.read_text()) == {}
    assert not (tmp_path / "cache.json").exists()
    assert not (tmp_path / "cache.info.json").exists()
    assert state == {}


@pytest.mark.parametrize("as_text", [True, False], ids=["str", "dict"])
def test_repodata_fetch_path_preserves_uncached_metadata(
    tmp_path: Path, mocker: MockerFixture, as_text: bool
):
    fetch = RepodataFetch(
        tmp_path / "cache",
        Channel("https://example.invalid/noarch"),
        REPODATA_FN,
        repo_interface_cls=CondaRepoInterface,
    )
    repodata = {"info": {"description": "日本語"}, "packages": {}}
    raw_repodata = json.dumps(repodata, ensure_ascii=False)
    expected_state = fetch.repo_cache.state
    mocker.patch.object(
        fetch,
        "fetch_latest",
        return_value=(raw_repodata if as_text else repodata, expected_state),
    )

    path, state = fetch.fetch_latest_path()

    assert json.loads(path.read_bytes()) == repodata
    if as_text:
        assert path.read_bytes() == raw_repodata.encode("utf-8")
    assert state is expected_state
    assert not fetch.cache_path_json.exists()


def test_repodata_fetch_temporary_path_cleanup(
    tmp_path: Path, monkeypatch: MonkeyPatch
):
    monkeypatch.setenv("CONDA_OFFLINE", "true")
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            dedent("""\
                import sys
                from pathlib import Path
                from conda.base.constants import REPODATA_FN
                from conda.gateways.repodata import CondaRepoInterface, RepodataFetch
                from conda.models.channel import Channel

                fetch = RepodataFetch(
                    Path(sys.argv[1]), Channel("https://example.invalid/noarch"),
                    REPODATA_FN, repo_interface_cls=CondaRepoInterface,
                )
                path, _ = fetch.fetch_latest_path()
                del fetch
                assert path.read_text() == "{}"
                path.with_suffix(".solv").write_bytes(b"solver cache")
                print(path)
                """),
            str(tmp_path / "cache"),
        ],
        capture_output=True,
        text=True,
        check=True,
    )

    assert not Path(result.stdout.strip()).parent.exists()


@pytest.mark.parametrize("cache_mode", ["OFFLINE", "USE_INDEX_CACHE"])
def test_repodata_fetch_path_does_not_cache_empty_offline_result(
    package_server: socket,
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    cache_mode: str,
):
    host, port = package_server.getsockname()
    fetch = RepodataFetch(
        tmp_path / "cache",
        Channel(f"http://{host}:{port}/test/osx-64"),
        REPODATA_FN,
        repo_interface_cls=CondaRepoInterface,
    )
    monkeypatch.setenv(f"CONDA_{cache_mode}", "true")
    monkeypatch.setenv("CONDA_LOCAL_REPODATA_TTL", "3600")
    reset_context()

    empty_path, _ = fetch.fetch_latest_path()
    assert json.loads(empty_path.read_text()) == {}

    monkeypatch.setenv(f"CONDA_{cache_mode}", "false")
    reset_context()
    path, state = fetch.fetch_latest_path()

    assert path == fetch.cache_path_json
    assert json.loads(path.read_text())["packages"]
    assert state["size"] == path.stat().st_size
    assert json.loads(empty_path.read_text()) == {}


def test_repodata_fetch_path_with_shards_only(tmp_path: Path):
    fetch = RepodataFetch(
        tmp_path / "cache",
        Channel("https://example.invalid/noarch"),
        REPODATA_FN,
        repo_interface_cls=CondaRepoInterface,
    )
    cache = fetch.repo_cache
    cache.state.set_has_format(FORMAT_JSON, False)
    cache.state.set_has_format(FORMAT_SHARDS, True)
    cache.save(b"shards")
    previous_state = cache.cache_path_state.read_bytes()

    path, state = fetch.fetch_latest_path()

    assert json.loads(path.read_text()) == {}
    assert not cache.cache_path_json.exists()
    assert cache.cache_path_shards.read_bytes() == b"shards"
    assert cache.cache_path_state.read_bytes() == previous_state
    assert state.has_format(FORMAT_JSON)[0] is False


@pytest.mark.parametrize("use_network", [False, True])
@pytest.mark.parametrize("use_index", ["false", "true"])
def test_repodata_fetch_cached(
    use_index: str,
    use_network: bool,
    package_server,
    tmp_path,
    monkeypatch: MonkeyPatch,
):
    """
    An empty cache should return an empty result instead of an error, when
    CONDA_USE_INDEX is enabled.
    """

    # real network but 404, avoids socket timeouts
    if use_network:
        host, port = package_server.getsockname()
        channel_url = f"http://{host}:{port}/notfound"
    else:
        channel_url = "file:///path/does/not/exist"

    monkeypatch.setenv("CONDA_USE_INDEX", use_index)

    # we always check for *and create* a writable cache dir before fetch
    cache_path_base = tmp_path / "fetch_cached"
    cache_path_base.parent.mkdir(exist_ok=True)

    # due to the way we handle file:/// urls, this test will pass whether or
    # not use_index is true or false. Will it exercise different code paths?
    channel = Channel(channel_url)

    fetch = RepodataFetch(
        cache_path_base, channel, REPODATA_FN, repo_interface_cls=CondaRepoInterface
    )

    # strangely never throws unavailable exception?
    repodata, state = fetch.fetch_latest_parsed()

    assert repodata == {}
    for key in "mtime_ns", "size", "refresh_ns":
        state.pop(key)
    assert state == {}


def test_repodata_fetch_jsondecodeerror(tmp_path):
    """
    Show that repodata's JSONDecodeError contains sample of bad data.
    """

    channel_url = "file:///path/does/not/exist"

    class UndecodeableRepodataFetch(RepodataFetch):
        def fetch_latest(self):
            return "not json", {}

    fetch = UndecodeableRepodataFetch(
        tmp_path,
        Channel(channel_url),
        REPODATA_FN,
        repo_interface_cls=CondaRepoInterface,
    )

    with pytest.raises(json.JSONDecodeError, match="not json"):
        fetch.fetch_latest_parsed()


def test_get_cache_control_max_age():
    """
    Test that we are robust against None cache-control-max-age
    """
    assert get_cache_control_max_age('cache_control = "public, max-age=30"') == 30
    assert get_cache_control_max_age(None) == 0


def test_classic_soft_404_records_no_repodata_json(tmp_path, mocker):
    """Record has_json False when classic 404s and shards are known."""
    channel = Channel("http://example.com/linux-64")
    mocker.patch.object(
        CondaRepoInterface,
        "repodata",
        side_effect=RepodataIsEmpty(channel, 404, response=None),
    )
    fetch = RepodataFetch(
        tmp_path / "cache",
        channel,
        REPODATA_FN,
        repo_interface_cls=CondaRepoInterface,
    )
    fetch.repo_cache.state.set_has_format(FORMAT_SHARDS, True)
    fetch.repo_cache.save(b"shards")
    assert not fetch.repo_cache.cache_path_json.exists()
    fetch.fetch_latest()
    state = fetch.repo_cache.load_state()
    assert state.has_format(FORMAT_JSON)[0] is False
    assert "has_json" in state
    assert "has_repodata_json" not in state


def test_classic_noarch_404_records_no_repodata_json(tmp_path, mocker):
    """Record has_json False when noarch classic 404s and shards are known."""
    channel = Channel("http://example.com/noarch")
    mocker.patch.object(
        CondaRepoInterface,
        "repodata",
        side_effect=UnavailableInvalidChannel(channel, 404, response=None),
    )
    fetch = RepodataFetch(
        tmp_path / "cache",
        channel,
        REPODATA_FN,
        repo_interface_cls=CondaRepoInterface,
    )
    fetch.repo_cache.state.set_has_format(FORMAT_SHARDS, True)
    fetch.repo_cache.save(b"shards")
    with pytest.raises(UnavailableInvalidChannel):
        fetch.fetch_latest()
    assert fetch.repo_cache.load_state().has_format(FORMAT_JSON)[0] is False


@pytest.mark.parametrize(
    "cached,headers",
    [
        pytest.param(
            "{}", {"If-None-Match": "etag", "If-Modified-Since": "mod"}, id="json"
        ),
        pytest.param(b"shards", {}, id="shards"),
    ],
)
def test_validators_need_cached_json(tmp_path, mocker, cached, headers):
    """Without repodata.json, the state may describe the shards index."""
    session = mocker.patch("conda.gateways.repodata.get_session").return_value
    session.get.return_value = Response()
    session.get.return_value.status_code = 200
    session.get.return_value._content = b"{}"
    fetch = RepodataFetch(
        tmp_path / "cache",
        Channel("http://example.com/noarch"),
        REPODATA_FN,
        repo_interface_cls=CondaRepoInterface,
    )
    cache = fetch.repo_cache
    cache.state.etag = "etag"
    cache.state.mod = "mod"
    cache.save(cached)
    cache.refresh(refresh_ns=1)

    fetch.fetch_latest()

    assert session.get.call_args.kwargs["headers"] == headers


def test_fetch_latest_is_skipped_when_repodata_json_False(tmp_path, mocker):
    """Test network calls are skipped when shards are cached and repodata_json set False"""
    channel = Channel("http://example.com/noarch")

    fetch = RepodataFetch(
        tmp_path / "cache",
        channel,
        REPODATA_FN,
        repo_interface_cls=CondaRepoInterface,
    )
    cache = fetch.repo_cache
    cache.state.set_has_format(FORMAT_JSON, False)
    cache.state.set_has_format(FORMAT_SHARDS, True)
    cache.save(b"shards")

    repodata = mocker.patch.object(CondaRepoInterface, "repodata")
    raw, state = fetch.fetch_latest()

    assert raw == "{}"
    assert repodata.call_count == 0
