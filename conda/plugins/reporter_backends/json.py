# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""
Defines a JSON reporter backend

This reporter backend is used to provide JSON strings for output rendering. It is
essentially just a wrapper around ``conda.common.serialize.json.dumps``.
"""

from __future__ import annotations

import logging
import sys
from threading import RLock
from typing import TYPE_CHECKING

from ...base.constants import DEFAULT_JSON_REPORTER_BACKEND
from ...base.context import context
from ...common.io import swallow_broken_pipe
from ...common.serialize import json
from ...common.terminal import is_tty, term_dumb
from ...deprecations import deprecated
from .. import hookimpl
from ..types import (
    CondaReporterBackend,
    ProgressBarBase,
    ReporterRendererBase,
    SpinnerBase,
)
from .console import _format_package_messages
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
    from typing import Any

    from .events import Event

logger = logging.getLogger(__name__)


class JSONProgressBar(ProgressBarBase):
    """
    Progress bar that outputs JSON to stdout
    """

    def __init__(
        self,
        description: str,
        enabled: bool = True,
        **kwargs,
    ):
        super().__init__(description)
        self.enabled = enabled

    def update_to(self, fraction) -> None:
        with self.get_lock():
            if self.enabled:
                sys.stdout.write(
                    f'{{"fetch":"{self.description}","finished":false,"maxval":1,"progress":{fraction:f}}}\n\0'
                )

    def refresh(self):
        pass

    @swallow_broken_pipe
    def close(self):
        with self.get_lock():
            if self.enabled:
                sys.stdout.write(
                    f'{{"fetch":"{self.description}","finished":true,"maxval":1,"progress":1}}\n\0'
                )
                sys.stdout.flush()

    @classmethod
    def get_lock(cls):
        """
        Used for our own sys.stdout.write/flush calls
        """
        if not hasattr(cls, "_lock"):
            cls._lock = RLock()
        return cls._lock


class JSONReporterRenderer(ReporterRendererBase):
    """
    Default implementation for JSON reporting in conda
    """

    def __init__(self) -> None:
        self._fetch_bars: dict[int, JSONProgressBar] = {}

    def handle(self, event: Event) -> None:
        match event:
            case RenderDataEvent():
                self._render_data(event)
            case DetailViewEvent():
                self._render_detail_view(event)
            case StructuredDataEvent():
                sys.stdout.write(self.structured_data(event))
            case TextEvent():
                sys.stdout.write(self.text(event))
            case (
                SpinnerStartEvent()
                | SpinnerEndEvent()
                | TransactionSummaryEvent()
                | NothingToDoEvent()
                | ActivationHintEvent()
                | CloneInfoEvent()
                | EnvironmentRemovalEvent()
            ):
                # Human-oriented events are intentionally silent in JSON output.
                pass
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
            case PackageMessagesEvent():
                self._package_messages(event)
            case NoticesEvent():
                self._notices(event)
            case _:
                logger.debug("No handler for %s; ignoring", type(event).__name__)

    def _package_messages(self, event: PackageMessagesEvent) -> None:
        sys.stderr.write(_format_package_messages(event))

    def _notices(self, event: NoticesEvent) -> None:
        notices = [notice.to_dict() for notice in event.channel_notices]
        sys.stdout.write(f"{json.dumps(notices)}\n")

    def _render_data(self, event: RenderDataEvent) -> None:
        sys.stdout.write(json.dumps(event.data))

    def _render_detail_view(self, event: DetailViewEvent) -> None:
        sys.stdout.write(json.dumps(event.data))

    def _fetch_section_start(self, event: FetchSectionStartEvent) -> None:
        self._fetch_bars.clear()

    def _fetch_task_start(self, event: FetchTaskStartEvent) -> None:
        description = f"{event.name}-{event.version}" if event.version else event.name
        # Match the legacy gating: fetch progress must never pollute stdout when
        # output is quiet or not attached to a terminal (e.g. CI, piped output).
        enabled = (
            not context.verbose and not context.quiet and is_tty() and not term_dumb()
        )
        self._fetch_bars[event.task_id] = JSONProgressBar(description, enabled=enabled)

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

    @deprecated(
        "27.3",
        "27.9",
        addendum="Handle `RenderDataEvent` in `handle` instead.",
    )
    def render(self, data: Any, **kwargs) -> str:
        return json.dumps(data)

    @deprecated(
        "27.3",
        "27.9",
        addendum="Use `DetailViewEvent` instead.",
    )
    def detail_view(self, data: dict[str, str | int | bool], **kwargs) -> str:
        return json.dumps(data)

    @deprecated(
        "27.3",
        "27.9",
        addendum="Use `StructuredDataEvent` instead.",
    )
    def envs_list(
        self, data: list[str] | dict[str, dict[str, str | bool | None]], **kwargs
    ) -> str:
        if isinstance(data, (list, tuple)):
            return json.dumps({"envs": data})
        return json.dumps(data)

    def structured_data(self, data: StructuredDataEvent) -> str:
        return json.dumps({"envs": list(data.payload)})

    def text(self, data: TextEvent) -> str:
        """Omit human-oriented text so that stdout stays valid JSON."""
        return ""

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
        return JSONProgressBar(description, **kwargs)

    @deprecated(
        "27.3",
        "27.9",
        addendum="Use `SpinnerStartEvent` and `SpinnerEndEvent` instead.",
    )
    def spinner(self, message: str, fail_message: str = "failed\n") -> SpinnerBase:
        return JSONSpinner(message, fail_message)

    def prompt(
        self, message: str = "Proceed", choices=("yes", "no"), default: str = "yes"
    ) -> str:
        """
        For this class, we want this method to do nothing
        """


class JSONSpinner(SpinnerBase):
    """
    This class for a JSONSpinner does nothing because we do not want to include this output.
    """

    def __enter__(self):
        pass

    def __exit__(self, exc_type, exc_val, exc_tb):
        pass


@hookimpl(
    tryfirst=True
)  # make sure the default json reporter backend can't be overridden
def conda_reporter_backends():
    """
    Reporter backend for JSON

    This is the default reporter backend that returns objects as JSON strings.
    """
    yield CondaReporterBackend(
        name=DEFAULT_JSON_REPORTER_BACKEND,
        description="Default implementation for JSON reporting in conda",
        renderer=JSONReporterRenderer,
    )
