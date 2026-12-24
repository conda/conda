# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""Entry point for all conda subcommands."""

import sys


def init_loggers():

    from ..base.context import context
    from ..gateways.logging import initialize_logging, set_log_level

    initialize_logging()

    # set log_level
    set_log_level(context.log_level)


def main_subshell(*args, post_parse_hook=None, **kwargs):
    """Entrypoint for the "subshell" invocation of CLI interface. E.g. `conda create`."""
    from argparse import REMAINDER

    # defer import here so it doesn't hit the 'conda shell.*' subcommands paths
    from ..base.context import context
    from .conda_argparse import do_call, generate_parser, generate_pre_parser

    args = args or ["--help"]
    separator = args.index("--") if "--" in args else len(args)

    pre_parser = generate_pre_parser(add_help=False)
    # Plugin selection is global. Do not interpret child arguments in `conda run`.
    pre_parser.add_argument("_command_args", nargs=REMAINDER)
    args_subset = args[:separator]
    pre_args, _ = pre_parser.parse_known_args(args_subset)
    del pre_args._command_args
    # Preserve logging and JSON options supplied after the subcommand.
    logging_parser = generate_pre_parser(add_help=False, with_plugins=False)
    logging_args, _ = logging_parser.parse_known_args(args_subset)
    vars(pre_args).update(vars(logging_args))

    # the arguments that we want to pass to the main parser later on
    override_args = {
        "json": pre_args.json,
        "debug": pre_args.debug,
        "trace": pre_args.trace,
        "verbosity": pre_args.verbosity,
    }

    context.__init__(argparse_args=pre_args)
    if context.no_plugins:
        context.plugin_manager.disable_external_plugins(
            except_plugins=pre_args.enabled_plugins,
        )
    elif pre_args.disabled_plugins or pre_args.enabled_plugins:
        context.plugin_manager.disable_plugins(
            pre_args.disabled_plugins,
            except_plugins=pre_args.enabled_plugins,
        )

    parser = generate_parser(add_help=True)
    # Accumulating actions must not append to the selections from pre-parsing.
    del pre_args.enabled_plugins
    del pre_args.disabled_plugins
    args = parser.parse_args(args, override_args=override_args, namespace=pre_args)

    # Plugin imports may reset context, so load them before applying parsed arguments.
    context.plugin_manager
    context.__init__(argparse_args=args)
    init_loggers()

    # used with main_pip.py
    if post_parse_hook:
        post_parse_hook(args, parser)

    exit_code = do_call(args, parser)
    if isinstance(exit_code, int):
        return exit_code
    elif hasattr(exit_code, "rc"):
        return exit_code.rc


def main_sourced(shell, *args, **kwargs):
    """Entrypoint for the "sourced" invocation of CLI interface. E.g. `conda activate`."""
    shell = shell.replace("shell.", "", 1)

    # This is called any way later in conda.activate, so no point in removing it
    from ..base.context import context
    from ..common.compat import on_win

    context.__init__()

    from ..activate import _build_activator_cls

    try:
        activator_cls = _build_activator_cls(shell)
    except KeyError:
        from ..exceptions import CondaError

        raise CondaError(f"{shell} is not a supported shell.")

    activator = activator_cls(args)
    result = activator.execute()

    # Fix line endings for shells that need it on Windows
    if on_win and activator.needs_line_ending_fix:
        result = result.replace("\r", "")
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")

    print(result, end="")
    return 0


def main(*args, **kwargs):
    # conda.common.compat contains only stdlib imports
    from ..common.compat import ensure_text_type

    # cleanup argv
    args = args or sys.argv[1:]  # drop executable/script
    args = tuple(ensure_text_type(s) for s in args)

    # Fast path: print version without loading the parser or plugin system.
    if args and args[0] in ("-V", "--version"):
        from .. import __version__

        print(f"conda {__version__}")
        return 0

    if args and args[0].strip().startswith("shell."):
        main = main_sourced
    else:
        main = main_subshell

    from ..exception_handler import conda_exception_handler

    return conda_exception_handler(main, *args, **kwargs)
