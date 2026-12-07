# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
from __future__ import annotations

import json
from importlib import import_module
from io import StringIO
from typing import TYPE_CHECKING

import pytest

from conda.exceptions import (
    CondaExitZero,
    CondaSystemExit,
    CondaValueError,
    EnvironmentIsFrozenError,
)
from conda.plugins import package_extractors

from .. import TEST_RECIPES_CHANNEL

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from pytest import MonkeyPatch
    from pytest_mock import MockerFixture

    from conda.plugins.manager import CondaPluginManager
    from conda.testing.fixtures import (
        CondaCLIFixture,
        TmpEnvFixture,
        TmpRepodataChannelFixture,
    )


@pytest.fixture
def plugin_manager_with_plugins_command(
    plugin_manager_with_reporter_backends: CondaPluginManager,
    monkeypatch: MonkeyPatch,
) -> CondaPluginManager:
    monkeypatch.setenv("CONDA_NUMBER_CHANNEL_NOTICES", "0")
    plugin_manager_with_reporter_backends.load_plugins(
        *package_extractors.plugins,
        import_module("conda_pycosat_solver.plugin"),
        import_module("conda.plugins.subcommands.plugins"),
    )
    return plugin_manager_with_reporter_backends


@pytest.fixture
def frozen_base(
    plugin_manager_with_plugins_command: CondaPluginManager,
    tmp_env: TmpEnvFixture,
    monkeypatch: MonkeyPatch,
    mocker: MockerFixture,
) -> Iterator[Path]:
    mocker.patch(
        "conda.cli.install.is_interactive_tty",
        return_value=True,
    )
    with tmp_env() as prefix:
        monkeypatch.setenv("CONDA_ROOT_PREFIX", str(prefix))
        monkeypatch.setenv("CONDA_ALWAYS_YES", "false")
        (prefix / "conda-meta" / "frozen").write_text('{"message": "Frozen by admin"}')
        yield prefix


@pytest.fixture
def plugin_channel(tmp_repodata_channel: TmpRepodataChannelFixture) -> tuple[str, Path]:
    import tarfile
    from io import BytesIO

    name = "example-plugin"
    entry_points = "example_plugin-1.0.dist-info/entry_points.txt"
    index = dict(name=name, version="1.0", build="0", build_number=0, subdir="noarch")
    buffer = BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:bz2") as tar:
        for path, content in {
            "info/index.json": json.dumps(index),
            "info/files": f"{entry_points}\nexample_plugin.py\n",
            "example_plugin.py": "",
            entry_points: "[conda]\nexample = example_plugin\n",
        }.items():
            member = tarfile.TarInfo(path)
            data = content.encode()
            member.size = len(data)
            tar.addfile(member, BytesIO(data))
    channel, url = tmp_repodata_channel([{**index, "size": buffer.tell()}])
    archive = channel / "noarch" / f"{name}-1.0-0.tar.bz2"
    archive.write_bytes(buffer.getvalue())
    return url, archive


@pytest.fixture
def plugin_manager_with_test_plugin(
    plugin_manager_with_plugins_command: CondaPluginManager,
) -> CondaPluginManager:
    assert (
        plugin_manager_with_plugins_command.load_entrypoints(
            "test_plugin",
            "success",
        )
        == 1
    )
    return plugin_manager_with_plugins_command


@pytest.fixture
def installed_plugin_prefix(
    plugin_manager_with_plugins_command: CondaPluginManager,
    test_recipes_channel: Path,
    tmp_env: TmpEnvFixture,
    tmp_pkgs_dir: Path,
) -> Iterator[Path]:
    from conda.core.prefix_data import PrefixData
    from conda.models.records import PrefixRecord

    with tmp_env("conda", "dependent=1.0", "--solver=classic") as prefix:
        entry_points = prefix / "dependent-1.0.dist-info" / "entry_points.txt"
        entry_points.parent.mkdir()
        entry_points.write_text("[conda]\ndependent = dependent.plugin\n")
        prefix_data = PrefixData(prefix)
        record = prefix_data.get("dependent")
        prefix_data.remove(record.name)
        prefix_data.insert(
            PrefixRecord.from_objects(
                record,
                files=(*record.files, entry_points.relative_to(prefix).as_posix()),
            )
        )
        yield prefix


@pytest.fixture
def plugin_base(
    plugin_manager_with_plugins_command: CondaPluginManager,
    installed_plugin_prefix: Path,
    monkeypatch: MonkeyPatch,
    mocker: MockerFixture,
) -> Path:
    """Use a base environment with a plugin that has an update available."""
    is_conda_plugin_package = (
        plugin_manager_with_plugins_command.is_conda_plugin_package
    )
    mocker.patch.object(
        plugin_manager_with_plugins_command,
        "is_conda_plugin_package",
        # Accept the downloaded replacement and keep detection of installed plugins.
        side_effect=lambda package, prefix=None: (
            prefix is None or is_conda_plugin_package(package, prefix=prefix)
        ),
    )
    mocker.patch("conda.cli.install.is_interactive_tty", return_value=True)
    monkeypatch.setenv("CONDA_ROOT_PREFIX", str(installed_plugin_prefix))
    monkeypatch.setenv("CONDA_ALWAYS_YES", "false")
    return installed_plugin_prefix


@pytest.mark.parametrize("command", ("plugins", "plugin"))
def test_plugins_help(
    command: str,
    plugin_manager_with_plugins_command: CondaPluginManager,
    conda_cli: CondaCLIFixture,
):
    out, err, exc = conda_cli(command, "--help", raises=SystemExit)

    assert exc.value.code == 0
    assert "info" in out
    assert "install" in out
    assert "list" in out
    assert "remove" in out
    assert "update" in out
    assert not err


def test_plugins_info_help(
    plugin_manager_with_plugins_command: CondaPluginManager,
    conda_cli: CondaCLIFixture,
):
    out, err, exc = conda_cli("plugins", "info", "--help", raises=SystemExit)

    assert exc.value.code == 0
    assert "Show detailed information about an installed conda plugin." in out
    assert "NAME" in out
    assert not err


def test_plugins_install_help(
    plugin_manager_with_plugins_command: CondaPluginManager,
    conda_cli: CondaCLIFixture,
):
    out, err, exc = conda_cli("plugins", "install", "--help", raises=SystemExit)

    assert exc.value.code == 0
    assert "Install conda plugin packages into the base environment." in out
    assert "package_spec" in out
    assert "--all" not in out
    assert "--only-deps" not in out
    assert not err


@pytest.mark.parametrize("command", ("plugins", "plugin"))
def test_plugins_list_help(
    command: str,
    plugin_manager_with_plugins_command: CondaPluginManager,
    conda_cli: CondaCLIFixture,
):
    out, err, exc = conda_cli(command, "list", "--help", raises=SystemExit)

    assert exc.value.code == 0
    assert "List installed conda plugins." in out
    assert not err


def test_plugins_remove_help(
    plugin_manager_with_plugins_command: CondaPluginManager,
    conda_cli: CondaCLIFixture,
):
    out, err, exc = conda_cli("plugins", "remove", "--help", raises=SystemExit)

    assert exc.value.code == 0
    assert "Remove conda plugin packages from the base environment." in out
    assert "package_name" in out
    assert "--all" not in out
    assert not err


