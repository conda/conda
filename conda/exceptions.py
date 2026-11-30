# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""Conda exceptions."""

from __future__ import annotations

import os
import sys
from collections import defaultdict
from dataclasses import replace
from datetime import timedelta
from logging import getLogger
from os.path import join
from textwrap import dedent, indent
from traceback import format_exception, format_exception_only
from typing import TYPE_CHECKING

from . import CondaError, CondaExitZero, CondaMultiError
from .auxlib.ish import dals
from .base.constants import (
    COMPATIBLE_SHELLS,
    PREFIX_PINNED_FILE,
    PathConflict,
    SafetyChecks,
)
from .common.compat import on_win
from .common.signals import get_signal_name
from .common.url import join_url, maybe_unquote
from .deprecations import (
    DeprecatedError,  # noqa: F401
    deprecated,
)
from .exception_handler import ExceptionHandler, conda_exception_handler  # noqa: F401

if TYPE_CHECKING:
    from collections.abc import Iterable
    from types import TracebackType
    from typing import Any

    import requests

    from ._private.exception_guidance import (
        ErrorGuidance,
        ErrorGuidanceTypedDict,
        GuidanceHintTypedDict,
    )
    from .base.context import Context
    from .common.path import PathType
    from .models.channel import Channel
    from .models.match_spec import MatchSpec
    from .models.records import PackageRecord
    from .plugins.types import CondaEnvironmentExporter, CondaEnvironmentSpecifier

    UnsatisfiableConflictEntry = tuple[tuple[MatchSpec, ...], str]
    UnsatisfiableConflictClass = set[UnsatisfiableConflictEntry]
    UnsatisfiableConflictMap = dict[str, UnsatisfiableConflictClass]

log = getLogger(__name__)


# TODO: for conda-build compatibility only
# remove in conda 4.4
class ResolvePackageNotFound(CondaError):
    def __init__(self, bad_deps: Iterable[Iterable[MatchSpec]]):
        # bad_deps is a list of lists
        # bad_deps should really be named 'invalid_chains'
        self.bad_deps = tuple(dep for deps in bad_deps for dep in deps if dep)
        formatted_chains = tuple(
            " -> ".join(map(str, bad_chain)) for bad_chain in bad_deps
        )
        self._formatted_chains = formatted_chains
        message = "\n" + "\n".join(
            (f"  - {bad_chain}") for bad_chain in formatted_chains
        )
        super().__init__(message)


deprecated.constant(
    "27.3",
    "27.9",
    "NoPackagesFound",
    ResolvePackageNotFound,
    addendum="Use `conda.exceptions.ResolvePackageNotFound` instead.",
)
deprecated.constant(
    "27.3",
    "27.9",
    "NoPackagesFoundError",
    ResolvePackageNotFound,
    addendum="Use `conda.exceptions.ResolvePackageNotFound` instead.",
)


class LockError(CondaError, OSError):
    def __init__(self, message: str):
        msg = str(message)
        super().__init__(msg)


class ArgumentError(CondaError):
    return_code = 2

    def __init__(self, message: str, **kwargs):
        super().__init__(message, **kwargs)


class Help(CondaError):
    return_code = 0


class ActivateHelp(Help):
    def __init__(self):
        message = dals(
            """
        usage: conda activate [-h] [--[no-]stack] [env_name_or_prefix]

        Activate a conda environment.

        Options:

        positional arguments:
          env_name_or_prefix    The environment name or prefix to activate. If the
                                prefix is a relative path, it must start with './'
                                (or '.\\' on Windows).

        optional arguments:
          -h, --help            Show this help message and exit.
          --stack               Stack the environment being activated on top of the
                                previous active environment, rather replacing the
                                current active environment with a new one. Currently,
                                only the PATH environment variable is stacked. This
                                may be enabled implicitly by the 'auto_stack'
                                configuration variable.
          --no-stack            Do not stack the environment. Overrides 'auto_stack'
                                setting.
        """
        )
        super().__init__(message)


class DeactivateHelp(Help):
    def __init__(self):
        message = dals(
            """
        usage: conda deactivate [-h]

        Deactivate the current active conda environment.

        Options:

        optional arguments:
          -h, --help            Show this help message and exit.
        """
        )
        super().__init__(message)


class GenericHelp(Help):
    def __init__(self, command: str):
        message = f"help requested for {command}"
        super().__init__(message)


class CondaSignalInterrupt(CondaError):
    def __init__(self, signum: int):
        signal_name = get_signal_name(signum)
        super().__init__(
            "Signal interrupt %(signal_name)s", signal_name=signal_name, signum=signum
        )


class TooManyArgumentsError(ArgumentError):
    def __init__(
        self,
        expected: int,
        received: int,
        offending_arguments: Iterable[str],
        optional_message: str = "",
        *args,
    ):
        self.expected = expected
        self.received = received
        self.offending_arguments = offending_arguments
        self.optional_message = optional_message

        suffix = "s" if received - expected > 1 else ""
        msg = "{} Got {} argument{} ({}) but expected {}.".format(
            optional_message,
            received,
            suffix,
            ", ".join(offending_arguments),
            expected,
        )
        super().__init__(msg, *args)


class ClobberError(CondaError):
    def __init__(self, message: str, path_conflict: PathConflict, **kwargs):
        self.path_conflict = path_conflict
        super().__init__(message, **kwargs)

    def __repr__(self):
        clz_name = (
            "ClobberWarning"
            if self.path_conflict == PathConflict.warn
            else "ClobberError"
        )
        return f"{clz_name}: {self}\n"


class BasicClobberError(ClobberError):
    def __init__(self, source_path: PathType, target_path: PathType, context: Context):
        message = dals(
            """
        Conda was asked to clobber an existing path.
          source path: %(source_path)s
          target path: %(target_path)s
        """
        )
        if context.path_conflict == PathConflict.prevent:
            message += (
                "Conda no longer clobbers existing paths without the use of the "
                "--clobber option\n."
            )
        super().__init__(
            message,
            context.path_conflict,
            target_path=target_path,
            source_path=source_path,
        )


class KnownPackageClobberError(ClobberError):
    def __init__(
        self,
        target_path: PathType,
        colliding_dist_being_linked: PackageRecord | str,
        colliding_linked_dist: PackageRecord | str,
        context: Context,
    ):
        message = dals(
            """
        The package '%(colliding_dist_being_linked)s' cannot be installed due to a
        path collision for '%(target_path)s'.
        This path already exists in the target prefix, and it won't be removed by
        an uninstall action in this transaction. The path appears to be coming from
        the package '%(colliding_linked_dist)s', which is already installed in the prefix.
        """
        )
        if context.path_conflict == PathConflict.prevent:
            message += (
                "If you'd like to proceed anyway, re-run the command with "
                "the `--clobber` flag.\n."
            )
        super().__init__(
            message,
            context.path_conflict,
            target_path=target_path,
            colliding_dist_being_linked=colliding_dist_being_linked,
            colliding_linked_dist=colliding_linked_dist,
        )


