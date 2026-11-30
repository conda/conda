# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
from __future__ import annotations

from argparse import Namespace
from os.path import isdir
from shutil import copytree
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pytest

from conda.auxlib.ish import dals
from conda.base.context import context, reset_context
from conda.common.compat import on_mac, on_win
from conda.common.path import BIN_DIRECTORY
from conda.core import link, path_actions
from conda.core.link import PrefixSetup, UnlinkLinkTransaction
from conda.core.package_cache_data import PackageCacheData
from conda.core.path_actions import BulkClonePathAction, RemoveLinkedPackageRecordAction
from conda.core.prefix_data import PrefixData
from conda.exceptions import LinkError, LinkScriptError, RemoveError
from conda.gateways.disk.create import write_as_json_to_file
from conda.gateways.disk.read import compute_sum
from conda.models.enums import LinkType, NoarchType, PathEnum
from conda.models.records import (
    PackageCacheRecord,
    PackageRecord,
    PathDataV1,
    PathsData,
    PrefixRecord,
)

from ..test_package_cache_policies import load_condarc

if TYPE_CHECKING:
    from pathlib import Path

    from pytest_mock import MockerFixture


def test_make_unlink_actions_uses_prefix_record_json_filename_for_conda_meta():
    prefix_record = PrefixRecord(
        name="idna",
        version="3.10",
        build="py3_none_any_0",
        build_number=0,
        channel="https://example.com/noarch",
        subdir="noarch",
        fn="idna-3.10-py3-none-any.whl",
        url="https://example.com/noarch/idna-3.10-py3-none-any.whl",
        extracted_package_dir="/pkgs/idna-3.10-py3-none-any",
        files=(),
    )

    actions = link.make_unlink_actions({}, "/target", prefix_record)
    remove_record_action = next(
        action
        for action in actions
        if isinstance(action, RemoveLinkedPackageRecordAction)
    )

    assert (
        remove_record_action.target_short_path
        == "conda-meta/idna-3.10-py3_none_any_0.json"
    )


def test_determine_link_type_prefers_copy_on_clone_capable_macos(monkeypatch):
    monkeypatch.setattr(link.sys, "platform", "darwin")
    monkeypatch.setattr(link, "clone_file_supported", lambda *args: True)
    monkeypatch.setattr(
        link,
        "hardlink_supported",
        lambda *args: pytest.fail("APFS clone should be preferred"),
    )

    assert link.determine_link_type("/package", "/prefix") == LinkType.copy


def test_aggregate_link_actions_excludes_noarch_python():
    action = object.__new__(link.LinkPathAction)
    action.link_type = LinkType.copy
    action.source_path_data = SimpleNamespace(path_type=PathEnum.hardlink)
    action.package_info = SimpleNamespace(
        repodata_record=SimpleNamespace(noarch=NoarchType.python),
        package_metadata=None,
    )
    actions = (action,)

    assert link.UnlinkLinkTransaction._aggregate_link_actions(actions) is actions


def test_aggregate_link_actions_uses_directory_clone(monkeypatch):
    package_info = SimpleNamespace(
        extracted_package_dir="/package",
        repodata_record=SimpleNamespace(noarch=None),
        package_metadata=None,
    )
    action = link.LinkPathAction(
        {},
        package_info,
        "/package",
        "lib/demo.py",
        "/prefix",
        "lib/demo.py",
        LinkType.copy,
        SimpleNamespace(path_type=PathEnum.hardlink),
    )
    monkeypatch.setattr(link, "clone_file_supported", lambda *args: True)

    actions = link.UnlinkLinkTransaction._aggregate_link_actions((action,))

    assert len(actions) == 1
    assert isinstance(actions[0], BulkClonePathAction)


