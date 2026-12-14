# Hint code registry

Structured error hints use stable `hint_code` identifiers for documentation,
automation, and review. This registry lists codes declared in conda's Python
source; codes supplied at runtime by external plugins are not included.

Do not edit `hint-code-registry.json` manually. After adding or changing a hint,
regenerate it and stage the result:

```bash
pre-commit run generate-hint-code-registry --all-files
```

The **Declared in** column shows the Python module, class, or function that contains
the hint. Matching codes and messages share a row. Messages that cannot be read
from source are shown as `(generated at runtime)`.

## Registered hint codes

```{hint-code-registry}
:file: hint-code-registry.json
```
