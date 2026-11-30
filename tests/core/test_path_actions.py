# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
from __future__ import annotations

import importlib.util
import os
import sys
from logging import getLogger
from os.path import basename, dirname, getsize, isdir, isfile, join, lexists
from pathlib import Path
from shutil import copyfile, copytree
from stat import S_IMODE
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest

from conda import CondaMultiError
from conda.auxlib.collection import AttrDict
from conda.auxlib.ish import dals
from conda.base.context import context, reset_context
from conda.common.compat import on_win
from conda.common.iterators import groupby_to_dict as groupby
from conda.common.path import (
    BIN_DIRECTORY,
    get_python_noarch_target_path,
    get_python_short_path,
    get_python_site_packages_short_path,
    parse_entry_point_def,
    pyc_path,
    win_path_ok,
)
from conda.core import path_actions
from conda.core.link import ActionGroup, UnlinkLinkTransaction
from conda.core.path_actions import (
    BulkClonePathAction,
    CompileMultiPycAction,
    CreatePythonEntryPointAction,
    LinkPathAction,
    PrefixReplaceLinkAction,
    UnlinkPathAction,
    UpdateHistoryAction,
)
from conda.core.portability import batch_codesign_calls
from conda.exceptions import SafetyError
from conda.gateways.disk.create import create_link, mkdir_p
from conda.gateways.disk.delete import rm_rf
from conda.gateways.disk.link import islink
from conda.gateways.disk.permissions import is_executable
from conda.gateways.disk.read import compute_sum
from conda.gateways.disk.test import softlink_supported
from conda.models.channel import Channel
from conda.models.enums import FileMode, LinkType, NoarchType, PathEnum
from conda.models.package_info import Noarch, PackageInfo, PackageMetadata
from conda.models.records import PackageRecord, PathDataV1, PathsData

if TYPE_CHECKING:
    from collections.abc import Callable

    from pytest_mock import MockerFixture

    from conda.testing.fixtures import PathFactoryFixture

log = getLogger(__name__)


def make_test_file(target_dir: Path) -> str:
    """Create a test file with random content in target_dir."""
    path = target_dir / uuid4().hex
    path.write_text(uuid4().hex)
    return str(path)


def make_copy_action(package_info, prefix: Path, short_path: str):
    source_path = Path(package_info.extracted_package_dir) / short_path
    source_path_data = PathDataV1(
        _path=short_path,
        path_type=PathEnum.hardlink,
        sha256=compute_sum(source_path, "sha256"),
        size_in_bytes=getsize(source_path),
    )
    return LinkPathAction(
        {},
        package_info,
        package_info.extracted_package_dir,
        short_path,
        prefix,
        short_path,
        LinkType.copy,
        source_path_data,
    )