@pytest.mark.parametrize(
    "native_clone",
    (
        pytest.param(False, id="copytree"),
        pytest.param(
            True,
            marks=pytest.mark.skipif(not on_mac, reason="clonefile requires macOS"),
            id="clonefile",
        ),
    ),
)
def test_transaction_clones_package_and_records_files(
    tmp_path, tmp_pkgs_dir, empty_env, monkeypatch, mocker, native_clone
):
    package_dir = tmp_pkgs_dir / "demo-1.0-0"
    (package_dir / "info").mkdir(parents=True)
    (package_dir / "lib/demo").mkdir(parents=True)
    contents = {"lib/demo/one.txt": "one", "lib/demo/two.txt": "two"}
    paths = []
    for short_path, text in contents.items():
        source = package_dir / short_path
        source.write_text(text)
        paths.append(
            PathDataV1(
                _path=short_path,
                path_type=PathEnum.hardlink,
                sha256=compute_sum(source, "sha256"),
                size_in_bytes=source.stat().st_size,
            )
        )
    record = PackageCacheRecord(
        name="demo",
        version="1.0",
        build="0",
        build_number=0,
        subdir=context.subdir,
        channel="https://example.com/channel",
        url=f"https://example.com/channel/{context.subdir}/demo-1.0-0.conda",
        fn="demo-1.0-0.conda",
        extracted_package_dir=str(package_dir),
        package_tarball_full_path=str(tmp_pkgs_dir / "demo-1.0-0.conda"),
    )
    write_as_json_to_file(package_dir / "info/index.json", record)
    write_as_json_to_file(
        package_dir / "info/paths.json", PathsData(paths_version=1, paths=paths)
    )
    PackageCacheData(tmp_pkgs_dir).insert(record)
    monkeypatch.setenv("CONDA_ALWAYS_COPY", "true")
    reset_context()
    if native_clone:
        if not path_actions.clone_directory(
            str(package_dir / "lib"), str(tmp_path / "clone-probe")
        ):
            pytest.skip("filesystem does not support recursive clonefile")
    else:
        mocker.patch.object(link, "clone_file_supported", return_value=True)
        mocker.patch(
            "conda.gateways.disk.create._clone_file",
            side_effect=lambda source, target: (
                isdir(source) and copytree(source, target) is not None
            ),
        )
    clone = mocker.spy(path_actions, "clone_directory")
    transaction = UnlinkLinkTransaction(
        PrefixSetup(str(empty_env), (), (record,), (), ("demo",), ())
    )

    transaction.execute()

    clone.assert_called_once_with(str(package_dir / "lib"), str(empty_env / "lib"))
    assert clone.spy_return is True
    assert {
        path.relative_to(empty_env).as_posix(): path.read_text()
        for path in (empty_env / "lib").rglob("*")
        if path.is_file()
    } == contents
    prefix_data = PrefixData(empty_env)
    prefix_data.reload()
    installed = prefix_data.get("demo")
    assert set(installed.files) == set(contents)
    assert installed.link.type == LinkType.copy
    assert {path.path for path in installed.paths_data.paths} == set(contents)
    for path in installed.paths_data.paths:
        assert path.path_type == PathEnum.hardlink
        assert (
            path.sha256
            == path.sha256_in_prefix
            == compute_sum(empty_env / path.path, "sha256")
        )
        assert path.size_in_bytes == (empty_env / path.path).stat().st_size


def test_calculate_change_report_revised_variant():
    """
    Test to ensure that the change report will categorize a change in variant as
    a "REVISED" package.
    """
    unlink_precs = [
        PackageRecord(
            **{
                "channel": "pkgs/main/linux-64",
                "name": "mypackage_decrease_build",
                "version": "2.3.9",
                "build": "py35_0",
                # notice the build number decrease between the unlink and link precs
                "build_number": 200,
            }
        ),
        PackageRecord(
            **{
                "channel": "pkgs/main/linux-64",
                "name": "mypackage",
                "version": "2.3.9",
                "build": "py35_0",
                # notice the build number stay the same between the unlink and link precs
                "build_number": 0,
            }
        ),
    ]

    link_precs = [
        PackageRecord(
            **{
                "channel": "pkgs/main/linux-64",
                "name": "mypackage_decrease_build",
                "version": "2.3.9",
                "build": "py36_0",
                "build_number": 100,
            }
        ),
        PackageRecord(
            **{
                "channel": "pkgs/main/linux-64",
                "name": "mypackage",
                "version": "2.3.9",
                "build": "py36_0",
                "build_number": 0,
            }
        ),
    ]

    change_report = link.UnlinkLinkTransaction._calculate_change_report(
        "notarealprefix", unlink_precs, link_precs, (), (), ()
    )

    assert (
        change_report.revised_precs.get("global:mypackage_decrease_build") is not None
    )
    assert change_report.revised_precs.get("global:mypackage") is not None


