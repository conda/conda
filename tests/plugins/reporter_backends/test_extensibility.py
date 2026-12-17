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

from conda.plugins.reporter_backends.console import ConsoleReporterRenderer
from conda.plugins.reporter_backends.events import StructuredDataEvent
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

    fields = tuple(_SigstorePlugin.conda_envs_list_fields()) + tuple(
        _CvePlugin.conda_envs_list_fields()
    )
    mocker.patch.object(
        context.plugin_manager, "get_envs_list_fields", return_value=fields
    )


def test_two_plugins_each_add_a_column_without_replacing_the_reporter(
    capsys, two_plugins
):
    """The collision the discussion stalled on: two plugins, one backend slot."""
    from conda.base.context import context
    from conda.cli.main_info import InfoRenderer

    # one reporter instance serves both plugins
    renderer = ConsoleReporterRenderer()
    rows = InfoRenderer(context)._info_dict_envs_details
    event = StructuredDataEvent(
        payload=list(rows.values()),
        fields=["name", "active", "sigstore", "cve"],
        formats={},
    )
    renderer.handle(event)
    out = capsys.readouterr().out

    # For each rendered data row (skip "#" header lines and blank lines),
    # the trailing two tokens must be the sigstore value ("ok") and the
    # cve value ("0") — proving both contributed fields rendered on every row.
    row_lines = [
        line for line in out.splitlines() if line.strip() and not line.startswith("#")
    ]
    assert row_lines, "expected at least one rendered row"
    for line in row_lines:
        tokens = line.split()
        assert tokens[-2:] == ["ok", "0"], (
            f"expected row to end with ok 0, got: {line!r}"
        )
    # nothing was replaced to make both columns appear


def test_both_fields_survive_json(two_plugins):
    from conda.base.context import context
    from conda.cli.main_info import InfoRenderer

    rows = InfoRenderer(context)._info_dict_envs_details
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
