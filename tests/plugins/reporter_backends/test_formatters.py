# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
import datetime

from conda.plugins.reporter_backends.formatters import format_value


def test_unknown_name_falls_back_to_str():
    assert format_value(1234, "nope") == "1234"


def test_none_renders_empty():
    # None value always returns "" regardless of formatter
    assert format_value(None, "human_bytes") == ""
    assert format_value(None, None) == ""
    assert format_value(None, ("mapping", {True: "*"})) == ""


def test_none_name_returns_str():
    assert format_value(1234, None) == "1234"


def test_human_bytes_formatter():
    # human_bytes uses SI units (KB/MB/GB); delegate to the existing helper unchanged.
    assert format_value(2794192896, "human_bytes") == "2.60 GB"


def test_utc_formatter_accepts_iso_and_epoch():
    assert format_value("2026-12-17T06:52:37+00:00", "utc") == "2026-12-17T06:52:37Z"
    assert format_value("2026-12-17T08:52:37+02:00", "utc") == "2026-12-17T06:52:37Z"
    assert format_value(1797490357, "utc") == "2026-12-17T06:52:37Z"


def test_local_formatter_accepts_iso_and_epoch():
    # host-TZ dependent: compute the expected local rendering the same way
    expected = (
        datetime.datetime(2026, 12, 17, 6, 52, 37, tzinfo=datetime.UTC)
        .astimezone()
        .strftime("%Y-%m-%d %H:%M:%S")
    )
    assert format_value("2026-12-17T06:52:37+00:00", "local") == expected
    assert format_value(1797490357, "local") == expected


def test_mapping_formatter_hit():
    """mapping formatter returns the mapped value when key is present."""
    assert format_value(True, ("mapping", {True: "*"})) == "*"
    assert format_value(True, ("mapping", {True: "+"})) == "+"


def test_mapping_formatter_miss_returns_blank():
    """mapping formatter returns '' when value is not in the mapping."""
    assert format_value(False, ("mapping", {True: "*"})) == ""
    assert format_value(0, ("mapping", {True: "*"})) == ""


def test_mapping_formatter_via_string_name():
    """The 'mapping' formatter is accessible by name with extra args via tuple spec."""
    # Same as above but validates the name-based lookup path
    assert format_value(True, ("mapping", {True: "active!"})) == "active!"


def test_tuple_spec_through_format_value():
    """Tuple spec unpacks to (name, *args) and calls fmt(value, *args)."""
    # Use the mapping formatter as a concrete example
    result = format_value("x", ("mapping", {"x": "found", "y": "other"}))
    assert result == "found"

    result = format_value("z", ("mapping", {"x": "found", "y": "other"}))
    assert result == ""


def test_empty_tuple_spec_falls_back_to_str():
    assert format_value(42, ()) == "42"


def test_get_cached_formatters(plugin_manager, mocker):
    from conda.plugins.manager import CondaPluginManager

    mocked = mocker.patch(
        "conda.plugins.manager.CondaPluginManager.get_formatters",
        return_value={"a": str},
    )
    pm = CondaPluginManager()
    pm.get_cached_formatters()
    pm.get_cached_formatters()
    assert mocked.call_count == 1  # real caching!

    # a different instance collects afresh (caches are instance-local)
    other = CondaPluginManager()
    other.get_cached_formatters()
    assert mocked.call_count == 2


def test_get_formatters_delegates_to_cached_collection():
    from conda.base.context import context
    from conda.plugins.reporter_backends import formatters

    assert formatters.get_formatters() == context.plugin_manager.get_formatters()
