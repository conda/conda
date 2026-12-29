# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""
Built-in value formatters and the ``format_value`` helper.

Formatters are registered through the ``conda_formatters`` plugin hook.
Built-ins shipped here: ``"human_bytes"``, ``"utc"``, ``"local"``,
``"mapping"``.

Each formatter is a callable registered as a
:class:`~conda.plugins.types.CondaFormatter`.  Simple formatters take a
single value argument; formatters that accept extra parameters (like
``mapping``) take ``(value, *args)``.  The ``plugins`` list at the bottom
of this module is consumed by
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

    from ..types import CondaFormatterCallable


# ---------------------------------------------------------------------------
# Built-in formatter callables
# ---------------------------------------------------------------------------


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


def _fmt_mapping(value: object, mapping: dict) -> str:
    """Return the mapped string for *value*, or ``""`` when not in *mapping*."""
    return str(mapping.get(value, ""))


# ---------------------------------------------------------------------------
# Plugin registrations
# ---------------------------------------------------------------------------


class _BuiltinFormatters:
    @hookimpl
    def conda_formatters(self):
        yield CondaFormatter(name="human_bytes", formatter=_fmt_human_bytes)
        yield CondaFormatter(name="utc", formatter=_fmt_utc)
        yield CondaFormatter(name="local", formatter=_fmt_local)
        yield CondaFormatter(name="mapping", formatter=_fmt_mapping)


plugins = [_BuiltinFormatters()]


# ---------------------------------------------------------------------------
# Public helper
# ---------------------------------------------------------------------------


def get_formatters() -> dict[str, CondaFormatterCallable]:
    """
    Return the mapping of formatter name → callable from the plugin manager.

    Delegates to the manager's instance-specific cache
    (:meth:`~conda.plugins.manager.CondaPluginManager.get_cached_formatters`);
    ``format_value`` calls this for every rendered cell, so re-collecting each
    time would be wastefully expensive.  Tests can still patch
    ``formatters.get_formatters`` without touching the plugin manager.
    """
    from ...base.context import context

    return context.plugin_manager.get_cached_formatters()


def format_value(value: Any, spec: str | tuple | None) -> str:
    """
    Format *value* using the given formatter spec, with safe fallbacks.

    - Returns ``""`` when *value* is ``None``.
    - Returns ``str(value)`` when *spec* is ``None`` or the named formatter
      is not registered.
    - When *spec* is a string, looks up the formatter by name and calls
      ``fmt(value)``.
    - When *spec* is a tuple ``(name, *args)``, looks up the formatter by
      name and calls ``fmt(value, *args)``.

    Name lookup is case-insensitive: ``"HumanBytes"`` finds ``"human_bytes"``,
    consistent with how :class:`~conda.plugins.types.CondaPlugin` normalises
    names to lowercase on creation.
    """
    if value is None:
        return ""
    if spec is None:
        return str(value)
    if isinstance(spec, tuple):
        if not spec:
            return str(value)
        name, *args = spec
    else:
        name = spec
        args = []
    fmt = get_formatters().get(name.lower())
    if fmt is None:
        return str(value)
    return fmt(value, *args)
