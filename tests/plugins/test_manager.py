# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause

from __future__ import annotations

import logging
import re
import sys
from argparse import Namespace
from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING

import pluggy
import pytest
from packaging.metadata import Metadata
from packaging.version import Version

from conda import CondaError, plugins
from conda.base.context import context, reset_context
from conda.common.url import urlparse
from conda.core import solve
from conda.exceptions import CondaValueError, PluginError
from conda.models.enums import PathEnum
from conda.models.records import PathDataV1, PathsData, PrefixRecord
from conda.plugins import virtual_packages
from conda.plugins.types import CondaPlugin
from conda.testing.helpers import deprecated_import

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path
    from typing import Any

    from pytest import MonkeyPatch
    from pytest_mock import MockerFixture

    from conda.plugins.manager import CondaPluginManager

log = logging.getLogger(__name__)
this_module = sys.modules[__name__]

# detect if this is an older/newer pluggy
pluggy_v100 = Version(pluggy.__version__) <= Version("1.0.0")
pluggy_v150 = Version(pluggy.__version__) >= Version("1.5.0")


class VerboseSolver(solve.Solver):
    def solve_final_state(self, *args, **kwargs):
        log.info("My verbose solver!")
        return super().solve_final_state(*args, **kwargs)


VerboseCondaSolver = plugins.types.CondaSolver(
    name="verbose-classic",
    backend=VerboseSolver,
)


class VerboseSolverPlugin:
    @plugins.hookimpl
    def conda_solvers(*args):
        yield VerboseCondaSolver


DummyVirtualPackage = plugins.types.CondaVirtualPackage("dummy", "version", "build")


class DummyVirtualPackagePlugin:
    @plugins.hookimpl
    def conda_virtual_packages(*args) -> Iterator[plugins.types.CondaVirtualPackage]:
        yield DummyVirtualPackage


def test_get_plugin_source_registered_plugin(plugin_manager: CondaPluginManager):
    plugin_manager.register(VerboseSolverPlugin)
    solvers_list = [p for ps in plugin_manager.hook.conda_solvers() for p in ps]
    solver = next(p for p in solvers_list if p.name == "verbose-classic")
    assert plugin_manager.get_plugin_source(solver).endswith(".VerboseSolverPlugin")


def test_get_plugin_source_entrypoint_distribution(
    plugin_manager: CondaPluginManager,
):
    assert plugin_manager.load_entrypoints("test_plugin", "success") == 1
    solvers_list = [p for ps in plugin_manager.hook.conda_solvers() for p in ps]
    solver = next(p for p in solvers_list if p.name == "test")
    assert plugin_manager.get_plugin_source(solver) == "conda-test-plugin 1.0"


@pytest.mark.parametrize(
    ("entry_points_text", "expected"),
    (
        ("[conda]\nexample = conda_example_plugin.plugin\n", True),
        ("[console_scripts]\nconsole-only = console_only:main\n", False),
    ),
)
def test_is_conda_plugin_package(
    entry_points_text: str,
    expected: bool,
    plugin_manager: CondaPluginManager,
    tmp_path,
):
    entry_points = (
        tmp_path
        / "lib"
        / "python3.12"
        / "site-packages"
        / "conda_example_plugin.dist-info"
        / "entry_points.txt"
    )
    entry_points.parent.mkdir(parents=True)
    entry_points.write_text(entry_points_text)
    package = SimpleNamespace(
        extracted_package_dir=str(tmp_path),
        paths_data=PathsData(
            paths_version=1,
            paths=(
                PathDataV1(
                    _path=entry_points.relative_to(tmp_path).as_posix(),
                    path_type=PathEnum.hardlink,
                ),
            ),
        ),
    )

    assert plugin_manager.is_conda_plugin_package(package) is expected


