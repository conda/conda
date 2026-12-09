# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""Collection of pytest fixtures used in conda tests."""

from __future__ import annotations

import os
import subprocess
import uuid
import warnings
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from itertools import chain
from logging import getLogger
from pathlib import Path
from shutil import copyfile
from typing import TYPE_CHECKING, Literal, TypeVar, overload

import py
import pytest

from .. import CONDA_SOURCE_ROOT
from ..auxlib.ish import dals
from ..base.constants import PACKAGE_CACHE_MAGIC_FILE, PREFIX_MAGIC_FILE
from ..base.context import context, reset_context
from ..cli.main import main_subshell
from ..common.configuration import YamlRawParameter
from ..common.serialize import json, yaml
from ..common.url import path_to_url
from ..core.package_cache_data import PackageCacheData
from ..core.subdir_data import SubdirData
from ..exceptions import CondaExitZero
from ..gateways.disk.create import TemporaryDirectory
from ..models.records import PackageRecord
from ..plugins.manager import get_plugin_manager
from .integration import PYTHON_BINARY

if TYPE_CHECKING:
    import http.server
    from collections.abc import Iterable, Iterator, Mapping
    from typing import Any

    from pytest import (
        CaptureFixture,
        ExceptionInfo,
        FixtureRequest,
        MonkeyPatch,
        TempPathFactory,
    )
    from pytest_mock import MockerFixture

    from ..common.path import PathType


log = getLogger(__name__)


TEST_CONDARC = dals(
    """
    custom_channels:
      darwin: https://some.url.somewhere/stuff
      chuck: http://another.url:8080/with/path
    custom_multichannels:
      michele:
        - https://do.it.with/passion
        - learn_from_every_thing
      steve:
        - more-downloads
    channel_settings:
      - channel: darwin
        param_one: value_one
        param_two: value_two
      - channel: "http://localhost"
        param_one: value_one
        param_two: value_two
    migrated_custom_channels:
      darwin: s3://just/cant
      chuck: file:///var/lib/repo/
    migrated_channel_aliases:
      - https://conda.anaconda.org
    channel_alias: ftp://new.url:8082
    conda-build:
      root-dir: /some/test/path
    proxy_servers:
      http: http://user:pass@corp.com:8080
      https: none
      ftp:
      sftp: ''
      ftps: false
      rsync: 'false'
    aggressive_update_packages: []
    channel_priority: false
    """
)


@pytest.fixture(autouse=True)
def suppress_resource_warning():
    """
    Suppress `Unclosed Socket Warning`

    It seems urllib3 keeps a socket open to avoid costly recreation costs.

    xref: https://github.com/kennethreitz/requests/issues/1882
    """
    warnings.filterwarnings("ignore", category=ResourceWarning)


@pytest.fixture(autouse=True)
def suppress_pytest_bencher_deprecation_warning():
    """
    Suppress `PendingDeprecationWarning: FileType is deprecated. Simply open files after parsing arguments.`

    Raised from pytest-bencher.

    xref: https://github.com/ionelmc/pytest-benchmark/issues/283
    """
    warnings.filterwarnings(
        "ignore",
        message="FileType is deprecated. Simply open files after parsing arguments.",
        category=PendingDeprecationWarning,
    )


@pytest.fixture(scope="function")
def tmpdir(tmpdir, request):
    tmpdir = TemporaryDirectory(dir=str(tmpdir))
    request.addfinalizer(tmpdir.cleanup)
    return py.path.local(tmpdir.name)


@pytest.fixture(autouse=True)
def clear_subdir_cache():
    SubdirData.clear_cached_local_channel_data()


@pytest.fixture
def clear_plugin_manager_cache() -> Iterable[None]:
    get_plugin_manager.cache_clear()
    yield
    get_plugin_manager.cache_clear()


@pytest.fixture(scope="function")
def reset_conda_context():
    """Resets the context object after each test function is run."""
    yield

    reset_context()


@pytest.fixture()
def temp_package_cache(tmp_path_factory, monkeypatch: MonkeyPatch) -> Iterator[Path]:
    """
    Used to isolate package or index cache from other tests.
    """
    pkgs_dir = tmp_path_factory.mktemp("pkgs")
    monkeypatch.setenv("CONDA_PKGS_DIRS", str(pkgs_dir))
    reset_context()
    # Cached package- and repodata-level objects still point at the old cache;
    # clear them so callers cannot observe records from the previous cache.
    PackageCacheData.clear()
    SubdirData.clear_cached_local_channel_data(exclude_file=False)
    yield pkgs_dir
    # Do not leave cache objects pointing at this test's temporary cache.
    PackageCacheData.clear()
    SubdirData.clear_cached_local_channel_data(exclude_file=False)


