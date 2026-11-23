# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
from __future__ import annotations

import datetime
import json
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from os.path import abspath, basename, dirname, join
from threading import Event
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from conda import CondaError, CondaMultiError
from conda.auxlib.ish import dals
from conda.base.constants import PACKAGE_CACHE_MAGIC_FILE
from conda.base.context import Context, context, reset_context
from conda.common.compat import on_win
from conda.common.configuration import YamlRawParameter
from conda.common.path import strip_pkg_extension
from conda.common.serialize import yaml
from conda.core import package_cache_data
from conda.core.index import Index
from conda.core.package_cache_data import (
    PackageCacheData,
    PackageCacheRecord,
    PackageRecord,
    ProgressiveFetchExtract,
    _fetch_task_label,
)
from conda.core.path_actions import CacheUrlAction
from conda.core.subdir_data import SubdirData
from conda.exceptions import NoWritablePkgsDirError
from conda.gateways.connection.session import CondaSession, get_session
from conda.gateways.disk.create import copy, create_package_cache_directory
from conda.gateways.disk.permissions import make_read_only
from conda.gateways.disk.read import isfile, listdir, yield_lines
from conda.misc import get_package_records_from_explicit
from conda.models.channel import Channel
from conda.models.enums import LinkType
from conda.models.match_spec import MatchSpec
from conda.models.records import PrefixRecord
from conda.plugins.reporter_backends.console import _format_fetch_description
from conda.plugins.reporter_backends.events import (
    FetchSectionEndEvent,
    FetchSectionStartEvent,
    FetchTaskEndEvent,
    FetchTaskStartEvent,
)
from conda.testing.helpers import CHANNEL_DIR_V1, package_cache_record
from conda.testing.http_test_server import (
    AUTH_PASSWORD,
    AUTH_TOKEN,
    AUTH_USER,
)
from conda.utils import url_path

if TYPE_CHECKING:
    from pathlib import Path

    from pytest import MonkeyPatch
    from pytest_mock import MockerFixture

    from conda.testing.fixtures import (
        PathFactoryFixture,
    )


assert CHANNEL_DIR_V1 == abspath(
    join(dirname(__file__), "..", "data", "conda_format_repo")
)
CONDA_PKG_REPO = url_path(CHANNEL_DIR_V1)

subdir = "win-64"
zlib_base_fn = "zlib-1.2.11-h62dcd97_3"
zlib_tar_bz2_fn = "zlib-1.2.11-h62dcd97_3.tar.bz2"
zlib_tar_bz2_prec = PackageRecord.from_objects(
    {
        "build": "h62dcd97_3",
        "build_number": 3,
        "depends": ["vc >=14.1,<15.0a0"],
        "license": "zlib",
        "license_family": "Other",
        "md5": "a46cf10ba0eece37dffcec2d45a1f4ec",
        "name": "zlib",
        "sha256": "10363f6c023d7fb3d11fdb4cc8de59b5ad5c6affdf960210dd95a252a3fced2b",
        "size": 131285,
        "subdir": "win-64",
        "timestamp": 1542815182812,
        "version": "1.2.11",
    },
    fn=zlib_tar_bz2_fn,
    url=f"{CONDA_PKG_REPO}/{subdir}/{zlib_tar_bz2_fn}",
)
zlib_conda_fn = "zlib-1.2.11-h62dcd97_3.conda"
zlib_conda_prec = PackageRecord.from_objects(
    {
        "build": "h62dcd97_3",
        "build_number": 3,
        "depends": ["vc >=14.1,<15.0a0"],
        "legacy_bz2_md5": "a46cf10ba0eece37dffcec2d45a1f4ec",
        "legacy_bz2_size": 131285,
        "license": "zlib",
        "license_family": "Other",
        "md5": "edad165fc3d25636d4f0a61c42873fbc",
        "name": "zlib",
        "sha256": "2fb5900c4a2ca7e0f509ebc344b3508815d7647c86cfb6721a1690365222e55a",
        "size": 112305,
        "subdir": "win-64",
        "timestamp": 1542815182812,
        "version": "1.2.11",
    },
    fn=zlib_conda_fn,
    url=f"{CONDA_PKG_REPO}/{subdir}/{zlib_conda_fn}",
)


def fresh_zlib_records():
    return (
        PackageRecord.from_objects(zlib_tar_bz2_prec),
        PackageRecord.from_objects(zlib_conda_prec),
    )


def load_condarc(mocker: MockerFixture, string: str) -> None:
    """Load condarc test data the way ``tests/base/test_context.py`` does.

    Every CLI call reloads context from the search path, so that keeps
    returning the test data too.
    """
    rd = {
        "testdata": YamlRawParameter.make_raw_parameters("testdata", yaml.loads(string))
    }
    mocker.patch.object(Context, "_load_search_path", return_value=rd.items())
    reset_context("")
    context._set_raw_data(rd)
    PackageCacheData.clear()


def test_get_softlinked_package_dirs(mocker, tmp_path: Path):
    known_prefix = str(tmp_path / "known")
    root_prefix = str(tmp_path / "root")
    conda_prefix = str(tmp_path / "conda")
    missing_target_prefix = str(tmp_path / "missing-target")
    softlinked_source = tmp_path / "pkgs" / "softlinked"
    untyped_source = tmp_path / "pkgs" / "untyped"
    ignored_source = tmp_path / "pkgs" / "ignored"
    records = {
        known_prefix: (
            SimpleNamespace(
                link=SimpleNamespace(
                    source=str(softlinked_source / ".." / "softlinked"),
                    type=LinkType.softlink,
                )
            ),
            SimpleNamespace(
                link=SimpleNamespace(
                    source=str(tmp_path / "pkgs" / "hardlinked"),
                    type=LinkType.hardlink,
                )
            ),
            PrefixRecord(
                name="untyped",
                version="1",
                build="0",
                build_number=0,
                link={"source": str(untyped_source)},
            ),
            SimpleNamespace(link=None),
        ),
        missing_target_prefix: (
            SimpleNamespace(
                link=SimpleNamespace(
                    source=str(ignored_source),
                    type=LinkType.softlink,
                )
            ),
        ),
    }
    mocker.patch(
        "conda.core.envs_manager.list_all_known_prefixes",
        return_value=[known_prefix],
    )
    prefix_data = mocker.patch("conda.core.prefix_data.PrefixData")
    prefix_data.side_effect = lambda prefix, **kwargs: SimpleNamespace(
        is_environment=lambda: prefix != missing_target_prefix,
        iter_records=lambda: records.get(prefix, ()),
    )
    mocker.patch.object(
        package_cache_data,
        "context",
        SimpleNamespace(
            root_prefix=root_prefix,
            conda_prefix=conda_prefix,
            active_prefix=None,
            target_prefix=missing_target_prefix,
        ),
    )

    assert package_cache_data.get_softlinked_package_dirs() == {
        softlinked_source.resolve(),
        untyped_source.resolve(),
    }
    assert {call.args[0] for call in prefix_data.call_args_list} == {
        known_prefix,
        root_prefix,
        conda_prefix,
        missing_target_prefix,
    }
    assert all(
        call.kwargs == {"interoperability": False}
        for call in prefix_data.call_args_list
    )