class UnknownPackageClobberError(ClobberError):
    def __init__(
        self,
        target_path: PathType,
        colliding_dist_being_linked: PackageRecord | str,
        context: Context,
    ):
        message = dals(
            """
        The package '%(colliding_dist_being_linked)s' cannot be installed due to a
        path collision for '%(target_path)s'.
        This path already exists in the target prefix, and it won't be removed
        by an uninstall action in this transaction. The path is one that conda
        doesn't recognize. It may have been created by another package manager.
        """
        )
        if context.path_conflict == PathConflict.prevent:
            message += (
                "If you'd like to proceed anyway, re-run the command with "
                "the `--clobber` flag.\n."
            )
        super().__init__(
            message,
            context.path_conflict,
            target_path=target_path,
            colliding_dist_being_linked=colliding_dist_being_linked,
        )


class SharedLinkPathClobberError(ClobberError):
    def __init__(
        self,
        target_path: PathType,
        incompatible_package_dists: Iterable[PackageRecord | str],
        context: Context,
    ):
        message = dals(
            """
        This transaction has incompatible packages due to a shared path.
          packages: %(incompatible_packages)s
          path: '%(target_path)s'
        """
        )
        if context.path_conflict == PathConflict.prevent:
            message += (
                "If you'd like to proceed anyway, re-run the command with "
                "the `--clobber` flag.\n."
            )
        super().__init__(
            message,
            context.path_conflict,
            target_path=target_path,
            incompatible_packages=", ".join(str(d) for d in incompatible_package_dists),
        )


class CommandNotFoundError(CondaError):
    @deprecated("26.9", "27.3")
    def __init__(self, command: str):
        from .common.io import dashlist

        activate_commands = {
            "activate",
            "deactivate",
            "run",
        }
        build_commands = {
            "build",
            "convert",
            "develop",
            "index",
            "inspect",
            "metapackage",
            "render",
            "skeleton",
        }
        from .cli.main import init_loggers

        init_loggers()
        if command in activate_commands:
            # TODO: Point users to a page at conda-docs, which explains this context in more detail
            builder = [
                "Your shell has not been properly configured to use 'conda %(command)s'."
            ]
            if on_win:
                builder.append(
                    dals(
                        """
                If using 'conda %(command)s' from a batch script, change your
                invocation to 'CALL conda.bat %(command)s'.
                """
                    )
                )
            builder.append(
                dals(
                    """
            To initialize your shell, run

                $ conda init <SHELL_NAME>

            Currently supported shells are:%(supported_shells)s

            See 'conda init --help' for more information and options.

            IMPORTANT: You may need to close and restart your shell after running 'conda init'.
            """
                )
                % {
                    "supported_shells": dashlist(COMPATIBLE_SHELLS),
                }
            )
            message = "\n".join(builder)
        elif command in build_commands:
            message = "To use 'conda %(command)s', install conda-build."
        else:
            from difflib import get_close_matches

            from .cli.conda_argparse import find_builtin_commands, generate_parser

            message = "No command 'conda %(command)s'."
            choices = find_builtin_commands(generate_parser())
            close = get_close_matches(command, choices)
            if close:
                message += f"\nDid you mean 'conda {close[0]}'?"
        super().__init__(message, command=command)


class PathNotFoundError(CondaError, OSError):
    def __init__(self, path: PathType):
        message = "%(path)s"
        super().__init__(message, path=path)


class DirectoryNotFoundError(CondaError):
    def __init__(self, path: PathType):
        message = "%(path)s"
        super().__init__(message, path=path)


class EnvironmentLocationNotFound(CondaError):
    def __init__(self, location: PathType):
        message = "Not a conda environment: %(location)s"
        super().__init__(message, location=location)


class EnvironmentNameNotFound(CondaError):
    def __init__(self, environment_name: str):
        message = dals(
            """
        Could not find conda environment: %(environment_name)s
        You can list all discoverable environments with `conda info --envs`.
        """
        )
        super().__init__(message, environment_name=environment_name)


class NoBaseEnvironmentError(CondaError):
    def __init__(self):
        message = dals(
            """
        This conda installation has no default base environment. Use
        'conda create' to create new environments and 'conda activate' to
        activate environments.
        """
        )
        super().__init__(message)


class DirectoryNotACondaEnvironmentError(CondaError):
    def __init__(self, target_directory: PathType):
        message = dals(
            """
        The target directory exists, but it is not a conda environment.
        Use 'conda create' to convert the directory to a conda environment.
          target directory: %(target_directory)s
        """
        )
        super().__init__(message, target_directory=target_directory)


class CondaEnvironmentError(CondaError, EnvironmentError):
    def __init__(self, message: str, *args):
        msg = f"{message}"
        super().__init__(msg, *args)


class DryRunExit(CondaExitZero):
    def __init__(self):
        msg = "Dry run. Exiting."
        super().__init__(msg)


class CondaSystemExit(CondaExitZero, SystemExit):
    def __init__(self, *args):
        msg = " ".join(str(arg) for arg in self.args)
        super().__init__(msg)


class PaddingError(CondaError):
    def __init__(self, dist: str, placeholder: str, placeholder_length: int):
        msg = (
            "Placeholder of length '%d' too short in package %s.\n"
            "The package must be rebuilt with conda-build > 2.0."
            % (placeholder_length, dist)
        )
        super().__init__(msg)


class LinkError(CondaError):
    def __init__(self, message: str, **kwargs):
        super().__init__(message, **kwargs)


class LinkSourceNotFoundError(CondaError):
    """Raised when the source of a link does not exist.

    Carries the missing ``src`` path so callers can remediate without parsing
    the error message.  Unlike :class:`PathNotFoundError`, the source is
    expected to be an already-extracted package file, so a missing source
    usually points at a corrupt package cache entry to clean up.

    Raised by :func:`~conda.gateways.disk.create.create_link`, which is not
    package-cache specific, so the ``conda clean --packages`` advice in the
    message does not fit every caller.
    """

    def __init__(self, src: str, **kwargs):
        self.src = src
        super().__init__(
            f"Cannot link a source that does not exist. {src}\n"
            "Running `conda clean --packages` may resolve your problem.",
            **kwargs,
        )


class LinkScriptError(LinkError):
    """Raised when a pre-link or post-link script exits non-zero.

    Carries structured information about the failure (the script's ``action``,
    the ``prec`` it ran for and the ``path`` of the script) so callers can
    dispatch on the type and fields instead of parsing the message.

    Failing unlink scripts only log a warning and report failure by returning
    ``False``, so ``action`` is always ``"pre-link"`` or ``"post-link"``.
    """

    def __init__(
        self,
        message: str,
        action: str,
        prec: PackageRecord,
        path: str,
        **kwargs,
    ):
        self.action = action
        self.prec = prec
        self.path = path
        super().__init__(message, **kwargs)


class CondaOSError(CondaError, OSError):
    def __init__(self, message: str, **kwargs):
        msg = f"{message}"
        super().__init__(msg, **kwargs)


class ProxyError(CondaError):
    def __init__(self, message: str | None = None):
        if message is None:
            message = dals(
                """
                Conda cannot proceed due to an error in your proxy configuration.
                Check for typos and other configuration errors in any '.netrc' file in your home directory,
                any environment variables ending in '_PROXY', and any other system-wide proxy
                configuration settings.
                """
            )
        super().__init__(message)


class CondaIOError(CondaError, IOError):
    def __init__(self, message: str, *args):
        msg = f"{message}"
        super().__init__(msg)


