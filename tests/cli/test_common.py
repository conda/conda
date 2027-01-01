# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
import os
from pathlib import Path

import pytest
from pytest import MonkeyPatch, raises
from pytest_mock import MockerFixture

from conda.base.context import context, reset_context
from conda.cli.common import (
    check_non_admin,
    get_name_prefix_from_env_file,
    is_active_prefix,
    print_activate,
    stdout_json_success,
    validate_file_exists,
    validate_subdir_config,
)
from conda.common.compat import on_win
from conda.common.serialize import json
from conda.exceptions import EnvironmentFileNotFound, OperationNotAllowed


def test_check_non_admin_enabled_false(monkeypatch: MonkeyPatch):
    monkeypatch.setenv("CONDA_NON_ADMIN_ENABLED", "false")
    reset_context()

    if on_win:
        from conda.common._os.windows import is_admin_on_windows

        if is_admin_on_windows():
            check_non_admin()
        else:
            with raises(OperationNotAllowed):
                check_non_admin()
    else:
        if os.geteuid() == 0 or os.getegid() == 0:
            check_non_admin()
        else:
            with raises(OperationNotAllowed):
                check_non_admin()


def test_check_non_admin_enabled_true(monkeypatch: MonkeyPatch):
    monkeypatch.setenv("CONDA_NON_ADMIN_ENABLED", "true")
    reset_context()

    check_non_admin()
    assert True


@pytest.mark.parametrize("prefix,active", [("", False), ("active_prefix", True)])
def test_is_active_prefix(prefix, active):
    if prefix == "active_prefix":
        prefix = context.active_prefix
    assert is_active_prefix(prefix) is active


@pytest.mark.parametrize(
    "filename,exists",
    [
        (os.path.realpath(__file__), True),
        ("idontexist.txt", False),
        ("http://imasession.txt", True),
        ("file://idontexist.txt", False),
        (f"file://{os.path.realpath(__file__)}", True),
    ],
)
def test_validate_file_exists(filename, exists):
    """Test `validate_file_exists` can:
    - validate that a local file path exists
    - accept a URL scheme supported by CONDA_SESSION_SCHEMES
    - raise EnvironmentFileNotFound when the file does not exist or the url scheme is not supported
    """
    if exists:
        validate_file_exists(filename)
    else:
        with pytest.raises(EnvironmentFileNotFound):
            validate_file_exists(filename)


@pytest.fixture
def mock_subdir_context(mocker: MockerFixture):
    """Mock context with non-existent subdir and root prefix for subdir validation tests."""
    subdir = "idontexist"
    mocker.patch(
        "conda.base.context.Context.subdir",
        new_callable=mocker.PropertyMock,
        return_value=subdir,
    )

    mocker.patch(
        "conda.base.context.Context.root_prefix",
        new_callable=mocker.PropertyMock,
        return_value="/something/that/does/not/exist",
    )

    return subdir  # Return subdir value in case tests need it


def test_validate_subdir_config(mock_subdir_context, mocker: MockerFixture):
    """Test conda will validate the subdir config."""
    mocker.patch(
        "conda.base.context.Context.collect_all",
        return_value={
            "cmd_line": {"channels": ["conda-forge"]},
            Path("/path/to/a/condarc"): {"channels": ["defaults"]},
            Path("/path/to/another/condarc"): {"override_channels_enabled": "True"},
        },
    )

    validate_subdir_config()


def test_validate_subdir_config_invalid_subdir(
    mock_subdir_context, mocker: MockerFixture
):
    """Test conda will validate the subdir config. The configuration is
    invalid if it is coming from the active prefix"""
    subdir = mock_subdir_context  # Get the subdir value from fixture
    dummy_conda_rc = Path(context.active_prefix) / "condarc"

    mocker.patch(
        "conda.base.context.Context.collect_all",
        return_value={
            "cmd_line": {"channels": ["conda-forge"]},
            dummy_conda_rc: {"subdir": subdir},
            Path("/path/to/a/condarc"): {"channels": ["defaults"]},
        },
    )

    with pytest.raises(OperationNotAllowed):
        validate_subdir_config()


def test_print_activate(capsys):
    print_activate("test_env")

    captured = capsys.readouterr()

    assert "To activate this environment" in captured.out
    assert "To deactivate an active environment" in captured.out


@pytest.mark.parametrize("env_var", ["CONDA_QUIET", "CONDA_JSON"])
def test_print_activate_no_output(capsys, monkeypatch, env_var):
    monkeypatch.setenv(env_var, "true")
    reset_context()

    print_activate("test_env")

    captured = capsys.readouterr()
    assert captured.out == ""


