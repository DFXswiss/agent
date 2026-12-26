"""Runner versions: `YYYY.M.D.HHMM`, the time of the commit; the parts have no leading zeros."""

from __future__ import annotations

import re

VERSION_RE = re.compile(r"\d{4}\.\d{1,2}\.\d{1,2}\.\d{1,4}")


def parse(version: object) -> tuple[int, ...] | None:
    """The parts as numbers, None for anything else than a version."""
    if not isinstance(version, str) or VERSION_RE.fullmatch(version) is None:
        return None
    return tuple(int(part) for part in version.split("."))
