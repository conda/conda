# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""Tools for cross-OS portability."""

from __future__ import annotations

import os
import re
import struct
import subprocess
import threading
from contextlib import contextmanager
from logging import getLogger
from os.path import basename, realpath
from typing import TYPE_CHECKING

from ..auxlib.ish import dals
from ..base.constants import PREFIX_PLACEHOLDER
from ..base.context import context
from ..common.compat import on_linux, on_mac
from ..exceptions import BinaryPrefixReplacementError, CondaIOError
from ..gateways.disk.update import CancelOperation, update_file_in_place_as_binary
from ..models.enums import FileMode

log = getLogger(__name__)

if TYPE_CHECKING:
    from collections.abc import Iterator


# three capture groups: whole_shebang, executable, options
SHEBANG_REGEX = (
    rb"^(#!"  # pretty much the whole match string
    rb"(?:[ ]*)"  # allow spaces between #! and beginning of the executable path
    rb"(/(?:\\ |[^ \n\r\t])*)"  # the executable is the next text block without an escaped space or non-space whitespace character
    rb"(.*)"  # the rest of the line can contain option flags
    rb")$"
)  # end whole_shebang group

MAX_SHEBANG_LENGTH = 127 if on_linux else 512  # Not used on Windows

# These are the most common file encodings that we run across when having to replace our
# PREFIX_PLACEHOLDER string. They apply to binary and text formats.
# More information/discussion: https://github.com/conda/conda/pull/9946
POPULAR_ENCODINGS = (
    "utf-8",
    "utf-16-le",
    "utf-16-be",
    "utf-32-le",
    "utf-32-be",
)


class _PaddingError(Exception):
    pass


def _subdir_is_win(subdir: str) -> bool:
    """
    Determine if the given `subdir` corresponds to a Windows operating system.

    Args:
        subdir: The subdirectory name which may contain an OS identifier.

    Returns:
        Returns True if `subdir` indicates a Windows OS; otherwise, False.
    """
    if "-" in subdir:
        os, _ = subdir.lower().split("-", 1)
        return os == "win"
    else:
        # For noarch, check whether the target environment is for windows
        return context.subdir.startswith("win-")


def update_prefix(
    path: str,
    new_prefix: str,
    placeholder: str = PREFIX_PLACEHOLDER,
    mode: FileMode = FileMode.text,
    subdir: str = context.subdir,
) -> None:
    """
    Update the prefix in a file or directory.

    Args:
        path: The path to the file or directory.
        new_prefix: The new prefix to replace the old prefix with.
        placeholder: The placeholder to use for the old prefix. Defaults to PREFIX_PLACEHOLDER.
        mode: The file mode. Defaults to FileMode.text.
        subdir: The subdirectory. Defaults to context.subdir.
    """
    if _subdir_is_win(subdir) and mode == FileMode.text:
        # force all prefix replacements to forward slashes to simplify need to escape backslashes
        # replace with unix-style path separators
        new_prefix = new_prefix.replace("\\", "/")

    def _update_prefix(original_data):
        """
        A function that updates the prefix in a file or directory.

        Args:
            original_data: The original data to be updated.

        Returns:
            The updated data after prefix replacement.
        """
        # Step 1. do all prefix replacement
        data = replace_prefix(mode, original_data, placeholder, new_prefix, subdir)

        # Step 2. if the shebang is too long or the new prefix contains spaces, shorten it using
        # /usr/bin/env trick -- NOTE: this trick assumes the environment WILL BE activated
        if not _subdir_is_win(subdir):
            data = replace_long_shebang(mode, data)

        # Step 3. if the before and after content is the same, skip writing
        if data == original_data:
            raise CancelOperation()

        # Step 4. if we have a binary file, make sure the byte size is the same before
        #         and after the update
        if mode == FileMode.binary and len(data) != len(original_data):
            raise BinaryPrefixReplacementError(
                path, placeholder, new_prefix, len(original_data), len(data)
            )

        return data

    updated = update_file_in_place_as_binary(realpath(path), _update_prefix)

    if updated and mode == FileMode.binary and subdir == "osx-arm64" and on_mac:
        _codesign_or_enqueue(realpath(path))


_codesign_batch_state = threading.local()


