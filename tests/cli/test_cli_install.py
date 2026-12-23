# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
from __future__ import annotations

from argparse import Namespace
from contextlib import nullcontext
from typing import TYPE_CHECKING

import pytest

from conda.base.context import context, reset_context
from conda.cli.install import handle_txn, reinstall_packages
from conda.cli.install import install as install_command
from conda.common.serialize import json
from conda.core import link
from conda.core.prefix_data import PrefixData
from conda.core.solve import Solver
from conda.exceptions import (
    CondaExitZero,
    DryRunExit,
    EnvironmentIsFrozenError,
    UnsatisfiableError,
)
from conda.models.environment import Environment
from conda.testing.integration import package_is_installed

if TYPE_CHECKING:
    from pathlib import Path

    from pytest import MonkeyPatch
    from pytest_mock import MockerFixture

    from conda.testing.fixtures import (
        CondaCLIFixture,
        PathFactoryFixture,
        TmpEnvFixture,
    )


pytestmark = pytest.mark.usefixtures("parametrized_solver_fixture")


@pytest.mark.parametrize("command", ["update", "upgrade"])
def test_update_solver_command(
    command: str,
    conda_cli: CondaCLIFixture,
    empty_env: Path,
    test_recipes_channel: Path,
    mocker: MockerFixture,
):
    solver_init = mocker.spy(Solver, "__init__")
    conda_cli(command, "--all", "--prefix", empty_env)
    assert solver_init.call_args.kwargs["command"] == "update"


@pytest.mark.integration
def test_pre_link_message(
    test_recipes_channel: Path,
    mocker: MockerFixture,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
):
    confirm = mocker.spy(link, "confirm_yn")
    with tmp_env() as prefix:
        stdout, stderr, code = conda_cli(
            "install",
            *("--prefix", prefix),
            "pre_link_messages_package",
            "--yes",
        )
        assert code == 0, f"conda install failed ({code}): {stderr}"
        assert "The following PRELINK MESSAGES are INCLUDED:" in stdout
        assert "Lorem ipsum dolor sit amet" in stdout
        assert "Spam spam spam" in stdout
        assert "PRELINK MESSAGES" not in stderr
        confirm.assert_called()


@pytest.mark.integration
@pytest.mark.parametrize("command", ("install", "create"))
@pytest.mark.parametrize("yes", (True, False), ids=("yes", "no-yes"))
def test_pre_link_message_json(
    command: str,
    yes: bool,
    test_recipes_channel: Path,
    mocker: MockerFixture,
    tmp_env: TmpEnvFixture,
    path_factory: PathFactoryFixture,
    conda_cli: CondaCLIFixture,
):
    confirm = mocker.spy(link, "confirm_yn")
    extra = ("--yes",) if yes else ()
    with tmp_env() if command == "install" else nullcontext(path_factory()) as prefix:
        stdout, stderr, code = conda_cli(
            command,
            "--prefix",
            prefix,
            "pre_link_messages_package",
            "--json",
            *extra,
        )
        assert code == 0, f"conda {command} --json failed ({code}): {stderr}"
        parsed = json.loads(stdout)
        assert parsed["success"] is True
        pre_link = parsed["messages"]["pre_link"]
        texts = [item["text"] for item in pre_link]
        files = [item["file"] for item in pre_link]
        assert any("Lorem ipsum dolor sit amet" in text for text in texts)
        assert any("Spam spam spam" in text for text in texts)
        assert "message-from-pkg.txt" in files
        assert "message-from-pkg2.txt" in files
        assert parsed["messages"]["post_link"] == []
        assert "The following PRELINK MESSAGES are INCLUDED:" not in stdout
        assert "The following PRELINK MESSAGES are INCLUDED:" not in stderr
        assert "Lorem ipsum dolor sit amet" not in stderr
        confirm.assert_called()


@pytest.mark.integration
def test_find_conflicts_called_once(
    test_recipes_channel: Path,
    mocker: MockerFixture,
    tmp_env: TmpEnvFixture,
    path_factory: PathFactoryFixture,
    conda_cli: CondaCLIFixture,
):
    if context.solver in ("libmamba", "rattler"):
        pytest.skip(f"conda-{context.solver}-solver handle conflicts differently")

    # Side effect only needs to be UnsatisfiableError; dependency structure is irrelevant.
    mocked_find_conflicts = mocker.patch(
        "conda_pycosat_solver.resolve.Resolve.find_conflicts",
        side_effect=UnsatisfiableError({}, strict=True),
    )
    with tmp_env("versioned=2.0") as prefix:
        with pytest.raises(UnsatisfiableError):
            conda_cli("install", f"--prefix={prefix}", "unsatisfiable")
        assert mocked_find_conflicts.call_count == 1

        with pytest.raises(UnsatisfiableError):
            conda_cli(
                "install",
                f"--prefix={prefix}",
                "unsatisfiable",
                "--freeze-installed",
            )
        assert mocked_find_conflicts.call_count == 2

    with pytest.raises(UnsatisfiableError):
        conda_cli(
            "create",
            f"--prefix={path_factory()}",
            "versioned=1.0",
            "unsatisfiable",
        )
    assert mocked_find_conflicts.call_count == 3