def test_plugins_update_help(
    plugin_manager_with_plugins_command: CondaPluginManager,
    conda_cli: CondaCLIFixture,
):
    out, err, exc = conda_cli("plugins", "update", "--help", raises=SystemExit)

    assert exc.value.code == 0
    assert "Update conda plugin packages in the base environment." in out
    assert "--all" in out
    assert "package_spec" in out
    assert "--only-deps" not in out
    assert not err


@pytest.mark.parametrize("command", ("install", "update"))
def test_plugins_package_commands_reject_only_deps(
    command: str,
    plugin_manager_with_plugins_command: CondaPluginManager,
    conda_cli: CondaCLIFixture,
):
    out, err, exc = conda_cli(
        "plugins", command, "--only-deps", "conda-example-plugin", raises=SystemExit
    )

    assert exc.value.code == 2
    assert "unrecognized arguments: --only-deps" in err
    assert not out


def test_plugins_list_empty(
    plugin_manager_with_plugins_command: CondaPluginManager,
    conda_cli: CondaCLIFixture,
):
    out, err, code = conda_cli("plugins", "list")

    assert code == 0, f"conda plugins list failed ({code}): {err}"
    assert out == "No plugins installed.\n"
    assert not err


@pytest.mark.parametrize("override", (None, False, True))
def test_plugins_install_delegates_to_conda_install(
    plugin_manager_with_plugins_command: CondaPluginManager,
    conda_cli: CondaCLIFixture,
    mocker: MockerFixture,
    override: bool | None,
):
    install_module = import_module("conda.plugins.subcommands.plugins.install")
    execute = mocker.patch.object(
        install_module.main_install, "execute", return_value=0
    )

    options = ("-c", "first", "--channel", "second") if override is not None else ()
    out, err, code = conda_cli(
        "plugins",
        "install",
        *options,
        *(("--override-channels",) if override else ()),
        "conda-example-plugin",
    )

    assert code == 0, f"conda plugins install failed ({code}): {err}"
    args, parser = execute.call_args.args
    assert args.channel == (["first", "second"] if override is not None else None)
    assert args.override_channels is bool(override)
    assert args.cmd == "install"
    assert args.packages == ["conda-example-plugin"]
    assert args.revision is None
    assert (
        args._validate_explicit_packages
        is install_module.require_explicit_plugin_packages
    )
    assert args._validate_transaction.func is install_module.require_plugin_transaction
    assert args._validate_transaction.keywords == {"prefetch_link_precs": True}
    assert not hasattr(args, "_validate_prepared_transaction")
    assert parser.prog.endswith("plugins install")
    assert not out
    assert not err


@pytest.mark.parametrize(
    ("flags", "always_yes"),
    (((), False), (("--yes",), False), ((), True)),
    ids=("normal", "yes", "always-yes"),
)
def test_plugins_install_confirms_frozen_base_once(
    conda_cli: CondaCLIFixture,
    frozen_base: Path,
    plugin_channel: tuple[str, Path],
    tmp_pkgs_dir: Path,
    monkeypatch: MonkeyPatch,
    flags: tuple[str, ...],
    always_yes: bool,
):
    from conda.core.prefix_data import PrefixData

    monkeypatch.setenv("CONDA_ALWAYS_YES", str(always_yes))
    skip_transaction_confirmation = bool(flags) or always_yes
    name = "example-plugin"
    url, _ = plugin_channel
    marker = frozen_base / "conda-meta" / "frozen"
    contents = marker.read_bytes()
    args = (
        "plugins",
        "install",
        "-n",
        "base",
        *flags,
        "--solver=classic",
        "--override-channels",
        "-c",
        url,
        name,
    )
    if not skip_transaction_confirmation:
        monkeypatch.setattr("sys.stdin", StringIO("y\nn\n"))
        conda_cli(*args, raises=CondaSystemExit)
        assert PrefixData(frozen_base).get(name, None) is None

    answers = "y\n" if skip_transaction_confirmation else "y\ny\n"
    monkeypatch.setattr("sys.stdin", StringIO(answers))
    stdout, stderr, code = conda_cli(*args)

    assert code == 0, stderr
    assert "Frozen by admin" in stdout + stderr
    assert "(y/[n])?" in stdout
    if skip_transaction_confirmation:
        assert "Proceed ([y]/n)?" not in stdout
    else:
        assert stdout.index("(y/[n])?") < stdout.index("Proceed ([y]/n)?")
    assert PrefixData(frozen_base).get(name).name == name
    assert marker.read_bytes() == contents

    monkeypatch.setattr("sys.stdin", StringIO("\n"))
    stdout, _, _ = conda_cli(*args, raises=EnvironmentIsFrozenError)
    assert "(y/[n])?" in stdout


@pytest.mark.parametrize("json_output", (False, True), ids=("console", "json"))
def test_plugins_install_dry_run_in_frozen_base(
    conda_cli: CondaCLIFixture,
    frozen_base: Path,
    plugin_channel: tuple[str, Path],
    tmp_pkgs_dir: Path,
    mocker: MockerFixture,
    json_output: bool,
):
    from conda.core.prefix_data import PrefixData
    from conda.exceptions import DryRunExit

    url, archive = plugin_channel
    marker = frozen_base / "conda-meta" / "frozen"
    history = frozen_base / "conda-meta" / "history"
    original_marker, original_history = marker.read_bytes(), history.read_bytes()
    mocker.patch("conda.cli.install.is_interactive_tty", return_value=not json_output)
    check_writable = mocker.patch(
        "conda.core.prefix_data.file_path_is_writable", return_value=False
    )
    stdout, stderr, _ = conda_cli(
        "plugins",
        "install",
        "-n",
        "base",
        "--dry-run",
        "--solver=classic",
        "--override-channels",
        "-c",
        url,
        *(("--json",) if json_output else ()),
        "example-plugin",
        raises=DryRunExit,
    )

    check_writable.assert_not_called()
    if json_output:
        plan = json.loads(stdout)
        assert plan["dry_run"]
        assert [record["name"] for record in plan["actions"]["LINK"]] == [
            "example-plugin"
        ]
    else:
        assert "Package Plan" in stdout
        assert "example-plugin" in stdout
    assert "Override the freeze" not in stdout + stderr
    assert PrefixData(frozen_base).get("example-plugin", None) is None
    assert marker.read_bytes() == original_marker
    assert history.read_bytes() == original_history
    assert not (tmp_pkgs_dir / archive.name).exists()
    assert not (tmp_pkgs_dir / "example-plugin-1.0-0").exists()


