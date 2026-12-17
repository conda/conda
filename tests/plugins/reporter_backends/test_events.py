# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
import pickle

from conda.plugins.reporter_backends.events import StructuredDataEvent, TextEvent


def test_structured_data_event_is_picklable():
    ev = StructuredDataEvent(
        payload={"/opt/base": {"name": "base", "active": True}},
        fields=["name", "active", "key"],
        formats={"active": ("mapping", {True: "*"})},
    )
    assert pickle.loads(pickle.dumps(ev)) == ev


def test_structured_data_event_picklable_with_tuple_format():
    """Tuple format specs (formatter_name, *args) must survive pickle round-trips."""
    ev = StructuredDataEvent(
        payload={"/envs/a": {"frozen": True}, "/envs/b": {"frozen": False}},
        fields=["frozen", "key"],
        formats={"frozen": ("mapping", {True: "+"})},
    )
    rt = pickle.loads(pickle.dumps(ev))
    assert rt == ev
    assert rt.formats["frozen"] == ("mapping", {True: "+"})


def test_structured_data_event_is_frozen():
    ev = StructuredDataEvent(payload={}, fields=[], formats={})
    try:
        ev.fields = ["x"]
    except Exception as exc:
        assert "frozen" in str(exc).lower() or "cannot assign" in str(exc).lower()
    else:
        raise AssertionError("expected frozen dataclass")


def test_structured_data_event_three_arg_construction_still_works():
    """The 3-argument positional construction must keep working (payload, fields, formats)."""
    ev = StructuredDataEvent(
        payload={"/envs/x": {"name": "x"}},
        fields=["name", "key"],
        formats={},
    )
    assert ev.payload == {"/envs/x": {"name": "x"}}


def test_text_event_is_frozen():
    ev = TextEvent(text="hello")
    try:
        ev.text = "changed"
    except Exception as exc:
        assert "frozen" in str(exc).lower() or "cannot assign" in str(exc).lower()
    else:
        raise AssertionError("expected frozen dataclass")


def test_text_event_is_picklable():
    ev = TextEvent(text="\n# conda environments:\n#\n# * -> active\n# + -> frozen")
    assert pickle.loads(pickle.dumps(ev)) == ev
