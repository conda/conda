# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""
Collision demo: two plugins, two fields, one view, one reporter.

Demonstrates that two independent plugins can each contribute an extra column
to ``conda info --envs`` output without replacing or conflicting with each
other's column, and without replacing the reporter backend.
"""

import json

import pytest

from conda.plugins.types import CondaEnvsListField, CondaFormatter


class _SigstorePlugin:
    """Stand-in for conda-sigstore: contributes a verification column."""

    @staticmethod
    def conda_envs_list_fields():
        yield CondaEnvsListField(name="sigstore", action=lambda prefix, row: "ok")


class _CvePlugin:
    """Stand-in for conda-cve: contributes a CVE-count column and a formatter."""

    @staticmethod
    def conda_envs_list_fields():
        yield CondaEnvsListField(name="cve", action=lambda prefix, row: 0)

    @staticmethod
    def conda_formatters():
        yield CondaFormatter(name="cve-tag", formatter=lambda v: f"CVE-{v}")


@pytest.fixture
def two_plugins(mocker):
    from conda.base.context import context

    fields = {
        field.name: field
        for plugin in (_SigstorePlugin, _CvePlugin)
        for field in plugin.conda_envs_list_fields()
    }
    mocker.patch.object(
        context.plugin_manager, "get_envs_list_fields", return_value=fields
    )


def test_two_plugins_each_add_a_column_without_replacing_the_reporter(
    capsys, two_plugins
):
    """The collision the discussion stalled on: two plugins, one backend slot."""
    from conda.base.context import context
    from conda.cli.main_info import InfoRenderer

    # real `conda env list` path: the default console reporter renders both columns
    renderer = InfoRenderer(context, requested_fields={"sigstore", "cve"})
    prefixes = set(renderer._info_dict_envs)
    renderer.render(["envs"])
    out = capsys.readouterr().out

    row_lines = [
        line for line in out.splitlines() if line.strip() and not line.startswith("#")
    ]
    assert row_lines, "expected at least one rendered row"
    for line in row_lines:
        # contributed fields render between the core markers and the prefix
        _, sep, prefix = line.rpartition(" ok 0 ")
        assert sep and prefix in prefixes, f"expected 'ok 0' before prefix: {line!r}"


def test_both_fields_survive_json(two_plugins):
    from conda.base.context import context
    from conda.cli.main_info import InfoRenderer

    rows = InfoRenderer(
        context, requested_fields={"sigstore", "cve"}
    )._info_dict_envs_details
    first = next(iter(rows.values()))
    assert first["sigstore"] == "ok"
    assert first["cve"] == 0
    json.dumps(rows)  # serialisable


def test_plugin_can_register_a_formatter(mocker):
    from conda.plugins.reporter_backends import formatters

    fmt = CondaFormatter(name="cve-tag", formatter=lambda v: f"CVE-{v}")
    mocker.patch.object(
        formatters, "get_formatters", return_value={"cve-tag": fmt.formatter}
    )
    assert formatters.format_value(7, "cve-tag") == "CVE-7"