@pytest.mark.parametrize("explicit", (False, True), ids=("solver", "archive"))
def test_plugins_install_download_only_in_frozen_base(
    conda_cli: CondaCLIFixture,
    frozen_base: Path,
    plugin_channel: tuple[str, Path],
    tmp_pkgs_dir: Path,
    mocker: MockerFixture,
    explicit: bool,
):
    from conda.core.prefix_data import PrefixData

    url, archive = plugin_channel
    marker = frozen_base / "conda-meta" / "frozen"
    history = frozen_base / "conda-meta" / "history"
    original_marker, original_history = marker.read_bytes(), history.read_bytes()
    mocker.patch("conda.cli.install.is_interactive_tty", return_value=False)
    args = (
        "plugins",
        "install",
        "-n",
        "base",
        "--yes",
        "--solver=classic",
        "--override-channels",
        "-c",
        url,
        archive if explicit else "example-plugin",
    )
    stdout, stderr, _ = conda_cli(*args, "--download-only", raises=CondaExitZero)

    assert "Override the freeze" not in stdout + stderr
    assert (tmp_pkgs_dir / "example-plugin-1.0-0" / "example_plugin.py").is_file()
    assert not (frozen_base / "example_plugin.py").exists()
    assert PrefixData(frozen_base).get("example-plugin", None) is None
    assert marker.read_bytes() == original_marker
    assert history.read_bytes() == original_history

    _, _, exc = conda_cli(*args, raises=EnvironmentIsFrozenError)
    assert "Frozen by admin" in str(exc.value)


@pytest.mark.parametrize(
    "answer", ("n\n", "\n", KeyboardInterrupt), ids=("no", "default", "interrupt")
)
@pytest.mark.parametrize(
    ("flags", "always_yes"),
    (((), False), (("--yes",), False), ((), True)),
    ids=("normal", "yes", "always-yes"),
)
def test_plugins_install_declines_frozen_base(
    conda_cli: CondaCLIFixture,
    frozen_base: Path,
    monkeypatch: MonkeyPatch,
    mocker: MockerFixture,
    answer: str | type[KeyboardInterrupt],
    flags: tuple[str, ...],
    always_yes: bool,
):
    monkeypatch.setenv("CONDA_ALWAYS_YES", str(always_yes))
    if isinstance(answer, str):
        monkeypatch.setattr("sys.stdin", StringIO(answer))
    else:
        mocker.patch("sys.stdin.readline", side_effect=answer)
    marker = frozen_base / "conda-meta" / "frozen"
    contents = marker.read_bytes()
    stdout, stderr, exc = conda_cli(
        "plugins",
        "install",
        "-n",
        "base",
        *flags,
        "example-plugin",
        raises=EnvironmentIsFrozenError,
    )

    assert exc.value.return_code != 0
    assert "Frozen by admin" in str(exc.value)
    assert "Frozen by admin" in stdout + stderr
    assert "(y/[n])?" in stdout
    assert "Package Plan" not in stdout
    assert marker.read_bytes() == contents


def test_plugins_install_prompts_in_frozen_base_by_default(
    conda_cli: CondaCLIFixture,
    frozen_base: Path,
    monkeypatch: MonkeyPatch,
    tmp_path: Path,
):
    # Another environment is active, as with base protection.
    monkeypatch.setenv("CONDA_PREFIX", str(tmp_path / "active"))
    monkeypatch.setenv("CONDA_DEFAULT_ENV", "active")
    monkeypatch.setattr("sys.stdin", StringIO("n\n"))

    stdout, stderr, exc = conda_cli(
        "plugins", "install", "example-plugin", raises=EnvironmentIsFrozenError
    )

    assert "Frozen by admin" in str(exc.value)
    assert "(y/[n])?" in stdout


def test_plugins_install_requires_yes_from_reporter(
    conda_cli: CondaCLIFixture,
    frozen_base: Path,
    mocker: MockerFixture,
):
    prompt = mocker.patch("conda.cli.install.prompt", return_value=None)
    _, _, exc = conda_cli(
        "plugins",
        "install",
        "-n",
        "base",
        "example-plugin",
        raises=EnvironmentIsFrozenError,
    )
    prompt.assert_called_once()
    assert prompt.call_args.kwargs["default"] == "no"
    assert "Frozen by admin" in str(exc.value)


@pytest.mark.parametrize(
    ("interactive", "flags", "always_yes"),
    (
        (False, (), False),
        (False, ("--yes",), False),
        (False, (), True),
        (True, ("--json",), False),
        (True, ("--json", "--yes"), False),
        (True, ("--json",), True),
    ),
    ids=(
        "non-tty",
        "non-tty-yes",
        "non-tty-always-yes",
        "json",
        "json-yes",
        "json-always-yes",
    ),
)
def test_plugins_install_rejects_implicit_frozen_override(
    conda_cli: CondaCLIFixture,
    frozen_base: Path,
    monkeypatch: MonkeyPatch,
    mocker: MockerFixture,
    interactive: bool,
    flags: tuple[str, ...],
    always_yes: bool,
):
    mocker.patch(
        "conda.cli.install.is_interactive_tty",
        return_value=interactive,
    )
    prompt = mocker.spy(import_module("conda.cli.install"), "prompt")
    monkeypatch.setenv("CONDA_ALWAYS_YES", str(always_yes))
    stdout, stderr, exc = conda_cli(
        "plugins",
        "install",
        "-n",
        "base",
        *flags,
        "example-plugin",
        raises=EnvironmentIsFrozenError,
    )
    assert "Frozen by admin" in str(exc.value)
    assert "(y/[n])?" not in stdout + stderr

    prompt.assert_not_called()


@pytest.mark.parametrize(
    ("command", "is_base"),
    (
        (("plugins", "install"), False),
        (("plugins", "update"), False),
        (("install",), True),
        (("update",), True),
        (("remove",), True),
    ),
)
def test_freeze_prompt_is_limited_to_base_plugin_commands(
    conda_cli: CondaCLIFixture,
    frozen_base: Path,
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    command: tuple[str, ...],
    is_base: bool,
):
    if not is_base:
        monkeypatch.setenv("CONDA_ROOT_PREFIX", str(tmp_path / "other-base"))
    stdout, stderr, exc = conda_cli(
        *command, "-p", frozen_base, "example-plugin", raises=EnvironmentIsFrozenError
    )
    assert "Frozen by admin" in str(exc.value)
    assert "(y/[n])?" not in stdout + stderr


@pytest.mark.parametrize("flags", ((), ("--override-frozen",)), ids=("prompt", "flag"))
def test_plugins_install_checks_packages_after_frozen_override(
    conda_cli: CondaCLIFixture,
    frozen_base: Path,
    tmp_pkgs_dir: Path,
    monkeypatch: MonkeyPatch,
    flags: tuple[str, ...],
):
    monkeypatch.setattr("sys.stdin", StringIO("yes\n" if not flags else "\n"))
    marker = frozen_base / "conda-meta" / "frozen"
    marker.write_text("")
    non_plugin = TEST_RECIPES_CHANNEL / "noarch" / "dependency-1.0-0.conda"
    stdout, stderr, exc = conda_cli(
        "plugins",
        "install",
        "-n",
        "base",
        *flags,
        non_plugin,
        raises=CondaValueError,
    )
    assert "Not conda plugin packages: dependency" in str(exc.value)
    assert ("(y/[n])?" in stdout + stderr) == (not flags)
    assert marker.read_text() == ""


