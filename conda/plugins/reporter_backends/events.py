# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""
Event types used to communicate with reporter backends.

Events are immutable data objects sent through
:meth:`conda.reporters.CondaReporter.send`, which hands each event to
:meth:`conda.plugins.types.ReporterRendererBase.handle`.
"""

from __future__ import annotations

from dataclasses import dataclass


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