def test_process_extract_finishes_when_later_fetch_fails(mocker):
    extracted = Event()
    good = PackageRecord(name="good", version="1", build="0", build_number=0)
    bad = PackageRecord(name="bad", version="1", build="0", build_number=0)
    good_cache = mocker.MagicMock()
    bad_cache = mocker.MagicMock()
    good_extract = mocker.MagicMock(
        source_full_path="/tmp/good.conda",
        target_full_path="/tmp/good",
    )
    bad_extract = mocker.MagicMock(
        source_full_path="/tmp/bad.conda",
        target_full_path="/tmp/bad",
    )
    pfe = ProgressiveFetchExtract(())
    pfe.paired_actions = {
        good: (good_cache, good_extract),
        bad: (bad_cache, bad_extract),
    }
    pfe._prepared = True

    def cache_action(record, *args, **kwargs):
        if record == bad:
            assert extracted.wait(timeout=5)
            raise OSError("fetch failed")
        return record

    mocker.patch.object(package_cache_data, "EXTRACT_PROCESSES", 2)
    mocker.patch.object(package_cache_data, "do_cache_action", side_effect=cache_action)
    mocker.patch.object(
        package_cache_data,
        "extract_conda_package_archive",
        side_effect=lambda *args, **kwargs: extracted.set(),
    )
    mocker.patch.object(
        package_cache_data,
        "ProcessPoolExecutor",
        side_effect=lambda **kwargs: ThreadPoolExecutor(kwargs["max_workers"]),
    )
    mocker.patch.object(
        context.plugin_manager,
        "get_package_extractor",
        return_value=SimpleNamespace(name="conda-package"),
    )

    with pytest.raises(CondaMultiError, match="fetch failed"):
        pfe.execute()

    good_extract._finish_extract.assert_called_once_with()
    good_extract.cleanup.assert_called_once_with()
    bad_extract._finish_extract.assert_not_called()


def _pfe_with_one_package(mocker, cache_side_effect=None):
    record = PackageRecord(
        name="pkg", version="1", build="0", build_number=0, size=2048
    )
    cache = mocker.MagicMock()
    extract = mocker.MagicMock(
        source_full_path="/tmp/pkg.conda", target_full_path="/tmp/pkg"
    )
    pfe = ProgressiveFetchExtract(())
    pfe.paired_actions = {record: (cache, extract)}
    pfe._prepared = True
    mocker.patch.object(package_cache_data, "EXTRACT_PROCESSES", 1)
    if cache_side_effect:
        mocker.patch.object(
            package_cache_data, "do_cache_action", side_effect=cache_side_effect
        )
    reporter = mocker.patch.object(package_cache_data, "get_reporter").return_value
    return pfe, record, reporter


def test_execute_sends_fetch_events_in_order(mocker):
    pfe, record, reporter = _pfe_with_one_package(mocker)

    pfe.execute()

    events = [call.args[0] for call in reporter.send.call_args_list]
    task_id = id(record)
    assert events[0] == FetchSectionStartEvent()
    assert events[1] == FetchTaskStartEvent(
        task_id=task_id, name="pkg", version="1", size=2048
    )
    assert FetchTaskEndEvent(task_id=task_id, success=True) in events
    assert events[-1] == FetchSectionEndEvent(success=True)
    assert events.index(FetchTaskStartEvent(task_id, "pkg", "1", 2048)) < events.index(
        FetchTaskEndEvent(task_id=task_id, success=True)
    )


def test_execute_ends_section_with_failure_when_fetch_fails(mocker):
    def fail(*args, **kwargs):
        raise OSError("fetch failed")

    pfe, _, reporter = _pfe_with_one_package(mocker, cache_side_effect=fail)

    with pytest.raises(CondaMultiError, match="fetch failed"):
        pfe.execute()

    events = [call.args[0] for call in reporter.send.call_args_list]
    assert events[0] == FetchSectionStartEvent()
    assert events[-1] == FetchSectionEndEvent(success=False)
    assert not any(isinstance(e, FetchTaskEndEvent) and e.success for e in events)


def test_execute_when_already_executed_sends_no_events(mocker):
    pfe, _, reporter = _pfe_with_one_package(mocker)
    pfe._executed = True

    pfe.execute()

    reporter.send.assert_not_called()


@pytest.mark.parametrize(
    "requested_metadata,cached_metadata,prefer_local",
    (
        pytest.param({}, {}, True, id="matching"),
        pytest.param({}, {"md5": "0" * 32}, False, id="different-md5"),
        pytest.param({}, {"size": 1}, False, id="different-size"),
        pytest.param(
            {},
            {
                "fn": zlib_tar_bz2_prec.fn,
                "md5": zlib_tar_bz2_prec.md5,
                "size": zlib_tar_bz2_prec.size,
            },
            True,
            id="legacy-format",
        ),
        pytest.param(
            {}, {"md5": None, "size": None}, True, id="missing-cached-metadata"
        ),
        pytest.param(
            {"md5": None, "size": None}, {}, True, id="missing-requested-metadata"
        ),
        pytest.param({"md5": None}, {"md5": None}, True, id="missing-md5"),
        pytest.param(
            {},
            {"md5": "0" * 32, "size": None},
            False,
            id="different-md5-without-size",
        ),
        pytest.param(
            {}, {"md5": None, "size": 1}, False, id="different-size-without-md5"
        ),
    ),
)
def test_get_entry_to_link_prefers_matching_target_prefix_device(
    mocker, tmp_path: Path, requested_metadata, cached_metadata, prefer_local
):
    _, conda_prec = fresh_zlib_records()
    metadata = conda_prec.dump()
    requested_record = PackageRecord(
        **{
            key: value
            for key, value in (metadata | requested_metadata).items()
            if value is not None
        }
    )
    target_prefix = tmp_path / "target"
    target_prefix.mkdir()
    entries = []
    for cache_name, overrides in (
        ("remote-cache", {}),
        ("local-cache", cached_metadata),
    ):
        extracted_dir = tmp_path / cache_name / zlib_base_fn
        info_dir = extracted_dir / "info"
        info_dir.mkdir(parents=True)
        (info_dir / "index.json").touch()
        entries.append(
            PackageCacheRecord(
                **{
                    key: value
                    for key, value in (metadata | overrides).items()
                    if value is not None
                },
                extracted_package_dir=str(extracted_dir),
                package_tarball_full_path=str(
                    extracted_dir.parent / overrides.get("fn", conda_prec.fn)
                ),
            )
        )

    calculate_md5sum = mocker.spy(PackageCacheRecord, "_calculate_md5sum")
    mocker.patch.object(
        PackageCacheData,
        "query_all",
        return_value=iter(entries),
    )
    mocker.patch.object(
        package_cache_data,
        "paths_on_same_device",
        lambda left, right: (
            left == str(tmp_path / "local-cache") and right == str(target_prefix)
        ),
    )

    assert (
        PackageCacheData.get_entry_to_link(requested_record, str(target_prefix))
        is entries[1 if prefer_local else 0]
    )
    if requested_record.md5 is None:
        calculate_md5sum.assert_not_called()


