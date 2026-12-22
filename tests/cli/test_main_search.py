# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
from __future__ import annotations

import re
from contextlib import contextmanager
from shutil import copytree
from typing import TYPE_CHECKING

import pytest
import requests

from conda.base.context import context, reset_context
from conda.cli.main_search import _pretty_record_format, pretty_record
from conda.common.serialize import json
from conda.exceptions import NoChannelsConfiguredError, PackagesNotFoundError
from conda.models.records import PackageRecord

if TYPE_CHECKING:
    from pathlib import Path

    from pytest import MonkeyPatch
    from pytest_mock import MockerFixture

    from conda.testing.fixtures import (
        CondaCLIFixture,
        HttpTestServerFixture,
        TmpRepodataChannelFixture,
    )

# all tests in this file are integration tests
pytestmark = [pytest.mark.integration]


@pytest.mark.flaky(reruns=5)
def test_search_0(conda_cli: CondaCLIFixture):
    # searching for everything is quite slow; search without name, few
    # matching packages. py_3 is not a special build tag, but there are just
    # a few of them in defaults.
    stdout, stderr, err = conda_cli(
        "search",
        "*[build=py_3]",
        "--json",
        "--override-channels",
        "--channel",
        "defaults",
    )
    assert not stderr
    assert not err

    parsed = json.loads(stdout.strip())

    # happens to have py_3 build in noarch
    package_name = "pydotplus"

    assert isinstance(parsed, dict)
    assert isinstance(parsed[package_name], list)
    assert isinstance(parsed[package_name][0], dict)
    assert {"build", "channel", "fn", "version"} <= set(parsed[package_name][0])
    assert parsed[package_name][0]["build"] == "py_3"


@pytest.mark.flaky(reruns=5)
def test_search_1(conda_cli: CondaCLIFixture):
    stdout, stderr, err = conda_cli(
        "search",
        "ipython",
        "--json",
        "--override-channels",
        "--channel",
        "defaults",
    )
    parsed = json.loads(stdout.strip())
    assert isinstance(parsed, dict)
    assert not stderr
    assert not err


@pytest.mark.flaky(reruns=5)
@pytest.mark.parametrize(
    "sharded",
    (
        "true",
        "false",
    ),
)
def test_search_1_conda_forge(
    sharded: str, monkeypatch: MonkeyPatch, conda_cli: CondaCLIFixture
):
    monkeypatch.setenv("CONDA_REPODATA_USE_SHARDS", sharded)
    reset_context()

    stdout, stderr, err = conda_cli(
        "search",
        "ipython",
        "--json",
        "--override-channels",
        "--channel",
        "conda-forge",
    )
    parsed = json.loads(stdout.strip())
    assert isinstance(parsed, dict)
    assert not stderr
    assert not err


@pytest.mark.parametrize(
    "package",
    [
        pytest.param("python", id="exact"),
        pytest.param("ython", id="wildcard"),
    ],
)
@pytest.mark.flaky(reruns=5)
def test_search_2(conda_cli: CondaCLIFixture, package: str):
    stdout, stderr, err = conda_cli(
        "search",
        package,
        "--override-channels",
        "--channel",
        "defaults",
    )
    # python                        3.8.11      hbdb9e5c_5  pkgs/main
    assert re.search(r"(python)\s+(\d+\.\d+\.\d+)\s+(\w+)\s+(pkgs/main)", stdout)
    assert not stderr
    assert not err


@pytest.mark.flaky(reruns=5)
def test_search_3(conda_cli: CondaCLIFixture):
    stdout, stderr, err = conda_cli(
        "search",
        "*/linux-64::nose==1.3.7[build=py37_2]",
        "--info",
        "--override-channels",
        "--channel",
        "defaults",
    )
    assert "file name   : nose-1.3.7-py37_2" in stdout
    assert "name        : nose" in stdout
    assert "version     : 1.3.7" in stdout
    assert "build       : py37_2" in stdout
    assert "build number: 2" in stdout
    assert "subdir      : linux-64" in stdout
    assert (
        "url         : https://repo.anaconda.com/pkgs/main/linux-64/nose-1.3.7-py37_2"
        in stdout
    )
    assert not stderr
    assert not err


