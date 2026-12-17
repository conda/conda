# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
import datetime

from conda.plugins.reporter_backends.formatters import format_value


def test_unknown_name_falls_back_to_str():
    assert format_value(1234, "nope") == "1234"


def test_none_renders_empty():
    assert format_value(None, "size") == ""


def test_none_name_returns_str():
    assert format_value(1234, None) == "1234"


def test_size_formatter():
    assert format_value(2794192896, "size") == "2.6 GiB"
    assert format_value(1536, "size") == "1.5 KiB"
    assert format_value(512, "size") == "512 B"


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
