# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""
Event types used to communicate with reporter backends.

Events are immutable data objects sent through
:meth:`conda.reporters.CondaReporter.send`, which hands each event to
:meth:`conda.plugins.types.ReporterRendererBase.handle`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any, Literal

    from ...models.match_spec import MatchSpec
    from ...models.records import PackageRecord
    from ...notices.types import ChannelNotice

    PrecPair = tuple[PackageRecord, PackageRecord]


@dataclass(frozen=True)
class Event:
    """
    Immutable base class for all reporter events.
    """


@dataclass(frozen=True)
class StructuredDataEvent(Event):
    """
    A tabular-data event that any command producing rows can send.

    ``payload`` maps a row key to a row attribute dict; ``fields`` selects which
    keys to display and in what order; ``formats`` maps field names to formatter
    specs (strings or picklable tuples, never callables).

    The reserved field name ``"key"`` renders the mapping key for each row
    (e.g. the environment prefix path) without requiring a matching key in
    the row dict.
    """

    payload: dict[str, dict]
    """Mapping of row key (e.g. env prefix path) to row attribute dict."""

    fields: list[str]
    """Which fields to display, in display order.  ``"key"`` is a reserved
    pseudo-field that renders the mapping key rather than a row attribute."""

    formats: dict[str, str | tuple]
    """Field name to formatter spec.

    A plain string names a registered formatter (e.g. ``"human_bytes"``).
    A tuple ``(formatter_name, *args)`` names a formatter with extra
    positional arguments passed through on each call, e.g.
    ``("mapping", {True: "*"})`` uses the built-in ``mapping`` formatter
    with that dict.  Tuples and plain dicts are picklable, so the event
    remains safe to forward across process boundaries.
    """


@dataclass(frozen=True)
class TextEvent(Event):
    """A plain-text event carrying a single string to be written verbatim."""

    text: str


@dataclass(frozen=True)
class RenderDataEvent(Event):
    """
    Generic data-render event.

    Args:
        data: The data to render.
        style: Optional renderer style name. ``None`` means plain rendering.
    """

    data: Any
    style: str | None = None


@dataclass(frozen=True)
class DetailViewEvent(Event):
    """
    Render a key/value mapping as a tabular detail view.

    Args:
        data: Mapping of header strings to primitive values.
    """

    data: dict[str, str | int | bool]


@dataclass(frozen=True)
class SpinnerStartEvent(Event):
    """
    Signal that a spinner should start.

    Args:
        message: Label shown next to the spinner.
        fail_message: Text shown when the operation fails.
    """

    message: str
    fail_message: str = "failed\n"


@dataclass(frozen=True)
class SpinnerEndEvent(Event):
    """
    Signal that the spinner with a matching message should stop.

    Args:
        message: Must match the ``message`` of the corresponding start event.
        success: Whether the guarded operation completed without error.
    """

    message: str
    success: bool


@dataclass(frozen=True)
class FetchSectionStartEvent(Event):
    """
    Signal that a fetch-and-extract section is beginning.
    """


@dataclass(frozen=True)
class FetchTaskStartEvent(Event):
    """
    Signal that a single package fetch task is starting.

    Args:
        task_id: Identifier unique within the enclosing fetch section.
        name: Package name.
        version: Package version.
        size: Download size in bytes, or ``None`` if unknown.
    """

    task_id: int
    name: str
    version: str
    size: int | None = None


@dataclass(frozen=True)
class FetchTaskProgressEvent(Event):
    """
    Report progress on an in-flight fetch task.

    Args:
        task_id: Must match a previously sent :class:`FetchTaskStartEvent`.
        fraction: Completion fraction between ``0.0`` and ``1.0``.
    """

    task_id: int
    fraction: float


@dataclass(frozen=True)
class FetchTaskEndEvent(Event):
    """
    Signal that a fetch task has finished.

    Args:
        task_id: Must match a previously sent :class:`FetchTaskStartEvent`.
        success: Whether the task completed without error.
    """

    task_id: int
    success: bool


@dataclass(frozen=True)
class FetchSectionEndEvent(Event):
    """
    Signal that the fetch-and-extract section has finished.

    Args:
        success: Whether all tasks completed without error.
    """

    success: bool


@dataclass(frozen=True)
class TransactionSummaryEvent(Event):
    """
    Summarise the package changes planned for one prefix.

    Mappings are keyed by package ``namekey``.

    Args:
        prefix: Target environment.
        specs_to_remove: Specs requested for removal.
        specs_to_add: Specs requested for installation or update.
        removed_precs: Packages to be removed.
        new_precs: Packages to be newly installed.
        updated_precs: ``(old, new)`` pairs to be updated.
        downgraded_precs: ``(old, new)`` pairs to be downgraded.
        superseded_precs: ``(old, new)`` pairs superseded by another channel.
        revised_precs: ``(old, new)`` pairs with a different build variant.
        fetch_precs: Packages that must be downloaded.
    """

    prefix: str
    specs_to_remove: tuple[MatchSpec, ...] = ()
    specs_to_add: tuple[MatchSpec, ...] = ()
    removed_precs: dict[str, PackageRecord] = field(default_factory=dict)
    new_precs: dict[str, PackageRecord] = field(default_factory=dict)
    updated_precs: dict[str, PrecPair] = field(default_factory=dict)
    downgraded_precs: dict[str, PrecPair] = field(default_factory=dict)
    superseded_precs: dict[str, PrecPair] = field(default_factory=dict)
    revised_precs: dict[str, PrecPair] = field(default_factory=dict)
    fetch_precs: frozenset[PackageRecord] = frozenset()


@dataclass(frozen=True)
class NothingToDoEvent(Event):
    """
    Signal that a transaction has no changes to apply.

    Args:
        message: Human-readable explanation.
        prefix: Target environment, if known.
    """

    message: str
    prefix: str | None = None


@dataclass(frozen=True)
class PackageMessagesEvent(Event):
    """
    Show messages shipped with or produced by packages during linking.

    Args:
        phase: ``"pre_link"`` for ``info/prelink_messages`` files, or ``"post_link"``
            for ``.messages.txt`` written by link scripts.
        messages: ``(name, content)`` pairs; ``name`` is the message file name for
            pre-link messages and empty for post-link messages.
    """

    phase: Literal["pre_link", "post_link"]
    messages: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class ActivationHintEvent(Event):
    """
    Tell the user how to activate a newly created environment.

    Args:
        env_name_or_prefix: Name or path to pass to ``conda activate``.
    """

    env_name_or_prefix: str


@dataclass(frozen=True)
class EnvironmentRemovalEvent(Event):
    """
    Announce that an environment, or its packages, is being removed.

    Args:
        prefix: Target environment.
        reason: ``"existing"`` when ``create`` replaces an existing environment,
            ``"all"`` for ``remove --all``, or ``"empty"`` when the environment
            has no conda packages.
    """

    prefix: str
    reason: Literal["existing", "all", "empty"]


@dataclass(frozen=True)
class CloneInfoEvent(Event):
    """
    Report details about an environment clone. Fields left as ``None`` are not shown.

    Args:
        source: Environment being cloned.
        destination: Environment being created.
        packages: Number of packages to clone.
        files: Number of untracked files to copy.
    """

    source: str | None = None
    destination: str | None = None
    packages: int | None = None
    files: int | None = None


@dataclass(frozen=True)
class NoticesEvent(Event):
    """
    Show channel notices.

    Args:
        channel_notices: Notices to display.
        hidden_count: Number of further notices not shown.
    """

    channel_notices: tuple[ChannelNotice, ...]
    hidden_count: int = 0
