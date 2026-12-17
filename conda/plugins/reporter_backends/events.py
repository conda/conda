# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""
Event types for structured reporter dispatch.

Events are plain frozen dataclasses so they stay picklable and can be
forwarded across process boundaries without carrying callables.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Event:
    """Frozen base class for all reporter events."""


@dataclass(frozen=True)
class StructuredDataEvent(Event):
    """
    A tabular-data event that any command producing rows can send.

    ``payload`` carries the full data; ``fields`` selects which keys to
    display and in what order; ``formats`` maps field names to formatter
    names (strings, never callables, so the event stays picklable).
    """

    payload: list[dict]
    """One dict per row; each dict maps field name to a plain value."""

    fields: list[str]
    """Which payload keys to display, in display order (may be a subset)."""

    formats: dict[str, str]
    """Field name -> formatter name (representation hints for renderers)."""