@pytest.mark.flaky(reruns=1)
@pytest.mark.parametrize(
    "sharded",
    (
        "true",
        "false",
    ),
)
def test_search_4(
    sharded: str,
    monkeypatch: MonkeyPatch,
    conda_cli: CondaCLIFixture,
    test_recipes_channel: Path,  # use test channel
    tmp_pkgs_dir: Path,  # empty cache
):
    """
    Show error when --use-index-cache is used but index cache is empty.
    """
    monkeypatch.setenv("CONDA_REPODATA_USE_SHARDS", sharded)
    reset_context()

    with pytest.raises(PackagesNotFoundError):
        conda_cli(
            "search",
            "--json",
            "--use-index-cache",
            "small",
        )


@pytest.mark.flaky(reruns=5)
def test_search_5(conda_cli: CondaCLIFixture):
    stdout, stderr, err = conda_cli(
        "search",
        "--platform",
        "win-32",
        "--json",
        "--override-channels",
        "--channel",
        "defaults",
        "python",
    )
    parsed = json.loads(stdout.strip())
    assert isinstance(parsed, dict)
    assert not stderr
    assert not err


def test_search_envs(conda_cli: CondaCLIFixture):
    # search environments for Python (will be present in testing env)
    stdout, _, _ = conda_cli("search", "--envs", "python")
    assert "Searching environments" in stdout
    assert "python" in stdout


def test_search_envs_info(conda_cli: CondaCLIFixture):
    # search environments for Python (will be present in testing env)
    stdout, _, _ = conda_cli("search", "--envs", "--info", "python")
    assert "Searching environments" in stdout
    assert "python" in stdout


def test_search_envs_json(conda_cli: CondaCLIFixture):
    # search environments for Python (will be present in testing env)
    search_for = "python"
    stdout, _, _ = conda_cli("search", "--envs", "--json", search_for)
    assert "Searching environments" not in stdout
    parsed = json.loads(stdout.strip())
    assert isinstance(parsed, list)  # can be [] if package not found
    assert len(parsed), "empty search result"
    assert all(entry["package_records"][0]["name"] == search_for for entry in parsed)


def test_search_envs_nonexistent(conda_cli: CondaCLIFixture):
    with pytest.raises(PackagesNotFoundError):
        conda_cli("search", "--envs", "does-not-exist")


def test_search_envs_nonexistent_json(conda_cli: CondaCLIFixture):
    with pytest.raises(PackagesNotFoundError):
        conda_cli("search", "--envs", "--json", "does-not-exist")


def test_search_envs_nonexistent_info(conda_cli: CondaCLIFixture):
    with pytest.raises(PackagesNotFoundError):
        conda_cli("search", "--envs", "--info", "does-not-exist")


@pytest.mark.flaky(reruns=5)
def test_search_inflexible(conda_cli: CondaCLIFixture):
    # 'r-rcpparmadill' should not be found
    with pytest.raises(PackagesNotFoundError) as excinfo:
        _ = conda_cli(
            "search",
            "--platform",
            "linux-64",
            "--override-channels",
            "--channel",
            "defaults",
            "--skip-flexible-search",
            "r-rcpparmadill",
        )
    # check that failure wasn't from flexible mode
    assert "*r-rcpparmadill*" not in str(excinfo.value)


@pytest.mark.parametrize("json_output", (False, True))
def test_flexible_search_spinner_covers_query_and_deferred_results(
    mocker, conda_cli: CondaCLIFixture, json_output: bool
):
    active_spinner = None
    events = []
    record = PackageRecord.from_objects(
        {"name": "missing-example", "version": "1.0", "build": "0", "build_number": 0}
    )

    @contextmanager
    def spinner(message):
        nonlocal active_spinner
        previous_spinner = active_spinner
        active_spinner = message
        try:
            yield
        finally:
            active_spinner = previous_spinner

    def query_all(spec, channel_urls, subdirs):
        name = spec.get_raw_value("name")
        events.append(("query", name, active_spinner))
        if spec.get_exact_value("name") == "missing":
            return iter(())

        def deferred_results():
            events.append(("iterate", name, active_spinner))
            yield record

        return deferred_results()

    mocker.patch("conda.reporters.get_spinner", side_effect=spinner)
    mocker.patch("conda.core.subdir_data.query_all", side_effect=query_all)

    args = ("search", "missing", "--override-channels", "--channel=defaults")
    stdout, stderr, code = conda_cli(*args, *(("--json",) if json_output else ()))

    assert code == 0, stderr
    assert events[0] == ("query", "missing", "Loading channels")
    assert [event[:2] for event in events[1:]] == [
        ("query", "*missing*"),
        ("iterate", "*missing*"),
    ]
    assert events[1][2]
    assert events[2][2] == events[1][2]
    if json_output:
        assert json.loads(stdout)["missing-example"][0]["name"] == "missing-example"
    else:
        assert "No match found for: missing" in stdout
        assert "missing-example" in stdout