def test_calculate_change_report_downgrade():
    """
    Test to ensure that the change report will categorize a downgrade of a package
    """
    unlink_precs = [
        PackageRecord(
            **{
                "channel": "pkgs/main/linux-64",
                "name": "mypackage_downgrade_version",
                "version": "2.3.9",
                "build": "py36_0",
                "build_number": 0,
            }
        ),
        PackageRecord(
            **{
                "channel": "pkgs/main/linux-64",
                "name": "mypackage_downgrade_build",
                "version": "2.3.9",
                "build": "py36_0",
                "build_number": 1,
            }
        ),
    ]

    link_precs = [
        PackageRecord(
            **{
                "channel": "pkgs/main/linux-64",
                "name": "mypackage_downgrade_version",
                "version": "2.3.8",
                "build": "py36_0",
                "build_number": 0,
            }
        ),
        PackageRecord(
            **{
                "channel": "pkgs/main/linux-64",
                "name": "mypackage_downgrade_build",
                "version": "2.3.9",
                "build": "py36_0",
                "build_number": 0,
            }
        ),
    ]

    change_report = link.UnlinkLinkTransaction._calculate_change_report(
        "notarealprefix", unlink_precs, link_precs, (), (), ()
    )

    # ensure downgrade version gets added to the downgrade section
    assert (
        change_report.downgraded_precs.get("global:mypackage_downgrade_version")
        is not None
    )

    # ensure downgrade build number gets added to the downgrade section
    assert (
        change_report.downgraded_precs.get("global:mypackage_downgrade_build")
        is not None
    )


def test_calculate_change_report_update():
    """
    Test to ensure that the change report will categorize an upgrade of a package
    """
    unlink_precs = [
        PackageRecord(
            **{
                "channel": "pkgs/main/linux-64",
                "name": "mypackage",
                "version": "2.3.9",
                "build": "py35_0",
                "build_number": 0,
            }
        ),
        PackageRecord(
            **{
                "channel": "pkgs/main/linux-64",
                "name": "mypackage_upgrade_build",
                "version": "2.3.9",
                "build": "py36_0",
                "build_number": 1,
            }
        ),
    ]

    link_precs = [
        PackageRecord(
            **{
                "channel": "pkgs/main/linux-64",
                "name": "mypackage",
                "version": "2.4.9",
                "build": "py36_0",
                "build_number": 0,
            }
        ),
        PackageRecord(
            **{
                "channel": "pkgs/main/linux-64",
                "name": "mypackage_upgrade_build",
                "version": "2.3.9",
                "build": "py36_0",
                "build_number": 2,
            }
        ),
    ]

    change_report = link.UnlinkLinkTransaction._calculate_change_report(
        "notarealprefix", unlink_precs, link_precs, (), (), ()
    )

    assert change_report.updated_precs.get("global:mypackage") is not None
    assert change_report.updated_precs.get("global:mypackage_upgrade_build") is not None


def test_calculate_change_report_superseded():
    """
    Test to ensure that the change report will categorize a superseded package
    """
    unlink_precs = [
        PackageRecord(
            **{
                "channel": "pkgs/main/linux-64",
                "name": "mypackage",
                "version": "2.3.9",
                "build": "py35_0",
                "build_number": 0,
            }
        ),
    ]

    link_precs = [
        PackageRecord(
            **{
                "channel": "conda-forge/linux-64",
                "name": "mypackage",
                "version": "2.3.9",
                "build": "py36_0",
                "build_number": 0,
            }
        ),
    ]

    change_report = link.UnlinkLinkTransaction._calculate_change_report(
        "notarealprefix", unlink_precs, link_precs, (), (), ()
    )

    assert change_report.superseded_precs.get("global:mypackage") is not None