class CondaFileIOError(CondaIOError):
    def __init__(self, filepath: PathType, message: str, *args):
        self.filepath = filepath

        msg = f"'{filepath}'. {message}"
        super().__init__(msg, *args)


class CondaKeyError(CondaError, KeyError):
    def __init__(self, key: Any, message: str, *args):
        self.key = key
        self.msg = f"{key!r}: {message}"
        super().__init__(self.msg, *args)


class ChannelError(CondaError):
    pass


class ChannelNotAllowed(ChannelError):
    warning = "Channel not included in allowlist"

    def __init__(self, channel: Channel):
        channel_name = channel.name
        channel_url = maybe_unquote(channel.base_url)
        message = dals(
            """
        %(warning)s:
          channel name: %(channel_name)s
          channel url: %(channel_url)s
        """
        )
        super().__init__(
            message,
            channel_url=channel_url,
            channel_name=channel_name,
            warning=self.warning,
        )


class ChannelDenied(ChannelNotAllowed):
    warning = "Channel included in denylist"


class UnavailableInvalidChannel(ChannelError):
    status_code: str | int

    def __init__(
        self,
        channel: Channel | str,
        status_code: str | int,
        response: requests.models.Response | None = None,
        shards_only_hint: bool = False,
    ):
        from .auxlib.logz import stringify
        from .models.channel import Channel

        # parse channel
        channel = Channel(channel)
        channel_name = channel.name
        channel_url = maybe_unquote(channel.base_url)

        # define hardcoded/default reason/message
        reason = getattr(response, "reason", None)
        message = dals(
            """
            The channel is not accessible or is invalid.

            You will need to adjust your conda configuration to proceed.
            Use `conda config --show channels` to view your configuration's current state,
            and use `conda config --show-sources` to view config file locations.
            """
        )
        if channel.scheme == "file":
            url = join_url(channel.location, channel.name)
            message += dedent(
                f"""
                As of conda 4.3, a valid channel must contain a
                `noarch/repodata.json` even if `noarch/repodata.json` is
                empty. Use `conda index {url}`, or create `noarch/repodata.json`
                """
            )

        # if response includes a valid json body we prefer the reason/message defined there
        try:
            body = response.json()
        except (AttributeError, ValueError):
            # AttributeError: response has no .json method
            # ValueError: covers both json.JSONDecodeError and simplejson.JSONDecodeError
            body = {}
        else:
            reason = body.get("reason") or reason
            message = body.get("message") or message
            # RFC 9457 'detail' is preferred over 'message' for
            # application/problem+json responses.
            # See https://datatracker.ietf.org/doc/html/rfc9457
            content_type = getattr(response, "headers", {}).get("content-type", "")
            if "application/problem+json" in content_type:
                detail = body.get("detail")
                if isinstance(detail, str):
                    message = detail

        # standardize arguments
        status_code = status_code or "000"
        reason = reason or "UNAVAILABLE OR INVALID"

        self.status_code = status_code

        guidance = None
        # Hint user to enable shards when channel is shards only
        if shards_only_hint:
            guidance = {
                "cause": "This channel appears to provide only sharded repodata.",
                "hints": [
                    {
                        "text": "Enable shards with `conda config --set repodata_use_shards true` or pass `--repodata-use-shards`",
                        "hint_code": "enable_repodata_shards",
                    }
                ],
            }

        super().__init__(
            f"HTTP {status_code} {reason} for channel {channel_name} <{channel_url}>\n\n{message}",
            channel_name=channel_name,
            channel_url=channel_url,
            status_code=status_code,
            reason=reason,
            response_details=stringify(response, content_max_len=1024) or "",
            json=body,
            guidance=guidance,
        )


class OperationNotAllowed(CondaError):
    def __init__(self, message: str):
        super().__init__(message)


class CondaImportError(CondaError, ImportError):
    def __init__(self, message: str):
        msg = f"{message}"
        super().__init__(msg)


class ParseError(CondaError):
    def __init__(self, message: str):
        msg = f"{message}"
        super().__init__(msg)


class CouldntParseError(ParseError):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(self.args[0])


class ChecksumMismatchError(CondaError):
    def __init__(
        self,
        url: str,
        target_full_path: PathType,
        checksum_type: str,
        expected_checksum: str,
        actual_checksum: str,
        partial_download: bool = False,
    ):
        message = dals(
            """
        Conda detected a mismatch between the expected content and downloaded content
        for url '%(url)s'.
          download saved to: %(target_full_path)s
          expected %(checksum_type)s: %(expected_checksum)s
          actual %(checksum_type)s: %(actual_checksum)s
        """
        )
        url = maybe_unquote(url)
        super().__init__(
            message,
            url=url,
            target_full_path=target_full_path,
            checksum_type=checksum_type,
            expected_checksum=expected_checksum,
            actual_checksum=actual_checksum,
            partial_download=partial_download,
        )


class CondaHTTPError(CondaError):
    def __init__(
        self,
        message: str,
        url: str,
        status_code: int | str,
        reason: str,
        elapsed_time: timedelta | str,
        response: requests.Response | None = None,
        caused_by: Any = None,
    ):
        from .auxlib.logz import stringify

        # if response includes a valid json body we prefer the reason/message defined there
        try:
            body = response.json()
        except (AttributeError, ValueError):
            # AttributeError: response has no .json method
            # ValueError: covers both json.JSONDecodeError and simplejson.JSONDecodeError
            body = {}
        else:
            reason = body.get("reason") or reason
            message = body.get("message") or message
            # RFC 9457 'detail' is preferred over 'message' for
            # application/problem+json responses.
            # See https://datatracker.ietf.org/doc/html/rfc9457
            content_type = getattr(response, "headers", {}).get("content-type", "")
            if "application/problem+json" in content_type:
                detail = body.get("detail")
                if isinstance(detail, str):
                    message = detail

        # standardize arguments
        url = maybe_unquote(url)
        status_code = status_code or "000"
        reason = reason or "CONNECTION FAILED"
        elapsed_time = elapsed_time or "-"
        if isinstance(elapsed_time, timedelta):
            elapsed_time = str(elapsed_time).split(":", 1)[-1]

        # extract CF-RAY
        try:
            cf_ray = response.headers["CF-RAY"]
        except (AttributeError, KeyError):
            cf_ray = ""
        else:
            cf_ray = f"CF-RAY: {cf_ray}\n"

        super().__init__(
            dals(
                f"""
                HTTP {status_code} {reason} for url <{url}>
                Elapsed: {elapsed_time}
                {cf_ray}
                """
            )
            # since message may include newlines don't include in f-string/dals above
            + message,
            url=url,
            status_code=status_code,
            reason=reason,
            elapsed_time=elapsed_time,
            response_details=stringify(response, content_max_len=1024) or "",
            json=body,
            caused_by=caused_by,
        )


class CondaSSLError(CondaError):
    pass


class AuthenticationError(CondaError):
    pass