@pytest.mark.parametrize(
    ("extra", "message"),
    (
        ("  - pip:\n    - example-wheel\n", "External installers: pip"),
        ("variables:\n  EXAMPLE: value\n", "cannot set environment variables"),
    ),
    ids=("pip", "variables"),
)
def test_plugins_install_checks_environment_file_after_freeze_confirmation(
    plugin_manager_with_plugins_command: CondaPluginManager,
    conda_cli: CondaCLIFixture,
    frozen_base: Path,
    monkeypatch: MonkeyPatch,
    tmp_path: Path,
    extra: str,
    message: str,
):
    from conda.plugins import environment_specifiers

    plugin_manager_with_plugins_command.load_plugins(*environment_specifiers.plugins)
    environment_file = tmp_path / "environment.yml"
    environment_file.write_text("dependencies:\n  - example-plugin\n" + extra)

    monkeypatch.setattr("sys.stdin", StringIO("yes\n"))
    stdout, _, exc = conda_cli(
        "plugins",
        "install",
        "-n",
        "base",
        "--file",
        environment_file,
        raises=CondaValueError,
    )
    assert "(y/[n])?" in stdout
    assert message in str(exc.value)


@pytest.mark.parametrize("package_args", (("dependent",), ("--all",)))
def test_plugins_update_confirms_frozen_base(
    conda_cli: CondaCLIFixture,
    plugin_base: Path,
    monkeypatch: MonkeyPatch,
    package_args: tuple[str, ...],
):
    from conda.core.prefix_data import PrefixData

    marker = plugin_base / "conda-meta" / "frozen"
    marker.write_text('{"message": "Frozen by admin"}')
    monkeypatch.setattr("sys.stdin", StringIO("y\n"))
    stdout, stderr, code = conda_cli(
        "plugins",
        "update",
        "-n",
        "base",
        "--yes",
        "--solver=classic",
        *package_args,
    )

    assert code == 0, stderr
    assert "Frozen by admin" in stdout + stderr
    assert "Override the freeze for this plugin update (y/[n])?" in stdout
    assert PrefixData(plugin_base).get("dependent").version == "2.0"
    assert marker.read_text() == '{"message": "Frozen by admin"}'


@pytest.mark.parametrize("package_args", (("dependent",), ("--all",)))
def test_plugins_update_declines_frozen_base(
    conda_cli: CondaCLIFixture,
    plugin_base: Path,
    monkeypatch: MonkeyPatch,
    package_args: tuple[str, ...],
):
    from conda.core.prefix_data import PrefixData

    (plugin_base / "conda-meta" / "frozen").write_text('{"message": "Frozen by admin"}')
    monkeypatch.setattr("sys.stdin", StringIO("\n"))
    stdout, _, exc = conda_cli(
        "plugins",
        "update",
        "-n",
        "base",
        "--yes",
        "--solver=classic",
        *package_args,
        raises=EnvironmentIsFrozenError,
    )

    assert "Frozen by admin" in str(exc.value)
    assert "Override the freeze for this plugin update (y/[n])?" in stdout
    assert "Package Plan" not in stdout
    assert PrefixData(plugin_base).get("dependent").version == "1.0"


@pytest.mark.parametrize("package_args", (("dependent",), ("--all",)))
def test_plugins_update_does_not_prompt_in_unfrozen_base(
    conda_cli: CondaCLIFixture,
    plugin_base: Path,
    mocker: MockerFixture,
    package_args: tuple[str, ...],
):
    from conda.core.prefix_data import PrefixData

    prompt = mocker.spy(import_module("conda.cli.install"), "prompt")
    stdout, stderr, code = conda_cli(
        "plugins",
        "update",
        "-n",
        "base",
        "--yes",
        "--solver=classic",
        *package_args,
    )

    assert code == 0, stderr
    assert "Override the freeze" not in stdout + stderr
    prompt.assert_not_called()
    assert PrefixData(plugin_base).get("dependent").version == "2.0"


def test_plugins_remove_confirms_frozen_base(
    conda_cli: CondaCLIFixture,
    plugin_base: Path,
    monkeypatch: MonkeyPatch,
):
    from conda.core.prefix_data import PrefixData

    marker = plugin_base / "conda-meta" / "frozen"
    marker.write_text('{"message": "Frozen by admin"}')
    monkeypatch.setattr("sys.stdin", StringIO("y\n"))
    stdout, stderr, code = conda_cli(
        "plugins", "remove", "-n", "base", "--yes", "--solver=classic", "dependent"
    )

    assert code == 0, stderr
    assert "Frozen by admin" in stdout + stderr
    assert "Override the freeze for this plugin removal (y/[n])?" in stdout
    assert PrefixData(plugin_base).get("dependent", None) is None
    assert marker.read_text() == '{"message": "Frozen by admin"}'


def test_plugins_remove_declines_frozen_base(
    conda_cli: CondaCLIFixture,
    plugin_base: Path,
    monkeypatch: MonkeyPatch,
):
    from conda.core.prefix_data import PrefixData

    (plugin_base / "conda-meta" / "frozen").write_text('{"message": "Frozen by admin"}')
    monkeypatch.setattr("sys.stdin", StringIO("\n"))
    stdout, _, exc = conda_cli(
        "plugins",
        "remove",
        "-n",
        "base",
        "--yes",
        "--solver=classic",
        "dependent",
        raises=EnvironmentIsFrozenError,
    )

    assert "Frozen by admin" in str(exc.value)
    assert "Override the freeze for this plugin removal (y/[n])?" in stdout
    assert "Package Plan" not in stdout
    assert PrefixData(plugin_base).get("dependent").version == "1.0"


@pytest.mark.parametrize(
    ("is_base", "interactive", "flags"),
    ((False, True, ()), (True, False, ()), (True, True, ("--json",))),
    ids=("non-base", "non-tty", "json"),
)
def test_plugins_remove_frozen_without_prompt(
    conda_cli: CondaCLIFixture,
    plugin_base: Path,
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    mocker: MockerFixture,
    is_base: bool,
    interactive: bool,
    flags: tuple[str, ...],
):
    from conda.core.prefix_data import PrefixData

    if not is_base:
        monkeypatch.setenv("CONDA_ROOT_PREFIX", str(tmp_path / "other-base"))
    mocker.patch("conda.cli.install.is_interactive_tty", return_value=interactive)
    prompt = mocker.spy(import_module("conda.cli.install"), "prompt")
    (plugin_base / "conda-meta" / "frozen").write_text('{"message": "Frozen by admin"}')
    _, _, exc = conda_cli(
        "plugins",
        "remove",
        f"--prefix={plugin_base}",
        "--yes",
        "--solver=classic",
        *flags,
        "dependent",
        raises=EnvironmentIsFrozenError,
    )

    assert "Frozen by admin" in str(exc.value)
    prompt.assert_not_called()
    assert PrefixData(plugin_base).get("dependent").version == "1.0"


def test_plugins_remove_dry_run_in_frozen_base(
    conda_cli: CondaCLIFixture,
    plugin_base: Path,
):
    from conda.core.prefix_data import PrefixData
    from conda.exceptions import DryRunExit

    (plugin_base / "conda-meta" / "frozen").write_text('{"message": "Frozen by admin"}')
    stdout, stderr, _ = conda_cli(
        "plugins",
        "remove",
        "-n",
        "base",
        "--dry-run",
        "--solver=classic",
        "dependent",
        raises=DryRunExit,
    )

    assert "Override the freeze" not in stdout + stderr
    assert "Package Plan" in stdout
    assert PrefixData(plugin_base).get("dependent").version == "1.0"


