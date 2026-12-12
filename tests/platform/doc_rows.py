"""The rows of a table of the documentation in the form of ADR-1040: a list with one entry per row.

`scripts/reflow_markdown.py` writes a table whose cells hold prose as a list: the entry `- <header>: <cell>` of the
first column and, nested under it, `- <header>: <cell>` for every other non-empty cell, each cell with one sentence
per line. The tests that read such a table as data read it here: `entries` gives every entry as `header -> cell`, its
continuation lines joined with one space. A table that is still a table (short facts) is read the same way: `listed`
first writes every table of the text as such a list, so a reader does not depend on which form a table has.
"""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Iterable
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[2]


def _reflow() -> ModuleType:
    """`scripts/reflow_markdown.py` (`scripts/` is no package)."""
    loaded = sys.modules.get("reflow_markdown")
    if loaded is not None:
        return loaded
    spec = importlib.util.spec_from_file_location("reflow_markdown", REPO_ROOT / "scripts" / "reflow_markdown.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["reflow_markdown"] = module
    spec.loader.exec_module(module)
    return module


REFLOW = _reflow()


def listed(text: str) -> str:
    """`text` with every table written as the list of `table_as_list`, whatever its cells hold."""
    lines = REFLOW.check.scan(text)
    replaced: dict[int, list[str]] = {}
    for block in REFLOW.check.tables(lines):
        first = block[0]
        rows = [row.text[row.start :] for row in block]
        replaced[first.number] = REFLOW.table_as_list(first.text[: first.start], rows)
        replaced.update({row.number: [] for row in block[1:]})
    return "\n".join(part for line in lines for part in replaced.get(line.number, [line.text]))


def entries(text: str, first: str, labels: Iterable[str] = ()) -> list[dict[str, str]]:
    """Every list entry of `text` (its tables read as lists, `listed`) that starts with `- <first>: <cell>`, as
    `header -> cell`: `first`, and every header of `labels` that a nested entry `- <header>: <cell>` of it names; a
    nested entry of another header is left out. Continuation lines join their cell with one space."""
    names = sorted(labels, key=len, reverse=True)
    head = f"- {first}:"
    found: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    indent = 0
    key = ""
    for line in listed(text).split("\n"):
        stripped = line.lstrip(" ")
        depth = len(line) - len(stripped)
        if current is not None and stripped and depth > indent:
            if depth == indent + 2 and stripped.startswith("- "):
                body = stripped[2:]
                key = next((name for name in names if body == f"{name}:" or body.startswith(f"{name}: ")), "")
                current[key] = body[len(key) + 1 :].strip() if key else ""
            else:
                current[key] = f"{current.get(key, '')} {stripped}".strip()
            continue
        if current is not None:
            current.pop("", None)
        current = None
        if stripped == head or stripped.startswith(f"{head} "):
            indent, key = depth, first
            current = {first: stripped[len(head) :].strip()}
            found.append(current)
    if current is not None:
        current.pop("", None)
    return found


def cells(entry: dict[str, str], headers: Iterable[str]) -> list[str]:
    """The cells of an entry in the order of `headers`; a cell the entry does not name is empty."""
    return [entry.get(header, "") for header in headers]