@pytest.mark.parametrize("with_target_prefix", (False, True))
def test_get_entry_to_link_stops_after_first_usable_entry(
    mocker, tmp_path: Path, with_target_prefix
):
    _, conda_prec = fresh_zlib_records()
    extracted_dir = tmp_path / "cache" / zlib_base_fn
    info_dir = extracted_dir / "info"
    info_dir.mkdir(parents=True)
    (info_dir / "index.json").touch()
    entry = PackageCacheRecord.from_objects(
        conda_prec,
        extracted_package_dir=str(extracted_dir),
        package_tarball_full_path=str(extracted_dir.parent / conda_prec.fn),
    )

    def entries():
        yield entry
        pytest.fail("Loaded another cache after finding a usable extracted entry")

    mocker.patch.object(PackageCacheData, "query_all", return_value=entries())
    mocker.patch.object(package_cache_data, "paths_on_same_device", return_value=True)
    target_prefix = str(tmp_path / "target") if with_target_prefix else None

    assert PackageCacheData.get_entry_to_link(conda_prec, target_prefix) is entry


def test_get_entry_to_link_falls_back_to_first_extracted_entry(mocker, tmp_path: Path):
    _, conda_prec = fresh_zlib_records()
    entries = []
    for cache_name in ("unextracted", "first-cache", "second-cache"):
        extracted_dir = tmp_path / cache_name / zlib_base_fn
        if cache_name != "unextracted":
            info_dir = extracted_dir / "info"
            info_dir.mkdir(parents=True)
            (info_dir / "index.json").touch()
        entries.append(
            PackageCacheRecord.from_objects(
                conda_prec,
                extracted_package_dir=str(extracted_dir),
                package_tarball_full_path=str(extracted_dir.parent / conda_prec.fn),
            )
        )
    mocker.patch.object(PackageCacheData, "query_all", return_value=iter(entries))
    mocker.patch.object(package_cache_data, "paths_on_same_device", return_value=False)

    assert (
        PackageCacheData.get_entry_to_link(conda_prec, str(tmp_path / "target"))
        is entries[1]
    )


@pytest.mark.parametrize("error", (FileNotFoundError, NotImplementedError))
def test_process_pool_unavailable_falls_back_to_threads(
    mocker, tmp_pkgs_dir: Path, error
):
    process_pool = mocker.patch.object(
        package_cache_data,
        "ProcessPoolExecutor",
        side_effect=error,
    )
    mocker.patch.object(package_cache_data, "EXTRACT_PROCESSES", 2)
    _, conda_prec = fresh_zlib_records()

    ProgressiveFetchExtract((conda_prec,)).execute()

    process_pool.assert_called_once()
    assert isfile(join(tmp_pkgs_dir, zlib_base_fn, "info", "repodata_record.json"))


def test_process_extract_logs_exception_cause(mocker, tmp_pkgs_dir: Path):
    decode_error = TypeError("cannot deserialize extraction error")
    pool_error = BrokenProcessPool("worker result unavailable")
    pool_error.__cause__ = decode_error
    log_debug = mocker.patch.object(package_cache_data.log, "debug")
    mocker.patch.object(package_cache_data, "EXTRACT_PROCESSES", 2)
    mocker.patch.object(
        package_cache_data,
        "extract_conda_package_archive",
        side_effect=pool_error,
    )
    mocker.patch.object(
        package_cache_data,
        "ProcessPoolExecutor",
        side_effect=lambda **kwargs: ThreadPoolExecutor(kwargs["max_workers"]),
    )
    mocker.patch.object(
        context.plugin_manager,
        "get_package_extractor",
        return_value=SimpleNamespace(name="conda-package"),
    )
    _, conda_prec = fresh_zlib_records()

    with pytest.raises(CondaMultiError) as exc_info:
        ProgressiveFetchExtract((conda_prec,)).execute()

    log_debug.assert_any_call("Package extraction failed.", exc_info=pool_error)
    assert exc_info.value.errors == [pool_error]
    assert pool_error.__cause__ is decode_error


def test_ProgressiveFetchExtract_prefers_conda_v2_format(monkeypatch: MonkeyPatch):
    # force this to False, because otherwise tests fail when run with old conda-build
    # zlib is available in local "linux-64" subdir
    monkeypatch.setenv("CONDA_USE_ONLY_TAR_BZ2", "False")
    monkeypatch.setenv("CONDA_SUBDIR", "linux-64")
    reset_context()
    assert not context.use_only_tar_bz2
    assert context.subdir == "linux-64"

    index = Index(channels=[CONDA_PKG_REPO], prepend=False)
    rec = next(iter(index))
    for rec in index:
        # zlib is the one package in the test index that has a .conda file record
        if rec.name == "zlib" and rec.version == "1.2.11":
            break
    cache_action, extract_action = ProgressiveFetchExtract.make_actions_for_record(rec)

    assert cache_action
    assert cache_action.target_package_basename.endswith(".conda")
    assert extract_action
    assert extract_action.source_full_path.endswith(".conda")


def test_download_filename_from_url_basename():
    """
    Test that the download filename is extracted from URL, not the fn attribute.

    For repodata v3, the fn attribute may contain the repodata key which
    differs from the actual filename. For example, wheel packages where
    the key uses underscores (idna-3.10-py3_none_any_0) but the actual
    filename uses hyphens (idna-3.10-py3-none-any.whl).

    See: https://github.com/conda/conda/issues/15620
    """
    # Create a package record that simulates repodata v3 format
    # where fn contains the repodata key but URL contains the actual filename
    package_url = "https://example.com/noarch/idna-3.10-py3-none-any.whl"
    package_prec = PackageRecord.from_objects(
        {
            "name": "idna",
            "version": "3.10",
            "build": "py3_none_any_0",
            "build_number": 0,
            "depends": ["python >=3.6"],
            "sha256": "b49df1a1923a9398542b6a713875dcea6d8cd80b3c5b9ca68ecf1d76bcf1ff3e",
            "size": 5718,
            "subdir": "noarch",
        },
        # This simulates repodata v3 where fn is the repodata key (differs from URL)
        fn="idna-3.10-py3_none_any_0.whl",
        url=package_url,
    )

    cache_action, extract_action = ProgressiveFetchExtract.make_actions_for_record(
        package_prec
    )

    # The cache action should use the URL basename, not fn
    assert cache_action is not None
    assert cache_action.target_package_basename == "idna-3.10-py3-none-any.whl"
    assert cache_action.target_package_basename != package_prec.fn

    assert extract_action is not None
    # Computed dynamically so the assertion holds regardless of which plugins
    # (e.g. conda-pypi registering .whl) are installed in the test environment.
    assert (
        extract_action.target_extracted_dirname
        == strip_pkg_extension(cache_action.target_package_basename)[0]
    )


