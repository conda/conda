# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""
Defines a "console" reporter backend.

This reporter backend provides the default output for conda.
"""

from __future__ import annotations

import sys
from errno import EPIPE, ESHUTDOWN
from itertools import cycle
from threading import Event, Thread
from time import sleep
from typing import TYPE_CHECKING

from ...base.constants import (
    DEFAULT_CONSOLE_REPORTER_BACKEND,
)
from ...base.context import context
from ...common.io import swallow_broken_pipe
from ...common.terminal import is_tty, term_dumb
from ...exceptions import CondaError
from .. import hookimpl
from ..types import (
    CondaReporterBackend,
    ProgressBarBase,
    ReporterRendererBase,
    SpinnerBase,
)

if TYPE_CHECKING:
    from typing import Any


class QuietProgressBar(ProgressBarBase):
    """
    Progress bar class used when no output should be printed
    """

    def update_to(self, fraction) -> None:
        pass

    def refresh(self) -> None:
        pass

    def close(self) -> None:
        pass


class TQDMProgressBar(ProgressBarBase):
    """
    Progress bar class used for tqdm progress bars
    """

    def __init__(
        self,
        description: str,
        position=None,
        leave=True,
        **kwargs,
    ) -> None:
        super().__init__(description)

        self.enabled = True

        bar_format = "{desc}{bar} | {percentage:3.0f}% "

        try:
            self.pbar = self._tqdm(
                desc=description,
                bar_format=bar_format,
                ascii=True,
                total=1,
                file=sys.stdout,
                position=position,
                leave=leave,
            )
        except OSError as e:
            if e.errno in (EPIPE, ESHUTDOWN):
                self.enabled = False
            else:
                raise

    def update_to(self, fraction) -> None:
        try:
            if self.enabled:
                self.pbar.update(fraction - self.pbar.n)
        except OSError as e:
            if e.errno in (EPIPE, ESHUTDOWN):
                self.enabled = False
            else:
                raise

    @swallow_broken_pipe
    def close(self) -> None:
        if self.enabled:
            self.pbar.close()

    def refresh(self) -> None:
        if self.enabled:
            self.pbar.refresh()

    @staticmethod
    def _tqdm(*args, **kwargs):
        """Deferred import so it doesn't hit the `conda activate` paths."""
        from tqdm.auto import tqdm

        return tqdm(*args, **kwargs)


class Spinner(SpinnerBase):
    spinner_cycle = cycle("/-\\|")

    def __init__(self, message, fail_message="failed\n"):
        super().__init__(message, fail_message)

        self.show_spin: bool = True
        self._stop_running = Event()
        self._spinner_thread = Thread(target=self._start_spinning)
        self._indicator_length = len(next(self.spinner_cycle)) + 1
        self.fh = sys.stdout

    def start(self):
        self._spinner_thread.start()

    def stop(self):
        self._stop_running.set()
        self._spinner_thread.join()
        self.show_spin = False

    def _start_spinning(self):
        try:
            while not self._stop_running.is_set():
                self.fh.write(next(self.spinner_cycle) + " ")
                self.fh.flush()
                sleep(0.10)
                self.fh.write("\b" * self._indicator_length)
        except OSError as e:
            if e.errno in (EPIPE, ESHUTDOWN):
                self.stop()
            else:
                raise

    @swallow_broken_pipe
    def __enter__(self):
        sys.stdout.write(f"{self.message}: ")
        sys.stdout.flush()
        self.start()

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.stop()
        with swallow_broken_pipe:
            if exc_type or exc_val:
                sys.stdout.write(self.fail_message)
            else:
                sys.stdout.write("done\n")
            sys.stdout.flush()


class QuietSpinner(SpinnerBase):
    def __enter__(self):
        sys.stdout.write(f"{self.message}: ")
        sys.stdout.flush()

        sys.stdout.write("...working... ")
        sys.stdout.flush()

    def __exit__(self, exc_type, exc_val, exc_tb):
        with swallow_broken_pipe:
            if exc_type or exc_val:
                sys.stdout.write(self.fail_message)
            else:
                sys.stdout.write("done\n")
            sys.stdout.flush()


