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
            sys.stdout.write(self.structured_data(event))

    def structured_data(self, data) -> str:
        """Generic tabular renderer driven entirely by the event's payload/fields/formats/header.

        No field names are special-cased here: active/frozen/size/prefix are
        all rendered through :func:`~.formatters.format_value` using whatever
        spec ``data.formats`` provides.  The caller (e.g.
        :meth:`~conda.cli.main_info.InfoRenderer._envs_component`) is
        responsible for supplying appropriate format specs.

        Layout:
        - Each column is padded to the maximum cell width in that column
          (minimum width 1).  The first column has a minimum width of 20.
        - The last column is never padded (left-aligned, raw value).
        - Columns are space-joined; ``data.header`` lines precede the rows.
        - Output is wrapped in a leading ``"\\n"`` and a trailing ``"\\n\\n"``.
        """
        from .formatters import format_value

        # Build cell values for all rows
        rows_cells: list[list[str]] = []
        for key, row in data.payload.items():
            cells = []
            for field_name in data.fields:
                value = key if field_name == "key" else row.get(field_name)
                cells.append(format_value(value, data.formats.get(field_name)))
            rows_cells.append(cells)

        lines = list(data.header)

        if rows_cells:
            n_cols = len(data.fields)
            col_widths = []
            for c in range(n_cols):
                min_w = 20 if c == 0 else 1
                w = max(min_w, max(len(cells[c]) for cells in rows_cells))
                col_widths.append(w)

            for cells in rows_cells:
                padded = []
                for c, cell in enumerate(cells):
                    if c < n_cols - 1:
                        padded.append(cell.ljust(col_widths[c]))
                    else:
                        padded.append(cell)
                lines.append(" ".join(padded))

        return "\n" + "\n".join(lines) + "\n\n"

    @staticmethod
    def envs_list(data, **kwargs) -> str:
        """Render an iterable of prefix path strings or PrefixData instances.

        This is the legacy rendering path for callers that pass prefix paths
        directly (e.g. ``conda info --envs`` tests) and for third-party
        reporter backends that only implement ``envs_list``.  It does not
        accept a :class:`~conda.plugins.reporter_backends.events.StructuredDataEvent`;
        use :meth:`structured_data` for that.
        """
        from ...core.prefix_data import PrefixData

        output = [
            "# conda environments:",
            "#",
            "# * -> active",
            "# + -> frozen",
        ]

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