def test_download_filename_strips_url_fragment():
    """
    Test that a URL fragment (e.g. #sha256=...) is stripped from the cached filename.

    PyPI URLs include a #sha256=... integrity fragment. Without stripping it, the
    cached file ends up with the fragment in its name, causing the package extractor
    plugin lookup to fail because `endswith(".whl")` no longer matches.
    """
    sha256 = "46bf16173620e97c3a9fcb75457fca6b32b40b5a97887fdeed4c6c37d3c7ba6e"
    package_url = f"https://files.pythonhosted.org/packages/noarch/idna-3.10-py3-none-any.whl#{sha256}"
    package_prec = PackageRecord.from_objects(
        {
            "name": "idna",
            "version": "3.10",
            "build": "py3_none_any_0",
            "build_number": 0,
            "depends": ["python >=3.6"],
            "sha256": sha256,
            "size": 5718,
            "subdir": "noarch",
        },
        fn="idna-3.10-py3_none_any_0.whl",
        url=package_url,
    )

    cache_action, extract_action = ProgressiveFetchExtract.make_actions_for_record(
        package_prec
    )

    assert cache_action is not None
    # The fragment must not appear in the cached filename
    assert "#" not in cache_action.target_package_basename
    assert cache_action.target_package_basename == "idna-3.10-py3-none-any.whl"
    assert cache_action.target_full_path.endswith(".whl")

    assert extract_action is not None
    assert "#" not in extract_action.source_full_path
    assert extract_action.source_full_path.endswith(".whl")


def test_download_filename_backward_compat_old_repodata():
    """
    Test backward compatibility with old repodata format.

    For traditional conda packages (repodata v1/v2), the fn attribute matches
    the URL basename. This test ensures the fix for repodata v3 doesn't break
    existing behavior.
    """
    # Create a package record that simulates traditional repodata format
    # where fn matches the URL basename
    package_url = "https://conda.anaconda.org/conda-forge/noarch/numpy-1.26.4-py312h8753938_0.conda"
    package_prec = PackageRecord.from_objects(
        {
            "name": "numpy",
            "version": "1.26.4",
            "build": "py312h8753938_0",
            "build_number": 0,
            "depends": ["python >=3.12"],
            "sha256": "abc123def456",
            "size": 12345678,
            "subdir": "noarch",
        },
        # Traditional repodata: fn matches the URL basename
        fn="numpy-1.26.4-py312h8753938_0.conda",
        url=package_url,
    )

    cache_action, extract_action = ProgressiveFetchExtract.make_actions_for_record(
        package_prec
    )

    # The cache action should use the URL basename (which matches fn)
    assert cache_action is not None
    assert cache_action.target_package_basename == "numpy-1.26.4-py312h8753938_0.conda"
    assert cache_action.target_package_basename == package_prec.fn

    # The extract action should correctly strip the .conda extension
    assert extract_action is not None
    assert extract_action.target_extracted_dirname == "numpy-1.26.4-py312h8753938_0"


def test_download_filename_backward_compat_tar_bz2():
    """
    Test backward compatibility with .tar.bz2 packages.

    Ensures the fix works correctly for the older .tar.bz2 package format.
    """
    package_url = "https://conda.anaconda.org/defaults/noarch/requests-2.32.3-py313h06a4308_0.tar.bz2"
    package_prec = PackageRecord.from_objects(
        {
            "name": "requests",
            "version": "2.32.3",
            "build": "py313h06a4308_0",
            "build_number": 0,
            "depends": ["python >=3.13"],
            "sha256": "def456abc789",
            "size": 87654,
            "subdir": "noarch",
        },
        fn="requests-2.32.3-py313h06a4308_0.tar.bz2",
        url=package_url,
    )

    cache_action, extract_action = ProgressiveFetchExtract.make_actions_for_record(
        package_prec
    )

    # The cache action should use the URL basename
    assert cache_action is not None
    assert (
        cache_action.target_package_basename
        == "requests-2.32.3-py313h06a4308_0.tar.bz2"
    )

    # The extract action should correctly strip the .tar.bz2 extension
    assert extract_action is not None
    assert extract_action.target_extracted_dirname == "requests-2.32.3-py313h06a4308_0"


@pytest.mark.skipif(
    on_win and datetime.datetime.now() < datetime.datetime(2020, 1, 30),
    reason="time bomb",
)
def test_tar_bz2_in_pkg_cache_used_instead_of_conda_pkg(tmp_pkgs_dir: Path):
    """
    Test that if a .tar.bz2 package is downloaded and extracted in a package cache, the
    complementary .conda package is not downloaded/extracted
    """
    tar_bz2_prec, conda_prec = fresh_zlib_records()

    # Cache the .tar.bz2 file in the package cache and extract it
    pfe = ProgressiveFetchExtract((tar_bz2_prec,))
    pfe.prepare()
    assert len(pfe.cache_actions) == 1
    assert len(pfe.extract_actions) == 1
    cache_action = pfe.cache_actions[0]
    extact_action = pfe.extract_actions[0]
    assert basename(cache_action.target_full_path) == zlib_tar_bz2_fn
    assert cache_action.target_full_path == extact_action.source_full_path
    assert basename(extact_action.target_full_path) == zlib_base_fn

    # Go ahead with executing download and extract now
    pfe.execute()

    assert isfile(join(tmp_pkgs_dir, zlib_tar_bz2_fn))
    assert isfile(join(tmp_pkgs_dir, zlib_base_fn, "info", "repodata_record.json"))

    # Ensure second download/extract is a no-op
    pfe = ProgressiveFetchExtract((tar_bz2_prec,))
    pfe.prepare()
    assert len(pfe.cache_actions) == 0
    assert len(pfe.extract_actions) == 0

    # Now ensure download/extract for the complementary .conda package uses the cache
    pfe = ProgressiveFetchExtract((conda_prec,))
    pfe.prepare()
    assert len(pfe.cache_actions) == 0
    assert len(pfe.extract_actions) == 0

    # Now check urls.txt to make sure extensions are included.
    urls_text = tuple(yield_lines(join(tmp_pkgs_dir, "urls.txt")))
    assert urls_text[0] == tar_bz2_prec.url