@pytest.mark.integration
def test_emscripten_forge(
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    tmp_env: TmpEnvFixture,
):
    monkeypatch.setenv("CONDA_PKGS_DIRS", str(tmp_path))
    reset_context()

    with tmp_env(
        "--platform=emscripten-wasm32",
        "--override-channels",
        "-c",
        "https://repo.prefix.dev/emscripten-forge-4x",
        "-c",
        "https://repo.prefix.dev/conda-forge",
        "pyjs",
    ) as prefix:
        assert package_is_installed(prefix, "pyjs")


@pytest.mark.integration
@pytest.mark.parametrize("command", ("install", "create"))
@pytest.mark.parametrize(
    "explicit_file", (False, True), ids=("archive", "explicit-file")
)
def test_download_only_explicit_packages(
    command: str,
    explicit_file: bool,
    test_recipes_channel: Path,
    tmp_pkgs_dir: Path,
    tmp_env: TmpEnvFixture,
    tmp_path: Path,
    conda_cli: CondaCLIFixture,
):
    archive = test_recipes_channel / "noarch" / "small-executable-1.0-0.conda"
    if explicit_file:
        spec_file = tmp_path / "explicit.txt"
        spec_file.write_text(f"@EXPLICIT\n{archive.as_uri()}\n")
        package_args = ("--file", spec_file)
    else:
        package_args = (archive,)

    with (
        tmp_env() if command == "install" else nullcontext(tmp_path / "prefix")
    ) as prefix:
        history = prefix / "conda-meta" / "history"
        original_history = history.read_bytes() if command == "install" else None

        conda_cli(
            command,
            "--prefix",
            prefix,
            "--download-only",
            "--yes",
            *package_args,
            raises=CondaExitZero,
        )

        assert (tmp_pkgs_dir / archive.name).is_file()
        assert (tmp_pkgs_dir / archive.stem / "info" / "index.json").is_file()
        assert PrefixData(prefix).get("small-executable", None) is None
        if command == "install":
            assert history.read_bytes() == original_history
        else:
            assert not prefix.exists()


def test_frozen_env_cep22(tmp_env, conda_cli, monkeypatch):
    with tmp_env("ca-certificates") as prefix:
        prefix_data = PrefixData(prefix)
        prefix_data._frozen_file.touch()
        assert prefix_data.is_frozen()

        # No message
        conda_cli("install", "-p", prefix, "zlib", raises=EnvironmentIsFrozenError)
        conda_cli(
            "remove", "-p", prefix, "ca-certificates", raises=EnvironmentIsFrozenError
        )
        conda_cli(
            "update", "-p", prefix, "ca-certificates", raises=EnvironmentIsFrozenError
        )

        # Bypass protection with CLI flag
        conda_cli(
            "install",
            "-p",
            prefix,
            "zlib",
            "--dry-run",
            "--override-frozen",
            raises=DryRunExit,
        )
        conda_cli(
            "remove",
            "-p",
            prefix,
            "ca-certificates",
            "--dry-run",
            "--override-frozen",
            raises=DryRunExit,
        )
        out, err, rc = conda_cli(
            "update",
            "-p",
            prefix,
            "ca-certificates",
            "--dry-run",
            "--override-frozen",
        )
        assert rc == 0

        # Bypass protection with env var
        with monkeypatch.context() as monkeyctx:
            monkeyctx.setenv("CONDA_PROTECT_FROZEN_ENVS", "0")
            conda_cli(
                "install",
                "-p",
                prefix,
                "zlib",
                "--dry-run",
                raises=DryRunExit,
            )
            conda_cli(
                "remove",
                "-p",
                prefix,
                "ca-certificates",
                "--dry-run",
                raises=DryRunExit,
            )
            out, err, rc = conda_cli(
                "update",
                "-p",
                prefix,
                "ca-certificates",
                "--dry-run",
            )
            assert rc == 0

        # With message
        prefix_data._frozen_file.write_text('{"message": "EnvOnTheRocks"}')
        out, err, exc = conda_cli(
            "install",
            "-p",
            prefix,
            "zlib",
            raises=EnvironmentIsFrozenError,
        )
        assert "EnvOnTheRocks" in str(exc)
        out, err, exc = conda_cli(
            "remove",
            "-p",
            prefix,
            "ca-certificates",
            raises=EnvironmentIsFrozenError,
        )
        assert "EnvOnTheRocks" in str(exc)
        out, err, exc = conda_cli(
            "update",
            "-p",
            prefix,
            "ca-certificates",
            raises=EnvironmentIsFrozenError,
        )
        assert "EnvOnTheRocks" in str(exc)

        prefix_data._frozen_file.unlink()
        conda_cli("install", "-p", prefix, "zlib", "--dry-run", raises=DryRunExit)
        conda_cli(
            "remove", "-p", prefix, "ca-certificates", "--dry-run", raises=DryRunExit
        )
        out, err, rc = conda_cli("update", "-p", prefix, "ca-certificates", "--dry-run")
        assert rc == 0