def test_cleanup_transaction_artifacts_removes_only_created_prefixes(tmp_path):
    """
    A prefix created by this transaction must be removed on cleanup, while a
    prefix that already existed must be left untouched.
    See https://github.com/conda/conda/issues/16076.
    """
    created = tmp_path / "created"
    created.mkdir()
    (created / "conda-meta").mkdir()

    preexisting = tmp_path / "preexisting"
    preexisting.mkdir()
    (preexisting / "conda-meta").mkdir()

    temp_dir = tmp_path / "temp"
    temp_dir.mkdir()

    txn = object.__new__(UnlinkLinkTransaction)
    txn.transaction_context = {
        "temp_dir": str(temp_dir),
        "created_prefixes": {str(created)},
    }

    txn._cleanup_transaction_artifacts()

    assert not created.exists()
    assert not temp_dir.exists()
    assert preexisting.exists()


def test_execute_failure_removes_created_prefixes(tmp_path, mocker):
    """Execute failure must remove prefixes this transaction created."""
    created = tmp_path / "created"
    created.mkdir()
    (created / "conda-meta").mkdir()

    preexisting = tmp_path / "preexisting"
    preexisting.mkdir()
    (preexisting / "conda-meta").mkdir()

    temp_dir = tmp_path / "temp"
    temp_dir.mkdir()

    txn = object.__new__(UnlinkLinkTransaction)
    txn._verified = True
    txn.prefix_action_groups = {}
    txn.transaction_context = {
        "temp_dir": str(temp_dir),
        "created_prefixes": {str(created)},
    }
    mocker.patch.object(txn, "_execute", side_effect=RuntimeError("boom"))

    with pytest.raises(RuntimeError, match="boom"):
        txn.execute()

    assert not created.exists()
    assert not temp_dir.exists()
    assert preexisting.exists()


def test_run_script_failure_raises_link_script_error(tmp_path):
    """A non-zero post-link script must raise LinkScriptError with its details."""
    prec = PackageRecord(
        name="mypkg",
        version="1.0",
        build="0",
        build_number=0,
        channel="pkgs/main/linux-64",
        subdir="linux-64",
    )
    prefix = tmp_path / "prefix"
    script = (
        prefix
        / BIN_DIRECTORY
        / (".mypkg-post-link.bat" if on_win else ".mypkg-post-link.sh")
    )
    script.parent.mkdir(parents=True)
    script.write_text("@exit /b 1" if on_win else "exit 1")

    with pytest.raises(LinkScriptError) as exc:
        link.run_script(str(prefix), prec, "post-link")

    assert isinstance(exc.value, LinkError)
    assert exc.value.action == "post-link"
    assert exc.value.prec is prec
    assert exc.value.path == str(script)
    assert "post-link script failed" in str(exc.value)


def named_package(name: str) -> PackageRecord:
    """Build a package record whose only meaningful field is its name."""
    return PackageRecord(name=name, version="1.0", build="0", build_number=0)


def root_prefix_with_conda_record(
    tmp_path, monkeypatch, depends: tuple[str, ...]
) -> str:
    """Create a prefix conda treats as the environment it is running from."""
    prefix = tmp_path / "root"
    (prefix / "conda-meta").mkdir(parents=True)
    monkeypatch.setenv("CONDA_ROOT_PREFIX", str(prefix))
    reset_context()
    prefix_str = context.root_prefix
    PrefixData(prefix_str).insert(
        PrefixRecord(
            name="conda",
            version="1.0",
            build="0",
            build_number=0,
            channel="test",
            subdir="noarch",
            fn="conda-1.0-0.conda",
            url="https://example.com/conda-1.0-0.conda",
            depends=depends,
        )
    )
    monkeypatch.setattr(
        type(context),
        "conda_prefix",
        property(lambda self: prefix_str),
    )
    return prefix_str


def remove_errors_for_prefix_change(
    prefix: str, *, link_precs=(), unlink_precs=()
) -> list:
    """Return RemoveError results for one prefix change."""
    setup = PrefixSetup(prefix, tuple(unlink_precs), tuple(link_precs), (), (), ())
    return [
        exc
        for exc in UnlinkLinkTransaction._verify_transaction_level({prefix: setup})
        if isinstance(exc, RemoveError)
    ]