@pytest.mark.integration
def test_tar_bz2_in_pkg_cache_doesnt_overwrite_conda_pkg(
    monkeypatch: MonkeyPatch, tmp_pkgs_dir: Path
):
    """
    Test that if a .tar.bz2 package is downloaded and extracted in a package cache, the
    complementary .conda package replaces it if that's what is requested.
    """
    monkeypatch.setenv("CONDA_SEPARATE_FORMAT_CACHE", "True")
    reset_context()
    assert context.separate_format_cache
    tar_bz2_prec, conda_prec = fresh_zlib_records()

    # Cache the .tar.bz2 file in the package cache and extract it
    pfe = ProgressiveFetchExtract((tar_bz2_prec,))
    pfe.prepare()
    assert len(pfe.cache_actions) == 1
    assert len(pfe.extract_actions) == 1
    cache_action = pfe.cache_actions[0]
    extact_action = pfe.extract_actions[0]
    assert basename(cache_action.target_full_path) == zlib_tar_bz2_fn
    assert cache_action.target_full_path == extact_action.source_full_path
    assert basename(extact_action.target_full_path) == zlib_base_fn

    # Go ahead with executing download and extract now
    pfe.execute()

    assert isfile(join(tmp_pkgs_dir, zlib_tar_bz2_fn))
    assert isfile(join(tmp_pkgs_dir, zlib_base_fn, "info", "repodata_record.json"))

    # Ensure second download/extract is a no-op
    pfe = ProgressiveFetchExtract((tar_bz2_prec,))
    pfe.prepare()
    assert len(pfe.cache_actions) == 0
    assert len(pfe.extract_actions) == 0

    # Now ensure download/extract for the complementary .conda package replaces the
    # extracted .tar.bz2
    pfe = ProgressiveFetchExtract((conda_prec,))
    pfe.prepare()
    assert len(pfe.cache_actions) == 1
    assert len(pfe.extract_actions) == 1
    cache_action = pfe.cache_actions[0]
    extact_action = pfe.extract_actions[0]
    assert basename(cache_action.target_full_path) == zlib_conda_fn
    assert cache_action.target_full_path == extact_action.source_full_path
    assert basename(extact_action.target_full_path) == zlib_base_fn

    pfe.execute()

    with open(join(tmp_pkgs_dir, zlib_base_fn, "info", "repodata_record.json")) as fh:
        repodata_record = json.load(fh)
    assert repodata_record["fn"] == zlib_conda_fn

    # Now check urls.txt to make sure extensions are included.
    urls_text = tuple(yield_lines(join(tmp_pkgs_dir, "urls.txt")))
    assert urls_text[0] == tar_bz2_prec.url
    assert urls_text[1] == conda_prec.url


@pytest.mark.integration
def test_conda_pkg_in_pkg_cache_doesnt_overwrite_tar_bz2(
    monkeypatch: MonkeyPatch, tmp_pkgs_dir: Path
):
    """
    Test that if a .conda package is downloaded and extracted in a package cache, the
    complementary .tar.bz2 package replaces it if that's what is requested.
    """
    monkeypatch.setenv("CONDA_SEPARATE_FORMAT_CACHE", "True")
    reset_context()
    assert context.separate_format_cache
    tar_bz2_prec, conda_prec = fresh_zlib_records()

    # Cache the .conda file in the package cache and extract it
    pfe = ProgressiveFetchExtract((conda_prec,))
    pfe.prepare()
    assert len(pfe.cache_actions) == 1
    assert len(pfe.extract_actions) == 1
    cache_action = pfe.cache_actions[0]
    extact_action = pfe.extract_actions[0]
    assert basename(cache_action.target_full_path) == zlib_conda_fn
    assert cache_action.target_full_path == extact_action.source_full_path
    assert basename(extact_action.target_full_path) == zlib_base_fn

    # Go ahead with executing download and extract now
    pfe.execute()

    assert isfile(join(tmp_pkgs_dir, zlib_conda_fn))
    assert isfile(join(tmp_pkgs_dir, zlib_base_fn, "info", "repodata_record.json"))

    # Ensure second download/extract is a no-op
    pfe = ProgressiveFetchExtract((conda_prec,))
    pfe.prepare()
    assert len(pfe.cache_actions) == 0
    assert len(pfe.extract_actions) == 0

    # Now ensure download/extract for the complementary .conda package replaces the
    # extracted .tar.bz2
    pfe = ProgressiveFetchExtract((tar_bz2_prec,))
    pfe.prepare()
    assert len(pfe.cache_actions) == 1
    assert len(pfe.extract_actions) == 1
    cache_action = pfe.cache_actions[0]
    extact_action = pfe.extract_actions[0]
    assert basename(cache_action.target_full_path) == zlib_tar_bz2_fn
    assert cache_action.target_full_path == extact_action.source_full_path
    assert basename(extact_action.target_full_path) == zlib_base_fn

    pfe.execute()

    with open(join(tmp_pkgs_dir, zlib_base_fn, "info", "repodata_record.json")) as fh:
        repodata_record = json.load(fh)
    assert repodata_record["fn"] == zlib_tar_bz2_fn


# TODO: need to ask Kale about this one.  I think we don't trigger any sha256 stuff because we go through
#     the local logic, which only uses md5.  Should this be using sha256, too?  I thought we agreed to
#     keep sha256 for only doing the download verification from internet sources.
# def test_bad_sha256_enforcement(tmp_pkgs_dir: Path):
#     zlib_conda_prec_bad = PackageRecord.from_objects(zlib_conda_prec, sha256="0" * 10)
#     assert zlib_conda_prec_bad.sha256 == "0" * 10
#     pfe = ProgressiveFetchExtract((zlib_conda_prec_bad,))
#     pfe.prepare()
#     assert len(pfe.cache_actions) == 1
#     assert len(pfe.extract_actions) == 1
#     cache_action = pfe.cache_actions[0]
#     extact_action = pfe.extract_actions[0]
#     assert basename(cache_action.target_full_path) == zlib_conda_fn
#     assert cache_action.target_full_path == extact_action.source_full_path
#     assert basename(extact_action.target_full_path) == zlib_base_fn
#     with pytest.raises(CondaMultiError) as exc:
#         pfe.execute()
#     assert len(exc.value.errors) == 1
#     assert isinstance(exc.value.errors[0], ChecksumMismatchError)
#     assert "expected sha256: 0000000000" in repr(exc.value.errors[0])


@pytest.mark.skipif(
    on_win and datetime.datetime.now() < datetime.datetime(2020, 1, 30),
    reason="time bomb",
)
def test_tar_bz2_in_cache_not_extracted(tmp_pkgs_dir: Path):
    """
    Test that if a .tar.bz2 exists in the package cache (not extracted), and the complementary
    .conda package is requested, the .tar.bz2 package in the cache is used by default.
    """
    copy(
        join(CHANNEL_DIR_V1, subdir, zlib_tar_bz2_fn),
        join(tmp_pkgs_dir, zlib_tar_bz2_fn),
    )
    pfe = ProgressiveFetchExtract((zlib_tar_bz2_prec,))
    pfe.prepare()
    assert len(pfe.cache_actions) == 1
    assert len(pfe.extract_actions) == 1

    pfe.execute()

    pkgs_dir_files = listdir(tmp_pkgs_dir)
    assert zlib_base_fn in pkgs_dir_files
    assert zlib_tar_bz2_fn in pkgs_dir_files

    # Now ensure download/extract for the complementary .conda package uses the
    # extracted .tar.bz2
    pfe = ProgressiveFetchExtract((zlib_conda_prec,))
    pfe.prepare()
    assert len(pfe.cache_actions) == 0
    assert len(pfe.extract_actions) == 0