def test_get_name_prefix_from_env_file_with_both(mocker: MockerFixture):
    """Test get_name_prefix_from_env_file returns name and prefix when both are present."""
    # Mock the environment and spec hook
    mock_env = mocker.Mock()
    mock_env.name = "test_env"
    mock_env.prefix = "/path/to/env"

    mock_env_spec = mocker.Mock()
    mock_env_spec.env = mock_env

    mock_spec_hook = mocker.Mock()
    mock_spec_hook.environment_spec.return_value = mock_env_spec

    mocker.patch.object(
        context.plugin_manager,
        "get_environment_specifier",
        return_value=mock_spec_hook,
    )

    name, prefix = get_name_prefix_from_env_file("test.yaml")

    assert name == "test_env"
    assert prefix == "/path/to/env"


def test_get_name_prefix_from_env_file_with_only_name(mocker: MockerFixture):
    """Test get_name_prefix_from_env_file returns name when only name is present."""
    # Mock the environment and spec hook
    mock_env = mocker.Mock()
    mock_env.name = "test_env"
    mock_env.prefix = None

    mock_env_spec = mocker.Mock()
    mock_env_spec.env = mock_env

    mock_spec_hook = mocker.Mock()
    mock_spec_hook.environment_spec.return_value = mock_env_spec

    mocker.patch.object(
        context.plugin_manager,
        "get_environment_specifier",
        return_value=mock_spec_hook,
    )

    name, prefix = get_name_prefix_from_env_file("test.yaml")

    assert name == "test_env"
    assert prefix is None


def test_get_name_prefix_from_env_file_with_only_prefix(mocker: MockerFixture):
    """Test get_name_prefix_from_env_file returns prefix when only prefix is present."""
    # Mock the environment and spec hook
    mock_env = mocker.Mock()
    mock_env.name = None
    mock_env.prefix = "/path/to/env"

    mock_env_spec = mocker.Mock()
    mock_env_spec.env = mock_env

    mock_spec_hook = mocker.Mock()
    mock_spec_hook.environment_spec.return_value = mock_env_spec

    mocker.patch.object(
        context.plugin_manager,
        "get_environment_specifier",
        return_value=mock_spec_hook,
    )

    name, prefix = get_name_prefix_from_env_file("test.yaml")

    assert name is None
    assert prefix == "/path/to/env"


def test_get_name_prefix_from_env_file_both_none(mocker: MockerFixture):
    """Test get_name_prefix_from_env_file returns None, None when both are None."""
    # Mock the environment and spec hook
    mock_env = mocker.Mock()
    mock_env.name = None
    mock_env.prefix = None

    mock_env_spec = mocker.Mock()
    mock_env_spec.env = mock_env

    mock_spec_hook = mocker.Mock()
    mock_spec_hook.environment_spec.return_value = mock_env_spec

    mocker.patch.object(
        context.plugin_manager,
        "get_environment_specifier",
        return_value=mock_spec_hook,
    )

    name, prefix = get_name_prefix_from_env_file("test.yaml")

    assert name is None
    assert prefix is None


def test_get_name_prefix_from_env_file_exception_in_get_specifier(
    mocker: MockerFixture,
):
    """Test get_name_prefix_from_env_file handles exceptions from get_environment_specifier."""
    # Mock plugin_manager to raise an exception
    mocker.patch.object(
        context.plugin_manager,
        "get_environment_specifier",
        side_effect=ValueError("Test error in get_environment_specifier"),
    )

    name, prefix = get_name_prefix_from_env_file("test.yaml")

    assert name is None
    assert prefix is None


def test_get_name_prefix_from_env_file_exception_in_environment_spec(
    mocker: MockerFixture,
):
    """Test get_name_prefix_from_env_file handles exceptions from environment_spec call."""
    # Mock spec_hook to raise an exception when environment_spec is called
    mock_spec_hook = mocker.Mock()
    mock_spec_hook.environment_spec.side_effect = RuntimeError(
        "Test error in environment_spec"
    )

    mocker.patch.object(
        context.plugin_manager,
        "get_environment_specifier",
        return_value=mock_spec_hook,
    )

    name, prefix = get_name_prefix_from_env_file("test.yaml")

    assert name is None
    assert prefix is None


def test_stdout_json_success_includes_messages(capsys, monkeypatch: MonkeyPatch):
    monkeypatch.setenv("CONDA_JSON", "yes")
    reset_context()
    stdout_json_success(
        prefix="/tmp/env",
        messages={
            "pre_link": [{"file": "LICENSE.txt", "text": "Read me."}],
            "post_link": [],
        },
    )
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["success"] is True
    assert parsed["prefix"] == "/tmp/env"
    assert parsed["messages"] == {
        "pre_link": [{"file": "LICENSE.txt", "text": "Read me."}],
        "post_link": [],
    }


def test_stdout_json_success_omits_messages_when_not_passed(
    capsys, monkeypatch: MonkeyPatch
):
    monkeypatch.setenv("CONDA_JSON", "yes")
    reset_context()
    stdout_json_success(prefix="/tmp/env")
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["success"] is True
    assert "messages" not in parsed