@pytest.mark.parametrize(
    "site_packages", ("lib/python3.13/site-packages", "Lib/site-packages")
)
@pytest.mark.parametrize("has_paths_data", (False, True))
@pytest.mark.parametrize(
    ("entry_points_text", "expected"),
    (
        ("[conda]\nexample = conda_example_plugin.plugin\n", True),
        ("[console_scripts]\nconsole-only = console_only:main\n", False),
    ),
)
def test_is_installed_conda_plugin_package(
    site_packages: str,
    has_paths_data: bool,
    entry_points_text: str,
    expected: bool,
    plugin_manager: CondaPluginManager,
    tmp_path,
):
    metadata_path = "conda_example_plugin.dist-info/entry_points.txt"
    installed_path = f"{site_packages}/{metadata_path}"
    entry_points = tmp_path / installed_path
    entry_points.parent.mkdir(parents=True)
    entry_points.write_text(entry_points_text)
    package = PrefixRecord(
        name="conda-example-plugin",
        version="1.0",
        build="0",
        build_number=0,
        noarch="python",
        files=(installed_path,),
        paths_data=PathsData(
            paths_version=1,
            paths=(
                PathDataV1(
                    _path=f"site-packages/{metadata_path}",
                    path_type=PathEnum.hardlink,
                ),
            ),
        )
        if has_paths_data
        else None,
    )

    assert plugin_manager.is_conda_plugin_package(package, prefix=tmp_path) is expected


def test_load_without_plugins(plugin_manager: CondaPluginManager):
    assert plugin_manager.load_plugins() == 0


def test_load_two_plugins_one_impls(plugin_manager: CondaPluginManager):
    assert plugin_manager.load_plugins(this_module) == 1
    assert plugin_manager.get_plugins() == {this_module}
    assert plugin_manager.hook.conda_solvers.get_hookimpls() == []

    assert plugin_manager.load_plugins(VerboseSolverPlugin) == 1
    assert plugin_manager.get_plugins() == {this_module, VerboseSolverPlugin}

    hooks_impls = plugin_manager.hook.conda_solvers.get_hookimpls()
    assert len(hooks_impls) == 1
    assert hooks_impls[0].plugin == VerboseSolverPlugin


def test_get_hook_results(plugin_manager: CondaPluginManager):
    name = "virtual_packages"
    assert plugin_manager.get_hook_results(name) == []

    # loading the archspec plugin module and make sure it was loaded correctly
    assert plugin_manager.load_plugins(virtual_packages.archspec) == 1
    hook_result = plugin_manager.get_hook_results(name)
    assert len(hook_result) == 1
    assert hook_result[0].name == "archspec"

    # loading an unknown hook result should raise an error
    with pytest.raises(PluginError, match="Could not find requested `unknown` plugins"):
        plugin_manager.get_hook_results("unknown")

    # let's double-check the validation of conflicting plugins works
    class SecondArchspec:
        @plugins.hookimpl
        def conda_virtual_packages():
            yield plugins.types.CondaVirtualPackage("archspec", "", None)

    plugin_manager.register(SecondArchspec)
    second_archspec_source = re.escape(
        f"{__name__}.test_get_hook_results.<locals>.SecondArchspec"
    )
    with pytest.raises(
        PluginError,
        match=(
            r"Conflicting plugins found for `virtual_packages`:\n\n"
            r"  - 'archspec' provided by:\n"
            r"    - conda\.plugins\.virtual_packages\.archspec\n"
            rf"    - {second_archspec_source}\n\n"
            r"Multiple conda plugins are registered via the "
            r"`conda_virtual_packages` hook\. Please make sure that you don't have any "
            r"incompatible plugins installed\."
        ),
    ):
        plugin_manager.get_hook_results(name)


