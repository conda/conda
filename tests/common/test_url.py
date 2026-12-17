# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
from __future__ import annotations

from logging import getLogger
from typing import NamedTuple

import pytest

from conda.base.constants import KNOWN_SUBDIRS
from conda.base.context import context
from conda.common.url import (
    Url,
    add_username_and_password,
    is_ip_address,
    is_ipv6_address,
    is_url,
    maybe_add_auth,
    remove_credentials,
    split_conda_url_easy_parts,
    split_platform,
    split_scheme_auth_token,
    url_to_s3_info,
    urlparse,
)

log = getLogger(__name__)


@pytest.mark.parametrize(
    "url,expected_url,platform",
    [
        (
            "file:///tmp/example/osx-arm64/conda-bld",
            "file:///tmp/example/osx-arm64/conda-bld",
            None,
        ),
        (
            "file:///tmp/example/osx-arm64/conda-bld/",
            "file:///tmp/example/osx-arm64/conda-bld",
            None,
        ),
        (
            "file:///tmp/example/osx-arm64/conda-bld/osx-arm64",
            "file:///tmp/example/osx-arm64/conda-bld",
            "osx-arm64",
        ),
        (
            "file:///tmp/example/osx-arm64/conda-bld/noarch/",
            "file:///tmp/example/osx-arm64/conda-bld",
            "noarch",
        ),
        (
            "https://example.test/linux-64-backup/channel/linux-64",
            "https://example.test/linux-64-backup/channel",
            "linux-64",
        ),
        (
            "https://example.test/channel/LINUX-64",
            "https://example.test/channel",
            "LINUX-64",
        ),
        ("defaults/linux-64", "defaults", "linux-64"),
        (
            "https://example.test/channel?source=/linux-64",
            "https://example.test/channel?source=/linux-64",
            None,
        ),
        (
            "https://example.test/channel#linux-64/noarch",
            "https://example.test/channel#linux-64/noarch",
            None,
        ),
        (
            "https://example.test/channel/linux-64?source=/noarch#fragment",
            "https://example.test/channel?source=/noarch#fragment",
            "linux-64",
        ),
    ],
)
def test_split_platform_preserves_parent_directories(url, expected_url, platform):
    assert split_platform(KNOWN_SUBDIRS, url) == (expected_url, platform)


@pytest.mark.parametrize(
    "filename",
    [
        "package-1.0-0.conda",
        "package-1.0-0.tar.bz2",
        "repodata.json",
        "repodata.json.zst",
        "repodata_shards.msgpack.zst",
    ],
)
def test_split_platform_before_filename(filename):
    url = f"https://example.test/linux-64/channel/noarch/{filename}"
    assert split_platform(KNOWN_SUBDIRS, url) == (
        f"https://example.test/linux-64/channel/{filename}",
        "noarch",
    )


@pytest.mark.parametrize(
    "suffix,platform,filename,path,query",
    [
        ("/channel", None, None, "/channel", ""),
        ("/channel/linux-64", "linux-64", None, "/channel", ""),
        ("/channel.json/linux-64", "linux-64", "channel.json", "", ""),
        ("/linux-64/conda-bld", None, None, "/linux-64/conda-bld", ""),
        (
            "/linux-64/conda-bld/noarch/package-1.0-0.conda",
            "noarch",
            "package-1.0-0.conda",
            "/linux-64/conda-bld",
            "",
        ),
        (
            "/channel/noarch/repodata.json.zst",
            "noarch",
            "repodata.json.zst",
            "/channel",
            "",
        ),
        (
            "/channel/noarch/package-1.0-0.conda?download=1",
            "noarch",
            None,
            "/channel/package-1.0-0.conda",
            "download=1",
        ),
        (
            "/channel/noarch/package-1.0-0.conda#fragment",
            "noarch",
            None,
            "/channel/package-1.0-0.conda",
            "",
        ),
        (
            "/channel/noarch?filename=repodata.json",
            "noarch",
            "channel?filename=repodata.json",
            "",
            "",
        ),
    ],
)
def test_split_conda_url_preserves_parts(
    mocker, suffix, platform, filename, path, query
):
    url = f"https://user:pass@example.test:8443/t/test-token{suffix}"
    split_conda_url_easy_parts(KNOWN_SUBDIRS, url)
    extractor_discovery = mocker.spy(context.plugin_manager, "get_package_extractors")

    assert split_conda_url_easy_parts(KNOWN_SUBDIRS, url) == (
        "https",
        "user:pass",
        "test-token",
        platform,
        filename,
        "example.test",
        8443,
        path,
        query,
    )
    assert extractor_discovery.call_count <= 1


