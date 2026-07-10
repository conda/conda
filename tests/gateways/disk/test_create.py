# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
from __future__ import annotations

import errno
import os
from contextlib import nullcontext
from shutil import copy2, copyfile
from stat import S_IWRITE
from typing import TYPE_CHECKING

import pytest

from conda.common.compat import on_win
from conda.exceptions import LinkSourceNotFoundError
from conda.gateways.disk import create
from conda.gateways.disk.create import create_link
from conda.gateways.disk.link import link
from conda.models.enums import LinkType

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize(
    "function,raises",
    [
        ("extract_tarball", TypeError),
    ],
)
def test_deprecations(function: str, raises: type[Exception] | None) -> None:
    raises_context = pytest.raises(raises) if raises else nullcontext()
    with pytest.deprecated_call(), raises_context:
        getattr(create, function)()


def test_create_link_missing_source_raises_link_source_not_found(tmp_path):
    src = str(tmp_path / "missing-source")
    dst = str(tmp_path / "destination")

    with pytest.raises(LinkSourceNotFoundError) as exc:
        create_link(src, dst, LinkType.softlink)

    assert exc.value.src == src


@pytest.mark.parametrize(
    "fallback_copy,raises",
    [
        pytest.param(True, False, id="fallback-to-copy"),
        pytest.param(False, True, id="raise-error"),
    ],
)
def test_create_hardlink_across_fs(mocker, tmp_path: Path, fallback_copy, raises):
    source = tmp_path / "pkgs" / "index.json"
    source.parent.mkdir()
    source.touch()
    dest_dir = tmp_path / "dest"
    dest_dir.mkdir()

    # simulate pkgs/ and env/ residing on different filesystems
    def cross_device_link(src, dst):
        if dst == dest_dir:
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        return link(src, dst)

    mocker.patch("conda.gateways.disk.create.link", side_effect=cross_device_link)

    if raises:
        with pytest.raises(OSError):
            create_link(
                source,
                dest_dir,
                link_type=LinkType.hardlink,
                fallback_copy=fallback_copy,
            )
            assert not (dest_dir / "test-source").exists
    else:
        create_link(
            source, dest_dir, link_type=LinkType.hardlink, fallback_copy=fallback_copy
        )
        assert (dest_dir / "test-source").exists


@pytest.mark.skipif(on_win, reason="symlinks are copied as files on Windows")
@pytest.mark.parametrize(
    "absolute,target_is_dir,expected_symlink",
    [
        pytest.param(False, False, True, id="relative-file"),
        pytest.param(False, True, True, id="relative-directory"),
        pytest.param(True, False, False, id="absolute-file"),
        pytest.param(True, True, True, id="absolute-directory"),
    ],
)
def test_copy_symlink(
    tmp_path: Path, absolute: bool, target_is_dir: bool, expected_symlink: bool
) -> None:
    target = tmp_path / "target"
    if target_is_dir:
        target.mkdir()
    else:
        target.write_text("content")
    src = tmp_path / "src"
    link_target = str(target) if absolute else target.name
    src.symlink_to(link_target)
    dst = tmp_path / "dst"

    create.copy(str(src), str(dst))

    assert dst.is_symlink() == expected_symlink
    if expected_symlink:
        assert os.readlink(dst) == link_target
    if not target_is_dir:
        assert dst.read_text() == "content"


def test_copy_uses_clonefile_on_macos(monkeypatch: pytest.MonkeyPatch, tmp_path):
    source = tmp_path / "source"
    target = tmp_path / "target"
    source.write_text("contents")
    clone_calls = []

    class CloneFile:
        argtypes = None
        restype = None

        def __call__(self, src, dst, flags):
            clone_calls.append((src, dst, flags))
            copyfile(src, dst)
            return 0

    class LibC:
        clonefile = CloneFile()

    monkeypatch.setattr(create, "on_mac", True)
    monkeypatch.setattr(create, "CDLL", lambda *args, **kwargs: LibC())
    monkeypatch.setattr(
        create,
        "_do_copy",
        lambda src, dst: pytest.fail("copy fallback should not be used"),
    )
    monkeypatch.setattr(create, "_CLONEFILE_UNSUPPORTED_DEVICES", set())
    monkeypatch.setattr(create, "_CLONEFILE_SUPPORTED_DEVICES", set())
    monkeypatch.setattr(create, "_CLONEFILE", None)

    create.copy(str(source), str(target))

    assert target.read_text() == "contents"
    assert clone_calls == [(bytes(source), bytes(target), 0)]