@pytest.mark.parametrize(
    "hook, command_type",
    [
        ("pre", plugins.types.CondaPreCommand),
        ("post", plugins.types.CondaPostCommand),
        ("pre", SimpleNamespace),
    ],
)
def test_command_hooks_warn_for_current_run_for(
    plugin_manager: CondaPluginManager, hook: str, command_type
) -> None:
    calls = []
    run_for = {"info"}
    command = command_type(name="custom-command", action=calls.append, run_for=run_for)

    class CommandPlugin:
        @plugins.hookimpl
        def conda_pre_commands():
            yield command

        @plugins.hookimpl
        def conda_post_commands():
            yield command

    plugin_manager.register(CommandPlugin)
    assert plugin_manager.get_hook_results(f"{hook}_commands") == [command]

    run_for.update({"run", "hook"})
    with pytest.deprecated_call(match=r"will be removed in 27\.9") as warnings:
        assert plugin_manager.get_hook_results(f"{hook}_commands") == [command]

    assert len(warnings) == 1
    assert command.run_for == {"info", "run", "hook"}
    assert calls == []

    with pytest.deprecated_call(match=r"will be removed in 27\.9"):
        getattr(plugin_manager, f"invoke_{hook}_commands")("info")

    assert calls == ["info"]


@pytest.mark.parametrize("hook", ["pre", "post"])
def test_command_hooks_accept_membership_only_run_for(
    plugin_manager: CondaPluginManager, hook: str
) -> None:
    class AlwaysContains:
        def __contains__(self, command):
            return True

    calls = []
    run_for = AlwaysContains()

    class CommandPlugin:
        @plugins.hookimpl
        def conda_pre_commands():
            yield plugins.types.CondaPreCommand("custom-pre", calls.append, run_for)

        @plugins.hookimpl
        def conda_post_commands():
            yield plugins.types.CondaPostCommand("custom-post", calls.append, run_for)

    plugin_manager.register(CommandPlugin)
    with pytest.deprecated_call(match=r"will be removed in 27\.9"):
        getattr(plugin_manager, f"invoke_{hook}_commands")("info")

    assert calls == ["info"]


@pytest.mark.parametrize("hook", ["pre", "post"])
def test_command_hooks_without_callbacks_do_not_warn(
    plugin_manager: CondaPluginManager, hook: str
) -> None:
    assert plugin_manager.get_hook_results(f"{hook}_commands") == []
    getattr(plugin_manager, f"invoke_{hook}_commands")("run")


def test_load_plugins_error(plugin_manager: CondaPluginManager):
    assert plugin_manager.load_plugins(VerboseSolverPlugin) == 1
    assert plugin_manager.get_plugins() == {VerboseSolverPlugin}


def test_load_entrypoints_success(plugin_manager: CondaPluginManager):
    assert plugin_manager.load_entrypoints("test_plugin", "success") == 1
    assert len(plugin_manager.get_plugins()) == 1
    assert plugin_manager.list_name_plugin()[0][0] == "test_plugin.success"


@pytest.mark.parametrize(
    "alias", ("success", "conda-test-plugin", "conda_test_plugin", "Conda_Test.Plugin")
)
def test_disable_entrypoint_plugin_by_alias(
    plugin_manager: CondaPluginManager, alias: str
):
    """Entry point and distribution names disable the registered plugin."""
    assert plugin_manager.load_entrypoints("test_plugin", "success") == 1

    plugin_manager.disable_plugins([alias])

    assert plugin_manager.is_blocked("test_plugin.success")


@pytest.mark.parametrize(
    "alias", ("Conda_Multi.Plugin", "conda-multi-plugin", "CONDA.MULTI_PLUGIN")
)
@pytest.mark.parametrize("enabled", (False, True))
def test_disable_entrypoints_by_distribution(
    plugin_manager: CondaPluginManager,
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
    alias: str,
    enabled: bool,
):
    metadata = tmp_path / "conda_multi_plugin-1.0.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: Conda_Multi.Plugin\nVersion: 1.0\n"
    )
    (metadata / "entry_points.txt").write_text(
        "[test_multi_plugin]\nfirst=test_plugin.success\nsecond=test_plugin.blocked\n"
    )
    monkeypatch.syspath_prepend(tmp_path)
    assert plugin_manager.load_entrypoints("test_multi_plugin") == 2
    plugin_manager.register(object(), "unrelated.plugin")

    if enabled:
        plugin_manager.disable_external_plugins(except_plugins=[alias])
    else:
        plugin_manager.disable_plugins([alias])

    assert plugin_manager.has_plugin("test_plugin.success") is enabled
    assert plugin_manager.has_plugin("test_plugin.blocked") is enabled
    assert plugin_manager.has_plugin("unrelated.plugin") is not enabled


