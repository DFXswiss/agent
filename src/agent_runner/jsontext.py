"""Whether a JSON value from outside can be stored: the rule of the journal records and of the steps of a person's tool,
without a database at hand (the tool checks with it too, `agent_runner.workvm.browser_rules`)."""

from __future__ import annotations

import re

_UNSTORABLE_RE = re.compile("[\\x00\\ud800-\\udfff]")
MAX_DEPTH = 64


def storable(value: object, depth: int = 0) -> bool:
    """No NUL character or lone surrogate anywhere (PostgreSQL `jsonb` refuses them; a refused record must not stall
    the VM's journal) and a bounded nesting depth."""
    if depth > MAX_DEPTH:
        return False
    if isinstance(value, str):
        return _UNSTORABLE_RE.search(value) is None
    if isinstance(value, dict):
        return all(storable(k, depth + 1) and storable(v, depth + 1) for k, v in value.items())
    if isinstance(value, list):
        return all(storable(item, depth + 1) for item in value)
    return True
