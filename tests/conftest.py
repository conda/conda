# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause

from __future__ import annotations

import logging
import os
import shutil
import sys
import sysconfig
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

import conda
from conda import plugins
from conda.base.constants import APP_NAME, KNOWN_SUBDIRS
from conda.base.context import context, reset_context
from conda.common.configuration import (
    Configuration,
    ParameterLoader,
    PrimitiveParameter,
)
from conda.core.package_cache_data import PackageCacheData
from conda.core.prefix_data import PrefixData
from conda.gateways.connection.session import CondaSession, get_session
from conda.plugins import environment_exporters
from conda.plugins.config import PluginConfig
from conda.plugins.hookspec import CondaSpecs
from conda.plugins.manager import CondaPluginManager
from conda.plugins.reporter_backends import plugins as reporter_backend_plugins
from conda.plugins.types import CondaEnvironmentExporter
from conda.testing import http_test_server
from conda.testing.helpers import CHANNEL_DIR_V1
from conda.testing.http_test_server import run_test_server

from . import PYTHON_SPEC, TEST_RECIPES_CHANNEL

if TYPE_CHECKING:
    import http.server
    from collections.abc import Iterable, Iterator

    from pytest import MonkeyPatch
    from pytest_mock import MockerFixture

    from conda.models.environment import Environment
    from conda.testing.fixtures import PipCLIFixture, TmpEnvFixture

pytest_plugins = (
    # Add testing fixtures and internal pytest plugins here
    "conda.testing.gateways.fixtures",
    "conda.testing.notices.fixtures",
    "conda.testing.fixtures",
    "tests.fixtures_package_server",
)


@pytest.hookimpl
def pytest_report_header(config: pytest.Config):
    # ensuring the expected development conda is being run
    source_root = Path(__file__).parent.parent
    expected = source_root / "conda" / "__init__.py"
    assert expected.samefile(conda.__file__)

    # shell.X hook and wrap_subprocess_call read these from CONDA_PACKAGE_ROOT
    from conda.activate import PosixActivator

    conda_sh = PosixActivator.hook_source_path
    expected_sh = source_root / "conda" / "shell" / "etc" / "profile.d" / "conda.sh"
    assert expected_sh.samefile(conda_sh)

    conda_bat = Path(conda.CONDA_PACKAGE_ROOT, "shell", "condabin", "conda.bat")
    expected_bat = source_root / "conda" / "shell" / "condabin" / "conda.bat"
    assert expected_bat.samefile(conda_bat)

    if expected_subdir := os.environ.get("CONDA_TEST_SUBDIR"):
        assert context.subdir == expected_subdir, context.subdir
        assert context._native_subdir() == expected_subdir, sysconfig.get_platform()
        prefix_data = PrefixData(sys.prefix)
        assert prefix_data.get("python").subdir == expected_subdir
        assert {record.subdir for record in prefix_data.iter_records()} <= {
            "noarch",
            expected_subdir,
        }

    lines = [
        f"Python platform: {sysconfig.get_platform()}",
        f"conda.__file__: {conda.__file__}",
        f"conda.sh: {conda_sh}",
        f"conda.bat: {conda_bat}",
        f"CONDA_EXE: {os.environ.get('CONDA_EXE')}",
        f"CONDA_BAT: {os.environ.get('CONDA_BAT')}",
    ]
    return lines


@pytest.fixture
def mock_channels(mocker: MockerFixture) -> list[str]:
    channels: list[str] = []
    mocker.patch(
        "conda.base.context.Context.channels",
        new_callable=mocker.PropertyMock,
        return_value=channels,
    )
    reset_context()
    assert context.channels is channels
    return channels


@pytest.fixture
def test_recipes_channel(mock_channels: list[str]) -> Path:
    mock_channels.append(str(TEST_RECIPES_CHANNEL))
    return TEST_RECIPES_CHANNEL


@pytest.fixture
def wheelhouse() -> Path:
    """Return the path to the directory containing pre-built wheel files used in tests."""
    return Path(__file__).parent / "data" / "wheelhouse"