def _run_codesign(paths: list[str]) -> None:
    if not paths:
        return

    # macOS Darwin has ARG_MAX ~ 1 MB; per-path cost is typically
    # 100-200 bytes of fully-qualified realpath. 500-path chunks stay
    # well under the cap.
    chunk_size = 500
    for i in range(0, len(paths), chunk_size):
        subprocess.run(
            ["/usr/bin/codesign", "-s", "-", "-f", *paths[i : i + chunk_size]],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )


def _codesign_or_enqueue(path: str) -> None:
    paths = getattr(_codesign_batch_state, "paths", None)
    if paths is None:
        _run_codesign([path])
    else:
        paths.append(path)


@contextmanager
def batch_codesign_calls() -> Iterator[None]:
    """Batch osx-arm64 ``codesign`` calls made by :func:`update_prefix`.

    Direct ``update_prefix`` callers keep the old immediate-signing behavior.
    Transaction verification wraps prefix rewrites in this context so the
    rewritten intermediates can be signed with fewer subprocesses before they
    are linked into the target prefix. See #15975.
    """
    parent_paths = getattr(_codesign_batch_state, "paths", None)
    paths: list[str] = []
    _codesign_batch_state.paths = paths
    succeeded = False
    try:
        yield
        succeeded = True
    finally:
        if parent_paths is None:
            delattr(_codesign_batch_state, "paths")
        else:
            _codesign_batch_state.paths = parent_paths
        if succeeded:
            if parent_paths is None:
                _run_codesign(paths)
            else:
                parent_paths.extend(paths)


def replace_prefix(
    mode: FileMode,
    data: bytes,
    placeholder: str,
    new_prefix: str,
    subdir: str = "noarch",
) -> bytes:
    """
    Replaces `placeholder` text with the `new_prefix` provided. The `mode` provided can
    either be text or binary.

    We use the `POPULAR_ENCODINGS` module level constant defined above to make several
    passes at replacing the placeholder. We do this to account for as many encodings as
    possible. If this causes any performance problems in the future, it could potentially
    be removed (i.e. just using the most popular "utf-8" encoding").

    More information/discussion available here: https://github.com/conda/conda/pull/9946

    Args:
        mode: The mode of operation.
        data: The original data to be updated.
        placeholder: The placeholder to be replaced.
        new_prefix: The new prefix to be used.
        subdir: The subdirectory to be used.

    Returns:
        The updated data after prefix replacement.
    """
    for encoding in POPULAR_ENCODINGS:
        if mode == FileMode.text:
            if not _subdir_is_win(subdir):
                # if new_prefix contains spaces, it might break the shebang!
                # handle this by escaping the spaces early, which will trigger a
                # /usr/bin/env replacement later on
                newline_pos = data.find(b"\n")
                if newline_pos > -1:
                    shebang_line, rest_of_data = data[:newline_pos], data[newline_pos:]
                    shebang_placeholder = f"#!{placeholder}".encode(encoding)
                    if shebang_placeholder in shebang_line:
                        escaped_shebang = f"#!{new_prefix}".replace(" ", "\\ ").encode(
                            encoding
                        )
                        shebang_line = shebang_line.replace(
                            shebang_placeholder, escaped_shebang
                        )
                        data = shebang_line + rest_of_data
            # the rest of the file can be replaced normally
            data = data.replace(
                placeholder.encode(encoding), new_prefix.encode(encoding)
            )
        elif mode == FileMode.binary:
            data = binary_replace(
                data,
                placeholder.encode(encoding),
                new_prefix.encode(encoding),
                encoding=encoding,
                subdir=subdir,
            )
        else:
            raise CondaIOError(f"Invalid mode: {mode!r}")
    return data