def test_get_installed_plugins(plugin_manager: CondaPluginManager):
    assert plugin_manager.load_entrypoints("test_plugin", "success") == 1

    expected = [
        {
            "name": "conda-test-plugin",
            "version": "1.0",
            "canonical_name": "test_plugin.success",
            "status": "active",
            "hooks": ["solvers"],
        }
    ]
    assert plugin_manager.get_installed_plugins() == expected

    plugin_manager.disable_external_plugins()
    expected[0]["status"] = "disabled"

    assert plugin_manager.get_installed_plugins() == expected


@pytest.mark.parametrize(
    "name",
    ("conda-test-plugin", "conda_test_plugin", "test_plugin.success"),
)
@pytest.mark.parametrize("disabled", (False, True))
def test_get_installed_plugin_info(
    name: str, disabled: bool, plugin_manager: CondaPluginManager
):
    assert plugin_manager.load_entrypoints("test_plugin", "success") == 1
    if disabled:
        plugin_manager.disable_external_plugins()

    assert plugin_manager.get_installed_plugin_info(name) == {
        "name": "conda-test-plugin",
        "version": "1.0",
        "canonical_name": "test_plugin.success",
        "status": "disabled" if disabled else "active",
        "hooks": ["solvers"],
        "summary": "A test plugin",
        "license": "",
        "homepage": "https://example.com/legacy-home",
        "project_urls": [
            {"label": "Home", "url": "https://example.com/home"},
            {"label": "Documentation", "url": "https://example.com/docs"},
        ],
    }


def test_get_installed_plugin_info_tolerates_invalid_optional_metadata(
    plugin_manager: CondaPluginManager,
    mocker: MockerFixture,
):
    assert plugin_manager.load_entrypoints("test_plugin", "success") == 1
    metadata = Metadata.from_email(
        """\
Metadata-Version: 2.1
Name: conda-test-plugin
Version: 1.0
Summary: first line
 second line
Project-URL: Homepage, https://example.com/home
Project-URL: Empty,
""",
        validate=False,
    )
    mocker.patch(
        "conda.plugins.manager.Metadata.from_email",
        return_value=metadata,
    )

    plugin = plugin_manager.get_installed_plugin_info("conda-test-plugin")

    assert plugin["summary"] == ""
    assert plugin["homepage"] == "https://example.com/home"
    assert plugin["project_urls"] == [
        {"label": "Homepage", "url": "https://example.com/home"}
    ]


def test_get_installed_plugin_info_not_found(plugin_manager: CondaPluginManager):
    assert plugin_manager.load_entrypoints("test_plugin", "success") == 1

    with pytest.raises(
        CondaValueError,
        match="No installed conda plugin found matching 'missing'.",
    ):
        plugin_manager.get_installed_plugin_info("missing")


def test_load_entrypoints_importerror(
    plugin_manager: CondaPluginManager,
    mocker: MockerFixture,
):
    mocked_warning = mocker.patch("conda.plugins.manager.log.warning")

    assert plugin_manager.load_entrypoints("test_plugin", "importerror") == 0
    assert len(plugin_manager.get_plugins()) == 0

    assert mocked_warning.call_count == 1
    assert mocked_warning.call_args.args[0] == (
        "Error while loading conda entry point: %s (%s)"
    )
    assert mocked_warning.call_args.args[1] == "importerror"


def test_load_entrypoints_blocked(plugin_manager: CondaPluginManager):
    plugin_manager.set_blocked("test_plugin.blocked")

    assert plugin_manager.load_entrypoints("test_plugin", "blocked") == 0
    if pluggy_v100 or pluggy_v150:
        assert plugin_manager.get_plugins() == set()
    else:
        assert plugin_manager.get_plugins() == {None}
    assert plugin_manager.list_name_plugin() == [("test_plugin.blocked", None)]


