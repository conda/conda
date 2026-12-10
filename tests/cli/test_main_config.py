# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
from __future__ import annotations

import json
import os
from pathlib import Path
from stat import S_IMODE
from typing import TYPE_CHECKING

import pytest

import conda.exceptions
from conda.base.constants import SafetyChecks
from conda.base.context import context, reset_context
from conda.cli.condarc import MISSING, ConfigurationFile
from conda.cli.main_config import set_keys
from conda.common.compat import on_mac, on_win
from conda.common.configuration import DEFAULT_CONDARC_FILENAME
from conda.common.path import expand
from conda.common.serialize import yaml
from conda.exceptions import (
    CondaKeyError,
    CouldntParseError,
    EnvironmentLocationNotFound,
)

if TYPE_CHECKING:
    from collections.abc import Iterable

    from pytest import MonkeyPatch
    from pytest_mock import MockerFixture

    from conda.common.configuration import Configuration
    from conda.testing.fixtures import (
        CondaCLIFixture,
        PathFactoryFixture,
    )


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(("--get",), id="get"),
        pytest.param(("--get", "channels"), id="key"),
        pytest.param(("--get", "use_pip"), id="unknown"),
    ],
)
def test_config_get_user(conda_cli: CondaCLIFixture, args: Iterable[str]):
    stdout, _, _ = conda_cli("config", "--json", *args)
    parsed = json.loads(stdout.strip())
    assert "get" in parsed
    assert "rc_path" in parsed
    assert parsed["success"]
    assert "warnings" in parsed


@pytest.mark.skipif(not context.root_writable, reason="not root writable")
@pytest.mark.parametrize(
    "args",
    [
        pytest.param(("--get",), id="get"),
        pytest.param(("--get", "channels"), id="key"),
        pytest.param(("--get", "use_pip"), id="unknown"),
    ],
)
def test_config_get_system(conda_cli: CondaCLIFixture, args: Iterable[str]):
    stdout, _, _ = conda_cli("config", "--json", *args, "--system")
    parsed = json.loads(stdout.strip())
    assert "get" in parsed
    assert "rc_path" in parsed
    assert parsed["success"]
    assert "warnings" in parsed


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(("--get",), id="get"),
        pytest.param(("--get", "channels"), id="key"),
        pytest.param(("--get", "use_pip"), id="unknown"),
    ],
)
def test_config_get_missing(
    conda_cli: CondaCLIFixture,
    args: Iterable[str],
    path_factory: PathFactoryFixture,
):
    path = path_factory()
    stdout, _, _ = conda_cli("config", "--json", *args, "--file", path)
    parsed = json.loads(stdout.strip())
    assert "get" in parsed
    assert Path(parsed["rc_path"]) == path
    assert parsed["success"]
    assert "warnings" in parsed
    assert not path.exists()


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(("--get",), id="get"),
        pytest.param(("--get", "channels"), id="key"),
    ],
)
def test_config_get_does_not_modify_file(
    conda_cli: CondaCLIFixture,
    args: Iterable[str],
    path_factory: PathFactoryFixture,
):
    path = path_factory()
    content = "# my settings\nchannels:\n    - conda-forge   # comment\n"
    path.write_text(content)
    conda_cli("config", *args, "--file", path)
    assert path.read_text() == content


def test_config_show_sources_json(conda_cli: CondaCLIFixture):
    stdout, stderr, err = conda_cli("config", "--show-sources", "--json")
    parsed = json.loads(stdout.strip())
    assert "error" not in parsed  # not an error rendered as a json
    assert not stderr
    assert not err