@pytest.mark.parametrize(
    "prefetch_link_precs",
    (False, True),
    ids=("installed", "prefetched"),
)
def test_plugins_install_validation_rejects_non_plugin(
    prefetch_link_precs: bool,
    plugin_manager_with_plugins_command: CondaPluginManager,
    mocker: MockerFixture,
):
    package_validation = import_module(
        "conda.plugins.subcommands.plugins.package_validation"
    )
    from conda.core.link import PrefixSetup, UnlinkLinkTransaction
    from conda.models.match_spec import MatchSpec
    from conda.models.records import PackageRecord

    record = PackageRecord(
        name="numpy",
        version="1.0",
        build="0",
        build_number=0,
        channel="test",
        subdir="noarch",
        fn="numpy-1.0-0.tar.bz2",
    )
    prefix_data = mocker.Mock()
    prefix_data.get.return_value = record
    mocker.patch.object(package_validation, "PrefixData", return_value=prefix_data)
    mocker.patch.object(
        plugin_manager_with_plugins_command,
        "is_conda_plugin_package",
        return_value=False,
    )
    if prefetch_link_precs:
        progressive_fetch_extract = mocker.patch.object(
            package_validation,
            "ProgressiveFetchExtract",
        )
        mocker.patch.object(
            package_validation.PackageCacheData,
            "get_entry_to_link",
            return_value=mocker.sentinel.package_cache_record,
        )
        mocker.patch.object(
            package_validation,
            "read_package_info",
            return_value=mocker.sentinel.package_info,
        )

    transaction = UnlinkLinkTransaction(
        PrefixSetup(
            "/prefix",
            (),
            (record,) if prefetch_link_precs else (),
            (),
            (MatchSpec("numpy"),),
            (),
        )
    )

    with pytest.raises(CondaValueError) as exc:
        package_validation.require_plugin_transaction(
            transaction,
            prefetch_link_precs=prefetch_link_precs,
        )

    assert "`conda plugins install` can only install conda plugin packages" in str(exc)
    assert "numpy" in str(exc)
    if prefetch_link_precs:
        progressive_fetch_extract.assert_called_once_with((record,))
        progressive_fetch_extract.return_value.execute.assert_called_once_with()


def test_install_handle_txn_runs_validation_before_confirmation(
    mocker: MockerFixture,
):
    from argparse import Namespace

    from conda.cli.install import handle_txn

    calls = []
    transaction = mocker.Mock()
    transaction.nothing_to_do = False
    transaction.report_transaction_summary.side_effect = lambda: calls.append("summary")
    transaction.download_and_extract.side_effect = lambda: calls.append("download")
    transaction.execute.side_effect = lambda: calls.append("execute")
    validator = mocker.Mock(side_effect=lambda transaction: calls.append("validate"))
    args = Namespace(_validate_transaction=validator)
    mocker.patch(
        "conda.cli.install.confirm_yn",
        side_effect=lambda: calls.append("confirm"),
    )

    handle_txn(transaction, "/prefix", args, newenv=False)

    assert calls == ["validate", "summary", "confirm", "download", "execute"]
    validator.assert_called_once_with(transaction)


def test_plugins_install_rejects_before_fetching_dependencies(
    plugin_manager_with_plugins_command: CondaPluginManager,
    conda_cli: CondaCLIFixture,
    test_recipes_channel: Path,
    tmp_env: TmpEnvFixture,
    tmp_pkgs_dir: Path,
    mocker: MockerFixture,
):
    from conda.core.prefix_data import PrefixData

    confirm = mocker.patch("conda.cli.install.confirm_yn")
    with tmp_env(shallow=True) as prefix:
        out, _, exc = conda_cli(
            "plugins",
            "install",
            f"--prefix={prefix}",
            "--solver=classic",
            "dependent=1.0",
            raises=CondaValueError,
        )

        assert PrefixData(prefix).get("dependent", None) is None
        assert PrefixData(prefix).get("dependency", None) is None

    confirm.assert_not_called()
    assert "Package Plan" not in out
    assert "Not conda plugin packages: dependent=1.0" in str(exc.value)
    assert (tmp_pkgs_dir / "dependent-1.0-0.conda").is_file()
    assert (tmp_pkgs_dir / "dependent-1.0-0").is_dir()
    assert not (tmp_pkgs_dir / "dependency-1.0-0.conda").exists()
    assert not (tmp_pkgs_dir / "dependency-1.0-0").exists()


@pytest.mark.parametrize("existing_condarc", (False, True))
def test_plugins_install_dry_run_does_not_prefetch(
    plugin_manager_with_plugins_command: CondaPluginManager,
    conda_cli: CondaCLIFixture,
    tmp_env: TmpEnvFixture,
    tmp_pkgs_dir: Path,
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    existing_condarc: bool,
):
    from conda.exceptions import DryRunExit

    condarc = tmp_path / "condarc"
    original = "channels: [configured]\nchannel_priority: strict\n"
    if existing_condarc:
        condarc.write_text(original)
    monkeypatch.setenv("CONDARC", str(condarc))

    with tmp_env(shallow=True) as prefix:
        conda_cli(
            "plugins",
            "install",
            f"--prefix={prefix}",
            "--dry-run",
            "--offline",
            "--solver=classic",
            "--override-channels",
            "--channel",
            TEST_RECIPES_CHANNEL,
            "dependent=1.0",
            raises=DryRunExit,
        )

    assert not (tmp_pkgs_dir / "dependent-1.0-0.conda").exists()
    assert not (tmp_pkgs_dir / "dependent-1.0-0").exists()
    assert not (tmp_pkgs_dir / "dependency-1.0-0.conda").exists()
    assert not (tmp_pkgs_dir / "dependency-1.0-0").exists()

    if existing_condarc:
        assert condarc.read_text() == original
    else:
        assert not condarc.exists()


def test_plugins_info(
    plugin_manager_with_test_plugin: CondaPluginManager,
    conda_cli: CondaCLIFixture,
):
    out, err, code = conda_cli("plugins", "info", "conda-test-plugin")

    assert code == 0, f"conda plugins info failed ({code}): {err}"
    assert "Name" in out
    assert "conda-test-plugin" in out
    assert "Version" in out
    assert "1.0" in out
    assert "Status" in out
    assert "active" in out
    assert "Canonical name" in out
    assert "test_plugin.success" in out
    assert "Hooks" in out
    assert "solvers" in out
    assert "Summary" in out
    assert "A test plugin" in out
    assert "Homepage      : https://example.com/legacy-home" in out
    assert "Project URLs  :\n" in out
    assert "  - Home: https://example.com/home" in out
    assert "  - Documentation: https://example.com/docs" in out
    assert not err


def test_plugins_info_disabled(
    plugin_manager_with_test_plugin: CondaPluginManager,
    conda_cli: CondaCLIFixture,
):
    out, err, code = conda_cli("--no-plugins", "plugins", "info", "conda-test-plugin")

    assert code == 0, f"conda plugins info failed ({code}): {err}"
    assert "conda-test-plugin" in out
    assert "disabled" in out
    assert "test_plugin.success" in out
    assert "solvers" in out
    assert not err