def test_maybe_add_auth():
    url = "http://www.conda.io:80/some/path.html?query1=1&query2=2"
    new_url = maybe_add_auth(url, "usr:ps")
    assert new_url == "http://usr:ps@www.conda.io:80/some/path.html?query1=1&query2=2"

    url = "http://www.conda.io:80/some/path.html?query1=1&query2=2"
    new_url = maybe_add_auth(url, "usr:ps", force=True)
    assert new_url == "http://usr:ps@www.conda.io:80/some/path.html?query1=1&query2=2"

    url = "http://usr2:ps2@www.conda.io:80/some/path.html?query1=1&query2=2"
    new_url = maybe_add_auth(url, "usr:ps")
    assert new_url == "http://usr2:ps2@www.conda.io:80/some/path.html?query1=1&query2=2"

    url = "http://usr2:ps2@www.conda.io:80/some/path.html?query1=1&query2=2"
    new_url = maybe_add_auth(url, "usr:ps", force=True)
    assert new_url == "http://usr:ps@www.conda.io:80/some/path.html?query1=1&query2=2"


def test_add_username_and_pass_to_url():
    url = "http://www.conda.io:80/some/path.html?query1=1&query2=2"
    new_url = add_username_and_password(url, "usr", "some*/weird pass")
    assert (
        new_url
        == "http://usr:some%2A%2Fweird%20pass@www.conda.io:80/some/path.html?query1=1&query2=2"
    )


def test_is_url():
    assert is_url("http://usr2:ps2@www.conda.io:80/some/path.html?query1=1&query2=2")
    assert is_url("s3://some/bucket.name")
    assert is_url("file:///some/local/path")

    assert not is_url("../../../some/relative/path")
    assert not is_url("/some/absolute/path")
    assert not is_url("another_path.tar.bz2")
    assert not is_url("just-a-directory-maybe")
    assert not is_url("~/.ssh/super-secret")


def test_is_ipv6_address():
    assert is_ipv6_address("::1") is True
    assert is_ipv6_address("2001:db8:85a3::370:7334") is True
    assert is_ipv6_address("1234:" * 7 + "1234") is True
    assert is_ipv6_address("192.168.10.10") is False
    assert is_ipv6_address("1234:" * 8 + "1234") is False


def test_is_ip_address():
    assert is_ip_address("192.168.10.10") is True
    assert is_ip_address("::1") is True
    assert is_ip_address("www.google.com") is False


class UrlTest(NamedTuple):
    """simplified test version of Url object; mainly used for passing in groups of test parameters"""

    scheme: str = ""
    path: str = ""
    query: str = ""
    fragment: str = ""
    username: str = None
    password: str = None
    hostname: str = None
    port: int | str = None
    netloc: str = None


URLPARSE_TEST_DATA = [
    (
        "192.168.1.1:8080/path/to/resource",
        UrlTest(
            scheme="",
            hostname="192.168.1.1",
            port=8080,
            path="/path/to/resource",
            netloc="192.168.1.1:8080",
        ),
    ),
    (
        "https://conda.io/happy/path",
        UrlTest(
            scheme="https", hostname="conda.io", path="/happy/path", netloc="conda.io"
        ),
    ),
    (
        "file:///opt/happy/path",
        UrlTest(scheme="file", path="/opt/happy/path", netloc=None),
    ),
    (
        "https://u:p@conda.io/t/x1029384756/more/path",
        UrlTest(
            scheme="https",
            hostname="conda.io",
            path="/t/x1029384756/more/path",
            username="u",
            password="p",
            netloc="conda.io",
        ),
    ),
]


