# Writing error guidelines

Remember these are guidelines not strict rules for writing out error messages and hints for users.

Tone should always aim to be direct, neutral, and technical.

When writing or evaluating an error message, ask: can a user act on this? Acting includes fixing the problem, retrying, or any action that might achieve their intention. If yes, add hints. If no, omit hints and include diagnostic details for developers and others to fix the problem.

When new errors are introduced, start with an explanatory message. Only add summary, cause, or hints if required and especially if it can help the user.

## Error messaging fields

A `CondaError` takes its headline text as its first argument (`message`). The
optional `summary`, `cause`, and `hints` fields are passed through the
`guidance` keyword argument:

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

`message`:

**Purpose:** The original exception text. `message` is the headline when no `summary` is set. `message` remains what `str(exc)` returns for tests and downstream code.

- Carries full details especially if summary is set.
- Breaking headline rules is acceptable if a summary is given.
- If changing an error message, remember to check if tests rely on message text.

`summary`:

**Purpose:** A replacement headline for when `message` can't meet the headline
rules and can't safely be rewritten (long, multi-line, mechanism-first, or
exposing internals).

- Setting `summary` hides `message` from terminal output (both appear in
  `--json`). Move any detail the user needs into `cause` or hints.

`cause`:

- Add it only when it explains something the headline does not.
- Distinguish a confirmed cause from a possible one.

`hints`:

Hints are for users to get them back on track. The dataclass `GuidanceHint` holds the information for the hints with `text` and `hint_code` fields. The `text` field should follow the following guidelines.

- One hint per action.
- Start with the action, in imperative form.
- Put commands on their own line.
- In general, list the safest useful step first.
- Explain the effect of any override or configuration change.
- Use user's actual values where possible.

`hint_code`s are attached to hints as a shorthand for developers, automation and documentation. They should be stable, unique, and snake_case.

## Error messaging antipatterns

- Don't blame the user in `message`, `summary`, or `cause`. Describe the mechanism. (For example, don't use "You entered an invalid option." Instead, use "Unrecognized option `--foo`.") Imperative hints ("Run …") are fine.
- Don't repeat `message` in `summary` or `cause`. Each field adds new information.

## Good examples matching these guidelines

- `conda/cli/main_list.py`: ``No packages match '{regex}'.`` names the failing input and stops.
- `conda/exceptions.py`: "Cannot mix environment file formats." states the mechanism without blaming the user.
- `conda/exceptions.py`: a hint that starts with the action ("Check for pinned packages") and puts the command on its own line.