@pytest.mark.parametrize("no_plugins", (False, True))
def test_plugins_info_json(
    no_plugins: bool,
    plugin_manager_with_test_plugin: CondaPluginManager,
    conda_cli: CondaCLIFixture,
):
    out, err, code = conda_cli(
        *(("--no-plugins",) if no_plugins else ()),
        "plugins",
        "info",
        "test_plugin.success",
        "--json",
    )

    assert code == 0, f"conda plugins info --json failed ({code}): {err}"
    assert json.loads(out) == {
        "name": "conda-test-plugin",
        "version": "1.0",
        "canonical_name": "test_plugin.success",
        "status": "disabled" if no_plugins else "active",
        "hooks": ["solvers"],
        "summary": "A test plugin",
        "license": "",
        "homepage": "https://example.com/legacy-home",
        "project_urls": [
            {"label": "Home", "url": "https://example.com/home"},
            {"label": "Documentation", "url": "https://example.com/docs"},
        ],
    }
    assert not err


def test_plugins_info_not_found(
    plugin_manager_with_test_plugin: CondaPluginManager,
    conda_cli: CondaCLIFixture,
):
    out, err, exc = conda_cli(
        "plugins",
        "info",
        "missing",
        raises=CondaValueError,
    )

    assert "No installed conda plugin found matching 'missing'." in str(exc)
    assert not out
    assert not err


def test_installed_plugin_package_names_use_target_prefix(
    plugin_manager_with_plugins_command: CondaPluginManager,
    mocker: MockerFixture,
    tmp_path: Path,
):
    package_validation = import_module(
        "conda.plugins.subcommands.plugins.package_validation"
    )
    plugin_record = mocker.Mock(name="plugin_record")
    plugin_record.name = "target-plugin"
    non_plugin_record = mocker.Mock(name="non_plugin_record")
    non_plugin_record.name = "target-package"
    prefix_data = mocker.Mock()
    prefix_data.assert_environment = mocker.Mock()
    prefix_data.prefix_path = tmp_path
    prefix_data.get_conda_packages.return_value = (
        plugin_record,
        non_plugin_record,
    )
    prefix_data_factory = mocker.patch.object(
        package_validation,
        "PrefixData",
        return_value=prefix_data,
    )
    is_conda_plugin_package = mocker.patch.object(
        plugin_manager_with_plugins_command,
        "is_conda_plugin_package",
        side_effect=(True, False),
    )

    installed_names = package_validation.get_installed_plugin_package_names(tmp_path)

    assert installed_names == frozenset({"target-plugin"})
    prefix_data_factory.assert_called_once_with(tmp_path)
    prefix_data.assert_environment.assert_called_once_with()
    is_conda_plugin_package.assert_has_calls(
        (
            mocker.call(plugin_record, prefix=tmp_path),
            mocker.call(non_plugin_record, prefix=tmp_path),
        )
    )


def test_plugins_remove_delegates_to_conda_remove(
    plugin_manager_with_plugins_command: CondaPluginManager,
    conda_cli: CondaCLIFixture,
    mocker: MockerFixture,
    tmp_path: Path,
):
    remove_module = import_module("conda.plugins.subcommands.plugins.remove")
    package_validation = import_module(
        "conda.plugins.subcommands.plugins.package_validation"
    )
    installed_names = mocker.patch.object(
        package_validation,
        "get_installed_plugin_package_names",
        return_value=frozenset({"conda-test-plugin"}),
    )
    execute = mocker.patch.object(remove_module.main_remove, "execute", return_value=0)

    out, err, code = conda_cli(
        "plugins",
        "remove",
        f"--prefix={tmp_path}",
        "conda-test-plugin",
    )

    assert code == 0, f"conda plugins remove failed ({code}): {err}"
    installed_names.assert_called_once_with(str(tmp_path))
    args, parser = execute.call_args.args
    assert args.cmd == "remove"
    assert args.package_names == ["conda-test-plugin"]
    assert args.all is False
    assert args.features is False
    assert parser.prog.endswith("plugins remove")
    assert not out
    assert not err


@pytest.mark.parametrize("subcommand", ("install", "update", "remove"))
@pytest.mark.parametrize("target", ("default", "name", "prefix"))
def test_plugins_target_base_by_default(
    plugin_manager_with_plugins_command: CondaPluginManager,
    conda_cli: CondaCLIFixture,
    mocker: MockerFixture,
    monkeypatch: MonkeyPatch,
    tmp_path: Path,
    subcommand: str,
    target: str,
):
    from conda.base.context import context

    base = tmp_path / "base"
    envs_dir = tmp_path / "envs"
    (envs_dir / "other").mkdir(parents=True)
    monkeypatch.setenv("CONDA_ROOT_PREFIX", str(base))
    monkeypatch.setenv("CONDA_ENVS_DIRS", str(envs_dir))
    # Another environment is active, as with base protection.
    monkeypatch.setenv("CONDA_PREFIX", str(envs_dir / "active"))
    monkeypatch.setenv("CONDA_DEFAULT_ENV", "active")
    mocker.patch.object(
        import_module("conda.plugins.subcommands.plugins.package_validation"),
        "get_installed_plugin_package_names",
        return_value=frozenset({"conda-test-plugin"}),
    )
    module = import_module(f"conda.plugins.subcommands.plugins.{subcommand}")
    targets = []
    mocker.patch.object(
        getattr(module, f"main_{subcommand}"),
        "execute",
        side_effect=lambda *_: targets.append(context.target_prefix) or 0,
    )
    options, expected = {
        "default": ((), base),
        "name": (("--name", "other"), envs_dir / "other"),
        "prefix": (("--prefix", str(tmp_path / "prefix")), tmp_path / "prefix"),
    }[target]

    out, err, code = conda_cli("plugins", subcommand, *options, "conda-test-plugin")

    assert code == 0, f"conda plugins {subcommand} failed ({code}): {err}"
    assert targets == [str(expected)]


def test_plugins_remove_rejects_non_plugin_package(
    plugin_manager_with_plugins_command: CondaPluginManager,
    conda_cli: CondaCLIFixture,
    mocker: MockerFixture,
):
    package_validation = import_module(
        "conda.plugins.subcommands.plugins.package_validation"
    )
    mocker.patch.object(
        package_validation,
        "get_installed_plugin_package_names",
        return_value=frozenset({"conda-test-plugin"}),
    )

    out, err, exc = conda_cli(
        "plugins",
        "remove",
        "numpy",
        raises=CondaValueError,
    )

    assert (
        "`conda plugins remove` can only operate on installed conda plugin packages"
        in str(exc)
    )
    assert "numpy" in str(exc)
    assert not out
    assert not err


def test_plugins_update_delegates_to_conda_update(
    plugin_manager_with_plugins_command: CondaPluginManager,
    conda_cli: CondaCLIFixture,
    mocker: MockerFixture,
):
    update_module = import_module("conda.plugins.subcommands.plugins.update")
    execute = mocker.patch.object(update_module.main_update, "execute", return_value=0)

    out, err, code = conda_cli("plugins", "update", "conda-test-plugin")

    assert code == 0, f"conda plugins update failed ({code}): {err}"
    args, parser = execute.call_args.args
    assert args.cmd == "update"
    assert args.packages == ["conda-test-plugin"]
    assert args.update_all_plugins is False
    assert args._validate_environment is update_module.require_plugin_update_environment
    assert parser.prog.endswith("plugins update")
    assert not out
    assert not err


