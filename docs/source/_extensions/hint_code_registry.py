# Copyright (C) 2012 Anaconda, Inc
# SPDX-License-Identifier: BSD-3-Clause
"""Render the generated hint-code registry from JSON."""

from __future__ import annotations

import csv
from io import StringIO
from typing import TYPE_CHECKING

from docutils.parsers.rst import directives
from docutils.parsers.rst.directives.tables import CSVTable
from sphinx.util.docutils import SphinxDirective

from conda.common.serialize import json

if TYPE_CHECKING:
    from sphinx.application import Sphinx
    from sphinx.util.typing import ExtensionMetadata


class HintCodeRegistryDirective(SphinxDirective, CSVTable):
    """Render the registry JSON with the built-in CSV table directive."""

    optional_arguments = 0
    has_content = False
    option_spec = {"file": directives.unchanged_required}

    def get_csv_data(self) -> tuple[StringIO, str]:
        if "file" not in self.options:
            raise self.error(
                "The hint-code-registry directive requires a :file: option."
            )
        relative_path, registry_path = self.env.relfn2path(self.options["file"])
        self.env.note_dependency(relative_path)
        try:
            hints = json.read(path=registry_path)["hints"]
        except (OSError, ValueError) as exc:
            raise self.error(str(exc)) from exc

        stream = StringIO(newline="")
        writer = csv.writer(stream)
        writer.writerow(("Hint code", "Hint message", "Declared in"))
        for hint in hints:
            locations = "\n\n".join(f"``{location}``" for location in hint["locations"])
            writer.writerow((f"``{hint['hint_code']}``", hint["text"], locations))
        stream.seek(0)

        self.options.update({"header-rows": 1, "widths": [22, 43, 35]})
        return stream, registry_path


def setup(app: Sphinx) -> ExtensionMetadata:
    app.add_directive("hint-code-registry", HintCodeRegistryDirective)
    return {
        "version": "0.1",
        "parallel_read_safe": True,
        "parallel_write_safe": True,
    }