def test_load_entrypoints_register_valueerror(plugin_manager: CondaPluginManager):
    """
    Cover check when self.register() raises ValueError because the plugin
    was loaded already.
    """
    assert plugin_manager.load_entrypoints("test_plugin", "success") == 1
    assert plugin_manager.load_entrypoints("test_plugin", "success") == 0


@pytest.mark.usefixtures("reset_conda_context")
@pytest.mark.parametrize(
    "configured,environment,command_line,expected",
    [
        (None, None, None, "rattler"),
        ("libmamba", None, None, "libmamba"),
        ("classic", None, None, "classic"),
        ("pycosat", None, None, "pycosat"),
        ("classic", "libmamba", None, "libmamba"),
        ("libmamba", "classic", None, "classic"),
        ("libmamba", "pycosat", None, "pycosat"),
        ("classic", "libmamba", "rattler", "rattler"),
        ("rattler", "classic", "libmamba", "libmamba"),
        ("rattler", "libmamba", "classic", "classic"),
        ("rattler", "libmamba", "pycosat", "pycosat"),
    ],
)
def test_configured_solver_backend(
    configured: str | None,
    environment: str | None,
    command_line: str | None,
    expected: str,
    tmp_path: Path,
    monkeypatch: MonkeyPatch,
) -> None:
    monkeypatch.delenv("CONDA_SOLVER", raising=False)
    monkeypatch.delenv("CONDA_EXPERIMENTAL_SOLVER", raising=False)
    condarc = tmp_path / "condarc"
    condarc.write_text(f"solver: {configured}\n" if configured else "")
    if environment:
        monkeypatch.setenv("CONDA_SOLVER", environment)
    args = Namespace(solver=command_line) if command_line else Namespace()
    reset_context([condarc], argparse_args=args)

    backend = context.plugin_manager.get_solver_backend()
    expected_backend = context.plugin_manager.get_solvers()[expected].backend
    assert context.solver == expected
    assert issubclass(backend, expected_backend)


def test_unknown_solver(plugin_manager: CondaPluginManager):
    """
    Cover getting a solver that doesn't exist.
    """
    with pytest.raises(CondaValueError):
        plugin_manager.get_solver_backend("p_equals_np")


def test_known_solver(plugin_manager: CondaPluginManager):
    """
    Cover getting a solver that exists.
    """
    assert plugin_manager.load_plugins(VerboseSolverPlugin) == 1
    assert plugin_manager.get_solver_backend("verbose-classic") == VerboseSolver


@pytest.mark.parametrize("use_shards", [True, False])
@pytest.mark.parametrize(
    "capabilities",
    [
        (False, False, False),
        (True, False, False),
        (False, True, False),
        (False, False, True),
        (True, True, True),
    ],
)
def test_solver_with_repodata_subset(
    use_shards: bool,
    capabilities: tuple[bool, bool, bool],
    plugin_manager: CondaPluginManager,
    monkeypatch: MonkeyPatch,
    tmp_path: Path,
):
    """
    Cover getting a solver that uses sharded repodata api
    """

    class TestSolver(solve.Solver):
        (
            supports_exclude_newer_global,
            supports_exclude_newer_channel,
            supports_exclude_newer_package,
        ) = capabilities

        def __init__(
            self,
            build_repodata_subset=None,
            *args,
            **kwargs,
        ):
            return super().__init__(*args, **kwargs)

        @staticmethod
        def user_agent() -> str:
            return "test-solver/1.0"

    TestCondaSolver = plugins.types.CondaSolver(
        name="test-classic",
        backend=TestSolver,
    )

    class TestSolverPlugin:
        @plugins.hookimpl
        def conda_solvers(*args):
            yield TestCondaSolver

    monkeypatch.setenv("CONDA_REPODATA_USE_SHARDS", str(use_shards))
    monkeypatch.setenv("CONDA_EXCLUDE_NEWER", "1d")
    reset_context()

    assert plugin_manager.load_plugins(TestSolverPlugin) == 1
    solver = plugin_manager.get_solver_backend("test-classic")
    assert solver.user_agent() == "test-solver/1.0"
    assert (
        solver.supports_exclude_newer_global,
        solver.supports_exclude_newer_channel,
        solver.supports_exclude_newer_package,
    ) == capabilities
    if capabilities[0]:
        solver(prefix=str(tmp_path))
    else:
        with pytest.raises(CondaError, match="global cutoff"):
            solver(prefix=str(tmp_path))


