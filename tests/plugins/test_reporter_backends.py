# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
from __future__ import annotations

import pytest

from conda import plugins
from conda.base.constants import (
    DEFAULT_CONSOLE_REPORTER_BACKEND,
    DEFAULT_JSON_REPORTER_BACKEND,
)
from conda.plugins.reporter_backends import plugins as default_plugins
from conda.plugins.types import CondaReporterBackend, ReporterRendererBase


class DummyReporterRenderer(ReporterRendererBase):
    """Dummy reporter backend class only for tests"""

    def detail_view(self, data: dict[str, str | int | bool], **kwargs) -> str:
        return str(data)

    def envs_list(self, data, **kwargs) -> str:
        return str(data)


class ReporterBackendPlugin:
    @plugins.hookimpl
    def conda_reporter_backends(self):
        yield CondaReporterBackend(
            name="dummy",
            description="Dummy reporter backend meant for testing",
            renderer=DummyReporterRenderer,
        )


@pytest.fixture()
def dummy_reporter_backend_plugin(plugin_manager):
    reporter_backend_plugin = ReporterBackendPlugin()
    plugin_manager.register(reporter_backend_plugin)

    return plugin_manager


@pytest.fixture()
def default_reporter_backend_plugin(plugin_manager):
    for reporter_plugin in default_plugins:
        plugin_manager.register(reporter_plugin)

    return plugin_manager


def test_dummy_reporter_backend_is_registered(dummy_reporter_backend_plugin):
    """
    Ensures that our dummy reporter backend has been registered
    """
    reporter_backends = dummy_reporter_backend_plugin.get_reporter_backends()

    assert "dummy" in {backend.name for backend in reporter_backends}


def test_default_reporter_backends_are_registered(default_reporter_backend_plugin):
    """
    Ensures that our default reporter backends have been registered
    """
    reporter_backends = default_reporter_backend_plugin.get_reporter_backends()

    expected_defaults = {
        DEFAULT_CONSOLE_REPORTER_BACKEND,
        DEFAULT_JSON_REPORTER_BACKEND,
    }
    actual_defaults = {backend.name for backend in reporter_backends}

    assert expected_defaults == actual_defaults


@pytest.mark.parametrize(
    "method,backend,argument,expected",
    [
        ("render", DEFAULT_CONSOLE_REPORTER_BACKEND, "test", "test\n"),
        ("render", DEFAULT_JSON_REPORTER_BACKEND, "test", '"test"'),
        (
            "detail_view",
            DEFAULT_CONSOLE_REPORTER_BACKEND,
            {"test": "something"},
            "\n test : something\n\n",
        ),
        (
            "detail_view",
            DEFAULT_JSON_REPORTER_BACKEND,
            {"test": "something"},
            '{\n  "test": "something"\n}',
        ),
    ],
)
def test_console_reporter_backend(
    default_reporter_backend_plugin, method, backend, argument, expected
):
    """
    Ensures that the console reporter backend behaves as expected
    """
    console = default_reporter_backend_plugin.get_reporter_backend(backend)

    renderer = console.renderer()

    output = getattr(renderer, method)(argument)

    assert output == expected


def test_base_handle_falls_back_to_envs_list(capsys):
    """
    A backend that predates events (only implements the legacy ``envs_list``)
    still prints the env list via the inherited ``handle``.
    """
    from conda.plugins.reporter_backends.events import StructuredDataEvent

    class LegacyRenderer(ReporterRendererBase):
        def envs_list(self, data, **kwargs) -> str:
            return f"legacy:{','.join(data)}\n"

        # remaining abstract methods are irrelevant to env list rendering
        detail_view = progress_bar = spinner = prompt = None

    LegacyRenderer.__abstractmethods__ = frozenset()

    event = StructuredDataEvent(
        payload=[
            {"name": "a", "prefix": "/envs/a"},
            {"name": "b", "prefix": "/envs/b"},
        ],
        fields=["name", "prefix"],
        formats={},
    )
    LegacyRenderer().handle(event)
    assert capsys.readouterr().out == "legacy:/envs/a,/envs/b\n"