@pytest.mark.parametrize(
    "subdir",
    ("linux-32", "linux-64", "osx-64", "win-32", "win-64"),
)
def test_rpy_search(monkeypatch: MonkeyPatch, conda_cli: CondaCLIFixture, subdir: str):
    monkeypatch.setenv("CONDA_SUBDIR", subdir)
    reset_context()
    assert context.subdir == subdir

    # assert conda search cannot find rpy2
    with pytest.raises(PackagesNotFoundError):
        conda_cli("search", "--override-channels", "--channel=main", "rpy2")

    reset_context()
    # assert conda search can now find rpy2
    stdout, stderr, _ = conda_cli(
        "search",
        "--override-channels",
        "--channel=r",
        "rpy2",
        "--json",
    )

    assert "rpy2" in json.loads(stdout)


@pytest.mark.parametrize(
    "sharded",
    (
        "true",
        "false",
    ),
)
def test_current_platform_package_missing(
    sharded: str,
    monkeypatch: MonkeyPatch,
    test_recipes_channel: Path,
    conda_cli: CondaCLIFixture,
):
    monkeypatch.setenv("CONDA_REPODATA_USE_SHARDS", sharded)
    reset_context()

    with pytest.raises(PackagesNotFoundError):
        conda_cli("search", "arch-package", "--json")


@pytest.mark.parametrize(
    "sharded",
    (
        "true",
        "false",
    ),
)
def test_mocked_platform_package_found(
    sharded: str,
    monkeypatch: MonkeyPatch,
    test_recipes_channel: Path,
    conda_cli: CondaCLIFixture,
):
    monkeypatch.setenv("CONDA_REPODATA_USE_SHARDS", sharded)
    # mock a different subdir
    monkeypatch.setenv("CONDA_SUBDIR", "linux-fake")
    reset_context()
    assert context.subdir == "linux-fake"

    stdout, stderr, err = conda_cli("search", "arch-package", "--json")
    json_obj = json.loads(stdout.strip())
    assert len(json_obj) == 1
    assert json_obj["arch-package"]
    assert not stderr
    assert not err


@pytest.mark.parametrize(
    "sharded",
    (
        "true",
        "false",
    ),
)
def test_different_platform_package_found(
    sharded: str,
    monkeypatch: MonkeyPatch,
    test_recipes_channel: Path,
    conda_cli: CondaCLIFixture,
):
    monkeypatch.setenv("CONDA_REPODATA_USE_SHARDS", sharded)
    reset_context()

    stdout, stderr, err = conda_cli(
        "search",
        "--platform=linux-fake",
        "arch-package",
        "--json",
    )
    json_obj = json.loads(stdout.strip())
    assert len(json_obj) == 1
    assert json_obj["arch-package"]
    assert not stderr
    assert not err


@pytest.mark.parametrize(
    "sharded",
    (
        "true",
        "false",
    ),
)
def test_unknown_platform_package_missing(
    sharded: str,
    monkeypatch: MonkeyPatch,
    test_recipes_channel: Path,
    conda_cli: CondaCLIFixture,
):
    monkeypatch.setenv("CONDA_REPODATA_USE_SHARDS", sharded)
    reset_context()

    with pytest.raises(PackagesNotFoundError):
        conda_cli("search", "--platform=linux-unknown", "arch-package", "--json")


