# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
from __future__ import annotations

import json
from importlib.metadata import version
from io import StringIO
from logging import getLogger
from typing import TYPE_CHECKING

import pytest

from conda.base.context import context, reset_context
from conda.common.io import stderr_log_level
from conda.exceptions import (
    CondaEnvException,
    CondaSystemExit,
    DryRunExit,
    EnvironmentIsFrozenError,
    EnvironmentLocationNotFound,
    PackagesNotFoundInPrefixError,
)
from conda.gateways.disk.delete import path_is_clean
from conda.testing.integration import (
    TEST_LOG_LEVEL,
    package_is_installed,
)

if TYPE_CHECKING:
    from pathlib import Path

    from pytest import MonkeyPatch

    from conda.testing.fixtures import CondaCLIFixture, TmpEnvFixture

log = getLogger(__name__)
stderr_log_level(TEST_LOG_LEVEL, "conda")
stderr_log_level(TEST_LOG_LEVEL, "requests")


def test_remove_all(
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
    test_recipes_channel: Path,
):
    with tmp_env("small-executable") as prefix:
        assert (prefix / "bin" / "small").exists()
        assert package_is_installed(prefix, "small-executable")

        # regression test for #2154
        with pytest.raises(PackagesNotFoundInPrefixError) as exc:
            conda_cli(
                "remove",
                f"--prefix={prefix}",
                "small-executable",
                "missing",
                "nothing",
                "--yes",
            )
        exception_string = repr(exc.value)
        assert "PackagesNotFoundInPrefixError" in exception_string
        assert "- missing" in exception_string
        assert "- nothing" in exception_string

        conda_cli("remove", f"--prefix={prefix}", "--all", "--yes")
        assert path_is_clean(prefix)


def test_remove_all_keep_env(
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
    test_recipes_channel: Path,
):
    with tmp_env("small-executable") as prefix:
        assert (prefix / "bin" / "small").exists()
        assert package_is_installed(prefix, "small-executable")

        conda_cli("remove", f"--prefix={prefix}", "--all", "--keep-env", "--yes")
        assert not path_is_clean(prefix)


@pytest.mark.parametrize("specs", [("small-executable",), ()])
def test_remove_all_decline_leaves_environment(
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
    test_recipes_channel: Path,
    monkeypatch: MonkeyPatch,
    specs: tuple[str, ...],
):
    """Pressing Enter at the removal prompt leaves the environment intact."""
    with tmp_env(*specs) as prefix:
        monkeypatch.setenv("CONDA_ALWAYS_YES", "false")
        reset_context()
        monkeypatch.setattr("sys.stdin", StringIO("\n"))

        stdout, stderr, _ = conda_cli(
            "remove",
            f"--prefix={prefix}",
            "--all",
            raises=CondaSystemExit,
        )

        assert "non-conda files" in stdout
        assert "Proceed" not in stdout
        assert not path_is_clean(prefix)
        if specs:
            assert package_is_installed(prefix, "small-executable"), stderr
        else:
            assert "No conda packages found" in stdout


def test_remove_all_yes_asks_once(
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
    test_recipes_channel: Path,
    monkeypatch: MonkeyPatch,
):
    """Answering yes shows one deletion prompt and removes the environment."""
    with tmp_env("small-executable") as prefix:
        monkeypatch.setenv("CONDA_ALWAYS_YES", "false")
        reset_context()
        monkeypatch.setattr("sys.stdin", StringIO("y\n"))

        stdout, stderr, _ = conda_cli(
            "remove",
            f"--prefix={prefix}",
            "--all",
        )

        assert stdout.count("(y/[n])?") == 1
        assert "Proceed" not in stdout
        assert path_is_clean(prefix), stderr


@pytest.mark.integration
@pytest.mark.usefixtures("parametrized_solver_fixture")
def test_remove_globbed_package_names(
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
):
    if context.solver == "libmamba" and version("conda_libmamba_solver") <= "24.1.0":
        pytest.xfail(
            reason="Removing using wildcards is not available in older versions of the libmamba solver.",
        )
    channels = ("--override-channels", "-c", "defaults")
    if context.solver == "classic":
        # Limit the metadata used by the classic solver to keep this test fast.
        channels += ("--repodata-fn", "current_repodata.json")
    with tmp_env("zlib", "ca-certificates", *channels) as prefix:
        stdout, stderr, _ = conda_cli(
            "remove",
            "--yes",
            f"--prefix={prefix}",
            "*lib*",
            "--dry-run",
            "--json",
            f"--solver={context.solver}",
            *channels,
            raises=DryRunExit,
        )
        log.info(stdout)
        log.info(stderr)
        data = json.loads(stdout)
        assert data.get("success")
        assert any(pkg["name"] == "zlib" for pkg in data["actions"]["UNLINK"])
        if "LINK" in data["actions"]:
            assert all(pkg["name"] != "zlib" for pkg in data["actions"]["LINK"])
        # if ca-certificates is in the unlink list,
        # it should also be in the link list (reinstall)
        for package in data["actions"]["UNLINK"]:
            if package["name"] == "ca-certificates":
                assert any(
                    pkg["name"] == "ca-certificates" for pkg in data["actions"]["LINK"]
                )


def test_remove_nonexistent_env(conda_cli: CondaCLIFixture):
    with pytest.raises(EnvironmentLocationNotFound):
        conda_cli("remove", "--prefix=/non/existent/path", "--all")


def test_remove_all_default_activation_env(
    conda_cli: CondaCLIFixture,
    tmp_env: TmpEnvFixture,
    monkeypatch: MonkeyPatch,
):
    """Check that removing the default_activation_env raises an exception."""
    with tmp_env() as prefix:
        monkeypatch.setenv("CONDA_DEFAULT_ACTIVATION_ENV", prefix)
        reset_context()

        assert prefix == context.default_activation_prefix
        with pytest.raises(
            CondaEnvException,
            match=(
                "Cannot remove an environment if it is configured "
                "as `default_activation_env`."
            ),
        ):
            conda_cli(
                "remove",
                "--all",
                f"--prefix={prefix}",
            )


def test_remove_early_existence_check(
    empty_env: Path, conda_cli: CondaCLIFixture, mocker
):
    """Verify that the (classic) solver is not invoked when packages don't exist in prefix."""
    mock_solver_backend = mocker.patch(
        "conda.base.context.context.plugin_manager.get_cached_solver_backend"
    )

    with pytest.raises(
        PackagesNotFoundInPrefixError,
        match=r"(?s)missing from the target environment:.+nonexistent-package",
    ):
        conda_cli("remove", f"--prefix={empty_env}", "nonexistent-package", "--yes")

    mock_solver_backend.assert_not_called()


def test_remove_dry_run_in_frozen_env(empty_env: Path, conda_cli: CondaCLIFixture):
    """Only a `conda plugins remove` preview skips the freeze check."""
    (empty_env / "conda-meta" / "frozen").touch()

    conda_cli(
        "remove",
        f"--prefix={empty_env}",
        "--dry-run",
        "zlib",
        raises=EnvironmentIsFrozenError,
    )