def test_reinstall_packages_calls_install(tmp_path: Path, mocker: MockerFixture):
    """Test that reinstall_packages correctly calls install() with parser argument.

    This is a regression test for #15669 where reinstall_packages() was calling
    install(args) without the required parser argument, causing conda doctor --fix
    to fail with: "install() missing 1 required positional argument: 'parser'"
    """
    # Mock install to verify it's called with correct arguments
    mock_install = mocker.patch("conda.cli.install.install", return_value=0)

    # Create minimal args namespace with required attributes
    args = Namespace(
        prefix=str(tmp_path),
        name=None,
    )

    # This would fail without the fix:
    # TypeError: install() missing 1 required positional argument: 'parser'
    result = reinstall_packages(args, ["some-package"], force_reinstall=True)

    assert result == 0
    mock_install.assert_called_once()

    # Verify install was called with at least 2 positional arguments (args, parser)
    call_args = mock_install.call_args
    assert call_args[0][0] is args  # First positional arg is args
    assert len(call_args[0]) >= 2  # Must have at least 2 positional args


def test_reinstall_args(tmp_path: Path, mocker: MockerFixture):
    """Test that reinstall_packages includes all required arguments when calling install."""

    class EmptySolver:
        def __init__(self, *args, **kwargs):
            pass

        def solve_for_transaction(self, *args, **kwargs):
            pass

    spy = mocker.spy(EmptySolver, "solve_for_transaction")

    mock_solver = mocker.patch(
        "conda.cli.install.context.plugin_manager.get_cached_solver_backend",
        return_value=EmptySolver,
    )
    mock_handle_txn = mocker.patch("conda.cli.install.handle_txn", return_value=0)

    # Create minimal args namespace with required attributes
    args = Namespace(prefix=str(tmp_path), name=None, cmd="install")

    reinstall_packages(args, ["some-package"], force_reinstall=True)

    mock_solver.assert_called_once()
    mock_handle_txn.assert_called_once()

    spy.assert_called_once()
    assert spy.call_args.kwargs["force_reinstall"] is True


def test_install_combines_pip_dependencies_from_multiple_env_files(
    tmp_path: Path,
    mocker: MockerFixture,
):
    class EmptySolver:
        def __init__(self, *args, **kwargs):
            pass

        def solve_for_transaction(self, *args, **kwargs):
            pass

    first_file = tmp_path / "one.yml"
    second_file = tmp_path / "two.yml"
    first_file.touch()
    second_file.touch()
    prefix = tmp_path / "prefix"
    first_env = Environment(
        platform=context.subdir,
        external_packages={"pip": ["boto3>1.43.38"]},
    )
    second_env = Environment(
        platform=context.subdir,
        external_packages={"pip": ["aiobotocore==3.6.0"]},
    )
    merged_env = Environment.merge(first_env, second_env)

    mocker.patch(
        "conda.cli.install.Environment.from_cli_with_file_envs",
        return_value=(
            merged_env,
            {str(first_file): first_env, str(second_file): second_env},
        ),
    )
    args = Namespace(
        cmd="create",
        file=[str(first_file), str(second_file)],
        name=None,
        no_default_packages=True,
        override_channels=False,
        packages=[],
        prefix=str(prefix),
        repodata_fns=None,
        use_local=False,
    )
    reset_context(argparse_args=args)

    mocker.patch(
        "conda.cli.install.context.plugin_manager.get_cached_solver_backend",
        return_value=EmptySolver,
    )
    mocker.patch("conda.cli.install.handle_txn", return_value={})
    mock_pip_installer = mocker.Mock(install=mocker.Mock(return_value=["installed"]))
    mocker.patch(
        "conda.env.installers.base.get_installer",
        return_value=mock_pip_installer,
    )

    install_command(args, parser=None, command="create")

    mock_pip_installer.install.assert_called_once_with(
        str(prefix),
        [],
        args,
        merged_env,
        requirements_sources=[
            (["boto3>1.43.38"], str(tmp_path)),
            (["aiobotocore==3.6.0"], str(tmp_path)),
        ],
    )