class PackagesNotFoundError(CondaError):
    """Base error for missing packages.

    Prefer raising one of the more specific subclasses:

    - :class:`PackagesNotFoundInChannelsError` – packages unavailable in channels.
    - :class:`PackageNotInstalledError` – packages missing from a target prefix.
    """

    def __init__(
        self,
        packages: Iterable[MatchSpec | PackageRecord | str],
        channel_urls: Iterable[str] = (),
    ):
        from .common.io import dashlist

        self.packages = tuple(packages)
        self.channel_urls = tuple(channel_urls)

        if channel_urls:
            message = dals(
                """
                The following packages are not available from current channels:
                %(packages_formatted)s

                Current channels:
                %(channels_formatted)s

                To search for alternate channels that may provide the conda package you're
                looking for, navigate to

                    https://anaconda.org

                and use the search bar at the top of the page.
                """
            )
            from .base.context import context

            if context.use_only_tar_bz2:
                message += dals(
                    """
                    Note: 'use_only_tar_bz2' is enabled. This might be omitting some
                    packages from the index. Set this option to 'false' and retry.
                    """
                )
            packages_formatted = dashlist(packages)
            channels_formatted = dashlist(channel_urls)
        else:
            message = dals(
                """
                The following packages were not found in the searched environments:
                %(packages_formatted)s
                """
            )
            packages_formatted = dashlist(packages)
            channels_formatted = ""

        guidance = None
        if channel_urls:
            hints = [
                {
                    "text": (
                        "Verify the expected channels are listed:\n"
                        "      conda config --show channels"
                    ),
                    "hint_code": "check_channel_config",
                },
                {
                    "text": (
                        "Confirm the platform (subdir) matches your system:\n"
                        "      conda info"
                    ),
                    "hint_code": "check_platform_subdir",
                },
                {
                    "text": (
                        "Clear the index cache, then retry:\n      conda clean -i"
                    ),
                    "hint_code": "clear_index_cache",
                },
            ]
            if len(self.packages) == 1:
                cause = (
                    "The requested package was not found in the configured channels."
                )
            else:
                cause = (
                    f"{len(self.packages)} requested packages were not found in "
                    "the configured channels."
                )
            guidance = {"cause": cause, "hints": hints}
            if len(self.packages) >= 5:
                guidance["summary"] = (
                    "Many packages are unavailable at once. The cause is often "
                    "channel configuration, an incomplete package index, or a "
                    "platform mismatch."
                )
            # No summary below 5: the message lists packages and channels.
        else:
            # No channels searched, no prefix known: generic guidance, and
            # no summary so the message stays the headline.
            if len(self.packages) == 1:
                cause = "The requested package is missing from the target environment."
            else:
                cause = (
                    f"{len(self.packages)} requested packages are missing from "
                    "the target environment."
                )
            guidance = {
                "cause": cause,
                "hints": [
                    {
                        "text": (
                            "List the packages in the target environment:\n"
                            "      conda list"
                        ),
                        "hint_code": "check_prefix_contents",
                    },
                    {
                        "text": (
                            "Confirm this is the environment you meant to target:\n"
                            "      conda info --envs"
                        ),
                        "hint_code": "check_target_prefix",
                    },
                    {
                        "text": "Check that the package name is spelled correctly.",
                        "hint_code": "check_package_name",
                    },
                ],
            }

        super().__init__(
            message,
            packages=self.packages,
            packages_formatted=packages_formatted,
            channel_urls=list(self.channel_urls),
            channels_formatted=channels_formatted,
            guidance=guidance,
        )


class PackagesNotFoundInChannelsError(PackagesNotFoundError):
    """
    The requested packages are not available from the configured channels.
    """

    def __init__(
        self,
        packages: Iterable[MatchSpec | PackageRecord | str],
        channel_urls: Iterable[str],
    ):
        super().__init__(packages, channel_urls=channel_urls)
        if self.guidance is not None and self.channel_urls:
            # The summary replaces the message on the terminal, so carry the
            # searched channels (and the tar_bz2 note) in the cause instead.
            searched = ", ".join(str(url) for url in self.channel_urls)
            cause = f"{self.guidance.cause} Searched: {searched}"
            from .base.context import context

            if context.use_only_tar_bz2:
                cause += (
                    " Note: 'use_only_tar_bz2' is enabled, which may omit "
                    "some packages from the index."
                )
            if len(self.packages) < 5:
                # Name what was searched for; 5+ keeps the bulk summary.
                names = ", ".join(str(package) for package in self.packages)
                verb = "is" if len(self.packages) == 1 else "are"
                self._guidance = replace(
                    self.guidance,
                    summary=(
                        f"{names} {verb} not available from the configured channels."
                    ),
                    cause=cause,
                )
            else:
                self._guidance = replace(self.guidance, cause=cause)


class PackageNotInstalledError(PackagesNotFoundError):
    """
    The requested package(s) are missing from the target environment/prefix.
    """

    def __init__(
        self,
        prefix: PathType,
        package_name: str | Iterable[MatchSpec | PackageRecord | str],
    ):
        from .common.io import dashlist
        from .utils import quote_for_shell

        if isinstance(package_name, str):
            names = (package_name,)
            message = dals(
                """
                Package is not installed in prefix.
                  prefix: %(prefix)s
                  package name: %(package_name)s
                """
            )
        else:
            package_name = tuple(package_name)
            names = package_name
            message = dals(
                """
                The following packages are missing from the target environment:
                  prefix: %(prefix)s
                %(packages_formatted)s
                """
            )

        if len(names) == 1:
            summary = f"{names[0]} is not installed in {prefix}."
        elif len(names) < 5:
            joined = ", ".join(str(name) for name in names)
            summary = f"{joined} are not installed in {prefix}."
        else:
            summary = f"{len(names)} packages are not installed in {prefix}."
        cause = (
            "The target environment does not contain this package."
            if len(names) == 1
            else "The target environment does not contain these packages."
        )

        # We call CondaError directly here because PackagesNotFoundError decides
        # the behaviour based on channel_urls, but this is a case of the package(s)
        # being specifically "missing from prefix" and not a more general "not found".
        CondaError.__init__(
            self,
            message,
            prefix=prefix,
            package_name=package_name,
            packages_formatted=dashlist(package_name)
            if not isinstance(package_name, str)
            else "",
            guidance={
                "summary": summary,
                "cause": cause,
                "hints": [
                    {
                        "text": (
                            "List the packages installed there:\n"
                            f"      conda list -p {quote_for_shell(str(prefix))}"
                        ),
                        "hint_code": "check_prefix_contents",
                    },
                    {
                        "text": (
                            "Confirm this is the environment you meant to target:\n"
                            "      conda info --envs"
                        ),
                        "hint_code": "check_target_prefix",
                    },
                    {
                        "text": "Check that the package name is spelled correctly.",
                        "hint_code": "check_package_name",
                    },
                ],
            },
        )


class PackagesNotFoundInPrefixError(PackageNotInstalledError):
    """
    The requested package(s) are missing from the target environment/prefix.

    This is a backwards-compatible alias for :class:`PackageNotInstalledError`.
    """

    def __init__(
        self,
        packages: Iterable[MatchSpec | PackageRecord | str],
        prefix: PathType,
    ):
        super().__init__(prefix=prefix, package_name=packages)