def binary_replace(
    data: bytes,
    search: bytes,
    replacement: bytes,
    encoding: str = "utf-8",
    subdir: str = "noarch",
) -> bytes:
    """
    Replaces occurrences of a search string with a replacement string in a given byte string.

    Args:
        data: The byte string in which to perform the replacements.
        search: The string to search for in the byte string.
        replacement: The string to replace occurrences of the search string with.
        encoding: The encoding to use when encoding and decoding strings. Defaults to "utf-8".
        subdir: The subdirectory to search for. Defaults to "noarch".

    Returns:
        The byte string with the replacements made.

    Raises:
        _PaddingError: If the padding calculation results in a negative value.

    This function performs replacements only for pyzzer-type entry points on Windows.
    For all other cases, it returns the original byte string unchanged.
    """
    zeros = "\0".encode(encoding)
    if _subdir_is_win(subdir):
        # on Windows for binary files, we currently only replace a pyzzer-type entry point
        #   we skip all other prefix replacement
        if has_pyzzer_entry_point(data):
            return replace_pyzzer_entry_point_shebang(data, search, replacement)
        else:
            return data

    def replace(match: re.Match[bytes]) -> bytes:
        """
        Replaces occurrences of the search string with the replacement string in a matched group.

        Args:
            match: The matched group containing the search string.

        Returns:
            The replaced string with padding.

        Raises:
            _PaddingError: If the padding calculation results in a negative value.
        """
        occurrences = match.group().count(search)
        padding = (len(search) - len(replacement)) * occurrences
        if padding < 0:
            raise _PaddingError
        return match.group().replace(search, replacement) + b"\0" * padding

    original_data_len = len(data)
    pat = re.compile(
        re.escape(search) + b"(?:(?!(?:" + zeros + b")).)*" + zeros, flags=re.DOTALL
    )
    data = pat.sub(replace, data)
    if len(data) != original_data_len:
        raise RuntimeError("Replaced data has different length than original.")

    return data


def has_pyzzer_entry_point(data: bytes) -> bool:
    """
    Check if the given byte string contains a pyzzer entry point.

    Args:
        data: The byte string to check.

    Returns:
        True if the byte string contains a pyzzer entry point, False otherwise.
    """
    pos: int = data.rfind(b"PK\x05\x06")
    return pos >= 0


def replace_pyzzer_entry_point_shebang(
    all_data: bytes, placeholder: bytes, new_prefix: str
) -> bytes:
    """
    Code adapted from pyzzer. This is meant to deal with entry point exe's created by distlib,
    which consist of a launcher, then a shebang, then a zip archive of the entry point code to run.
    We need to change the shebang.
    https://bitbucket.org/vinay.sajip/pyzzer/src/5d5740cb04308f067d5844a56fbe91e7a27efccc/pyzzer/__init__.py?at=default&fileviewer=file-view-default#__init__.py-112  # NOQA

    Args:
        all_data: The byte string to search for the entry point.
        placeholder: The placeholder string to search for in the entry point.
        new_prefix: The new prefix to replace the placeholder string with.

    Returns:
        The updated byte string with the replaced shebang.
    """
    # Copyright (c) 2013 Vinay Sajip.
    #
    # Permission is hereby granted, free of charge, to any person obtaining a copy
    # of this software and associated documentation files (the "Software"), to deal
    # in the Software without restriction, including without limitation the rights
    # to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
    # copies of the Software, and to permit persons to whom the Software is
    # furnished to do so, subject to the following conditions:
    #
    # The above copyright notice and this permission notice shall be included in
    # all copies or substantial portions of the Software.
    #
    # THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
    # IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
    # FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
    # AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
    # LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    # OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
    # THE SOFTWARE.
    launcher = shebang = None
    pos = all_data.rfind(b"PK\x05\x06")
    if pos >= 0:
        end_cdr = all_data[pos + 12 : pos + 20]
        cdr_size, cdr_offset = struct.unpack("<LL", end_cdr)
        arc_pos = pos - cdr_size - cdr_offset
        data = all_data[arc_pos:]
        if arc_pos > 0:
            pos = all_data.rfind(b"#!", 0, arc_pos)
            if pos >= 0:
                shebang = all_data[pos:arc_pos]
                if pos > 0:
                    launcher = all_data[:pos]

        if data and shebang and launcher:
            if hasattr(placeholder, "encode"):
                placeholder = placeholder.encode("utf-8")
            if hasattr(new_prefix, "encode"):
                new_prefix = new_prefix.encode("utf-8")
            shebang = shebang.replace(placeholder, new_prefix)
            all_data = b"".join([launcher, shebang, data])
    return all_data