@pytest.fixture(
    # allow CI to set the solver backends via the CONDA_TEST_SOLVERS env var
    params=os.environ.get("CONDA_TEST_SOLVERS", "rattler,libmamba,classic").split(",")
)
def parametrized_solver_fixture(
    request: FixtureRequest,
) -> Iterable[Literal["rattler", "libmamba", "classic"]]:
    """
    A parameterized fixture that runs each test with rattler, libmamba,
    and classic. Not autouse: activate it with
    `pytestmark = pytest.mark.usefixtures("parametrized_solver_fixture")` in
    modules that need it (or CI can narrow the backends via `CONDA_TEST_SOLVERS`).

    Note that skips and xfails need to be done _inside_ the test body.
    Decorators can't be used because they are evaluated before the
    fixture has done its work!

    So, instead of:

        @pytest.mark.skipif(context.solver == "libmamba", reason="...")
        def test_foo():
            ...

    Do:

        def test_foo():
            if context.solver == "libmamba":
                pytest.skip("...")
            ...
    """
    yield from _solver_helper(request, request.param)


@pytest.fixture
def solver_classic(
    request: FixtureRequest,
) -> Iterable[Literal["classic"]]:
    yield from _solver_helper(request, "classic")


@pytest.fixture
def solver_libmamba(
    request: FixtureRequest,
) -> Iterable[Literal["libmamba"]]:
    yield from _solver_helper(request, "libmamba")


@pytest.fixture
def solver_rattler(
    request: FixtureRequest,
) -> Iterable[Literal["rattler"]]:
    yield from _solver_helper(request, "rattler")


Solver = TypeVar("Solver", Literal["libmamba"], Literal["classic"], Literal["rattler"])


def _solver_helper(
    request: FixtureRequest,
    solver: Solver,
) -> Iterable[Solver]:
    # clear cached solver backends before & after each test
    context.plugin_manager.get_cached_solver_backend.cache_clear()
    request.addfinalizer(context.plugin_manager.get_cached_solver_backend.cache_clear)

    mp = request.getfixturevalue("monkeypatch")

    mp.setenv("CONDA_SOLVER", solver)
    reset_context()
    assert context.solver == solver

    yield solver


@dataclass
class CondaCLIFixture:
    capsys: CaptureFixture | None

    @overload
    def __call__(
        self,
        *argv: PathType,
        raises: type[BaseException] | tuple[type[BaseException], ...],
    ) -> tuple[str, str, ExceptionInfo]: ...

    @overload
    def __call__(
        self,
        *argv: PathType,
    ) -> tuple[str, str, int]: ...

    def __call__(
        self,
        *argv: PathType,
        raises: type[BaseException] | tuple[type[BaseException], ...] | None = None,
    ) -> tuple[str | None, str | None, int | ExceptionInfo]:
        """Test conda CLI. Mimic what is done in `conda.cli.main.main`.

        `conda ...` == `conda_cli(...)`

        Args:
            argv: Arguments to parse.
            raises: Expected exception to intercept. If provided, the raised exception
                will be returned instead of exit code (see pytest.raises and pytest.ExceptionInfo).

        Returns:
            Command results (stdout, stderr, exit code or pytest.ExceptionInfo).
        """
        # clear output
        if self.capsys:
            self.capsys.readouterr()

        try:
            # run command
            code = None
            with pytest.raises(raises) if raises else nullcontext() as exception:
                code = main_subshell(*self._cast_args(argv))
            # capture output
            if self.capsys:
                out, err = self.capsys.readouterr()
            else:
                out = err = None

            return out, err, exception if raises else code
        finally:
            # restore to prior state even when the command raises unexpectedly
            reset_context()

    @staticmethod
    def _cast_args(argv: tuple[PathType, ...]) -> Iterable[str]:
        """Cast args to string."""
        return map(str, argv)


