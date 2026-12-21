# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""Implementation for `conda plugins install` subcommand."""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from ....base.constants import ROOT_ENV_NAME
from ....base.context import context
from ....cli import main_install
from ....cli.helpers import (
    add_parser_create_install_update,
    add_parser_frozen_env,
    add_parser_prune,
    add_parser_solver,
    add_parser_update_modifiers,
)
from ....common.constants import NULL
from ....core.prefix_data import PrefixData
from .package_validation import (
    require_conda_packages_only,
    require_explicit_plugin_packages,
    require_plugin_transaction,
)

if TYPE_CHECKING:
    from argparse import ArgumentParser, Namespace


HELP = "Install conda plugin packages into the base environment."


def configure_parser(parser: ArgumentParser) -> None:
    parser.description = HELP
    add_parser_frozen_env(parser)

    solver_mode_options, _, _ = add_parser_create_install_update(
        parser, include_only_deps=False
    )
    add_parser_prune(solver_mode_options)
    add_parser_solver(solver_mode_options)
    solver_mode_options.add_argument(
        "--force-reinstall",
        action="store_true",
        default=NULL,
        help="Ensure that any requested plugin package is uninstalled and reinstalled, even if it already exists in the environment.",
    )
    add_parser_update_modifiers(solver_mode_options, include_update_all=False)
    # The running conda loads plugins from base, not from the active environment.
    parser.set_defaults(
        func=execute, _plugin_parser=parser, revision=None, name=ROOT_ENV_NAME
    )


def execute(args: Namespace) -> int:
    args._validate_explicit_packages = require_explicit_plugin_packages
    args._validate_transaction = partial(
        require_plugin_transaction,
        prefetch_link_precs=True,
    )
    args.cmd = "install"
    prefix_data = PrefixData.from_context()
    if (
        context.protect_frozen_envs
        and prefix_data.is_base()
        and prefix_data.is_frozen()
    ):
        args._frozen_override_prompt = (
            "Override the freeze for this plugin installation"
        )
        args._validate_environment = partial(
            require_conda_packages_only, command="install"
        )
        with context._override("auto_update_conda", False):
            return main_install.execute(args, args._plugin_parser)
    return main_install.execute(args, args._plugin_parser)