def test_copy_caches_unsupported_clonefile_device_pair(
    monkeypatch: pytest.MonkeyPatch, tmp_path
):
    source = tmp_path / "source"
    target_one = tmp_path / "target-one"
    target_two = tmp_path / "target-two"
    source.write_text("contents")
    clone_calls = []
    copy_calls = []

    class CloneFile:
        argtypes = None
        restype = None

        def __call__(self, src, dst, flags):
            clone_calls.append((src, dst, flags))
            return -1

    class LibC:
        clonefile = CloneFile()

    def copy_fallback(src, dst):
        copy_calls.append((src, dst))
        copyfile(src, dst)

    monkeypatch.setattr(create, "on_mac", True)
    monkeypatch.setattr(create, "CDLL", lambda *args, **kwargs: LibC())
    monkeypatch.setattr(create, "get_errno", lambda: errno.ENOTSUP)
    monkeypatch.setattr(create, "_do_copy", copy_fallback)
    monkeypatch.setattr(create, "_CLONEFILE_UNSUPPORTED_DEVICES", set())
    monkeypatch.setattr(create, "_CLONEFILE_SUPPORTED_DEVICES", set())
    monkeypatch.setattr(create, "_CLONEFILE", None)

    create.copy(str(source), str(target_one))
    create.copy(str(source), str(target_two))

    assert target_one.read_text() == "contents"
    assert target_two.read_text() == "contents"
    assert len(clone_calls) == 1
    assert copy_calls == [
        (str(source), str(target_one)),
        (str(source), str(target_two)),
    ]


def test_clone_file_supported_reuses_device_probe(
    monkeypatch: pytest.MonkeyPatch, tmp_path
):
    source = tmp_path / "source"
    source.write_text("contents")
    clone_calls = []

    class CloneFile:
        argtypes = None
        restype = None

        def __call__(self, src, dst, flags):
            clone_calls.append((src, dst, flags))
            copyfile(src, dst)
            return 0

    class LibC:
        clonefile = CloneFile()

    monkeypatch.setattr(create, "on_mac", True)
    monkeypatch.setattr(create, "CDLL", lambda *args, **kwargs: LibC())
    monkeypatch.setattr(create, "_CLONEFILE_UNSUPPORTED_DEVICES", set())
    monkeypatch.setattr(create, "_CLONEFILE_SUPPORTED_DEVICES", set())
    monkeypatch.setattr(create, "_CLONEFILE", None)

    assert create.clone_file_supported(str(source), str(tmp_path))
    assert create.clone_file_supported(str(source), str(tmp_path))
    assert len(clone_calls) == 1


@pytest.mark.skipif(not create.on_mac, reason="clonefile is only available on macOS")
def test_clone_directory_macos(tmp_path):
    source = tmp_path / "source"
    target = tmp_path / "target"
    (source / "nested").mkdir(parents=True)
    source_file = source / "nested/file"
    source_file.write_text("source")

    if not create.clone_directory(str(source), str(target)):
        pytest.skip("filesystem does not support recursive clonefile")

    target_file = target / "nested/file"
    assert target_file.read_text() == "source"
    assert source_file.stat().st_ino != target_file.stat().st_ino

    target_file.write_text("target")
    assert source_file.read_text() == "source"


def test_copy_over_existing_target_skips_clonefile(
    monkeypatch: pytest.MonkeyPatch, tmp_path
):
    source = tmp_path / "source"
    target = tmp_path / "target"
    source.write_text("new")
    target.write_text("old")

    monkeypatch.setattr(create, "on_mac", True)
    monkeypatch.setattr(
        create,
        "CDLL",
        lambda *args, **kwargs: pytest.fail("clonefile should not be loaded"),
    )

    create.copy(str(source), str(target))

    assert target.read_text() == "new"


