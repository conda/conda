# Writing error guidelines

Remember these are guidelines not strict rules for writing out error messages and hints for users.

Tone should always aim to be direct, neutral, and technical.

When writing or evaluating an error message, ask: can a user act on this? Acting includes fixing the problem, retrying, or any action that might achieve their intention. If yes, add hints. If no, omit hints and include diagnostic details for developers and others to fix the problem.

When new errors are introduced, start with an explanatory message. Only add summary, cause, or hints if required and especially if it can help the user.

## Error messaging fields

A `CondaError` takes its headline text as its first argument (`message`). The optional `summary`, `cause`, and `hints` fields are passed through the `guidance` keyword argument:

```python
from conda.exceptions import CondaValueError

raise CondaValueError(
    "Could not find environment file: env.yml",
    guidance={
        "summary": "Could not find environment file env.yml.",
        "cause": "No file exists at that path.",
        "hints": [
            {
                "text": "Check the path and try again.",
                "hint_code": "check_env_file_path",
            },
        ],
    },
)
```

Headline Guidelines (for message and summary):

- One sentence, ≤ ~120 chars, stating what failed and naming the affected object.
- Be specific.
- Remember to use a direct and neutral tone.

```{admonition} Reminder
:class: note

The length and shape rules above are the target for new and rewritten headlines.
Many existing messages are longer, multi-line, or mechanism-first and the
existence of these rules does not mandate that they have to change immediately.
```

| Do | Don't |
| --- | --- |
| `No packages match '{regex}'.` | `Your search did not match any packages.` |
| `Cannot use CONDA_FORCE_32BIT=1 in the base environment.` | `You can't use CONDA_FORCE_32BIT=1 in base env` |
| `Steps {necessary_steps} require elevated (su or sudo) permissions` | `Some steps require elevated permissions.` |
| `Could not read environment file env.yml: permission denied.` | `File error.` |

`message`:

**Purpose:** The original exception text. `message` is the headline when no `summary` is set. For a leaf `CondaError`, `str(exc)` continues to return `message` with any template values formatted, and does not apply `summary`. Tests and downstream code will receive that `message` text.

- Carries full details especially if summary is set.
- Breaking headline rules is acceptable if a summary is given.
- If changing an error message, remember to check if tests rely on message text.

`summary`:

**Purpose:** A replacement headline for when `message` can't meet the headline rules and can't safely be rewritten (long, multi-line, mechanism-first, or exposing internals).

- Setting `summary` hides `message` from terminal output (both appear in
  `--json`). Move any detail the user needs into `cause` or hints.

| Do | Don't |
| --- | --- |
| `Could not find environment file: env.yml.` | `The command failed.` |
| `5 requested packages were not found in the configured channels.` | `Many packages are unavailable at once.` |
| `Unable to load the 'pip' environment installer for env.yml.` | `Unable to install package for pip.` |
| `Conda could not find a compatible set of packages to satisfy the requested specifications.` | `The solver failed.` |

`cause`:

- Add it only when it explains something the headline does not.
- Distinguish a confirmed cause from a possible one.

| Do | Don't |
| --- | --- |
| `The planned transaction would uninstall the conda package without linking a replacement.` | `Conda cannot remove itself.` |
| `The server may be temporarily unavailable.` | `The server is down.` |
| `The cause is often channel configuration, an incomplete package index, or a platform mismatch.` | `Your channels are misconfigured.` |
| `The path may have been created by another package manager.` | `Another package manager created this path.` |

`hints`:

Hints are for users to get them back on track. The dataclass `GuidanceHint` holds the information for the hints with `text` and `hint_code` fields. Use the following guidelines for the `text` field.

- One hint per action.
- Start with the action, in imperative form.
- Put commands on their own line.
- In general, list the safest useful step first.
- Explain the effect of any override or configuration change.
- Use user's actual values where possible.

| Do | Don't |
| --- | --- |
| `Check for pinned packages:`<br>`conda config --show pinned_packages` | `You should probably check your pinned packages.` |
| Pass `--clobber` to overwrite the existing path. | `Try --clobber or something else.` |

`hint_code`s are attached to hints as a shorthand for developers, automation and documentation. They should be stable, unique, and snake_case.

| Do | Don't |
| --- | --- |
| `check_env_file_path` | `checkEnvFile` |
| `use_non_base_env` | `use-non-base-env` |

## Error messaging antipatterns

- Don't blame the user in `message`, `summary`, or `cause`. Describe the mechanism. (For example, don't use "You entered an invalid option." Instead, use "Unrecognized option `--foo`.") Imperative hints ("Run …") are fine.
- Don't repeat `message` in `summary` or `cause`. Each field adds new information.

## Good examples matching these guidelines

- `conda/cli/main_list.py`: ``No packages match '{regex}'.`` names the failing input and stops.
- `conda/exceptions.py`: "Cannot mix environment file formats." states the mechanism without blaming the user.
- `conda/core/launchers.py`: "Could not find {short_path!r} in the conda-launchers package. Install conda-launchers with support for {subdir!r}." names both the missing file and the concrete action.
- `conda/core/link.py`: `RemoveError` pairs the summary "Conda cannot remove itself." with the cause "The planned transaction would uninstall the conda package without linking a replacement." and actionable hints.
- `conda/plugins/subcommands/plugins/package_validation.py`: `` `conda plugins update` cannot set environment variables from environment files. `` names the command and the unsupported operation without blame.