def replace_long_shebang(mode: FileMode, data: bytes) -> bytes:
    """
    Replace long shebang lines in text mode with a shorter one.

    Args:
        mode: The file mode.
        data: The byte string to search for the entry point.

    Returns:
        The updated byte string with the replaced shebang.
    """
    # this function only changes a shebang line if it exists and is greater than 127 characters
    if mode == FileMode.text:
        if not isinstance(data, bytes):
            try:
                data = bytes(data, encoding="utf-8")
            except:
                data = data.encode("utf-8")

        shebang_match = re.match(SHEBANG_REGEX, data, re.MULTILINE)
        if shebang_match:
            whole_shebang, executable, options = shebang_match.groups()
            prefix, executable_name = executable.decode("utf-8").rsplit("/", 1)
            # the macOS kernel ends the shebang line at '#' or newline:
            # https://github.com/apple-oss-distributions/xnu/blob/f6217f891ac0bb64f3d375211650a4c1ff8ca1ea/bsd/kern/kern_exec.c#L584-L591
            # https://github.com/apple-oss-distributions/xnu/blob/f6217f891ac0bb64f3d375211650a4c1ff8ca1ea/bsd/kern/kern_exec.c#L345
            if (
                len(whole_shebang) > MAX_SHEBANG_LENGTH
                or "\\ " in prefix
                or "#" in prefix
            ):
                new_shebang = (
                    f"#!/usr/bin/env {executable_name}{options.decode('utf-8')}"
                )
                data = data.replace(whole_shebang, new_shebang.encode("utf-8"))

    else:
        # TODO: binary shebangs exist; figure this out in the future if text works well
        pass
    return data


def generate_shebang_for_entry_point(
    executable: str, with_usr_bin_env: bool = False
) -> str:
    """
    This function can be used to generate a shebang line for Python entry points.

    Use cases:
    - At install/link time, to generate the `noarch: python` entry points.
    - conda init uses it to create its own entry point during conda-build

    Args:
        executable: The path to the Python executable.
        with_usr_bin_env: Whether to use the `/usr/bin/env` approach.

    Returns:
        The generated shebang line.
    """
    shebang = f"#!{executable}\n"
    build_prefix = os.environ.get("PREFIX")
    build_prefix_markers = ("_h_env_placehold", "host_env_placehold")
    executable_has_build_prefix = any(
        path_part.startswith(build_prefix_markers)
        for path_part in os.path.abspath(executable).split(os.sep)
    )
    if os.environ.get("CONDA_BUILD") == "1" and executable_has_build_prefix:
        executable_in_prefix = True
        if build_prefix:
            executable_path = os.path.abspath(executable)
            build_prefix = os.path.abspath(build_prefix)
            try:
                executable_in_prefix = (
                    os.path.commonpath((executable_path, build_prefix)) == build_prefix
                )
            except ValueError:
                executable_in_prefix = False
        if executable_in_prefix:
            # The build tool will relocate this prefix at installation time.
            return shebang

    # In principle, the naive shebang will work as long as the path
    # to the python executable does not contain spaces or '#' AND it's not
    # longer than 127 characters. Otherwise, we must fix it
    # '#' ends the shebang line on macOS (see replace_long_shebang)
    if len(shebang) > MAX_SHEBANG_LENGTH or " " in executable or "#" in executable:
        if with_usr_bin_env:
            # This approach works well for all cases BUT it requires
            # the executable to be in PATH. In other words, the environment
            # needs to be activated!
            shebang = f"#!/usr/bin/env {basename(executable)}\n"
        else:
            # This approach follows a method inspired by `pypa/distlib`
            # https://github.com/pypa/distlib/blob/91aa92e64/distlib/scripts.py#L129
            # Explanation: these lines are both valid Python and shell :)
            # 1. Python will read it as a triple-quoted string; end of story
            # 2. The shell will see:
            #    * '' (empty string)
            #    * 'exec' "path/with spaces/to/python" "this file" "arguments"
            #    * # ''' (inline comment with three quotes, ignored by shell)
            # This method works well BUT in some shells, $PS1 is dropped, which
            # makes the prompt disappear. This is very problematic for the conda
            # entry point! Details: https://github.com/conda/conda/issues/11885
            shebang = dals(
                f"""
                #!/bin/sh
                '''exec' "{executable}" "$0" "$@" #'''
                """
            )

    return shebang
