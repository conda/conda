# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
import os
import re
import subprocess

import pytest

from conda.auxlib.ish import dals
from conda.base.constants import PREFIX_PLACEHOLDER
from conda.common.compat import on_mac, on_win
from conda.core.portability import (
    MAX_SHEBANG_LENGTH,
    SHEBANG_REGEX,
    batch_codesign_calls,
    generate_shebang_for_entry_point,
    replace_long_shebang,
    update_prefix,
)
from conda.models.enums import FileMode

CONTENT = b"content line " * 5


def test_shebang_regex_matches():
    shebang = b"#!/simple/shebang"
    match = re.match(SHEBANG_REGEX, shebang, re.MULTILINE)
    assert match.groups() == (b"#!/simple/shebang", b"/simple/shebang", b"")

    # two lines
    shebang = b"#!/simple/shebang\nsecond line\n"
    match = re.match(SHEBANG_REGEX, shebang, re.MULTILINE)
    assert match.groups() == (b"#!/simple/shebang", b"/simple/shebang", b"")

    # with spaces
    shebang = b"#!/simple/shebang\nsecond line\n"
    match = re.match(SHEBANG_REGEX, shebang, re.MULTILINE)
    assert match.groups() == (b"#!/simple/shebang", b"/simple/shebang", b"")

    # with spaces
    shebang = b"#!    /simple/shebang\nsecond line\n"
    match = re.match(SHEBANG_REGEX, shebang, re.MULTILINE)
    assert match.groups() == (b"#!    /simple/shebang", b"/simple/shebang", b"")

    # with escaped spaces and flags
    shebang = b"#!/simple/shebang/escaped\\ space --and --flags -x\nsecond line\n"
    match = re.match(SHEBANG_REGEX, shebang, re.MULTILINE)
    assert match.groups() == (
        b"#!/simple/shebang/escaped\\ space --and --flags -x",
        b"/simple/shebang/escaped\\ space",
        b" --and --flags -x",
    )


def test_replace_simple_shebang_no_replacement():
    # simple shebang no replacement
    # NOTE: we don't do anything if the binary contains spaces! not our problem :)
    shebang = b"#!/simple/shebang/escaped\\ space --and --flags -x"
    data = b"\n".join((shebang, CONTENT, CONTENT, CONTENT))
    new_data = replace_long_shebang(FileMode.text, data)
    assert data == new_data


def test_replace_long_shebang_with_truncation_python():
    # long shebang with truncation
    #   executable name is 'python'
    shebang = b"#!/" + b"shebang/" * 100 + b"python" + b" --and --flags -x"
    assert len(shebang) > MAX_SHEBANG_LENGTH
    data = b"\n".join((shebang, CONTENT, CONTENT, CONTENT))
    new_data = replace_long_shebang(FileMode.text, data)
    new_shebang = b"#!/usr/bin/env python --and --flags -x"
    assert len(new_shebang) < MAX_SHEBANG_LENGTH
    new_expected_data = b"\n".join((new_shebang, CONTENT, CONTENT, CONTENT))
    assert new_expected_data == new_data


def test_replace_long_shebang_with_truncation_escaped_space():
    # long shebang with truncation
    #   executable name is 'escaped space'
    shebang = b"#!/" + b"shebang/" * 100 + b"escaped\\ space" + b" --and --flags -x"
    assert len(shebang) > MAX_SHEBANG_LENGTH
    data = b"\n".join((shebang, CONTENT, CONTENT, CONTENT))
    new_data = replace_long_shebang(FileMode.text, data)
    new_shebang = b"#!/usr/bin/env escaped\\ space --and --flags -x"
    assert len(new_shebang) < MAX_SHEBANG_LENGTH
    new_expected_data = b"\n".join((new_shebang, CONTENT, CONTENT, CONTENT))
    assert new_expected_data == new_data


def test_replace_normal_shebang_spaces_in_prefix_python():
    # normal shebang with escaped spaces in prefix
    #   executable name is 'python'
    shebang = b"#!/she\\ bang/python --and --flags -x"
    assert len(shebang) < MAX_SHEBANG_LENGTH
    data = b"\n".join((shebang, CONTENT, CONTENT, CONTENT))
    new_data = replace_long_shebang(FileMode.text, data)
    new_shebang = b"#!/usr/bin/env python --and --flags -x"
    assert len(new_shebang) < MAX_SHEBANG_LENGTH
    new_expected_data = b"\n".join((new_shebang, CONTENT, CONTENT, CONTENT))
    assert new_expected_data == new_data