@pytest.mark.skipif(
    on_win and datetime.datetime.now() < datetime.datetime(2020, 1, 30),
    reason="time bomb",
)
def test_instantiating_package_cache_when_both_tar_bz2_and_conda_exist(
    tmp_pkgs_dir: Path,
):
    """
    If both .tar.bz2 and .conda packages exist in a writable package cache, but neither is
    unpacked, the .conda package should be preferred and unpacked in place.
    """
    # copy .tar.bz2 to package cache
    cache_action = CacheUrlAction(
        f"{CONDA_PKG_REPO}/{subdir}/{zlib_tar_bz2_fn}",
        tmp_pkgs_dir,
        zlib_tar_bz2_fn,
    )
    cache_action.verify()
    cache_action.execute()
    cache_action.cleanup()

    # copy .conda to package cache
    cache_action = CacheUrlAction(
        f"{CONDA_PKG_REPO}/{subdir}/{zlib_conda_fn}",
        tmp_pkgs_dir,
        zlib_conda_fn,
    )
    cache_action.verify()
    cache_action.execute()
    cache_action.cleanup()

    PackageCacheData._cache_.clear()
    pcd = PackageCacheData(tmp_pkgs_dir)
    pcrecs = tuple(pcd.iter_records())
    assert len(pcrecs) == 1
    pcrec = pcrecs[0]

    # ensure the package was actually extracted by presence of repodata_record.json
    with open(join(tmp_pkgs_dir, zlib_base_fn, "info", "repodata_record.json")) as fh:
        repodata_record = json.load(fh)

    assert pcrec.fn == zlib_conda_fn == repodata_record["fn"]
    assert pcrec.md5 == repodata_record["md5"]

    pkgs_dir_files = listdir(tmp_pkgs_dir)
    assert zlib_base_fn in pkgs_dir_files
    assert zlib_tar_bz2_fn in pkgs_dir_files
    assert zlib_conda_fn in pkgs_dir_files


def test_instantiating_package_cache_when_both_tar_bz2_and_conda_exist_read_only(
    tmp_pkgs_dir: Path,
):
    """
    If both .tar.bz2 and .conda packages exist in a read-only package cache, but neither is
    unpacked, the .conda package should be preferred and pcrec loaded from that package.
    """
    # instantiate to create magic file
    PackageCacheData(tmp_pkgs_dir)

    # copy .tar.bz2 to package cache
    cache_action = CacheUrlAction(
        f"{CONDA_PKG_REPO}/{subdir}/{zlib_tar_bz2_fn}",
        tmp_pkgs_dir,
        zlib_tar_bz2_fn,
    )
    cache_action.verify()
    cache_action.execute()
    cache_action.cleanup()

    # copy .conda to package cache
    cache_action = CacheUrlAction(
        f"{CONDA_PKG_REPO}/{subdir}/{zlib_conda_fn}",
        tmp_pkgs_dir,
        zlib_conda_fn,
    )
    cache_action.verify()
    cache_action.execute()
    cache_action.cleanup()

    make_read_only(join(tmp_pkgs_dir, PACKAGE_CACHE_MAGIC_FILE))
    PackageCacheData._cache_.clear()

    pcd = PackageCacheData(tmp_pkgs_dir)
    pcrecs = tuple(pcd.iter_records())
    assert len(pcrecs) == 1
    pcrec = pcrecs[0]

    # no repodata_record.json file should be created
    assert not isfile(join(tmp_pkgs_dir, zlib_base_fn, "info", "repodata_record.json"))

    assert pcrec.fn == zlib_conda_fn
    assert pcrec.md5 == "edad165fc3d25636d4f0a61c42873fbc"
    assert pcrec.size == 112305

    pkgs_dir_files = listdir(tmp_pkgs_dir)
    assert zlib_base_fn not in pkgs_dir_files
    assert zlib_tar_bz2_fn in pkgs_dir_files
    assert zlib_conda_fn in pkgs_dir_files


@pytest.mark.parametrize("extracted_format", ("tar.bz2", "conda"))
@pytest.mark.parametrize("archives", ("both", "other", "none"))
@pytest.mark.parametrize("read_only", (False, True))
def test_extracted_package_cache_record_matches_archive(
    tmp_pkgs_dir: Path, extracted_format: str, archives: str, read_only: bool
):
    record, other = fresh_zlib_records()
    if extracted_format == "conda":
        record, other = other, record

    pfe = ProgressiveFetchExtract((record,))
    pfe.prepare()
    pfe.execute()
    copy(join(CHANNEL_DIR_V1, subdir, other.fn), tmp_pkgs_dir / other.fn)
    if archives != "both":
        (tmp_pkgs_dir / record.fn).unlink()
    if archives == "none":
        (tmp_pkgs_dir / other.fn).unlink()
    if read_only:
        make_read_only(tmp_pkgs_dir / PACKAGE_CACHE_MAGIC_FILE)

    PackageCacheData._cache_.clear()
    (cached,) = PackageCacheData(tmp_pkgs_dir).iter_records()

    assert cached.package_tarball_full_path == str(tmp_pkgs_dir / record.fn)
    assert cached.is_extracted
    assert cached.is_fetched == (archives == "both")
    for field in ("fn", "url", "md5", "sha256", "size"):
        assert getattr(cached, field) == getattr(record, field)


def test_instantiating_package_cache_when_unpacked_conda_exist(tmp_pkgs_dir: Path):
    """
    If .conda package exist in a writable package cache, but is unpacked,
    the .conda package should be unpacked in place.
    """
    # copy .conda to package cache
    pkg_url = f"{CONDA_PKG_REPO}/{subdir}/{zlib_conda_fn}"
    cache_action = CacheUrlAction(
        pkg_url,
        tmp_pkgs_dir,
        zlib_conda_fn,
    )
    cache_action.verify()
    cache_action.execute()
    cache_action.cleanup()

    PackageCacheData._cache_.clear()
    pcd = PackageCacheData(tmp_pkgs_dir)
    pcrecs = tuple(pcd.iter_records())
    assert len(pcrecs) == 1
    pcrec = pcrecs[0]

    # ensure the package was actually extracted by presence of repodata_record.json
    with open(join(tmp_pkgs_dir, zlib_base_fn, "info", "repodata_record.json")) as fh:
        repodata_record = json.load(fh)

    assert pcrec.fn == zlib_conda_fn == repodata_record["fn"]
    assert pcrec.md5 == repodata_record["md5"]

    pkgs_dir_files = listdir(tmp_pkgs_dir)
    assert zlib_base_fn in pkgs_dir_files
    assert zlib_conda_fn in pkgs_dir_files

    # PackageRecord should have valid url otherwise query won't find a match when MatchSpec is an explicit url
    assert pcrec.url == pkg_url
    pcrec_match = tuple(pcd.query(MatchSpec(pkg_url)))
    assert len(pcrec_match) == 1


