# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""
Built-in value formatters and the ``format_value`` helper.

Formatters are registered through the ``conda_formatters`` plugin hook.
Built-ins shipped here: ``"size"``, ``"human_bytes"``, ``"utc"``, ``"local"``.

Each formatter is a ``Callable[[object], str]`` registered as a
:class:`~conda.plugins.types.CondaFormatter`.  The ``plugins`` list at the
bottom of this module is consumed by
:func:`~conda.plugins.manager.get_plugin_manager` just like
``health_checks.plugins``.
"""

from __future__ import annotations

import datetime
from typing import TYPE_CHECKING

from ...utils import human_bytes as _human_bytes
from .. import hookimpl
from ..types import CondaFormatter

if TYPE_CHECKING:
    from typing import Any


# ---------------------------------------------------------------------------
# Built-in formatter callables
# ---------------------------------------------------------------------------

_SIZE_UNITS = ("B", "KiB", "MiB", "GiB", "TiB")


def _fmt_size(value: object) -> str:
    """Auto-select the best binary unit for a byte count."""
    n = int(value)  # type: ignore[arg-type]
    for unit in _SIZE_UNITS[:-1]:
        if abs(n) < 1024:
            if unit == "B":
                return f"{n} B"
            return f"{n:.1f} {unit}"
        n /= 1024
    # TiB (largest unit)
    return f"{n:.1f} TiB"


def _fmt_human_bytes(value: object) -> str:
    return _human_bytes(int(value))  # type: ignore[arg-type]


def _fmt_utc(value: object) -> str:
    # Accept ISO-8601 strings (as emitted in the envs payload) or epoch seconds.
    if isinstance(value, str):
        dt = datetime.datetime.fromisoformat(value)
    else:
        dt = datetime.datetime.fromtimestamp(float(value), tz=datetime.UTC)  # type: ignore[arg-type]
    return dt.astimezone(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _fmt_local(value: object) -> str:
    # Accept ISO-8601 strings (as emitted in the envs payload) or epoch seconds.
    if isinstance(value, str):
        dt = datetime.datetime.fromisoformat(value)
    else:
        dt = datetime.datetime.fromtimestamp(float(value), tz=datetime.UTC)  # type: ignore[arg-type]
    return dt.astimezone().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------
# Plugin registrations
# ---------------------------------------------------------------------------


class _BuiltinFormatters:
    @hookimpl
    def conda_formatters(self):
        yield CondaFormatter(name="size", formatter=_fmt_size)
        yield CondaFormatter(name="human_bytes", formatter=_fmt_human_bytes)
        yield CondaFormatter(name="utc", formatter=_fmt_utc)
        yield CondaFormatter(name="local", formatter=_fmt_local)


plugins = [_BuiltinFormatters()]


# ---------------------------------------------------------------------------
# Public helper
# ---------------------------------------------------------------------------


def get_formatters() -> dict[str, Any]:
    """
    Return the mapping of formatter name → callable from the plugin manager.

    This thin wrapper lets Task 6 patch ``formatters.get_formatters`` in tests
    without touching the plugin manager.  A cache on the manager itself would
    be the right home if profiling ever shows this lookup is a hot path.
    """
    from ...base.context import context

    return context.plugin_manager.get_formatters()


def format_value(value: Any, name: str | None) -> str:
    """
    Format *value* using the named formatter, with safe fallbacks.

    - Returns ``""`` when *value* is ``None``.
    - Returns ``str(value)`` when *name* is ``None`` or not registered.
    - Otherwise delegates to the matching :class:`~conda.plugins.types.CondaFormatter`.

    Lookup is case-insensitive: ``"Size"`` finds the ``"size"`` formatter,
    consistent with how :class:`~conda.plugins.types.CondaPlugin` normalises
    names to lowercase on creation.
    """
    if value is None:
        return ""
    if name is None:
        return str(value)
    fmt = get_formatters().get(name.lower())
    if fmt is None:
        return str(value)
    return fmt(value)
