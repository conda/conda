# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
from __future__ import annotations

from typing import TYPE_CHECKING

from conda.core.prefix_data import PrefixData
from conda.plugins.envs_list_fields import plugins as size_plugins
from conda.plugins.hookspec import CondaSpecs
from conda.plugins.manager import CondaPluginManager

if TYPE_CHECKING:
    from conda.testing.fixtures import TmpEnvFixture


def test_size_field_is_opt_in_and_computes_prefix_size(tmp_env: TmpEnvFixture):
    pm = CondaPluginManager()
    pm.add_hookspecs(CondaSpecs)
    pm.register(size_plugins[0])

    assert set(pm.get_envs_list_fields()) == {"size"}
    assert pm.get_envs_list_fields(False) == {}

    with tmp_env() as prefix:
        size = pm.get_envs_list_fields(["size"])["size"].action(str(prefix), {})
        assert size == PrefixData(str(prefix)).size()