def test_cover_reverse():
    class f:
        def result(self):
            raise Exception()

    class action:
        def reverse(self):
            pass

    class progress:
        def close(self):
            pass

        def finish(self):
            pass

    def not_cancelled():
        return True

    exceptions = []

    package_cache_data.done_callback(f(), (action(),), progress(), exceptions)  # type: ignore
    package_cache_data.do_cache_action("dummy", None, None, cancelled=not_cancelled)
    package_cache_data.do_extract_action("dummy", None, None)


def test_cover_get_entry_to_link(tmp_pkgs_dir: Path):
    with pytest.raises(CondaError):
        PackageCacheData.get_entry_to_link(
            PackageRecord(name="does-not-exist", version="4", build_number=0, build="")
        )

    exists_record = PackageRecord(
        name="brotlipy", version="0.7.0", build_number=1003, build="py38h9ed2024_1003"
    )

    exists = PackageCacheRecord(
        _hash=4599667980631885143,
        name="brotlipy",
        version="0.7.0",
        build="py38h9ed2024_1003",
        build_number=1003,
        subdir="osx-64",
        fn="brotlipy-0.7.0-py38h9ed2024_1003.conda",
        url="https://repo.anaconda.com/pkgs/main/osx-64/brotlipy-0.7.0-py38h9ed2024_1003.conda",
        sha256="8cd905ec746456419b0ba8b58003e35860f4c1205fc2be810de06002ba257418",
        arch="x86_64",
        platform="darwin",
        depends=("cffi >=1.0.0", "python >=3.8,<3.9.0a0"),
        constrains=(),
        track_features=(),
        features=(),
        license="MIT",
        license_family="MIT",
        timestamp=1605539545.169,
        size=339408,
        package_tarball_full_path="/pkgs/brotlipy-0.7.0-py38h9ed2024_1003.conda",
        extracted_package_dir="/pkgs/brotlipy-0.7.0-py38h9ed2024_1003",
        md5="41b0bc0721aecf75336a098f4d5314b8",
    )

    first_writable = PackageCacheData(tmp_pkgs_dir)
    assert first_writable._package_cache_records is not None
    first_writable._package_cache_records[exists] = exists
    PackageCacheData.get_entry_to_link(exists_record)
    del first_writable._package_cache_records[exists]


def test_cover_fetch_not_exists():
    """
    Conda collects all exceptions raised during ProgressiveFetchExtract into a
    CondaMultiError. TODO: Is this necessary?
    """
    with pytest.raises(CondaMultiError):
        ProgressiveFetchExtract(
            [
                MatchSpec(
                    url="http://localhost:8080/conda-test/fakepackage-1.2.12-testing_3.conda"
                ),
                MatchSpec(
                    url="http://localhost:8080/conda-test/phonypackage-0.0.1-testing_3.conda"
                ),
            ]
        ).execute()


def test_cover_extract_bad_package(tmp_path):
    filename = "fakepackage-1.2.12-testing_3.conda"
    fullpath = tmp_path / filename
    with open(fullpath, "w") as archive:
        archive.write("")
    PackageCacheData.first_writable()._make_single_record(str(fullpath))


def test_is_writable_read_only_dir(
    mocker: MockerFixture,
    path_factory: PathFactoryFixture,
):
    shared_cache = path_factory("shared-pkgs")
    create_package_cache_directory(shared_cache)
    make_read_only(shared_cache / PACKAGE_CACHE_MAGIC_FILE)
    load_condarc(
        mocker,
        dals(
            f"""
            pkgs_dirs:
              - path: {shared_cache}
            """
        ),
    )

    assert not PackageCacheData(str(shared_cache)).is_writable


def test_read_only_cache_is_never_writable(
    mocker: MockerFixture,
    path_factory: PathFactoryFixture,
):
    shared_cache = path_factory("shared-pkgs")
    user_cache = path_factory("user-pkgs")
    create_package_cache_directory(shared_cache)
    create_package_cache_directory(user_cache)
    load_condarc(
        mocker,
        dals(
            f"""
            pkgs_dirs:
              - path: {shared_cache}
                read_only: true
              - {user_cache}
            """
        ),
    )

    assert not PackageCacheData(str(shared_cache)).is_writable
    assert PackageCacheData(str(user_cache)).is_writable
    assert PackageCacheData.first_writable().pkgs_dir == str(user_cache)
    assert [pc.pkgs_dir for pc in PackageCacheData.read_only_caches()] == [
        str(shared_cache)
    ]
    assert [pc.pkgs_dir for pc in PackageCacheData.writable_caches()] == [
        str(user_cache)
    ]
    assert [pc.pkgs_dir for pc in PackageCacheData.all_caches_writable_first()] == [
        str(user_cache),
        str(shared_cache),
    ]


def test_load_and_get_read_only_cache(
    mocker: MockerFixture,
    path_factory: PathFactoryFixture,
):
    read_only_cache = path_factory("ro-pkgs")
    create_package_cache_directory(read_only_cache)
    # copy .conda to package cache
    pkg_url = f"{CONDA_PKG_REPO}/{subdir}/{zlib_conda_fn}"
    cache_action = CacheUrlAction(
        pkg_url,
        read_only_cache,
        zlib_conda_fn,
    )
    cache_action.verify()
    cache_action.execute()
    cache_action.cleanup()

    load_condarc(
        mocker,
        dals(
            f"""
            pkgs_dirs:
                - path: {read_only_cache}
                  read_only: true
            """
        ),
    )
    cache = PackageCacheData(str(read_only_cache))
    cache.load()
    assert cache.get(PackageRecord.from_objects(zlib_conda_prec))


def test_no_wriatable_pkgs_dirs(
    mocker: MockerFixture,
    path_factory: PathFactoryFixture,
):
    read_only_cache = path_factory("ro-pkgs")
    create_package_cache_directory(read_only_cache)
    load_condarc(
        mocker,
        dals(
            f"""
            pkgs_dirs:
                - path: {read_only_cache}
                  read_only: true
            """
        ),
    )
    cache = PackageCacheData(str(read_only_cache))
    with pytest.raises(NoWritablePkgsDirError):
        cache.first_writable()