@pytest.mark.parametrize(
    "ioctl_errno,source_size,target_names,expected_ioctl_calls,expected_copy_calls",
    (
        (None, 64 * 1024, ("target",), 1, 0),
        (None, 1024, ("target",), 0, 1),
        (errno.ENOTTY, 64 * 1024, ("target-one", "target-two"), 1, 2),
    ),
    ids=(
        "linux-ficlone",
        "linux-ficlone-skips-tiny-file",
        "linux-ficlone-unsupported-cache",
    ),
)
def test_copy_linux_ficlone_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    ioctl_errno,
    source_size,
    target_names,
    expected_ioctl_calls,
    expected_copy_calls,
):
    source = tmp_path / "source"
    source.write_bytes(b"x" * source_size)
    ioctl_calls = []
    copy_calls = []

    def ioctl(dst_fd, request, src_fd):
        ioctl_calls.append((dst_fd, request, src_fd))
        if ioctl_errno is not None:
            raise OSError(ioctl_errno, "unsupported")
        os.lseek(src_fd, 0, os.SEEK_SET)
        os.write(dst_fd, os.read(src_fd, source_size))

    def copy_fallback(src, dst):
        copy_calls.append((src, dst))
        if expected_copy_calls == 0:
            pytest.fail("copy fallback should not be used")
        copyfile(src, dst)

    monkeypatch.setattr(create, "on_mac", False)
    monkeypatch.setattr(create, "on_linux", True)
    monkeypatch.setattr(create, "_FICLONE_IOCTL", ioctl)
    monkeypatch.setattr(create, "_do_copy", copy_fallback)
    create._FICLONE_UNSUPPORTED_DEVICES.clear()

    for target_name in target_names:
        create.copy(str(source), str(tmp_path / target_name))

    for target_name in target_names:
        assert (tmp_path / target_name).read_bytes() == source.read_bytes()
    assert len(ioctl_calls) == expected_ioctl_calls
    assert all(call[1] == create._FICLONE for call in ioctl_calls)
    assert len(copy_calls) == expected_copy_calls


def test_copy_link_type_does_not_fall_back_to_hardlink(
    monkeypatch: pytest.MonkeyPatch, tmp_path
):
    source = tmp_path / "source"
    target = tmp_path / "target"
    source.write_text("contents")
    link_calls = []

    def copy_fallback(src, dst):
        copyfile(src, dst)
        return create.LinkType.copy

    monkeypatch.setattr(create, "_clone_file", lambda *args: False)
    monkeypatch.setattr(create, "link", lambda *args: link_calls.append(args))
    monkeypatch.setattr(create, "_do_copy", copy_fallback)

    create.create_link(str(source), str(target), create.LinkType.copy)

    assert target.read_text() == "contents"
    assert target.stat().st_nlink == 1
    assert link_calls == []


@pytest.mark.parametrize(
    (
        "on_win",
        "copyfile_result",
        "initial_target",
        "expects_python_copy",
        "expects_removed_target",
    ),
    (
        (True, True, None, False, False),
        (False, True, None, True, False),
        (True, False, "partial", True, True),
    ),
    ids=("windows-copyfile", "non-windows-copy", "windows-copyfile-fallback"),
)
def test_do_copy_windows_copyfile_path(
    mocker,
    tmp_path,
    on_win,
    copyfile_result,
    initial_target,
    expects_python_copy,
    expects_removed_target,
):
    source = tmp_path / "source"
    target = tmp_path / "target"
    source.write_text("contents")
    os.utime(source, (1_600_000_000, 1_600_000_000))
    if initial_target is not None:
        target.write_text(initial_target)
    copy_calls = []
    python_copy_calls = []
    removed = []
    rm_rf = create.rm_rf
    original_copyfileobj = create.copyfileobj

    def copy_file(src, dst, fail_if_exists):
        copy_calls.append((src, dst, fail_if_exists))
        if copyfile_result:
            copy2(src, dst)
        return copyfile_result

    def copyfileobj_spy(*args, **kwargs):
        python_copy_calls.append(args[2] if len(args) > 2 else kwargs.get("length"))
        return original_copyfileobj(*args, **kwargs)

    def remove(path):
        removed.append(path)
        rm_rf(path)

    win_copyfile = (
        copy_file
        if on_win
        else lambda *args: pytest.fail("CopyFileW should be Windows-only")
    )

    mocker.patch.object(create, "on_win", on_win)
    mocker.patch.object(create, "_WIN_COPYFILE", win_copyfile)
    mocker.patch.object(create, "copyfileobj", copyfileobj_spy)
    mocker.patch.object(create, "rm_rf", remove)

    copystat = mocker.spy(create, "copystat")

    create._do_copy(source, target)

    assert target.read_text() == "contents"
    assert target.stat().st_mtime_ns == source.stat().st_mtime_ns
    if expects_python_copy:
        copystat.assert_called_once_with(source, target)
    else:
        copystat.assert_not_called()
    assert copy_calls == ([(str(source), str(target), True)] if on_win else [])
    assert bool(python_copy_calls) is expects_python_copy
    assert removed == ([str(target)] if expects_removed_target else [])


