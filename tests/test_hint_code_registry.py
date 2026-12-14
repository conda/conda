# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from textwrap import dedent

MODULE_PATH = (
    Path(__file__).parents[1]
    / "docs"
    / "source"
    / "dev-guide"
    / "generate_hint_code_registry.py"
)


def _load_generator():
    spec = importlib.util.spec_from_file_location("hint_code_registry", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


registry = _load_generator()


def _write_source(tmp_path: Path, source: str) -> Path:
    source_root = tmp_path / "conda"
    source_root.mkdir()
    (source_root / "example.py").write_text(dedent(source).lstrip(), encoding="utf-8")
    return source_root


def test_collects_inline_hints(tmp_path: Path):
    source_root = _write_source(
        tmp_path,
        """
        def fail():
            raise CondaError(
                guidance={
                    "summary": "The operation could not finish.",
                    "hints": [
                        {
                            "text": "Check the configuration:\\n      conda info",
                            "hint_code": "check_configuration",
                        }
                    ],
                },
            )
        """,
    )

    records = registry.collect_hint_records(source_root)

    assert len(records) == 1
    record = records[0]
    assert record.hint_code == "check_configuration"
    assert record.text == "Check the configuration:\n      conda info"
    assert record.locations == ("conda.example.fail",)


def test_groups_identical_hints_by_code_and_message(tmp_path: Path):
    source_root = _write_source(
        tmp_path,
        """
        hint = {"text": "Check the installer.", "hint_code": "check_installer"}

        class InvalidInstaller:
            def guidance(self):
                hints = []
                hints.append(
                    {"text": "Check the installer.", "hint_code": "check_installer"}
                )
                hints.append(
                    {"text": "Try another installer.", "hint_code": "check_installer"}
                )
                return {"summary": "Installation failed.", "hints": hints}
        """,
    )

    records = registry.collect_hint_records(source_root)

    assert {record.text: record.locations for record in records} == {
        "Check the installer.": (
            "conda.example",
            "conda.example.InvalidInstaller.guidance",
        ),
        "Try another installer.": ("conda.example.InvalidInstaller.guidance",),
    }


def test_checked_in_registry_json_is_current():
    rendered = registry.render_registry_json(registry.collect_hint_records())

    assert registry.REGISTRY_PATH.read_text(encoding="utf-8") == rendered

    payload = json.loads(rendered)
    assert list(payload) == ["hints"]
    codes = {hint["hint_code"] for hint in payload["hints"]}
    assert {
        "check_channel_config",
        "enable_unsatisfiable_hints",
        "review_conflicting_specs",
    } <= codes
    assert all(
        set(hint) == {"hint_code", "locations", "text"} for hint in payload["hints"]
    )