def test_anaconda_token_with_private_package(
    conda_cli: CondaCLIFixture,
    http_test_server: HttpTestServerFixture,
    tmp_repodata_channel: TmpRepodataChannelFixture,
    tmp_pkgs_dir: Path,
):
    package = "private-package"
    public_channel, _ = tmp_repodata_channel()
    private_channel, _ = tmp_repodata_channel(
        [{"name": package, "version": "1.0", "build": "0"}]
    )
    copytree(public_channel, http_test_server.directory / "channel")
    copytree(
        private_channel, http_test_server.directory / "t" / "test-token" / "channel"
    )

    conda_cli(
        "search",
        "--override-channels",
        "--channel",
        http_test_server.get_url("channel"),
        package,
        raises=PackagesNotFoundError,
    )

    stdout, stderr, code = conda_cli(
        "search",
        "--override-channels",
        "--channel",
        http_test_server.get_url("t/test-token/channel"),
        package,
        "--json",
    )
    assert code == 0, stderr
    records = json.loads(stdout)[package]
    assert [
        (record["name"], record["version"], record["build"]) for record in records
    ] == [(package, "1.0", "0")]


def test_bad_anaconda_token(monkeypatch: MonkeyPatch, conda_cli: CondaCLIFixture):
    # This test changed around 2017-10-17, when the behavior of anaconda.org
    # was changed.  Previously, an expired token would return with a 401 response.
    # Now, a 200 response is always given, with any public packages available on the channel.
    channel_url = "https://conda.anaconda.org/t/cqgccfm1mfma/data-portal"
    response = requests.get(f"{channel_url}/{context.subdir}/repodata.json")
    assert response.status_code == 200

    with pytest.raises(PackagesNotFoundError):
        # this was supposed to be a package available in private but not
        # public data-portal; boltons was added to defaults in 2023 Jan.
        # --override-channels instead.
        conda_cli(
            "search",
            "--override-channels",
            f"--channel={channel_url}",
            "boltons",
            "--json",
        )

    stdout, stderr, _ = conda_cli(
        "search",
        "--override-channels",
        f"--channel={channel_url}",
        "anaconda-mosaic",
        "--json",
    )
    json_obj = json.loads(stdout)
    assert "anaconda-mosaic" in json_obj
    assert len(json_obj["anaconda-mosaic"]) > 0


def test_pretty_record():
    """
    Coverage for missing/None fields in PackageRecord
    """
    args = []

    def print(arg):
        args.append(arg)

    pretty_record(
        PackageRecord.from_objects(
            {
                "name": "p",
                "version": "1",
                "build": "1",
                "build_number": 1,
                "timestamp": 0,
                "license": None,
            }
        ),
        print=print,
    )

    # subdir will change, check everything up to that point
    assert "\n".join(args).startswith(
        "p 1 1\n-----\nfile name   : p-1-1\nname        : p\nversion     : 1\nbuild       : 1\nbuild number: 1\nsubdir      :"
    )

    # None fields are omitted
    assert "sha256      :" not in args[0]

    with_hashes = _pretty_record_format(
        PackageRecord.from_objects(
            {
                "name": "p",
                "version": "1",
                "build": "1",
                "build_number": 1,
                "channel": "https://repo.anaconda.com/pkgs/main",
                "md5": "0123456789abcdef0123456789abcdef",
                "sha256": "f" * 64,
            }
        )
    )

    assert "channel     : pkgs/main\n" in with_hashes
    assert "channel     : defaults\n" not in with_hashes
    assert "md5         : 0123456789abcdef0123456789abcdef\n" in with_hashes
    assert "sha256      : " + "f" * 64 + "\n" in with_hashes

    # cover timestamp, size, constrains lines
    with_timestamp_and_constrains = _pretty_record_format(
        PackageRecord.from_objects(
            {
                "name": "p",
                "version": "1",
                "build": "1",
                "build_number": 1,
                "timestamp": 1,
                "license": None,
                "constrains": ["conda"],
                "size": 1,
            }
        )
    )

    assert with_timestamp_and_constrains.startswith("p 1 1\n")


def test_search_no_channels_configured(mocker, conda_cli: CondaCLIFixture):
    """
    Test that search raises NoChannelsConfiguredError when no channels are configured.
    """
    # Mock context.channels to return empty tuple to simulate no channels configured
    mocker.patch(
        "conda.base.context.Context.channels",
        new_callable=mocker.PropertyMock,
        return_value=(),
    )
    with pytest.raises(NoChannelsConfiguredError) as exc:
        conda_cli(
            "search",
            "numpy",
        )
    error_message = str(exc.value)
    assert "No channels are configured" in error_message
    assert "numpy" in error_message