@pytest.fixture
def conda_cli(capsys: CaptureFixture) -> Iterator[CondaCLIFixture]:
    """A function scoped fixture returning CondaCLIFixture instance.

    Use this for any commands that are local to the current test (e.g., creating a
    conda environment only used in the test).
    """
    yield CondaCLIFixture(capsys)


@pytest.fixture(scope="session")
def session_conda_cli() -> Iterator[CondaCLIFixture]:
    """A session scoped fixture returning CondaCLIFixture instance.

    Use this for any commands that are global to the test session (e.g., creating a
    conda environment shared across tests, `conda info`, etc.).
    """
    yield CondaCLIFixture(None)


@dataclass
class PipCLIFixture:
    """Fixture for calling pip in specific conda environments."""

    @overload
    def __call__(
        self,
        *argv: PathType,
        prefix: PathType,
        raises: type[Exception] | tuple[type[Exception], ...],
    ) -> tuple[str, str, ExceptionInfo]: ...

    @overload
    def __call__(
        self,
        *argv: PathType,
        prefix: PathType,
    ) -> tuple[str, str, int]: ...

    def __call__(
        self,
        *argv: PathType,
        prefix: PathType,
        raises: type[Exception] | tuple[type[Exception], ...] | None = None,
    ) -> tuple[str | None, str | None, int | ExceptionInfo]:
        """Test pip CLI in a specific conda environment.

        `pip ...` in environment == `pip_cli(..., prefix=env_path)`

        Args:
            argv: Arguments to pass to pip.
            prefix: Path to the conda environment containing pip.
            raises: Expected exception to intercept. If provided, the raised exception
                will be returned instead of exit code (see pytest.raises and pytest.ExceptionInfo).

        Returns:
            Command results (stdout, stderr, exit code or pytest.ExceptionInfo).
        """
        # build command using python -m pip (more reliable than finding pip executable)
        prefix_path = Path(prefix)
        python_exe = prefix_path / PYTHON_BINARY
        cmd = [str(python_exe), "-m", "pip"] + [str(arg) for arg in argv]

        # run command
        with pytest.raises(raises) if raises else nullcontext() as exception:
            try:
                result = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                code = result.returncode
                stdout = result.stdout
                stderr = result.stderr
            except subprocess.CalledProcessError as e:
                code = e.returncode
                stdout = e.stdout
                stderr = e.stderr
            except FileNotFoundError:
                # python executable not found
                raise RuntimeError(
                    f"Python not found in environment {prefix_path}: {python_exe}"
                )

        return stdout, stderr, exception if raises else code


@pytest.fixture(scope="session")
def pip_cli() -> Iterator[PipCLIFixture]:
    """A session scoped fixture returning PipCLIFixture instance.

    Use this for calling pip commands in specific conda environments during tests.
    Uses `python -m pip` for reliable cross-platform execution.

    Example:
        def test_pip_install(tmp_env, pip_cli):
            with tmp_env("python=3.10", "pip") as prefix:
                stdout, stderr, code = pip_cli("install", "requests", prefix=prefix)
                assert code == 0
    """
    yield PipCLIFixture()


@dataclass
class PathFactoryFixture:
    tmp_path: Path

    def __call__(
        self,
        name: str | None = None,
        *,
        prefix: str | None = None,
        infix: str | None = None,
        suffix: str | None = None,
    ) -> Path:
        """Unique, non-existent path factory.

        Extends pytest's `tmp_path` fixture with a new unique, non-existent path for usage in cases
        where we need a temporary path that doesn't exist yet.

        Default behavior (no arguments):
           ``path_factory()`` → ``tmp_path/ab12cd34ef56`` (12-char UUID)

        Two modes of operation (mutually exclusive):

        1. Name mode: Pass a complete path name.
           ``path_factory("myfile.txt")`` → ``tmp_path/myfile.txt``

        2. Parts mode: Pass prefix/infix/suffix; unspecified parts get UUID defaults.
           ``path_factory(infix="!")`` → ``tmp_path/ab12!ef56``
           ``path_factory(suffix=".yml")`` → ``tmp_path/ab12cd34.yml``

        Args:
            name: Complete path name (mutually exclusive with prefix/infix/suffix)
            prefix: Prefix for generated name (mutually exclusive with name param)
            infix: Infix for generated name (mutually exclusive with name param)
            suffix: Suffix for generated name (mutually exclusive with name param)

        Returns:
            A new unique path
        """
        if name and (prefix or infix or suffix):
            raise ValueError(
                "name and (prefix or infix or suffix) are mutually exclusive"
            )
        elif name:
            return self.tmp_path / name
        else:
            random = uuid.uuid4().hex
            prefix = prefix or random[:4]
            infix = infix or random[4:8]
            suffix = suffix or random[8:12]
            return self.tmp_path / (prefix + infix + suffix)


