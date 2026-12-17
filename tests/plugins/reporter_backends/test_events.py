# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
import pickle

from conda.plugins.reporter_backends.events import StructuredDataEvent


def test_structured_data_event_is_picklable():
    ev = StructuredDataEvent(
        payload=[{"name": "base", "active": True}],
        fields=["name", "active"],
        formats={},
    )
    assert pickle.loads(pickle.dumps(ev)) == ev


def test_structured_data_event_is_frozen():
    ev = StructuredDataEvent(payload=[], fields=[], formats={})
    try:
        ev.fields = ["x"]
    except Exception as exc:
        assert "frozen" in str(exc).lower() or "cannot assign" in str(exc).lower()
    else:
        raise AssertionError("expected frozen dataclass")