def test_search_version_ordering_display(
    conda_cli: CondaCLIFixture, monkeypatch: MonkeyPatch, mocker: MockerFixture
):
    """Ensure conda search displays packages ordered by VersionOrder instead of lexicographical order."""
    versions = ["1.11.5", "1.14.0", "1.3.0", "1.9.4"]
    fake_shard = mocker.MagicMock()
    fake_shard.package_names = ["maturin", "otherpkg"]
    fake_shard.base_url = "https://example.com"
    fake_shard.iter_records_v3.return_value = [
        (
            (f"maturin-{v}-0.conda", "packages.conda"),
            {"name": "maturin", "version": v, "build": "py312_0", "build_number": 0},
        )
        for v in versions
        if v != "1.3.0"
    ] + [
        (
            ("maturin-1.3.0-py312_10.conda", "packages.conda"),
            {
                "name": "maturin",
                "version": "1.3.0",
                "build": "py312_10",
                "build_number": 10,
            },
        ),
        (
            ("maturin-1.3.0-py312_2.conda", "packages.conda"),
            {
                "name": "maturin",
                "version": "1.3.0",
                "build": "py312_2",
                "build_number": 2,
            },
        ),
        (
            ("otherpkg-2.0.0-0.conda", "packages.conda"),
            {"name": "otherpkg", "version": "2.0.0", "build": "0", "build_number": 0},
        ),
    ]

    monkeypatch.setenv("CONDA_REPODATA_USE_SHARDS", "true")
    reset_context()

    monkeypatch.setattr(
        "conda._private.shards.shards.fetch_channels",
        lambda *args, **kwargs: {"https://example.com/noarch": fake_shard},
    )
    monkeypatch.setattr(
        "conda._private.shards.subset.RepodataSubset.reachable",
        lambda *args, **kwargs: None,
    )

    stdout, stderr, code = conda_cli(
        "search",
        "maturin",
        "--override-channels",
        "-c",
        "https://example.com/noarch",
    )
    assert code == 0, stderr
    lines = [
        line.split()
        for line in stdout.strip().splitlines()
        if line and not line.startswith("#")
    ]
    found_versions = [parts[1] for parts in lines if parts[0] == "maturin"]
    assert found_versions == ["1.3.0", "1.3.0", "1.9.4", "1.11.5", "1.14.0"]
    # Verify numeric build order for multiple builds (2 before 10)
    builds_1_3 = [
        parts[2] for parts in lines if parts[0] == "maturin" and parts[1] == "1.3.0"
    ]
    assert builds_1_3 == ["py312_2", "py312_10"]

    stdout_json, stderr_json, code_json = conda_cli(
        "search",
        "maturin",
        "--json",
        "--override-channels",
        "-c",
        "https://example.com/noarch",
    )
    assert code_json == 0, stderr_json
    parsed = json.loads(stdout_json)
    assert [r["version"] for r in parsed["maturin"]] == [
        "1.3.0",
        "1.3.0",
        "1.9.4",
        "1.11.5",
        "1.14.0",
    ]

    stdout_info, stderr_info, code_info = conda_cli(
        "search",
        "maturin",
        "--info",
        "--override-channels",
        "-c",
        "https://example.com/noarch",
    )
    assert code_info == 0, stderr_info
    info_versions = re.findall(r"^version\s*:\s*(.+)$", stdout_info, re.MULTILINE)
    assert info_versions == ["1.3.0", "1.3.0", "1.9.4", "1.11.5", "1.14.0"]

    stdout_wild, stderr_wild, code_wild = conda_cli(
        "search",
        "*turin*",
        "--json",
        "--override-channels",
        "-c",
        "https://example.com/noarch",
    )
    assert code_wild == 0, stderr_wild
    parsed_wild = json.loads(stdout_wild)
    assert [r["version"] for r in parsed_wild["maturin"]] == [
        "1.3.0",
        "1.3.0",
        "1.9.4",
        "1.11.5",
        "1.14.0",
    ]
