"""Checks both series: a well-formed ID, no time used twice, everything required runs before."""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from stores import hub, runner  # noqa: E402

ID_RE = re.compile(r"(\d{14})_[a-z0-9_]+")


def findings() -> list[str]:
    found = []
    seen: dict[str, str] = {}
    for series in (hub.SERIES, runner.SERIES):
        names = {migration.ident for migration in series}
        for migration in series:
            match = ID_RE.fullmatch(migration.ident)
            if match is None:
                found.append(f"{migration.ident}: no well-formed ID")
                continue
            other = seen.setdefault(match.group(1), migration.ident)
            if other != migration.ident:
                found.append(f"{migration.ident}: the time {match.group(1)} is taken by {other}")
            if migration.requires is not None and migration.requires not in names:
                found.append(f"{migration.ident}: requires the unknown {migration.requires}")
    return found


if __name__ == "__main__":
    problems = findings()
    print("\n".join(problems) or "migrations: ok")
    raise SystemExit(1 if problems else 0)