@pytest.mark.parametrize("package_args", (("dependent",), ("--all",)))
def test_plugins_update_rejects_non_plugin_replacement(
    package_args: tuple[str, ...],
    installed_plugin_prefix: Path,
    conda_cli: CondaCLIFixture,
    monkeypatch: MonkeyPatch,
):
    from conda.base.context import context
    from conda.core.prefix_data import PrefixData

    monkeypatch.setenv("CONDA_AUTO_UPDATE_CONDA", "true")
    out, _, exc = conda_cli(
        "plugins",
        "update",
        *package_args,
        f"--prefix={installed_plugin_prefix}",
        "--solver=classic",
        "--yes",
        raises=CondaValueError,
    )

    assert "`conda plugins update` can only update conda plugin packages" in str(
        exc.value
    )
    assert "Not conda plugin packages: dependent." in str(exc.value)
    assert "Package Plan" not in out
    assert PrefixData(installed_plugin_prefix).get("dependent").version == "1.0"
    assert context.auto_update_conda is True


@pytest.mark.parametrize("package_args", (("dependent",), ("--all",)))
def test_plugins_update_dry_run_does_not_update_conda_or_prefetch(
    package_args: tuple[str, ...],
    installed_plugin_prefix: Path,
    tmp_pkgs_dir: Path,
    conda_cli: CondaCLIFixture,
    monkeypatch: MonkeyPatch,
    mocker: MockerFixture,
):
    import sys

    from conda.core.prefix_data import PrefixData
    from conda.exceptions import DryRunExit
    from conda.models.records import PrefixRecord

    prefix_data = PrefixData(installed_plugin_prefix)
    record = prefix_data.get("conda")
    prefix_data.remove(record.name)
    prefix_data.insert(
        PrefixRecord.from_objects(record, version="0.9", fn="conda-0.9-0.conda")
    )
    mocker.patch.object(sys, "prefix", str(installed_plugin_prefix))
    monkeypatch.setenv("CONDA_AUTO_UPDATE_CONDA", "true")

    out, _, _ = conda_cli(
        "plugins",
        "update",
        *package_args,
        f"--prefix={installed_plugin_prefix}",
        "--solver=classic",
        "--dry-run",
        "--json",
        raises=DryRunExit,
    )

    actions = json.loads(out)["actions"]
    assert {record["name"] for record in actions["LINK"]} == {
        "dependent",
        "dependency",
    }
    assert not (tmp_pkgs_dir / "dependent-2.0-0.conda").exists()
    assert not (tmp_pkgs_dir / "dependent-2.0-0").exists()


def test_plugins_update_accepts_installed_plugin(
    installed_plugin_prefix: Path,
    conda_cli: CondaCLIFixture,
):
    out, err, code = conda_cli(
        "plugins",
        "update",
        "dependent",
        f"--prefix={installed_plugin_prefix}",
        "--solver=classic",
        "--satisfied-skip-solve",
    )

    assert code == 0, f"conda plugins update failed ({code}): {err}"
    assert "All requested packages already installed." in out


def test_plugins_update_accepts_plugin_replacement(
    plugin_manager_with_plugins_command: CondaPluginManager,
    installed_plugin_prefix: Path,
    conda_cli: CondaCLIFixture,
    monkeypatch: MonkeyPatch,
    mocker: MockerFixture,
):
    from conda.base.context import context
    from conda.core.prefix_data import PrefixData

    monkeypatch.setenv("CONDA_AUTO_UPDATE_CONDA", "true")
    mocker.patch.object(
        plugin_manager_with_plugins_command,
        "is_conda_plugin_package",
        return_value=True,
    )

    _, err, code = conda_cli(
        "plugins",
        "update",
        "dependent",
        f"--prefix={installed_plugin_prefix}",
        "--solver=classic",
        "--yes",
    )

    assert code == 0, f"conda plugins update failed ({code}): {err}"
    assert PrefixData(installed_plugin_prefix).get("dependent").version == "2.0"
    assert context.auto_update_conda is True


@pytest.mark.parametrize("fails", (False, True))
def test_plugins_update_restores_auto_update_conda(
    plugin_manager_with_plugins_command: CondaPluginManager,
    mocker: MockerFixture,
    fails: bool,
):
    from argparse import ArgumentParser

    from conda.base.context import context

    update_module = import_module("conda.plugins.subcommands.plugins.update")
    parser = ArgumentParser()
    update_module.configure_parser(parser)
    args = parser.parse_args(["dependent"])

    def execute(args, parser):
        assert context.auto_update_conda is False
        if fails:
            raise CondaValueError("update failed")
        return 0

    mocker.patch.object(update_module.main_update, "execute", side_effect=execute)
    with context._override("auto_update_conda", True):
        if fails:
            with pytest.raises(CondaValueError, match="update failed"):
                update_module.execute(args)
        else:
            assert update_module.execute(args) == 0
        assert context.auto_update_conda is True


def test_plugins_update_validator_rejects_non_plugin_package(
    plugin_manager_with_plugins_command: CondaPluginManager,
    conda_cli: CondaCLIFixture,
    mocker: MockerFixture,
    tmp_path: Path,
):
    from conda.models.match_spec import MatchSpec

    update_module = import_module("conda.plugins.subcommands.plugins.update")
    package_validation = import_module(
        "conda.plugins.subcommands.plugins.package_validation"
    )
    mocker.patch.object(update_module.main_update, "execute", return_value=0)
    installed_names = mocker.patch.object(
        package_validation,
        "get_installed_plugin_package_names",
        return_value=frozenset({"conda-test-plugin"}),
    )

    out, err, code = conda_cli("plugins", "update", "numpy")
    assert code == 0, f"conda plugins update failed ({code}): {err}"
    args = update_module.main_update.execute.call_args.args[0]
    environment = mocker.Mock(
        requested_packages=(MatchSpec("numpy"),),
        external_packages={},
        prefix=tmp_path,
        variables={},
    )

    with pytest.raises(CondaValueError) as exc:
        args._validate_environment(environment)

    assert (
        "`conda plugins update` can only operate on installed conda plugin packages"
        in str(exc)
    )
    assert "numpy" in str(exc)
    installed_names.assert_called_once_with(tmp_path)
    assert not out
    assert not err


def test_plugins_update_file_validates_target_prefix(
    plugin_manager_with_plugins_command: CondaPluginManager,
    conda_cli: CondaCLIFixture,
    mocker: MockerFixture,
    tmp_env: TmpEnvFixture,
    tmp_path: Path,
):
    from conda.plugins import environment_specifiers

    package_validation = import_module(
        "conda.plugins.subcommands.plugins.package_validation"
    )
    plugin_manager_with_plugins_command.load_plugins(*environment_specifiers.plugins)
    installed_names = mocker.patch.object(
        package_validation,
        "get_installed_plugin_package_names",
        return_value=frozenset({"target-plugin"}),
    )
    specs_file = tmp_path / "specs.txt"
    specs_file.write_text("numpy\n")

    with tmp_env(shallow=True) as prefix:
        out, err, exc = conda_cli(
            "plugins",
            "update",
            f"--prefix={prefix}",
            f"--file={specs_file}",
            raises=CondaValueError,
        )

    assert (
        "`conda plugins update` can only operate on installed conda plugin packages"
        in str(exc)
    )
    assert "numpy" in str(exc)
    installed_names.assert_called_once_with(str(prefix))
    assert not out
    assert not err