@pytest.fixture
def path_factory(tmp_path: Path) -> Iterator[PathFactoryFixture]:
    """A function scoped fixture returning PathFactoryFixture instance.

    Use this to generate any number of temporary paths for the test that are unique and
    do not exist yet.
    """
    yield PathFactoryFixture(tmp_path)


@dataclass
class TmpEnvFixture:
    path_factory: PathFactoryFixture | TempPathFactory
    conda_cli: CondaCLIFixture

    def get_path(
        self,
        name: str | None = None,
        prefix: str | None = None,
        infix: str | None = None,
        suffix: str | None = None,
    ) -> Path:
        if isinstance(self.path_factory, PathFactoryFixture):
            # scope=function
            return self.path_factory(
                name=name,
                prefix=prefix,
                infix=infix,
                suffix=suffix,
            )
        else:
            # scope=session
            return self.path_factory.mktemp(
                name or ((prefix or "tmp_env-") + (infix or "") + (suffix or ""))
            )

    @contextmanager
    def __call__(
        self,
        *args: PathType,
        prefix: str | os.PathLike | None = None,
        name: str | None = None,
        path_prefix: str | None = None,
        path_infix: str | None = None,
        path_suffix: str | None = None,
        shallow: bool | None = None,
    ) -> Iterator[Path]:
        """Generate a conda environment with the provided packages.

        Path customization (mutually exclusive options):

        1. Auto-generated path (default): Unique path in tmp_path.
           ``tmp_env()`` → ``tmp_path/ab12cd34ef56`` (12-char UUID)

        2. Custom prefix: Specify exact location.
           ``tmp_env(prefix="/path/to/env")`` → ``/path/to/env``

        3. Name mode: Specify env name directly.
           ``tmp_env(name="my-test-env")`` → ``tmp_path/my-test-env``

        4. Parts mode: Customize path name generation (useful for special char testing).
           ``tmp_env(path_infix="!")`` → ``tmp_path/ab12!ef56``

        Args:
            args: Arguments to pass to conda create (e.g., packages, flags)
            prefix: Exact prefix path (mutually exclusive with name/path_* params)
            name: Env name (mutually exclusive with prefix/path_* params)
            path_prefix: Prefix for path name (mutually exclusive with prefix/name params)
            path_infix: Infix for path name (mutually exclusive with prefix/name params)
            path_suffix: Suffix for path name (mutually exclusive with prefix/name params)
            shallow: If True, create env on disk only without conda create

        Returns:
            The conda environment's prefix
        """
        if shallow and args:
            raise ValueError("shallow=True cannot be used with any arguments")

        if prefix and (name or path_prefix or path_infix or path_suffix):
            raise ValueError(
                "prefix and (name or path_prefix or path_infix or path_suffix) are mutually exclusive"
            )

        prefix = Path(
            prefix
            or self.get_path(
                name,
                path_prefix,
                path_infix,
                path_suffix,
            )
        )

        if shallow or (shallow is None and not args):
            # no arguments, just create an empty environment
            path = prefix / PREFIX_MAGIC_FILE
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        else:
            self.conda_cli(
                "create",
                f"--prefix={prefix}",
                *args,
                "--yes",
                "--quiet",
            )

        yield prefix

        # no need to remove prefix since it is in a temporary directory


@pytest.fixture
def tmp_env(
    path_factory: PathFactoryFixture,
    conda_cli: CondaCLIFixture,
) -> Iterator[TmpEnvFixture]:
    """A function scoped fixture returning TmpEnvFixture instance.

    Use this when creating a conda environment that is local to the current test.
    """
    yield TmpEnvFixture(path_factory, conda_cli)


@pytest.fixture
def empty_env(tmp_env: TmpEnvFixture) -> Path:
    """A function scoped fixture returning an empty environment.

    Use this when creating a conda environment that is empty.
    """
    with tmp_env(shallow=True) as prefix:
        return prefix