@pytest.fixture
def clear_cache():
    from conda.core.subdir_data import SubdirData

    SubdirData.clear_cached_local_channel_data(exclude_file=False)


@pytest.fixture(scope="session")
def support_file_server() -> Iterable[http.server.ThreadingHTTPServer]:
    """Open a local web server to test remote support files."""
    base = Path(__file__).parents[0] / "env" / "support"
    http = http_test_server.run_test_server(str(base))
    yield http
    # shutdown is checked at a polling interval, or the daemon thread will shut
    # down when the test suite exits.
    http.shutdown()


@pytest.fixture
def support_file_server_port(
    support_file_server: http.server.ThreadingHTTPServer,
) -> int:
    return support_file_server.socket.getsockname()[1]


@pytest.fixture
def support_file_isolated(tmp_path):
    """
    Copy support files to temporary path, avoid polluting source checkout.
    """
    source = Path(__file__).parents[0] / "env" / "support"
    base = tmp_path / "support"
    if not base.exists():  # tmp_path is session scoped
        shutil.copytree(source, base)

    def inner(path):
        return base / path

    return inner


@pytest.fixture
def clear_cuda_version() -> None:
    from conda.plugins.virtual_packages import cuda

    cuda.cached_cuda_version.cache_clear()


@pytest.fixture(autouse=True)
def do_not_register_envs(monkeypatch):
    """Do not register environments created during tests"""
    monkeypatch.setenv("CONDA_REGISTER_ENVS", "false")


@pytest.fixture(autouse=True)
def do_not_notify_outdated_conda(monkeypatch):
    """Do not notify about outdated conda during tests"""
    monkeypatch.setenv("CONDA_NOTIFY_OUTDATED_CONDA", "false")


@pytest.fixture(autouse=True)
def do_not_inherit_activation_records(monkeypatch: MonkeyPatch) -> None:
    """Do not inherit conda activation state records from the environment pytest runs in"""
    for name in os.environ:
        if name.startswith("__CONDA_ENV_VARS_") or name.startswith("__CONDA_SHLVL_"):
            monkeypatch.delenv(name, raising=False)


@pytest.fixture
def plugin_manager(mocker) -> CondaPluginManager:
    pm = CondaPluginManager()
    pm.add_hookspecs(CondaSpecs)
    mocker.patch("conda.plugins.manager.get_plugin_manager", return_value=pm)
    return pm


@pytest.fixture
def plugin_manager_with_reporter_backends(plugin_manager) -> CondaPluginManager:
    """
    Returns a ``CondaPluginManager`` with default reporter backend plugins loaded
    """
    plugin_manager.load_plugins(*reporter_backend_plugins)

    return plugin_manager


class Exporters:
    @staticmethod
    def single_platform_export(env: Environment) -> str:
        return "\n".join(
            (
                "# This is a single-platform export",
                f"name: {env.name}",
                f"single-platform: {env.platform}",
                "packages:",
                *(f"- {pkg}" for pkg in env.requested_packages),
                *(f"- {pkg}" for pkg in env.explicit_packages),
                *(f"- pip::{pkg}" for pkg in env.external_packages.get("pip", [])),
            )
        )

    @staticmethod
    def multi_platform_export(envs: Iterable[Environment]) -> str:
        envs = tuple(envs)
        return "\n".join(
            (
                "# This is a multi-platform export",
                f"name: {envs[0].name}",
                "multi-platforms:",
                *(f"  - {env.platform}" for env in envs),
                "packages:",
                *(
                    f"  - {pkg}"
                    for env in envs
                    for pkg in (
                        *env.requested_packages,
                        *env.explicit_packages,
                        *(
                            f"pip::{pkg}"
                            for pkg in env.external_packages.get("pip", [])
                        ),
                    )
                ),
            )
        )

    @plugins.hookimpl
    def conda_environment_exporters(self) -> Iterable[CondaEnvironmentExporter]:
        yield CondaEnvironmentExporter(
            name="test-single-platform",
            aliases=(),
            default_filenames=(),
            export=self.single_platform_export,
            description="Test single-platform exporter",
        )
        yield CondaEnvironmentExporter(
            name="test-multi-platform",
            aliases=(),
            default_filenames=(),
            multiplatform_export=self.multi_platform_export,
            description="Test multi-platform exporter",
        )