def test_plugins_update_file_rejects_external_packages(
    plugin_manager_with_plugins_command: CondaPluginManager,
    conda_cli: CondaCLIFixture,
    mocker: MockerFixture,
    tmp_env: TmpEnvFixture,
    tmp_path: Path,
):
    from conda.plugins import environment_specifiers

    package_validation = import_module(
        "conda.plugins.subcommands.plugins.package_validation"
    )
    plugin_manager_with_plugins_command.load_plugins(*environment_specifiers.plugins)
    installed_names = mocker.patch.object(
        package_validation,
        "get_installed_plugin_package_names",
    )
    environment_file = tmp_path / "environment.yml"
    environment_file.write_text(
        "dependencies:\n"
        "  - pip\n"
        "  - pip:\n"
        "    - package @ https://user:secret@example.com/package.whl\n"
    )

    with tmp_env(shallow=True) as prefix:
        out, err, exc = conda_cli(
            "plugins",
            "update",
            f"--prefix={prefix}",
            f"--file={environment_file}",
            raises=CondaValueError,
        )

    assert (
        "`conda plugins update` cannot update packages managed by external installers"
        in str(exc)
    )
    assert "External installers: pip." in str(exc)
    assert "secret" not in str(exc)
    installed_names.assert_not_called()
    assert not out
    assert not err


def test_plugins_update_file_rejects_environment_variables(
    plugin_manager_with_plugins_command: CondaPluginManager,
    conda_cli: CondaCLIFixture,
    mocker: MockerFixture,
    tmp_env: TmpEnvFixture,
    tmp_path: Path,
):
    from conda.plugins import environment_specifiers

    package_validation = import_module(
        "conda.plugins.subcommands.plugins.package_validation"
    )
    plugin_manager_with_plugins_command.load_plugins(*environment_specifiers.plugins)
    installed_names = mocker.patch.object(
        package_validation,
        "get_installed_plugin_package_names",
    )
    environment_file = tmp_path / "environment.yml"
    environment_file.write_text(
        "dependencies:\n  - target-plugin\nvariables:\n  PLUGIN_TOKEN: secret\n"
    )

    with tmp_env(shallow=True) as prefix:
        out, err, exc = conda_cli(
            "plugins",
            "update",
            f"--prefix={prefix}",
            f"--file={environment_file}",
            raises=CondaValueError,
        )

    assert (
        "`conda plugins update` cannot set environment variables from environment files"
        in str(exc)
    )
    assert "secret" not in str(exc)
    installed_names.assert_not_called()
    assert not out
    assert not err


@pytest.mark.parametrize(
    "command_args",
    (
        ("remove", "target-plugin"),
        ("update", "--all"),
    ),
)
def test_plugins_package_commands_reject_missing_target_prefix(
    plugin_manager_with_plugins_command: CondaPluginManager,
    conda_cli: CondaCLIFixture,
    tmp_path: Path,
    command_args: tuple[str, ...],
):
    from conda.exceptions import EnvironmentLocationNotFound

    prefix = tmp_path / "missing"

    out, err, exc = conda_cli(
        "plugins",
        *command_args,
        f"--prefix={prefix}",
        raises=EnvironmentLocationNotFound,
    )

    assert str(prefix) in str(exc)
    assert not out
    assert not err


def test_plugins_update_all_uses_installed_plugin_packages(
    plugin_manager_with_plugins_command: CondaPluginManager,
    conda_cli: CondaCLIFixture,
    mocker: MockerFixture,
    tmp_path: Path,
):
    update_module = import_module("conda.plugins.subcommands.plugins.update")
    installed_names = mocker.patch.object(
        update_module,
        "get_installed_plugin_package_names",
        return_value=frozenset({"z-plugin", "a-plugin"}),
    )
    execute = mocker.patch.object(update_module.main_update, "execute", return_value=0)

    out, err, code = conda_cli(
        "plugins",
        "update",
        f"--prefix={tmp_path}",
        "--all",
    )

    assert code == 0, f"conda plugins update --all failed ({code}): {err}"
    installed_names.assert_called_once_with(str(tmp_path))
    args, parser = execute.call_args.args
    assert args.cmd == "update"
    assert args.packages == ["a-plugin", "z-plugin"]
    assert args.update_all_plugins is True
    assert parser.prog.endswith("plugins update")
    assert not out
    assert not err


def test_plugins_update_all_rejects_package_names(
    plugin_manager_with_plugins_command: CondaPluginManager,
    conda_cli: CondaCLIFixture,
):
    out, err, exc = conda_cli(
        "plugins",
        "update",
        "--all",
        "conda-example-plugin",
        raises=CondaValueError,
    )

    assert "cannot combine --all with plugin package names or --file" in str(exc)
    assert not out
    assert not err


def test_plugins_update_all_without_plugins(
    plugin_manager_with_test_plugin: CondaPluginManager,
    conda_cli: CondaCLIFixture,
    mocker: MockerFixture,
    tmp_path: Path,
):
    update_module = import_module("conda.plugins.subcommands.plugins.update")
    installed_names = mocker.patch.object(
        update_module,
        "get_installed_plugin_package_names",
        return_value=frozenset(),
    )

    out, err, exc = conda_cli(
        "plugins",
        "update",
        f"--prefix={tmp_path}",
        "--all",
        raises=CondaValueError,
    )

    assert "No installed conda plugins found to update." in str(exc)
    installed_names.assert_called_once_with(str(tmp_path))
    assert not out
    assert not err


def test_plugins_list_table(
    plugin_manager_with_test_plugin: CondaPluginManager,
    conda_cli: CondaCLIFixture,
):
    out, err, code = conda_cli("plugins", "list")

    assert code == 0, f"conda plugins list failed ({code}): {err}"
    assert "Name" in out
    assert "Version" in out
    assert "Status" in out
    assert "Hooks" in out
    assert "conda-test-plugin" in out
    assert "active" in out
    assert "solvers" in out
    assert not err


def test_plugins_list_disabled(
    plugin_manager_with_test_plugin: CondaPluginManager,
    conda_cli: CondaCLIFixture,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("CONDA_NO_PLUGINS", "true")

    out, err, code = conda_cli("plugins", "list")

    assert code == 0, f"conda plugins list failed ({code}): {err}"
    assert "conda-test-plugin" in out
    assert "disabled" in out
    assert "solvers" in out
    assert not err


@pytest.mark.parametrize("command", ("plugins", "plugin"))
def test_plugins_list_json(
    command: str,
    plugin_manager_with_test_plugin: CondaPluginManager,
    conda_cli: CondaCLIFixture,
):
    out, err, code = conda_cli(command, "list", "--json")

    assert code == 0, f"conda {command} list --json failed ({code}): {err}"
    data = json.loads(out)
    test_plugin = next(
        plugin for plugin in data if plugin["name"] == "conda-test-plugin"
    )

    assert test_plugin == {
        "name": "conda-test-plugin",
        "version": "1.0",
        "canonical_name": "test_plugin.success",
        "status": "active",
        "hooks": ["solvers"],
    }
    assert not err