@pytest.fixture(scope="session")
def session_tmp_env(
    tmp_path_factory: TempPathFactory,
    session_conda_cli: CondaCLIFixture,
) -> Iterator[TmpEnvFixture]:
    """A session scoped fixture returning TmpEnvFixture instance.

    Use this when creating a conda environment that is shared across tests.
    """
    yield TmpEnvFixture(tmp_path_factory, session_conda_cli)


TMP_REPODATA_CHANNEL_DEFAULTS: dict[str, object] = {
    "version": "1.0",
    "build": "0",
    "build_number": 0,
    "depends": [],
    "subdir": "noarch",
}
"""Defaults for synthetic records, overridable per channel or per record."""


@dataclass
class TmpRepodataChannelFixture:
    path_factory: PathFactoryFixture

    def __call__(
        self,
        packages: Iterable[Mapping[str, Any] | PackageRecord] = (),
        *,
        subdirs: Iterable[str] | None = None,
        **record_defaults: Any,
    ) -> tuple[Path, str]:
        """Create a local channel from in-memory package metadata.

        Only ``repodata.json`` files are written, without package archives.
        Use the channel for solving and ``--dry-run`` transactions.

        Args:
            packages: Mappings (``name`` required) or ``PackageRecord`` objects.
                Record fields override channel defaults, which override
                ``TMP_REPODATA_CHANNEL_DEFAULTS``. Records in ``noarch`` also
                default to ``noarch: generic``. ``fn`` sets the repodata key and
                defaults to ``{name}-{version}-{build}.tar.bz2``.
            subdirs: Subdirs to write, in addition to those used by records.
                Defaults to ``noarch`` and the native subdir.
            **record_defaults: Defaults applied to every record in the channel.

        Returns:
            The channel path and its ``file://`` URL.
        """
        defaults = {**TMP_REPODATA_CHANNEL_DEFAULTS, **record_defaults}

        by_subdir: dict[str, dict[str, dict[str, Any]]] = {}
        for package in packages:
            if isinstance(package, PackageRecord):
                # Channel-derived fields are recomputed from the new channel URL.
                package = {
                    field: value
                    for field, value in package.dump().items()
                    if field not in ("url", "channel", "schannel", "channel_name")
                }
            record = {**defaults, **package}
            if record["subdir"] == "noarch":
                record.setdefault("noarch", "generic")
            fn = record.pop(
                "fn", f"{record['name']}-{record['version']}-{record['build']}.tar.bz2"
            )
            by_subdir.setdefault(record["subdir"], {})[fn] = record

        channel = self.path_factory()
        channel.mkdir()
        if subdirs is None:
            subdirs = ("noarch", context.subdir)
        for subdir in dict.fromkeys((*subdirs, *by_subdir)):
            records = by_subdir.get(subdir, {})
            (channel / subdir).mkdir()
            (channel / subdir / "repodata.json").write_text(
                json.dumps(
                    {
                        "info": {"subdir": subdir},
                        "packages": {
                            fn: record
                            for fn, record in records.items()
                            if fn.endswith(".tar.bz2")
                        },
                        "packages.conda": {
                            fn: record
                            for fn, record in records.items()
                            if fn.endswith(".conda")
                        },
                        "repodata_version": 1,
                    }
                )
            )

        return channel, path_to_url(str(channel))


@pytest.fixture
def tmp_repodata_channel(
    path_factory: PathFactoryFixture,
) -> Iterator[TmpRepodataChannelFixture]:
    """Return a function scoped factory for local metadata-only channels."""
    yield TmpRepodataChannelFixture(path_factory)