@pytest.mark.parametrize("test_url_str,exp_url_obj", URLPARSE_TEST_DATA)
def test_urlparse(test_url_str, exp_url_obj):
    """Tests a variety of different use cases for `conda.common.url.urlparse`."""
    answer = urlparse(test_url_str)

    for attr in exp_url_obj._fields:
        assert getattr(answer, attr) == getattr(exp_url_obj, attr)

    assert str(answer) == test_url_str


URL_OBJ_UNPARSE_DATA = [
    (
        UrlTest(scheme="http", hostname="conda.io", path="/path/to/somewhere"),
        "http://conda.io/path/to/somewhere",
    ),
    (
        UrlTest(
            scheme="https",
            hostname="conda.io",
            username="user",
            password="pass",
            path="/path/to/somewhere",
        ),
        "https://user:pass@conda.io/path/to/somewhere",
    ),
    (UrlTest(scheme="file", path="/opt/happy/path"), "file:///opt/happy/path"),
    (
        UrlTest(scheme="file", path="path/to/something.txt"),
        "file:///path/to/something.txt",
    ),
]


@pytest.mark.parametrize("test_url_obj, expected_url", URL_OBJ_UNPARSE_DATA)
def test_url_obj_unparse(test_url_obj, expected_url):
    """Tests the variety of object instantiations for the `conda.common.url.Url`."""
    # `netloc` is a computed property on `Url`, not a constructor argument.
    fields = test_url_obj._asdict()
    fields.pop("netloc")
    url_obj = Url(**fields)

    assert str(url_obj) == expected_url


def test_split_scheme_auth_token():
    answer = split_scheme_auth_token("https://u:p@conda.io/t/x1029384756/more/path")
    assert answer == ("conda.io/more/path", "https", "u:p", "x1029384756")


def test_url_to_s3_info():
    answer = url_to_s3_info("s3://bucket-name.bucket/here/is/the/key")
    assert answer == ("bucket-name.bucket", "/here/is/the/key")


@pytest.mark.parametrize(
    "url,expected",
    [
        pytest.param(
            "https://conda.anaconda.org/t/tk-123-456/chan/noarch/a-1.0-0.conda",
            "https://conda.anaconda.org/chan/noarch/a-1.0-0.conda",
            id="token",
        ),
        pytest.param(
            "https://conda.anaconda.org/t/<TOKEN>/chan/noarch/a-1.0-0.conda",
            "https://conda.anaconda.org/chan/noarch/a-1.0-0.conda",
            id="masked-token",
        ),
        pytest.param(
            "https://user:secret@example.com:8080/chan/noarch/a-1.0-0.conda",
            "https://example.com:8080/chan/noarch/a-1.0-0.conda",
            id="basic-auth",
        ),
        pytest.param(
            "https://user:secret@example.com/t/tk-123-456/chan/noarch/a-1.0-0.conda",
            "https://example.com/chan/noarch/a-1.0-0.conda",
            id="basic-auth-and-token",
        ),
        pytest.param(
            "https://example.com/chan/noarch/a-1.0-0.conda",
            "https://example.com/chan/noarch/a-1.0-0.conda",
            id="no-credentials",
        ),
        pytest.param(
            "file:///tmp/local%20channel/noarch/a-1.0-0.conda",
            "file:///tmp/local%20channel/noarch/a-1.0-0.conda",
            id="file",
        ),
    ],
)
def test_remove_credentials(url: str, expected: str):
    assert remove_credentials(url) == expected
