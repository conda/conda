# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from conda.base.context import reset_context
from conda.common.compat import on_win
from conda.exceptions import ResolvePackageNotFound, UnsatisfiableError
from conda.models.match_spec import MatchSpec
from conda.models.records import PackageRecord
from conda.testing import helpers

with helpers.deprecated_import("conda.resolve"):
    from conda.resolve import Resolve

if TYPE_CHECKING:
    from pytest_mock import MockerFixture


def test_Resolve_make_channel_priorities():
    channels = ["conda-canary", "defaults", "conda-forge"]
    names = (
        "conda-canary",
        "pkgs/main",
        "pkgs/r",
        *(["pkgs/msys2"] if on_win else []),
        "conda-forge",
    )
    assert Resolve._make_channel_priorities(channels) == {
        name: weight for weight, name in enumerate(names)
    }


def test_specs_by_name_copy_is_independent() -> None:
    """Copying specs_by_name with a dict comprehension must yield independent lists."""
    seed = {
        "numpy": [MatchSpec("numpy>=1.20")],
        "scipy": [MatchSpec("scipy")],
    }
    copy = {k: list(v) for k, v in seed.items()}

    assert copy["numpy"] is not seed["numpy"], "values must be distinct list objects"
    copy["numpy"].append(MatchSpec("numpy<2"))
    assert len(seed["numpy"]) == 1, "seed must not be mutated by changes to the copy"
    assert len(copy["numpy"]) == 2


def test_solve_wrong_version_calls_find_conflicts(
    mocker: MockerFixture,
) -> None:
    """Wrong-version specs route through find_conflicts without crashing.

    build_conflict_map cannot derive chains when no package matches the spec,
    so bad_deps has the classified shape but empty category sets.
    """
    rec = helpers.record(name="foo", version="1.0")
    resolve = Resolve({rec: rec})
    spec = MatchSpec("foo=99.0")

    mocker.patch("conda.resolve.Resolve.get_reduced_index", return_value={})
    find_conflicts = mocker.spy(resolve, "find_conflicts")
    unsatisfiable_init = mocker.spy(UnsatisfiableError, "__init__")

    with pytest.raises(UnsatisfiableError):
        resolve.solve([spec])

    find_conflicts.assert_called_once_with({spec}, None, None)
    bad_deps = unsatisfiable_init.call_args.args[1]
    assert bad_deps == {
        "python": set(),
        "request_conflict_with_history": set(),
        "direct": set(),
        "virtual_package": set(),
    }


def test_solve_missing_package_raises_resolve_package_not_found(
    mocker: MockerFixture,
) -> None:
    """Missing packages use the dependency-chain shape expected by the exception."""
    rec = helpers.record(name="foo", version="1.0")
    resolve = Resolve({rec: rec})
    spec = MatchSpec("bar")

    mocker.patch("conda.resolve.Resolve.get_reduced_index", return_value={})

    with pytest.raises(ResolvePackageNotFound) as exc_info:
        resolve.solve([spec])

    assert exc_info.value.bad_deps == (spec,)


def test_classic_order_ignores_date_without_timestamp(monkeypatch):
    monkeypatch.setenv("CONDA_SOLVER_IGNORE_TIMESTAMPS", "false")
    reset_context()
    kwargs = dict(name="pkg", version="1", build_number=0, channel="@", subdir="noarch")
    date_only = PackageRecord(**kwargs, build="z", date="1970-01-02T00:00:00")
    timestamped = PackageRecord(**kwargs, build="a", timestamp=1)
    resolver = Resolve({record: record for record in (date_only, timestamped)})
    assert resolver.groups["pkg"] == [timestamped, date_only]