@dataclass
class TmpChannelFixture:
    path_factory: PathFactoryFixture
    conda_cli: CondaCLIFixture

    @contextmanager
    def __call__(self, *specs: str) -> Iterator[tuple[Path, str]]:
        # download packages
        self.conda_cli(
            "create",
            f"--prefix={self.path_factory()}",
            *specs,
            "--yes",
            "--quiet",
            "--download-only",
            raises=CondaExitZero,
        )

        pkgs_dir = Path(PackageCacheData.first_writable().pkgs_dir)
        pkgs_cache = PackageCacheData(pkgs_dir)

        channel = self.path_factory()
        subdir = channel / context.subdir
        subdir.mkdir(parents=True)
        noarch = channel / "noarch"
        noarch.mkdir(parents=True)

        noarch_packages: dict[str, dict[str, object]] = {
            "info": {"subdir": "noarch"},
            "packages": {},
            "packages.conda": {},
        }
        subdir_packages: dict[str, dict[str, object]] = {
            "info": {"subdir": subdir.name},
            "packages": {},
            "packages.conda": {},
        }
        iter_specs = list(specs)
        seen: dict[str, set[str]] = {}
        while iter_specs:
            spec = iter_specs.pop(0)

            for package_record in pkgs_cache.query(spec):
                # track which packages have already been copied to the channel
                fname = package_record["fn"]
                if fname in seen:
                    seen[fname].add(spec)
                else:
                    seen[fname] = {spec}

                # copy package to channel
                tarball = package_record.package_tarball_full_path
                if Path(tarball).is_file():
                    source = tarball
                else:
                    source = pkgs_dir / fname
                if package_record.subdir == "noarch":
                    target = noarch
                    packages = noarch_packages
                else:
                    target = subdir
                    packages = subdir_packages
                copyfile(source, target / fname)

                # add package to repodata
                key = "packages" if fname.endswith(".tar.bz2") else "packages.conda"
                packages[key][fname] = PackageRecord(
                    **{
                        field: value
                        for field, value in package_record.dump().items()
                        if field not in ("url", "channel", "schannel", "channel_name")
                    }
                )

                iter_specs.extend(package_record.depends)

        (subdir / "repodata.json").write_text(json.dumps(subdir_packages))
        (noarch / "repodata.json").write_text(json.dumps(noarch_packages))

        # ensure all packages were copied to the channel
        for spec in chain.from_iterable(seen.values()):
            assert any(PackageCacheData(pkgs_dir).query(spec))

        yield channel, path_to_url(str(channel))


@pytest.fixture
def tmp_channel(
    path_factory: PathFactoryFixture,
    conda_cli: CondaCLIFixture,
) -> Iterator[TmpChannelFixture]:
    """A function scoped fixture returning TmpChannelFixture instance."""
    yield TmpChannelFixture(path_factory, conda_cli)


@pytest.fixture(name="monkeypatch")
def context_aware_monkeypatch(monkeypatch: MonkeyPatch) -> MonkeyPatch:
    """A monkeypatch fixture that resets context after each test."""
    yield monkeypatch

    # reset context if any CONDA_ variables were set/unset
    if conda_vars := [
        name
        for obj, name, _ in monkeypatch._setitem
        if obj is os.environ and name.startswith("CONDA_")
    ]:
        log.debug(
            "monkeypatch cleanup: undo & reset context: %s", ", ".join(conda_vars)
        )
        monkeypatch.undo()
        # reload context without search paths
        reset_context([])


@pytest.fixture
def tmp_pkgs_dir(
    path_factory: PathFactoryFixture, mocker: MockerFixture
) -> Iterator[Path]:
    """A function scoped fixture returning a temporary package cache directory."""
    pkgs_dir = path_factory() / "pkgs"
    pkgs_dir.mkdir(parents=True)
    (pkgs_dir / PACKAGE_CACHE_MAGIC_FILE).touch()

    mocker.patch(
        "conda.base.context.Context.pkgs_dirs",
        new_callable=mocker.PropertyMock,
        return_value=(pkgs_dir_str := str(pkgs_dir),),
    )
    assert context.pkgs_dirs == (pkgs_dir_str,)

    yield pkgs_dir

    PackageCacheData._cache_.pop(pkgs_dir_str, None)


def add_package_cache_record(pkgs_dir: Path, record: PackageRecord) -> None:
    """Write an extracted package with ``info/index.json`` into a package cache."""
    info = pkgs_dir / f"{record.name}-{record.version}-{record.build}" / "info"
    info.mkdir(parents=True)
    for filename in ("index.json", "repodata_record.json"):
        (info / filename).write_text(json.dumps(record.dump()))


@pytest.fixture
def tmp_envs_dir(
    path_factory: PathFactoryFixture, mocker: MockerFixture
) -> Iterator[Path]:
    """A function scoped fixture returning a temporary environment directory."""
    envs_dir = path_factory() / "envs"
    envs_dir.mkdir(parents=True)

    mocker.patch(
        "conda.base.context.mockable_context_envs_dirs",
        return_value=(envs_dir_str := str(envs_dir),),
    )
    assert context.envs_dirs == (envs_dir_str,)

    yield envs_dir


