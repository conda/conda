# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
from contextlib import nullcontext
from errno import EPIPE
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from conda.exceptions import CondaError
from conda.plugins.reporter_backends.console import (
    ConsoleReporterRenderer,
    QuietProgressBar,
    QuietSpinner,
    Spinner,
    TQDMProgressBar,
)


def test_console_reporter_renderer(monkeypatch):
    """
    Tests the ``ConsoleReporterRenderer`` class
    """
    # Pretend we are in a TTY so that progress_bar returns TQDMProgressBar
    monkeypatch.setattr("conda.plugins.reporter_backends.console.is_tty", lambda: True)
    monkeypatch.setattr(
        "conda.plugins.reporter_backends.console.term_dumb", lambda: False
    )

    test_data = {"one": "value_one", "two": "value_two", "three": "value_three"}
    test_str = "a string value"
    expected_table_str = (
        "\n   one : value_one\n   two : value_two\n three : value_three\n\n"
    )
    console_reporter_renderer = ConsoleReporterRenderer()

    assert console_reporter_renderer.detail_view(test_data) == expected_table_str
    assert console_reporter_renderer.render(test_str) == f"{test_str}\n"

    progress_bar = console_reporter_renderer.progress_bar(
        description="Test progress bar description", io_context_manager=nullcontext()
    )

    assert isinstance(progress_bar, TQDMProgressBar)

    progress_bar_context_manager = (
        console_reporter_renderer.progress_bar_context_manager()
    )
    assert isinstance(progress_bar_context_manager, nullcontext)


def test_console_reporter_renderer_envs_list(mocker):
    """
    Test for the case where a ``context.envs_dirs`` directory equals the prefix
    """
    mock_context = mocker.patch("conda.core.prefix_data.context")
    mock_context.envs_dirs = ["/tmp"]
    console_reporter_renderer = ConsoleReporterRenderer()

    output = console_reporter_renderer.envs_list(["/tmp/envs"])

    assert f"envs                     {Path('/tmp/envs')}" in output


def test_tqdm_progress_bar_os_error(mocker):
    """
    Test for the case where an OSError is raised on tqdm object creation
    """
    tqdm_mock = mocker.patch.object(TQDMProgressBar, "_tqdm")
    tqdm_mock.side_effect = OSError("test")

    with pytest.raises(OSError):
        TQDMProgressBar("test", nullcontext())


def test_tqdm_progress_bar_os_error_with_epipe_errno(mocker):
    """
    Test for the case where an OSError is raised on tqdm object creation and the error
    contains an errno that equals EPIPE
    """
    os_error = OSError("test")
    os_error.errno = EPIPE
    tqdm_mock = mocker.patch.object(TQDMProgressBar, "_tqdm")
    tqdm_mock.side_effect = os_error

    progress_bar = TQDMProgressBar("test", nullcontext())

    assert not progress_bar.enabled


def test_tqdm_progress_bar_update_to_os_error(mocker):
    """
    Test for the case where an OSError is raised when update_to is called
    """
    tqdm_mock = mocker.patch.object(TQDMProgressBar, "_tqdm")
    tqdm_mock().update.side_effect = OSError("test")

    with pytest.raises(OSError):
        progress_bar = TQDMProgressBar("test", nullcontext())
        progress_bar.update_to(0.5)


def test_tqdm_progress_bar_update_to_os_error_with_errno_epipe(mocker):
    """
    Test for the case where an OSError is raised when update_to is called and the OSError
    errno is set to EPIPE
    """
    os_error = OSError("test")
    os_error.errno = EPIPE
    tqdm_mock = mocker.patch.object(TQDMProgressBar, "_tqdm")
    tqdm_mock().update.side_effect = os_error

    progress_bar = TQDMProgressBar("test", nullcontext())
    progress_bar.update_to(0.5)
    progress_bar.update_to(0.8)
    progress_bar.refresh()
    progress_bar.close()

    assert not progress_bar.enabled


def test_spinner(capsys):
    """
    Ensure that the ``Spinner`` works by producing the expected output.
    """
    with Spinner("Test message"):
        pass

    capture = capsys.readouterr()

    assert "Test message" in capture.out
    assert "done" in capture.out


