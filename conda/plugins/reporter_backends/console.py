# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""
Defines a "console" reporter backend.

This reporter backend provides the default output for conda.
"""

from __future__ import annotations

import logging
import sys
from errno import EPIPE, ESHUTDOWN
from itertools import cycle
from textwrap import indent
from threading import Event, Thread
from time import sleep
from typing import TYPE_CHECKING

from ...base.constants import (
    DEFAULT_CONSOLE_REPORTER_BACKEND,
)
from ...base.context import context
from ...common.io import swallow_broken_pipe
from ...common.path import paths_equal
from ...common.terminal import is_tty, term_dumb
from ...core.prefix_data import PrefixData
from ...deprecations import deprecated
from ...exceptions import CondaError
from ...gateways.streams import redact_token_urls
from ...notices.views import format_more_notices_message, format_notices
from ...utils import human_bytes
from .. import hookimpl
from ..types import (
    CondaReporterBackend,
    ProgressBarBase,
    ReporterRendererBase,
    SpinnerBase,
)
from .events import (
    ActivationHintEvent,
    CloneInfoEvent,
    DetailViewEvent,
    EnvironmentRemovalEvent,
    FetchSectionEndEvent,
    FetchSectionStartEvent,
    FetchTaskEndEvent,
    FetchTaskProgressEvent,
    FetchTaskStartEvent,
    NothingToDoEvent,
    NoticesEvent,
    PackageMessagesEvent,
    RenderDataEvent,
    SpinnerEndEvent,
    SpinnerStartEvent,
    StructuredDataEvent,
    TextEvent,
    TransactionSummaryEvent,
)

if TYPE_CHECKING:
    from collections.abc import Iterable
    from typing import Any

    from ...common.path import PathType
    from .events import Event as ReporterEvent

logger = logging.getLogger(__name__)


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


def _format_detail_view(data: dict[str, str | int | bool]) -> str:
    longest_header = max(map(len, data.keys()))
    table_parts = [
        f" {header:>{longest_header}} : {value}" for header, value in data.items()
    ]

    # leading and trailing newlines
    return "\n" + "\n".join(table_parts) + "\n\n"


def _format_fetch_description(name: str, version: str, size: int | None) -> str:
    description = f"{name}-{version}" if version else name
    size_str = size and human_bytes(size) or ""
    if description:
        description = "%-20.20s | " % description
    if size_str:
        description += "%-9s | " % size_str
    return description


def _format_package_messages(event: PackageMessagesEvent) -> str:
    if event.phase == "post_link":
        return "".join(f"{content}\n" for _, content in event.messages)
    parts = ["\n\nThe following PRELINK MESSAGES are INCLUDED:\n\n\n"]
    for name, content in event.messages:
        parts.append(f"  File {name}:\n\n")
        parts.append(f"{indent(content, '  ')}\n")
        parts.append("\n")
    return "".join(parts)


class ConsoleReporterRenderer(ReporterRendererBase):
    """
    Default implementation for console reporting in conda
    """

    def __init__(self) -> None:
        self._fetch_bars: dict[int, ProgressBarBase] = {}
        self._spinners: dict[str, SpinnerBase] = {}

    def handle(self, event: ReporterEvent) -> None:
        match event:
            case RenderDataEvent():
                self._render_data(event)
            case DetailViewEvent():
                self._render_detail_view(event)
            case StructuredDataEvent():
                sys.stdout.write(self.structured_data(event))
            case TextEvent():
                sys.stdout.write(self.text(event))
            case SpinnerStartEvent():
                self._spinner_start(event)
            case SpinnerEndEvent():
                self._spinner_end(event)
            case FetchSectionStartEvent():
                self._fetch_section_start(event)
            case FetchTaskStartEvent():
                self._fetch_task_start(event)
            case FetchTaskProgressEvent():
                self._fetch_task_progress(event)
            case FetchTaskEndEvent():
                self._fetch_task_end(event)
            case FetchSectionEndEvent():
                self._fetch_section_end(event)
            case TransactionSummaryEvent():
                self._transaction_summary(event)
            case NothingToDoEvent():
                self._nothing_to_do(event)
            case PackageMessagesEvent():
                self._package_messages(event)
            case ActivationHintEvent():
                self._activation_hint(event)
            case EnvironmentRemovalEvent():
                self._environment_removal(event)
            case CloneInfoEvent():
                self._clone_info(event)
            case NoticesEvent():
                self._notices(event)
            case _:
                logger.debug("No handler for %s; ignoring", type(event).__name__)

    def _package_messages(self, event: PackageMessagesEvent) -> None:
        sys.stdout.write(_format_package_messages(event))

    def _activation_hint(self, event: ActivationHintEvent) -> None:
        name = event.env_name_or_prefix
        if " " in name:
            name = f'"{name}"'
        sys.stdout.write(
            "#\n"
            "# To activate this environment, use\n"
            "#\n"
            f"#     $ conda activate {name}\n"
            "#\n"
            "# To deactivate an active environment, use\n"
            "#\n"
            "#     $ conda deactivate\n"
            "\n"
        )

    def _environment_removal(self, event: EnvironmentRemovalEvent) -> None:
        match event.reason:
            case "existing":
                text = f"Removing existing environment at '{event.prefix}'.\n"
            case "all":
                text = f"\nRemove all packages in environment {event.prefix}:\n\n"
            case "empty":
                text = f"No conda packages found in {event.prefix}.\n"
        sys.stdout.write(redact_token_urls(text))

    def _clone_info(self, event: CloneInfoEvent) -> None:
        if event.source is not None:
            sys.stdout.write(f"Source:      {event.source}\n")
        if event.destination is not None:
            sys.stdout.write(f"Destination: {event.destination}\n")
        if event.packages is not None:
            sys.stdout.write(f"Packages: {event.packages}\n")
        if event.files is not None:
            sys.stdout.write(f"Files: {event.files}\n")

    def _notices(self, event: NoticesEvent) -> None:
        sys.stdout.write(format_notices(event.channel_notices))
        sys.stdout.write(format_more_notices_message(event.hidden_count))

    def _render_data(self, event: RenderDataEvent) -> None:
        text = str(event.data)
        sys.stdout.write(text if text.endswith("\n") else f"{text}\n")

    def _render_detail_view(self, event: DetailViewEvent) -> None:
        sys.stdout.write(_format_detail_view(event.data))

    def _transaction_summary(self, event: TransactionSummaryEvent) -> None:
        from ...core.link import format_transaction_summary

        sys.stdout.write(f"{format_transaction_summary(event)}\n")

    def _nothing_to_do(self, event: NothingToDoEvent) -> None:
        sys.stdout.write(f"\n# {event.message}\n\n")

    def _spinner_start(self, event: SpinnerStartEvent) -> None:
        spinner_cls = QuietSpinner if self.animations_disabled else Spinner
        spinner = spinner_cls(event.message, event.fail_message)
        self._spinners[event.message] = spinner
        spinner.__enter__()

    def _spinner_end(self, event: SpinnerEndEvent) -> None:
        if (spinner := self._spinners.pop(event.message, None)) is not None:
            if event.success:
                spinner.__exit__(None, None, None)
            else:
                spinner.__exit__(Exception, None, None)

    def _fetch_section_start(self, event: FetchSectionStartEvent) -> None:
        self._fetch_bars.clear()
        if not context.verbose and not context.quiet and not context.json:
            print(
                "\nDownloading and Extracting Packages:",
                end="\n" if is_tty() and not term_dumb() else " ...working...",
            )

    def _fetch_task_start(self, event: FetchTaskStartEvent) -> None:
        description = _format_fetch_description(event.name, event.version, event.size)
        bar_cls = (
            QuietProgressBar
            if context.verbose or self.animations_disabled
            else TQDMProgressBar
        )
        self._fetch_bars[event.task_id] = bar_cls(description, leave=False)

    def _fetch_task_progress(self, event: FetchTaskProgressEvent) -> None:
        if (bar := self._fetch_bars.get(event.task_id)) is not None:
            bar.update_to(event.fraction)

    def _fetch_task_end(self, event: FetchTaskEndEvent) -> None:
        if (bar := self._fetch_bars.get(event.task_id)) is not None:
            if event.success:
                bar.finish()
            bar.refresh()

    def _fetch_section_end(self, event: FetchSectionEndEvent) -> None:
        for bar in self._fetch_bars.values():
            bar.close()
        self._fetch_bars.clear()
        if not context.verbose and not context.quiet and not context.json:
            if is_tty() and not term_dumb():
                print("\r")
            else:
                print(" done")

    @deprecated(
        "27.3",
        "27.9",
        addendum="Handle `RenderDataEvent` in `handle` instead.",
    )
    def render(self, data: Any, **kwargs) -> str:
        text = str(data)
        # trailing newline
        return text if text.endswith("\n") else f"{text}\n"

    @deprecated(
        "27.3",
        "27.9",
        addendum="Use `DetailViewEvent` instead.",
    )
    def detail_view(self, data: dict[str, str | int | bool], **kwargs) -> str:
        return _format_detail_view(data)

    def structured_data(self, data) -> str:
        """Generic tabular renderer driven entirely by the event's payload/fields/formats.

        No field names are special-cased here: active/frozen/size/prefix are
        all rendered through :func:`~.formatters.format_value` using whatever
        spec ``data.formats`` provides.  The caller (e.g.
        :meth:`~conda.cli.main_info.InfoRenderer._envs_component`) is
        responsible for supplying a preceding
        :class:`~conda.plugins.reporter_backends.events.TextEvent` for any
        header lines.

        Layout:
        - Each column is padded to the maximum cell width in that column
          (minimum width 1).  The first column has a minimum width of 20.
        - The last column is never padded (left-aligned, raw value).
        - Columns are space-joined.
        - Output is ``"\\n" + rows + "\\n\\n"`` when rows are present, else
          ``"\\n\\n"``.
        """
        from .formatters import format_value

        rows_cells: list[list[str]] = []
        for key, row in data.payload.items():
            cells = []
            for field_name in data.fields:
                value = key if field_name == "key" else row.get(field_name)
                cells.append(format_value(value, data.formats.get(field_name)))
            rows_cells.append(cells)

        row_lines: list[str] = []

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
                row_lines.append(" ".join(padded))

        return ("\n" + "\n".join(row_lines) if row_lines else "") + "\n\n"

    @staticmethod
    @deprecated(
        "27.3",
        "27.9",
        addendum="Use `StructuredDataEvent` instead.",
    )
    def envs_list(prefixes: Iterable[PathType | PrefixData], **kwargs) -> str:
        show_size = kwargs.get("show_size", False)

        output = [
            "# conda environments:",
            "#",
            "# * -> active",
            "# + -> frozen",
        ]

        def disp_env(prefix: PrefixData) -> str:
            active = (
                "*"
                if context.active_prefix
                and paths_equal(prefix.prefix_path, context.active_prefix)
                else " "
            )
            frozen = "+" if prefix.is_frozen() else " "
            if show_size:
                size_str = human_bytes(prefix.size())
                return f"{prefix.name:20} {active} {frozen} {size_str:>10} {prefix.prefix_path}"
            else:
                return f"{prefix.name:20} {active} {frozen} {prefix.prefix_path}"

        for env_prefix in prefixes:
            if not isinstance(env_prefix, PrefixData):
                env_prefix = PrefixData(env_prefix)
            output.append(disp_env(env_prefix))

        # leading and trailing newlines
        return "\n" + "\n".join(output) + "\n\n"

    @property
    def animations_disabled(self) -> bool:
        """True when progress bars/spinners should be suppressed."""
        return context.quiet or not is_tty() or term_dumb()

    @deprecated(
        "27.3",
        "27.9",
        addendum="Use the `FetchTask*Event` events instead.",
    )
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

    @deprecated(
        "27.3",
        "27.9",
        addendum="Use `SpinnerStartEvent` and `SpinnerEndEvent` instead.",
    )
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