@pytest.fixture(scope="session", autouse=True)
def PYTHONPATH():
    """
    We need to set this so Python loads the dev version of 'conda', usually taken
    from `conda/` in the root of the cloned repo. This root is usually the working
    directory when we run `pytest`.
    Otherwise, it will import the one installed in the base environment, which might
    have not been overwritten with `pip install -e . --no-deps`. This doesn't happen
    in other tests because they run with the equivalent of `python -m conda`. However,
    some tests directly run `conda (shell function) which calls `conda` (Python entry
    point). When a script is called this way, it bypasses the automatic "working directory
    is first on sys.path" behavior you find in `python -m` style calls. See
    https://docs.python.org/3/library/sys_path_init.html for details.
    """
    if "PYTHONPATH" in os.environ:
        yield
    else:
        with pytest.MonkeyPatch.context() as monkeypatch:
            monkeypatch.setenv("PYTHONPATH", CONDA_SOURCE_ROOT)
            yield


@pytest.fixture
def context_testdata() -> None:
    reset_context("")
    context._set_raw_data(
        {
            "testdata": YamlRawParameter.make_raw_parameters(
                "testdata", yaml.loads(TEST_CONDARC)
            )
        }
    )


# HTTP Test Server Fixtures


@dataclass
class HttpTestServerFixture:
    """Fixture providing HTTP test server for serving local files."""

    server: http.server.ThreadingHTTPServer
    host: str
    port: int
    url: str
    directory: Path

    def __post_init__(self):
        """Log server startup for debugging."""
        log.debug("HTTP test server started: %s", self.url)

    def get_url(self, path: str = "") -> str:
        """
        Get full URL for a given path on the server.

        Args:
            path: Relative path on the server (e.g., "subdir/package.tar.bz2")

        Returns:
            Full URL
        """
        path = path.lstrip("/")
        return f"{self.url}/{path}" if path else self.url


@pytest.fixture
def http_test_server(
    request: FixtureRequest,
    path_factory: PathFactoryFixture,
) -> Iterator[HttpTestServerFixture]:
    """
    Function-scoped HTTP test server for serving local files.

    This fixture starts an HTTP server on a random port and serves files
    from a directory. The server supports both IPv4 and IPv6.

    Usage without parametrize (dynamic content):
        def test_dynamic(http_test_server):
            # Server uses temporary directory automatically
            (http_test_server.directory / "file.txt").write_text("content")
            url = http_test_server.get_url("file.txt")
            response = requests.get(url)
            assert response.status_code == 200

    Usage with parametrize (pre-existing directory):
        @pytest.mark.parametrize("http_test_server", ["tests/data/mock-channel"], indirect=True)
        def test_existing(http_test_server):
            url = http_test_server.get_url("file.txt")
            response = requests.get(url)
            assert response.status_code == 200

    Use ``None`` in parametrize to mix pre-existing directories with dynamic content:
        @pytest.mark.parametrize("http_test_server", ["tests/data", None], indirect=True)

    Args:
        request: pytest fixture request object
        path_factory: path_factory fixture for creating unique temp directories

    Returns:
        HttpTestServerFixture with server, host, port, url, and directory attributes

    Raises:
        ValueError: If parametrized directory is invalid
    """
    from . import http_test_server as http_server_module

    if directory := getattr(request, "param", None):
        # Parameter was provided via @pytest.mark.parametrize
        # Validate the provided directory
        directory_path = Path(directory)
        if not directory_path.exists():
            raise ValueError(f"Directory does not exist: {directory}")
        if not directory_path.is_dir():
            raise ValueError(f"Path is not a directory: {directory}")
        directory = str(directory_path.resolve())
    else:
        # No parameter provided or explicit None - use path_factory for unique directory
        server_dir = path_factory(name="http_test_server")
        server_dir.mkdir()
        directory = str(server_dir)

    server = http_server_module.run_test_server(directory)
    host, port = server.socket.getsockname()[:2]
    url_host = f"[{host}]" if ":" in host else host
    url = f"http://{url_host}:{port}"

    fixture = HttpTestServerFixture(
        server=server,
        host=host,
        port=port,
        url=url,
        directory=Path(directory),
    )

    yield fixture

    # Cleanup: shutdown server
    server.shutdown()