class NoChannelsConfiguredError(CondaError):
    def __init__(self, packages: Iterable[str] = ()):
        packages = tuple(packages)
        packages_str = ", ".join(packages) if packages else "the requested packages"

        message = dals(
            """
            No channels are configured. Conda requires at least one channel to search for packages.

            You have attempted to install: %(packages_str)s

            To fix this issue, you may do one of the following:

              1. Add a channel for this command:
                 conda install -c <your-channel> %(packages_str)s

              2. Configure channels permanently:
                 conda config --append channels <your-channel>

              3. Create or modify your .condarc file to include channels.

            For more information, visit: https://docs.conda.io/projects/conda/en/stable/user-guide/configuration/use-condarc.html#channel-locations-channels
            and https://docs.conda.io/projects/conda/en/stable/user-guide/concepts/channels.html#specifying-channels-when-installing-packages
            """
        )

        super().__init__(
            message,
            packages=list(packages),
            packages_str=packages_str,
            guidance={
                "summary": f"No channels are configured to search for {packages_str}.",
                "cause": (
                    "Conda requires at least one configured channel to search "
                    "for packages, but none are configured."
                ),
                "hints": [
                    {
                        "text": (
                            "Add a channel for this command:\n"
                            "      conda install -c <channel> "
                            f"{' '.join(packages) if packages else '<package>'}"
                        ),
                        "hint_code": "add_channel_for_command",
                    },
                    {
                        "text": (
                            "Configure a channel for future commands:\n"
                            "      conda config --append channels <channel>"
                        ),
                        "hint_code": "configure_channels_permanently",
                    },
                    {
                        "text": (
                            "Or add a channels entry to your .condarc file; "
                            "see https://docs.conda.io/projects/conda/en/stable/"
                            "user-guide/configuration/use-condarc.html"
                        ),
                        "hint_code": "edit_condarc_file",
                    },
                ],
            },
        )


class UnsatisfiableError(CondaError):
    """Raised when dependency constraints cannot be satisfied.

    Args:
        bad_deps: Classified resolver conflicts, or empty when hints are off.
        chains: Unused; retained for call-site compatibility.
        strict: Whether strict channel priority was in effect.
    """

    def _format_chain_str(self, bad_deps: list[list[str]]) -> list[str]:
        chains: dict[tuple[str, ...], list[set[str]]] = {}
        for dep in sorted(bad_deps, key=len, reverse=True):
            dep1 = [s.partition(" ") for s in dep[1:]]
            key: tuple[str, ...] = (dep[0],) + tuple(v[0] for v in dep1)
            vals: tuple[str, ...] = ("",) + tuple(v[2] for v in dep1)
            found = False
            for key2, csets in chains.items():
                if key2[: len(key)] == key:
                    for cset, val in zip(csets, vals):
                        cset.add(val)
                    found = True
            if not found:
                chains[key] = [{val} for val in vals]

        fchains: dict[tuple[str, ...], str] = {}
        for key, csets in chains.items():
            deps = []
            for name, cset in zip(key, csets):
                if "" not in cset:
                    pass
                elif len(cset) == 1:
                    cset.clear()
                else:
                    cset.remove("")
                    cset.add("*")
                if name[0] == "@":
                    name = "feature:" + name[1:]
                deps.append(
                    "{} {}".format(name, "|".join(sorted(cset))) if cset else name
                )
            fchains[key] = " -> ".join(deps)
        return [fchains[key] for key in sorted(fchains.keys())]

    def __init__(
        self,
        bad_deps: UnsatisfiableConflictMap,
        chains: bool = True,
        strict: bool = False,
    ):
        from .common.io import dashlist
        from .models.match_spec import MatchSpec

        messages = {
            "python": dals(
                """
                The following specifications were found
                to be incompatible with the existing python installation in your environment:

                Specifications:
                {specs}

                Your python: {ref}

                If python is on the left-most side of the chain, that's the version you've asked for.
                When python appears to the right, that indicates that the thing on the left is somehow
                not available for the python version you are constrained to. Note that conda will not
                change your python version to a different minor version unless you explicitly specify
                that.
                """
            ),
            "request_conflict_with_history": dals(
                """
                The following specifications were found to be incompatible with a past
                explicit spec that is not an explicit spec in this operation ({ref}):
                {specs}
                """
            ),
            "direct": dals(
                """
                The following specifications were found to be incompatible with each other:
                """
            ),
            "virtual_package": dals(
                """
                The following specifications were found to be incompatible with your system:
                {specs}

                Your installed version is: {ref}
                """
            ),
        }

        msg = ""
        self.unsatisfiable = []
        if len(bad_deps) == 0:
            msg += dals(
                """
                Did not find conflicting dependencies. If you would like to know which
                packages conflict ensure that you have enabled unsatisfiable hints.

                conda config --set unsatisfiable_hints True
                """
            )
        else:
            for class_name, dep_class in bad_deps.items():
                if dep_class:
                    if class_name == "direct":
                        msg += messages["direct"]
                        last_dep_entry = {d[0][-1].name for d in dep_class}
                        dep_constraint_map = {}
                        for dep in dep_class:
                            if dep[0][-1].name in last_dep_entry:
                                if not dep_constraint_map.get(dep[0][-1].name):
                                    dep_constraint_map[dep[0][-1].name] = []
                                dep_constraint_map[dep[0][-1].name].append(dep[0])
                        msg += "\nOutput in format: Requested package -> Available versions"
                        for dep, chain in dep_constraint_map.items():
                            if len(chain) > 1:
                                msg += f"\n\nPackage {dep} conflicts for:\n"
                                msg += "\n".join(
                                    [" -> ".join([str(i) for i in c]) for c in chain]
                                )
                                self.unsatisfiable += [
                                    tuple(entries) for entries in chain
                                ]
                    else:
                        _chains: list[list[str]] = []
                        for dep_chain, installed_blocker in dep_class:
                            # Remove any target values from the MatchSpecs, convert to strings
                            dep_chain = [
                                str(MatchSpec(dep, target=None)) for dep in dep_chain
                            ]
                            _chains.append(dep_chain)

                        _fchains: list[str]
                        if _chains:
                            _fchains = self._format_chain_str(_chains)
                        else:
                            _fchains = [", ".join(c) for c in _chains]
                        msg += messages[class_name].format(
                            specs=dashlist(_fchains), ref=installed_blocker
                        )
        if strict:
            msg += (
                "\nNote that strict channel priority may have removed "
                "packages required for satisfiability."
            )

        guidance = self._get_guidance(bad_deps, strict)

        super().__init__(msg, guidance=guidance)

    def _get_guidance(
        self,
        bad_deps: UnsatisfiableConflictMap,
        strict: bool = False,
    ) -> ErrorGuidanceTypedDict | None:
        """Build guidance dict for :class:`UnsatisfiableError`, or ``None``."""
        cause = []
        if bad_deps.get("direct"):
            cause.append("Some requested packages have conflicting version constraints")
        if bad_deps.get("python"):
            cause.append(
                "Some packages are incompatible with the current Python version"
            )
        if bad_deps.get("request_conflict_with_history"):
            cause.append(
                "The operation conflicts with a past explicit install specification"
            )
        if bad_deps.get("virtual_package"):
            cause.append(
                "Some packages are not available for the current system platform"
            )

        hints = []
        if not bad_deps:
            hints.append(
                {
                    "text": (
                        "Enable unsatisfiable hints for more detail:\n"
                        "      conda config --set unsatisfiable_hints True"
                    ),
                    "hint_code": "enable_unsatisfiable_hints",
                }
            )
        else:
            hints.append(
                {
                    "text": (
                        "Review the conflicting specifications above and adjust version "
                        "ranges or package names."
                    ),
                    "hint_code": "review_conflicting_specs",
                }
            )
        if strict:
            hints.append(
                {
                    "text": (
                        "Strict channel priority is enabled. Try flexible priority:\n"
                        "      conda config --set channel_priority flexible"
                    ),
                    "hint_code": "channel_priority_flexible",
                }
            )
        hints.append(
            {
                "text": (
                    "Check for pinned packages:\n      conda config --show pinned_packages"
                ),
                "hint_code": "check_pinned_packages",
            }
        )
        hints.append(
            {
                "text": "Update conda and try again:\n      conda update conda",
                "hint_code": "update_conda",
            }
        )

        return {
            "summary": "Conda could not find a compatible set of packages to satisfy the requested specifications.",
            "cause": "; ".join(cause) if cause else None,
            "hints": hints,
        }


