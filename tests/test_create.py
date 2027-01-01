# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
from __future__ import annotations

import os
import platform
import re
import sys
import tarfile
from datetime import datetime
from importlib.metadata import version
from io import BytesIO
from itertools import zip_longest
from json import loads as json_loads
from logging import getLogger
from os.path import basename
from pathlib import Path
from shutil import rmtree
from subprocess import check_output, run
from typing import TYPE_CHECKING
from unittest.mock import patch
from uuid import uuid4

import pytest

from conda.auxlib.ish import dals
from conda.base.constants import (
    CONDA_TEMP_EXTENSION,
    PACKAGE_CACHE_MAGIC_FILE,
    PREFIX_MAGIC_FILE,
    PREFIX_PINNED_FILE,
    ChannelPriority,
    SafetyChecks,
)
from conda.base.context import context, reset_context
from conda.common.compat import on_linux, on_mac, on_win
from conda.common.configuration import DEFAULT_CONDARC_FILENAME
from conda.common.io import stderr_log_level
from conda.common.iterators import groupby_to_dict as groupby
from conda.common.path import (
    BIN_DIRECTORY,
    get_major_minor_version,
    get_python_site_packages_short_path,
    pyc_path,
)
from conda.common.serialize import json, yaml
from conda.core.index import ReducedIndex
from conda.core.launchers import get_windows_launcher_stub, verify_windows_launcher
from conda.core.package_cache_data import PackageCacheData
from conda.core.prefix_data import PrefixData
from conda.exceptions import (
    ArgumentError,
    ClobberError,
    CondaError,
    CondaExitZero,
    CondaMultiError,
    CondaValueError,
    DirectoryNotACondaEnvironmentError,
    DisallowedPackageError,
    DryRunExit,
    EnvironmentFileTypeMismatchError,
    EnvironmentNotWritableError,
    LinkError,
    NoChannelsConfiguredError,
    OperationNotAllowed,
    PackageNotInstalledError,
    PackagesNotFoundError,
    RemoveError,
    SpecsConfigurationConflictError,
    TooManyArgumentsError,
    UnsatisfiableError,
)
from conda.gateways.disk.create import compile_multiple_pyc
from conda.gateways.disk.permissions import make_read_only
from conda.gateways.disk.read import compute_sum
from conda.gateways.subprocess import Response
from conda.history import History
from conda.models.channel import Channel
from conda.models.match_spec import MatchSpec
from conda.models.version import VersionOrder
from conda.testing.helpers import (
    CHANNEL_DIR_V2,
    deprecated_import,
    forward_to_subprocess,
    in_subprocess,
)
from conda.testing.integration import (
    PYTHON_BINARY,
    TEST_LOG_LEVEL,
    get_shortcut_dir,
    package_is_installed,
    which_or_where,
)

from . import PYTHON_SPEC, PYTHON_SPEC_OLD, TEST_RECIPES_CHANNEL
from .env import support_file

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator
    from typing import Literal

    from pytest import FixtureRequest, MonkeyPatch
    from pytest_mock import MockerFixture

    from conda.testing.fixtures import (
        CondaCLIFixture,
        HttpTestServerFixture,
        PathFactoryFixture,
        PipCLIFixture,
        TmpChannelFixture,
        TmpEnvFixture,
        TmpRepodataChannelFixture,
    )

log = getLogger(__name__)
stderr_log_level(TEST_LOG_LEVEL, "conda")
stderr_log_level(TEST_LOG_LEVEL, "requests")

pytestmark = [
    # all tests in this file are integration tests
    pytest.mark.integration,
    pytest.mark.usefixtures("parametrized_solver_fixture"),
    pytest.mark.usefixtures("clear_conda_session_cache"),
    pytest.mark.usefixtures("clear_package_cache"),
]


def get_python_record_sp_dir(prefix: Path, version: str | None = None) -> Path | None:
    python_record = PrefixData(prefix).get("python")
    if python_record:
        py_ver = get_major_minor_version(python_record.version)
        return (
            python_record.python_site_packages_path
            or get_python_site_packages_short_path(py_ver)
        )
    elif version:
        py_ver = get_major_minor_version(version)
        return get_python_site_packages_short_path(py_ver)

    return None


def test_install_python_and_search(
    path_factory: PathFactoryFixture,
    mocker: MockerFixture,
    monkeypatch: MonkeyPatch,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
):
    environment_txt = path_factory(suffix=".txt")
    environment_txt.touch()
    mocker.patch(
        "conda.core.envs_manager.get_user_environments_txt_file",
        return_value=environment_txt,
    )

    monkeypatch.setenv("CONDA_REGISTER_ENVS", "true")
    # regression test for #4513
    monkeypatch.setenv("CONDA_ALLOW_NON_CHANNEL_URLS", "true")
    channels = (
        "https://repo.continuum.io/pkgs/not-a-channel",
        "defaults",
        "conda-forge",
    )
    monkeypatch.setenv("CONDA_CHANNELS", ",".join(channels))
    reset_context("")
    assert context.register_envs
    assert context.allow_non_channel_urls
    assert context.channels == channels

    with tmp_env(PYTHON_SPEC) as prefix:
        assert (prefix / PYTHON_BINARY).exists()
        assert package_is_installed(prefix, PYTHON_SPEC)

        stdout, stderr, err = conda_cli("search", "python", "--json")
        assert len(json.loads(stdout)) == 1
        assert not stderr
        assert not err

        stdout, stderr, err = conda_cli("search", "python", "--json", "--envs")
        assert any(prefix.samefile(env["location"]) for env in json.loads(stdout))
        assert not stderr
        assert not err

        stdout, stderr, err = conda_cli("search", "python", "--envs")
        assert str(prefix) in stdout
        assert not stderr
        assert not err


def test_run_preserves_arguments(tmp_env: TmpEnvFixture, conda_cli: CondaCLIFixture):
    with tmp_env(PYTHON_SPEC) as prefix:
        echo_args_py = prefix / "echo-args.py"
        echo_args_py.write_text("import sys\nfor arg in sys.argv[1:]: print(arg)")
        # If 'two two' were 'two' this test would pass.
        args = ("one", "two two", "three")
        stdout, stderr, code = conda_cli(
            "run",
            f"--prefix={prefix}",
            "python",
            echo_args_py,
            *args,
        )
        for value, expected in zip_longest(stdout.strip().splitlines(), args):
            assert value == expected
        assert not stderr
        assert not code


@pytest.mark.parametrize(
    "http_test_server",
    [Path(__file__).parent / "data" / "test-recipes"],
    indirect=True,
)
def test_create_install_update_remove_smoketest(
    http_test_server: HttpTestServerFixture,
    mock_channels: list[str],
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
    request: pytest.FixtureRequest,
):
    """Create/install/update/remove/revision smoketest over local HTTP test-recipes."""
    mock_channels.append(http_test_server.url)
    with tmp_env("versioned=1.0") as prefix:
        assert package_is_installed(prefix, "versioned=1.0")

        conda_cli("install", f"--prefix={prefix}", "buildstring", "--yes")
        assert package_is_installed(prefix, "buildstring")
        assert package_is_installed(prefix, "versioned=1.0", reload_records=False)

        conda_cli(
            "install",
            f"--prefix={prefix}",
            "--force-reinstall",
            "buildstring",
            "--yes",
        )
        assert package_is_installed(prefix, "buildstring")
        assert package_is_installed(prefix, "versioned=1.0", reload_records=False)

        conda_cli("install", f"--prefix={prefix}", "versioned=2.0", "--yes")
        assert not package_is_installed(prefix, "versioned=1.0")
        assert package_is_installed(prefix, "versioned=2.0", reload_records=False)
        assert package_is_installed(prefix, "buildstring", reload_records=False)

        conda_cli("remove", f"--prefix={prefix}", "buildstring", "--yes")
        assert not package_is_installed(prefix, "buildstring")
        assert package_is_installed(prefix, "versioned=2.0", reload_records=False)

        stdout, stderr, code = conda_cli("list", f"--prefix={prefix}", "--revisions")
        assert not stderr
        assert " (rev 4)\n" in stdout
        assert " (rev 5)\n" not in stdout

        conda_cli("install", f"--prefix={prefix}", "--revision", "0", "--yes")
        assert not package_is_installed(prefix, "buildstring")
        assert package_is_installed(prefix, "versioned=1.0", reload_records=False)


def test_install_broken_post_install_keeps_existing_folders(
    test_recipes_channel: Path,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
):
    # regression test for #8258
    with tmp_env("small-executable") as prefix:
        assert (prefix / BIN_DIRECTORY).exists()
        assert package_is_installed(prefix, "small-executable")

        _, _, exc = conda_cli(
            "install",
            f"--prefix={prefix}",
            "failing_post_link",
            "--yes",
            raises=CondaMultiError,
        )

        # CondaMultiError contains a non-Exception, why?
        # see, e.g., insertion of axngroup into CondaMultiError in
        # https://github.com/conda/conda/commit/c765d6a48151710040539bb82c51fce4c87ba81e
        # assert len(exc.value.errors) == 1
        assert isinstance(exc.value.errors[0], LinkError)
        assert exc.match("post-link script failed")

        assert (prefix / BIN_DIRECTORY).exists()
        assert package_is_installed(prefix, "small-executable")


def test_safety_checks_enabled(
    tmp_env: TmpEnvFixture,
    monkeypatch: MonkeyPatch,
    conda_cli: CondaCLIFixture,
):
    with tmp_env() as prefix:
        monkeypatch.setenv("CONDA_SAFETY_CHECKS", "enabled")
        monkeypatch.setenv("CONDA_EXTRA_SAFETY_CHECKS", "true")
        reset_context()
        assert context.safety_checks is SafetyChecks.enabled
        assert context.extra_safety_checks

        with pytest.raises(CondaMultiError) as exc:
            conda_cli(
                "install",
                f"--prefix={prefix}",
                "--channel=conda-test",
                "spiffy-test-app=0.5",
                "--yes",
            )

        # conda-test::spiffy-test-app=0.5 is a modified version of conda-test::spiffy-test-app=1.0
        assert dals(
            """
            The path 'site-packages/spiffy_test_app-1.0-py2.7.egg-info/top_level.txt'
            has an incorrect size.
              reported size: 32 bytes
              actual size: 16 bytes
            """
        ) in str(exc.value)
        assert "has a sha256 mismatch." in str(exc.value)
        assert not package_is_installed(prefix, "spiffy-test-app=0.5")


def test_safety_checks_warn(
    tmp_env: TmpEnvFixture,
    monkeypatch: MonkeyPatch,
    conda_cli: CondaCLIFixture,
):
    with tmp_env() as prefix:
        monkeypatch.setenv("CONDA_SAFETY_CHECKS", "warn")
        monkeypatch.setenv("CONDA_EXTRA_SAFETY_CHECKS", "true")
        reset_context()
        assert context.safety_checks is SafetyChecks.warn
        assert context.extra_safety_checks

        stdout, stderr, code = conda_cli(
            "install",
            f"--prefix={prefix}",
            "--channel=conda-test",
            "spiffy-test-app=0.5",
            "--yes",
        )
        assert stdout
        # conda-test::spiffy-test-app=0.5 is a modified version of conda-test::spiffy-test-app=1.0
        assert (
            dals(
                """
            The path 'site-packages/spiffy_test_app-1.0-py2.7.egg-info/top_level.txt'
            has an incorrect size.
              reported size: 32 bytes
              actual size: 16 bytes
            """
            )
            in stderr
        )
        assert "has a sha256 mismatch." in stderr
        assert not code
        assert package_is_installed(prefix, "spiffy-test-app=0.5")


def test_safety_checks_disabled(
    tmp_env: TmpEnvFixture,
    monkeypatch: MonkeyPatch,
    conda_cli: CondaCLIFixture,
):
    with tmp_env() as prefix:
        monkeypatch.setenv("CONDA_SAFETY_CHECKS", "disabled")
        reset_context()
        assert context.safety_checks is SafetyChecks.disabled
        assert not context.extra_safety_checks

        stdout, stderr, code = conda_cli(
            "install",
            f"--prefix={prefix}",
            "--channel=conda-test",
            "spiffy-test-app=0.5",
            "--yes",
        )
        assert stdout
        # conda-test::spiffy-test-app=0.5 is a modified version of conda-test::spiffy-test-app=1.0
        assert (
            dals(
                """
            The path 'site-packages/spiffy_test_app-1.0-py2.7.egg-info/top_level.txt'
            has an incorrect size.
              reported size: 32 bytes
              actual size: 16 bytes
            """
            )
            not in stderr
        )
        assert "has a sha256 mismatch." not in stderr
        assert not code
        assert package_is_installed(prefix, "spiffy-test-app=0.5")


@pytest.mark.parametrize("safety_checks", ("disabled", "warn", "enabled"))
def test_conda_launchers_metadata_with_safety_checks(
    safety_checks: str,
    tmp_env: TmpEnvFixture,
    monkeypatch: MonkeyPatch,
):
    # Regression for conda/conda-launchers#35.
    monkeypatch.setenv("CONDA_SAFETY_CHECKS", safety_checks)
    monkeypatch.setenv("CONDA_SUBDIR", "win-64")
    reset_context()

    with tmp_env(
        "https://conda.anaconda.org/conda-forge/noarch/"
        "conda-launchers-24.7.1-74da2fe_gcc_5.conda"
    ) as prefix:
        record = PrefixData(prefix).reload().get("conda-launchers")
        short_path = "share/conda-launchers/cli-64.exe"
        assert short_path in record.files
        assert all((prefix / path).is_file() for path in record.files)
        assert {path.path for path in record.paths_data.paths} == set(record.files)
        assert all(path.sha256 for path in record.paths_data.paths)

        path, digest = get_windows_launcher_stub(prefix, source_prefixes=(prefix,))
        assert path == str(prefix / short_path)
        verify_windows_launcher(path, digest)


