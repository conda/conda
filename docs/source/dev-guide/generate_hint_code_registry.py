#!/usr/bin/env python3
# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""Generate the developer registry of structured error hint codes.

Run the ``generate-hint-code-registry`` pre-commit hook, or run directly:

    python docs/source/dev-guide/generate_hint_code_registry.py
"""

from __future__ import annotations

import ast
import json  # noqa: TID251
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

SOURCE_ROOT = Path(__file__).resolve().parents[3] / "conda"
REGISTRY_PATH = Path(__file__).with_name("hint-code-registry.json")


@dataclass(frozen=True)
class HintRecord:
    """A hint code and message with the symbols that declare it."""

    hint_code: str
    text: str
    locations: tuple[str, ...]


def _read_text(node: ast.AST) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(
            f"{{{ast.unparse(part.value)}}}"
            if isinstance(part, ast.FormattedValue)
            else part.value
            for part in node.values
        )
    return "(generated at runtime)"


def _iter_hints(node: ast.AST, scope: str) -> Iterator[tuple[str, str, str]]:
    if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
        scope = f"{scope}.{node.name}"
    if isinstance(node, ast.Dict):
        fields = {
            key.value: value
            for key, value in zip(node.keys, node.values)
            if isinstance(key, ast.Constant) and isinstance(key.value, str)
        }
        code = fields.get("hint_code")
        if (
            isinstance(code, ast.Constant)
            and isinstance(code.value, str)
            and "text" in fields
        ):
            yield code.value, _read_text(fields["text"]), scope
    for child in ast.iter_child_nodes(node):
        yield from _iter_hints(child, scope)


def collect_hint_records(source_root: Path = SOURCE_ROOT) -> list[HintRecord]:
    """Collect literal hint codes and merge matching code/message pairs."""
    grouped: dict[tuple[str, str], set[str]] = {}
    for path in source_root.rglob("*.py"):
        parts = path.relative_to(source_root.parent).with_suffix("").parts
        module = ".".join(parts[:-1] if parts[-1] == "__init__" else parts)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for code, text, scope in _iter_hints(tree, module):
            grouped.setdefault((code, text), set()).add(scope)
    return [
        HintRecord(code, text, tuple(sorted(locations)))
        for (code, text), locations in sorted(grouped.items())
    ]


def render_registry_json(records: Iterable[HintRecord]) -> str:
    """Render the sorted hint records as JSON."""
    hints = [
        {
            "hint_code": record.hint_code,
            "text": record.text,
            "locations": record.locations,
        }
        for record in records
    ]
    return json.dumps({"hints": hints}, indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":
    REGISTRY_PATH.write_text(
        render_registry_json(collect_hint_records()),
        encoding="utf-8",
        newline="\n",
    )
