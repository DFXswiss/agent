"""The form of a pull request's text, checked on every push."""

from __future__ import annotations

import re

SECTION_RE = re.compile(r"^## Production impact$", re.MULTILINE)
FLAG_RE = re.compile(r"^Feature flag: \w+$", re.MULTILINE)


def problems(text: str, added: list[str]) -> list[str]:
    found = [] if SECTION_RE.search(text) else ["the section `## Production impact` is missing"]
    if any(path.startswith("src/routes/") for path in added) and not FLAG_RE.search(text):
        found.append("the line `Feature flag: <name>` is missing")
    return found
