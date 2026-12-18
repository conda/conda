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

    # default request (True) is every registered field
    fields = pm.get_envs_list_fields()
    assert len(fields) == 1
    assert fields[0].name == "size"

    # Fields are strictly opt-in: a falsy request → nothing returned,
    # even with the plugin registered
    assert pm.get_envs_list_fields(False) == ()
    assert pm.get_envs_list_fields(set()) == ()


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
    field = pm.get_envs_list_fields(True)[0]

    with tmp_env() as prefix:
        result = field.action(str(prefix), {})
        assert isinstance(result, int)
        assert result == PrefixData(str(prefix)).size()


def test_lifecycle(conda_cli: CondaCLIFixture):
    """
    ``--size`` renders sizes. The size field is always registered (never torn down).
    JSON ``envs_details`` gains ``size`` only when ``--size`` is passed.
    """
    import json

    from conda.base.context import context

    # size field is always registered before the command
    registered_names = {
        f.name for f in context.plugin_manager.get_envs_list_fields(True)
    }
    assert "size" in registered_names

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

    # size field is still registered after the command (always-on plugin)
    registered_names = {
        f.name for f in context.plugin_manager.get_envs_list_fields(True)
    }
    assert "size" in registered_names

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


def test_env_list_alias_all_fields(conda_cli: CondaCLIFixture):
    """
    `conda env list --all` renders only the environments listing with every
    registered field — no detail or system sections (unlike
    `conda info --all`).  In a clean environment the only registered field
    is `size`, so the output matches `conda env list --size`.
    """
    stdout_size, _, _ = conda_cli("env", "list", "--size")
    stdout_all, stderr, err = conda_cli("env", "list", "--all")
    assert not stderr
    assert not err
    assert stdout_all == stdout_size


def test_parser_has_size_flag():
    """configure_parser generates --size from the always-registered size field."""
    import argparse

    from conda.cli.main_info import configure_parser

    root = argparse.ArgumentParser()
    sub = root.add_subparsers()
    p = configure_parser(sub)
    assert "--size" in p._option_string_actions


def test_no_flags_means_no_fields(mocker):
    """InfoRenderer with no flags dispatches a StructuredDataEvent with no plugin fields."""
    from conda.base.context import context
    from conda.cli.main_info import InfoRenderer
    from conda.plugins.reporter_backends.events import StructuredDataEvent

    captured = []
    mocker.patch(
        "conda.cli.main_info.get_reporter",
        return_value=mocker.Mock(send=captured.append),
    )
    InfoRenderer(context).render(["envs"])
    sde = next(ev for ev in captured if isinstance(ev, StructuredDataEvent))
    assert sde.fields == ["name", "active", "frozen", "key"]


def test_all_fields_requests_every_field(mocker):
    """InfoRenderer with all_fields=True includes size (and any other registered fields)."""
    from conda.base.context import context
    from conda.cli.main_info import InfoRenderer
    from conda.plugins.reporter_backends.events import StructuredDataEvent

    captured = []
    mocker.patch(
        "conda.cli.main_info.get_reporter",
        return_value=mocker.Mock(send=captured.append),
    )
    InfoRenderer(context, all_fields=True).render(["envs"])
    sde = next(ev for ev in captured if isinstance(ev, StructuredDataEvent))
    assert "size" in sde.fields
    assert all(isinstance(row.get("size"), int) for row in sde.payload.values())


def test_parser_generates_flags_for_dash_named_fields(mocker):
    """
    Fields with dashes in their names produce ``--<name>`` flags that append
    the field name to the shared ``fields`` dest.
    """
    import argparse

    from conda.base.context import context
    from conda.cli.main_info import configure_parser
    from conda.plugins.types import CondaEnvsListField

    mocker.patch.object(
        context.plugin_manager,
        "get_envs_list_fields",
        return_value=(
            CondaEnvsListField(name="size", action=lambda p, r: 0),
            CondaEnvsListField(name="cve-tag", action=lambda p, r: None),
        ),
    )
    root = argparse.ArgumentParser()
    sub = root.add_subparsers()
    p = configure_parser(sub)

    assert "--size" in p._option_string_actions
    assert "--cve-tag" in p._option_string_actions

    # every field flag appends its name to the shared "fields" dest
    args = p.parse_args(["--cve-tag"])
    assert args.fields == ["cve-tag"]
    args = p.parse_args(["--size", "--cve-tag"])
    assert args.fields == ["size", "cve-tag"]
    args = p.parse_args([])
    assert args.fields is None