@pytest.fixture
def plugin_manager_with_exporters(
    plugin_manager_with_reporter_backends: CondaPluginManager,
) -> CondaPluginManager:
    # Prefer entry points (conda-pycosat-solver) over deprecated conda.plugins.solvers
    # so classic is not registered twice when the external plugin is installed.
    plugin_manager_with_reporter_backends.load_plugins(
        *environment_exporters.plugins,
        Exporters(),
    )
    plugin_manager_with_reporter_backends.load_entrypoints(APP_NAME)
    return plugin_manager_with_reporter_backends


@pytest.fixture
def clear_conda_session_cache() -> Iterable[None]:
    """
    We use this to clean up the class/function cache on various things in the
    ``conda.gateways.connection.session`` module.
    """
    try:
        del CondaSession._thread_local.sessions
    except AttributeError:
        pass

    get_session.cache_clear()

    yield

    try:
        del CondaSession._thread_local.sessions
    except AttributeError:
        pass

    get_session.cache_clear()


@pytest.fixture
def clear_package_cache() -> Iterable[None]:
    PackageCacheData.clear()

    yield

    PackageCacheData.clear()


@pytest.fixture(scope="function")
def plugin_config(mocker) -> tuple[type[Configuration], str]:
    """
    Fixture to create a plugin configuration class that can be created and used in tests
    """
    app_name = "TEST_APP_NAME"

    class PluginTest(PluginConfig):
        def get_descriptions(self) -> dict[str, str]:
            return {"bar": "Test plugins.bar"}

    PluginTest.add_plugin_setting("bar", PrimitiveParameter(""))

    class MockContext(Configuration):
        foo = ParameterLoader(PrimitiveParameter(""))
        json = ParameterLoader(PrimitiveParameter(False))

        def __init__(self, *args, **kwargs):
            """
            Defines the bare minimum of context object properties to be compatible with the
            rest of conda.

            TODO: Depending on how this fixture is used, we may need to add more properties
            """
            super().__init__(**kwargs)
            self._set_env_vars(app_name)
            self.no_plugins = False
            self.log_level = logging.WARNING
            self.active_prefix = ""
            self.plugin_manager = mocker.MagicMock()
            self.repodata_fns = ["repodata.json", "current_repodata.json"]
            self.subdir = mocker.MagicMock()
            self.known_subdirs = frozenset(KNOWN_SUBDIRS)
            self.preview = ()

        @property
        def plugins(self) -> PluginConfig:
            return PluginTest(self.raw_data)

        def get_descriptions(self) -> dict[str, str]:
            return {
                "foo": "Test foo",
                "json": "Test json",
            }

    return MockContext, app_name


@pytest.fixture
def env_with_small_pip_package(
    tmp_env: TmpEnvFixture,
    wheelhouse: Path,
    pip_cli: PipCLIFixture,
) -> Path:
    """Create a temporary environment with a small pip package installed.

    Uses our small-python-package as a reliable test package that's proven to work in conda's test suite.
    """
    with tmp_env(PYTHON_SPEC, "pip") as prefix:
        # Install small-python-package wheel built in test data directory
        wheel_path = wheelhouse / "small_python_package-1.0.0-py3-none-any.whl"

        # Install using pip_cli fixture for better error handling
        pip_stdout, pip_stderr, pip_code = pip_cli("install", wheel_path, prefix=prefix)
        assert pip_code == 0, f"pip install failed: {pip_stderr}"

        # Clear prefix data cache to ensure fresh data
        PrefixData._cache_.clear()

        return prefix


@pytest.fixture
def auth_channel_server() -> Iterator[str]:
    """Serve CHANNEL_DIR_V1 and reject requests without basic auth or a /t/<token>/ prefix."""
    server = run_test_server(CHANNEL_DIR_V1, enable_auth=True)
    try:
        yield f"127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