def test_missing_conda_dependency_does_not_block_other_changes(tmp_path, monkeypatch):
    """A conda dependency absent from conda-meta is not a removal (#14051)."""
    prefix = root_prefix_with_conda_record(tmp_path, monkeypatch, ("missing-dep",))

    assert (
        remove_errors_for_prefix_change(
            prefix, link_precs=(named_package("small-executable"),)
        )
        == []
    )


def test_unlinking_conda_dependency_is_still_blocked(tmp_path, monkeypatch):
    """Replacing conda while dropping one of its dependencies is still rejected."""
    prefix = root_prefix_with_conda_record(tmp_path, monkeypatch, ())
    replacement = PackageRecord(
        name="conda",
        version="2.0",
        build="0",
        build_number=0,
        depends=["missing-dep"],
    )

    errors = remove_errors_for_prefix_change(
        prefix,
        link_precs=(replacement,),
        unlink_precs=(named_package("missing-dep"),),
    )

    assert len(errors) == 1
    assert "missing-dep" in str(errors[0])


@pytest.mark.parametrize(
    "always_copy,always_softlink,allow_softlinks,hardlink_ok,softlink_ok,expected",
    [
        # always_copy and always_softlink win without testing the filesystem
        pytest.param(True, False, True, True, True, LinkType.copy, id="always-copy"),
        pytest.param(
            False, True, False, False, False, LinkType.softlink, id="always-softlink"
        ),
        # otherwise hardlinks are preferred, then softlinks if allowed, then copies
        pytest.param(False, False, False, True, True, LinkType.hardlink, id="hardlink"),
        pytest.param(
            False, False, True, False, True, LinkType.softlink, id="allowed-softlink"
        ),
        pytest.param(
            False, False, False, False, True, LinkType.copy, id="softlink-not-allowed"
        ),
        pytest.param(
            False, False, True, False, False, LinkType.copy, id="softlink-unsupported"
        ),
    ],
)
def test_determine_link_type(
    monkeypatch: pytest.MonkeyPatch,
    mocker: MockerFixture,
    tmp_path: Path,
    always_copy: bool,
    always_softlink: bool,
    allow_softlinks: bool,
    hardlink_ok: bool,
    softlink_ok: bool,
    expected: LinkType,
):
    """The link type comes from the global context, whichever cache the package is in."""
    monkeypatch.setenv("CONDA_ALWAYS_COPY", str(always_copy))
    monkeypatch.setenv("CONDA_ALWAYS_SOFTLINK", str(always_softlink))
    monkeypatch.setenv("CONDA_ALLOW_SOFTLINKS", str(allow_softlinks))
    reset_context()
    mocker.patch.object(link, "clone_file_supported", return_value=False)
    mocker.patch.object(link, "hardlink_supported", return_value=hardlink_ok)
    mocker.patch.object(link, "softlink_supported", return_value=softlink_ok)
    extracted_package_dir = tmp_path / "pkgs" / "pkg-1.0-0"
    target_prefix = tmp_path / "prefix"

    link_type = link.determine_link_type(str(extracted_package_dir), str(target_prefix))

    assert link_type == expected