def test_replace_normal_shebang_spaces_in_prefix_escaped_space():
    # normal shebang with escaped spaces in prefix
    #   executable name is 'escaped space'
    shebang = b"#!/she\\ bang/escaped\\ space --and --flags -x"
    assert len(shebang) < MAX_SHEBANG_LENGTH
    data = b"\n".join((shebang, CONTENT, CONTENT, CONTENT))
    new_data = replace_long_shebang(FileMode.text, data)
    new_shebang = b"#!/usr/bin/env escaped\\ space --and --flags -x"
    assert len(new_shebang) < MAX_SHEBANG_LENGTH
    new_expected_data = b"\n".join((new_shebang, CONTENT, CONTENT, CONTENT))
    assert new_expected_data == new_data


def test_replace_long_shebang_spaces_in_prefix():
    # long shebang with escaped spaces in prefix
    shebang = b"#!/" + b"she\\ bang/" * 100 + b"python --and --flags -x"
    assert len(shebang) > MAX_SHEBANG_LENGTH
    data = b"\n".join((shebang, CONTENT, CONTENT, CONTENT))
    new_data = replace_long_shebang(FileMode.text, data)
    new_shebang = b"#!/usr/bin/env python --and --flags -x"
    assert len(new_shebang) < MAX_SHEBANG_LENGTH
    new_expected_data = b"\n".join((new_shebang, CONTENT, CONTENT, CONTENT))
    assert new_expected_data == new_data


def test_replace_normal_shebang_pound_in_prefix():
    shebang = b"#!/she#bang/python --and --flags -x"
    data = b"\n".join((shebang, CONTENT, CONTENT, CONTENT))
    new_data = replace_long_shebang(FileMode.text, data)
    new_shebang = b"#!/usr/bin/env python --and --flags -x"
    assert new_data == b"\n".join((new_shebang, CONTENT, CONTENT, CONTENT))


@pytest.mark.parametrize("with_usr_bin_env", (True, False))
def test_generate_shebang_pound_in_executable(tmp_path, with_usr_bin_env):
    executable = str(tmp_path / "pre#fix" / "bin" / "python")
    shebang = generate_shebang_for_entry_point(executable, with_usr_bin_env)
    if with_usr_bin_env:
        assert shebang == "#!/usr/bin/env python\n"
    else:
        assert shebang.startswith("#!/bin/sh\n")
        assert f'"{executable}"' in shebang


# conda-build and rattler-build use different host prefix naming conventions.
@pytest.mark.parametrize(
    "prefix_name",
    (
        pytest.param("_h_env_placehold", id="conda-build"),
        pytest.param("host_env_placehold", id="rattler-build"),
    ),
)
def test_generate_shebang_preserves_build_prefix(
    monkeypatch,
    tmp_path,
    prefix_name,
):
    build_prefix = tmp_path / (prefix_name * 40)
    executable = build_prefix / "bin" / "python"
    assert len(f"#!{executable}\n") > MAX_SHEBANG_LENGTH

    monkeypatch.setenv("CONDA_BUILD", "1")
    monkeypatch.setenv("PREFIX", str(build_prefix))

    assert generate_shebang_for_entry_point(str(executable), with_usr_bin_env=True) == (
        f"#!{executable}\n"
    )


def test_generate_shebang_does_not_preserve_non_placeholder_long_build_prefix(
    monkeypatch,
    tmp_path,
):
    build_prefix = tmp_path / ("build_prefix" * 40)
    executable = build_prefix / "bin" / "python"
    assert len(f"#!{executable}\n") > MAX_SHEBANG_LENGTH

    monkeypatch.setenv("CONDA_BUILD", "1")
    monkeypatch.setenv("PREFIX", str(build_prefix))

    assert (
        generate_shebang_for_entry_point(str(executable), with_usr_bin_env=True)
        == "#!/usr/bin/env python\n"
    )


def test_generate_shebang_does_not_preserve_non_placeholder_spaced_build_prefix(
    monkeypatch,
    tmp_path,
):
    build_prefix = tmp_path / "build prefix with spaces"
    executable = build_prefix / "bin" / "python"
    assert " " in str(executable)

    monkeypatch.setenv("CONDA_BUILD", "1")
    monkeypatch.setenv("PREFIX", str(build_prefix))

    assert (
        generate_shebang_for_entry_point(str(executable), with_usr_bin_env=True)
        == "#!/usr/bin/env python\n"
    )


