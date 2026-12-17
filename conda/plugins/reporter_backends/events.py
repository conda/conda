# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""
Event types for structured reporter dispatch.

Events are plain frozen dataclasses so they stay picklable and can be
forwarded across process boundaries without carrying callables.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Event:
    """Frozen base class for all reporter events."""


@dataclass(frozen=True)
class StructuredDataEvent(Event):
    """
    A tabular-data event that any command producing rows can send.

    ``payload`` is a mapping of row key → row attribute dict; ``fields``
    selects which keys to display and in what order; ``formats`` maps field
    names to formatter specs (strings or picklable tuples, never callables);
    ``header`` carries optional header lines printed above the data rows.

    The reserved field name ``"key"`` renders the mapping key for each row
    (e.g. the environment prefix path) without requiring a matching key in
    the row dict.
    """

    payload: dict[str, dict]
    """Mapping of row key (e.g. env prefix path) → row attribute dict."""

    fields: list[str]
    """Which fields to display, in display order.  ``"key"`` is a reserved
    pseudo-field that renders the mapping key rather than a row attribute."""

    formats: dict[str, str | tuple]
    """Field name → formatter spec.

    A plain string names a registered formatter (e.g. ``"human_bytes"``).
    A tuple ``(formatter_name, *args)`` names a formatter with extra
    positional arguments passed through on each call, e.g.
    ``("mapping", {True: "*"})`` uses the built-in ``mapping`` formatter
    with that dict.  Tuples and plain dicts are picklable, so the event
    remains safe to forward across process boundaries.
    """

    header: tuple[str, ...] = field(default_factory=tuple)
    """Optional header lines printed above the data rows."""