@pytest.mark.parametrize(
    "allow_softlinks,always_softlink,always_copy,hardlinks_supported,settings,expected",
    [
        pytest.param(
            "true", "true", "false", True, "", LinkType.softlink, id="cache-always"
        ),
        pytest.param(
            "true",
            "none",
            "none",
            False,
            "",
            LinkType.softlink,
            id="cache-allow-hardlink-fails",
        ),
        pytest.param(
            "true",
            "false",
            "false",
            True,
            "",
            LinkType.hardlink,
            id="cache-allow-hardlink-works",
        ),
        pytest.param(
            "false", "false", "false", False, "", LinkType.copy, id="none-copies"
        ),
        # always_copy wins over hardlinks and allowed softlinks
        pytest.param(
            "false",
            "false",
            "true",
            True,
            "",
            LinkType.copy,
            id="cache-always-copy-hardlink-works",
        ),
        pytest.param(
            "true",
            "false",
            "true",
            False,
            "",
            LinkType.copy,
            id="cache-always-copy-softlink-allowed",
        ),
        # more specific policy (defined on the pkgs_dir) overrides the global default
        pytest.param(
            "false",
            "false",
            "false",
            False,
            "allow_softlinks: true",
            LinkType.copy,
            id="global-allow-softlink-overriden-by-cache",
        ),
        pytest.param(
            "true",
            "true",
            "false",
            True,
            "always_copy: true",
            LinkType.softlink,
            id="cache-always-softlink-over-global-always",
        ),
        pytest.param(
            "true",
            "true",
            "none",
            True,
            "always_copy: true",
            LinkType.softlink,
            id="cache-always-softlink-over-global-copy",
        ),
        pytest.param(
            "false",
            "false",
            "true",
            True,
            "always_softlink: true",
            LinkType.copy,
            id="cache-always-copy-over-global-always",
        ),
        pytest.param(
            "false",
            "",
            "",
            True,
            "always_softlink: true",
            LinkType.hardlink,
            id="cache-dont-allow-softlink-global-always-softlink",
        ),
    ],
)
@pytest.mark.usefixtures("reset_conda_context")
def test_determine_link_type_uses_cache_policy(
    mocker: MockerFixture,
    tmp_path: Path,
    allow_softlinks: str,
    always_softlink: str,
    always_copy: str,
    hardlinks_supported: bool,
    settings: str,
    expected: LinkType,
):
    """The link type follows the policy of the cache the package is extracted in."""
    mocker.patch.object(link, "clone_file_supported", return_value=False)
    mocker.patch.object(link, "hardlink_supported", return_value=hardlinks_supported)
    mocker.patch.object(link, "softlink_supported", return_value=True)
    cache = tmp_path / "pkgs"
    load_condarc(
        mocker,
        dals(
            f"""
            pkgs_dirs:
              - path: {cache}
                allow_softlinks: {allow_softlinks}
                always_softlink: {always_softlink}
                always_copy: {always_copy}
            """
        )
        + settings,
    )

    link_type = link.determine_link_type(
        str(cache / "pkg-1.0-0"), str(tmp_path / "prefix")
    )

    assert link_type == expected


@pytest.mark.parametrize(
    "settings,expected",
    [
        pytest.param(
            "",
            LinkType.hardlink,
            id="default",
        ),
        pytest.param(
            "allow_softlinks: true",
            LinkType.hardlink,
            id="global-allow-softlink",
        ),
        pytest.param(
            "always_softlink: true",
            LinkType.softlink,
            id="global-always-softlink",
        ),
        pytest.param(
            "always_copy: true",
            LinkType.copy,
            id="global-always-copy",
        ),
        pytest.param(
            "always_copy: true\nallow_softlink: true",
            LinkType.copy,
            id="global-always-copy-allow-softlink",
        ),
    ],
)
@pytest.mark.usefixtures("reset_conda_context")
def test_determine_link_type_default_cache_policy(
    mocker: MockerFixture,
    tmp_path: Path,
    settings: str,
    expected: LinkType,
):
    """The link type follows the policy of the cache the package is extracted in."""
    mocker.patch.object(link, "clone_file_supported", return_value=False)
    mocker.patch.object(link, "hardlink_supported", return_value=True)
    mocker.patch.object(link, "softlink_supported", return_value=True)
    cache = tmp_path / "pkgs"
    load_condarc(
        mocker,
        dals(
            f"""
            pkgs_dirs:
              - path: {cache}
            """
        )
        + settings,
    )

    link_type = link.determine_link_type(
        str(cache / "pkg-1.0-0"), str(tmp_path / "prefix")
    )

    assert link_type == expected


@pytest.mark.usefixtures("reset_conda_context")
def test_determine_link_type_cli_copy_overrides_cache_policy(
    mocker: MockerFixture,
    tmp_path: Path,
):
    """An explicit --copy wins over a cache that sets always_copy: false."""
    mocker.patch.object(link, "hardlink_supported", return_value=True)
    mocker.patch.object(link, "softlink_supported", return_value=True)
    cache = tmp_path / "pkgs"
    load_condarc(
        mocker,
        dals(
            f"""
            pkgs_dirs:
              - path: {cache}
                always_copy: false
                allow_softlinks: true
            """
        ),
    )
    context._set_argparse_args(Namespace(copy=True))

    link_type = link.determine_link_type(
        str(cache / "pkg-1.0-0"), str(tmp_path / "prefix")
    )

    assert link_type == LinkType.copy
