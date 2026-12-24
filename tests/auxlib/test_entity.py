# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
from __future__ import annotations

import pytest

from conda.auxlib.entity import Entity, StringField
from conda.auxlib.exceptions import ValidationError


class Record(Entity):
    name = StringField()
    build = StringField(required=False, aliases=("build_string",))
    source = StringField(required=False)
    label = StringField(required=False, default="default")


class InstalledRecord(Record):
    source = "installed"


@pytest.mark.parametrize(
    ("values", "build", "source"),
    [
        ({"build_string": "a"}, "a", "installed"),
        ({"build": "b", "build_string": "a", "source": "local"}, "b", "local"),
    ],
)
def test_optional_fields(values, build, source):
    record = InstalledRecord(name="example", **values)
    assert record.build == build
    assert record.source == source
    assert record.label == "default"


@pytest.mark.parametrize("values", [{}, {"name": "example", "source": []}])
def test_field_validation(values):
    with pytest.raises(ValidationError):
        InstalledRecord(**values)