def test_spinner_with_error(capsys):
    """
    Ensure that the ``Spinner`` works by producing the expected output
    when an exception is encountered.
    """
    try:
        with Spinner("Test message"):
            raise Exception("Test")
    except Exception as exc:
        assert str(exc) == "Test"

    capture = capsys.readouterr()

    assert "Test message" in capture.out
    assert "failed" in capture.out


def test_spinner_with_os_error_errno_epipe(mocker, capsys):
    """
    Ensure that the spinner stops when OSError of type EPIPE is encountered
    """
    os_error = OSError("test")
    os_error.errno = EPIPE
    tqdm_mock = mocker.patch("conda.plugins.reporter_backends.console.sleep")
    tqdm_mock().side_effect = os_error

    with Spinner("Test message"):
        pass

    capture = capsys.readouterr()

    assert "Test message" in capture.out


def test_quiet_spinner(capsys):
    """
    Ensure that the ``QuietSpinner`` works by producing the expected output.
    """
    with QuietSpinner("Test message"):
        pass

    capture = capsys.readouterr()

    assert capture.out == "Test message: ...working... done\n"


def test_quiet_spinner_with_error(capsys):
    """
    Ensure that the ``QuietSpinner`` works by producing the expected output
    when an exception is encountered.
    """
    try:
        with QuietSpinner("Test message"):
            raise Exception("Test")
    except Exception as exc:
        assert str(exc) == "Test"

    capture = capsys.readouterr()

    assert capture.out == "Test message: ...working... failed\n"


def test_prompt(monkeypatch):
    """
    Ensure basic coverage of the ``prompt`` method
    """
    reporter = ConsoleReporterRenderer()

    # Test "yes" option
    monkeypatch.setattr("sys.stdin", StringIO("y\n"))
    assert reporter.prompt() == "yes"

    # Test "no" option
    monkeypatch.setattr("sys.stdin", StringIO("n\n"))
    assert reporter.prompt() == "no"


def test_prompt_bad_option(monkeypatch, capsys):
    """
    Ensure message is printed when bad option is chosen
    """
    reporter = ConsoleReporterRenderer()

    # Test "yes" option
    monkeypatch.setattr("sys.stdin", StringIO("badoption\ny\n"))

    assert reporter.prompt() == "yes"

    capture = capsys.readouterr()

    assert "Invalid choice" in capture.out


def test_prompt_error_reading_stdin(mocker):
    """
    Ensure exception is raised when OSError is encountered
    """
    reporter = ConsoleReporterRenderer()
    mock_readline = mocker.patch(
        "conda.plugins.reporter_backends.console.sys.stdin.readline"
    )
    mock_readline.side_effect = OSError("Test")

    with pytest.raises(CondaError):
        reporter.prompt()


def test_progress_bar_quiet_context_returns_quiet_bar(monkeypatch):
    """Verify progress_bar() returns QuietProgressBar when context.quiet is True."""
    monkeypatch.setattr("conda.plugins.reporter_backends.console.is_tty", lambda: True)
    monkeypatch.setattr(
        "conda.plugins.reporter_backends.console.term_dumb", lambda: False
    )
    monkeypatch.setattr(
        "conda.plugins.reporter_backends.console.context", SimpleNamespace(quiet=True)
    )
    renderer = ConsoleReporterRenderer()
    bar = renderer.progress_bar("test")
    assert isinstance(bar, QuietProgressBar)


def test_progress_bar_non_tty_returns_quiet_bar(monkeypatch):
    """Verify progress_bar() returns QuietProgressBar when not in a TTY."""
    monkeypatch.setattr("conda.plugins.reporter_backends.console.is_tty", lambda: False)
    monkeypatch.setattr(
        "conda.plugins.reporter_backends.console.term_dumb", lambda: False
    )
    monkeypatch.setattr(
        "conda.plugins.reporter_backends.console.context", SimpleNamespace(quiet=False)
    )
    renderer = ConsoleReporterRenderer()
    bar = renderer.progress_bar("test")
    assert isinstance(bar, QuietProgressBar)