def test_generate_shebang_does_not_preserve_outside_build_prefix(
    monkeypatch,
    tmp_path,
):
    build_prefix = tmp_path / ("host_env_placehold" * 40)
    executable = tmp_path / ("outside" * 80) / "bin" / "python"
    assert len(f"#!{executable}\n") > MAX_SHEBANG_LENGTH

    monkeypatch.setenv("CONDA_BUILD", "1")
    monkeypatch.setenv("PREFIX", str(build_prefix))

    assert (
        generate_shebang_for_entry_point(str(executable), with_usr_bin_env=True)
        == "#!/usr/bin/env python\n"
    )


def test_generate_shebang_normalizes_build_prefix_paths(monkeypatch, tmp_path):
    build_prefix = tmp_path / ("host_env_placehold" * 40)
    executable = build_prefix / ".." / ("outside" * 80) / "bin" / "python"
    assert len(f"#!{executable}\n") > MAX_SHEBANG_LENGTH

    monkeypatch.setenv("CONDA_BUILD", "1")
    monkeypatch.setenv("PREFIX", str(build_prefix))

    assert (
        generate_shebang_for_entry_point(str(executable), with_usr_bin_env=True)
        == "#!/usr/bin/env python\n"
    )


@pytest.mark.skipif(on_win, reason="Shebang replacement only needed on Unix systems")
def test_escaped_prefix_replaced_only_shebang(tmp_path):
    """
    In order to deal with spaces and shebangs, we first escape the spaces
    in the shebang and then post-process it with the /usr/bin/env trick.

    However, we must NOT escape other occurrences of the prefix in the file.
    """
    new_prefix = "/a/path/with/s p a c e s"
    contents = dals(
        f"""
        #!{PREFIX_PLACEHOLDER}/python
        data = "{PREFIX_PLACEHOLDER}"
        """
    )
    script = os.path.join(tmp_path, "executable_script")
    with open(script, "wb") as f:
        f.write(contents.encode("utf-8"))
    update_prefix(path=script, new_prefix=new_prefix, placeholder=PREFIX_PLACEHOLDER)

    with open(script) as f:
        for i, line in enumerate(f):
            if i == 0:
                assert line.startswith("#!/usr/bin/env python")
            elif i == 1:
                assert new_prefix in line


@pytest.mark.skipif(not on_mac, reason="codesign is macOS-only")
def test_update_prefix_batches_osx_arm64_codesign(tmp_path, mocker):
    placeholder = "/some-placeholder"
    new_prefix = "/usr/local"

    def write_binary(name):
        path = tmp_path / name
        path.write_bytes(b"\x7fMach-O.../some-placeholder/bin/tool\0")
        return path

    codesign = mocker.patch("conda.core.portability.subprocess.run")
    direct = write_binary("direct")

    update_prefix(
        direct,
        new_prefix,
        placeholder=placeholder,
        mode=FileMode.binary,
        subdir="osx-arm64",
    )

    codesign.assert_called_once_with(
        ["/usr/bin/codesign", "-s", "-", "-f", os.path.realpath(direct)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    codesign.reset_mock()
    first = write_binary("first")
    second = write_binary("second")

    with batch_codesign_calls():
        update_prefix(
            first,
            new_prefix,
            placeholder=placeholder,
            mode=FileMode.binary,
            subdir="osx-arm64",
        )
        update_prefix(
            second,
            new_prefix,
            placeholder=placeholder,
            mode=FileMode.binary,
            subdir="osx-arm64",
        )
        codesign.assert_not_called()

    codesign.assert_called_once_with(
        [
            "/usr/bin/codesign",
            "-s",
            "-",
            "-f",
            os.path.realpath(first),
            os.path.realpath(second),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


@pytest.mark.parametrize(
    "target_subdir,expected",
    [("win-64", True), ("linux-64", False), ("osx-arm64", False)],
)
def test_subdir_is_win_noarch_follows_target_subdir(
    monkeypatch: pytest.MonkeyPatch, target_subdir: str, expected: bool
):
    from conda.base.context import reset_context
    from conda.core.portability import _subdir_is_win

    monkeypatch.setenv("CONDA_SUBDIR", target_subdir)
    reset_context()
    assert _subdir_is_win("noarch") is expected
    assert _subdir_is_win("win-arm64") is True
    assert _subdir_is_win("linux-aarch64") is False