class RemoveError(CondaError):
    def __init__(
        self,
        message: str,
        *,
        guidance: ErrorGuidance | ErrorGuidanceTypedDict | None = None,
    ):
        super().__init__(f"{message}", guidance=guidance)


class DisallowedPackageError(CondaError):
    def __init__(self, package_ref: PackageRecord, **kwargs):
        from .models.records import PackageRecord

        package_ref = PackageRecord.from_objects(package_ref)
        message = (
            "The package '%(dist_str)s' is disallowed by configuration.\n"
            "See 'conda config --show disallowed_packages'."
        )
        super().__init__(
            message, package_ref=package_ref, dist_str=package_ref.dist_str(), **kwargs
        )


class SpecsConfigurationConflictError(CondaError):
    def __init__(
        self,
        requested_specs: Iterable[MatchSpec],
        pinned_specs: Iterable[MatchSpec],
        prefix: PathType,
    ):
        from .common.io import dashlist

        message = dals(
            """
        Requested specs conflict with configured specs.
          requested specs: {requested_specs_formatted}
          pinned specs: {pinned_specs_formatted}
        Use 'conda config --show-sources' to look for 'pinned_specs' and 'track_features'
        configuration parameters.  Pinned specs may also be defined in the file
        {pinned_specs_path}.
        """
        ).format(
            requested_specs_formatted=dashlist(requested_specs, 4),
            pinned_specs_formatted=dashlist(pinned_specs, 4),
            pinned_specs_path=join(prefix, PREFIX_PINNED_FILE),
        )
        super().__init__(
            message,
            requested_specs=requested_specs,
            pinned_specs=pinned_specs,
            prefix=prefix,
        )


class CondaIndexError(CondaError, IndexError):
    def __init__(self, message: str):
        msg = f"{message}"
        super().__init__(msg)


class CondaValueError(CondaError, ValueError):
    def __init__(self, message: str, *args, **kwargs):
        super().__init__(message, *args, **kwargs)


class PlatformMismatchError(CondaValueError):
    """
    Raised when one or more environment specs do not cover the requested platform.

    The message is derived from a list of ``(source, available_platforms)`` pairs
    so the wording stays consistent whether the failure comes from a single file
    (``conda create``, ``conda update``) or several
    (``Environment.from_cli`` with multiple ``-f`` / ``--file`` arguments).
    """

    def __init__(
        self,
        incompatible: Iterable[tuple[str, Iterable[str]]],
        subdir: str,
    ):
        items = [(source, tuple(platforms)) for source, platforms in incompatible]
        if len(items) == 1:
            source, platforms = items[0]
            platform_flags = " ".join(f"--platform {p}" for p in (*platforms, subdir))
            message = (
                f"Environment file '{source}' does not include packages for {subdir}.\n"
                f"Available platforms: {', '.join(platforms)}\n"
                f"\n"
                f"To install on {subdir}, regenerate the environment file with "
                f"{subdir} as a configured platform, for example:\n"
                f"\n"
                f"    conda export --file {source} {platform_flags}"
            )
        else:
            details = "\n".join(
                f"  '{source}': {', '.join(platforms)}" for source, platforms in items
            )
            message = (
                f"The following environment files do not include packages for "
                f"{subdir}:\n"
                f"{details}\n"
                f"\n"
                f"Regenerate each file with {subdir} as a configured platform "
                f"(e.g. via `conda export --file <path> --platform {subdir} ...`)."
            )
        super().__init__(message)


class CyclicalDependencyError(CondaError, ValueError):
    def __init__(self, packages_with_cycles: Iterable[PackageRecord], **kwargs):
        from .common.io import dashlist
        from .models.records import PackageRecord

        packages_with_cycles = tuple(
            PackageRecord.from_objects(p) for p in packages_with_cycles
        )
        message = f"Cyclic dependencies exist among these items: {dashlist(p.dist_str() for p in packages_with_cycles)}"
        super().__init__(message, packages_with_cycles=packages_with_cycles, **kwargs)


class CorruptedEnvironmentError(CondaError):
    def __init__(
        self,
        environment_location: PathType,
        corrupted_file: PathType,
        **kwargs,
    ):
        message = dals(
            """
        The target environment has been corrupted. Corrupted environments most commonly
        occur when the conda process is force-terminated while in an unlink-link
        transaction.
          environment location: %(environment_location)s
          corrupted file: %(corrupted_file)s
        """
        )
        super().__init__(
            message,
            environment_location=environment_location,
            corrupted_file=corrupted_file,
            **kwargs,
        )


class CondaHistoryError(CondaError):
    def __init__(self, message: str):
        msg = f"{message}"
        super().__init__(msg)


class CondaUpgradeError(CondaError):
    def __init__(self, message: str):
        msg = f"{message}"
        super().__init__(msg)


class CondaVerificationError(CondaError):
    def __init__(self, message: str):
        super().__init__(message)


class SafetyError(CondaError):
    def __init__(self, message: str):
        super().__init__(message)


class CondaMemoryError(CondaError, MemoryError):
    def __init__(self, caused_by: Any, **kwargs):
        message = "The conda process ran out of memory. Increase system memory and/or try again."
        super().__init__(message, caused_by=caused_by, **kwargs)


class NotWritableError(CondaError, OSError):
    def __init__(self, path: PathType, errno: int, **kwargs):
        kwargs.update(
            {
                "path": path,
                "errno": errno,
            }
        )
        if on_win:
            message = dals(
                """
            The current user does not have write permissions to a required path.
              path: %(path)s
            """
            )
        else:
            message = dals(
                """
            The current user does not have write permissions to a required path.
              path: %(path)s
              uid: %(uid)s
              gid: %(gid)s

            If you feel that permissions on this path are set incorrectly, you can manually
            change them by executing

              $ sudo chown %(uid)s:%(gid)s %(path)s

            In general, it's not advisable to use 'sudo conda'.
            """
            )
            kwargs.update(
                {
                    "uid": os.geteuid(),
                    "gid": os.getegid(),
                }
            )
        super().__init__(message, **kwargs)
        self.errno = errno


class NoWritableEnvsDirError(CondaError):
    def __init__(self, envs_dirs: Iterable[PathType], **kwargs):
        from .common.io import dashlist

        message = f"No writeable envs directories configured.{dashlist(envs_dirs)}"
        super().__init__(message, envs_dirs=envs_dirs, **kwargs)