def test_handle_txn_json_includes_messages(
    mocker: MockerFixture, monkeypatch: MonkeyPatch
):
    monkeypatch.setenv("CONDA_JSON", "yes")
    reset_context()
    assert context.json

    txn = mocker.Mock()
    txn.nothing_to_do = False
    txn._make_legacy_action_groups.return_value = [{"LINK": []}]
    txn.json_success_kwargs.return_value = {
        "messages": {
            "pre_link": [{"file": "LICENSE.txt", "text": "Read me."}],
            "post_link": [],
        }
    }
    stdout_json_success = mocker.patch("conda.cli.install.common.stdout_json_success")

    handle_txn(txn, "/prefix", Namespace(), newenv=False)

    stdout_json_success.assert_called_once_with(
        prefix="/prefix",
        actions={"LINK": []},
        messages={
            "pre_link": [{"file": "LICENSE.txt", "text": "Read me."}],
            "post_link": [],
        },
    )


def test_handle_txn_defer_json_does_not_emit_success(
    mocker: MockerFixture, monkeypatch: MonkeyPatch
):
    monkeypatch.setenv("CONDA_JSON", "yes")
    reset_context()
    assert context.json

    txn = mocker.Mock()
    txn.nothing_to_do = False
    txn._make_legacy_action_groups.return_value = [{"LINK": []}]
    txn.json_success_kwargs.return_value = {
        "messages": {
            "pre_link": [{"file": "LICENSE.txt", "text": "Read me."}],
            "post_link": [],
        }
    }
    stdout_json_success = mocker.patch("conda.cli.install.common.stdout_json_success")

    actions = handle_txn(
        txn, "/prefix", Namespace(), newenv=False, defer_json_success=True
    )

    stdout_json_success.assert_not_called()
    assert actions == {"LINK": []}


def test_handle_txn_json_omits_empty_messages(
    mocker: MockerFixture, monkeypatch: MonkeyPatch
):
    monkeypatch.setenv("CONDA_JSON", "yes")
    reset_context()
    assert context.json

    txn = mocker.Mock()
    txn.nothing_to_do = False
    txn._make_legacy_action_groups.return_value = [{"LINK": []}]
    txn.json_success_kwargs.return_value = {}
    stdout_json_success = mocker.patch("conda.cli.install.common.stdout_json_success")

    handle_txn(txn, "/prefix", Namespace(), newenv=False)

    stdout_json_success.assert_called_once_with(prefix="/prefix", actions={"LINK": []})


def test_install_defer_json_includes_transaction_messages(
    tmp_path: Path,
    mocker: MockerFixture,
    monkeypatch: MonkeyPatch,
):
    class FakeTxn:
        nothing_to_do = False

        def download_and_extract(self):
            return None

        def execute(self):
            return None

        def _make_legacy_action_groups(self):
            return [{"LINK": []}]

        def json_success_kwargs(self):
            return {
                "messages": {
                    "pre_link": [{"file": "LICENSE.txt", "text": "Read me."}],
                    "post_link": [],
                }
            }

    class FakeSolver:
        def __init__(self, *args, **kwargs):
            pass

        def solve_for_transaction(self, *args, **kwargs):
            return FakeTxn()

    env_file = tmp_path / "env.yml"
    env_file.touch()
    prefix = tmp_path / "prefix"
    env = Environment(
        platform=context.subdir,
        external_packages={"pip": ["boto3"]},
    )
    mocker.patch(
        "conda.cli.install.Environment.from_cli_with_file_envs",
        return_value=(env, {str(env_file): env}),
    )
    args = Namespace(
        cmd="create",
        file=[str(env_file)],
        name=None,
        no_default_packages=True,
        override_channels=False,
        packages=[],
        prefix=str(prefix),
        repodata_fns=None,
        use_local=False,
    )
    monkeypatch.setenv("CONDA_JSON", "yes")
    reset_context(argparse_args=args)
    assert context.json

    mocker.patch(
        "conda.cli.install.context.plugin_manager.get_cached_solver_backend",
        return_value=FakeSolver,
    )
    mocker.patch("conda.cli.install.validate_install_command")
    mock_pip_installer = mocker.Mock(install=mocker.Mock(return_value=["installed"]))
    mocker.patch(
        "conda.env.installers.base.get_installer",
        return_value=mock_pip_installer,
    )
    stdout_json_success = mocker.patch("conda.cli.install.common.stdout_json_success")

    install_command(args, parser=None, command="create")

    stdout_json_success.assert_called_once()
    kwargs = stdout_json_success.call_args.kwargs
    assert kwargs["prefix"] == str(prefix)
    assert kwargs["actions"]["PIP"] == ["installed"]
    assert kwargs["messages"] == {
        "pre_link": [{"file": "LICENSE.txt", "text": "Read me."}],
        "post_link": [],
    }
