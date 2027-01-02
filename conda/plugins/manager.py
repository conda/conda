# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""
This module contains a subclass implementation of pluggy's
`PluginManager <https://pluggy.readthedocs.io/en/stable/api_reference.html#pluggy.PluginManager>`_.

Additionally, it contains a function we use to construct the ``PluginManager`` object and
register all plugins during conda's startup process.
"""

from __future__ import annotations

import fnmatch
import functools
import logging
import os
import sys
from collections.abc import Iterable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from importlib.metadata import PathDistribution, distributions
from inspect import getmodule, isclass, signature
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, overload

import pluggy
from packaging.metadata import InvalidMetadata, Metadata
from packaging.utils import canonicalize_name
from pluggy._manager import DistFacade

from .. import __version__
from ..auxlib import NULL
from ..base.constants import APP_NAME, DEFAULT_CONSOLE_REPORTER_BACKEND
from ..base.context import context
from ..common.io import dashlist
from ..common.iterators import groupby_to_dict
from ..deprecations import deprecated
from ..exceptions import (
    AmbiguousEnvironmentSpecPlugin,
    CondaValueError,
    EnvironmentExporterNotDetected,
    EnvironmentSpecPluginNotDetected,
    EnvironmentSpecPluginSelectionError,
    PluginError,
)
from . import (
    environment_exporters,
    environment_specifiers,
    envs_list_fields,
    package_extractors,
    post_solves,
    prefix_data_loaders,
    previews,
    reporter_backends,
    subcommands,
    virtual_packages,
)
from .config import PluginConfig
from .hookspec import CondaSpecs
from .reporter_backends import formatters
from .subcommands.doctor import health_checks
from .types import CondaErrorHint, CondaExceptionEvent

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from types import TracebackType
    from typing import Any, Literal, TypedDict, TypeVar, cast

    from pluggy import HookImpl
    from requests.auth import AuthBase

    from .. import CondaError
    from .._private.exception_guidance import GuidanceHint
    from ..common.path import PathType
    from ..core.path_actions import Action
    from ..core.solve import Solver
    from ..models.match_spec import MatchSpec
    from ..models.package_info import PackageInfo
    from ..models.records import PackageRecord, PrefixRecord
    from .types import (
        CondaAuthHandler,
        CondaEnvironmentExporter,
        CondaEnvironmentSpecifier,
        CondaEnvsListField,
        CondaExceptionObserver,
        CondaFormatter,
        CondaFormatterCallable,
        CondaHealthCheck,
        CondaPackageExtractor,
        CondaPlugin,
        CondaPluginWithAliases,
        CondaPostCommand,
        CondaPostSolve,
        CondaPostTransactionAction,
        CondaPreCommand,
        CondaPrefixDataLoader,
        CondaPrefixDataLoaderCallable,
        CondaPreSolve,
        CondaPreTransactionAction,
        CondaReporterBackend,
        CondaRequestHeader,
        CondaSetting,
        CondaSolver,
        CondaSubcommand,
        CondaVirtualPackage,
        EnvironmentFormat,
    )

    P = TypeVar("P", bound=CondaPluginWithAliases)

    class PluginInfo(TypedDict):
        name: str
        version: str
        canonical_name: str
        status: str
        hooks: list[str]

    class PluginProjectURL(TypedDict):
        label: str
        url: str

    class PluginDetails(PluginInfo):
        summary: str
        license: str
        homepage: str
        project_urls: list[PluginProjectURL]


log = logging.getLogger(__name__)

BUILTIN_PLUGIN_PREFIX = "conda.plugins."

_DEPRECATED_COMMAND_HOOK_TARGETS = frozenset(
    {
        "run",
        "activate",
        "deactivate",
        "reactivate",
        "hook",
        "mock_activate",
        "mock_deactivate",
    }
)


@dataclass
class _HookImplWrapper:
    impl: HookImpl

    def function(self, *args):
        result = self.impl.function(*args)
        if self.impl.hookwrapper or self.impl.wrapper:
            # hookwrappers/wrappers do not return plugins, return as is
            return result
        elif self._isiterable(result):
            # return a generator of the wrapped plugins
            if TYPE_CHECKING:
                result = cast("Iterable[Any]", result)
            return (self._set_impl(item, self.impl) for item in result)
        else:
            # return the wrapped plugin
            return self._set_impl(result, self.impl)

    def __getattr__(self, name):
        # delegate to the wrapped impl
        return getattr(self.impl, name)

    @staticmethod
    def _isiterable(obj):
        # check if the result is iterable and not a string, bytes, bytearray, or mapping
        return isinstance(obj, Iterable) and not isinstance(
            obj, (str, bytes, bytearray, Mapping)
        )

    @staticmethod
    def _set_impl(result, impl):
        with suppress(AttributeError, TypeError):
            setattr(result, "impl", impl)
        return result


class CondaPluginManager(pluggy.PluginManager):
    """
    The conda plugin manager to implement behavior additional to pluggy's default plugin manager.
    """

    get_cached_solver_backend: Callable[[str | None], type[Solver]]
    """Cached version of the :meth:`~conda.plugins.manager.CondaPluginManager.get_solver_backend` method."""

    get_cached_session_headers: Callable[[str], dict[str, str]]
    """Cached version of the :meth:`~conda.plugins.manager.CondaPluginManager.get_session_headers` method."""

    get_cached_request_headers: Callable[[str, str], dict[str, str]]
    """Cached version of the :meth:`~conda.plugins.manager.CondaPluginManager.get_request_headers` method."""

    get_cached_formatters: Callable[[], dict[str, CondaFormatterCallable]]
    """Cached version of the :meth:`~conda.plugins.manager.CondaPluginManager.get_formatters` method."""

    def __init__(self, *args, **kwargs):
        super().__init__(APP_NAME, *args, **kwargs)
        self.plugin_aliases: dict[str, set[str]] = {}
        self._distribution_aliases: dict[str, set[str]] = {}
        # Make the cache containers local to the instances so that the
        # reference from cache to the instance gets garbage collected with the instance
        self.get_cached_solver_backend = functools.cache(self.get_solver_backend)
        self.get_cached_session_headers = functools.cache(self.get_session_headers)
        self.get_cached_request_headers = functools.cache(self.get_request_headers)
        self.get_cached_formatters = functools.cache(self.get_formatters)

    def get_canonical_name(self, plugin: object) -> str:
        def module_name(module, fallback: str | None = None) -> str:
            if module is not None:
                return (module.__spec__ and module.__spec__.name) or module.__name__
            return fallback or "<unknown_module>"

        # Detect the fully qualified module name. Prefer `__spec__.name`
        # which is set for normally-imported modules, including editable
        # installations, and fall back to the plugin class module for instances.
        module = getmodule(plugin)

        # return the fully qualified name for modules
        if module is plugin:
            return module_name(module)

        # return the fully qualified name for classes
        elif isclass(plugin):
            return f"{module_name(module, plugin.__module__)}.{plugin.__qualname__}"

        # return the fully qualified name for instances
        else:
            plugin_class = plugin.__class__
            if module is None:
                module = getmodule(plugin_class)
            return (
                f"{module_name(module, plugin_class.__module__)}."
                f"{plugin_class.__qualname__}[{id(plugin)}]"
            )

    def get_plugin_source(self, conda_plugin: CondaPlugin) -> str | None:
        """Return a human-readable source for a registered plugin,
        or ``None`` if ``plugin`` is ``None``.
        """
        plugin = getattr(getattr(conda_plugin, "impl", None), "plugin", None)
        if plugin is None:
            return None
        for registered_plugin, dist in self.list_plugin_distinfo():
            if registered_plugin is plugin:
                version = getattr(dist, "version", "")
                return f"{dist.project_name} {version}".strip()

        return self.get_name(plugin) or self.get_canonical_name(plugin)

    def get_plugin_hook_names(self, plugin: object) -> list[str]:
        """Return short hook names implemented by a plugin."""
        hook_prefix = f"{self.project_name}_"
        hook_names: list[str] = []
        for name in dir(plugin):
            hookimpl_opts = self.parse_hookimpl_opts(plugin, name)
            if hookimpl_opts is None:
                continue

            hook_name = hookimpl_opts.get("specname") or name
            if hook_name.startswith(hook_prefix):
                hook_names.append(hook_name[len(hook_prefix) :])

        return sorted(hook_names)

    def is_conda_plugin_package(
        self,
        package: PackageInfo | PrefixRecord,
        prefix: PathType | None = None,
    ) -> bool:
        """Return whether package contents declare conda plugin entry points."""
        package_root = prefix or getattr(package, "extracted_package_dir", None)
        if not package_root:
            return False

        if prefix is not None:
            # Installed noarch Python files have been relocated into site-packages.
            paths = getattr(package, "files", ())
        elif paths_data := getattr(package, "paths_data", None):
            paths = (path_data.path for path_data in paths_data.paths)
        else:
            return False

        for package_path in paths:
            relative_path = PurePosixPath(package_path.replace("\\", "/"))
            if (
                relative_path.is_absolute()
                or relative_path.name != "entry_points.txt"
                or not any(
                    part.endswith((".dist-info", ".egg-info"))
                    for part in relative_path.parts
                )
            ):
                continue

            path = Path(package_root, *relative_path.parts)
            with suppress(OSError, UnicodeDecodeError, ValueError):
                if any(
                    entry_point.group == self.project_name
                    for entry_point in PathDistribution(path.parent).entry_points
                ):
                    return True

        return False

    def get_installed_plugins(self) -> list[PluginInfo]:
        """Return metadata for installed entry-point conda plugins."""
        installed: dict[str, PluginInfo] = {}
        for plugin, dist in self.list_plugin_distinfo():
            canonical_name = self.get_name(plugin) or self.get_canonical_name(plugin)
            if canonical_name in installed:
                continue

            installed[canonical_name] = {
                "name": dist.project_name,
                "version": dist.version,
                "canonical_name": canonical_name,
                "status": "disabled" if self.is_blocked(canonical_name) else "active",
                "hooks": self.get_plugin_hook_names(plugin),
            }

        return sorted(installed.values(), key=lambda plugin: plugin["canonical_name"])

    def get_installed_plugin_info(self, name: str) -> PluginDetails:
        """Return detailed metadata for an installed entry-point conda plugin."""
        requested_name = name.strip()
        requested_normalized_name = canonicalize_name(requested_name)

        for plugin, dist in self.list_plugin_distinfo():
            canonical_name = self.get_name(plugin) or self.get_canonical_name(plugin)

            lookup_names = {
                dist.project_name,
                canonical_name,
                canonicalize_name(dist.project_name),
                canonicalize_name(canonical_name),
            }
            if (
                requested_name not in lookup_names
                and requested_normalized_name not in lookup_names
            ):
                continue

            raw_metadata = (
                dist.read_text("METADATA")
                or dist.read_text("PKG-INFO")
                or dist.read_text("")
                or ""
            )
            metadata = Metadata.from_email(raw_metadata, validate=False)
            summary = ""
            with suppress(InvalidMetadata):
                summary = metadata.summary or ""
            project_urls = metadata.project_urls or {}
            homepage = metadata.home_page or next(
                (
                    url
                    for label, url in project_urls.items()
                    if label.casefold() in {"home-page", "homepage"}
                ),
                "",
            )

            return {
                "name": dist.project_name,
                "version": dist.version,
                "canonical_name": canonical_name,
                "status": "disabled" if self.is_blocked(canonical_name) else "active",
                "hooks": self.get_plugin_hook_names(plugin),
                "summary": summary,
                "license": metadata.license or "",
                "homepage": homepage,
                "project_urls": [
                    {"label": label, "url": url}
                    for label, url in project_urls.items()
                    if label and url
                ],
            }

        raise CondaValueError(f"No installed conda plugin found matching '{name}'.")

    def register(self, plugin, name: str | None = None) -> str | None:
        """
        Call :meth:`pluggy.PluginManager.register` and return the result or
        ignore errors raised, except ``ValueError``, which means the plugin
        had already been registered.
        """
        try:
            # register plugin but ignore ValueError since that means
            # the plugin has already been registered
            plugin_name = super().register(plugin, name=name)
            with suppress(AttributeError, TypeError):
                setattr(plugin, "plugin_name", plugin_name)
            return plugin_name
        except ValueError:
            return None
        except Exception as err:
            raise PluginError(
                f"Error while loading conda plugin: "
                f"{name or self.get_canonical_name(plugin)} ({err})"
            ) from err

    def load_plugins(self, *plugins) -> int:
        """
        Load the provided list of plugins and fail gracefully on error.
        The provided list of plugins can either be classes or modules with
        :attr:`~conda.plugins.hookimpl`.
        """
        count = 0
        for plugin in plugins:
            if self.register(plugin):
                count += 1
        return count

    def load_entrypoints(self, group: str, name: str | None = None) -> int:
        """Load modules from querying the specified setuptools ``group``.

        Args:
            group: Entry point group to load plugins.
            name: If given, loads only plugins with the given ``name``.

        Returns:
            The number of plugins loaded by this call.
        """
        count = 0
        for dist in distributions():
            for entry_point in dist.entry_points:
                # skip entry points that don't match the group/name
                if entry_point.group != group or (
                    name is not None and entry_point.name != name
                ):
                    continue

                # attempt to load plugin from entry point
                try:
                    plugin = entry_point.load()
                except Exception as err:
                    # not using exc_info=True here since the CLI loggers are
                    # set up after CLI initialization and argument parsing,
                    # meaning that it comes too late to properly render
                    # a traceback; instead we pass exc_info conditionally on
                    # context.verbosity
                    log.warning(
                        "Error while loading conda entry point: %s (%s)",
                        entry_point.name,
                        err,
                        exc_info=err if context.info else None,
                    )
                    continue

                plugin_name = self.register(plugin)
                if plugin_name:
                    # Mirror pluggy's load_setuptools_entrypoints() bookkeeping
                    # so list_plugin_distinfo() can report distributions for
                    # conda's custom entry point loader.
                    self._plugin_distinfo.append((plugin, DistFacade(dist)))
                    count += 1
                    self.plugin_aliases.setdefault(entry_point.name, set()).add(
                        plugin_name
                    )
                    if dist_name := dist.metadata.get("Name"):
                        self.plugin_aliases.setdefault(dist_name, set()).add(
                            plugin_name
                        )
                        self._distribution_aliases.setdefault(
                            canonicalize_name(dist_name), set()
                        ).add(plugin_name)
        return count

    def _hookexec(
        self,
        hook_name: str,
        methods: Sequence[HookImpl],
        kwargs: Mapping[str, object],
        firstresult: bool,
    ) -> object | list[object]:
        wrapped_methods = [_HookImplWrapper(method) for method in methods]
        if TYPE_CHECKING:
            methods = cast("Sequence[HookImpl]", wrapped_methods)
        else:
            methods = wrapped_methods
        return super()._hookexec(hook_name, methods, kwargs, firstresult)

    @overload
    def get_hook_results(
        self, name: Literal["subcommands"]
    ) -> list[CondaSubcommand]: ...

    @overload
    def get_hook_results(
        self, name: Literal["virtual_packages"]
    ) -> list[CondaVirtualPackage]: ...

    @overload
    def get_hook_results(self, name: Literal["solvers"]) -> list[CondaSolver]: ...

    @overload
    def get_hook_results(
        self, name: Literal["pre_commands"]
    ) -> list[CondaPreCommand]: ...

    @overload
    def get_hook_results(
        self, name: Literal["post_commands"]
    ) -> list[CondaPostCommand]: ...

    @overload
    def get_hook_results(
        self, name: Literal["auth_handlers"]
    ) -> list[CondaAuthHandler]: ...

    @overload
    def get_hook_results(
        self, name: Literal["health_checks"]
    ) -> list[CondaHealthCheck]: ...

    @overload
    def get_hook_results(self, name: Literal["formatters"]) -> list[CondaFormatter]: ...

    @overload
    def get_hook_results(
        self, name: Literal["envs_list_fields"]
    ) -> list[CondaEnvsListField]: ...

    @overload
    def get_hook_results(self, name: Literal["pre_solves"]) -> list[CondaPreSolve]: ...

    @overload
    def get_hook_results(
        self, name: Literal["post_solves"]
    ) -> list[CondaPostSolve]: ...

    @overload
    def get_hook_results(
        self, name: Literal["session_headers"], *, host: str
    ) -> list[CondaRequestHeader]: ...

    @overload
    def get_hook_results(
        self, name: Literal["request_headers"], *, host: str, path: str
    ) -> list[CondaRequestHeader]: ...

    @overload
    def get_hook_results(self, name: Literal["settings"]) -> list[CondaSetting]: ...

    @overload
    def get_hook_results(
        self, name: Literal["reporter_backends"]
    ) -> list[CondaReporterBackend]: ...

    @overload
    def get_hook_results(
        self, name: Literal["pre_transaction_actions"]
    ) -> list[CondaPreTransactionAction]: ...

    @overload
    def get_hook_results(
        self, name: Literal["post_transaction_actions"]
    ) -> list[CondaPostTransactionAction]: ...

    @overload
    def get_hook_results(
        self, name: Literal["prefix_data_loaders"]
    ) -> list[CondaPrefixDataLoader]: ...

    @overload
    def get_hook_results(
        self, name: Literal["environment_specifiers"]
    ) -> list[CondaEnvironmentSpecifier]: ...

    @overload
    def get_hook_results(
        self, name: Literal["package_extractors"]
    ) -> list[CondaPackageExtractor]: ...

    @overload
    def get_hook_results(
        self, name: Literal["environment_exporters"]
    ) -> list[CondaEnvironmentExporter]: ...

    @overload
    def get_hook_results(
        self, name: Literal["exception_observers"]
    ) -> list[CondaExceptionObserver]: ...

    def get_hook_results(self, name, **kwargs):
        """
        Return results of the plugin hooks with the given name and
        raise an error if there is a conflict.
        """
        specname = f"{self.project_name}_{name}"  # e.g. conda_solvers
        hook = getattr(self.hook, specname, None)
        if hook is None:
            raise PluginError(f"Could not find requested `{name}` plugins")

        plugins = [plugin for plugins in hook(**kwargs) for plugin in plugins]

        # Validate plugin names since plugins may not properly inherit from CondaPlugin
        invalid = [
            plugin
            for plugin in plugins
            if not hasattr(plugin, "name")
            or not isinstance(plugin.name, str)
            or plugin.name != plugin.name.lower().strip()
        ]
        if invalid:
            plugin_names = (
                f"{repr(plugin)} ({self.get_plugin_source(plugin)})"
                for plugin in invalid
            )
            raise PluginError(
                f"Invalid plugin names found for `{name}`:\n"
                f"{dashlist(plugin_names)}\n"
                f"\n"
                f"Please report this issue to the plugin author(s)."
            )

        conflict_groups = {
            plugin_name: sorted(
                source
                for plugin in conflicting
                if (source := self.get_plugin_source(plugin)) is not None
            )
            for plugin_name, conflicting in sorted(
                groupby_to_dict(lambda plugin: plugin.name, plugins).items()
            )
            if len(conflicting) > 1
        }
        if conflict_groups:
            lines = []
            for conflict_name, conflicting in conflict_groups.items():
                providers = dashlist(conflicting, indent=4)
                lines.append(f"{conflict_name!r} provided by:{providers}")
            raise PluginError(
                f"Conflicting plugins found for `{name}`:\n"
                f"{dashlist(lines)}\n"
                f"\n"
                f"Multiple conda plugins are registered via the `{specname}` hook. "
                f"Please make sure that you don't have any incompatible plugins installed."
            )

        if name in {"pre_commands", "post_commands"}:
            for plugin in plugins:
                # Older anaconda-anon-usage releases only implement __contains__.
                if commands := {
                    command
                    for command in _DEPRECATED_COMMAND_HOOK_TARGETS
                    if command in plugin.run_for
                }:
                    deprecated.topic(
                        "27.3",
                        "27.9",
                        topic=(
                            f"Support for `{specname}` hook {plugin.name!r} on built-in "
                            f"or shell commands {', '.join(sorted(commands))} in `run_for`"
                        ),
                        addendum="Hooks for plugin subcommands with these names remain supported.",
                    )

        return sorted(plugins, key=lambda plugin: plugin.name)

    def get_solvers(self) -> dict[str, CondaSolver]:
        """Return a mapping from solver name to solver class."""
        return {
            solver_plugin.name: solver_plugin
            for solver_plugin in self.get_hook_results("solvers")
        }

    def get_solver_backend(self, name: str | None = None) -> type[Solver]:
        """
        Get the solver backend with the given name (or fall back to the
        name provided in the context).

        See ``context.solver`` for more details.

        Please use the cached version of this method called
        :meth:`get_cached_solver_backend` for high-throughput code paths
        which is set up as a instance-specific LRU cache.
        """
        # Some light data validation in case name isn't given.
        name = (name or context.solver).lower().strip()

        solvers_mapping = self.get_solvers()

        # Look up the solver mapping and fail loudly if it can't
        # find the requested solver.
        solver_plugin = solvers_mapping.get(name, None)
        if solver_plugin is None:
            raise CondaValueError(
                f"You have chosen a non-default solver backend ({name}) "
                f"but it was not recognized. Choose one of: "
                f"{', '.join(solvers_mapping)}"
            )

        if (
            context.repodata_use_shards
            and "build_repodata_subset"
            in signature(solver_plugin.backend.__init__).parameters
        ):
            from ..gateways.shards import build_repodata_subset

            new_init = functools.partialmethod(
                solver_plugin.backend.__init__,
                build_repodata_subset=build_repodata_subset,
            )
            return type(
                f"Partial{solver_plugin.backend.__name__}",
                (solver_plugin.backend,),
                {
                    "__init__": new_init,
                    "supports_exclude_newer_global": (
                        solver_plugin.backend.supports_exclude_newer_global
                    ),
                    "supports_exclude_newer_channel": (
                        solver_plugin.backend.supports_exclude_newer_channel
                    ),
                    "supports_exclude_newer_package": (
                        solver_plugin.backend.supports_exclude_newer_package
                    ),
                },
            )

        return solver_plugin.backend

    def get_auth_handler(self, name: str) -> type[AuthBase] | None:
        """
        Get the auth handler with the given name or None
        """
        name = name.lower().strip()
        auth_handlers = self.get_hook_results("auth_handlers")
        matches = [item for item in auth_handlers if item.name == name]

        if len(matches) > 0:
            return matches[0].handler
        return None

    def get_settings(self) -> dict[str, CondaSetting]:
        """
        Return a mapping of plugin setting name to CondaSetting objects.

        This method intentionally overwrites any duplicates that may be present
        """
        return {
            config_param.name: config_param
            for config_param in self.get_hook_results("settings")
        }

    def invoke_pre_commands(self, command: str) -> None:
        """
        Invokes ``CondaPreCommand.action`` functions registered with ``conda_pre_commands``.

        Args:
            command: name of the command that is currently being invoked
        """
        for hook in self.get_hook_results("pre_commands"):
            if command in hook.run_for:
                hook.action(command)

    def invoke_post_commands(self, command: str) -> None:
        """
        Invokes ``CondaPostCommand.action`` functions registered with ``conda_post_commands``.

        Args:
            command: name of the command that is currently being invoked
        """
        for hook in self.get_hook_results("post_commands"):
            if command in hook.run_for:
                hook.action(command)

    def invoke_exception_observers(
        self,
        exc_val: BaseException,
        exc_tb: TracebackType,
    ) -> None:
        """
        Invokes ``CondaExceptionObserver.hook`` functions registered with
        ``conda_exception_observers``.

        Observers are purely observational (following CPython's ``sys.excepthook``
        model) and cannot suppress, modify, or redirect the exception. Return
        values are ignored.

        Any exception raised by an observer is caught at the ``BaseException``
        level and logged -- a buggy plugin raising ``SystemExit`` or
        ``KeyboardInterrupt`` cannot kill conda's error reporting.

        Args:
            exc_val: the exception instance being handled
            exc_tb: the associated traceback
        """
        try:
            observers = self.get_hook_results("exception_observers")
            if not observers:
                return

            exc_mro_names = frozenset(cls.__name__ for cls in type(exc_val).__mro__)

            if all(
                observer.watch_for.isdisjoint(exc_mro_names) for observer in observers
            ):
                return

            if isinstance(exc_val, SystemExit):
                return_code = exc_val.code
            else:
                return_code = getattr(exc_val, "return_code", 1)

            try:
                from ..models.channel import Channel

                event = CondaExceptionEvent(
                    exc_type=type(exc_val),
                    exc_value=exc_val,
                    exc_traceback=exc_tb,
                    argv=tuple(sys.argv),
                    conda_version=__version__,
                    return_code=return_code,
                    active_prefix=context.active_prefix,
                    target_prefix=str(context.target_prefix),
                    channels=tuple(
                        Channel.from_value(c).canonical_name for c in context.channels
                    ),
                    subdir=context.subdir,
                    offline=context.offline,
                    dry_run=context.dry_run,
                    quiet=context.quiet,
                    json=context.json,
                )
            except BaseException:
                event = CondaExceptionEvent(
                    exc_type=type(exc_val),
                    exc_value=exc_val,
                    exc_traceback=exc_tb,
                )

            for observer in observers:
                if observer.watch_for.isdisjoint(exc_mro_names):
                    continue
                try:
                    observer.hook(event)
                except BaseException:
                    log.debug(
                        "Exception observer plugin %r failed",
                        observer.name,
                        exc_info=True,
                    )

            # Break reference cycles between traceback and frame locals promptly
            # (same reason CPython warns against storing exc_value/exc_traceback).
            del event, exc_tb
        except BaseException:
            log.debug("invoke_exception_observers failed", exc_info=True)

    def disable_external_plugins(self, *, except_plugins: Iterable[str] = ()) -> None:
        """Disable external plugins except those explicitly selected."""
        self.disable_plugins(
            (
                name
                for name, _ in self.list_name_plugin()
                if not name.startswith(BUILTIN_PLUGIN_PREFIX)
            ),
            except_plugins=except_plugins,
        )

    def disable_plugins(
        self, names: Iterable[str], *, except_plugins: Iterable[str] = ()
    ) -> None:
        """Disable specific plugins by name.

        Accepts canonical names (e.g. ``conda_self.plugin``),
        distribution names (e.g. ``conda-self``), or entry point names.
        Raises :class:`PluginError` for built-in plugins and logs a warning
        for unrecognized names. Explicit exceptions take precedence and must
        match registered plugins.
        """
        enabled = set()
        for target in except_plugins:
            canonical_names = self._resolve_plugin_names(target)
            if not canonical_names or any(
                not self.has_plugin(canonical) for canonical in canonical_names
            ):
                raise PluginError(
                    f"No registered plugin matching '{target}' found to enable. "
                    "Make sure it is installed and loads successfully."
                )
            enabled.update(canonical_names)

        for target in names:
            canonical_names = self._resolve_plugin_names(target)
            for canonical in canonical_names:
                if canonical.startswith(BUILTIN_PLUGIN_PREFIX):
                    raise PluginError(
                        f"Built-in plugin '{canonical}' cannot be disabled."
                    )
                if canonical in enabled or self.is_blocked(canonical):
                    continue
                if self.has_plugin(canonical):
                    self.set_blocked(canonical)
                else:
                    log.warning(
                        "No registered plugin matching '%s' found to disable.",
                        target,
                    )

    def _resolve_plugin_names(self, target: str) -> set[str]:
        if target in self.plugin_aliases:
            return self.plugin_aliases[target]
        if self.has_plugin(target) or self.is_blocked(target):
            return {target}
        return self._distribution_aliases.get(canonicalize_name(target), {target})

    def get_subcommands(self) -> dict[str, CondaSubcommand]:
        return {
            subcommand.name: subcommand
            for subcommand in self.get_hook_results("subcommands")
        }

    def get_health_checks(self) -> dict[str, CondaHealthCheck]:
        """Return a mapping of health check name to health check."""
        return {check.name: check for check in self.get_hook_results("health_checks")}

    def get_formatters(self) -> dict[str, CondaFormatterCallable]:
        """
        Return a mapping of formatter name to formatter callable.

        Please use the cached version of this method called
        :meth:`get_cached_formatters` for high-throughput code paths
        which is set up as a instance-specific LRU cache.
        """
        return {f.name: f.formatter for f in self.get_hook_results("formatters")}

    def get_envs_list_fields(
        self,
        requested: Iterable[str] | bool = True,
    ) -> dict[str, CondaEnvsListField]:
        """
        Return a mapping of requested envs list field name to field.

        ``requested`` is ``True`` for every registered field, an iterable of
        field names for just those fields, or falsy for no fields at all,
        so nothing is implicitly included.
        """
        fields = self.get_hook_results("envs_list_fields")
        if requested is True:
            return {field.name: field for field in fields}
        if not requested:
            return {}
        names = set(requested)
        return {field.name: field for field in fields if field.name in names}

    def get_reporter_backends(self) -> tuple[CondaReporterBackend, ...]:
        return tuple(self.get_hook_results("reporter_backends"))

    def get_reporter_backend(self, name: str) -> CondaReporterBackend:
        """
        Attempts to find a reporter backend while providing a fallback option if it is
        not found.

        This method must return a valid ``CondaReporterBackend`` object or else it will
        raise an exception.
        """
        reporter_backends_map = {
            reporter_backend.name: reporter_backend
            for reporter_backend in self.get_reporter_backends()
        }
        reporter_backend = reporter_backends_map.get(name, None)
        if reporter_backend is None:
            log.warning(
                'Unable to find reporter backend: "%s"; falling back to using "%s"',
                name,
                DEFAULT_CONSOLE_REPORTER_BACKEND,
            )
            return reporter_backends_map.get(DEFAULT_CONSOLE_REPORTER_BACKEND)
        else:
            return reporter_backend

    def get_virtual_package_records(self) -> tuple[PackageRecord, ...]:
        return tuple(
            virtual_package
            for hook in self.get_hook_results("virtual_packages")
            if (virtual_package := hook.to_virtual_package()) is not NULL
        )

    def get_session_headers(self, host: str) -> dict[str, str]:
        return {
            hook.name: hook.value
            for hook in self.get_hook_results("session_headers", host=host)
        }

    def get_request_headers(self, host: str, path: str) -> dict[str, str]:
        return {
            hook.name: hook.value
            for hook in self.get_hook_results("request_headers", host=host, path=path)
        }

    def get_error_hints(self, error: CondaError) -> tuple[GuidanceHint, ...]:
        """
        Return plugin-provided guidance hints for a conda error.

        Each hook implementation is invoked independently so a faulty plugin
        cannot prevent other plugins from contributing hints during error
        rendering. Implementations are invoked in deterministic plugin-name
        order, while preserving the hint order yielded by each plugin.
        """
        hook = self.hook.conda_error_hints
        hints = []
        for hookimpl in sorted(
            hook.get_hookimpls(),
            key=lambda hookimpl: str(hookimpl.plugin_name),
        ):
            if hookimpl.hookwrapper or hookimpl.wrapper:
                log.debug(
                    "Skipping wrapper implementation for `conda_error_hints`: %r",
                    hookimpl.plugin_name,
                )
                continue

            try:
                kwargs = {"error": error} if "error" in hookimpl.argnames else {}
                hook_result = hookimpl.function(**kwargs)
                if hook_result is None:
                    continue
                for hint in hook_result:
                    if isinstance(hint, CondaErrorHint):
                        hints.append(hint)
                    else:
                        log.debug(
                            "Invalid error hint from plugin %r: expected "
                            "CondaErrorHint, got %s",
                            hookimpl.plugin_name,
                            type(hint).__name__,
                        )
            except BaseException:
                log.debug(
                    "Error hints plugin %r failed",
                    hookimpl.plugin_name,
                    exc_info=True,
                )
        return tuple(hints)

    def get_prefix_data_loaders(self) -> Iterable[CondaPrefixDataLoaderCallable]:
        for hook in self.get_hook_results("prefix_data_loaders"):
            yield hook.loader

    def invoke_pre_solves(
        self,
        specs_to_add: frozenset[MatchSpec],
        specs_to_remove: frozenset[MatchSpec],
    ) -> None:
        """
        Invokes ``CondaPreSolve.action`` functions registered with ``conda_pre_solves``.

        Args:
            specs_to_add:
            specs_to_remove:
        """
        for hook in self.get_hook_results("pre_solves"):
            hook.action(specs_to_add, specs_to_remove)

    def invoke_post_solves(
        self,
        repodata_fn: str,
        unlink_precs: tuple[PackageRecord, ...],
        link_precs: tuple[PackageRecord, ...],
    ) -> None:
        """
        Invokes ``CondaPostSolve.action`` functions registered with ``conda_post_solves``.

        Args:
            repodata_fn:
            unlink_precs:
            link_precs:
        """
        for hook in self.get_hook_results("post_solves"):
            hook.action(repodata_fn, unlink_precs, link_precs)

    def load_settings(self) -> None:
        """
        Iterates through all registered settings and adds them to the
        :class:`conda.common.configuration.PluginConfig` class.
        """
        for name, setting in self.get_settings().items():
            PluginConfig.add_plugin_setting(name, setting.parameter, setting.aliases)

    def get_config(self, data) -> PluginConfig:
        """
        Retrieve the configuration for the plugin.

        Returns:
            PluginConfig: The configuration object for the plugin, initialized with raw data from the context.
        """
        return PluginConfig(data)

    def get_environment_specifiers(
        self, *, supports_detection: bool | None = None, with_aliases: bool = True
    ) -> dict[str, CondaEnvironmentSpecifier]:
        """
        Returns a mapping from environment specifier name to environment specifier.

        Args:
            supports_detection: ternary value that returns either everything, only supporting
                                detection or not supporting detection.
            with_aliases: whether to include aliased values of environment specifiers.
        """
        if supports_detection is None:
            env_spec_hooks = [
                h for h in self.get_hook_results("environment_specifiers")
            ]
        else:
            env_spec_hooks = [
                h
                for h in self.get_hook_results("environment_specifiers")
                if h.environment_spec.detection_supported == supports_detection
            ]

        if not with_aliases:
            return {hook.name: hook for hook in env_spec_hooks}

        try:
            return self._get_name_and_alias_mapping(env_spec_hooks)
        except PluginError as err:
            raise PluginError(
                f"Plugin name conflicts detected in environment specifiers.\n{err}"
            )

    def _get_name_and_alias_mapping(self, plugins: Iterable[P]) -> dict[str, P]:
        """
        Get a mapping from plugin names (including aliases) to plugin.

        Args:
            plugins: Plugins that expose a ``name`` and ``aliases``.

        Returns:
            Mapping from each canonical name and alias to the corresponding plugin.

        Raises:
            PluginError: If multiple plugins use the same name or alias.
        """
        mapping: dict[str, P] = {}
        conflicts = {}  # format_name -> set of plugin names

        for plugin in plugins:
            for format_name in (plugin.name, *plugin.aliases):
                if format_name in mapping:
                    if format_name not in conflicts:
                        conflicts[format_name] = {mapping[format_name].name}
                    conflicts[format_name].add(plugin.name)
                else:
                    mapping[format_name] = plugin

        if conflicts:
            conflict_details = []
            for format_name, plugin_names in sorted(conflicts.items()):
                plugins_str = ", ".join(sorted(plugin_names))
                conflict_details.append(
                    f"'{format_name}' name or alias used by plugins: {plugins_str}"
                )

            raise PluginError(
                f"Multiple plugins cannot use the same name or alias:"
                f"{dashlist(conflict_details)}\n"
            )

        return mapping

    def get_environment_specifier_by_name(
        self,
        source: str,
        name: str,
    ) -> CondaEnvironmentSpecifier:
        """Get an environment specifier plugin by name

        Args:
            source: full path to the environment spec file/source
            name: name of the environment plugin to load

        Returns:
            An environment specifier plugin that matches the provided plugin name, or can handle the provided file

        Raises:
            CondaValueError: if the requested plugin is not available.
            PluginError: if the requested plugin is unable to handle the provided file.
        """
        name = name.lower().strip()
        plugins = self.get_environment_specifiers()

        try:
            plugin = plugins[name]
        except KeyError:
            raise EnvironmentSpecPluginSelectionError(
                msg=(
                    f"You have chosen an unrecognized environment "
                    f"specifier type ({name}). Please choose one "
                    "of the available formats."
                ),
                plugin_specs=self.get_hook_results("environment_specifiers"),
            )
        else:
            # Try to load the plugin and check if it can handle the environment spec
            try:
                if plugin.environment_spec(source).can_handle():
                    return plugin
            except Exception as e:
                raise EnvironmentSpecPluginSelectionError(
                    msg=(
                        f"Could not parse '{source}' as '{name}'. Check "
                        "that the file contents match the expected format. "
                        f"Errors reported from '{name}':\n\n"
                        f"    ->  {type(e).__name__}: {str(e)}\n"
                    ),
                    plugin_specs=self.get_hook_results("environment_specifiers"),
                )
            else:
                # If the plugin was not able to handle the environment spec, raise an error
                raise PluginError(
                    f"Requested plugin '{name}' is unable to handle environment spec '{source}'"
                )

    def _detect_filename_env_spec(
        self,
        source: str,
        basename: str,
        hooks: dict[str, CondaEnvironmentSpecifier],
    ) -> list[CondaEnvironmentSpecifier]:
        """Detect environment specifier by filename pattern matching.

        Args:
            basename: basename of the source file
            hooks: mapping of environment specifier plugins

        Returns:
            List of matching plugins, or None if no filename matches
        """
        found = [
            hook
            for hook_name, hook in hooks.items()
            if hook.default_filenames
            and any(
                fnmatch.fnmatch(basename, pattern) for pattern in hook.default_filenames
            )
        ]

        if len(found) > 1:
            # Versions of a format can share a filename, so check the contents
            found = (
                self._detect_content_env_spec(source, {h.name: h for h in found})
                or found
            )

        if len(found) > 1:
            raise AmbiguousEnvironmentSpecPlugin(
                msg=f"File '{source}' matches the default filename pattern for multiple formats.",
                plugins=found,
            )

        if len(found) == 1:
            try:
                if found[0].environment_spec(source).can_handle():
                    return found
            except Exception as e:
                raise PluginError(
                    f"Failed to parse environment specification from file: {e}"
                ) from e

        return found

    @staticmethod
    def _detect_content_env_spec(
        source: str,
        hooks: dict[str, CondaEnvironmentSpecifier],
    ) -> list[CondaEnvironmentSpecifier]:
        """Detect environment specifier by content-based autodetection.

        Args:
            source: full path to the environment spec file or source
            hooks: mapping of environment specifier plugins

        Returns:
            Tuple of (found plugins, autodetect disabled plugin names)
        """
        found = []

        for hook_name, hook in hooks.items():
            log.debug("EnvironmentSpec hook: checking %s", hook_name)
            try:
                if hook.environment_spec(source).can_handle():
                    log.debug(
                        "EnvironmentSpec hook: %s can be %s",
                        source,
                        hook_name,
                    )
                    found.append(hook)
            except Exception:
                pass

        return found

    def detect_environment_specifier(self, source: str) -> CondaEnvironmentSpecifier:
        """Detect the environment specifier plugin for a given spec source

        Uses two-phase detection:
        1. Filename-based filtering using fnmatch patterns
        2. Fallback to content-based autodetection (can_handle())

        Raises PluginError if more than one environment_spec plugin is found to be able to handle the file.
        Raises EnvironmentSpecPluginNotDetected if no plugins were found.

        Args:
            source: full path to the environment spec file or source

        Returns:
            An environment specifier plugin that can handle the provided file
        """
        hooks = self.get_environment_specifiers(
            supports_detection=True, with_aliases=False
        )
        basename = os.path.basename(source)

        # Filename detection
        found = self._detect_filename_env_spec(source, basename, hooks)

        if len(found) == 0:
            # Filename matching didn't find anything; try content based detection
            found = self._detect_content_env_spec(source, hooks)

            if len(found) > 1:
                raise AmbiguousEnvironmentSpecPlugin(
                    msg=f"File '{source}' can be handled by multiple formats.",
                    plugins=found,
                )

        if len(found) == 1:
            return found[0]

        raise EnvironmentSpecPluginNotDetected(
            plugin_specs=self.get_hook_results("environment_specifiers")
        )

    def get_environment_specifier(
        self,
        source: str,
        name: str | None = None,
    ) -> CondaEnvironmentSpecifier:
        """Get the environment specifier plugin for a given spec source, or given a plugin name.
        Raises PluginError if more than one environment_spec plugin is found to be able to handle the file.
        Raises EnvironmentSpecPluginNotDetected if no plugins were found.
        Raises CondaValueError if the requested plugin is not available.

        Args:
            source: full path to the environment spec file/source
            name: name of the environment plugin to load

        Returns:
            An environment specifier plugin that matches the provided plugin name, or can handle the provided file
        """
        if not name:
            return self.detect_environment_specifier(source)
        else:
            return self.get_environment_specifier_by_name(source=source, name=name)

    def get_environment_specifiers_grouped(
        self,
    ) -> dict[EnvironmentFormat, list[CondaEnvironmentSpecifier]]:
        """Group environment specifiers by :class:`~conda.plugins.types.EnvironmentFormat`."""
        return groupby_to_dict(
            lambda plugin: plugin.environment_format,
            self.get_hook_results("environment_specifiers"),
        )

    def get_environment_exporters(self) -> Iterable[CondaEnvironmentExporter]:
        """
        Yields all detected environment exporters.
        """
        yield from self.get_hook_results("environment_exporters")

    def get_exporter_format_mapping(self) -> dict[str, CondaEnvironmentExporter]:
        """
        Get a mapping from format names (including aliases) to environment exporters.

        Returns:
            Dict mapping format name to CondaEnvironmentExporter

        Raises:
            PluginError: If multiple exporters use the same format name or alias
        """
        try:
            return self._get_name_and_alias_mapping(self.get_environment_exporters())
        except PluginError as err:
            raise PluginError(
                f"Format name conflicts detected in environment exporters.\n{err}"
            )

    def detect_environment_exporter(self, filename: str) -> CondaEnvironmentExporter:
        """
        Detect an environment exporter based on filename matching against default_filenames.

        Uses fnmatch pattern matching for flexible filename patterns (e.g., *.conda-lock.yml).

        Args:
            filename: Filename to find an exporter for (basename is used for detection)

        Returns:
            CondaEnvironmentExporter that supports the filename

        Raises:
            EnvironmentExporterNotDetected: If no exporter supports the filename
            PluginError: If multiple exporters claim to support the same filename
        """
        # Extract just the basename for matching
        basename = os.path.basename(filename)

        matches = []
        for exporter_config in self.get_environment_exporters():
            # Check if basename matches any of the default filename patterns
            if any(
                fnmatch.fnmatch(basename, pattern)
                for pattern in exporter_config.default_filenames
            ):
                matches.append(exporter_config)

        if not matches:
            raise EnvironmentExporterNotDetected(
                filename=basename,
                exporters=self.get_environment_exporters(),
            )
        elif len(matches) > 1:
            raise PluginError(
                f"Multiple environment exporters found that can handle filename '{basename}':"
                f"{dashlist([match.name for match in matches])}\n"
                f"\n"
                f"Please make sure that you don't have any conflicting exporter plugins installed."
            )
        return matches[0]

    def get_environment_exporter_by_format(
        self, format_name: str
    ) -> CondaEnvironmentExporter:
        """
        Get an environment exporter based on the format name.

        Args:
            format_name: Format name to find an exporter for (e.g., 'yaml', 'json', 'environment-yaml')

        Returns:
            CondaEnvironmentExporter that supports the format

        Raises:
            CondaValueError: If no exporter is found for the given format
        """
        format_mapping = self.get_exporter_format_mapping()
        exporter = format_mapping.get(format_name)

        if exporter is None:
            raise CondaValueError(
                f"Unknown export format '{format_name}'. "
                f"Available formats:{dashlist(sorted(format_mapping.keys()))}"
            )

        return exporter

    def get_environment_exporters_grouped(
        self,
    ) -> dict[EnvironmentFormat, list[CondaEnvironmentExporter]]:
        """Group environment exporters by :class:`~conda.plugins.types.EnvironmentFormat`."""
        return groupby_to_dict(
            lambda plugin: plugin.environment_format,
            self.get_environment_exporters(),
        )

    def get_pre_transaction_actions(
        self,
        transaction_context: dict[str, str] | None = None,
        target_prefix: str | None = None,
        unlink_precs: Iterable[PackageRecord] | None = None,
        link_precs: Iterable[PackageRecord] | None = None,
        remove_specs: Iterable[MatchSpec] | None = None,
        update_specs: Iterable[MatchSpec] | None = None,
        neutered_specs: Iterable[MatchSpec] | None = None,
    ) -> list[Action]:
        """Get the plugin-defined pre-transaction actions.

        Args:
            transaction_context: Mapping between target prefixes and PrefixActionGroup
                instances
            target_prefix: Target prefix for the action
            unlink_precs: Package records to be unlinked
            link_precs: Package records to link
            remove_specs: Specs to be removed
            update_specs: Specs to be updated
            neutered_specs: Specs to be neutered

        Returns:
            The plugin-defined pre-transaction actions
        """
        return [
            hook.action(
                transaction_context,
                target_prefix,
                unlink_precs,
                link_precs,
                remove_specs,
                update_specs,
                neutered_specs,
            )
            for hook in self.get_hook_results("pre_transaction_actions")
        ]

    def get_post_transaction_actions(
        self,
        transaction_context: dict[str, str] | None = None,
        target_prefix: str | None = None,
        unlink_precs: Iterable[PackageRecord] | None = None,
        link_precs: Iterable[PackageRecord] | None = None,
        remove_specs: Iterable[MatchSpec] | None = None,
        update_specs: Iterable[MatchSpec] | None = None,
        neutered_specs: Iterable[MatchSpec] | None = None,
    ) -> list[Action]:
        """Get the plugin-defined post-transaction actions.

        Args:
            transaction_context: Mapping between target prefixes and PrefixActionGroup
                instances
            target_prefix: Target prefix for the action
            unlink_precs: Package records to be unlinked
            link_precs: Package records to link
            remove_specs: Specs to be removed
            update_specs: Specs to be updated
            neutered_specs: Specs to be neutered

        Returns:
            The plugin-defined post-transaction actions
        """
        return [
            hook.action(
                transaction_context,
                target_prefix,
                unlink_precs,
                link_precs,
                remove_specs,
                update_specs,
                neutered_specs,
            )
            for hook in self.get_hook_results("post_transaction_actions")
        ]

    def get_package_extractors(self) -> dict[str, CondaPackageExtractor]:
        """
        Return a mapping from file extension to package extractor plugin.

        Extensions are lowercased for case-insensitive matching.

        Returns:
            Dictionary mapping lowercased extensions (e.g., ``".conda"``) to their
            :class:`~conda.plugins.types.CondaPackageExtractor` plugins.
        """
        return {
            extension.lower(): hook
            for hook in self.get_hook_results("package_extractors")
            for extension in hook.extensions
        }

    def get_package_extractor(
        self,
        source_full_path: PathType,
    ) -> CondaPackageExtractor:
        """
        Get the package extractor plugin for a given package path.

        Searches through registered package extractor plugins to find one that
        handles the file extension of the provided package path.

        Args:
            source_full_path: Full path to the package archive file.

        Returns:
            The matching :class:`~conda.plugins.types.CondaPackageExtractor` plugin.

        Raises:
            PluginError: If no registered extractor handles the file extension.
        """
        source_str = os.fspath(source_full_path).lower()
        for extension, extractor in self.get_package_extractors().items():
            if source_str.endswith(extension):
                return extractor

        raise PluginError(
            f"No registered 'package_extractors' plugin found for package: {source_full_path}"
        )

    def extract_package(
        self,
        source_full_path: PathType,
        destination_directory: PathType,
    ) -> None:
        """
        Extract a package archive to a destination directory.

        Finds the appropriate extractor plugin based on the file extension
        and extracts the package.

        Args:
            source_full_path: Full path to the package archive file.
            destination_directory: Directory to extract the package contents to.

        Raises:
            PluginError: If no registered extractor handles the file extension.
        """
        extractor = self.get_package_extractor(source_full_path)
        extractor.extract(source_full_path, destination_directory)

    def has_package_extension(self, path: PathType) -> str | None:
        """
        Check if a path has a supported package file extension.

        Args:
            path: Path to check.

        Returns:
            The matched extension (lowercased) if found, None otherwise.
        """
        path_str = os.fspath(path).lower()
        for ext in self.get_package_extractors():
            if path_str.endswith(ext):
                return ext
        return None


@functools.cache
def get_plugin_manager() -> CondaPluginManager:
    """
    Get a cached version of the :class:`~conda.plugins.manager.CondaPluginManager` instance,
    with the built-in and entrypoints provided by the plugins loaded.
    """
    plugin_manager = CondaPluginManager()
    plugin_manager.add_hookspecs(CondaSpecs)
    plugin_manager.load_plugins(
        previews,
        *virtual_packages.plugins,
        *subcommands.plugins,
        *health_checks.plugins,
        *formatters.plugins,
        *envs_list_fields.plugins,
        *post_solves.plugins,
        *reporter_backends.plugins,
        *package_extractors.plugins,
        *prefix_data_loaders.plugins,
        *environment_specifiers.plugins,
        *environment_exporters.plugins,
    )
    plugin_manager.load_entrypoints(APP_NAME)
    return plugin_manager