def test_get_canonical_name_object(plugin_manager: CondaPluginManager):
    canonical_name = plugin_manager.get_canonical_name(object())
    assert re.match(r"builtins.object\[\d+\]", canonical_name), canonical_name


def test_get_canonical_name_module(plugin_manager: CondaPluginManager):
    assert plugin_manager.get_canonical_name(this_module) == __name__


def test_get_canonical_name_class(plugin_manager: CondaPluginManager):
    canonical_name = plugin_manager.get_canonical_name(VerboseSolverPlugin)
    assert canonical_name == f"{__name__}.VerboseSolverPlugin"


def test_get_canonical_name_instance(plugin_manager: CondaPluginManager):
    canonical_name = plugin_manager.get_canonical_name(VerboseSolverPlugin())
    assert re.match(
        rf"{__name__}.VerboseSolverPlugin\[\d+\]",
        canonical_name,
    )


def test_conflicting_plugin_error_names_registered_instances(
    plugin_manager: CondaPluginManager,
) -> None:
    with deprecated_import("conda.plugins.solvers"):
        from conda.plugins import solvers

    class IntruderSolver:
        hide_module = True

        def __dir__(self):
            return [name for name in super().__dir__() if name != "__module__"]

        def __getattribute__(self, name):
            if name == "__module__" and self.hide_module:
                raise AttributeError(name)
            return super().__getattribute__(name)

        @plugins.hookimpl
        def conda_solvers(self):
            yield plugins.types.CondaSolver(name="classic", backend=object)

    intruder_solver_source = re.escape(
        f"{__name__}."
        "test_conflicting_plugin_error_names_registered_instances."
        "<locals>.IntruderSolver"
    )
    plugin_manager.load_plugins(solvers)
    intruder_solver = IntruderSolver()
    plugin_manager.register(intruder_solver)

    with pytest.raises(
        PluginError,
        match=(
            r"Conflicting plugins found for `solvers`:\n\n"
            r"  - 'classic' provided by:\n"
            r"    - conda\.plugins\.solvers\n"
            rf"    - {intruder_solver_source}\[\d+\]\n\n"
            r"Multiple conda plugins are registered via the `conda_solvers` hook\. "
            r"Please make sure that you don't have any incompatible plugins installed\."
        ),
    ):
        plugin_manager.get_hook_results("solvers")


@pytest.mark.parametrize("plugin", [this_module, VerboseSolverPlugin])
def test_disable_external_plugins(plugin_manager: CondaPluginManager, plugin: object):
    """
    Run a test to ensure we can successfully disable externally registered plugins.
    """
    assert plugin_manager.load_plugins(plugin) == 1
    assert plugin_manager.get_plugins() == {plugin}
    plugin_manager.disable_external_plugins()
    if pluggy_v100 or pluggy_v150:
        assert plugin_manager.get_plugins() == set()
    else:
        assert plugin_manager.get_plugins() == {None}


def test_plugin_name() -> None:
    assert CondaPlugin("foo").name == "foo"

    # name is lowercased
    assert CondaPlugin("FOO").name == "foo"

    # spaces are stripped
    assert CondaPlugin("  foo  ").name == "foo"
    assert CondaPlugin("foo  bar").name == "foo  bar"
    assert CondaPlugin("  foo  bar  ").name == "foo  bar"


@pytest.mark.parametrize("name", [None, 42, True, False, [], {}])
def test_plugin_bad_names(name: Any) -> None:
    with pytest.raises(PluginError, match="Invalid plugin name for"):
        CondaPlugin(name)