class NoWritablePkgsDirError(CondaError):
    def __init__(self, pkgs_dirs: Iterable[PathType], **kwargs):
        from .common.io import dashlist

        message = f"No writeable pkgs directories configured.{dashlist(pkgs_dirs)}"
        super().__init__(message, pkgs_dirs=pkgs_dirs, **kwargs)


class EnvironmentIsFrozenError(CondaError):
    def __init__(self, prefix: PathType, message: str = "", **kwargs):
        error = f"Cannot modify '{prefix}'. The environment is marked as frozen. "
        if message:
            error += "Reason:\n\n"
            error += indent(message, "    ")
            error += "\n\n"
        error += (
            "You can bypass these protections with the `--override-frozen` flag,"
            " at your own risk."
        )
        super().__init__(error, **kwargs)


class EnvironmentNotWritableError(CondaError):
    def __init__(self, environment_location: PathType, **kwargs):
        kwargs.update(
            {
                "environment_location": environment_location,
            }
        )
        if on_win:
            message = dals(
                """
            The current user does not have write permissions to the target environment.
              environment location: %(environment_location)s
            """
            )
        else:
            message = dals(
                """
            The current user does not have write permissions to the target environment.
              environment location: %(environment_location)s
              uid: %(uid)s
              gid: %(gid)s
            """
            )
            kwargs.update(
                {
                    "uid": os.geteuid(),
                    "gid": os.getegid(),
                }
            )
        super().__init__(message, **kwargs)


class CondaDependencyError(CondaError):
    def __init__(self, message: str):
        super().__init__(message)


class BinaryPrefixReplacementError(CondaError):
    def __init__(
        self,
        path: PathType,
        placeholder: str,
        new_prefix: PathType,
        original_data_length: int,
        new_data_length: int,
    ):
        message = dals(
            """
        Refusing to replace mismatched data length in binary file.
          path: %(path)s
          placeholder: %(placeholder)s
          new prefix: %(new_prefix)s
          original data Length: %(original_data_length)d
          new data length: %(new_data_length)d
        """
        )
        kwargs = {
            "path": path,
            "placeholder": placeholder,
            "new_prefix": new_prefix,
            "original_data_length": original_data_length,
            "new_data_length": new_data_length,
        }
        super().__init__(message, **kwargs)


class InvalidSpec(CondaError, ValueError):
    def __init__(self, message: str, **kwargs):
        super().__init__(message, **kwargs)


class InvalidVersionSpec(InvalidSpec):
    def __init__(self, invalid_spec: str | MatchSpec, details: str):
        message = "Invalid version '%(invalid_spec)s': %(details)s"
        super().__init__(message, invalid_spec=invalid_spec, details=details)


class InvalidMatchSpec(InvalidSpec):
    def __init__(self, invalid_spec: str | MatchSpec, details: str):
        message = "Invalid spec '%(invalid_spec)s': %(details)s"
        super().__init__(message, invalid_spec=invalid_spec, details=details)


class EncodingError(CondaError):
    def __init__(self, caused_by: Any, **kwargs):
        message = (
            dals(
                """
        A unicode encoding or decoding error has occurred.
        Python 2 is the interpreter under which conda is running in your base environment.
        Replacing your base environment with one having Python 3 may help resolve this issue.
        If you still have a need for Python 2 environments, consider using 'conda create'
        and 'conda activate'.  For example:

            $ conda create -n py2 python=2
            $ conda activate py2

        Error details: %r

        """
            )
            % caused_by
        )
        super().__init__(message, caused_by=caused_by, **kwargs)


class NoSpaceLeftError(CondaError):
    def __init__(self, caused_by: Any, **kwargs):
        message = "No space left on devices."
        super().__init__(message, caused_by=caused_by, **kwargs)


class CondaEnvException(CondaError):
    def __init__(self, message: str, *args, **kwargs):
        msg = f"{message}"
        super().__init__(msg, *args, **kwargs)


class EnvironmentFileInvalid(CondaEnvException):
    def __init__(self, msg: str, *args, **kwargs):
        super().__init__(msg, *args, **kwargs)


class EnvironmentFileNotFound(CondaEnvException):
    def __init__(self, filename: PathType, *args, **kwargs):
        msg = f"'{filename}' file not found"
        self.filename = filename
        super().__init__(msg, *args, **kwargs)


class EnvironmentFileExtensionNotValid(CondaEnvException):
    def __init__(self, filename: PathType, *args, **kwargs):
        msg = f"'{filename}' file extension must be one of '.txt', '.yaml' or '.yml'"
        self.filename = filename
        super().__init__(msg, *args, **kwargs)


class EnvironmentFileTypeMismatchError(CondaError):
    def __init__(self, file_types: dict[str, str], *args, **kwargs):
        type_groups = defaultdict(list)
        for file, file_type in file_types.items():
            type_groups[file_type].append(file)

        lines = ["Cannot mix environment file formats.\n"]

        for file_type, files in type_groups.items():
            lines.extend(f"'{file}' is a {file_type} format file" for file in files)

        super().__init__("\n".join(lines), *args, **kwargs)


class EnvironmentFileEmpty(CondaEnvException):
    def __init__(self, filename: PathType, *args, **kwargs):
        self.filename = filename
        msg = f"Environment file '{filename}' is empty."
        super().__init__(msg, *args, **kwargs)


class EnvironmentFileNotDownloaded(CondaError):
    def __init__(self, username: str, packagename: str, *args, **kwargs):
        msg = f"{username}/{packagename} file not downloaded"
        self.username = username
        self.packagename = packagename
        super().__init__(msg, *args, **kwargs)


class PluginError(CondaError):
    pass


class SpecNotFound(CondaError):
    def __init__(self, msg: str, *args, **kwargs):
        super().__init__(msg, *args, **kwargs)


def format_env_spec_available_plugins(
    plugin_specs: list[CondaEnvironmentSpecifier],
    formats_header: str = "Available formats",
    indent: int = 4,
    cmd_suggestion: bool = True,
):
    from .common.io import dashlist

    msg = (
        "\nPlease add to your prior command: --env-spec <format>\n"
        if cmd_suggestion
        else ""
    )
    msg += f"\n{formats_header}:"
    msg += dashlist(
        [f"{plugin.name}: {plugin.description}" for plugin in plugin_specs],
        indent=indent,
    )
    return msg


class AmbiguousEnvironmentSpecPlugin(PluginError):
    def __init__(
        self,
        msg: str,
        plugins: list[CondaEnvironmentSpecifier],
        *args,
        **kwargs,
    ):
        msg += format_env_spec_available_plugins(
            plugins, formats_header="Matched formats"
        )
        super().__init__(msg, *args, **kwargs)


class EnvironmentSpecPluginSelectionError(CondaError):
    def __init__(
        self,
        msg: str,
        plugin_specs: list[CondaEnvironmentSpecifier],
        *args,
        **kwargs,
    ):
        msg += format_env_spec_available_plugins(plugin_specs, cmd_suggestion=False)
        super().__init__(msg, *args, **kwargs)


class EnvironmentSpecPluginNotDetected(SpecNotFound):
    def __init__(
        self,
        plugin_specs: list[CondaEnvironmentSpecifier],
        *args,
        **kwargs,
    ):
        msg = "Unable to detect the environment format for the provided file."
        msg += format_env_spec_available_plugins(plugin_specs)
        super().__init__(msg, *args, **kwargs)


