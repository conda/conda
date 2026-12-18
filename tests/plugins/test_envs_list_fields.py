# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from conda.testing.fixtures import CondaCLIFixture, TmpEnvFixture

SIZE_PATTERN = re.compile(r"\d+(\.\d+)?\s+(B|KB|MB|GB)")


def test_collection():
    """Registering the built-in size plugin yields exactly one field named 'size'."""
    from conda.plugins.envs_list_fields import plugins as size_plugins
    from conda.plugins.hookspec import CondaSpecs
    from conda.plugins.manager import CondaPluginManager

    pm = CondaPluginManager()
    pm.add_hookspecs(CondaSpecs)
    pm.register(size_plugins[0])

    fields = pm.get_envs_list_fields()
    assert len(fields) == 1
    assert fields[0].name == "size"


def test_action(tmp_env: TmpEnvFixture):
    """The size field action returns the same value as PrefixData.size() and is an int."""
    from conda.core.prefix_data import PrefixData
    from conda.plugins.envs_list_fields import plugins as size_plugins

    fields_cls = size_plugins[0]
    # Retrieve the field directly from the hookimpl
    from conda.plugins.hookspec import CondaSpecs
    from conda.plugins.manager import CondaPluginManager

    pm = CondaPluginManager()
    pm.add_hookspecs(CondaSpecs)
    pm.register(fields_cls)
    field = pm.get_envs_list_fields()[0]

    with tmp_env() as prefix:
        result = field.action(str(prefix), {})
        assert isinstance(result, int)
        assert result == PrefixData(str(prefix)).size()


def test_lifecycle(conda_cli: CondaCLIFixture):
    """
    `--size` renders sizes and the size field is no longer registered on the
    global plugin manager afterwards. JSON `envs_details` gains `size` only
    when `--size` is passed.
    """
    import json

    from conda.base.context import context

    stdout, stderr, err = conda_cli("info", "--envs", "--size")
    assert not err
    assert not stderr
    # The output must contain size units (B/KB/MB/GB) on non-comment lines.
    non_comment = [
        line
        for line in stdout.strip().splitlines()
        if line and not line.startswith("#")
    ]
    for line in non_comment:
        assert SIZE_PATTERN.search(line), f"Expected size in line: {line!r}"

    # After execute() returns, the size field must be gone from the manager.
    registered_names = {f.name for f in context.plugin_manager.get_envs_list_fields()}
    assert "size" not in registered_names

    # JSON: no size key without --size, size key with --size.
    stdout, stderr, err = conda_cli("info", "--envs", "--json")
    assert not err
    parsed = json.loads(stdout.strip())
    assert all("size" not in row for row in parsed["envs_details"].values())

    stdout, stderr, err = conda_cli("info", "--envs", "--size", "--json")
    assert not err
    parsed = json.loads(stdout.strip())
    assert parsed["envs_details"]
    assert all("size" in row for row in parsed["envs_details"].values())