def test_custom_plugin_name_validation(plugin_manager: CondaPluginManager) -> None:
    @dataclass
    class NoNameCondaPlugin(CondaPlugin):
        name: str | None  # type: ignore[assignment]

        def __post_init__(self):
            # do not normalize the name
            pass

    @dataclass
    class NoNamePlugin:
        name: str | None

    class SpecialPlugin:
        @plugins.hookimpl
        def conda_virtual_packages(*args):
            yield NoNameCondaPlugin(None)
            yield NoNamePlugin(None)

    plugin_manager.load_plugins(SpecialPlugin)
    with pytest.raises(
        PluginError,
        match=r"(?s)Invalid plugin names found.+NoNameCondaPlugin.+NoNamePlugin",
    ):
        plugin_manager.get_virtual_package_records()


def test_get_virtual_package_records(plugin_manager: CondaPluginManager):
    assert plugin_manager.load_plugins(DummyVirtualPackagePlugin) == 1
    assert plugin_manager.get_virtual_package_records() == (
        DummyVirtualPackage.to_virtual_package(),
    )


def test_get_solvers(plugin_manager: CondaPluginManager):
    assert plugin_manager.load_plugins(VerboseSolverPlugin) == 1
    assert plugin_manager.get_plugins() == {VerboseSolverPlugin}
    assert plugin_manager.get_solvers() == {"verbose-classic": VerboseCondaSolver}


def test_disable_plugins_by_canonical_name(plugin_manager: CondaPluginManager):
    """Plugins can be disabled by their canonical (registered) name."""
    assert plugin_manager.load_plugins(VerboseSolverPlugin) == 1
    canonical = plugin_manager.get_name(VerboseSolverPlugin)
    assert canonical is not None

    plugin_manager.disable_plugins([canonical])
    assert plugin_manager.is_blocked(canonical)


def test_disable_plugins_by_alias(plugin_manager: CondaPluginManager):
    """Plugins can be disabled via plugin_aliases (dist/entry point name)."""
    assert plugin_manager.load_plugins(VerboseSolverPlugin) == 1
    canonical = plugin_manager.get_name(VerboseSolverPlugin)
    assert canonical is not None

    plugin_manager.plugin_aliases["my-cool-plugin"] = {canonical}
    plugin_manager.disable_plugins(["my-cool-plugin"])
    assert plugin_manager.is_blocked(canonical)


@pytest.mark.parametrize(
    "name,entrypoint_selected", (("Conda_Test.Plugin", False), ("success", True))
)
def test_disable_plugins_name_precedence(
    plugin_manager: CondaPluginManager, name: str, entrypoint_selected: bool
):
    assert plugin_manager.load_entrypoints("test_plugin", "success") == 1
    plugin_manager.register(object(), name)

    plugin_manager.disable_plugins([name])

    assert plugin_manager.is_blocked("test_plugin.success") is entrypoint_selected
    assert plugin_manager.is_blocked(name) is not entrypoint_selected


@pytest.fixture()
def log_records(request):
    """Capture log records from conda.plugins.manager."""
    records: list[logging.LogRecord] = []
    handler = logging.Handler()
    handler.emit = records.append  # type: ignore[assignment]
    logger = logging.getLogger("conda.plugins.manager")
    logger.addHandler(handler)
    request.addfinalizer(lambda: logger.removeHandler(handler))
    return records


def test_disable_plugins_unknown_name(
    plugin_manager: CondaPluginManager, log_records: list[logging.LogRecord]
):
    """A warning is logged when the plugin name is not recognized."""
    plugin_manager.disable_plugins(["does-not-exist"])
    assert any("does-not-exist" in r.getMessage() for r in log_records)


def test_disable_plugins_builtin_rejected(plugin_manager: CondaPluginManager):
    """Built-in conda plugins cannot be disabled."""
    plugin_manager.plugin_aliases["sneaky"] = {"conda.plugins.subcommands"}
    with pytest.raises(PluginError, match="Built-in plugin.*cannot be disabled"):
        plugin_manager.disable_plugins(["sneaky"])