def test_win_copy_file_prefers_copyfile2(
    mocker,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
):
    source = tmp_path / "source"
    target = tmp_path / "target"
    source.write_text("contents")

    def copy_file2(src, dst, flags):
        copyfile(src, dst)

    winapi = mocker.Mock()
    winapi.COPY_FILE_ALLOW_DECRYPTED_DESTINATION = 1
    winapi.COPY_FILE_FAIL_IF_EXISTS = 2
    winapi.CopyFile2.side_effect = copy_file2
    mocker.patch.dict("sys.modules", {"_winapi": winapi})
    monkeypatch.setattr(create, "on_win", True)
    monkeypatch.setattr(create, "_WIN_COPYFILE", None)

    assert create._win_copy_file(source, target)
    assert target.read_text() == "contents"
    winapi.CopyFile2.assert_called_once_with(str(source), str(target), 3)


def test_win_copy_file_falls_back_to_copyfilew(
    mocker,
    tmp_path,
):
    source = tmp_path / "source"
    target = tmp_path / "target"
    source.write_text("contents")
    os.utime(source, (1_600_000_000, 1_600_000_000))

    def copy_file_w(src, dst, fail_if_exists):
        copyfile(src, dst)
        return True

    copy_file_w = mocker.Mock(side_effect=copy_file_w)
    windll = mocker.Mock()
    windll.kernel32.CopyFileW = copy_file_w
    mocker.patch.dict("sys.modules", {"_winapi": None})
    mocker.patch("ctypes.windll", windll, create=True)
    mocker.patch.object(create, "on_win", True)
    mocker.patch.object(create, "_WIN_COPYFILE", None)

    assert create._win_copy_file(source, target)
    assert target.read_text() == "contents"
    assert target.stat().st_mtime_ns == source.stat().st_mtime_ns
    copy_file_w.assert_called_once_with(str(source), str(target), True)


@pytest.mark.skipif(not create.on_win, reason="requires Windows")
@pytest.mark.parametrize("backend", ["copyfile2", "copyfilew"])
@pytest.mark.parametrize("read_only", [False, True])
def test_win_copy_file_native(mocker, tmp_path, backend, read_only):
    import _winapi

    if backend == "copyfile2" and not hasattr(_winapi, "CopyFile2"):
        pytest.skip("CopyFile2 requires Python 3.12 or newer")
    if backend == "copyfilew":
        mocker.patch.dict("sys.modules", {"_winapi": None})

    source = tmp_path / "source"
    target = tmp_path / "target"
    source.write_text("contents")
    os.utime(source, ns=(1_600_000_000_123_456_700, 1_600_000_000_123_456_700))
    if read_only:
        source.chmod(source.stat().st_mode & ~S_IWRITE)
    mocker.patch.object(create, "_WIN_COPYFILE", None)

    assert create._win_copy_file(source, target)
    assert target.read_text() == "contents"
    assert target.stat().st_mtime_ns == source.stat().st_mtime_ns
    assert bool(target.stat().st_mode & S_IWRITE) is not read_only