def test_progress_bar_term_dumb_returns_quiet_bar(monkeypatch):
    """Verify progress_bar() returns QuietProgressBar when terminal is dumb."""
    monkeypatch.setattr("conda.plugins.reporter_backends.console.is_tty", lambda: True)
    monkeypatch.setattr(
        "conda.plugins.reporter_backends.console.term_dumb", lambda: True
    )
    monkeypatch.setattr(
        "conda.plugins.reporter_backends.console.context", SimpleNamespace(quiet=False)
    )
    renderer = ConsoleReporterRenderer()
    bar = renderer.progress_bar("test")
    assert isinstance(bar, QuietProgressBar)


def test_progress_bar_tty_returns_tqdm_bar(monkeypatch):
    """Verify progress_bar() returns TQDMProgressBar in a normal TTY."""
    monkeypatch.setattr("conda.plugins.reporter_backends.console.is_tty", lambda: True)
    monkeypatch.setattr(
        "conda.plugins.reporter_backends.console.term_dumb", lambda: False
    )
    monkeypatch.setattr(
        "conda.plugins.reporter_backends.console.context", SimpleNamespace(quiet=False)
    )
    renderer = ConsoleReporterRenderer()
    bar = renderer.progress_bar("test")
    assert isinstance(bar, TQDMProgressBar)


def test_spinner_quiet_context_returns_quiet_spinner(monkeypatch):
    """Verify spinner() returns QuietSpinner when context.quiet is True."""
    monkeypatch.setattr("conda.plugins.reporter_backends.console.is_tty", lambda: True)
    monkeypatch.setattr(
        "conda.plugins.reporter_backends.console.term_dumb", lambda: False
    )
    monkeypatch.setattr(
        "conda.plugins.reporter_backends.console.context", SimpleNamespace(quiet=True)
    )
    renderer = ConsoleReporterRenderer()
    spinner = renderer.spinner("test")
    assert isinstance(spinner, QuietSpinner)


def test_spinner_non_tty_returns_quiet_spinner(monkeypatch):
    """Verify spinner() returns QuietSpinner when not in a TTY."""
    monkeypatch.setattr("conda.plugins.reporter_backends.console.is_tty", lambda: False)
    monkeypatch.setattr(
        "conda.plugins.reporter_backends.console.term_dumb", lambda: False
    )
    monkeypatch.setattr(
        "conda.plugins.reporter_backends.console.context", SimpleNamespace(quiet=False)
    )
    renderer = ConsoleReporterRenderer()
    spinner = renderer.spinner("test")
    assert isinstance(spinner, QuietSpinner)


def test_spinner_term_dumb_returns_quiet_spinner(monkeypatch):
    """Verify spinner() returns QuietSpinner when terminal is dumb."""
    monkeypatch.setattr("conda.plugins.reporter_backends.console.is_tty", lambda: True)
    monkeypatch.setattr(
        "conda.plugins.reporter_backends.console.term_dumb", lambda: True
    )
    monkeypatch.setattr(
        "conda.plugins.reporter_backends.console.context", SimpleNamespace(quiet=False)
    )
    renderer = ConsoleReporterRenderer()
    spinner = renderer.spinner("test")
    assert isinstance(spinner, QuietSpinner)


def test_spinner_tty_returns_animated_spinner(monkeypatch):
    """Verify spinner() returns Spinner in a normal TTY."""
    monkeypatch.setattr("conda.plugins.reporter_backends.console.is_tty", lambda: True)
    monkeypatch.setattr(
        "conda.plugins.reporter_backends.console.term_dumb", lambda: False
    )
    monkeypatch.setattr(
        "conda.plugins.reporter_backends.console.context", SimpleNamespace(quiet=False)
    )
    renderer = ConsoleReporterRenderer()
    spinner = renderer.spinner("test")
    assert isinstance(spinner, Spinner)