@pytest.mark.parametrize(
    "alias", ("test_plugin.success", "success", "Conda_Test.Plugin")
)
def test_disable_plugins_already_blocked(
    plugin_manager: CondaPluginManager,
    log_records: list[logging.LogRecord],
    alias: str,
):
    """Disabling an already-blocked plugin is a no-op."""
    assert plugin_manager.load_entrypoints("test_plugin", "success") == 1

    plugin_manager.disable_plugins([alias])
    plugin_manager.disable_plugins([alias])

    assert plugin_manager.is_blocked("test_plugin.success")
    assert not log_records


@pytest.mark.parametrize("name", ("SUCCESS", "OTHER_PLUGIN"))
def test_disable_plugins_names_are_exact(
    plugin_manager: CondaPluginManager,
    log_records: list[logging.LogRecord],
    name: str,
):
    assert plugin_manager.load_entrypoints("test_plugin", "success") == 1
    plugin_manager.register(object(), "other-plugin")

    plugin_manager.disable_plugins([name])

    assert plugin_manager.has_plugin("test_plugin.success")
    assert plugin_manager.has_plugin("other-plugin")
    assert any(name in record.getMessage() for record in log_records)

    with pytest.raises(PluginError, match="No registered plugin matching"):
        plugin_manager.disable_plugins([], except_plugins=[name])


def test_disable_plugins_multi_alias(plugin_manager: CondaPluginManager):
    """A dist name mapping to multiple canonical names disables all of them."""
    assert plugin_manager.load_plugins(this_module) == 1
    assert plugin_manager.load_plugins(VerboseSolverPlugin) == 1

    name_a = plugin_manager.get_name(this_module)
    name_b = plugin_manager.get_name(VerboseSolverPlugin)
    assert name_a is not None and name_b is not None

    plugin_manager.plugin_aliases["multi-pkg"] = {name_a, name_b}
    plugin_manager.disable_plugins(["multi-pkg"])
    assert plugin_manager.is_blocked(name_a)
    assert plugin_manager.is_blocked(name_b)


def test_get_session_headers(plugin_manager: CondaPluginManager):
    """
    Ensure that an empty dict is returned when no ``conda_request_headers`` plugin
    hooks have been defined.
    """
    url = urlparse("https://example.com")
    assert plugin_manager.get_session_headers(host=url.netloc) == {}


def test_get_request_headers(plugin_manager: CondaPluginManager):
    """
    Ensure that an empty dict is returned when no ``conda_request_headers`` plugin
    hooks have been defined.
    """
    url = urlparse("https://example.com")
    assert plugin_manager.get_request_headers(host=url.netloc, path=url.path) == {}


def test_formatters_hook_is_collected():
    from conda import plugins
    from conda.plugins.hookspec import CondaSpecs
    from conda.plugins.manager import CondaPluginManager
    from conda.plugins.types import CondaFormatter

    class _UpperPlugin:
        @plugins.hookimpl
        def conda_formatters(self):
            yield CondaFormatter(name="upper", formatter=lambda v: str(v).upper())

    pm = CondaPluginManager()
    pm.add_hookspecs(CondaSpecs)
    pm.register(_UpperPlugin())
    assert "upper" in pm.get_formatters()


def test_envs_list_fields_hook_is_collected():
    from conda import plugins
    from conda.plugins.hookspec import CondaSpecs
    from conda.plugins.manager import CondaPluginManager
    from conda.plugins.types import CondaEnvsListField

    class _SizeFieldPlugin:
        @plugins.hookimpl
        def conda_envs_list_fields(self):
            yield CondaEnvsListField(
                name="size",
                action=lambda prefix, row: row.get("size", 0),
            )

    pm = CondaPluginManager()
    pm.add_hookspecs(CondaSpecs)
    pm.register(_SizeFieldPlugin())
    fields = pm.get_envs_list_fields(all=True)
    assert len(fields) == 1
    assert fields[0].name == "size"
