# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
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