class EnvironmentExporterNotDetected(CondaError):
    def __init__(
        self,
        filename: str,
        exporters: Iterable[CondaEnvironmentExporter],
        *args,
        **kwargs,
    ):
        from .common.io import dashlist

        self.filename = filename
        supported_filenames: list[str] = []
        available_formats: list[str] = []
        for exporter in exporters:
            supported_filenames.extend(
                f"{filename:<20} (format: {exporter.name})"
                for filename in exporter.default_filenames
            )
            available_formats.append(
                f"{exporter.name:<20} (aliases: {', '.join(exporter.aliases)})"
                if exporter.aliases
                else exporter.name
            )
        msg = (
            f"No environment exporter plugin found for filename '{filename}'.\n"
            f"\n"
            f"Supported filenames:{dashlist(supported_filenames)}\n"
            f"\n"
            f"Available formats:{dashlist(available_formats)}\n"
            f"\n"
            f"Use conda export --format=FORMAT to specify the export format explicitly, "
            f"or rename your file to match a supported filename pattern."
        )
        super().__init__(msg, *args, **kwargs)


class SpecNotFoundInPackageCache(CondaError):
    def __init__(self, msg: str, *args, **kwargs):
        super().__init__(msg, *args, **kwargs)


def maybe_raise(error: BaseException, context: Context):
    from .common.iterators import groupby_to_dict as groupby

    if isinstance(error, CondaMultiError):
        groups = groupby(lambda e: isinstance(e, ClobberError), error.errors)
        clobber_errors = groups.get(True, ())
        groups = groupby(lambda e: isinstance(e, SafetyError), groups.get(False, ()))
        safety_errors = groups.get(True, ())
        other_errors = groups.get(False, ())

        if (
            (safety_errors and context.safety_checks == SafetyChecks.enabled)
            or (
                clobber_errors
                and context.path_conflict == PathConflict.prevent
                and not context.clobber
            )
            or other_errors
        ):
            raise error
        elif (safety_errors and context.safety_checks == SafetyChecks.warn) or (
            clobber_errors
            and context.path_conflict == PathConflict.warn
            and not context.clobber
        ):
            print_conda_exception(error)

    elif isinstance(error, ClobberError):
        if context.path_conflict == PathConflict.prevent and not context.clobber:
            raise error
        elif context.path_conflict == PathConflict.warn and not context.clobber:
            print_conda_exception(error)

    elif isinstance(error, SafetyError):
        if context.safety_checks == SafetyChecks.enabled:
            raise error
        elif context.safety_checks == SafetyChecks.warn:
            print_conda_exception(error)

    else:
        raise error


def _get_errors(exc_val: BaseException) -> Iterable[BaseException]:
    """Yield non-container errors, flattening nested ``CondaMultiError``s."""
    if isinstance(exc_val, CondaMultiError):
        for error in exc_val.errors:
            yield from _get_errors(error)
    else:
        yield exc_val


def _get_guidance(error: CondaError) -> ErrorGuidance | None:
    """Combine core guidance with plugin hints for a leaf ``CondaError``."""
    from ._private.exception_guidance import ErrorGuidance
    from .base.context import context

    guidance = error.guidance
    try:
        plugin_hints = context.plugin_manager.get_error_hints(error)
    except BaseException:
        log.debug("Failed to collect error hint plugins", exc_info=True)
        plugin_hints = ()

    # no plugin hints, return guidance (or None) as is
    if not plugin_hints:
        return guidance

    # merge plugin hints with existing guidance or create a new instance
    if guidance is not None:
        return guidance.with_hints(plugin_hints)
    return ErrorGuidance.from_hints(plugin_hints)


def _format_leaf_errors(leaves: Iterable[BaseException]) -> str:
    """Format each leaf error for human output with its own guidance."""
    parts: list[str] = []
    for error in leaves:
        guidance = _get_guidance(error) if isinstance(error, CondaError) else None
        if guidance is not None:
            parts.append(guidance.format(error))
        elif isinstance(error, EnvironmentError) and not isinstance(error, CondaError):
            parts.append(str(error))
        else:
            # Prefer ``__repr__`` over ``repr()``; see ``CondaMultiError.__repr__``.
            parts.append(error.__repr__())
    return "\n\n".join(parts)


def _json_error_map(error: BaseException) -> dict[str, Any]:
    """Build JSON error map with print-time guidance (leaf errors only)."""
    if isinstance(error, CondaMultiError):
        # Container: no guidance key; recurse into nested errors.
        return {
            "exception_type": str(type(error)),
            "exception_name": error.__class__.__name__,
            "errors": tuple(_json_error_map(e) for e in error.errors),
            "error": "Multiple Errors Encountered.",
        }
    if isinstance(error, CondaError):
        error_map = error.dump_map()
        guidance = _get_guidance(error)
        if guidance is not None:
            error_map["guidance"] = guidance.__json__()
        else:
            error_map.pop("guidance", None)
        return error_map
    return {
        "exception_type": str(type(error)),
        "exception_name": type(error).__name__,
        "message": str(error),
        "error": repr(error),
    }


def print_conda_exception(exc_val: CondaError, exc_tb: TracebackType | None = None):
    from .base.context import context
    from .common.serialize import json

    rc = getattr(exc_val, "return_code", None)
    if context.debug or (not isinstance(exc_val, DryRunExit) and context.info):
        print(_format_exc(exc_val, exc_tb), file=sys.stderr)
        return

    if context.json:
        if isinstance(exc_val, DryRunExit):
            return

    if context.json:
        from .gateways.streams import stderr, stdout

        exc_json = json.dumps(_json_error_map(exc_val), sort_keys=True)
        (stdout if rc else stderr)(f"{exc_json}\n")
    else:
        from .gateways.streams import stderr

        stderr(f"\n{_format_leaf_errors(_get_errors(exc_val))}\n")


def _format_exc(
    exc_val: BaseException | None = None, exc_tb: TracebackType | None = None
):
    if exc_val is None:
        exc_type, exc_val, exc_tb = sys.exc_info()
    else:
        exc_type = type(exc_val)
    if exc_tb:
        formatted_exception = format_exception(exc_type, exc_val, exc_tb)
    else:
        formatted_exception = format_exception_only(exc_type, exc_val)
    return "".join(formatted_exception)


class InvalidInstaller(CondaError):
    def __init__(self, name: str, *, file: str | None = None):
        msg = f"Unable to load installer for {name}"
        hints: list[GuidanceHintTypedDict] = [
            {
                "text": "Please ensure you are requesting an available installer.",
                "hint_code": "check_available_installer",
            },
        ]
        if file:
            summary = (
                f"Unable to install package for {name} from environment file {file}."
            )
        else:
            summary = f"Unable to install package for {name}."

        super().__init__(
            msg,
            name=name,
            file=file,
            guidance={"summary": summary, "hints": hints},
        )


class OfflineError(CondaError, RuntimeError):
    pass


class CondaUpdatePackageError(CondaError):
    def __init__(self, spec: str | list[str]):
        from .common.io import dashlist

        spec_format = dashlist(spec, 4) if isinstance(spec, list) else spec
        msg = (
            f"`conda update` only supports name-only spec, but received: {spec_format}\n"
            f"Use `conda install` to install a specific version of a package."
        )
        super().__init__(msg)
