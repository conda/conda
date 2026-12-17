# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
from conda.plugins.reporter_backends.formatters import format_value


def test_unknown_name_falls_back_to_str():
    assert format_value(1234, "nope") == "1234"


def test_none_renders_empty():
    assert format_value(None, "GiB") == ""


def test_none_name_returns_str():
    assert format_value(1234, None) == "1234"


def test_byte_size_formatters():
    assert format_value(2794192896, "GiB") == "2.6 GiB"
    # 2794192896 / 1024^2 == 2664.75, which rounds to 2664.8 (not "2664.6" as the
    # original brief stated; the brief carried an incorrect expected value for this input).
    assert format_value(2794192896, "MiB") == "2664.8 MiB"
