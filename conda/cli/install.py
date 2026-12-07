# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""Conda package installation logic.

Core logic for `conda [create|install|update|remove]` commands.

See conda.cli.main_create, conda.cli.main_install, conda.cli.main_update, and
conda.cli.main_remove for the entry points into this module.
"""

from __future__ import annotations

import os
from logging import getLogger
from os.path import abspath
from pathlib import Path
from typing import TYPE_CHECKING

from ..base.constants import (
    DEFAULT_JSON_REPORTER_BACKEND,
    REPODATA_FN,
    UpdateModifier,
)
from ..base.context import context
from ..common.configuration import DEFAULT_CONDARC_FILENAME
from ..common.constants import NULL
from ..common.terminal import is_interactive_tty
from ..core.index import Index
from ..core.link import PrefixSetup, UnlinkLinkTransaction
from ..core.prefix_data import PrefixData
from ..core.solve import diff_for_unlink_link_precs
from ..deprecations import deprecated
from ..exceptions import (
    CondaExitZero,
    CondaImportError,
    CondaIndexError,
    CondaSystemExit,
    CondaUpdatePackageError,
    CondaValueError,
    DirectoryNotACondaEnvironmentError,
    DryRunExit,
    EnvironmentIsFrozenError,
    NoBaseEnvironmentError,
    PackageNotInstalledError,
    PackagesNotFoundError,
    PackagesNotFoundInChannelsError,
    PackagesNotFoundInPrefixError,
    ResolvePackageNotFound,
    SpecsConfigurationConflictError,
    UnsatisfiableError,
)
from ..gateways.disk.delete import delete_trash, path_is_clean
from ..history import History
from ..misc import (
    _get_best_prec_match,
    clone_env,
    install_explicit_packages,
)
from ..models.channel import all_channel_urls
from ..models.environment import Environment
from ..models.match_spec import MatchSpec
from ..models.prefix_graph import PrefixGraph
from ..plugins.reporter_backends.events import CloneInfoEvent, NothingToDoEvent
from ..reporters import confirm_yn, get_reporter, prompt, spinner
from . import common
from .common import check_non_admin
from .main_config import set_keys

if TYPE_CHECKING:
    from typing import Any

log = getLogger(__name__)
deprecated.constant(
    "26.9",
    "27.3",
    "stderrlog",
    getLogger("conda.stderr"),
    addendum="Use `conda.gateways.streams.stderr` instead.",
)


def reinstall_packages(args, specs: list[str], **kwargs) -> int:
    """Reinstall packages using conda install.

    Helper for health fixes that need to reinstall packages.

    Args:
        args: Parsed arguments namespace
        specs: Package specs to reinstall
        kwargs: Override default install options (e.g., force_reinstall=True)
    """
    args.packages = specs
    args.channel = kwargs.get("channel", None)
    args.override_channels = kwargs.get("override_channels", False)
    args.force_reinstall = kwargs.get("force_reinstall", False)
    args.satisfied_skip_solve = kwargs.get("satisfied_skip_solve", False)
    args.update_deps = kwargs.get("update_deps", False)
    args.only_deps = kwargs.get("only_deps", False)
    args.no_deps = kwargs.get("no_deps", False)
    args.prune = kwargs.get("prune", False)
    args.freeze_installed = kwargs.get("freeze_installed", False)
    args.solver_retries = kwargs.get("solver_retries", 0)
    args.use_local = kwargs.get("use_local", False)
    args.file = kwargs.get("file", [])
    args.repodata_fns = kwargs.get("repodata_fns", None)
    args.update_modifier = kwargs.get("update_modifier", NULL)

    install(args, None)
    return 0


def clone(src_arg, dst_prefix, json=False, quiet=False, index_args=None):
    # Validate source
    if os.sep in src_arg:
        source_prefix_data = PrefixData(abspath(src_arg))
    else:
        source_prefix_data = PrefixData.from_name(src_arg)
    source_prefix_data.assert_environment()
    src_prefix = str(source_prefix_data.prefix_path)

    if not json:
        get_reporter().send(
            CloneInfoEvent(source=src_prefix, destination=str(dst_prefix))
        )

    actions, untracked_files = clone_env(
        src_prefix, dst_prefix, verbose=not json, quiet=quiet, index_args=index_args
    )

    if json:
        common.stdout_json_success(
            actions=actions,
            untracked_files=list(untracked_files),
            src_prefix=src_prefix,
            dst_prefix=dst_prefix,
        )


@deprecated("27.3", "27.9")
def get_revision(arg, json=False):
    try:
        return int(arg)
    except ValueError:
        raise CondaValueError(f"expected revision number, not: '{arg}'", json)


def get_index_args(args) -> dict[str, Any]:
    """Returns a dict of args required for fetching an index

    Args:
        args: The args provided by the cli

    Returns:
        dict of index args
    """
    return {
        # TODO: deprecate --use-index-cache
        # "use_cache": args.use_index_cache,  # --use-index-cache
        "channel_urls": context.channels,
        # TODO: deprecate --unknown
        # "unknown": args.unknown,  # --unknown
        "prepend": not args.override_channels,  # --override-channels
        "use_local": args.use_local,  # --use-local
    }


class TryRepodata:
    def __init__(
        self, notify_success, repodata, last_repodata, index_args, allowed_errors
    ):
        self.notify_success = notify_success
        self.repodata = repodata
        self.last_repodata = last_repodata
        self.index_args = index_args
        self.allowed_errors = allowed_errors

    def __enter__(self):
        return self.repodata

    def __exit__(self, exc_type, exc_value, traceback):
        if not exc_value:
            self.notify_success()

        # Swallow the error to allow for the next repodata to be tried if:
        # 1. the error is in the 'allowed_errors' type
        # 2. there are more repodatas to try AND
        # 3. the error says it's okay to retry
        #
        # TODO: Regarding (3) This is a temporary workaround to allow downstream libraries
        # to inject this attribute set to False and skip the retry logic
        # Other solvers might implement their own internal retry logic without
        # depending --freeze-install implicitly like conda classic does. Example
        # retry loop in conda-libmamba-solver:
        # https://github.com/conda-incubator/conda-libmamba-solver/blob/da5b1ba/conda_libmamba_solver/solver.py#L254-L299
        # If we end up raising UnsatisfiableError, we annotate it with `allow_retry`
        # so we don't have go through all the repodatas and freeze-installed logic
        # unnecessarily (see https://github.com/conda/conda/issues/11294). see also:
        # https://github.com/conda-incubator/conda-libmamba-solver/blob/7c698209/conda_libmamba_solver/solver.py#L617
        if (
            isinstance(exc_value, self.allowed_errors)
            and (self.repodata != self.last_repodata)
            and getattr(exc_value, "allow_retry", True)
        ):
            return True
        elif isinstance(exc_value, ResolvePackageNotFound):
            # convert the ResolvePackageNotFound into PackagesNotFoundInChannelsError
            raise PackagesNotFoundInChannelsError(
                exc_value._formatted_chains,
                all_channel_urls(context.channels),
            )


class Repodatas:
    def __init__(self, repodata_fns, index_args, allows_errors=()):
        self.repodata_fns = repodata_fns
        self.index_args = index_args
        self.success = False
        self.allowed_errors = (
            ResolvePackageNotFound,
            PackagesNotFoundError,
            *allows_errors,
        )

    def __iter__(self):
        for repodata in self.repodata_fns:
            yield TryRepodata(
                self.succeed,
                repodata,
                self.repodata_fns[-1],
                self.index_args,
                self.allowed_errors,
            )
            if self.success:
                break

    def succeed(self):
        self.success = True


def validate_install_command(
    prefix: str,
    command: str = "install",
    *,
    frozen_override_prompt: str | None = None,
):
    """Executes a set of validations that are required before any installation
    command is executed. This includes:
      * ensure the configuration is valid
      * ensuring the user in not an admin
      * ensure the user is not forcing 32bit installs in the root prefix

    Args:
        prefix: The prefix where the environment will be created
        command: Type of operation being performed
        frozen_override_prompt: Question to ask before overriding a freeze for this operation.

    Raises:
        error if the configuration for the install is bad
    """
    context.validate_configuration()
    check_non_admin()

    prefix_data = PrefixData(prefix)

    if context.force_32bit and prefix_data.is_base():
        raise CondaValueError("cannot use CONDA_FORCE_32BIT=1 in base env")

    if command in ("install", "update", "remove"):
        if frozen_override_prompt is not None and (
            context.dry_run or context.download_only
        ):
            # A plugin preview or cache download does not modify the target environment.
            prefix_data.assert_environment()
            return

        try:
            prefix_data.assert_writable()
        except DirectoryNotACondaEnvironmentError as exc:
            if prefix_data == PrefixData(context.conda_prefix):
                raise NoBaseEnvironmentError() from exc
            delete_trash(prefix)
            if not path_is_clean(prefix):
                raise
        check_not_frozen(prefix_data, frozen_override_prompt)


def check_not_frozen(
    prefix_data: PrefixData,
    frozen_override_prompt: str | None = None,
) -> None:
    """Raise if the environment is frozen, unless the user overrides the freeze.

    Args:
        prefix_data: The environment to check.
        frozen_override_prompt: Question to ask before overriding a freeze. Without
            it, and in JSON or non-interactive runs, a freeze always raises.

    Raises:
        EnvironmentIsFrozenError: If the environment is frozen and not overridden.
    """
    if not context.protect_frozen_envs:
        return
    try:
        prefix_data.assert_not_frozen()
    except EnvironmentIsFrozenError as exc:
        if (
            frozen_override_prompt is None
            or context.console == DEFAULT_JSON_REPORTER_BACKEND
            or not is_interactive_tty()
        ):
            raise
        try:
            choice = prompt(
                f"{exc}\n\n{frozen_override_prompt}",
                choices=("yes", "no"),
                default="no",
            )
        except KeyboardInterrupt:
            choice = None
        if choice != "yes":
            raise


def ensure_update_specs_exist(prefix: str, specs: list[str]):
    """Checks that each spec that is requested as an update exists in the prefix

    Args:
        prefix: The target install prefix
        specs: List of specs to be updated

    Raises:
        CondaError: if there is an invalid spec provided
        PackageNotInstalledError: if the requested specs to install don't exist in the prefix
    """
    prefix_data = PrefixData(prefix)
    for spec in specs:
        spec = MatchSpec(spec)
        if not spec.is_name_only_spec:
            raise CondaUpdatePackageError(spec)
        if not prefix_data.get(spec.name, None):
            raise PackageNotInstalledError(prefix, spec.name)


def install(args, parser, command="install"):
    """Logic for `conda install`, `conda update`, and `conda create`."""
    newenv = command == "create"
    isupdate = command == "update"
    isinstall = command == "install"

    prefix = context.target_prefix
    index_args = get_index_args(args=args)

    # common validations for all types of installs
    validate_install_command(
        prefix=prefix,
        command=command,
        frozen_override_prompt=getattr(args, "_frozen_override_prompt", None),
    )

    if context.use_only_tar_bz2:
        args.repodata_fns = ("repodata.json",)

    env, fpath_envs_map = Environment.from_cli_with_file_envs(
        args=args,
        add_default_packages=command == "create" and not args.no_default_packages,
    )

    if isupdate and env.explicit_packages:
        raise CondaUpdatePackageError(env.explicit_packages)

    if environment_validator := getattr(args, "_validate_environment", None):
        environment_validator(env)

    # for 'conda update' make sure the requested specs exist in the prefix
    # and are name-only specs
    if isupdate and env.config.update_modifier != UpdateModifier.UPDATE_ALL:
        ensure_update_specs_exist(prefix=env.prefix, specs=env.requested_packages)

    if explicit_validator := getattr(args, "_validate_explicit_packages", None):
        explicit_validator(env.explicit_packages)

    # install explicit specs
    if len(env.explicit_packages) > 0 and len(env.requested_packages) == 0:
        if context.download_only:
            raise CondaExitZero("Explicit packages downloaded to the package cache.")
        return install_explicit_packages(env.explicit_packages, env.prefix)

    repodata_fns = args.repodata_fns
    if not repodata_fns:
        repodata_fns = list(env.config.repodata_fns)
    if REPODATA_FN not in repodata_fns:
        repodata_fns.append(REPODATA_FN)

    # This helps us differentiate between an update, the --freeze-installed option, and the retry
    # behavior in our initial fast frozen solve
    _should_retry_unfrozen = (
        getattr(args, "update_modifier", NULL)
        not in (UpdateModifier.FREEZE_INSTALLED, UpdateModifier.UPDATE_SPECS)
    ) and not newenv

    if isinstall and args.update_modifier == NULL:
        update_modifier = UpdateModifier.FREEZE_INSTALLED
    else:
        update_modifier = env.config.update_modifier
    deps_modifier = env.config.deps_modifier

    for repodata_fn in Repodatas(
        repodata_fns,
        index_args,
        (UnsatisfiableError, SpecsConfigurationConflictError, SystemExit),
    ):
        with repodata_fn as repodata:
            solver_backend = context.plugin_manager.get_cached_solver_backend()
            solver = solver_backend(
                prefix,
                env.config.channels,
                context.subdirs,
                specs_to_add=env.requested_packages,
                repodata_fn=repodata,
                command=command,
            )
            try:
                unlink_link_transaction = solver.solve_for_transaction(
                    deps_modifier=deps_modifier,
                    update_modifier=update_modifier,
                    force_reinstall=(
                        getattr(args, "force_reinstall", False)
                        or context.force_reinstall
                        or context.force
                    ),
                    should_retry_solve=(
                        _should_retry_unfrozen or repodata != repodata_fns[-1]
                    ),
                )
            except (UnsatisfiableError, SpecsConfigurationConflictError) as e:
                if not getattr(e, "allow_retry", True):
                    raise e
                if _should_retry_unfrozen:
                    unlink_link_transaction = solver.solve_for_transaction(
                        deps_modifier=deps_modifier,
                        update_modifier=UpdateModifier.UPDATE_SPECS,
                        force_reinstall=(
                            getattr(args, "force_reinstall", False)
                            or context.force_reinstall
                            or context.force
                        ),
                        should_retry_solve=(repodata != repodata_fns[-1]),
                    )
                else:
                    raise e
            except (PackagesNotFoundInChannelsError, PackagesNotFoundInPrefixError):
                # no extra processing for subclasses of PackagesNotFoundError
                raise
            except PackagesNotFoundError as e:
                # If a backend raises the generic error, convert it to a more specific one
                if e.channel_urls:
                    raise PackagesNotFoundInChannelsError(
                        e.packages, e.channel_urls
                    ) from e
                else:
                    raise PackagesNotFoundInPrefixError(
                        e.packages, prefix=prefix
                    ) from e
            except SystemExit as e:
                if not getattr(e, "allow_retry", True):
                    raise e
                if e.args and "could not import" in e.args[0]:
                    raise CondaImportError(str(e))
                raise e

    defer_json = context.json and bool(env.external_packages)

    conda_actions = (
        handle_txn(
            unlink_link_transaction, prefix, args, newenv, defer_json_success=defer_json
        )
        or {}
    )

    if env.external_packages and not context.dry_run and not context.download_only:
        from ..env.installers.base import get_installer
        from ..env.pip_util import get_pip_workdir

        installer_results = {}
        external_envs = [
            (fpath, file_env)
            for fpath, file_env in fpath_envs_map.items()
            if file_env.external_packages
        ]
        pip_sources = []
        for fpath, file_env in external_envs:
            for installer_type, pkg_specs in file_env.external_packages.items():
                if installer_type == "pip":
                    pip_sources.append((fpath, list(pkg_specs), get_pip_workdir(fpath)))
                    continue

                installer = get_installer(installer_type, file=fpath)
                result = installer.install(prefix, list(pkg_specs), args, file_env)
                if result is not None:
                    installer_results[installer_type.upper()] = result

        if pip_sources:
            installer = get_installer("pip", file=pip_sources[0][0])
            result = installer.install(
                prefix,
                [],
                args,
                env,
                requirements_sources=[
                    (pkg_specs, workdir) for _, pkg_specs, workdir in pip_sources
                ],
            )
            if result is not None:
                installer_results["PIP"] = result

        conda_actions.update(installer_results)

    if env.variables:
        PrefixData(prefix).set_environment_env_vars(env.variables)

    if defer_json:
        common.stdout_json_success(prefix=prefix, actions=conda_actions)


def install_clone(args, parser):
    """Executes an install of a new conda environment by cloning."""
    prefix = context.target_prefix
    index_args = get_index_args(args)

    # common validations for all types of installs
    validate_install_command(prefix=prefix, command="create")

    clone(
        args.clone,
        prefix,
        json=context.json,
        quiet=context.quiet,
        index_args=index_args,
    )


def install_revision(args, parser):
    """Install a previous version of a conda environment"""
    prefix = context.target_prefix
    index_args = get_index_args(args)

    # common validations for all types of installs
    validate_install_command(prefix=prefix, command="install")

    # this is sort of a hack.  current_repodata.json may not have any .tar.bz2 files,
    #    because it deduplicates records that exist as both formats.  Forcing this to
    #    repodata.json ensures that .tar.bz2 files are available
    if context.use_only_tar_bz2:
        args.repodata_fns = ("repodata.json",)

    # ensure trash is cleared from existing prefix
    delete_trash(prefix)

    repodata_fns = args.repodata_fns
    if not repodata_fns:
        repodata_fns = list(context.repodata_fns)
    if REPODATA_FN not in repodata_fns:
        repodata_fns.append(REPODATA_FN)

    for repodata_fn in Repodatas(repodata_fns, index_args):
        with repodata_fn as repodata:
            with spinner(f"Collecting package metadata ({repodata})"):
                index = Index(
                    channels=index_args["channel_urls"],
                    prepend=index_args["prepend"],  # --override-channels
                    platform=None,
                    # these options were commented out in the version of this
                    # code bit that used the now-deprecated `get_index` function
                    # we have left them here so that this information is not lost
                    # use_cache=index_args["use_cache"],  # --use-index-cache
                    # unknown=index_args["unknown"],  # --unknown
                    use_local=index_args["use_local"],
                    prefix=prefix,
                    repodata_fn=repodata,
                )
            with spinner(f"Reverting to revision {args.revision}"):
                unlink_link_transaction = revert_actions(prefix, args.revision, index)

    handle_txn(unlink_link_transaction, prefix, args, newenv=False)


def revert_actions(prefix, revision=-1, index: Index | None = None):
    # TODO: If revision raise a revision error, should always go back to a safe revision
    h = History(prefix)
    # TODO: need a History method to get user-requested specs for revision number
    #       Doing a revert right now messes up user-requested spec history.
    #       Either need to wipe out history after ``revision``, or add the correct
    #       history information to the new entry about to be created.
    # TODO: This is wrong!!!!!!!!!!
    user_requested_specs = h.get_requested_specs_map().values()
    try:
        target_state = {
            MatchSpec.from_dist_str(dist_str) for dist_str in h.get_state(revision)
        }
    except IndexError:
        raise CondaIndexError("no such revision: %d" % revision)

    if index is not None:
        index.reload(prefix=True)

    not_found_in_index_specs = set()
    link_precs = set()
    for spec in target_state:
        precs = tuple(prec for prec in index.values() if spec.match(prec))
        if not precs:
            not_found_in_index_specs.add(spec)
        elif len(precs) > 1:
            link_precs.add(_get_best_prec_match(precs))
        else:
            link_precs.add(precs[0])

    if not_found_in_index_specs:
        raise PackagesNotFoundInChannelsError(
            not_found_in_index_specs,
            all_channel_urls(context.channels, context.subdirs),
        )

    final_precs = tuple(PrefixGraph(link_precs).graph)  # toposort
    unlink_precs, link_precs = diff_for_unlink_link_precs(prefix, final_precs)
    setup = PrefixSetup(prefix, unlink_precs, link_precs, (), user_requested_specs, ())
    return UnlinkLinkTransaction(setup)


def handle_txn(
    unlink_link_transaction,
    prefix,
    args,
    newenv,
    remove_op=False,
    defer_json_success=False,
    confirm=True,
) -> dict | None:
    """
    Handles executing an unlink_link_transaction, and reporting changes. If `defer_json_success`
    argument is provided, will return a dict of actions that have been taken as part of the
    transaction.

    :param unlink_link_transaction: transaction to execute, output from the solver
    :param prefix: prefix to execute the transaction on
    :param args: cli args
    :param newenv: boolean noting that the environment is being created for the first time
    :param remove_op: defaults to false, boolean noting that the user is requesting to remove
                      a package from the environment
    :param defer_json_success: when true, will return the set of actions executed in dict form
    :param confirm: defaults to true; when false, skip the transaction summary and the
                    confirmation prompt
    """
    if transaction_validator := getattr(args, "_validate_transaction", None):
        transaction_validator(unlink_link_transaction)

    if unlink_link_transaction.nothing_to_do:
        if remove_op:
            # No packages found to remove from environment
            raise PackagesNotFoundInPrefixError(args.package_names, prefix=prefix)
        elif not newenv:
            if context.json:
                if defer_json_success:
                    return {}
                common.stdout_json_success(
                    message="All requested packages already installed."
                )
            else:
                get_reporter().send(
                    NothingToDoEvent(
                        message="All requested packages already installed.",
                        prefix=str(prefix),
                    )
                )
            return None

    if not context.json and confirm:
        unlink_link_transaction.report_transaction_summary()
        confirm_yn()

    elif context.dry_run:
        actions = unlink_link_transaction._make_legacy_action_groups()[0]
        common.stdout_json_success(prefix=prefix, actions=actions, dry_run=True)
        raise DryRunExit()

    try:
        unlink_link_transaction.download_and_extract()
        if context.download_only:
            raise CondaExitZero(
                "Package caches prepared. UnlinkLinkTransaction cancelled with "
                "--download-only option."
            )
        unlink_link_transaction.execute()

    except SystemExit as e:
        raise CondaSystemExit("Exiting", e)

    if newenv:
        if context.subdir != context._native_subdir():
            set_keys(
                ("subdir", context.subdir),
                path=Path(prefix, DEFAULT_CONDARC_FILENAME),
            )

    if context.json:
        actions = unlink_link_transaction._make_legacy_action_groups()[0]
        if defer_json_success:
            return actions
        common.stdout_json_success(prefix=prefix, actions=actions)