@pytest.fixture
def pkgs_dirs_condarc(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> tuple[Path, list[str | dict]]:
    """A condarc whose ``pkgs_dirs`` mixes plain paths and policy maps.

    Returns the condarc path and the ``pkgs_dirs`` entries ``conda config``
    is expected to report for it.
    """
    condarc = tmp_path / "condarc"
    condarc.write_text(
        "pkgs_dirs:\n"
        "  - /plain\n"
        "  - path: /explicit-false\n"
        "    always_copy: false\n"
        "    allow_softlinks: false\n"
        "  - path: /read-only\n"
        "    read_only: true\n"
        "  - path: /read-only-false\n"
        "    read_only: false\n"
    )
    monkeypatch.delenv("CONDA_PKGS_DIRS", raising=False)
    monkeypatch.setenv("CONDARC", str(condarc))
    reset_context()

    expected = [
        # plain paths stay plain strings
        "/plain",
        # explicit false link policies are kept, not dropped like unset ones
        {"path": "/explicit-false", "always_copy": False, "allow_softlinks": False},
        {"path": "/read-only", "read_only": True},
        # read_only: false is the default, so the entry collapses to its path
        "/read-only-false",
    ]
    return condarc, expected


@pytest.mark.parametrize("as_json", [True, False], ids=["json", "text"])
def test_config_show_pkgs_dirs(
    conda_cli: CondaCLIFixture,
    pkgs_dirs_condarc: tuple[Path, list[str | dict]],
    as_json: bool,
):
    condarc, expected = pkgs_dirs_condarc
    stdout, stderr, _ = conda_cli(
        "config",
        "--show",
        "pkgs_dirs",
        "--file",
        condarc,
        *(["--json"] if as_json else []),
    )
    assert not stderr
    parsed = json.loads(stdout) if as_json else yaml.loads(stdout)
    # --show reports expanded paths (e.g. "/plain" -> "C:\\plain" on Windows)
    assert parsed["pkgs_dirs"] == [
        {**entry, "path": expand(entry["path"])}
        if isinstance(entry, dict)
        else expand(entry)
        for entry in expected
    ]


@pytest.mark.parametrize("as_json", [True, False], ids=["json", "text"])
def test_config_show_sources_pkgs_dirs(
    conda_cli: CondaCLIFixture,
    pkgs_dirs_condarc: tuple[Path, list[str | dict]],
    as_json: bool,
):
    condarc, expected = pkgs_dirs_condarc
    stdout, stderr, _ = conda_cli(
        "config", "--show-sources", *(["--json"] if as_json else [])
    )
    assert not stderr
    if as_json:
        source = json.loads(stdout)[str(condarc)]
    else:
        # each source is a "==> source <==" header, a YAML block and a blank line
        _, _, section = stdout.partition(f"==> {condarc} <==\n")
        assert section, f"no section for {condarc} in:\n{stdout}"
        source = yaml.loads(section.split("\n\n", 1)[0])
    assert source["pkgs_dirs"] == expected


def test_format_dict_mapping_items():
    from frozendict import frozendict

    from conda.cli.main_config import format_dict

    result = format_dict(
        {
            "channel_settings": [
                frozendict({"channel": "https://example.com/*", "auth": "token"}),
            ],
        }
    )
    formatted = "\n".join(result)
    assert "frozendict" not in formatted
    assert "channel_settings:" in formatted
    assert "  - channel: https://example.com/*" in formatted
    assert "    auth: token" in formatted


def test_config_get_key(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv("CONDA_JSON", "true")
    reset_context()
    assert context.json

    warnings: list[str] = []
    config = ConfigurationFile(
        context=context, content={}, warning_handler=lambda msg: warnings.append(msg)
    )
    # undefined
    assert config.get_key("changeps1") == ("changeps1", MISSING)
    assert not warnings

    # unknown
    warnings = []
    assert config.get_key("unknown") == ("unknown", MISSING)
    assert warnings == ["Unknown key: 'unknown'"]

    # defined
    config = ConfigurationFile(
        context=context,
        content={"changeps1": True, "auto_stack": 5, "channels": ["foo", "bar"]},
    )
    warnings = []
    assert config.get_key("changeps1") == ("changeps1", True)
    assert not warnings

    assert config.get_key("auto_stack") == ("auto_stack", 5)
    assert not warnings

    assert config.get_key("channels") == ("channels", ["foo", "bar"])
    assert not warnings


def test_config_set_key(capsys) -> None:
    config: ConfigurationFile = ConfigurationFile(content={})

    with pytest.raises(CondaKeyError, match=r"'unknown': unknown parameter"):
        config.set_key("unknown", None)

    # undefined
    config.set_key("changeps1", True)
    assert config.content["changeps1"]

    config.set_key("proxy_servers.http", "http://example.com")
    assert config.content["proxy_servers"]["http"] == "http://example.com"

    # defined
    config.set_key("changeps1", False)
    assert not config.content["changeps1"]

    config.set_key("proxy_servers.http", "http://other.com")
    assert config.content["proxy_servers"]["http"] == "http://other.com"

    # invalid
    with pytest.raises(CondaKeyError, match=r"'channels': invalid parameter"):
        config.set_key("channels", None)


def test_config_remove_item() -> None:
    config: ConfigurationFile = ConfigurationFile(content={})

    # unknown
    with pytest.raises(CondaKeyError, match=r"'unknown': unknown parameter"):
        config.remove_item("unknown", None)

    # undefined
    with pytest.raises(
        CondaKeyError,
        match=r"'create_default_packages': undefined in config",
    ):
        config.remove_item("create_default_packages", "python")

    # defined
    config.remove_item("channels", "defaults")
    assert config.content["channels"] == []

    config = ConfigurationFile(content={"channels": ["foo", "bar"]})
    config.remove_item("channels", "foo")
    assert config.content["channels"] == ["bar"]

    config.remove_item("channels", "bar")
    assert config.content["channels"] == []

    # missing
    with pytest.raises(
        CondaKeyError,
        match=r"'channels': value 'bar' not present in config",
    ):
        config.remove_item("channels", "bar")

    # invalid
    with pytest.raises(CondaKeyError, match=r"'changeps1': invalid parameter"):
        config.remove_item("changeps1", None)


@pytest.mark.parametrize("use_env_var", [False, True], ids=["path", "env-var"])
def test_config_add_pkgs_dir_preserves_policy(
    tmp_path: Path, monkeypatch: MonkeyPatch, use_env_var: bool
) -> None:
    shared = str(tmp_path / "shared")
    user = str(tmp_path / "user")
    monkeypatch.setenv("SHARED_CACHE", shared)
    configured_path = "$SHARED_CACHE" if use_env_var else shared
    entry = {"path": configured_path, "read_only": True}
    config = ConfigurationFile(content={"pkgs_dirs": [user, entry]})

    config.add("pkgs_dirs", shared, prepend=True)

    assert config.content["pkgs_dirs"] == [entry, user]


def test_config_add_pkgs_dir_mapping_replaces_plain_path(tmp_path: Path) -> None:
    shared = str(tmp_path / "shared")
    entry = {"path": shared, "read_only": True}
    config = ConfigurationFile(content={"pkgs_dirs": [shared]})

    config.add("pkgs_dirs", entry)

    assert config.content["pkgs_dirs"] == [entry]


def test_config_remove_pkgs_dir_mapping(tmp_path: Path) -> None:
    shared = str(tmp_path / "shared")
    user = str(tmp_path / "user")
    config = ConfigurationFile(
        content={"pkgs_dirs": [{"path": shared, "read_only": True}, user]}
    )

    config.remove_item("pkgs_dirs", shared)

    assert config.content["pkgs_dirs"] == [user]


def test_config_clear_key() -> None:
    config = ConfigurationFile(
        content={
            "channels": ["defaults", "conda-forge"],
            "aggressive_update_packages": ["ca-certificates", "certifi"],
        }
    )

    config.clear_key("channels")
    assert config.content["channels"] == []

    config.clear_key("aggressive_update_packages")
    assert config.content["aggressive_update_packages"] == []

    # Clearing an undefined sequence explicitly creates an empty list.
    config.clear_key("create_default_packages")
    assert config.content["create_default_packages"] == []

    # Clearing an already-empty sequence is idempotent.
    config.clear_key("channels")
    assert config.content["channels"] == []


def test_config_clear_key_alias() -> None:
    config = ConfigurationFile(content={"disallow": ["openssl"]})

    config.clear_key("disallow")

    assert "disallow" not in config.content
    assert config.content["disallowed_packages"] == []


def test_config_clear_key_invalid() -> None:
    config = ConfigurationFile(content={"changeps1": True})

    with pytest.raises(CondaKeyError, match=r"'unknown': unknown parameter"):
        config.clear_key("unknown")

    with pytest.raises(CondaKeyError, match=r"'changeps1': invalid parameter"):
        config.clear_key("changeps1")

    with pytest.raises(CondaKeyError, match=r"'proxy_servers': invalid parameter"):
        config.clear_key("proxy_servers")


def test_config_clear_key_invalid_value_type() -> None:
    config = ConfigurationFile(content={"channels": "defaults"})

    with pytest.raises(
        CouldntParseError,
        match=r"key 'channels' should be a list, not str",
    ):
        config.clear_key("channels")


def test_config_remove_key() -> None:
    config: ConfigurationFile = ConfigurationFile(content={})

    # unknown/undefined
    with pytest.raises(CondaKeyError, match=r"'unknown': undefined in config"):
        config.remove_key("unknown")

    with pytest.raises(CondaKeyError, match=r"'changeps1': undefined in config"):
        config.remove_key("changeps1")

    # defined
    config: ConfigurationFile = ConfigurationFile(
        content={
            "auto_stack": 5,
            "channels": ["foo", "bar"],
            "conda_build": {"foo": {"bar": 1}},
        }
    )
    config.remove_key("auto_stack")
    assert "auto_stack" not in config.content

    config.remove_key("channels")
    assert "channels" not in config.content

    config.remove_key("conda_build.foo.bar")
    assert "bar" not in config.content["conda_build"]["foo"]

    config.remove_key("conda_build")
    assert "conda_build" not in config.content


def test_config_read_rc(tmp_path: Path) -> None:
    condarc = tmp_path / DEFAULT_CONDARC_FILENAME
    condarc.write_text("changeps1: false\nauto_stack: 5\n")

    assert ConfigurationFile(path=condarc).content == {
        "changeps1": False,
        "auto_stack": 5,
    }


def test_config_write_rc(tmp_path: Path) -> None:
    target_path = tmp_path / DEFAULT_CONDARC_FILENAME
    config = ConfigurationFile(
        target_path,
        content={
            "changeps1": False,
            "auto_stack": 5,
            "safety_checks": SafetyChecks.disabled,
        },
    )
    config.write()
    assert (
        target_path.read_text()
        == "changeps1: false\nauto_stack: 5\nsafety_checks: disabled\n"
    )


def test_config_set_keys(tmp_path: Path) -> None:
    condarc = tmp_path / DEFAULT_CONDARC_FILENAME

    set_keys(("changeps1", True), path=condarc)
    assert condarc.read_text() == "changeps1: true\n"

    set_keys(("changeps1", False), path=condarc)
    assert condarc.read_text() == "changeps1: false\n"

    set_keys(("auto_stack", 5), path=condarc)
    assert condarc.read_text() == "changeps1: false\nauto_stack: 5\n"


def test_config_set_keys_aliases(tmp_path: Path, conda_cli) -> None:
    condarc = tmp_path / DEFAULT_CONDARC_FILENAME

    set_keys(("auto_activate_base", True), path=condarc)
    assert condarc.read_text() == "auto_activate: true\n"

    set_keys(("auto_activate", True), path=condarc)
    assert condarc.read_text() == "auto_activate: true\n"

    out, err, rc = conda_cli(
        "config", "--show", "auto_activate_base", "--file", condarc
    )
    assert not rc
    assert "auto_activate: True\n" == out

    out, err, rc = conda_cli("config", "--get", "auto_activate_base", "--file", condarc)
    assert not rc
    assert "--set auto_activate True\n" == out

    out, err, rc = conda_cli(
        "config", "--describe", "auto_activate_base", "--file", condarc
    )
    assert not rc
    assert "auto_activate: true" in out

    out, err, rc = conda_cli(
        "config", "--remove-key", "auto_activate_base", "--file", condarc
    )
    assert not rc


def test_config_set_and_get_key_for_env(
    conda_cli: CondaCLIFixture,
    empty_env: Path,
) -> None:
    """
    Ensures that setting configuration for a specific environment works as expected.
    """
    test_channel_name = "my-super-special-channel"
    # add config to prefix
    conda_cli(
        "config", "--append", "channels", test_channel_name, "--prefix", empty_env
    )

    # TODO: a deprecation warning is emitted for `error_upload_url`.
    with pytest.deprecated_call():
        # check config is added to the prefix config
        stdout, _, _ = conda_cli("config", "--show", "--prefix", empty_env, "--json")
        parsed = json.loads(stdout.strip())
        assert test_channel_name in parsed["channels"]

        # check config is not added to the config of the base environment
        stdout, _, _ = conda_cli("config", "--show", "--json")
        parsed = json.loads(stdout.strip())
        assert test_channel_name not in parsed["channels"]


def test_config_env_does_not_exist(
    conda_cli: CondaCLIFixture,
) -> None:
    with pytest.raises(EnvironmentLocationNotFound):
        conda_cli(
            "config", "--get", "channels", "--prefix", "ireallydontexist", "--json"
        )


@pytest.mark.parametrize("is_json", [True, False])
def test_key_exists(monkeypatch, plugin_config, is_json):
    """
    Ensure that key_exists works as expected, testing both when key is present and
    when it is not. We also use "is_json" as a parameter to get complete branch coverage.
    """
    MockContext, app_name = plugin_config

    monkeypatch.setenv(f"{app_name}_PLUGINS_BAR", "test_value")
    monkeypatch.setenv(f"{app_name}_FOO", "another_value")
    monkeypatch.setenv(f"{app_name}_JSON", "1" if is_json else "0")

    mock_context = MockContext(search_path=())

    assert mock_context.json == is_json

    config = ConfigurationFile(content={}, context=mock_context)

    assert config.key_exists("json")
    assert config.key_exists("foo")
    assert config.key_exists("plugins.bar")

    assert not config.key_exists("baz")
    assert not config.key_exists("plugins.baz")


def test_config_show(
    conda_cli: CondaCLIFixture,
    monkeypatch: MonkeyPatch,
    mocker: MockerFixture,
    plugin_config: tuple[type[Configuration], str],
):
    """
    Ensure that the config show command works as expected, testing when plugin and non-plugin
    parameters are present.
    """
    mock_context, app_name = plugin_config
    mock_context = mock_context(search_path=())
    mocker.patch("conda.base.context.context", mock_context)

    monkeypatch.setenv(f"{app_name}_PLUGINS_BAR", "test_value")
    monkeypatch.setenv(f"{app_name}_FOO", "test")

    out, err, rc = conda_cli("config", "--show", "foo")

    assert out == "foo: test\n"

    out, err, rc = conda_cli("config", "--show", "plugins.bar")

    assert out == ("plugins:\n  bar: test_value\n")


def test_config_show_errors(conda_cli: CondaCLIFixture):
    """
    Ensure that the correct message is displayed when we attempt to show configuration
    parameters that don't actually exist.
    """
    with pytest.raises(
        conda.exceptions.ArgumentError,
        match="Invalid configuration parameters: \n  - foo",
    ):
        conda_cli("config", "--show", "foo")

    with pytest.raises(
        conda.exceptions.ArgumentError,
        match="Invalid configuration parameters: \n  - plugins.foo",
    ):
        conda_cli("config", "--show", "plugins.foo")


def test_config_describe(
    conda_cli: CondaCLIFixture,
    monkeypatch: MonkeyPatch,
    mocker: MockerFixture,
    plugin_config: tuple[type[Configuration], str],
):
    """
    Ensure that the config describe command works as expected, testing when plugin and non-plugin
    parameters are present.
    """
    mock_context, app_name = plugin_config
    mock_context = mock_context(search_path=())
    mocker.patch("conda.base.context.context", mock_context)

    monkeypatch.setenv(f"{app_name}_PLUGINS_BAR", "test_value")
    monkeypatch.setenv(f"{app_name}_FOO", "test")

    out, err, rc = conda_cli("config", "--describe", "foo")

    expected = (
        "# # foo (str)",
        "# #   Test foo",
        "# # ",
        "# foo: ''",
        "",
        "",
    )
    assert out == "\n".join(expected)

    out, err, rc = conda_cli("config", "--describe", "plugins.bar")

    expected = (
        "# # plugins.bar (str)",
        "# #   Test plugins.bar",
        "# # ",
        "# plugins:",
        "#   bar: ''",
        "",
        "",
    )
    assert out == "\n".join(expected)

    out, err, rc = conda_cli("config", "--describe", "foo", "plugins.bar")

    expected = (
        "# # foo (str)",
        "# #   Test foo",
        "# # ",
        "# foo: ''",
        "",
        "# # plugins.bar (str)",
        "# #   Test plugins.bar",
        "# # ",
        "# plugins:",
        "#   bar: ''",
        "",
        "",
    )
    assert out == "\n".join(expected)


def test_config_describe_json(
    conda_cli: CondaCLIFixture,
    monkeypatch: MonkeyPatch,
    mocker: MockerFixture,
    plugin_config: tuple[type[Configuration], str],
):
    """
    Ensure that the config describe command works as expected, testing when plugin and non-plugin
    parameters are present when using the --json flag.
    """
    mock_context, app_name = plugin_config
    mock_context = mock_context(search_path=())
    mocker.patch("conda.base.context.context", mock_context)

    monkeypatch.setenv(f"{app_name}_PLUGINS_BAR", "test_value")
    monkeypatch.setenv(f"{app_name}_FOO", "test")

    out, err, rc = conda_cli("config", "--describe", "foo", "--json")

    json_out = json.loads(out)
    assert json_out == [
        {
            "aliases": [],
            "default_value": "",
            "description": "Test foo",
            "element_types": ["str"],
            "name": "foo",
            "parameter_type": "primitive",
        }
    ]

    out, err, rc = conda_cli("config", "--describe", "plugins.bar", "--json")

    json_out = json.loads(out)
    assert json_out == [
        {
            "aliases": [],
            "default_value": "",
            "description": "Test plugins.bar",
            "element_types": ["str"],
            "name": "plugins.bar",
            "parameter_type": "primitive",
        }
    ]

    out, err, rc = conda_cli("config", "--describe", "foo", "plugins.bar", "--json")

    json_out = json.loads(out)
    # Sort the output to ensure consistent comparisons
    json_out_sorted = sorted(json_out, key=lambda x: x["name"])

    assert json_out_sorted == [
        {
            "aliases": [],
            "default_value": "",
            "description": "Test foo",
            "element_types": ["str"],
            "name": "foo",
            "parameter_type": "primitive",
        },
        {
            "aliases": [],
            "default_value": "",
            "description": "Test plugins.bar",
            "element_types": ["str"],
            "name": "plugins.bar",
            "parameter_type": "primitive",
        },
    ]


def test_config_describe_plugins_yaml_format(
    conda_cli: CondaCLIFixture,
    monkeypatch: MonkeyPatch,
    mocker: MockerFixture,
    plugin_config: tuple[type[Configuration], str],
):
    """
    Regression test for the issue described in https://github.com/conda/conda/issues/15339.

    Ensure that plugin configuration examples in `conda config --describe`
    use valid nested YAML format. which is (plugins:\n  setting_name: value),
    instead of dotted notation (plugins.setting_name: value), which is
    syntactically invalid in YAML.
    """
    mock_context, app_name = plugin_config
    mock_context = mock_context(search_path=())
    mocker.patch("conda.base.context.context", mock_context)

    monkeypatch.setenv(f"{app_name}_PLUGINS_BAR", "test_value")

    out, err, rc = conda_cli("config", "--describe", "plugins.bar")

    assert "plugins:" in out
    assert "  bar: ''" in out

    assert "plugins.bar: ''" not in out


def test_config_file_from_user_condarc(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Test ConfigurationFile.from_user_condarc() factory method."""
    # Create a temporary user condarc
    user_condarc = tmp_path / ".condarc"
    user_condarc.write_text("channels:\n  - conda-forge\n")

    # Mock the user_rc_path
    monkeypatch.setattr("conda.base.context.user_rc_path", user_condarc)
    reset_context()

    # Test factory method
    config = ConfigurationFile.from_user_condarc()
    assert config.path == user_condarc
    assert config.content == {"channels": ["conda-forge"]}


def test_config_file_from_system_condarc(
    tmp_path: Path, monkeypatch: MonkeyPatch
) -> None:
    """Test ConfigurationFile.from_system_condarc() factory method."""
    # Create a temporary system condarc
    sys_condarc = tmp_path / "system_condarc"
    sys_condarc.write_text("auto_update_conda: false\n")

    # Mock the sys_rc_path
    monkeypatch.setattr("conda.base.context.sys_rc_path", sys_condarc)
    reset_context()

    # Test factory method
    config = ConfigurationFile.from_system_condarc()
    assert config.path == sys_condarc
    assert config.content == {"auto_update_conda": False}


def test_config_file_from_env_condarc(tmp_path: Path, monkeypatch: MonkeyPatch) -> None:
    """Test ConfigurationFile.from_env_condarc() factory method."""
    # Create a temporary environment with .condarc
    env_prefix = tmp_path / "myenv"
    env_prefix.mkdir()
    env_condarc = env_prefix / ".condarc"
    env_condarc.write_text("pip_interop_enabled: true\n")

    # Test with explicit prefix
    config = ConfigurationFile.from_env_condarc(prefix=env_prefix)
    assert config.path == env_condarc
    assert config.content == {"pip_interop_enabled": True}

    # Test with CONDA_PREFIX environment variable
    monkeypatch.setenv("CONDA_PREFIX", str(env_prefix))
    config2 = ConfigurationFile.from_env_condarc()
    assert config2.path == env_condarc
    assert config2.content == {"pip_interop_enabled": True}


def test_config_file_context_manager(tmp_path: Path) -> None:
    """Test ConfigurationFile as context manager for atomic writes."""
    config_path = tmp_path / ".condarc"

    # Test that changes are written on successful exit
    with ConfigurationFile(path=config_path, content={}) as config:
        config.content["channels"] = ["defaults", "conda-forge"]
        config.content["auto_update_conda"] = False

    # Verify file was written
    assert config_path.exists()
    written_content = config_path.read_text()
    assert "channels:" in written_content
    assert "defaults" in written_content
    assert "conda-forge" in written_content
    assert "auto_update_conda: false" in written_content


def test_config_file_context_manager_exception(tmp_path: Path) -> None:
    """Test that ConfigurationFile context manager doesn't write on exception."""
    config_path = tmp_path / ".condarc"

    # Test that changes are NOT written if exception occurs
    try:
        with ConfigurationFile(path=config_path, content={}) as config:
            config.content["channels"] = ["defaults"]
            raise ValueError("Test exception")
    except ValueError:
        pass

    # Verify file was NOT written (because exception occurred)
    assert not config_path.exists()


@pytest.mark.parametrize(
    "operation,item,expected",
    [
        ("remove", "beta", ("alpha  #!top", "gamma  #!bottom")),
        ("append", "alpha", ("beta  # middle", "gamma  #!bottom", "alpha  #!top")),
        ("prepend", "gamma", ("gamma  #!bottom", "alpha  #!top", "beta  # middle")),
    ],
)
def test_sequence_edits_preserve_item_comments(
    tmp_path: Path, operation: str, item: str, expected: tuple[str, ...]
) -> None:
    path = tmp_path / ".condarc"
    path.write_text(
        "channels:\n  - alpha  #!top\n  - beta  # middle\n  - gamma  #!bottom\n"
    )
    config = ConfigurationFile(path)

    if operation == "remove":
        config.remove_item("channels", item)
    else:
        config.add("channels", item, prepend=operation == "prepend")
    config.write()

    assert path.read_text() == "channels:\n" + "".join(
        f"  - {entry}\n" for entry in expected
    )


def test_append_keeps_lines_after_sequence(tmp_path: Path) -> None:
    path = tmp_path / ".condarc"
    path.write_text(
        "channels:\n"
        "  - defaults  # fallback\n"
        "\n"
        "# strict please\n"
        "channel_priority: strict\n"
    )
    config = ConfigurationFile(path)
    config.add("channels", "conda-forge")
    config.write()

    assert path.read_text() == (
        "channels:\n"
        "  - defaults  # fallback\n"
        "  - conda-forge\n"
        "\n"
        "# strict please\n"
        "channel_priority: strict\n"
    )


def test_duplicate_add_preserves_sequence_anchor(tmp_path: Path) -> None:
    path = tmp_path / ".condarc"
    path.write_text(
        "custom_multichannels:\n"
        "  first: &shared\n"
        "    - alpha  #!top\n"
        "    - beta\n"
        "  second: *shared\n"
    )
    config = ConfigurationFile(path)
    config.add("custom_multichannels.first", "alpha")
    config.write()

    assert path.read_text() == (
        "custom_multichannels:\n"
        "  first: &shared\n"
        "    - beta\n"
        "    - alpha  #!top\n"
        "  second: *shared\n"
    )


@pytest.mark.parametrize(
    "parameter,entry",
    [("custom_channels", "science.v1"), ("proxy_servers", "https://example.org")],
)
def test_config_literal_dotted_map_key(parameter: str, entry: str) -> None:
    config = ConfigurationFile(content={})
    key = f"{parameter}.{entry}"
    config.set_key(key, "https://example.net")

    assert config.content == {parameter: {entry: "https://example.net"}}
    assert config.get_key(key) == (key, "https://example.net")

    config.remove_key(key)
    assert config.content == {parameter: {}}


def test_config_literal_map_key_precedes_nested_key() -> None:
    config = ConfigurationFile(
        content={"conda_build": {"foo.bar": 1, "foo": {"bar": 2}}}
    )
    key = "conda_build.foo.bar"

    assert config.get_key(key) == (key, 1)
    config.remove_key(key)
    assert config.content == {"conda_build": {"foo": {"bar": 2}}}

    assert config.get_key(key) == (key, 2)
    config.remove_key(key)
    assert config.content == {"conda_build": {"foo": {}}}


@pytest.mark.parametrize(
    ("operation", "message"),
    [
        ("fsync", "simulated write failure"),
        ("replace", "simulated replacement failure"),
    ],
)
@pytest.mark.parametrize("error_type", [OSError, PermissionError])
def test_config_write_failure_preserves_file(
    tmp_path: Path,
    mocker: MockerFixture,
    operation: str,
    message: str,
    error_type: type[OSError],
) -> None:
    path = tmp_path / ".condarc"
    original = "changeps1: true\n"
    path.write_text(original)
    config = ConfigurationFile(path)
    config.set_key("changeps1", False)
    mocker.patch(f"os.{operation}", side_effect=error_type(message))

    with pytest.raises(conda.exceptions.CondaError, match=message):
        config.write()

    assert path.read_text() == original
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("initial", [None, "changeps1: true\n"])
def test_config_write_rejects_changed_source(
    tmp_path: Path, initial: str | None
) -> None:
    path = tmp_path / ".condarc"
    if initial is not None:
        path.write_text(initial)
    config = ConfigurationFile(path)
    config.set_key("changeps1", False)
    changed = "changeps1: true\nalways_yes: false\n"
    path.write_text(changed)

    with pytest.raises(conda.exceptions.CondaError, match="file changed after reading"):
        config.write()

    assert path.read_text() == changed
    assert list(tmp_path.iterdir()) == [path]


def test_config_write_rejects_change_during_write(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    path = tmp_path / ".condarc"
    path.write_text("changeps1: true\n")
    config = ConfigurationFile(path)
    config.set_key("changeps1", False)
    changed = "changeps1: true\nalways_yes: false\n"
    mocker.patch("os.fsync", side_effect=lambda fd: path.write_text(changed))

    with pytest.raises(conda.exceptions.CondaError, match="file changed while writing"):
        config.write()

    assert path.read_text() == changed
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.skipif(on_win, reason="POSIX file permissions")
def test_config_write_preserves_permissions(tmp_path: Path) -> None:
    path = tmp_path / ".condarc"
    path.write_text("changeps1: true\n")
    path.chmod(0o640)
    config = ConfigurationFile(path)
    config.set_key("changeps1", False)
    config.write()

    assert S_IMODE(path.stat().st_mode) == 0o640
    assert path.read_text() == "changeps1: false\n"


@pytest.mark.skipif(not on_mac, reason="macOS file ACLs")
def test_config_write_preserves_macos_acl(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    from subprocess import run

    from conda.common._os.osx import copy_acl

    path = tmp_path / ".condarc"
    path.write_text("changeps1: true\n")
    run(
        ["/bin/chmod", "+a", "user:nobody deny read", path],
        check=True,
        capture_output=True,
        text=True,
    )
    before = run(
        ["/bin/ls", "-lde", path],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()[1:]
    config = ConfigurationFile(path)
    config.set_key("changeps1", False)
    copy_calls = 0

    def copy_and_check_mode(source_fd: int, destination_fd: int) -> None:
        nonlocal copy_calls
        copy_calls += 1
        assert S_IMODE(os.fstat(destination_fd).st_mode) == 0
        copy_acl(source_fd, destination_fd)

    def check_candidate_acl(fd: int) -> None:
        candidate = next(item for item in tmp_path.iterdir() if item != path)
        staged = run(
            ["/bin/ls", "-lde", candidate],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.splitlines()[1:]
        assert staged == before

    mocker.patch("conda.common._os.osx.copy_acl", side_effect=copy_and_check_mode)
    mocker.patch("os.fsync", side_effect=check_candidate_acl)
    config.write()

    after = run(
        ["/bin/ls", "-lde", path],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()[1:]
    assert copy_calls == 1
    assert after == before


@pytest.mark.skipif(not on_mac, reason="macOS file ACLs")
def test_config_write_macos_acl_failure_preserves_file(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    path = tmp_path / ".condarc"
    original = "changeps1: true\n"
    path.write_text(original)
    config = ConfigurationFile(path)
    config.set_key("changeps1", False)
    mocker.patch(
        "conda.common._os.osx.copy_acl", side_effect=OSError("simulated ACL failure")
    )

    with pytest.raises(conda.exceptions.CondaError, match="simulated ACL failure"):
        config.write()

    assert path.read_text() == original
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.skipif(not on_mac, reason="macOS file ACLs")
@pytest.mark.parametrize("mutation", ("acl", "replacement"))
def test_config_write_rejects_macos_security_change(
    tmp_path: Path, mocker: MockerFixture, mutation: str
) -> None:
    from subprocess import run

    from conda.common._os.osx import copy_acl

    path = tmp_path / ".condarc"
    original = "changeps1: true\n"
    path.write_text(original)
    config = ConfigurationFile(path)
    config.set_key("changeps1", False)

    def change_after_copy(source_fd: int, destination_fd: int) -> None:
        copy_acl(source_fd, destination_fd)
        if mutation == "acl":
            run(
                ["/bin/chmod", "+a", "user:nobody deny read", path],
                check=True,
                capture_output=True,
                text=True,
            )
        else:
            replacement = tmp_path / "replacement"
            replacement.write_text(original)
            os.replace(replacement, path)

    mocker.patch("conda.common._os.osx.copy_acl", side_effect=change_after_copy)

    with pytest.raises(conda.exceptions.CondaError, match="file changed while writing"):
        config.write()

    assert path.read_text() == original
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.skipif(
    on_win or os.geteuid() == 0, reason="POSIX unprivileged permissions"
)
def test_config_write_respects_read_only_file(tmp_path: Path) -> None:
    path = tmp_path / ".condarc"
    original = "changeps1: true\n"
    path.write_text(original)
    path.chmod(0o400)
    config = ConfigurationFile(path)
    config.set_key("changeps1", False)

    with pytest.raises(
        conda.exceptions.CondaError, match="Cannot write to condarc file"
    ):
        config.write()

    assert path.read_text() == original
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.skipif(on_win, reason="symlink privilege required")
def test_config_write_preserves_symlink(tmp_path: Path) -> None:
    target = tmp_path / "target"
    target.write_text("changeps1: true\n")
    path = tmp_path / ".condarc"
    path.symlink_to(target.name)
    config = ConfigurationFile(path)
    config.set_key("changeps1", False)
    config.write()

    assert path.is_symlink()
    assert target.read_text() == "changeps1: false\n"


@pytest.mark.skipif(
    on_win or os.geteuid() == 0, reason="POSIX unprivileged permissions"
)
@pytest.mark.parametrize("symlink", [False, True])
def test_config_write_writable_file_in_read_only_directory(
    tmp_path: Path, symlink: bool
) -> None:
    directory = tmp_path / "config"
    directory.mkdir()
    target = directory / "condarc"
    target.write_text("always_yes: false\n")
    target.chmod(0o640)
    path = tmp_path / "condarc" if symlink else target
    if symlink:
        path.symlink_to(target)
    metadata = target.stat()
    config = ConfigurationFile(path)
    config.set_key("always_yes", True)

    directory.chmod(0o555)
    try:
        config.write()
        config.set_key("always_yes", False)
        config.write()
    finally:
        directory.chmod(0o755)

    assert target.read_text() == "always_yes: false\n"
    assert os.path.samestat(metadata, target.stat())
    assert S_IMODE(target.stat().st_mode) == 0o640
    assert path.is_symlink() == symlink
    assert list(directory.iterdir()) == [target]


@pytest.mark.skipif(
    on_win or os.geteuid() == 0, reason="POSIX unprivileged permissions"
)
@pytest.mark.parametrize("existing", [False, True])
def test_config_write_read_only_directory_requires_writable_file(
    tmp_path: Path, existing: bool
) -> None:
    path = tmp_path / "condarc"
    original = "always_yes: false\n"
    if existing:
        path.write_text(original)
        path.chmod(0o400)
    config = ConfigurationFile(path)
    config.set_key("always_yes", True)

    tmp_path.chmod(0o555)
    try:
        with pytest.raises(conda.exceptions.CondaError, match="Cannot write"):
            config.write()
    finally:
        tmp_path.chmod(0o755)

    assert list(tmp_path.iterdir()) == ([path] if existing else [])
    if existing:
        assert path.read_text() == original


@pytest.mark.skipif(
    on_win or os.geteuid() == 0, reason="POSIX unprivileged permissions"
)
def test_config_write_read_only_directory_partial_failure(tmp_path: Path) -> None:
    import sys
    from subprocess import run
    from textwrap import dedent

    path = tmp_path / "condarc"
    original = b"always_yes: false\n"
    path.write_bytes(original)
    metadata = path.stat()
    script = dedent(
        """\
        import resource
        import signal
        import sys
        from pathlib import Path

        from conda import CondaError
        from conda.cli.condarc import ConfigurationFile

        config = ConfigurationFile(Path(sys.argv[1]))
        config.set_key("proxy_servers.https", "https://example.org/" + "x" * 256)
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        _, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
        resource.setrlimit(resource.RLIMIT_FSIZE, (32, hard))
        try:
            config.write()
        except CondaError as error:
            # The failure must come from writing, not creating the temporary file.
            if isinstance(error.__context__, PermissionError):
                raise
        else:
            raise AssertionError("Expected the oversized configuration write to fail")
        """
    )
    tmp_path.chmod(0o555)
    try:
        result = run(
            [sys.executable, "-c", script, str(path)],
            capture_output=True,
            text=True,
            timeout=30,
        )
    finally:
        tmp_path.chmod(0o755)

    assert result.returncode == 0, result.stderr
    assert path.read_bytes() == original
    assert os.path.samestat(metadata, path.stat())
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.skipif(
    on_win or os.geteuid() == 0, reason="POSIX unprivileged permissions"
)
def test_config_write_read_only_directory_restore_failure(
    tmp_path: Path, mocker: MockerFixture
) -> None:
    path = tmp_path / "condarc"
    path.write_text("always_yes: false\n")
    config = ConfigurationFile(path)
    config.set_key("always_yes", True)
    mocker.patch(
        "os.write", side_effect=[OSError("write failed"), OSError("restore failed")]
    )

    tmp_path.chmod(0o555)
    try:
        with pytest.raises(
            conda.exceptions.CondaError,
            match="write failed.*Restoring the original contents also failed: restore failed",
        ):
            config.write()
    finally:
        tmp_path.chmod(0o755)


def test_config_write_refreshes_read_state(tmp_path: Path) -> None:
    path = tmp_path / ".condarc"
    config = ConfigurationFile(path)
    config.set_key("changeps1", False)
    config.write()
    config.set_key("always_yes", False)
    config.write()

    assert path.read_text() == "changeps1: false\nalways_yes: false\n"


@pytest.mark.skipif(on_win, reason="POSIX file permissions")
def test_config_new_file_honors_umask(tmp_path: Path) -> None:
    reference = tmp_path / "reference"
    reference.write_text("")
    path = tmp_path / ".condarc"
    config = ConfigurationFile(path)
    config.set_key("changeps1", False)
    config.write()

    assert S_IMODE(path.stat().st_mode) == S_IMODE(reference.stat().st_mode)


def test_config_write_other_path(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.write_text("changeps1: true\n")
    path = tmp_path / ".condarc"
    config = ConfigurationFile(path)
    config.read(source)
    config.set_key("always_yes", False)
    config.write()

    assert path.read_text() == "changeps1: true\nalways_yes: false\n"
    assert source.read_text() == "changeps1: true\n"