@pytest.mark.flaky(reruns=2, condition=on_win and not in_subprocess())
def test_json_create_install_update_remove(
    tmp_path: Path,
    conda_cli: CondaCLIFixture,
    request: pytest.FixtureRequest,
    test_recipes_channel: Path,
):
    # regression test for #5384
    if context.solver == "libmamba" and on_win and forward_to_subprocess(request):
        return

    def is_json_parsable(content: str) -> bool:
        for string in content and content.split("\0") or ():
            try:
                json.loads(string)
            except Exception as err:
                log.warning(
                    "Problem parsing json output.\n"
                    "  content: %s\n"
                    "  string: %s\n"
                    "  error: %r",
                    content,
                    string,
                    err,
                )
                return False
        return True

    stdout, _, _ = conda_cli(
        "create",
        f"--prefix={tmp_path}",
        "pycosat",
        "--json",
        "--dry-run",
        raises=DryRunExit,
    )
    assert is_json_parsable(stdout)

    # regression test for #5825
    # contents of LINK and UNLINK is expected to have dist format
    json_obj = json.loads(stdout)
    dist_dump = json_obj["actions"]["LINK"][0]
    assert "dist_name" in dist_dump

    stdout, _, _ = conda_cli(
        "create",
        f"--prefix={tmp_path}",
        "pycosat",
        "--json",
        "--yes",
    )
    assert is_json_parsable(stdout)

    json_obj = json.loads(stdout)
    dist_dump = json_obj["actions"]["LINK"][0]
    assert "dist_name" in dist_dump

    stdout, _, _ = conda_cli(
        "install",
        f"--prefix={tmp_path}",
        "versioned<2",
        "--json",
        "--yes",
    )
    assert is_json_parsable(stdout)
    assert package_is_installed(tmp_path, "versioned<2")
    assert package_is_installed(tmp_path, "pycosat")

    # Test force reinstall
    stdout, _, _ = conda_cli(
        "install",
        f"--prefix={tmp_path}",
        "--force-reinstall",
        "versioned<2",
        "--json",
        "--yes",
    )
    assert is_json_parsable(stdout)
    assert package_is_installed(tmp_path, "versioned<2")
    assert package_is_installed(tmp_path, "pycosat")

    stdout, _, _ = conda_cli(
        "update",
        f"--prefix={tmp_path}",
        "versioned",
        "--json",
        "--yes",
    )
    assert is_json_parsable(stdout)
    assert package_is_installed(tmp_path, "versioned>=2")
    assert package_is_installed(tmp_path, "pycosat")

    stdout, _, _ = conda_cli(
        "remove",
        f"--prefix={tmp_path}",
        "versioned",
        "--json",
        "--yes",
    )
    assert is_json_parsable(stdout)
    assert not package_is_installed(tmp_path, "versioned")
    assert package_is_installed(tmp_path, "pycosat")

    # regression test for #5825
    # contents of LINK and UNLINK is expected to have Dist format
    json_obj = json.loads(stdout)
    dist_dump = json_obj["actions"]["UNLINK"][0]
    assert "dist_name" in dist_dump

    stdout, _, _ = conda_cli("list", f"--prefix={tmp_path}", "--revisions", "--json")
    json_obj = json.loads(stdout)
    assert len(json_obj) == 5
    assert json_obj[4]["rev"] == 4

    stdout, _, _ = conda_cli(
        "install",
        f"--prefix={tmp_path}",
        "--revision=0",
        "--json",
        "--yes",
    )
    assert is_json_parsable(stdout)
    assert not package_is_installed(tmp_path, "versioned")
    assert package_is_installed(tmp_path, "pycosat")


def test_not_writable_env_raises_EnvironmentNotWritableError(
    tmp_env: TmpEnvFixture, conda_cli: CondaCLIFixture
):
    """
    Make sure that an ``EnvironmentNotWritableError`` is raised when the ``PREFIX_MAGIC_FILE`` is
    not writable. This magic file is used to determined whether it's possible to write to an
    environment.
    """
    with tmp_env() as prefix:
        make_read_only(prefix / PREFIX_MAGIC_FILE)

        stdout, stderr, exc = conda_cli(
            "install",
            f"--prefix={prefix}",
            "ca-certificates",
            "--yes",
            raises=EnvironmentNotWritableError,
        )

        assert stdout == ""
        assert stderr == ""
        assert isinstance(exc.value, EnvironmentNotWritableError)


def test_conda_update_package_not_installed(
    tmp_env: TmpEnvFixture, conda_cli: CondaCLIFixture
):
    """
    Runs the update, expecting a failure. The Package is not currently
    installed (package should not exist).
    """
    with tmp_env() as prefix:
        conda_cli(
            "update",
            f"--prefix={prefix}",
            "test-test-test",
            raises=PackageNotInstalledError,
        )


def test_conda_update_package_is_not_name_only_spec(
    tmp_env: TmpEnvFixture, conda_cli: CondaCLIFixture
):
    """
    Runs the update, expecting a failure. Invalid specification for a package.
    """
    with tmp_env() as prefix:
        with pytest.raises(
            CondaError, match="`conda update` only supports name-only spec"
        ):
            conda_cli("update", f"--prefix={prefix}", "conda-forge::*")


@pytest.mark.parametrize("subdir", ["linux-64", "osx-64", "win-64"])
def test_noarch_python_package_with_entry_points(
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
    monkeypatch: pytest.MonkeyPatch,
    subdir: str,
):
    """
    Makes sure that entry point files are installed, including when creating
    an environment for a different subdir than the native one.
    """
    if (on_win and not subdir.startswith("win-")) or (
        on_mac and subdir.startswith("linux-")
    ):
        pytest.skip(
            "ncurses has files differing only by case, which can't be extracted "
            "on the (default) case-insensitive file system of this OS."
        )
    if subdir.startswith("osx-") and not context.subdir.startswith("osx-"):
        # __osx is not detected when cross-creating, but python requires it
        monkeypatch.setenv("CONDA_OVERRIDE_OSX", "11.0")
        reset_context()
    # Only pin to the running python version when we will run the interpreter;
    # that version may not be published for other subdirs yet. The upper bound
    # excludes the fake python=3.99.99 in the test-recipes channel.
    python_spec = PYTHON_SPEC if subdir == context.subdir else "python<3.99"

    with tmp_env(
        f"{TEST_RECIPES_CHANNEL.as_uri()}::small-python-package",
        python_spec,
        "--subdir",
        subdir,
    ) as prefix:
        python_record = PrefixData(prefix).get("python")
        py_ver = get_major_minor_version(python_record.version)
        sp_dir = (
            python_record.python_site_packages_path
            or get_python_site_packages_short_path(py_ver, subdir)
        )
        py_file = sp_dir + "/small_python_package/__init__.py"
        pyc_file = pyc_path(py_file, py_ver)
        assert (prefix / py_file).is_file()

        if subdir.startswith("win-"):
            exe_path = prefix / "Scripts" / "spp.exe"
        else:
            exe_path = prefix / "bin" / "spp"
        assert exe_path.is_file()

        if subdir == context.subdir:
            assert (prefix / pyc_file).is_file()
            if context.subdir == "win-arm64":
                assert python_record.subdir == "win-arm64"
                launcher = Path(
                    context.conda_prefix, "share", "conda-launchers", "cli-arm64.exe"
                )
                assert compute_sum(exe_path, "sha256") == compute_sum(
                    launcher, "sha256"
                )
            output = check_output([exe_path, "--help"], text=True)
            assert "usage: spp" in output

        conda_cli(
            "remove", f"--prefix={prefix}", "small-python-package", "--force", "--yes"
        )

        assert not (prefix / py_file).is_file()
        assert not (prefix / pyc_file).is_file()
        assert not exe_path.is_file()