class ConsoleReporterRenderer(ReporterRendererBase):
    """
    Default implementation for console reporting in conda
    """

    def render(self, data: Any, **kwargs) -> str:
        text = super().render(data, **kwargs)
        # trailing newline
        return text if text.endswith("\n") else f"{text}\n"

    def detail_view(self, data: dict[str, str | int | bool], **kwargs) -> str:
        table_parts = []
        longest_header = max(map(len, data.keys()))

        for header, value in data.items():
            table_parts.append(f" {header:>{longest_header}} : {value}")

        # leading and trailing newlines
        return "\n" + "\n".join(table_parts) + "\n\n"

    def handle(self, event) -> None:
        """Render a StructuredDataEvent to stdout without engine calls."""
        from .events import StructuredDataEvent

        if isinstance(event, StructuredDataEvent):
            sys.stdout.write(self.envs_list(event))

    @staticmethod
    def envs_list(data, **kwargs) -> str:
        """Render the environments list.

        Accepts either a :class:`~conda.plugins.reporter_backends.events.StructuredDataEvent`
        (new path, engine-free) or an iterable of path strings (legacy path for callers
        that have not migrated to the event-dispatch API).
        """
        from .events import StructuredDataEvent

        output = [
            "# conda environments:",
            "#",
            "# * -> active",
            "# + -> frozen",
        ]

        if isinstance(data, StructuredDataEvent):
            from .formatters import format_value

            for row in data.payload:
                parts = []
                for field in data.fields:
                    if field == "name":
                        parts.append(f"{row.get('name', ''):20}")
                    elif field == "active":
                        parts.append("*" if row.get("active") else " ")
                    elif field == "frozen":
                        parts.append("+" if row.get("frozen") else " ")
                    elif field == "size":
                        size_str = format_value(
                            row.get("size"), data.formats.get("size")
                        )
                        parts.append(f"{size_str:>10}")
                    else:
                        parts.append(
                            format_value(row.get(field), data.formats.get(field))
                        )
                output.append(" ".join(parts))
        else:
            # Legacy path: iterable of prefix path strings or PrefixData instances.
            # Uses PrefixData so that name, active, and frozen match the data that
            # _info_dict_envs_details pre-computes for the event path; keeping both
            # paths aligned means test_info_envs continues to pass unchanged.
            from ...core.prefix_data import PrefixData

            for env_prefix in data:
                if not isinstance(env_prefix, PrefixData):
                    env_prefix = PrefixData(env_prefix)
                active = "*" if env_prefix.is_active else " "
                frozen = "+" if env_prefix.is_frozen() else " "
                output.append(
                    f"{env_prefix.name:20} {active} {frozen} {env_prefix.prefix_path}"
                )

        # leading and trailing newlines
        return "\n" + "\n".join(output) + "\n\n"

    @property
    def animations_disabled(self) -> bool:
        """True when progress bars/spinners should be suppressed."""
        return context.quiet or not is_tty() or term_dumb()

    def progress_bar(
        self,
        description: str,
        **kwargs,
    ) -> ProgressBarBase:
        """
        Determines whether to return a TQDMProgressBar or QuietProgressBar.

        Animations are suppressed when:
        * ``context.quiet`` is set,
        * the output is not a TTY (e.g. piped to a file), or
        * ``TERM=dumb`` or ``TERM=unknown`` is set.
        """
        if self.animations_disabled:
            return QuietProgressBar(description, **kwargs)
        else:
            return TQDMProgressBar(description, **kwargs)

    def spinner(self, message: str, fail_message: str = "failed\n") -> SpinnerBase:
        """
        Determines whether to return a Spinner or QuietSpinner.

        Animations are suppressed under the same conditions as
        :meth:`progress_bar`.
        """
        if self.animations_disabled:
            return QuietSpinner(message, fail_message)
        else:
            return Spinner(message, fail_message)

    def prompt(self, message="Proceed", choices=("yes", "no"), default="yes") -> str:
        """
        Implementation of a prompt dialog
        """
        if default not in choices:
            raise ValueError(f"Default value '{default}' must be part of `choices`")
        options = []

        for option in choices:
            if option == default:
                options.append(f"[{option[0]}]")
            else:
                options.append(option[0])

        message = "{} ({})? ".format(message, "/".join(options))
        choices = {alt: choice for choice in choices for alt in [choice, choice[0]]}
        choices[""] = default
        while True:
            # raw_input has a bug and prints to stderr, not desirable
            sys.stdout.write(message)
            sys.stdout.flush()
            try:
                user_choice = sys.stdin.readline().strip().lower()
            except OSError as e:
                raise CondaError(f"cannot read from stdin: {e}")
            if user_choice not in choices:
                print(f"Invalid choice: {user_choice}")
            else:
                sys.stdout.write("\n")
                sys.stdout.flush()
                return choices[user_choice]


@hookimpl(
    tryfirst=True
)  # make sure the default console reporter backend can't be overridden
def conda_reporter_backends():
    """
    Reporter backend for console
    """
    yield CondaReporterBackend(
        name=DEFAULT_CONSOLE_REPORTER_BACKEND,
        description="Default implementation for console reporting in conda",
        renderer=ConsoleReporterRenderer,
    )
