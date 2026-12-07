# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""``--json`` stdout for install/create/update/remove must be valid JSON only."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pathlib import Path

    from conda.testing.fixtures import (
        CondaCLIFixture,
        PathFactoryFixture,
        TmpEnvFixture,
    )

pytestmark = [
    pytest.mark.integration,
    pytest.mark.usefixtures("parametrized_solver_fixture"),
]


def _json_documents(stdout: str) -> list:
    # Fetch progress is streamed as NUL-separated JSON documents before the result.
    return [json.loads(doc) for doc in stdout.split("\0") if doc.strip()]


def test_create_json(
    test_recipes_channel: Path,
    path_factory: PathFactoryFixture,
    conda_cli: CondaCLIFixture,
):
    prefix = path_factory()
    stdout, stderr, _ = conda_cli(
        "create", f"--prefix={prefix}", "dependent", "--yes", "--json"
    )
    assert _json_documents(stdout)[-1]["success"], stderr


@pytest.mark.parametrize(
    "args",
    [
        ("install", "dependent=2.0"),
        ("update", "dependent"),
        ("install", "dependent"),  # nothing to do
        ("remove", "dependent"),
    ],
)
def test_modify_env_json(
    test_recipes_channel: Path,
    tmp_env: TmpEnvFixture,
    conda_cli: CondaCLIFixture,
    args: tuple[str, ...],
):
    with tmp_env("dependent=1.0") as prefix:
        command, *specs = args
        stdout, stderr, _ = conda_cli(
            command, f"--prefix={prefix}", *specs, "--yes", "--json"
        )
        assert _json_documents(stdout)[-1]["success"], stderr