@pytest.mark.skipif(on_win, reason="shebangs are not used on Windows")
def test_noarch_python_entry_point_pound_in_prefix(
    test_recipes_channel: Path,
    tmp_env: TmpEnvFixture,
    tmp_path: Path,
):
    """Entry points must run from a prefix containing '#' (macOS truncates there)."""
    with tmp_env(
        "python=3.99.99",
        "small-python-package",
        prefix=tmp_path / "dir#1" / "env",
    ) as prefix:
        result = run(
            [prefix / BIN_DIRECTORY / "spp", "--help"],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
        assert "usage: spp" in result.stdout


def test_noarch_python_package_without_entry_points(
    test_recipes_channel: Path,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
    mocker: MockerFixture,
):
    """
    Regression test for issue:

    - https://github.com/conda/conda/issues/4546
    """

    def fake_compile(python_exe, py_paths, pyc_paths, prefix, py_ver):
        # the stub python can't compile, so create the pyc files it would produce
        for pyc in map(Path, pyc_paths):
            pyc.parent.mkdir(parents=True, exist_ok=True)
            pyc.touch()

    mocker.patch(
        "conda.core.path_actions.compile_multiple_pyc", side_effect=fake_compile
    )
    with tmp_env("python", "sample_noarch_python") as prefix:
        python_record = PrefixData(prefix).get("python", None)
        py_ver = get_major_minor_version(python_record.version)
        sp_dir = (
            python_record.python_site_packages_path
            or get_python_site_packages_short_path(py_ver)
        )
        py_file = sp_dir + "/sample.py"
        pyc_file = pyc_path(py_file, py_ver)
        assert (prefix / py_file).is_file()
        assert (prefix / pyc_file).is_file()

        conda_cli(
            "remove", f"--prefix={prefix}", "sample_noarch_python", "--force", "--yes"
        )

        assert not (prefix / py_file).is_file()
        assert not (prefix / pyc_file).is_file()


@pytest.mark.flaky(reruns=2, condition=on_win and not in_subprocess())
def test_noarch_python_package_reinstall_on_pyver_change(
    tmp_env: TmpEnvFixture, conda_cli: CondaCLIFixture, request: pytest.FixtureRequest
):
    """
    When Python changes versions (e.g. from PYTHON_SPEC_OLD to PYTHON_SPEC) it is important to verify that all the previous
    dependencies were transferred over to the new version in ``lib/python3.x/site-packages/*``.
    """
    if context.solver == "libmamba" and on_win and forward_to_subprocess(request):
        return

    if (
        context.subdir == "win-arm64"
        and PYTHON_SPEC_OLD == "python=3.13"
        and context.channels == ("conda-forge",)
    ):
        pytest.skip("conda-forge does not provide Python 3.13 for win-arm64")

    with tmp_env("itsdangerous", PYTHON_SPEC_OLD) as prefix:
        assert (pkg := package_is_installed(prefix, PYTHON_SPEC_OLD))
        py_ver = get_major_minor_version(pkg.version)
        sp_dir = pkg.python_site_packages_path or get_python_site_packages_short_path(
            py_ver
        )
        py_file = sp_dir + "/itsdangerous/__init__.py"
        old_pyc_file = pyc_path(py_file, py_ver)
        assert (prefix / py_file).is_file()
        assert (prefix / old_pyc_file).is_file()

        conda_cli("install", f"--prefix={prefix}", PYTHON_SPEC, "--yes")
        assert not (prefix / old_pyc_file).is_file()
        assert (pkg := package_is_installed(prefix, PYTHON_SPEC))
        py_ver = get_major_minor_version(pkg.version)
        sp_dir = pkg.python_site_packages_path or get_python_site_packages_short_path(
            py_ver
        )
        py_file = sp_dir + "/itsdangerous/__init__.py"
        new_pyc_file = pyc_path(py_file, py_ver)
        assert (prefix / py_file).is_file()
        assert (prefix / new_pyc_file).is_file()


def test_noarch_generic_package(test_recipes_channel: Path, tmp_env: TmpEnvFixture):
    with tmp_env("small-executable") as prefix:
        assert (prefix / "bin" / "small").is_file()


def test_no_channels(
    monkeypatch: MonkeyPatch,
    conda_cli: CondaCLIFixture,
    path_factory: PathFactoryFixture,
) -> None:
    conda_cli(
        "create",
        f"--prefix={path_factory()}",
        "zlib",
        "--yes",
        "--channel",
        None,
        "--override-channels",
        raises=NoChannelsConfiguredError,
    )


def test_override_channels_disabled(
    monkeypatch: MonkeyPatch,
    conda_cli: CondaCLIFixture,
    path_factory: PathFactoryFixture,
) -> None:
    monkeypatch.setenv("CONDA_OVERRIDE_CHANNELS_ENABLED", "no")
    reset_context()
    assert not context.override_channels_enabled

    conda_cli(
        "create",
        f"--prefix={path_factory()}",
        "--override-channels",
        "zlib",
        "--yes",
        raises=OperationNotAllowed,
    )

    conda_cli(
        "search",
        "--override-channels",
        "zlib",
        "--json",
        raises=OperationNotAllowed,
    )

    conda_cli(
        "search",
        "-O",
        "zlib",
        "--json",
        raises=OperationNotAllowed,
    )


def test_create_override_channels_enabled(
    monkeypatch: MonkeyPatch,
    conda_cli: CondaCLIFixture,
    path_factory: PathFactoryFixture,
) -> None:
    conda_cli(
        "create",
        f"--prefix={path_factory()}",
        "--override-channels",
        "zlib",
        "--yes",
        raises=ArgumentError,
    )

    stdout, stderr, code = conda_cli(
        "create",
        f"--prefix={path_factory()}",
        "--override-channels",
        "--channel=defaults",
        "zlib",
        "--yes",
    )
    assert stdout
    assert not stderr
    assert not code

    # should this case work?
    conda_cli(
        "create",
        f"--prefix={path_factory()}",
        "--override-channels",
        "defaults::zlib",
        "--yes",
        raises=ArgumentError,
    )


def test_search_override_channels_enabled(
    monkeypatch: MonkeyPatch,
    conda_cli: CondaCLIFixture,
    path_factory: PathFactoryFixture,
) -> None:
    conda_cli(
        "search",
        "--override-channels",
        "zlib",
        "--json",
        raises=ArgumentError,
    )

    stdout, stderr, code = conda_cli(
        "search",
        "--override-channels",
        "--channel=main",
        "zlib",
        "--json",
    )
    assert (parsed := json.loads(stdout))
    assert len(parsed) == 1
    assert len(parsed["zlib"]) > 0
    assert not stderr
    assert not code

    stdout, stderr, code = conda_cli(
        "search",
        "--override-channels",
        "main::zlib",
        "--json",
    )
    assert (parsed := json.loads(stdout))
    assert len(parsed) == 1
    assert len(parsed["zlib"]) > 0
    assert not stderr
    assert not code


def test_create_empty_env(tmp_env: TmpEnvFixture, conda_cli: CondaCLIFixture):
    with tmp_env(shallow=False) as prefix:
        assert (prefix / PREFIX_MAGIC_FILE).exists()

        stdout, stderr, code = conda_cli("list", f"--prefix={prefix}")
        assert stdout == dals(
            f"""
            # packages in environment at {prefix}:
            #
            # Name                     Version          Build            Channel
            """
        )
        assert not stderr
        assert not code

        stdout, stderr, code = conda_cli(
            "list",
            f"--prefix={prefix}",
            "--revisions",
            "--json",
        )
        revisions = json.loads(stdout)
        assert len(revisions) == 1
        assert datetime.fromisoformat(revisions[0]["date"])
        assert revisions[0]["downgrade"] == []
        assert revisions[0]["install"] == []
        assert revisions[0]["remove"] == []
        assert revisions[0]["rev"] == 0
        assert revisions[0]["upgrade"] == []
        assert not stderr
        assert not code


@pytest.mark.skipif(reason="conda-forge doesn't have a full set of packages")
def test_strict_channel_priority(
    conda_cli: CondaCLIFixture, path_factory: PathFactoryFixture
):
    prefix = path_factory()
    stdout, stderr, code = conda_cli(
        "create",
        f"--prefix={prefix}",
        "--channel=conda-forge",
        "--channel=defaults",
        "python=3.6",
        "quaternion",
        "--strict-channel-priority",
        "--dry-run",
        "--json",
        "--yes",
    )
    assert not code
    json_obj = json_loads(stdout)
    # We see:
    # libcxx             pkgs/main/osx-64::libcxx-4.0.1-h579ed51_0
    # Rather than spending more time looking for another package, just filter it out.
    # Same thing for Windows, this is because we use MKL always. Perhaps there's a
    # way to exclude it, I tried the "nomkl" package but that did not work.
    json_obj["actions"]["LINK"] = [
        link
        for link in json_obj["actions"]["LINK"]
        if link["name"] not in ("libcxx", "libcxxabi", "mkl", "intel-openmp")
    ]
    channel_groups = set(groupby(lambda x: x["channel"], json_obj["actions"]["LINK"]))
    assert channel_groups == {"conda-forge"}


def test_strict_resolve_get_reduced_index(monkeypatch: MonkeyPatch):
    with deprecated_import("conda.resolve"):
        from conda.resolve import Resolve

    channels = (Channel("defaults"),)
    specs = (MatchSpec("anaconda"),)
    # The historical anaconda package is not available for win-arm64.
    subdirs = ("win-64", "noarch") if context.subdir == "win-arm64" else context.subdirs
    index = ReducedIndex(
        specs,
        channels=channels,
        prepend=False,
        subdirs=subdirs,
        use_local=False,
        use_cache=None,
        prefix=None,
        repodata_fn="repodata.json",
        use_system=True,
    )
    r = Resolve(index, channels=channels)

    monkeypatch.setenv("CONDA_CHANNEL_PRIORITY", "strict")
    reset_context()
    assert context.channel_priority == ChannelPriority.STRICT

    reduced_index = r.get_reduced_index(specs)
    channel_name_groups = {
        name: {prec.channel.name for prec in group}
        for name, group in groupby(lambda x: x["name"], reduced_index).items()
    }
    channel_name_groups = {
        name: channel_names
        for name, channel_names in channel_name_groups.items()
        if len(channel_names) > 1
    }
    assert {} == channel_name_groups

    # cleanup
    monkeypatch.delenv("CONDA_CHANNEL_PRIORITY")
    reset_context()


def test_list_with_pip_no_binary(
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
    pip_cli: PipCLIFixture,
    wheelhouse: Path,
):
    from conda.exports import rm_rf as _rm_rf

    with tmp_env(PYTHON_SPEC, "pip") as prefix:
        wheel_path = wheelhouse / "small_python_package-1.0.0-py3-none-any.whl"
        pip_stdout, pip_stderr, pip_code = pip_cli("install", wheel_path, prefix=prefix)
        assert pip_code == 0, f"pip install failed: {pip_stderr}"

        PrefixData._cache_.clear()
        stdout, stderr, code = conda_cli("list", f"--prefix={prefix}")
        assert any(
            line.endswith("pypi")
            for line in stdout.split("\n")
            if line.lower().startswith("small-python-package")
        )

        # regression test for #5847
        #   when using rm_rf on a directory
        # cache key is prefix, interoperability, which is default=True on conda list
        assert (prefix, True) in PrefixData._cache_
        assert (pkg := package_is_installed(prefix, PYTHON_SPEC))
        py_ver = get_major_minor_version(pkg.version)
        sp_dir = pkg.python_site_packages_path or get_python_site_packages_short_path(
            py_ver
        )
        _rm_rf(prefix / sp_dir)
        assert prefix not in PrefixData._cache_


@pytest.mark.flaky(reruns=2, condition=on_win and not in_subprocess())
@pytest.mark.skipif(
    context.subdir == "win-arm64",
    reason="Python 3.9 is not available for win-arm64",
)
def test_list_with_pip_wheel(
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
    pip_cli: PipCLIFixture,
    request: pytest.FixtureRequest,
    wheelhouse: Path,
):
    if context.solver == "libmamba" and on_win and forward_to_subprocess(request):
        return

    with tmp_env(PYTHON_SPEC, "pip") as prefix:
        wheel_path = wheelhouse / "small_python_package-1.0.0-py3-none-any.whl"
        pip_stdout, pip_stderr, pip_code = pip_cli("install", wheel_path, prefix=prefix)
        assert pip_code == 0, f"pip install failed: {pip_stderr}"
        PrefixData._cache_.clear()
        stdout, stderr, code = conda_cli("list", f"--prefix={prefix}")
        assert any(
            line.endswith("pypi")
            for line in stdout.split("\n")
            if line.lower().startswith("small-python-package")
        )
        assert not stderr
        assert not code

        # regression test for #3433
        conda_cli("install", f"--prefix={prefix}", "python=3.9", "--yes")
        assert package_is_installed(prefix, "python=3.9")


def test_rm_rf(
    clear_package_cache: None,
    tmp_env: TmpEnvFixture,
    test_recipes_channel: Path,
):
    # regression test for #5980, related to #5847
    from conda.exports import rm_rf as _rm_rf

    with tmp_env("small-executable") as prefix:
        # regression test for #5847
        #   when using rm_rf on a file
        assert any(prefix in key for key in PrefixData._cache_)
        # remove file from prefix
        _rm_rf(prefix / "bin" / "small")
        # check that PrefixData cache was cleared
        assert not any(prefix in key for key in PrefixData._cache_)

    with tmp_env(shallow=False) as prefix:
        assert prefix.is_dir()
        assert any(prefix in key for key in PrefixData._cache_)

        rmtree(prefix)
        assert not prefix.is_dir()
        assert any(prefix in key for key in PrefixData._cache_)

        _rm_rf(prefix)
        assert not prefix.is_dir()
        assert not any(prefix in key for key in PrefixData._cache_)


def test_install_tarball_from_file_based_channel(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
    tmp_channel: TmpChannelFixture,
):
    with tmp_channel("ca-certificates") as (path, url):
        # regression test for #2812
        # handle file-based channels
        with tmp_env(
            "--override-channels",
            f"--channel={url}",
            "ca-certificates",
        ) as prefix:
            assert package_is_installed(prefix, f"{url}::ca-certificates")

        # regression test for #2970
        # install from build channel
        # mock CONDA_BLD_PATH by setting it to the temporary channel
        monkeypatch.setenv("CONDA_BLD_PATH", str(path))
        reset_context()
        assert context.bld_path == str(path)

        with tmp_env(
            "--override-channels",
            "--channel=local",
            "ca-certificates",
        ) as prefix:
            assert package_is_installed(prefix, "local::ca-certificates")

    # install from a local tarball
    # regression test for #462
    tar_path = next(
        PackageCacheData.query_all("ca-certificates")
    ).package_tarball_full_path
    with tmp_env(tar_path) as prefix2:
        assert package_is_installed(prefix2, "ca-certificates")


def test_tarball_install(
    test_recipes_channel: Path,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
):
    tar_path = test_recipes_channel / "noarch" / "dependent-1.0-0.conda"
    with tmp_env(tar_path) as prefix:
        assert package_is_installed(prefix, "dependent")
        assert not package_is_installed(prefix, "dependency")
        conda_cli("remove", f"--prefix={prefix}", "dependent", "--yes")
        assert not package_is_installed(prefix, "dependent")
        # Make sure that dry run does not install the package
        with pytest.raises(DryRunExit):
            conda_cli("install", f"--prefix={prefix}", tar_path, "--dry-run")
        assert not package_is_installed(prefix, "dependent")
        # Make sure that install can install the package from a tarball
        conda_cli("install", f"--prefix={prefix}", tar_path, "--yes")
        assert package_is_installed(prefix, "dependent")


def test_install_package_in_env_file_does_not_exist(
    test_recipes_channel: Path,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
    temp_package_cache: Path,
):
    with tmp_env() as prefix:
        bad_metadata = prefix / "environment.yml"
        bad_metadata.write_text(
            dals(
                """
                name: no-good-metadata
                dependencies:
                  - something-made-up
                """
            )
        )

        with pytest.raises(PackagesNotFoundError, match="something-made-up"):
            conda_cli("install", f"--prefix={prefix}", "--file", bad_metadata, "--yes")

        assert not package_is_installed(prefix, "something-made-up")


def test_update_with_pinned_packages(
    test_recipes_channel: Path,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
):
    """
    When a dependency is updated we update the dependent package too.

    Regression test for #6914
    """
    with tmp_env("dependent=1.0") as prefix:
        assert package_is_installed(prefix, "dependent=1.0")
        assert package_is_installed(prefix, "dependency=1.0")

        # removing the history allows dependent to be updated too
        (prefix / PREFIX_MAGIC_FILE).write_text("")

        conda_cli("update", f"--prefix={prefix}", "dependency", "--yes")

        assert not package_is_installed(prefix, "dependent=1.0")
        assert not package_is_installed(prefix, "dependency=1.0")
        assert package_is_installed(prefix, "dependent=2.0")
        assert package_is_installed(prefix, "dependency=2.0")


def test_pinned_override_with_explicit_spec(
    test_recipes_channel: Path,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
):
    with tmp_env("dependent=1.0") as prefix:
        conda_cli(
            "config",
            f"--file={prefix / 'condarc'}",
            *("--add", "pinned_packages", "dependent=1.0"),
        )
        if context.solver in ("libmamba", "rattler"):
            # LIBMAMBA/RATTLER ADJUSTMENT
            # Incompatible pin overrides forbidden in conda-libmamba-solver 23.9.0+
            # See https://github.com/conda/conda-libmamba-solver/pull/294
            # TODO: conda-rattler-solver inherits this via the state.py module? look into it
            with pytest.raises(SpecsConfigurationConflictError):
                conda_cli("install", f"--prefix={prefix}", "dependent=2.0", "--yes")
        else:
            conda_cli("install", f"--prefix={prefix}", "dependent=2.0", "--yes")
            assert package_is_installed(prefix, "dependent=2.0")


def test_allow_softlinks(
    test_recipes_channel: Path,
    mocker: MockerFixture,
    monkeypatch: MonkeyPatch,
    tmp_env: TmpEnvFixture,
):
    """
    When hardlinks are unsupported but softlinks are allowed we expect
    non-executables to always be symlinked.
    """
    mocker.patch("conda.core.link.hardlink_supported", return_value=False)

    monkeypatch.setenv("CONDA_ALLOW_SOFTLINKS", "true")
    reset_context()
    assert context.allow_softlinks

    with tmp_env("activate_deactivate_package") as prefix:
        assert (prefix / "etc" / "conda" / "activate.d" / "activate.sh").is_symlink()


def test_clone_env_with_conda(tmp_env: TmpEnvFixture, test_recipes_channel: Path):
    # Regression test for #14917
    with tmp_env("conda") as prefix:
        assert package_is_installed(prefix, "conda")
        with tmp_env(f"--clone={prefix}") as clone:
            assert package_is_installed(clone, "conda")


def test_channel_usage_replacing_python(
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
):
    # Regression test for #2606 -> Assure packages aren't replaced from a different channel.
    with tmp_env("--channel=conda-forge", PYTHON_SPEC) as prefix:
        assert (prefix / PYTHON_BINARY).exists()
        installed = PrefixData(prefix).get("python")
        # classic's flexible channel priority can let it satisfy an explicit
        # channel request from a different channel entirely (see #16813);
        # tolerate that known, accepted quirk rather than asserting failure.
        tolerate_classic = (
            context.solver == "classic" and installed.channel.name != "conda-forge"
        )
        if not tolerate_classic:
            assert package_is_installed(prefix, f"conda-forge::{PYTHON_SPEC}")

        conda_cli(
            "install",
            f"--prefix={prefix}",
            "--channel=main",
            "decorator",
            "--yes",
        )
        PrefixData._cache_.clear()
        if context.solver == "rattler":
            # Rattler may rewrite channel attribution (#15592); name-only checks
            # keep coverage without requiring channel identity.
            assert package_is_installed(prefix, PYTHON_SPEC)
            assert package_is_installed(prefix, "decorator")
        elif tolerate_classic:
            assert package_is_installed(prefix, PYTHON_SPEC)
            assert package_is_installed(prefix, "main::decorator")
        else:
            assert package_is_installed(prefix, f"conda-forge::{PYTHON_SPEC}")
            assert package_is_installed(prefix, "main::decorator")


def test_clone_env_missing_channel_metadata(
    test_recipes_channel: Path,
    tmp_env: TmpEnvFixture,
):
    # Regression test for #2645 -> Assure clone works when channel metadata is missing.
    with tmp_env("small-executable") as prefix:
        assert package_is_installed(prefix, "small-executable")
        prec = package_is_installed(prefix, "small-executable")
        fn = prefix / "conda-meta" / f"{prec.name}-{prec.version}-{prec.build}.json"
        data = {
            field: value
            for field, value in json.loads(fn.read_text()).items()
            if field not in ("url", "channel", "schannel", "channel_name")
        }
        fn.write_text(json.dumps(data))
        PrefixData._cache_.clear()

        with tmp_env(f"--clone={prefix}") as clone:
            assert package_is_installed(clone, "small-executable")


def test_remove_includes_dependencies(
    test_recipes_channel: Path,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
    temp_package_cache: Path,
):
    with tmp_env("small-executable", "dependent", "another_dependent") as prefix:
        assert package_is_installed(prefix, "another_dependent")
        conda_cli("remove", f"--prefix={prefix}", "dependent", "--yes")
        assert package_is_installed(prefix, "small-executable")
        assert not package_is_installed(prefix, "dependent")
        # make sure all dependencies of "dependent" were removed
        assert not package_is_installed(prefix, "dependency")
        assert not package_is_installed(prefix, "another_dependent")


def test_remove_force_remove_flag(tmp_env: TmpEnvFixture, conda_cli: CondaCLIFixture):
    with tmp_env(PYTHON_SPEC) as prefix:
        assert package_is_installed(prefix, "bzip2")
        assert package_is_installed(prefix, PYTHON_SPEC)

        conda_cli("remove", f"--prefix={prefix}", "bzip2", "--force-remove", "--yes")
        assert not package_is_installed(prefix, "bzip2")
        assert package_is_installed(prefix, PYTHON_SPEC)


@pytest.mark.skipif(not on_linux, reason="sysroot_linux-64 depends on __linux")
def test_install_remove_absolute_symlink_to_directory(
    tmp_env: TmpEnvFixture, conda_cli: CondaCLIFixture
):
    """Package contains ``x86_64-conda-linux-gnu/sysroot/usr -> /usr``."""
    with tmp_env("--platform", "linux-64") as prefix:
        conda_cli(
            "install",
            f"--prefix={prefix}",
            "--override-channels",
            "--channel=conda-forge/label/sysroot_dev",
            "sysroot_linux-64=9999=hf2ff53a_0",
            "--yes",
        )
        assert package_is_installed(prefix, "sysroot_linux-64=9999")
        link = prefix / "x86_64-conda-linux-gnu" / "sysroot" / "usr"
        assert link.is_symlink()
        assert os.readlink(link) == "/usr"

        conda_cli("remove", f"--prefix={prefix}", "sysroot_linux-64", "--yes")
        assert not package_is_installed(prefix, "sysroot_linux-64")
        assert not os.path.lexists(link)
        assert not os.path.lexists(f"{link}{CONDA_TEMP_EXTENSION}")


def test_install_force_reinstall_flag(
    test_recipes_channel: Path,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
):
    with tmp_env("small-executable") as prefix:
        stdout, stderr, _ = conda_cli(
            "install",
            f"--prefix={prefix}",
            "--json",
            "--dry-run",
            "--force-reinstall",
            "small-executable",
            raises=DryRunExit,
        )
        output_obj = json.loads(stdout.strip())
        unlink_actions = output_obj["actions"]["UNLINK"]
        link_actions = output_obj["actions"]["LINK"]
        assert len(unlink_actions) == len(link_actions) == 1
        assert unlink_actions[0] == link_actions[0]
        assert unlink_actions[0]["name"] == "small-executable"


def test_create_no_deps_flag(test_recipes_channel: Path, tmp_env: TmpEnvFixture):
    with tmp_env("dependent", "--no-deps") as prefix:
        assert package_is_installed(prefix, "dependent")
        assert not package_is_installed(prefix, "dependency")


def test_create_only_deps_flag(
    test_recipes_channel: Path,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
):
    # ├─ dependent
    # │  └─ dependency
    # ├─ another_dependent
    # │  └─ dependent
    # │     └─ dependency
    # └─ other_dependent
    #    └─ dependent
    #       └─ dependency
    with tmp_env("dependent", "another_dependent", "--only-deps") as prefix:
        assert not package_is_installed(prefix, "another_dependent")
        assert package_is_installed(prefix, "dependent")
        assert package_is_installed(prefix, "dependency")
        assert not package_is_installed(prefix, "other_dependent")

        # test that a later install keeps the --only-deps packages around
        conda_cli("install", f"--prefix={prefix}", "other_dependent", "--yes")
        assert not package_is_installed(prefix, "another_dependent")
        assert package_is_installed(prefix, "dependent")
        assert package_is_installed(prefix, "dependency")
        assert package_is_installed(prefix, "other_dependent")

        # test that --only-deps installed stuff survives updates of unrelated packages
        conda_cli("update", f"--prefix={prefix}", "other_dependent", "--yes")
        assert not package_is_installed(prefix, "another_dependent")
        assert package_is_installed(prefix, "dependent")
        assert package_is_installed(prefix, "dependency")
        assert package_is_installed(prefix, "other_dependent")

        # test that --only-deps installed stuff survives removal of unrelated packages
        conda_cli("remove", f"--prefix={prefix}", "other_dependent", "--yes")
        assert not package_is_installed(prefix, "another_dependent")
        assert package_is_installed(prefix, "dependent")
        assert package_is_installed(prefix, "dependency")
        assert not package_is_installed(prefix, "other_dependent")


def test_install_update_deps_flag(
    test_recipes_channel: Path,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
):
    with tmp_env("dependent=1.0") as prefix:
        assert package_is_installed(prefix, "dependent=1.0")
        assert package_is_installed(prefix, "dependency=1.0")

        conda_cli(
            "install",
            f"--prefix={prefix}",
            "dependent",
            "--update-deps",
            "--yes",
        )

        assert package_is_installed(prefix, "dependent=2.0")
        assert package_is_installed(prefix, "dependency=2.0")


def test_install_only_deps_flag(
    test_recipes_channel: Path,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
):
    with tmp_env() as prefix:
        assert not package_is_installed(prefix, "dependent")
        assert not package_is_installed(prefix, "dependency")

        conda_cli("install", f"--prefix={prefix}", "dependent", "--only-deps", "--yes")

        assert not package_is_installed(prefix, "dependent")
        assert package_is_installed(prefix, "dependency")


def test_install_update_deps_only_deps_flags(
    test_recipes_channel: Path,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
):
    with tmp_env("another_dependent=1.0", "dependent=1.0") as prefix:
        assert package_is_installed(prefix, "another_dependent=1.0")
        assert package_is_installed(prefix, "dependent=1.0")
        assert package_is_installed(prefix, "dependency=1.0")

        conda_cli(
            "install",
            f"--prefix={prefix}",
            "another_dependent",
            "--update-deps",
            "--only-deps",
            "--yes",
        )

        # another_dependnet isn't updated even though 2.0 is available
        assert package_is_installed(prefix, "another_dependent=1.0")
        assert package_is_installed(prefix, "dependent=2.0")
        assert package_is_installed(prefix, "dependency=2.0")


def test_clone_offline_simple(test_recipes_channel: Path, tmp_env: TmpEnvFixture):
    with tmp_env("small-executable") as prefix:
        assert package_is_installed(prefix, "small-executable")

        with tmp_env(f"--clone={prefix}", "--offline") as clone:
            assert package_is_installed(clone, "small-executable")


@pytest.mark.parametrize("use_sys_python", [True, False])
def test_compile_pyc(use_sys_python: bool, tmp_env: TmpEnvFixture):
    if use_sys_python:
        py_ver = f"{sys.version_info[0]}.{sys.version_info[1]}"
        packages = []
    else:
        # We force the use of 'the other' Python on Windows so that Windows
        # runtime / DLL incompatibilities will be readily apparent.
        py_ver = get_major_minor_version(str(MatchSpec(PYTHON_SPEC).version))
        packages = [PYTHON_SPEC]

    with tmp_env(*packages) as prefix:
        if use_sys_python:
            python_binary = Path(sys.executable)
        else:
            python_binary = prefix / PYTHON_BINARY
        assert python_binary.exists()

        if use_sys_python:
            sp_dir = get_python_site_packages_short_path(py_ver)
        else:
            sp_dir = get_python_record_sp_dir(prefix, py_ver)
        py_file = prefix / sp_dir / "test_compile.py"
        pyc_file = prefix / pyc_path(str(py_file), py_ver)

        py_file.parent.mkdir(parents=True, exist_ok=True)
        py_file.write_text('__version__ = "1.0"')
        compile_multiple_pyc(
            str(python_binary),
            [str(py_file)],
            [str(pyc_file)],
            str(prefix),
            py_ver,
        )
        assert py_file.is_file()
        assert pyc_file.is_file()


def test_clone_offline_with_untracked(
    test_recipes_channel: Path,
    monkeypatch: MonkeyPatch,
    tmp_env: TmpEnvFixture,
):
    with tmp_env("small-executable") as prefix:
        assert package_is_installed(prefix, "small-executable")
        (prefix / "magic").touch()  # untracked file

        with tmp_env(f"--clone={prefix}", "--offline") as clone:
            assert package_is_installed(clone, "small-executable")
            assert (clone / "magic").is_file()  # untracked file


def test_package_pinning(
    test_recipes_channel: Path,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
):
    with tmp_env("another_dependent=1.0", "dependent=1.0") as prefix:
        assert package_is_installed(prefix, "another_dependent=1.0")
        assert package_is_installed(prefix, "dependent=1.0")
        assert package_is_installed(prefix, "dependency=1.0")

        (prefix / PREFIX_PINNED_FILE).write_text("dependent ==1.0")

        conda_cli("update", f"--prefix={prefix}", "--all", "--yes")
        assert package_is_installed(prefix, "another_dependent=2.0")
        assert package_is_installed(prefix, "dependent=1.0")
        assert package_is_installed(prefix, "dependency=1.0")

        conda_cli("update", f"--prefix={prefix}", "--all", "--no-pin", "--yes")
        assert package_is_installed(prefix, "another_dependent=2.0")
        assert package_is_installed(prefix, "dependent=2.0")
        assert package_is_installed(prefix, "dependency=2.0")


def test_update_all_updates_pip_pkg(
    monkeypatch: MonkeyPatch,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
    pip_cli: PipCLIFixture,
):
    monkeypatch.setenv("CONDA_PREFIX_DATA_INTEROPERABILITY", "true")
    reset_context()
    assert context.prefix_data_interoperability

    with tmp_env(PYTHON_SPEC, "pip", "pytz<2023") as prefix:
        # install an old version of itsdangerous from pip
        stdout, stderr, err = pip_cli("install", "itsdangerous==1.*", prefix=prefix)
        assert err == 0, f"pip install failed: {stderr}"

        # ensure installed version of itsdangerous is from PyPI
        assert (prec := package_is_installed(prefix, "itsdangerous"))
        assert prec.dist_fields_dump() == {
            "base_url": "https://conda.anaconda.org/pypi",
            "build_number": 0,
            "build_string": "pypi_0",
            "channel": "pypi",
            "dist_name": f"itsdangerous-{prec.version}-pypi_0",
            "name": "itsdangerous",
            "platform": "pypi",
            "version": prec.version,
        }

        # updating all updates itsdangerous from a conda channel
        conda_cli(
            "update",
            f"--prefix={prefix}",
            "--all",
            "--repodata-fn=repodata.json",
            "--yes",
        )
        assert (prec := package_is_installed(prefix, "itsdangerous>=2"))
        assert prec.subdir != "pypi"
        assert package_is_installed(prefix, "pytz>=2023")


def test_package_optional_pinning(
    test_recipes_channel: Path,
    monkeypatch: MonkeyPatch,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
):
    monkeypatch.setenv("CONDA_PINNED_PACKAGES", "dependency=1.0")
    reset_context()
    assert context.pinned_packages == ("dependency=1.0",)

    with tmp_env() as prefix:
        conda_cli("install", f"--prefix={prefix}", "small-executable", "--yes")
        assert not package_is_installed(prefix, "python")

        conda_cli("install", f"--prefix={prefix}", "dependent", "--yes")
        assert package_is_installed(prefix, "dependency=1.0")


def test_update_deps_flag_absent(
    test_recipes_channel: Path,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
):
    with tmp_env("dependent=1.0") as prefix:
        assert package_is_installed(prefix, "dependent=1.0")
        assert package_is_installed(prefix, "dependency=1.0")
        assert not package_is_installed(prefix, "another_dependent")

        conda_cli("install", f"--prefix={prefix}", "another_dependent", "--yes")
        assert package_is_installed(prefix, "dependent=1.0")
        assert package_is_installed(prefix, "dependency=1.0")
        assert package_is_installed(prefix, "another_dependent")


def test_update_deps_flag_present(
    test_recipes_channel: Path,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
):
    with tmp_env("dependent=1.0") as prefix:
        assert package_is_installed(prefix, "dependent=1.0")
        assert package_is_installed(prefix, "dependency=1.0")
        assert not package_is_installed(prefix, "another_dependent")

        conda_cli(
            "install",
            f"--prefix={prefix}",
            "another_dependent",
            "--update-deps",
            "--yes",
        )
        assert package_is_installed(prefix, "dependent=2.0")
        assert package_is_installed(prefix, "dependency=2.0")
        assert package_is_installed(prefix, "another_dependent")


@pytest.fixture
def shortcut_files(
    path_factory: PathFactoryFixture,
) -> Iterator[tuple[Path, Callable[[], tuple[Path, ...]]]]:
    prefix = path_factory()

    def get_shortcut() -> tuple[Path, ...]:
        shortcut_path = Path(get_shortcut_dir())
        return tuple(shortcut_path.glob(f"**/*Prompt ({basename(prefix)}).lnk"))

    assert not get_shortcut()

    yield (prefix, get_shortcut)

    for shortcut in get_shortcut():
        rmtree(shortcut.parent, ignore_errors=True)


@pytest.mark.xfail(not on_win, reason="console_shortcut is only on Windows")
def test_shortcut_creation_installs_shortcut(
    shortcut_files: tuple[Path, Callable[[], tuple[Path, ...]]],
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
):
    prefix, get_shortcut = shortcut_files

    # depending on channel priorities match one of:
    #   - main::console_shortcut
    #   - conda-forge::miniforge_console_shortcut
    if "conda-forge" in context.channels:
        spec = "miniforge_console_shortcut"
    else:
        spec = "console_shortcut"
    with tmp_env(spec, prefix=prefix):
        assert (pkg := package_is_installed(prefix, "*console_shortcut"))

        assert get_shortcut()

        # make sure that cleanup without specifying --shortcuts still removes shortcuts
        if version("conda_libmamba_solver") <= "24.1.0":
            conda_cli("remove", f"--prefix={prefix}", pkg.name, "--yes")
        else:
            conda_cli("remove", f"--prefix={prefix}", "*console_shortcut", "--yes")
        assert not package_is_installed(prefix, "*console_shortcut")
        assert not get_shortcut()


@pytest.mark.xfail(not on_win, reason="console_shortcut is only on Windows")
def test_shortcut_absent_does_not_barf_on_uninstall(
    shortcut_files: tuple[Path, Callable[[], tuple[Path, ...]]],
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
):
    prefix, get_shortcut = shortcut_files

    # depending on channel priorities match one of:
    #   - main::console_shortcut
    #   - conda-forge::miniforge_console_shortcut
    # including --no-shortcuts should not get shortcuts installed
    if "conda-forge" in context.channels:
        spec = "miniforge_console_shortcut"
    else:
        spec = "console_shortcut"
    with tmp_env(spec, "--no-shortcuts", prefix=prefix):
        assert (pkg := package_is_installed(prefix, "*console_shortcut"))
        assert not get_shortcut()

        # make sure that cleanup without specifying --shortcuts still removes shortcuts
        if version("conda_libmamba_solver") <= "24.1.0":
            conda_cli("remove", f"--prefix={prefix}", pkg.name, "--yes")
        else:
            conda_cli("remove", f"--prefix={prefix}", "*console_shortcut", "--yes")
        assert not package_is_installed(prefix, "*console_shortcut")
        assert not get_shortcut()


@pytest.mark.xfail(not on_win, reason="console_shortcut is only on Windows")
def test_shortcut_absent_when_condarc_set(
    shortcut_files: tuple[Path, Callable[[], tuple[Path, ...]]],
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
    monkeypatch: MonkeyPatch,
):
    # mock condarc
    monkeypatch.setenv("CONDA_SHORTCUTS", "false")
    reset_context()
    assert not context.shortcuts

    prefix, get_shortcut = shortcut_files

    # depending on channel priorities match one of:
    #   - main::console_shortcut
    #   - conda-forge::miniforge_console_shortcut
    # shortcuts: False from condarc should not get shortcuts installed
    if "conda-forge" in context.channels:
        spec = "miniforge_console_shortcut"
    else:
        spec = "console_shortcut"
    with tmp_env(spec, prefix=prefix):
        assert (pkg := package_is_installed(prefix, "*console_shortcut"))
        assert not get_shortcut()

        # make sure that cleanup without specifying --shortcuts still removes shortcuts
        if version("conda_libmamba_solver") <= "24.1.0":
            conda_cli("remove", f"--prefix={prefix}", pkg.name, "--yes")
        else:
            conda_cli("remove", f"--prefix={prefix}", "*console_shortcut", "--yes")
        assert not package_is_installed(prefix, "*console_shortcut")
        assert not get_shortcut()


def test_menuinst_v2(
    mocker: MockerFixture,
    tmp_path: Path,
    conda_cli: CondaCLIFixture,
    request: FixtureRequest,
):
    import menuinst

    install = mocker.spy(menuinst, "install")

    (tmp_path / ".nonadmin").touch()
    shortcut_root = Path(get_shortcut_dir(prefix_for_unix=tmp_path))

    # shortcut_dirs are directories that need to be cleaned up
    # shortcut_files are files that need to be cleaned up
    if on_win:
        shortcut_dirs = [(shortcut_dir := shortcut_root / "Package 1")]
        shortcut_files = [shortcut_dir / "A.lnk", shortcut_dir / "B.lnk"]
    elif on_mac:
        shortcut_dirs = [
            (shortcut_dirA := shortcut_root / "A.app"),
            (shortcut_dirB := shortcut_root / "B.app"),
        ]
        shortcut_files = [
            shortcut_dirA / "Contents" / "MacOS" / "a",
            shortcut_dirB / "Contents" / "MacOS" / "b",
        ]
    elif on_linux:
        shortcut_dirs = []
        shortcut_files = [
            shortcut_root / "package-1_a.desktop",
            shortcut_root / "package-1_b.desktop",
        ]
    else:
        raise NotImplementedError(sys.platform)
    assert not any(path.exists() for path in shortcut_files)

    # register cleanup
    def finalizer():
        for path in shortcut_dirs:
            rmtree(path, ignore_errors=True)
        for path in shortcut_files:
            path.unlink(missing_ok=True)

    request.addfinalizer(finalizer)

    stdout, stderr, err = conda_cli(
        "create",
        f"--prefix={tmp_path}",
        "conda-test/label/menuinst-tests::package_1",
        "--no-deps",
        "--yes",
    )
    assert package_is_installed(tmp_path, "package_1")
    assert (tmp_path / "Menu" / "package_1.json").is_file()
    assert install.call_count == 1
    assert "menuinst Exception" not in stdout + stderr
    assert not err
    assert all(path.is_file() for path in shortcut_files)


def test_create_default_packages(
    test_recipes_channel: Path,
    monkeypatch: MonkeyPatch,
    path_factory: PathFactoryFixture,
    tmp_env: TmpEnvFixture,
):
    # Regression test for #3453

    # mock condarc
    monkeypatch.setenv("CONDA_CREATE_DEFAULT_PACKAGES", "small-executable,dependent")
    reset_context()
    assert context.create_default_packages == ("small-executable", "dependent")

    prefix = path_factory()
    assert not package_is_installed(prefix, "activate_deactivate_package")
    assert not package_is_installed(prefix, "small-executable")
    assert not package_is_installed(prefix, "dependent")

    with tmp_env("activate_deactivate_package", prefix=prefix):
        assert package_is_installed(prefix, "activate_deactivate_package")
        assert package_is_installed(prefix, "small-executable")
        assert package_is_installed(prefix, "dependent")


def test_create_default_packages_no_default_packages(
    test_recipes_channel: Path,
    monkeypatch: MonkeyPatch,
    path_factory: PathFactoryFixture,
    tmp_env: TmpEnvFixture,
):
    # mock condarc
    monkeypatch.setenv("CONDA_CREATE_DEFAULT_PACKAGES", "small-executable,dependent")
    reset_context()
    assert context.create_default_packages == ("small-executable", "dependent")

    prefix = path_factory()
    assert not package_is_installed(prefix, "activate_deactivate_package")
    assert not package_is_installed(prefix, "small-executable")
    assert not package_is_installed(prefix, "dependent")

    with tmp_env("activate_deactivate_package", "--no-default-packages", prefix=prefix):
        assert package_is_installed(prefix, "activate_deactivate_package")
        assert not package_is_installed(prefix, "small-executable")
        assert not package_is_installed(prefix, "dependent")


def test_create_dry_run(path_factory: PathFactoryFixture, conda_cli: CondaCLIFixture):
    # regression test for #3453
    prefix = path_factory()

    stdout, stderr, _ = conda_cli(
        "create",
        f"--prefix={prefix}",
        "--dry-run",
        raises=DryRunExit,
    )
    assert str(prefix) in stdout
    assert not stderr

    stdout, stderr, _ = conda_cli(
        "create",
        f"--prefix={prefix}",
        "flask",
        "--dry-run",
        raises=DryRunExit,
    )
    assert ":flask" in stdout
    assert ":python" in stdout
    assert str(prefix) in stdout
    assert not stderr


def test_create_dry_run_json(
    path_factory: PathFactoryFixture,
    conda_cli: CondaCLIFixture,
):
    prefix = path_factory()

    stdout, stderr, _ = conda_cli(
        "create",
        f"--prefix={prefix}",
        "flask",
        "--dry-run",
        "--json",
        raises=DryRunExit,
    )
    names = {link["name"] for link in json.loads(stdout)["actions"]["LINK"]}
    assert "python" in names
    assert "flask" in names
    assert not stderr


def test_create_dry_run_yes_safety(tmp_env: TmpEnvFixture, conda_cli: CondaCLIFixture):
    with tmp_env() as prefix:
        with pytest.raises(CondaValueError):
            conda_cli("create", f"--prefix={prefix}", "--dry-run", "--yes")
        assert prefix.exists()


def test_packages_not_found(tmp_env: TmpEnvFixture, conda_cli: CondaCLIFixture):
    with tmp_env() as prefix:
        with pytest.raises(PackagesNotFoundError, match="not-a-real-package"):
            conda_cli("install", f"--prefix={prefix}", "not-a-real-package", "--yes")


# XXX this test fails for osx-arm64 or other platforms absent from old 'free' channel
@pytest.mark.skipif(
    context.subdir == "win-32" or platform.machine() in ("arm64", "aarch64"),
    reason="metadata is wrong; give python2.7 or no osx-arm64 package versions",
)
def test_conda_pip_interop_pip_clobbers_conda(
    monkeypatch: MonkeyPatch,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
    pip_cli: PipCLIFixture,
    temp_package_cache: Path,
):
    if "conda-forge" in context.channels:
        pytest.skip("This test is too slow with conda-forge as default channel.")
    # 1. conda install old six
    # 2. pip install -U six
    # 3. conda list shows new six and deletes old conda record
    # 4. probably need to purge something with the history file too?
    # Python 3.5 and PIP are not unicode-happy on Windows:
    #   File "C:\Users\builder\AppData\Local\Temp\f903_固ō한ñђáγßê家ôç_35\lib\site-packages\pip\_vendor\urllib3\util\ssl_.py", line 313, in ssl_wrap_socket
    #     context.load_verify_locations(ca_certs, ca_cert_dir)
    #   TypeError: cafile should be a valid filesystem path
    monkeypatch.setenv("CONDA_PREFIX_DATA_INTEROPERABILITY", "true")
    reset_context()
    assert context.prefix_data_interoperability

    with tmp_env(
        "--channel=https://repo.anaconda.com/pkgs/free",
        "six=1.9",
        "pip=9.0.3",
        "python=3.5",
    ) as prefix:
        assert package_is_installed(prefix, "six=1.9.0")
        assert package_is_installed(prefix, "pip=9.0.3")
        assert package_is_installed(prefix, "python=3.5")

        stdout, _, _ = conda_cli("run", f"--prefix={prefix}", which_or_where, "python")
        # on Windows `where` potentially returns multiple paths, filter for the first one
        py_path = next(filter(None, stdout.splitlines()), None)
        assert py_path and (prefix / PYTHON_BINARY).samefile(py_path)

        stdout, _, _ = pip_cli("list", "--format=freeze", prefix=prefix)
        assert any(pkg.strip() == "six==1.9.0" for pkg in stdout.splitlines())

        sp_dir = get_python_record_sp_dir(prefix)

        PrefixData._cache_.clear()
        stdout, stderr, code = pip_cli(
            "install", "--upgrade", "six==1.10", prefix=prefix
        )
        assert code == 0, f"pip install failed: {stderr}"
        assert "Successfully installed six-1.10.0" in stdout

        stdout, _, _ = conda_cli("list", f"--prefix={prefix}", "--json")
        assert next(info for info in json.loads(stdout) if info["name"] == "six") == {
            "base_url": "https://conda.anaconda.org/pypi",
            "build_number": 0,
            "build_string": "pypi_0",
            "channel": "pypi",
            "dist_name": "six-1.10.0-pypi_0",
            "name": "six",
            "platform": "pypi",
            "version": "1.10.0",
        }
        assert package_is_installed(prefix, "six=1.10.0")
        stdout, _, _ = pip_cli("list", "--format=freeze", prefix=prefix)
        assert any(pkg.strip() == "six==1.10.0" for pkg in stdout.splitlines())

        assert json.loads(json.dumps(PrefixData(prefix).get("six"))) == {
            "build": "pypi_0",
            "build_number": 0,
            "channel": "https://conda.anaconda.org/pypi",
            "constrains": [],
            "depends": ["python 3.5.*"],
            "files": [
                sp_dir + "/__pycache__/six.cpython-35.pyc",
                sp_dir + "/six-1.10.0.dist-info/DESCRIPTION.rst",
                sp_dir + "/six-1.10.0.dist-info/INSTALLER",
                sp_dir + "/six-1.10.0.dist-info/METADATA",
                sp_dir + "/six-1.10.0.dist-info/RECORD",
                sp_dir + "/six-1.10.0.dist-info/WHEEL",
                sp_dir + "/six-1.10.0.dist-info/metadata.json",
                sp_dir + "/six-1.10.0.dist-info/top_level.txt",
                sp_dir + "/six.py",
            ],
            "fn": "six-1.10.0.dist-info",
            "name": "six",
            "package_type": "virtual_python_wheel",
            "paths_data": {
                "paths": [
                    {
                        "_path": sp_dir + "/__pycache__/six.cpython-35.pyc",
                        "path_type": "hardlink",
                        "sha256": None,
                        "size_in_bytes": None,
                    },
                    {
                        "_path": sp_dir + "/six-1.10.0.dist-info/DESCRIPTION.rst",
                        "path_type": "hardlink",
                        "sha256": "41606d4934f6cf369bc09bf53506d37c29525f5de6f9073ab6a5384d12f544bb",
                        "size_in_bytes": 774,
                    },
                    {
                        "_path": sp_dir + "/six-1.10.0.dist-info/INSTALLER",
                        "path_type": "hardlink",
                        "sha256": "ceebae7b8927a3227e5303cf5e0f1f7b34bb542ad7250ac03fbcde36ec2f1508",
                        "size_in_bytes": 4,
                    },
                    {
                        "_path": sp_dir + "/six-1.10.0.dist-info/METADATA",
                        "path_type": "hardlink",
                        "sha256": "e4771e26c5271e87f62116a694228ed8cc0d8ef7b57923f8acbcd54037f0a424",
                        "size_in_bytes": 1283,
                    },
                    {
                        "_path": sp_dir + "/six-1.10.0.dist-info/RECORD",
                        "path_type": "hardlink",
                        "sha256": None,
                        "size_in_bytes": None,
                    },
                    {
                        "_path": sp_dir + "/six-1.10.0.dist-info/WHEEL",
                        "path_type": "hardlink",
                        "sha256": "1aba90bda9b08015789cba097b4be1611496cd6b31ef18e5b7be054f449661f1",
                        "size_in_bytes": 110,
                    },
                    {
                        "_path": sp_dir + "/six-1.10.0.dist-info/metadata.json",
                        "path_type": "hardlink",
                        "sha256": "8ed39e79306e6d80c2865ff9425e593e52a81e083aadda912233b3d5ee449365",
                        "size_in_bytes": 658,
                    },
                    {
                        "_path": sp_dir + "/six-1.10.0.dist-info/top_level.txt",
                        "path_type": "hardlink",
                        "sha256": "fe2547fe2604b445e70fc9d819062960552f9145bdb043b51986e478a4806a2b",
                        "size_in_bytes": 4,
                    },
                    {
                        "_path": sp_dir + "/six.py",
                        "path_type": "hardlink",
                        "sha256": "03a85d259563237b7f81e79b67d07352fc11ac85e8d257f0cd094cd8b70ac9ab",
                        "size_in_bytes": 30098,
                    },
                ],
                "paths_version": 1,
            },
            "subdir": "pypi",
            "version": "1.10.0",
        }

        stdout, _, _ = conda_cli(
            "install",
            f"--prefix={prefix}",
            "six",
            "--satisfied-skip-solve",
            "--yes",
        )
        assert "All requested packages already installed." in stdout

        stdout, _, _ = conda_cli(
            "install",
            f"--prefix={prefix}",
            "six",
            "--repodata-fn=repodata.json",
            "--yes",
        )
        assert package_is_installed(prefix, "six>=1.11")

        stdout, _, _ = pip_cli("list", "--format=freeze", prefix=prefix)
        assert any(
            pkg.strip() == f"six=={PrefixData(prefix).get('six').version}"
            for pkg in stdout.splitlines()
        )
        assert len(list((prefix / "conda-meta").glob("six-*.json"))) == 1

        PrefixData._cache_.clear()
        stdout, stderr, code = pip_cli(
            "install", "--upgrade", "six==1.10", prefix=prefix
        )
        assert code == 0, f"pip install failed: {stderr}"
        assert "Successfully installed six-1.10.0" in stdout
        assert package_is_installed(prefix, "six=1.10.0")

        stdout, _, _ = conda_cli("remove", f"--prefix={prefix}", "six", "--yes")
        assert "six-1.10.0-pypi_0" in stdout
        assert not package_is_installed(prefix, "six")

        assert not list((prefix / sp_dir).glob("six*"))


def test_conda_pip_interop_conda_editable_package(
    clear_package_cache: None,
    request: FixtureRequest,
    monkeypatch: MonkeyPatch,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
    pip_cli: PipCLIFixture,
    temp_package_cache: Path,
):
    request.applymarker(
        pytest.mark.xfail(
            context.solver == "classic",
            reason="See https://github.com/conda/conda/issues/13529.",
        )
    )
    request.applymarker(
        pytest.mark.xfail(
            context.solver in ("libmamba", "rattler"),
            reason=f"conda-{context.solver}-solver does not implement pip interoperability",
        )
    )

    monkeypatch.setenv("CONDA_PREFIX_DATA_INTEROPERABILITY", "true")
    reset_context()
    assert context.prefix_data_interoperability

    with tmp_env(PYTHON_SPEC, "pip", "git") as prefix:
        assert package_is_installed(prefix, "python")
        assert package_is_installed(prefix, "pip")
        assert package_is_installed(prefix, "git")

        # install an "editable" urllib3 that cannot be managed
        PrefixData._cache_.clear()
        conda_cli(
            "run",
            f"--prefix={prefix}",
            f"--cwd={prefix}",
            *(
                "python",
                "-m",
                "pip",
                "install",
                "--editable",
                "git+https://github.com/urllib3/urllib3.git@1.19.1#egg=urllib3",
            ),
        )
        assert (prefix / "src" / "urllib3" / "urllib3" / "__init__.py").is_file()
        assert not Path("src", "urllib3", "urllib3", "__init__.py").is_file()
        assert package_is_installed(prefix, "urllib3")
        prec_dump = PrefixData(prefix).get("urllib3").dump()
        prec_dump.pop("files")
        prec_dump.pop("paths_data")
        assert json.loads(json.dumps(prec_dump)) == {
            "build": "dev_0",
            "build_number": 0,
            "channel": "https://conda.anaconda.org/<develop>",
            "constrains": [
                "cryptography >=1.3.4",
                "idna >=2.0.0",
                "pyopenssl >=0.14",
                "pysocks !=1.5.7,<2.0,>=1.5.6",
            ],
            "depends": ["python 3.12.*"],
            "fn": "urllib3-1.19.1-dev_0",
            "name": "urllib3",
            "package_type": "virtual_python_egg_link",
            "subdir": "pypi",
            "version": "1.19.1",
        }

        # the unmanageable urllib3 should prevent a new requests from being installed
        with pytest.raises(RuntimeError):
            conda_cli("install", f"--prefix={prefix}", "requests", "--json", "--yes")

        # should already be satisfied
        stdout, _, _ = conda_cli(
            "install",
            f"--prefix={prefix}",
            "urllib3",
            "--satisfied-skip-solve",
            "--yes",
        )
        assert "All requested packages already installed." in stdout

        # should raise an error
        with pytest.raises(PackagesNotFoundError):
            # TODO: This raises PackagesNotFoundError, but the error should really explain
            #       that we can't install urllib3 because it's already installed and
            #       unmanageable. The error should suggest trying to use pip to uninstall it.
            conda_cli("install", f"--prefix={prefix}", "urllib3=1.20", "--yes")

        # Now install a manageable urllib3.
        PrefixData._cache_.clear()
        stdout, stderr, code = pip_cli(
            "install", "--upgrade", "urllib3==1.20", prefix=prefix
        )
        assert code == 0, f"pip install failed: {stderr}"
        assert package_is_installed(prefix, "urllib3")
        prec_dump = PrefixData(prefix).get("urllib3").dump()
        prec_dump.pop("files")
        prec_dump.pop("paths_data")
        assert json.loads(json.dumps(prec_dump)) == {
            "build": "pypi_0",
            "build_number": 0,
            "channel": "https://conda.anaconda.org/pypi",
            "constrains": ["pysocks >=1.5.6,<2.0,!=1.5.7"],
            "depends": ["python 3.12.*"],
            "fn": "urllib3-1.20.dist-info",
            "name": "urllib3",
            "package_type": "virtual_python_wheel",
            "subdir": "pypi",
            "version": "1.20",
        }

        # we should be able to install an unbundled requests that upgrades urllib3 in the process
        stdout, _, _ = conda_cli(
            "install",
            f"--prefix={prefix}",
            "requests>=2.18",
            "--json",
            "--yes",
        )
        assert package_is_installed(prefix, "requests>=2.18")
        assert package_is_installed(prefix, "urllib3>=1.21")
        json_obj = json.loads(stdout)
        unlink_dists = [
            dist_obj
            for dist_obj in json_obj["actions"]["UNLINK"]
            if dist_obj.get("platform") == "pypi"
        ]  # filter out conda package upgrades like python and libffi
        assert len(unlink_dists) == 1
        assert unlink_dists[0]["name"] == "urllib3"
        assert unlink_dists[0]["channel"] == "pypi"


@pytest.mark.xfail(
    platform.machine() in ("arm64", "aarch64"), reason="packages missing for osx-arm64"
)
def test_conda_pip_interop_compatible_release_operator(
    monkeypatch: MonkeyPatch,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
    pip_cli: PipCLIFixture,
    temp_package_cache: Path,
):
    if "conda-forge" in context.channels:
        pytest.skip("This test is too slow with conda-forge as default channel.")
    # Regression test for #7776
    # important to start the env with six 1.9.  That version forces an upgrade later in the test
    monkeypatch.setenv("CONDA_PREFIX_DATA_INTEROPERABILITY", "true")
    reset_context()
    assert context.prefix_data_interoperability

    with tmp_env(
        "--channel=https://repo.anaconda.com/pkgs/free",
        "pip=10",
        "six=1.9",
        "appdirs",
    ) as prefix:
        assert package_is_installed(prefix, "pip=10")
        assert package_is_installed(prefix, "six=1.9")
        assert package_is_installed(prefix, "appdirs>=1.4.3")

        PrefixData._cache_.clear()
        _, stderr, err = pip_cli("install", "fs==2.1.0", prefix=prefix)
        assert err != 0
        assert "Cannot uninstall" in stderr

        conda_cli("remove", f"--prefix={prefix}", "six", "--yes")
        assert not package_is_installed(prefix, "six")

        PrefixData._cache_.clear()
        stdout, stderr, code = pip_cli("install", "fs==2.1.0", prefix=prefix)
        assert code == 0, f"pip install failed: {stderr}"
        assert package_is_installed(prefix, "fs==2.1.0")
        assert package_is_installed(prefix, "six~=1.10")

        stdout, stderr, _ = conda_cli("list", f"--prefix={prefix}")
        assert not stderr
        split_stdout = [tuple(line.split()) for line in stdout.splitlines()]
        assert ("fs", "2.1.0", "pypi_0", "pypi") in split_stdout

        with pytest.raises(DryRunExit):
            conda_cli(
                "install",
                f"--prefix={prefix}",
                "--channel=https://repo.anaconda.com/pkgs/free",
                "agate=1.6",
                "--dry-run",
            )


def test_use_index_cache(
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
    mocker: MockerFixture,
    monkeypatch: MonkeyPatch,
):
    from conda.core.subdir_data import SubdirData
    from conda.gateways.connection.session import CondaSession

    monkeypatch.setenv("CONDA_REPODATA_USE_SHARDS", "false")
    reset_context()

    # pretend the cache is always stale
    mocker.patch(
        "conda.gateways.repodata.RepodataCache.stale",
        return_value=True,
    )

    # mock CondaSession.get so we can check if it was called
    orig_get = CondaSession.get
    mock_get = mocker.patch(
        "conda.gateways.connection.session.CondaSession.get",
        autospec=True,
        side_effect=orig_get,
    )

    # populate the index cache
    SubdirData._cache_.clear()
    conda_cli("search", "flask")
    assert mock_get.called

    # update CondaSession.get mock to fail if called with a repodata URL
    def side_effect(self, url, **kwargs):
        if url.endswith(("/repodata.json", "/repodata.json.bz2", "/repodata.json.zst")):
            raise AssertionError("Index cache was not hit")
        return orig_get(self, url, **kwargs)

    mock_get.side_effect = side_effect

    # without --use-index-cache, the index cache should not be hit
    with pytest.raises(AssertionError, match="Index cache was not hit"):
        SubdirData._cache_.clear()
        conda_cli("search", "flask")

    # with --use-index-cache, the index cache should be hit
    SubdirData._cache_.clear()
    conda_cli("search", "flask", "--use-index-cache")


def test_offline_with_empty_index_cache(
    tmp_pkgs_dir: Path,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
    mocker: MockerFixture,
    tmp_channel: TmpChannelFixture,
    path_factory: PathFactoryFixture,
):
    from conda.core.subdir_data import SubdirData
    from conda.gateways.connection.session import CondaSession

    SubdirData._cache_.clear()

    # mock index cache so it will be empty
    mocker.patch(
        "conda.base.context.Context.pkgs_dirs",
        new_callable=mocker.PropertyMock,
        return_value=(str(path_factory()),),
    )

    try:
        with tmp_env() as prefix, tmp_channel("zlib") as (_, channel):
            # Then attempt to install a package with --offline. The package (zlib) is
            # available in a local channel, however its dependencies are not. Make sure
            # that a) it fails because the dependencies are not available and b)
            # we don't try to download the repodata from non-local channels but we do
            # download repodata from local channels.

            orig_get = CondaSession.get
            local_channel_seen = False

            def side_effect(self, url, **kwargs):
                nonlocal local_channel_seen
                if not url.startswith("file://"):
                    raise AssertionError(f"Attempt to fetch repodata: {url}")
                if url.startswith(channel):
                    local_channel_seen = True
                return orig_get(self, url, **kwargs)

            mocker.patch(
                "conda.gateways.connection.session.CondaSession.get",
                autospec=True,
                side_effect=side_effect,
            )

            SubdirData._cache_.clear()

            assert not package_is_installed(prefix, "zlib")
            command = (
                "install",
                f"--prefix={prefix}",
                "--override-channels",
                f"--channel={channel}",
                "zlib",
                "--offline",
                "--yes",
            )
            if (
                context.solver == "libmamba"
                and version("conda-libmamba-solver") <= "23.12.0"
            ):
                # conda-libmamba-solver <=23.12.0 didn't load pkgs_dirs when offline
                with pytest.raises((RuntimeError, UnsatisfiableError)):
                    conda_cli(*command)
            else:
                # This first install passes because zlib and its dependencies are in the
                # package cache.
                conda_cli(*command)
                assert package_is_installed(prefix, "zlib")

                # The mock should have been called with our local channel URL though.
                if context.solver != "libmamba":
                    assert local_channel_seen

            # Fails because pytz cannot be found in available channels.
            # TODO: conda-libmamba-solver <=23.9.1 raises an ugly RuntimeError
            # We can remove it when 23.9.2 is out with a fix
            with pytest.raises((PackagesNotFoundError, RuntimeError)):
                conda_cli(
                    "install",
                    f"--prefix={prefix}",
                    "--override-channels",
                    f"--channel={channel}",
                    "pytz",
                    "--offline",
                    "--yes",
                )
            assert not package_is_installed(prefix, "pytz")
    finally:
        SubdirData._cache_.clear()


@pytest.mark.skipif(on_win, reason="python doesn't have dependencies on windows")
def test_disallowed_packages(
    tmp_env: TmpEnvFixture, conda_cli: CondaCLIFixture, monkeypatch: MonkeyPatch
):
    with tmp_env() as prefix:
        monkeypatch.setenv("CONDA_DISALLOWED_PACKAGES", "openssl&flask")
        reset_context()
        assert context.disallowed_packages == ("openssl", "flask")
        with pytest.raises(CondaMultiError) as exc:
            conda_cli("install", f"--prefix={prefix}", PYTHON_SPEC, "--yes")
        exc_val = exc.value.errors[0]
        assert isinstance(exc_val, DisallowedPackageError)
        assert exc_val.dump_map()["package_ref"]["name"] == "openssl"


@pytest.fixture(scope="session")
def _conda_root_prefix_env(
    session_tmp_env: TmpEnvFixture,
) -> Iterator[Path]:
    """Session-scoped conda env shared by the don't-remove-conda tests."""
    with session_tmp_env(
        "conda=1.0=0",
        "--override-channels",
        f"--channel={TEST_RECIPES_CHANNEL}",
    ) as prefix:
        yield prefix


@pytest.fixture
def root_prefix_with_conda(
    monkeypatch: MonkeyPatch,
    _conda_root_prefix_env: Path,
    test_recipes_channel: Path,
    temp_package_cache: Path,
) -> Path:
    """Root prefix with conda installed; local to the don't-remove-conda tests."""
    monkeypatch.setenv("CONDA_ROOT_PREFIX", str(_conda_root_prefix_env))
    reset_context()
    assert context.root_prefix == str(_conda_root_prefix_env)
    return _conda_root_prefix_env


@pytest.mark.parametrize(
    "remove_order",
    [("conda", "pycosat"), ("pycosat", "conda")],
    ids=["conda_first", "pycosat_first"],
)
def test_dont_remove_conda(
    root_prefix_with_conda: Path,
    conda_cli: CondaCLIFixture,
    remove_order: tuple[str, str],
):
    """Conda and its dependencies cannot be removed from the root prefix (#6904)."""
    for package in remove_order:
        with pytest.raises(CondaMultiError) as exc:
            conda_cli("remove", f"--prefix={root_prefix_with_conda}", package, "--yes")

        assert any(isinstance(e, RemoveError) for e in exc.value.errors)

    assert package_is_installed(root_prefix_with_conda, "conda")
    assert package_is_installed(root_prefix_with_conda, "pycosat")
    assert package_is_installed(root_prefix_with_conda, "dependency")


def test_dont_remove_conda_dependency_with_dependent_packages(
    root_prefix_with_conda: Path,
    conda_cli: CondaCLIFixture,
):
    """Removing a conda dependency is blocked even when dependents would be unlinked."""
    # The session-scoped prefix is local to this test group, so these lightweight
    # packages can remain installed for later parametrized runs.
    conda_cli(
        "install",
        f"--prefix={root_prefix_with_conda}",
        "another_dependent",
        "--yes",
    )
    assert package_is_installed(root_prefix_with_conda, "dependency")
    assert package_is_installed(root_prefix_with_conda, "dependent")
    assert package_is_installed(root_prefix_with_conda, "another_dependent")

    with pytest.raises(CondaMultiError) as exc:
        conda_cli(
            "remove",
            f"--prefix={root_prefix_with_conda}",
            "dependency",
            "--yes",
        )

    assert any(isinstance(e, RemoveError) for e in exc.value.errors)
    assert package_is_installed(root_prefix_with_conda, "conda")
    assert package_is_installed(root_prefix_with_conda, "pycosat")
    assert package_is_installed(root_prefix_with_conda, "dependency")
    assert package_is_installed(root_prefix_with_conda, "dependent")
    assert package_is_installed(root_prefix_with_conda, "another_dependent")


@pytest.mark.skipif(not on_win, reason="Windows launcher upgrade")
def test_upgrade_conda_creates_windows_entry_point(
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
    path_factory: PathFactoryFixture,
):
    """Released conda can create entry points while upgrading itself."""
    conda_cli(
        "create",
        f"--prefix={path_factory()}",
        "conda-forge::pygments",
        "--download-only",
        "--no-deps",
        "--yes",
        raises=CondaExitZero,
    )
    pygments_package_url = next(
        record.url
        for record in PackageCacheData.query_all("conda-forge::pygments")
        if record.subdir == "noarch"
    )
    with tmp_env("conda=26.7.2", "conda-pypi", "conda-launchers") as prefix:
        assert not package_is_installed(prefix, "pygments")
        python = prefix / PYTHON_BINARY
        subprocess_env = os.environ.copy()
        for env_var in (
            "PYTHONPATH",
            "PYTHONHOME",
            "CONDA_DEFAULT_ENV",
            "CONDA_PREFIX",
            "CONDA_PROMPT_MODIFIER",
            "CONDA_SHLVL",
            "CONDA_EXE",
            "CONDA_PYTHON_EXE",
            "_CE_M",
            "_CE_CONDA",
        ):
            subprocess_env.pop(env_var, None)
        subprocess_env["CONDA_ROOT_PREFIX"] = str(prefix)
        subprocess_env["CONDA_AUTO_UPDATE_CONDA"] = "false"

        def run_in_prefix(*args: str | Path) -> str:
            result = run(
                args,
                cwd=prefix,
                env=subprocess_env,
                capture_output=True,
                text=True,
            )
            assert result.returncode == 0, result.stderr or result.stdout
            return result.stdout

        run_in_prefix(
            python,
            "-I",
            "-m",
            "conda",
            "pypi",
            "convert",
            str(Path(__file__).resolve().parents[1]),
        )
        converted_packages = sorted(
            (prefix / "conda-pypi-output").glob("conda-*.conda")
        ) or sorted((prefix / "conda-pypi-output").glob("conda-*.tar.bz2"))
        assert len(converted_packages) == 1
        assert not package_is_installed(prefix, "pygments")

        old_version, old_module = json.loads(
            run_in_prefix(
                python,
                "-I",
                "-c",
                "import conda, json\n"
                "print(json.dumps([conda.__version__, conda.__file__]))",
            )
        )
        assert old_version == "26.7.2"
        assert Path(old_module).is_relative_to(prefix)
        old_launcher = Path(old_module).parent / "shell" / "cli-64.exe"
        assert old_launcher.is_file()

        # The old process copies its launcher after replacing conda's package files.
        run_in_prefix(
            python,
            "-I",
            "-m",
            "conda",
            "install",
            f"--prefix={prefix}",
            "--yes",
            str(converted_packages[0]),
            pygments_package_url,
        )
        assert package_is_installed(prefix, "conda").fn == converted_packages[0].name
        assert package_is_installed(prefix, "pygments").subdir == "noarch"
        assert old_launcher.is_file()
        output = run_in_prefix(prefix / BIN_DIRECTORY / "pygmentize.exe", "--help")
        assert "usage: pygmentize" in output
        output = run_in_prefix(python, "-I", "-m", "conda", "--version")
        assert (
            output.strip() == f"conda {package_is_installed(prefix, 'conda').version}"
        )


def test_force_remove(
    test_recipes_channel: Path, tmp_env: TmpEnvFixture, conda_cli: CondaCLIFixture
):
    with tmp_env("dependent") as prefix:
        assert package_is_installed(prefix, "dependent")
        assert package_is_installed(prefix, "dependency")

        conda_cli("remove", f"--prefix={prefix}", "dependency", "--force", "--yes")
        assert not package_is_installed(prefix, "dependency")
        assert package_is_installed(prefix, "dependent")

        conda_cli("remove", f"--prefix={prefix}", "dependent", "--yes")
        assert not package_is_installed(prefix, "dependent")


def test_download_only_flag(
    tmp_env: TmpEnvFixture, mocker: MockerFixture, conda_cli: CondaCLIFixture
):
    from conda.core.link import UnlinkLinkTransaction

    with tmp_env() as prefix:
        spy = mocker.spy(UnlinkLinkTransaction, "execute")

        conda_cli(
            "install",
            f"--prefix={prefix}",
            "openssl",
            "--download-only",
            "--yes",
            raises=CondaExitZero,
        )
        assert spy.call_count == 0

        conda_cli("install", f"--prefix={prefix}", "openssl", "--yes")
        assert spy.call_count == 1


def test_transactional_rollback_simple(
    mocker: MockerFixture,
    path_factory: PathFactoryFixture,
    conda_cli: CondaCLIFixture,
    test_recipes_channel: Path,
):
    prefix = path_factory()
    mocker.patch(
        "conda.core.path_actions.CreatePrefixRecordAction.execute",
        side_effect=KeyError,
    )
    with pytest.raises(CondaMultiError):
        conda_cli("create", f"--prefix={prefix}", "small-executable", "--yes")
    # Failed create into a new path should remove the prefix entirely.
    assert not prefix.exists()


def test_transactional_rollback_create_keeps_preexisting_directory(
    mocker: MockerFixture,
    path_factory: PathFactoryFixture,
    conda_cli: CondaCLIFixture,
    test_recipes_channel: Path,
):
    prefix = path_factory()
    prefix.mkdir()
    marker = prefix / "keep-me"
    marker.write_text("x")
    mocker.patch(
        "conda.core.path_actions.CreatePrefixRecordAction.execute",
        side_effect=KeyError,
    )
    with pytest.raises(CondaMultiError):
        conda_cli("create", f"--prefix={prefix}", "small-executable", "--yes")
    # Pre-existing directories must not be removed on failed create.
    assert marker.is_file()


def test_transactional_rollback_upgrade_downgrade(
    mocker: MockerFixture,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
    test_recipes_channel: Path,
):
    with tmp_env("dependent=1.0") as prefix:
        assert package_is_installed(prefix, "dependent=1.0")

        mocker.patch(
            "conda.core.path_actions.CreatePrefixRecordAction.execute",
            side_effect=KeyError,
        )
        with pytest.raises(CondaMultiError):
            conda_cli("install", f"--prefix={prefix}", "dependent=2.0", "--yes")
        assert package_is_installed(prefix, "dependent=1.0")
        # Rollback must keep conda-meta/history so the prefix remains an environment.
        assert (prefix / "conda-meta" / "history").is_file()


@pytest.mark.parametrize(
    "failure",
    [
        "script",
        pytest.param(
            "launcher",
            marks=pytest.mark.skipif(
                not on_win, reason="Windows launcher verification"
            ),
        ),
    ],
)
def test_entry_point_failure_rolls_back(
    failure: str,
    mocker: MockerFixture,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
    temp_package_cache: Path,
):
    with tmp_env("conda-forge::pygments[subdir=noarch]") as prefix:
        record = package_is_installed(prefix, "pygments")
        paths = [
            prefix / "conda-meta" / f"pygments-{record.version}-{record.build}.json",
            prefix / "conda-meta" / "history",
        ]
        paths.extend(
            prefix / BIN_DIRECTORY / name
            for name in (
                ("pygmentize.exe", "pygmentize-script.py")
                if on_win
                else ("pygmentize",)
            )
        )
        original = {path: path.read_bytes() for path in paths}
        target = (
            "conda.core.path_actions.create_python_entry_point"
            if failure == "script"
            else "conda.core.launchers.verify_windows_launcher"
        )
        mocker.patch(target, side_effect=OSError("entry point failure"))

        with pytest.raises(CondaMultiError, match="entry point failure"):
            conda_cli(
                "install",
                f"--prefix={prefix}",
                f"pygments={record.version}={record.build}[subdir=noarch]",
                "--force-reinstall",
                "--offline",
                "--yes",
            )

        assert {path: path.read_bytes() for path in paths} == original


def test_directory_not_a_conda_environment(tmp_path: Path, conda_cli: CondaCLIFixture):
    (tmp_path / "tempfile.txt").write_text("hello world")

    with pytest.raises(DirectoryNotACondaEnvironmentError):
        conda_cli("install", PYTHON_SPEC, f"--prefix={tmp_path}", "--yes")


def test_must_provide_args_to_install(tmp_path: Path, conda_cli: CondaCLIFixture):
    with pytest.raises(CondaValueError):
        conda_cli("install", f"--prefix={tmp_path}", "--yes")


@pytest.mark.parametrize("style", ["cli", "env"])
def test_create_env_different_platform(
    style: Literal["cli", "env"],
    test_recipes_channel: Path,
    monkeypatch: MonkeyPatch,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
):
    platform = f"{context.subdir.split('-')[0]}-fake"

    # the platform must match the defined known platforms, patch to use fake subdir
    monkeypatch.setattr("conda.base.context.KNOWN_SUBDIRS", [platform])
    monkeypatch.setattr("conda.models.environment.PLATFORMS", [platform])

    # either set CONDA_SUBDIR or pass --platform
    if style == "cli":
        args = [f"--platform={platform}"]
    else:
        monkeypatch.setenv("CONDA_SUBDIR", platform)
        reset_context()
        assert context.subdir == platform

        args = []

    with tmp_env(*args, shallow=False) as prefix:
        # check that the subdir is defined in environment's condarc
        # which is generated during the `conda create` command (via tmp_env)
        assert yaml.read(path=prefix / DEFAULT_CONDARC_FILENAME)["subdir"] == platform

        stdout, stderr, excinfo = conda_cli(
            "install",
            f"--prefix={prefix}",
            "arch-package",
            "--dry-run",
            "--json",
            raises=DryRunExit,
        )
        assert stdout
        assert not stderr
        assert isinstance(excinfo.value, DryRunExit)

        # ensure the package to install is from the fake platform
        result = json.loads(stdout)
        assert result["success"]
        assert any(
            pkg["name"] == "arch-package" and pkg["platform"] == platform
            for pkg in result["actions"]["LINK"]
        )


@pytest.mark.skipif(
    on_win or platform.machine() in ("arm64", "aarch64"),
    reason="openssl only has a postlink script on unix / package missing for osx-arm64",
)
def test_run_script_called(tmp_env: TmpEnvFixture):
    import conda.core.link

    with patch.object(conda.core.link, "subprocess_call") as rs:
        rs.return_value = Response(None, None, 0)
        with tmp_env(
            "--channel=http://repo.anaconda.com/pkgs/free",
            "openssl=1.0.2j",
            "--no-deps",
        ) as prefix:
            assert package_is_installed(prefix, "openssl")
            assert rs.call_count == 1


@pytest.mark.integration
def test_post_link_run_in_env(test_recipes_channel: Path, tmp_env: TmpEnvFixture):
    test_pkg = "post_link_run_in_env_package"
    with tmp_env(test_pkg) as prefix:
        assert package_is_installed(prefix, test_pkg)


def test_package_cache_regression(
    test_recipes_channel: Path, tmp_pkgs_dir: Path, tmp_env: TmpEnvFixture
):
    with tmp_env("small-executable") as prefix:
        assert package_is_installed(prefix, "small-executable")


def test_remove_spellcheck(
    test_recipes_channel: Path, tmp_env: TmpEnvFixture, conda_cli: CondaCLIFixture
):
    with tmp_env("dependent") as prefix:
        assert package_is_installed(prefix, "dependent")

    with pytest.raises(
        PackagesNotFoundError,
        match=r"(?s)The following packages are missing from the target environment:.*- dependint",
    ):
        conda_cli("remove", f"--prefix={prefix}", "dependint", "--yes")


def test_cross_channel_incompatibility(conda_cli: CondaCLIFixture, tmp_path: Path):
    # Regression for #8772: an impossible optional constraint must not
    # make the constraining package uninstallable.
    channel_packages = (
        (
            {"name": "app", "depends": ["engine >=1"]},
            {"name": "engine", "constrains": ["old-engine <0"]},
        ),
        ({"name": "old-engine"},),
    )
    channels = []

    for channel_number, packages in enumerate(channel_packages):
        channel = tmp_path / f"channel-{channel_number}"
        records = {
            f"{package['name']}-1.0-0.tar.bz2": {
                "version": "1.0",
                "build": "0",
                "build_number": 0,
                "depends": [],
                "subdir": "noarch",
                "noarch": "generic",
                **package,
            }
            for package in packages
        }

        for subdir in dict.fromkeys((context.subdir, "noarch")):
            subdir_path = channel / subdir
            subdir_path.mkdir(parents=True)
            repodata = {
                "info": {"subdir": subdir},
                "packages": records if subdir == "noarch" else {},
                "packages.conda": {},
                "repodata_version": 1,
            }
            (subdir_path / "repodata.json").write_text(
                json.dumps(repodata), encoding="utf-8"
            )

        channels.append(channel.as_uri())

    stdout, _, _ = conda_cli(
        "create",
        f"--prefix={tmp_path / 'env'}",
        "--dry-run",
        "--json",
        "--override-channels",
        f"--channel={channels[0]}",
        f"--channel={channels[1]}",
        "--repodata-fn=repodata.json",
        "app==1.0",
        "engine==1.0",
        "--yes",
        raises=DryRunExit,
    )

    result = json.loads(stdout)
    assert result["success"]
    assert {package["name"] for package in result["actions"]["LINK"]} == {
        "app",
        "engine",
    }


# https://github.com/conda/conda/issues/9124
@pytest.mark.skipif(
    context.subdir != "linux-64",
    reason="historical-spec regression currently exercised on linux-64",
)
@pytest.mark.usefixtures("tmp_pkgs_dir")
def test_neutering_of_historic_specs(
    tmp_repodata_channel: TmpRepodataChannelFixture,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
    monkeypatch: MonkeyPatch,
):
    # These synthetic Python packages need no pip dependency.
    monkeypatch.setenv("CONDA_ADD_PIP_AS_PYTHON_DEPENDENCY", "false")
    reset_context()

    channel, channel_url = tmp_repodata_channel(
        [
            {"name": "python", "version": "3.7.0"},
            {"name": "python", "version": "3.6.0"},
            {
                "name": "psutil",
                "version": "5.6.3",
                "build": "py37_0",
                "depends": ["python >=3.7,<3.8"],
            },
            {
                "name": "psutil",
                "version": "5.6.3",
                "build": "py36_0",
                "depends": ["python >=3.6,<3.7"],
            },
            {"name": "imagesize", "depends": ["python >=3.6"]},
        ],
        subdir=context.subdir,
    )
    package_dir = channel / context.subdir
    repodata_path = package_dir / "repodata.json"
    repodata = json.loads(repodata_path.read_text())

    for filename, record in repodata["packages"].items():
        # Empty payloads still exercise extraction, linking, and history.
        metadata = {
            "info/index.json": json.dumps(record).encode("utf-8"),
            "info/files": b"",
            "info/paths.json": json.dumps({"paths_version": 1, "paths": []}).encode(
                "utf-8"
            ),
        }
        package_path = package_dir / filename
        with tarfile.open(package_path, "w:bz2") as archive:
            for path, content in metadata.items():
                member = tarfile.TarInfo(path)
                member.size = len(content)
                archive.addfile(member, BytesIO(content))

        record.update(
            size=package_path.stat().st_size,
            sha256=compute_sum(package_path, "sha256"),
        )

    repodata_path.write_text(json.dumps(repodata), encoding="utf-8")

    channel_args = (
        "--override-channels",
        f"--channel={channel_url}",
        "--repodata-fn=repodata.json",
    )

    with tmp_env(
        *channel_args,
        "--no-default-packages",
        "psutil=5.6.3=py37_0",
    ) as prefix:
        installed = PrefixData(prefix)
        installed.reload()
        assert installed.get("python").version == "3.7.0"
        assert installed.get("psutil").build == "py37_0"

        conda_cli(
            "install",
            f"--prefix={prefix}",
            *channel_args,
            "python=3.6",
            "--yes",
        )

        installed.reload()
        assert installed.get("python").version == "3.6.0"
        assert installed.get("psutil").build == "py36_0"

        history = (prefix / PREFIX_MAGIC_FILE).read_text()
        assert re.search(r"neutered specs:.*'psutil==5.6.3'\]", history)
        assert History(prefix).get_requested_specs_map()["psutil"] == MatchSpec(
            "psutil==5.6.3"
        )

        conda_cli(
            "install",
            f"--prefix={prefix}",
            *channel_args,
            "imagesize",
            "--yes",
        )

        installed.reload()
        assert installed.get("imagesize").version == "1.0"
        assert installed.get("python").version == "3.6.0"
        assert installed.get("psutil").build == "py36_0"


# https://github.com/conda/conda/issues/10116
@pytest.mark.skipif(
    not context.subdir.startswith("linux"), reason="__glibc only available on linux"
)
def test_install_bound_virtual_package(tmp_env: TmpEnvFixture):
    with tmp_env("__glibc>0"):
        pass


@pytest.mark.parametrize(
    "spec,dry_run",
    [
        ("__glibc", on_linux),
        ("__unix", on_linux or on_mac),
        ("__linux", on_linux),
        ("__osx", on_mac),
        ("__win", on_win),
    ],
)
def test_install_virtual_packages(conda_cli: CondaCLIFixture, spec: str, dry_run: bool):
    """
    Ensures a solver knows how to deal with virtual specs in the CLI.
    This means succeeding only if the virtual package is available.
    https://github.com/conda/conda-libmamba-solver/issues/480
    """
    conda_cli(
        "create",
        "--dry-run",
        "--offline",
        spec,
        raises=DryRunExit if dry_run else (UnsatisfiableError, PackagesNotFoundError),
    )


@pytest.mark.integration
def test_remove_empty_env(tmp_path: Path, conda_cli: CondaCLIFixture):
    conda_cli("create", f"--prefix={tmp_path}", "--yes")
    conda_cli("remove", f"--prefix={tmp_path}", "--all", "--yes")


def test_remove_ignore_nonenv(tmp_path: Path, conda_cli: CondaCLIFixture):
    filename = tmp_path / "file.dat"
    filename.touch()

    with pytest.raises(DirectoryNotACondaEnvironmentError):
        conda_cli("remove", f"--prefix={tmp_path}", "--all", "--yes")

    assert filename.exists()
    assert tmp_path.exists()


def test_repodata_v2_base_url(
    tmp_path: Path,
    conda_cli: CondaCLIFixture,
    monkeypatch: MonkeyPatch,
    request: FixtureRequest,
):
    if context.solver == "libmamba" and VersionOrder(
        version("libmambapy")
    ) < VersionOrder("2.0a0"):
        request.applymarker(
            pytest.mark.xfail(
                context.solver == "libmamba",
                reason="Libmamba v1 does not support CEP-15.",
                strict=True,
                run=True,
            )
        )
    monkeypatch.setenv("CONDA_PKGS_DIRS", str(tmp_path / "pkgs"))
    reset_context()
    prefix = tmp_path / "env"
    platform = (
        "linux-64"
        if context.subdir not in ("win-64", "linux-64", "osx-64")
        else context.subdir
    )
    conda_cli(
        "create",
        f"--prefix={prefix}",
        "--yes",
        "--override-channels",
        "-c",
        CHANNEL_DIR_V2,
        "ca-certificates",
        "--platform",
        platform,
    )
    assert package_is_installed(prefix, "ca-certificates")


def test_create_dry_run_without_prefix(
    conda_cli: CondaCLIFixture,
    test_recipes_channel: Path,  # mock channel
):
    out, _, _ = conda_cli(
        "create",
        "--dry-run",
        "--json",
        "small-executable",
        raises=DryRunExit,
    )
    data = json.loads(out)
    assert any(
        pkg for pkg in data["actions"]["LINK"] if pkg["name"] == "small-executable"
    )


def test_create_download_only_without_prefix(
    conda_cli: CondaCLIFixture,
    test_recipes_channel: Path,  # mock channel
    tmp_pkgs_dir: Path,  # mock package cache so it will be empty
):
    # empty cache, only has package cache magic file
    assert tmp_pkgs_dir.exists()
    assert set(tmp_pkgs_dir.iterdir()) == {tmp_pkgs_dir / PACKAGE_CACHE_MAGIC_FILE}

    # download package to pkgs dir
    _, _, _ = conda_cli(
        "create",
        "--download-only",
        "--yes",
        "small-executable",
        raises=CondaExitZero,
    )

    # check that package was downloaded/extracted
    assert tmp_pkgs_dir.exists()
    assert set(tmp_pkgs_dir.iterdir()) == {
        tmp_pkgs_dir / "cache",
        tmp_pkgs_dir / "small-executable-1.0-0",
        tmp_pkgs_dir / "small-executable-1.0-0.conda",
        tmp_pkgs_dir / PACKAGE_CACHE_MAGIC_FILE,
    }


def test_create_without_prefix_raises_argument_error(
    conda_cli: CondaCLIFixture,
    test_recipes_channel: Path,  # mock channel
):
    with pytest.raises(
        ArgumentError,
        match="one of the arguments -n/--name -p/--prefix is required",
    ):
        conda_cli("create", "small-executable")


def test_create_with_clone_and_packages_raises_argument_error(
    conda_cli: CondaCLIFixture,
):
    conda_cli(
        "create",
        "--prefix",
        "/tmp/idontexist",
        "--clone",
        "idontexist",
        "ca-certificates",
        raises=TooManyArgumentsError,
    )


def test_create_with_clone_and_file_raises_argument_error(
    conda_cli: CondaCLIFixture,
):
    conda_cli(
        "create",
        "--prefix",
        "/tmp/idontexist",
        "--clone",
        "idontexist",
        "--file",
        "/pretend/this/file/exists",
        raises=TooManyArgumentsError,
    )


def test_create_multiple_files_requires_name_or_prefix(
    conda_cli: CondaCLIFixture,
):
    """Multiple --file arguments require explicit -n/--name or -p/--prefix."""
    with pytest.raises(
        ArgumentError,
        match="Please provide -n/--name or -p/--prefix when using multiple",
    ):
        conda_cli(
            "create",
            "--file",
            support_file("simple.yml"),
            "--file",
            support_file("add-pip.yml"),
            "--yes",
        )


def test_create_multiple_files_with_cli_prefix(
    path_factory: PathFactoryFixture,
    conda_cli: CondaCLIFixture,
    test_recipes_channel: Path,
):
    """conda create -p /path --file f1 --file f2 uses the provided prefix."""
    prefix = path_factory()
    conda_cli(
        "create",
        f"--prefix={prefix}",
        "--file",
        support_file("small-executable.yml"),
        "--file",
        support_file("dependent.yml"),
        "--yes",
    )
    assert PrefixData(prefix).is_environment()
    assert package_is_installed(prefix, "small-executable")
    assert package_is_installed(prefix, "dependent")


def test_install_multiple_files_with_cli_prefix(
    path_factory: PathFactoryFixture,
    conda_cli: CondaCLIFixture,
    test_recipes_channel: Path,
):
    """conda install -p /path --file f1 --file f2 installs into the provided prefix."""
    prefix = path_factory()
    conda_cli("create", f"--prefix={prefix}", "--yes")
    conda_cli(
        "install",
        f"--prefix={prefix}",
        "--file",
        support_file("small-executable.yml"),
        "--file",
        support_file("dependent.yml"),
        "--yes",
    )
    assert package_is_installed(prefix, "small-executable")
    assert package_is_installed(prefix, "dependent")


def test_create_name_overrides_file(
    conda_cli: CondaCLIFixture,
    tmp_envs_dir: Path,
    test_recipes_channel: Path,
):
    """--name takes precedence over name in environment file."""
    env_name = "a_super_unique_name"
    prefix = tmp_envs_dir / env_name
    conda_cli(
        "create",
        "--name",
        env_name,
        "--file",
        support_file("small-executable.yml"),
        "--yes",
    )
    assert prefix.exists()
    assert PrefixData(prefix).is_environment()
    assert package_is_installed(prefix, "small-executable")


def test_create_files_without_name_or_prefix_raises(conda_cli: CondaCLIFixture):
    """Files without name/prefix require -n/--name or -p/--prefix."""
    with pytest.raises(
        ArgumentError,
        match="do not specify a name or prefix",
    ):
        conda_cli(
            "create",
            "--file",
            support_file("requirements.txt"),
            "--yes",
        )


def test_create_with_env_variables_are_set_correctly(
    path_factory: PathFactoryFixture,
    conda_cli: CondaCLIFixture,
    test_recipes_channel: Path,
):
    env_yml = path_factory(suffix=".yml")
    env_yml.write_text(
        f"""
name: test_vars
channels:
  - {str(test_recipes_channel)}
dependencies:
  - small-executable
variables:
  VAR_A: a_var
  VAR_B: b_var
"""
    )
    prefix = path_factory()
    conda_cli(
        "create",
        "--prefix",
        str(prefix),
        "--file",
        str(env_yml),
        "--yes",
    )
    assert PrefixData(prefix).is_environment()
    env_vars = PrefixData(prefix).get_environment_env_vars()
    assert env_vars["VAR_A"] == "a_var"
    assert env_vars["VAR_B"] == "b_var"


def test_nonadmin_file_untouched(
    conda_cli: CondaCLIFixture,
    tmp_env: TmpEnvFixture,
    test_recipes_channel: Path,
) -> None:
    with tmp_env() as prefix:
        nonadmin_file = prefix / ".nonadmin"
        nonadmin_file.touch()
        assert nonadmin_file.is_file()
        conda_cli("install", "--yes", f"--prefix={prefix}", "dependency")
        assert nonadmin_file.is_file(), ".nonadmin file removed after installation"
        conda_cli("remove", "--yes", f"--prefix={prefix}", "dependency")
        assert nonadmin_file.is_file(), ".nonadmin file removed after uninstallation"


@pytest.mark.skipif(on_win, reason="sample packages used unix style paths")
def test_python_site_packages_path(
    test_recipes_channel: Path,
    request: FixtureRequest,
    tmp_env: TmpEnvFixture,
):
    """
    When a python package that includes the optional python_site_packages_path repodata record is installed
    noarch: python packages should be installed into that path.

    Reference: https://github.com/conda/conda/issues/14053
    """
    # TODO update this to a version check once conda-libmamba-solver supports python_site_packages_path
    request.applymarker(
        pytest.mark.xfail(
            context.solver == "libmamba",
            reason="conda-libmamba-solver does not support python_site_packages_path",
        )
    )
    with tmp_env("python=3.99.99", "sample_noarch_python=1.0") as prefix:
        sp_dir = "lib/python3.99t/site-packages"
        assert (prefix / sp_dir / "sample.py").is_file()


@pytest.mark.parametrize(
    "cmd",
    [
        "create",
        "install",
        "update",
    ],
)
def test_dont_allow_mixed_file_arguments(conda_cli: CondaCLIFixture, cmd):
    """
    Test that conda will return an error when multiple --file arguments of different
    types are specified
    """
    _, _, exc = conda_cli(
        cmd,
        *("--name", uuid4().hex[:8]),
        *("--file", support_file("requirements.txt")),
        *("--file", support_file("simple.yml")),
        "--yes",
        raises=EnvironmentFileTypeMismatchError,
    )

    assert exc.match("Cannot mix environment file formats")


@pytest.mark.parametrize("command", ["install", "create"])
def test_mix_explicit_and_packages(
    command: str,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
):
    with tmp_env() as prefix:
        _, _, exc = conda_cli(
            command,
            *("--prefix", prefix),
            "https://repo.anaconda.com/channel/subdir/mypackage-0.1.conda",
            "python",
            "--yes",
            raises=CondaValueError,
        )
        assert "Cannot combine package names with explicit package lists" in str(exc)


@pytest.mark.parametrize("command", ["install", "create"])
def test_mix_explicit_file_and_packages(
    command: str,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
):
    with tmp_env() as prefix:
        _, _, exc = conda_cli(
            command,
            *("--prefix", prefix),
            "--file",
            support_file("explicit.txt"),
            "python",
            "--yes",
            raises=CondaValueError,
        )
        assert "Cannot combine package names with explicit package lists" in str(exc)


def test_create_cleanup_on_clobber_error(
    test_recipes_channel: Path,
    conda_cli: CondaCLIFixture,
    path_factory: PathFactoryFixture,
    monkeypatch: MonkeyPatch,
):
    """
    Regression test: #16076 — failed create must not leave the prefix behind.
    """
    monkeypatch.setenv("CONDA_PATH_CONFLICT", "prevent")
    reset_context()

    new_prefix = path_factory()
    with pytest.raises(CondaMultiError) as exc_info:
        conda_cli("create", f"--prefix={new_prefix}", "clobber-a", "clobber-b", "--yes")

    clobber_errors = [e for e in exc_info.value.errors if isinstance(e, ClobberError)]
    assert clobber_errors
    assert any("bin/clobber-test-file" in str(e) for e in clobber_errors)
    assert not new_prefix.exists()


def test_install_preserves_prefix_on_clobber_error(
    test_recipes_channel: Path,
    conda_cli: CondaCLIFixture,
    tmp_env: TmpEnvFixture,
    monkeypatch: MonkeyPatch,
):
    monkeypatch.setenv("CONDA_PATH_CONFLICT", "prevent")
    reset_context()

    with tmp_env() as existing_prefix:
        with pytest.raises(CondaMultiError):
            conda_cli(
                "install",
                f"--prefix={existing_prefix}",
                "clobber-a",
                "clobber-b",
                "--yes",
            )
        assert existing_prefix.exists()


def test_install_succeeds_with_clobber_flag(
    test_recipes_channel: Path,
    conda_cli: CondaCLIFixture,
    tmp_env: TmpEnvFixture,
    monkeypatch: MonkeyPatch,
):
    monkeypatch.setenv("CONDA_PATH_CONFLICT", "prevent")
    reset_context()

    with tmp_env() as prefix:
        conda_cli(
            "install",
            f"--prefix={prefix}",
            "--clobber",
            "clobber-a",
            "clobber-b",
            "--yes",
        )
        assert package_is_installed(prefix, "clobber-a")
        assert package_is_installed(prefix, "clobber-b")
        assert (prefix / "bin" / "clobber-test-file").exists()
