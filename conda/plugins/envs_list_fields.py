# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""
Built-in envs list field plugin contributing the ``size`` field.

The ``size`` field is registered only when ``--size`` is passed to
``conda info --envs``; registration happens in
:func:`~conda.cli.main_info.execute`.  This keeps the expensive
per-environment size walk opt-in.

The ``plugins`` list at the bottom of this module is consumed by
:func:`~conda.cli.main_info.execute` just like ``formatters.plugins``,
but is **not** loaded by :func:`~conda.plugins.manager.get_plugin_manager` —
registration is explicit and scoped to the command.
"""

from __future__ import annotations

from . import hookimpl
from .types import CondaEnvsListField


def _compute_size(prefix: str, row: dict) -> int:
    from ..core.prefix_data import PrefixData

    return PrefixData(prefix).size()


class _SizeFields:
    @hookimpl
    def conda_envs_list_fields(self):
        yield CondaEnvsListField(name="size", action=_compute_size)


plugins = [_SizeFields()]