def load_python_file(py_file_full_path):
    spec = importlib.util.spec_from_file_location("module.name", py_file_full_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def prefix(path_factory: PathFactoryFixture) -> Path:
    path = path_factory(infix=" ")
    path.mkdir(parents=True, exist_ok=True)
    return path


@pytest.fixture
def pkgs_dir(path_factory: PathFactoryFixture) -> Path:
    path = path_factory(infix=" ")
    path.mkdir(parents=True, exist_ok=True)
    return path


@pytest.fixture
def directory_symlink() -> Callable[[Path, str | Path], None]:
    def create(link: Path, target: str | Path) -> None:
        try:
            link.symlink_to(target, target_is_directory=True)
        except OSError as error:
            if on_win and getattr(error, "winerror", None) == 1314:
                pytest.skip("directory symlinks require Windows privileges")
            raise

    return create


def test_CompileMultiPycAction_generic(prefix: Path):
    package_info = AttrDict(
        package_metadata=AttrDict(noarch=AttrDict(type=NoarchType.generic))
    )
    noarch = package_info.package_metadata and package_info.package_metadata.noarch
    assert noarch.type == NoarchType.generic
    axns = CompileMultiPycAction.create_actions({}, package_info, prefix, None, ())
    assert axns == ()

    package_info = AttrDict(package_metadata=None)
    axns = CompileMultiPycAction.create_actions({}, package_info, prefix, None, ())
    assert axns == ()


@pytest.mark.xfail(on_win, reason="pyc compilation need env on windows, see gh #8025")
def test_CompileMultiPycAction_noarch_python(prefix: Path):
    if not softlink_supported(__file__, prefix) and on_win:
        pytest.skip("softlink not supported")
    target_python_version = "%d.%d" % sys.version_info[:2]
    sp_dir = get_python_site_packages_short_path(target_python_version)
    transaction_context = {
        "target_python_version": target_python_version,
        "target_site_packages_short_path": sp_dir,
    }
    package_info = AttrDict(
        package_metadata=AttrDict(noarch=AttrDict(type=NoarchType.python))
    )

    file_link_actions = [
        AttrDict(
            source_short_path="site-packages/something.py",
            target_short_path=get_python_noarch_target_path(
                "site-packages/something.py", sp_dir
            ),
        ),
        AttrDict(
            source_short_path="site-packages/another.py",
            target_short_path=get_python_noarch_target_path(
                "site-packages/another.py", sp_dir
            ),
        ),
        AttrDict(
            # this one shouldn't get compiled
            source_short_path="something.py",
            target_short_path=get_python_noarch_target_path("something.py", sp_dir),
        ),
        AttrDict(
            # this one shouldn't get compiled
            source_short_path="another.py",
            target_short_path=get_python_noarch_target_path("another.py", sp_dir),
        ),
    ]
    axns = CompileMultiPycAction.create_actions(
        transaction_context, package_info, str(prefix), None, file_link_actions
    )

    assert len(axns) == 1
    axn = axns[0]
    source_full_paths = tuple(axn.source_full_paths)
    source_full_path0 = source_full_paths[0]
    source_full_path1 = source_full_paths[1]
    assert len(source_full_paths) == 2
    assert source_full_path0 == join(
        prefix,
        win_path_ok(
            get_python_noarch_target_path("site-packages/something.py", sp_dir)
        ),
    )
    assert source_full_path1 == join(
        prefix,
        win_path_ok(get_python_noarch_target_path("site-packages/another.py", sp_dir)),
    )
    target_full_paths = tuple(axn.target_full_paths)
    target_full_path0 = target_full_paths[0]
    target_full_path1 = target_full_paths[1]
    assert len(target_full_paths) == 2
    assert target_full_path0 == join(
        prefix,
        win_path_ok(
            pyc_path(
                get_python_noarch_target_path("site-packages/something.py", sp_dir),
                target_python_version,
            )
        ),
    )
    assert target_full_path1 == join(
        prefix,
        win_path_ok(
            pyc_path(
                get_python_noarch_target_path("site-packages/another.py", sp_dir),
                target_python_version,
            )
        ),
    )

    # make .py file in prefix that will be compiled
    mkdir_p(dirname(source_full_path0))
    with open(source_full_path0, "w") as fh:
        fh.write("value = 42\n")
    mkdir_p(dirname(source_full_path1))
    with open(source_full_path1, "w") as fh:
        fh.write("value = 43\n")

    # symlink the current python
    python_full_path = join(prefix, get_python_short_path(target_python_version))
    mkdir_p(dirname(python_full_path))
    create_link(sys.executable, python_full_path, LinkType.softlink)

    axn.execute()
    assert isfile(target_full_path0)
    assert isfile(target_full_path1)
    for path_data, target_full_path in zip(
        axn.prefix_paths_data, (target_full_path0, target_full_path1), strict=True
    ):
        assert path_data.size_in_bytes == getsize(target_full_path)

    # remove the source .py file so we're sure we're importing the pyc file below
    rm_rf(source_full_path0)
    assert not isfile(source_full_path0)
    rm_rf(source_full_path1)
    assert not isfile(source_full_path1)

    imported_pyc_file = load_python_file(target_full_path0)
    assert imported_pyc_file.value == 42
    imported_pyc_file = load_python_file(target_full_path1)
    assert imported_pyc_file.value == 43

    axn.reverse()
    assert not isfile(target_full_path0)
    assert not isfile(target_full_path1)


def test_CreatePythonEntryPointAction_generic(prefix: Path):
    package_info = AttrDict(package_metadata=None)
    axns = CreatePythonEntryPointAction.create_actions({}, package_info, prefix, None)
    assert axns == ()


def test_CreatePythonEntryPointAction_noarch_python(prefix: Path):
    target_python_version = "%d.%d" % sys.version_info[:2]
    transaction_context = {
        "target_python_version": target_python_version,
    }
    package_info = AttrDict(
        package_metadata=AttrDict(
            noarch=AttrDict(
                type=NoarchType.python,
                entry_points=(
                    "command1=some.module:main",
                    "command2=another.somewhere:go",
                ),
            )
        )
    )

    axns = CreatePythonEntryPointAction.create_actions(
        transaction_context, package_info, prefix, LinkType.hardlink
    )
    grouped_axns = groupby(lambda ax: isinstance(ax, LinkPathAction), axns)
    windows_exe_axns = grouped_axns.get(True, ())
    assert len(windows_exe_axns) == (2 if on_win else 0)
    py_ep_axns = grouped_axns.get(False, ())
    assert len(py_ep_axns) == 2

    py_ep_axn = py_ep_axns[0]

    command, module, func = parse_entry_point_def("command1=some.module:main")
    assert command == "command1"
    if on_win:
        target_short_path = f"{BIN_DIRECTORY}\\{command}-script.py"
    else:
        target_short_path = f"{BIN_DIRECTORY}/{command}"
    assert py_ep_axn.target_full_path == join(prefix, target_short_path)
    assert py_ep_axn.module == module == "some.module"
    assert py_ep_axn.func == func == "main"

    mkdir_p(dirname(py_ep_axn.target_full_path))
    py_ep_axn.execute()
    assert isfile(py_ep_axn.target_full_path)
    assert py_ep_axn.prefix_path_data.size_in_bytes == getsize(
        py_ep_axn.target_full_path
    )
    if not on_win:
        assert is_executable(py_ep_axn.target_full_path)
    with open(py_ep_axn.target_full_path) as fh:
        lines = fh.read()
        last_line = lines.splitlines()[-1].strip()
    if not on_win:
        python_full_path = join(prefix, get_python_short_path(target_python_version))
        if " " in str(prefix):
            # spaces in prefix break shebang! we use this python/shell workaround
            # also seen in virtualenv
            assert lines.startswith(
                dals(
                    f"""
                    #!/bin/sh
                    '''exec' "{python_full_path}" "$0" "$@" #'''
                    """
                )
            )
        else:
            assert lines.startswith(f"#!{python_full_path}\n")
    assert last_line == f"sys.exit({func}())"

    py_ep_axn.reverse()
    assert not isfile(py_ep_axn.target_full_path)

    if on_win:
        windows_exe_axn = windows_exe_axns[0]
        target_short_path = f"{BIN_DIRECTORY}\\{command}.exe"
        assert windows_exe_axn.target_full_path == join(prefix, target_short_path)

        mkdir_p(dirname(windows_exe_axn.target_full_path))
        windows_exe_axn.verify()
        windows_exe_axn.execute()
        assert isfile(windows_exe_axn.target_full_path)
        assert is_executable(windows_exe_axn.target_full_path)

        assert (
            compute_sum(windows_exe_axn.target_full_path, "sha256")
            == windows_exe_axn.source_path_data.sha256
        )

        windows_exe_axn.reverse()
        assert not isfile(windows_exe_axn.target_full_path)


@pytest.mark.parametrize(
    "definition,result_or_exc",
    [
        ("command1=some.module:main", ("command1", "some.module", "main")),
        (
            "command1=some.module:SomeClass.method",
            ("command1", "some.module", "SomeClass.method"),
        ),
        (
            'command1 = "some.module:main"',
            ("command1", "some.module", "main"),
        ),
        (
            "../bin/python=some.module:main",
            (ValueError, "simple file name"),
        ),
        (
            "command=.some.module:main",
            (ValueError, "not a valid absolute import of a Python module"),
        ),
        (
            "command=some..module:main",
            (ValueError, "not a valid absolute import of a Python module"),
        ),
        (
            "command=some.module:main-function",
            (ValueError, "not a valid Python function identifier"),
        ),
        (
            "command=some.module:main..function",
            (ValueError, "not a valid Python function identifier"),
        ),
    ],
)
def test_entry_point_parse_def(
    definition: str, result_or_exc: tuple[str, str, str] | tuple[Exception, str]
):
    if isinstance(result_or_exc[0], str):
        assert parse_entry_point_def(definition) == result_or_exc
    else:
        with pytest.raises(result_or_exc[0], match=result_or_exc[1]):
            parse_entry_point_def(definition)


def test_simple_LinkPathAction_hardlink(prefix: Path, pkgs_dir: Path):
    source_full_path = make_test_file(pkgs_dir)
    target_short_path = source_short_path = basename(source_full_path)

    correct_sha256 = compute_sum(source_full_path, "sha256")
    correct_size_in_bytes = getsize(source_full_path)
    path_type = PathEnum.hardlink

    source_path_data = PathDataV1(
        _path=source_short_path,
        path_type=path_type,
        sha256=correct_sha256,
        size_in_bytes=correct_size_in_bytes,
    )

    axn = LinkPathAction(
        {},
        None,
        pkgs_dir,
        source_short_path,
        prefix,
        target_short_path,
        LinkType.hardlink,
        source_path_data,
    )

    assert axn.target_full_path == join(prefix, target_short_path)
    axn.verify()
    axn.execute()
    assert isfile(axn.target_full_path)
    assert not islink(axn.target_full_path)
    assert os.lstat(axn.target_full_path).st_nlink == 2

    axn.reverse()
    assert not lexists(axn.target_full_path)


def test_simple_LinkPathAction_softlink(prefix: Path, pkgs_dir: Path):
    if not softlink_supported(__file__, prefix) and on_win:
        pytest.skip("softlink not supported")

    source_full_path = make_test_file(pkgs_dir)
    target_short_path = source_short_path = basename(source_full_path)

    correct_sha256 = compute_sum(source_full_path, "sha256")
    correct_size_in_bytes = getsize(source_full_path)
    path_type = PathEnum.hardlink

    source_path_data = PathDataV1(
        _path=source_short_path,
        path_type=path_type,
        sha256=correct_sha256,
        size_in_bytes=correct_size_in_bytes,
    )

    axn = LinkPathAction(
        {},
        None,
        pkgs_dir,
        source_short_path,
        prefix,
        target_short_path,
        LinkType.softlink,
        source_path_data,
    )

    assert axn.target_full_path == join(prefix, target_short_path)
    axn.verify()
    axn.execute()
    assert isfile(axn.target_full_path)
    assert islink(axn.target_full_path)
    assert os.lstat(axn.target_full_path).st_nlink == 1

    axn.reverse()
    assert not lexists(axn.target_full_path)
    assert lexists(source_full_path)


@pytest.mark.skipif(on_win, reason="symlinks are copied as files on Windows")
@pytest.mark.parametrize("absolute", [False, True], ids=["relative", "absolute"])
def test_link_path_action_reverse_directory_symlink(
    prefix: Path, pkgs_dir: Path, tmp_path: Path, absolute: bool
):
    external = tmp_path / "external"
    external.mkdir()
    sentinel = external / "sentinel"
    sentinel.write_text("preserve me")
    link_target = str(external) if absolute else "../external"
    source = pkgs_dir / "dirlink"
    source.symlink_to(link_target, target_is_directory=True)
    destination = prefix / "dirlink"
    axn = LinkPathAction(
        {},
        None,
        pkgs_dir,
        "dirlink",
        prefix,
        "dirlink",
        LinkType.copy,
        PathDataV1(_path="dirlink", path_type=PathEnum.softlink),
    )

    axn.verify()
    axn.execute()
    assert destination.is_symlink()
    assert os.readlink(destination) == link_target

    axn.reverse()
    assert not lexists(destination)
    assert source.is_symlink()
    assert sentinel.read_text() == "preserve me"


@pytest.mark.parametrize("absolute", [False, True], ids=["relative", "absolute"])
def test_unlink_path_action_directory_symlink(
    prefix: Path,
    tmp_path: Path,
    absolute: bool,
    directory_symlink: Callable[[Path, str | Path], None],
):
    external = tmp_path / "external"
    external.mkdir()
    sentinel = external / "sentinel"
    sentinel.write_text("preserve me")
    link_target = str(external) if absolute else join("..", "external")
    target = prefix / "dirlink"
    directory_symlink(target, link_target)
    assert target.samefile(external)
    link_target = os.readlink(target)
    axn = UnlinkPathAction({}, None, prefix, "dirlink")

    axn.verify()
    axn.execute()
    assert not lexists(target)
    assert islink(axn.holding_full_path)
    assert os.readlink(axn.holding_full_path) == link_target

    axn.reverse()
    assert target.is_symlink()
    assert os.readlink(target) == link_target
    assert not lexists(axn.holding_full_path)

    axn.execute()
    axn.cleanup()
    assert not lexists(target)
    assert not lexists(axn.holding_full_path)
    assert sentinel.read_text() == "preserve me"


def test_link_path_action_reverse_preserves_replacement_directory(
    prefix: Path, pkgs_dir: Path
):
    source = pkgs_dir / "file"
    source.write_text("original")
    axn = LinkPathAction(
        {},
        None,
        pkgs_dir,
        "file",
        prefix,
        "file",
        LinkType.copy,
        PathDataV1(_path="file", path_type=PathEnum.hardlink),
    )
    axn.verify()
    axn.execute()

    target = prefix / "file"
    target.unlink()
    target.mkdir()
    sentinel = target / "sentinel"
    sentinel.write_text("preserve me")

    axn.reverse()
    assert target.is_dir()
    assert sentinel.read_text() == "preserve me"


def test_unlink_path_action_cleanup_preserves_replacement_directory(prefix: Path):
    target = prefix / "file"
    target.mkdir()
    (target / "sentinel").write_text("preserve me")
    axn = UnlinkPathAction({}, None, prefix, "file")

    axn.verify()
    axn.execute()
    axn.cleanup()
    holding = prefix / axn.holding_short_path
    assert not lexists(target)
    assert holding.is_dir()
    assert (holding / "sentinel").read_text() == "preserve me"


@pytest.mark.parametrize(
    "existing_symlink", [False, True], ids=["new-directory", "existing-symlink"]
)
def test_simple_LinkPathAction_directory(
    prefix: Path,
    tmp_path: Path,
    existing_symlink: bool,
    directory_symlink: Callable[[Path, str | Path], None],
):
    target_short_path = join("a", "nested", "directory")
    target = prefix / target_short_path
    if existing_symlink:
        external = tmp_path / "external"
        external.mkdir()
        sentinel = external / "sentinel"
        sentinel.write_text("preserve me")
        target.parent.mkdir(parents=True)
        directory_symlink(target, external)
        link_target = os.readlink(target)

    axn = LinkPathAction(
        {},
        None,
        None,
        None,
        prefix,
        target_short_path,
        LinkType.directory,
        None,
    )
    axn.verify()
    axn.execute()

    assert isdir(join(prefix, target_short_path))

    axn.reverse()
    # this is counter-intuitive, but it's faster to tell conda to ignore folders for removal in transactions
    #    than it is to try to have it scan to see if anything else has populated that folder.
    assert lexists(axn.target_full_path)
    assert lexists(dirname(axn.target_full_path))
    assert lexists(dirname(dirname(axn.target_full_path)))
    if existing_symlink:
        assert target.is_symlink()
        assert os.readlink(target) == link_target
        assert sentinel.read_text() == "preserve me"


def test_unlink_directory_action_cleanup_preserves_symlink(
    prefix: Path,
    tmp_path: Path,
    directory_symlink: Callable[[Path, str | Path], None],
):
    external = tmp_path / "external"
    external.mkdir()
    sentinel = external / "sentinel"
    sentinel.write_text("preserve me")
    target = prefix / "directory"
    target.mkdir()
    axn = UnlinkPathAction({}, None, prefix, "directory", LinkType.directory)
    sibling = prefix / axn.holding_short_path
    directory_symlink(sibling, external)
    link_target = os.readlink(sibling)

    axn.verify()
    axn.execute()
    axn.cleanup()
    assert target.is_dir()
    assert sibling.is_symlink()
    assert os.readlink(sibling) == link_target
    assert sentinel.read_text() == "preserve me"


def test_simple_LinkPathAction_copy(prefix: Path, pkgs_dir: Path):
    source_full_path = make_test_file(pkgs_dir)
    target_short_path = source_short_path = basename(source_full_path)

    correct_sha256 = compute_sum(source_full_path, "sha256")
    correct_size_in_bytes = getsize(source_full_path)
    path_type = PathEnum.hardlink

    source_path_data = PathDataV1(
        _path=source_short_path,
        path_type=path_type,
        sha256=correct_sha256,
        size_in_bytes=correct_size_in_bytes,
    )

    axn = LinkPathAction(
        {},
        None,
        pkgs_dir,
        source_short_path,
        prefix,
        target_short_path,
        LinkType.copy,
        source_path_data,
    )

    assert axn.target_full_path == join(prefix, target_short_path)
    axn.verify()
    axn.execute()
    assert isfile(axn.target_full_path)
    assert not islink(axn.target_full_path)
    assert os.lstat(axn.target_full_path).st_nlink == 1

    axn.reverse()
    assert not lexists(axn.target_full_path)


@pytest.mark.parametrize("tampered", [False, True])
@pytest.mark.parametrize("verify", [False, True])
def test_create_python_entry_point_windows_exe_action_uses_conda_launchers(
    tmp_path: Path, mocker: MockerFixture, tampered: bool, verify: bool
):
    source_path = tmp_path / "source" / "cli-arm64.exe"
    source_path.parent.mkdir()
    source_path.write_bytes(b"launcher")
    digest = compute_sum(source_path, "sha256")
    get_launcher = mocker.patch(
        "conda.core.launchers.get_windows_launcher_stub",
        return_value=(str(source_path), digest),
    )
    target_prefix = tmp_path / "target"
    (target_prefix / "Scripts").mkdir(parents=True)
    axn = LinkPathAction.create_python_entry_point_windows_exe_action(
        {},
        None,
        target_prefix,
        LinkType.copy,
        "command=some.module:main",
        source_package_infos=("conda-launchers-package-info",),
    )
    get_launcher.assert_called_once_with(
        target_prefix,
        source_prefixes=(context.conda_prefix,),
        source_package_infos=("conda-launchers-package-info",),
    )
    if verify:
        assert axn.verify() is None
    if tampered:
        # Corruption after preparation must prevent copying even without verification.
        source_path.write_bytes(b"modified")
        with pytest.raises(SafetyError, match="SHA-256 mismatch"):
            axn.execute()
        assert not (target_prefix / "Scripts/command.exe").exists()
    else:
        axn.execute()
        assert axn.prefix_path_data.sha256 == digest
        assert (target_prefix / "Scripts/command.exe").read_bytes() == b"launcher"


def test_BulkClonePathAction_clones_missing_subtree_and_preserves_directory_state(
    monkeypatch: pytest.MonkeyPatch, prefix: Path, pkgs_dir: Path
):
    package_dir = pkgs_dir / "package"
    source_dir = package_dir / "lib/python3.12/site-packages/demo"
    source_dir.mkdir(parents=True)
    for name in ("one.py", "two.py"):
        (source_dir / name).write_text("contents")
    source_dir.chmod(0o700)
    os.utime(source_dir, (1_600_000_000, 1_600_000_000))

    site_packages = prefix / "lib/python3.12/site-packages"
    site_packages.mkdir(parents=True)
    (site_packages / "existing.py").write_text("existing")
    control = site_packages / "control"
    control.mkdir()
    expected_mode = S_IMODE(control.stat().st_mode)
    control.rmdir()

    package_info = AttrDict(extracted_package_dir=str(package_dir))
    directory_action = LinkPathAction(
        {},
        package_info,
        None,
        None,
        prefix,
        "lib/python3.12/site-packages/demo",
        LinkType.directory,
        None,
    )
    file_actions = tuple(
        make_copy_action(
            package_info, prefix, f"lib/python3.12/site-packages/demo/{name}"
        )
        for name in ("one.py", "two.py")
    )
    clone_calls = []

    def clone_directory(source, target):
        clone_calls.append((source, target))
        copytree(source, target)
        return True

    monkeypatch.setattr("conda.core.path_actions.clone_directory", clone_directory)
    action = BulkClonePathAction(directory_action, *file_actions)
    action.verify()
    action.execute()

    target_dir = site_packages / "demo"
    assert clone_calls == [(str(source_dir), str(target_dir))]
    assert S_IMODE(target_dir.stat().st_mode) == expected_mode
    assert target_dir.stat().st_mtime > 1_600_000_000
    assert all(file_action._execute_successful for file_action in file_actions)
    for file_action in file_actions:
        assert file_action.prefix_path_data is not None
        assert file_action.prefix_path_data.path == file_action.target_short_path
        assert file_action.prefix_path_data.sha256_in_prefix == compute_sum(
            file_action.target_full_path, "sha256"
        )

    action.reverse()
    assert not target_dir.exists()
    assert (site_packages / "existing.py").exists()


def test_BulkClonePathAction_reprocesses_prefix_files(
    monkeypatch: pytest.MonkeyPatch, prefix: Path, pkgs_dir: Path
):
    placeholder = "/opt/anaconda1anaconda2anaconda3"
    package_dir = pkgs_dir / "package"
    source_dir = package_dir / "bin"
    source_dir.mkdir(parents=True)
    (source_dir / "plain").write_text("plain")
    tool = source_dir / "tool"
    tool.write_text(f"prefix={placeholder}\n")
    package_info = AttrDict(
        extracted_package_dir=str(package_dir),
        repodata_record=AttrDict(subdir="osx-64"),
    )
    plain_action = make_copy_action(package_info, prefix, "bin/plain")
    source_path_data = PathDataV1(
        _path="bin/tool",
        path_type=PathEnum.hardlink,
        prefix_placeholder=placeholder,
        file_mode=FileMode.text,
        sha256=compute_sum(tool, "sha256"),
        size_in_bytes=getsize(tool),
    )
    replace_action = PrefixReplaceLinkAction(
        {"temp_dir": str(pkgs_dir / "transaction-temp")},
        package_info,
        str(package_dir),
        "bin/tool",
        str(prefix),
        "bin/tool",
        LinkType.copy,
        placeholder,
        FileMode.text,
        source_path_data,
    )
    monkeypatch.setattr(
        "conda.core.path_actions.clone_directory",
        lambda source, target: copytree(source, target) is not None,
    )

    action = BulkClonePathAction(plain_action, replace_action)
    action.verify()
    action.execute()

    installed = (prefix / "bin/tool").read_text()
    assert placeholder not in installed
    assert str(prefix) in installed


def test_BulkClonePathAction_rejects_untracked_source_files(
    monkeypatch: pytest.MonkeyPatch, prefix: Path, pkgs_dir: Path
):
    package_dir = pkgs_dir / "package"
    source_dir = package_dir / "lib/demo"
    source_dir.mkdir(parents=True)
    (source_dir / "tracked.py").write_text("tracked")
    (source_dir / "untracked.py").write_text("untracked")
    package_info = AttrDict(extracted_package_dir=str(package_dir))
    directory_action = LinkPathAction(
        {},
        package_info,
        None,
        None,
        prefix,
        "lib/demo",
        LinkType.directory,
        None,
    )
    file_action = make_copy_action(package_info, prefix, "lib/demo/tracked.py")

    monkeypatch.setattr(
        "conda.core.path_actions.clone_directory",
        lambda *args: pytest.fail("an untracked file must block directory cloning"),
    )

    def create_file(source, target, link_type, force=False):
        if link_type == LinkType.directory:
            Path(target).mkdir(parents=True, exist_ok=True)
            return
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        copyfile(source, target)

    monkeypatch.setattr("conda.core.path_actions.create_link", create_file)
    action = BulkClonePathAction(directory_action, file_action)
    action.verify()
    action.execute()

    assert (prefix / "lib/demo/tracked.py").read_text() == "tracked"
    assert not (prefix / "lib/demo/untracked.py").exists()


@pytest.mark.skipif(on_win, reason="backslashes separate directories on Windows")
@pytest.mark.parametrize("bulk_clone", [False, True], ids=["per-file", "bulk"])
@pytest.mark.parametrize(
    "short_path, alias_path",
    [(r"lib\site.py", "lib/site.py"), (r"lib\demo/site.py", "lib/demo/site.py")],
    ids=["filename", "directory"],
)
def test_BulkClonePathAction_preserves_literal_backslashes(
    mocker: MockerFixture,
    prefix: Path,
    pkgs_dir: Path,
    bulk_clone: bool,
    short_path: str,
    alias_path: str,
):
    package_dir = pkgs_dir / "package"
    source = package_dir / short_path
    source.parent.mkdir(parents=True)
    source.write_text("tracked")
    alias = package_dir / alias_path
    alias.parent.mkdir(parents=True)
    alias.write_text("untracked")
    package_info = AttrDict(extracted_package_dir=str(package_dir))
    file_action = make_copy_action(package_info, prefix, short_path)
    actions = (
        *LinkPathAction.create_directory_actions(
            {}, package_info, prefix, LinkType.copy, (file_action,)
        ),
        file_action,
    )

    def clone_directory(source, target):
        if not isdir(source) or lexists(target):
            return False
        copytree(source, target)
        return True

    mocker.patch("conda.core.path_actions.clone_directory", side_effect=clone_directory)
    if bulk_clone:
        actions = (BulkClonePathAction(*actions),)
    for action in actions:
        action.verify()
        action.execute()

    assert {
        path.relative_to(prefix).as_posix(): path.read_text()
        for path in prefix.rglob("*")
        if path.is_file()
    } == {short_path: "tracked"}


@pytest.mark.parametrize("failure", ["clone_directory", "chmod", "touch", "cleanup"])
def test_BulkClonePathAction_rolls_back_earlier_subtrees_on_failure(
    monkeypatch: pytest.MonkeyPatch,
    mocker: MockerFixture,
    prefix: Path,
    pkgs_dir: Path,
    failure: str,
):
    monkeypatch.setenv("CONDA_ROLLBACK_ENABLED", "true")
    reset_context()
    package_dir = pkgs_dir / "package"
    for directory in ("first", "second"):
        source = package_dir / directory / "file"
        source.parent.mkdir(parents=True)
        source.write_text("new")
    existing = prefix / "existing"
    existing.write_text("keep")
    package_info = PackageInfo(
        extracted_package_dir=str(package_dir),
        package_tarball_full_path=str(pkgs_dir / "demo-1-0.tar.bz2"),
        channel=Channel("defaults"),
        repodata_record=PackageRecord(
            name="demo", version="1", build="0", build_number=0
        ),
        url="https://example.com/demo-1-0.tar.bz2",
        paths_data=PathsData(paths_version=1, paths=()),
    )
    action = BulkClonePathAction(
        *(
            make_copy_action(package_info, prefix, f"{name}/file")
            for name in ("first", "second")
        )
    )
    action.verify()
    injected_error = OSError("injected clone failure")
    cloned_directories = set()

    def clone_directory(source, target):
        if not isdir(source) or lexists(target):
            return False
        if failure == "clone_directory" and Path(target).name == "second":
            assert (prefix / "first/file").is_file()
            raise injected_error
        copytree(source, target)
        cloned_directories.add(Path(target))
        return True

    mocker.patch("conda.core.path_actions.clone_directory", side_effect=clone_directory)
    if failure != "clone_directory":
        original = os.chmod if failure == "chmod" else path_actions.touch

        def fail_after_clone(path, *args, **kwargs):
            # Let copytree finish its own chmod calls before injecting a failure.
            if Path(path) == prefix / "second" and Path(path) in cloned_directories:
                assert (prefix / "first/file").is_file()
                raise injected_error
            return original(path, *args, **kwargs)

        target = "os.chmod" if failure == "chmod" else "touch"
        mocker.patch(f"conda.core.path_actions.{target}", side_effect=fail_after_clone)

    if failure == "cleanup":
        failed_cleanup = False

        def fail_first_cleanup(path, *args, **kwargs):
            nonlocal failed_cleanup
            if Path(path) == prefix / "second/file" and not failed_cleanup:
                failed_cleanup = True
                return False
            return rm_rf(path, *args, **kwargs)

        mocker.patch("conda.core.path_actions.rm_rf", side_effect=fail_first_cleanup)

    group = ActionGroup("link", package_info, (action,), str(prefix))
    error = UnlinkLinkTransaction._execute_actions(group)

    assert isinstance(error, CondaMultiError)
    assert error.errors[0] is injected_error
    assert not (prefix / "first/file").exists()
    assert not (prefix / "second/file").exists()
    assert existing.read_text() == "keep"


def test_create_file_link_actions(tmp_path):
    """
    Test that create_file_link_actions can pull "noarch: python" from a package,
    even if noarch was omitted from repodata.json. (Issue #8311)
    """
    pkgs = tmp_path / "pkgs"
    pkgs_file = pkgs / "test_foo-0-0.tar.bz2"

    # see also test_package_info.py
    index_json_record = PackageRecord(
        build=0,
        build_number=0,
        name="test_foo",
        version=0,
        channel="defaults",
        subdir=context.subdir,
        fn=pkgs_file.name,
        md5="0123456789",
    )
    icondata = "icondata"
    package_metadata = PackageMetadata(
        package_metadata_version=1,
        noarch=Noarch(type="python", entry_points=["test:foo"]),
    )

    # site-packages should be renamed to Python's site packages (given as
    # target_site_packages_short_path) whie test/path/2 should be left alone.
    paths = [
        PathDataV1(_path="site-packages/1", path_type=PathEnum.hardlink),
        PathDataV1(_path="test/path/2", path_type=PathEnum.hardlink),
    ]
    paths_data = PathsData(paths_version=0, paths=paths)

    package_info = PackageInfo(
        extracted_package_dir=str(pkgs),
        package_tarball_full_path=str(pkgs),
        channel=Channel("defaults"),
        repodata_record=index_json_record,
        url="https://some.com/place/path.tar.bz2",
        index_json_record=index_json_record,
        icondata=icondata,
        package_metadata=package_metadata,
        paths_data=paths_data,
    )

    TARGET_SITE_PACKAGES = "target-site-packages-short-path"

    required_quad = (
        {
            "target_site_packages_short_path": TARGET_SITE_PACKAGES
        },  # transaction context
        package_info,
        tmp_path / "target",
        "link-type",
    )

    file_link_actions = LinkPathAction.create_file_link_actions(*required_quad)

    assert TARGET_SITE_PACKAGES in file_link_actions[0].target_short_path
    assert TARGET_SITE_PACKAGES not in file_link_actions[1].target_short_path

    # Try without noarch:

    package_info = PackageInfo.from_objects(
        package_info,
        package_metadata=PackageMetadata(package_metadata_version=1, noarch=None),
    )

    required_quad = (
        {
            "target_site_packages_short_path": TARGET_SITE_PACKAGES
        },  # transaction context
        package_info,
        tmp_path / "target",
        "link-type",
    )

    file_link_actions = LinkPathAction.create_file_link_actions(*required_quad)

    assert TARGET_SITE_PACKAGES not in file_link_actions[0].target_short_path
    assert TARGET_SITE_PACKAGES not in file_link_actions[1].target_short_path


def test_update_history_action_reverse_prior_history(prefix: Path):
    history = prefix / "conda-meta" / "history"
    history.parent.mkdir(parents=True)
    prior = "==> 2020-01-01 00:00:00 <==\n# cmd: conda create\n"
    history.write_text(prior)

    (axn,) = UpdateHistoryAction.create_actions({}, str(prefix), (), (), ())
    axn.execute()
    assert history.is_file()
    assert history.read_text() != prior

    axn.reverse()
    assert history.is_file()
    assert history.read_text() == prior


def test_update_history_action_reverse_new_history(prefix: Path):
    history = prefix / "conda-meta" / "history"
    (axn,) = UpdateHistoryAction.create_actions({}, str(prefix), (), (), ())
    axn.execute()
    assert history.is_file()

    axn.reverse()
    assert not history.is_file()


def test_update_history_action_reverse_not_executed(prefix: Path):
    history = prefix / "conda-meta" / "history"
    history.parent.mkdir(parents=True)
    prior = "==> 2020-01-01 00:00:00 <==\n# cmd: conda create\n"
    history.write_text(prior)

    (axn,) = UpdateHistoryAction.create_actions({}, str(prefix), (), (), ())
    axn.reverse()
    assert history.is_file()
    assert history.read_text() == prior


def test_prefix_replace_hashes_after_batched_codesign(
    prefix: Path, pkgs_dir: Path, mocker
):
    mocker.patch("conda.core.portability.on_mac", True)

    def fake_codesign(cmd, **kwargs):
        for path in cmd[4:]:
            with open(path, "ab") as fh:
                fh.write(b"SIGN")

    mocker.patch("conda.core.portability.subprocess.run", side_effect=fake_codesign)

    placeholder = "/opt/" + "a" * 200
    source_short_path = "tool"
    source_full_path = join(pkgs_dir, source_short_path)
    with open(source_full_path, "wb") as fh:
        fh.write(b"\x7fELF" + placeholder.encode() + b"\0")

    source_path_data = PathDataV1(
        _path=source_short_path,
        path_type=PathEnum.hardlink,
        sha256=compute_sum(source_full_path, "sha256"),
        size_in_bytes=getsize(source_full_path),
    )
    package_info = AttrDict(
        extracted_package_dir=str(pkgs_dir),
        repodata_record=AttrDict(name="testpkg", subdir="osx-arm64"),
    )
    axn = PrefixReplaceLinkAction(
        {"temp_dir": join(str(prefix), "tmp")},
        package_info,
        str(pkgs_dir),
        source_short_path,
        str(prefix),
        source_short_path,
        LinkType.hardlink,
        placeholder,
        FileMode.binary,
        source_path_data,
    )
    mkdir_p(axn.transaction_context["temp_dir"])

    with batch_codesign_calls():
        axn.verify()
        before = compute_sum(axn.intermediate_path, "sha256")
    axn.execute()

    assert axn.prefix_path_data.sha256_in_prefix != before
    assert axn.prefix_path_data.sha256_in_prefix == compute_sum(
        axn.target_full_path, "sha256"
    )