@pytest.mark.integration
@pytest.mark.parametrize(
    "credentials,secrets",
    [
        pytest.param(
            f"{AUTH_USER}:{AUTH_PASSWORD}@", (AUTH_USER, AUTH_PASSWORD), id="basic-auth"
        ),
        pytest.param(f"t/{AUTH_TOKEN}/", (AUTH_TOKEN,), id="token"),
    ],
)
@pytest.mark.usefixtures("clear_cache")
def test_repodata_record_url_has_no_credentials(
    tmp_pkgs_dir: Path,
    auth_channel_server: str,
    credentials: str,
    secrets: tuple[str, ...],
):
    """Packages fetched from a channel with credentials don't write them to the cache."""
    if credentials.startswith("t/"):
        channel_url = f"http://{auth_channel_server}/{credentials}{subdir}"
    else:
        channel_url = f"http://{credentials}{auth_channel_server}/{subdir}"
    records = SubdirData(Channel(channel_url)).query("zlib")
    conda_prec = next(rec for rec in records if rec.fn == zlib_conda_fn)

    # the server rejects unauthenticated requests, so this only succeeds with credentials
    ProgressiveFetchExtract((conda_prec,)).execute()

    repodata_record_path = tmp_pkgs_dir / zlib_base_fn / "info" / "repodata_record.json"
    urls_txt_path = tmp_pkgs_dir / "urls.txt"
    cache_state_paths = tuple((tmp_pkgs_dir / "cache").glob("*.info.json"))
    assert cache_state_paths
    for secret in secrets:
        assert secret not in repodata_record_path.read_text()
        assert secret not in urls_txt_path.read_text()
        for cache_state_path in cache_state_paths:
            assert secret not in cache_state_path.read_text()


@pytest.mark.parametrize("remove_auth", (True, False))
def test_no_tokens_dumped(tmp_path: Path, remove_auth: bool):
    pkg_record = package_cache_record(
        channel="fake",
        url="https://conda.anaconda.org/t/some-fake-token/fake/noarch/a-1.0-0.tar.bz2",
        tmp_dir=tmp_path,
    )
    pcd = PackageCacheData(tmp_path)
    extracted_package_info = tmp_path / "a-1.0-0" / "info"
    extracted_package_info.mkdir(parents=True, exist_ok=True)

    pcd.insert(pkg_record, remove_auth=remove_auth)

    json_content = (extracted_package_info / "repodata_record.json").read_text()
    if remove_auth:
        assert "/t/<TOKEN>/" in json_content
    else:
        assert "/t/some-fake-token/" in json_content


@pytest.mark.parametrize("remove_auth", (True, False))
def test_no_auth_dumped(tmp_path: Path, remove_auth: bool):
    pkg_record = package_cache_record(
        channel="fake",
        url="https://user:password@conda.anaconda.org/fake/noarch/a-1.0-0.tar.bz2",
        tmp_dir=tmp_path,
    )
    pcd = PackageCacheData(tmp_path)
    extracted_package_info = tmp_path / "a-1.0-0" / "info"
    extracted_package_info.mkdir(parents=True, exist_ok=True)

    pcd.insert(pkg_record, remove_auth=remove_auth)

    json_content = (extracted_package_info / "repodata_record.json").read_text()
    if remove_auth:
        assert "user:password@conda.anaconda.org" not in json_content
    else:
        assert "user:password@conda.anaconda.org" in json_content


@pytest.mark.integration
@pytest.mark.parametrize(
    "credentials",
    [
        pytest.param(f"{AUTH_USER}:{AUTH_PASSWORD}@", id="basic-auth"),
        pytest.param(f"t/{AUTH_TOKEN}/", id="token"),
    ],
)
@pytest.mark.usefixtures("clear_cache", "clear_conda_session_cache")
def test_explicit_url_with_credentials_uses_cache_offline(
    tmp_pkgs_dir: Path,
    auth_channel_server: str,
    credentials: str,
    monkeypatch: MonkeyPatch,
):
    """An @EXPLICIT URL with credentials finds its cached package offline (#17105)."""
    if credentials.startswith("t/"):
        channel_url = f"http://{auth_channel_server}/{credentials}{subdir}"
    else:
        channel_url = f"http://{credentials}{auth_channel_server}/{subdir}"
    explicit_url = f"{channel_url}/{zlib_conda_fn}"
    get_package_records_from_explicit([explicit_url])

    monkeypatch.setenv("CONDA_OFFLINE", "true")
    reset_context()
    # drop the online session cached by the first fetch
    get_session.cache_clear()
    CondaSession.cache_clear()
    PackageCacheData._cache_.clear()
    (record,) = get_package_records_from_explicit([explicit_url])
    assert record.fn == zlib_conda_fn


def test_progressive_fetch_extract_init_sanitizes_credentials(mocker):
    auth_url = "https://user:password@example.test/t/my-token/linux-64/demo-1.0-0.conda"
    digest = "a" * 64
    spec = MatchSpec({"url": auth_url}, sha256=digest)
    rec = PackageRecord(
        name="normal-pkg",
        version="2.0.0",
        build="0",
        build_number=0,
        channel="conda-forge",
        subdir="linux-64",
        fn="normal-pkg-2.0.0-0.conda",
    )

    debug_spy = mocker.spy(package_cache_data.log, "debug")
    ProgressiveFetchExtract([spec, rec])

    init_msg = next(
        args[0] % args[1:]
        for args, _ in debug_spy.call_args_list
        if "instantiating ProgressiveFetchExtract with" in args[0]
    )

    assert "password" not in init_msg
    assert "my-token" not in init_msg

    assert "demo-1.0-0.conda" in init_msg
    assert f"sha256={digest}" in init_msg
    assert rec.dist_str() in init_msg

    assert spec.get("url") == auth_url
    assert spec.get("sha256") == digest


def test_progressive_fetch_extract_progress_labels():
    native_spec = MatchSpec({"url": "https://example.test/linux-64/demo-1.0-0.conda"})
    label_native = _format_fetch_description(
        *_fetch_task_label(native_spec), native_spec.get("size")
    )
    assert label_native == "%-20.20s | " % "demo-1.0-0.conda"

    wheel_spec = MatchSpec(
        {"url": "file:///tmp/channel/noarch/profiletools-0.2.0-py3-none-any.whl"}
    )
    label_wheel = _format_fetch_description(
        *_fetch_task_label(wheel_spec), wheel_spec.get("size")
    )
    assert (
        label_wheel == "%-20.20s | " % "profiletools-0.2.0-py3-none-any.whl"
    )

    auth_query_spec = MatchSpec(
        {
            "url": "https://user:password@example.test/t/token123/linux-64/testpkg-1.0.conda?download=direct#sha256=123"
        }
    )
    label_auth = _format_fetch_description(
        *_fetch_task_label(auth_query_spec), auth_query_spec.get("size")
    )
    assert label_auth == "testpkg-1.0.conda    | "

    long_name = "extremely_long_package_name_exceeding_twenty_chars-1.0.0.conda"
    long_spec = MatchSpec({"url": f"https://example.test/linux-64/{long_name}"})
    label_long = _format_fetch_description(
        *_fetch_task_label(long_spec), long_spec.get("size")
    )
    assert label_long == "extremely_long_packa | "

    rec = PackageRecord(
        name="numpy",
        version="1.24.0",
        build="py310h000000_0",
        build_number=0,
        size=1048576,
    )
    label_rec = _format_fetch_description(
        *_fetch_task_label(rec), rec.get("size")
    )
    assert label_rec == "%-20.20s | %-9s | " % ("numpy-1.24.0", "1.0 MB")