def test_console_renders_envs_list_event_without_engine_calls(mocker, capsys):
    """
    ConsoleReporterRenderer.handle must render a StructuredDataEvent without
    touching any engine attributes (active_prefix, envs_dirs, PrefixData, etc.).
    Patching console.context with a bare SimpleNamespace ensures any accidental
    attribute access raises AttributeError, proving the new path is engine-free.
    """
    from conda.plugins.reporter_backends.events import StructuredDataEvent

    mocker.patch(
        "conda.plugins.reporter_backends.console.context",
        new=SimpleNamespace(),  # any engine lookup now fails
    )
    renderer = ConsoleReporterRenderer()
    event = StructuredDataEvent(
        payload={
            "/tmp/envs": {
                "name": "envs",
                "active": True,
                "frozen": False,
                "size": 2794192896,
            }
        },
        fields=["name", "active", "size", "key"],
        formats={
            "active": ("mapping", {True: "*"}),
            "size": "human_bytes",
        },
    )
    renderer.handle(event)
    out = capsys.readouterr().out
    (row,) = [line for line in out.splitlines() if line and not line.startswith("#")]
    assert row.split() == ["envs", "*", "2.60", "GB", "/tmp/envs"]


def test_console_renders_none_plugin_field_as_empty_cell(mocker, capsys):
    """A plugin field whose action raised (stored as None) renders empty."""
    from conda.plugins.reporter_backends.events import StructuredDataEvent

    mocker.patch(
        "conda.plugins.reporter_backends.console.context", new=SimpleNamespace()
    )
    event = StructuredDataEvent(
        payload={"/tmp/envs": {"name": "envs", "cve": None}},
        fields=["name", "cve", "key"],
        formats={},
    )
    ConsoleReporterRenderer().handle(event)
    out = capsys.readouterr().out
    assert "None" not in out
    (row,) = [line for line in out.splitlines() if line and not line.startswith("#")]
    assert row.split() == ["envs", "/tmp/envs"]


def test_console_applies_formatter_to_plugin_field(mocker, capsys):
    """``formats`` applies to plugin-contributed fields, not just ``size``."""
    from conda.plugins.reporter_backends import formatters
    from conda.plugins.reporter_backends.events import StructuredDataEvent

    mocker.patch(
        "conda.plugins.reporter_backends.console.context", new=SimpleNamespace()
    )
    mocker.patch.object(
        formatters, "get_formatters", return_value={"cve-tag": lambda v: f"CVE-{v}"}
    )
    event = StructuredDataEvent(
        payload={"/tmp/envs": {"name": "envs", "cve": 3}},
        fields=["name", "cve", "key"],
        formats={"cve": "cve-tag"},
    )
    ConsoleReporterRenderer().handle(event)
    (row,) = [
        line
        for line in capsys.readouterr().out.splitlines()
        if line and not line.startswith("#")
    ]
    assert row.split() == ["envs", "CVE-3", "/tmp/envs"]


def test_console_structured_data_mapping_formatter(mocker, capsys):
    """frozen field with tuple (mapping, ...) spec renders symbol or blank."""
    from conda.plugins.reporter_backends.events import StructuredDataEvent

    mocker.patch(
        "conda.plugins.reporter_backends.console.context", new=SimpleNamespace()
    )
    event = StructuredDataEvent(
        payload={
            "/envs/frozen": {"name": "frozen", "frozen": True},
            "/envs/normal": {"name": "normal", "frozen": False},
        },
        fields=["name", "frozen", "key"],
        formats={"frozen": ("mapping", {True: "\u2744\ufe0f"})},
    )
    ConsoleReporterRenderer().handle(event)
    out = capsys.readouterr().out
    data_lines = [ln for ln in out.splitlines() if ln and not ln.startswith("#")]
    assert len(data_lines) == 2
    frozen_line = next(
        ln for ln in data_lines if "frozen" in ln and "/envs/frozen" in ln
    )
    normal_line = next(
        ln for ln in data_lines if "normal" in ln and "/envs/normal" in ln
    )
    assert "\u2744\ufe0f" in frozen_line
    # False is not in the mapping dict, so the cell is "" → padded to " "
    assert "\u2744\ufe0f" not in normal_line


def test_handle_renders_text_event_to_stdout(capsys):
    """handle() must write a TextEvent's text verbatim to stdout."""
    from conda.plugins.reporter_backends.events import TextEvent

    ev = TextEvent(text="\n# conda environments:\n#\n# * -> active\n# + -> frozen")
    ConsoleReporterRenderer().handle(ev)
    out = capsys.readouterr().out
    assert out == "\n# conda environments:\n#\n# * -> active\n# + -> frozen"
