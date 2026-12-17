# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""
Built-in value formatters and the ``format_value`` helper.

Formatters are registered through the ``conda_formatters`` plugin hook.
Built-ins shipped here: ``"B"``, ``"KiB"``, ``"MiB"``, ``"GiB"``,
``"utc"``, ``"local"``.

Each formatter is a ``Callable[[object], str]`` registered as a
:class:`~conda.plugins.types.CondaFormatter`.  The ``plugins`` list at the
bottom of this module is consumed by
:func:`~conda.plugins.manager.get_plugin_manager` just like
``health_checks.plugins``.
"""

from __future__ import annotations

import datetime
from typing import TYPE_CHECKING

from .. import hookimpl
from ..types import CondaFormatter

if TYPE_CHECKING:
    from typing import Any


# ---------------------------------------------------------------------------
# Built-in formatter callables
# ---------------------------------------------------------------------------


def _fmt_bytes(value: object) -> str:
    return f"{int(value)} B"  # type: ignore[arg-type]


def _fmt_kib(value: object) -> str:
    return f"{int(value) / 1024:.1f} KiB"  # type: ignore[arg-type]


def _fmt_mib(value: object) -> str:
    return f"{int(value) / (1024**2):.1f} MiB"  # type: ignore[arg-type]


def _fmt_gib(value: object) -> str:
    return f"{int(value) / (1024**3):.1f} GiB"  # type: ignore[arg-type]


def _fmt_utc(value: object) -> str:
    dt = datetime.datetime.fromtimestamp(float(value), tz=datetime.UTC)  # type: ignore[arg-type]
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _fmt_local(value: object) -> str:
    dt = datetime.datetime.fromtimestamp(float(value))  # type: ignore[arg-type]
    return dt.strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------
# Plugin registrations
# ---------------------------------------------------------------------------


class _BuiltinFormatters:
    @hookimpl
    def conda_formatters(self):
        yield CondaFormatter(name="B", formatter=_fmt_bytes)
        yield CondaFormatter(name="KiB", formatter=_fmt_kib)
        yield CondaFormatter(name="MiB", formatter=_fmt_mib)
        yield CondaFormatter(name="GiB", formatter=_fmt_gib)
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

    Lookup is case-insensitive: ``"GiB"`` finds the ``"gib"`` formatter,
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
