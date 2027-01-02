# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""
Built-in envs list field plugin contributing the ``size`` field.

The plugin is always registered by
:func:`~conda.plugins.manager.get_plugin_manager` alongside other built-in
plugins.  Computation and display of the ``size`` field are opt-in: they only
occur when ``--size`` is passed to ``conda info --envs``.  Without that flag
the field is neither computed (no size walk) nor present in JSON
``envs_details`` output.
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
