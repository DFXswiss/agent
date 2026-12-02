"""The guest version, derived from the guest's contract changes (HOT-23, ADR-491); standard library only.

Every change of the contracts the guest validates against, and every other change of the guest the runner must tell
apart, is one file `contract_changes/<NAME>.json`. The pull request that makes the change adds the file and nothing
ever changes or removes it afterwards (`scripts/guest_version.py` checks both against the base). The version is the one
of `contract_changes/base.json`, the last version of the former rule, with the minor raised by the number of change
files. So two pull requests that each add a change never write the same line, `develop` gets a higher version with
every change, and the runner tells guests apart by the names of the changes their golden holds
(`agent_runner.subagents.guest_features.Change`).

A name is `[A-Z0-9][A-Za-z0-9._-]{0,63}`: the ticket or ADR of the change, for example `HOT-52-waiting`. Hidden files,
directories and files that do not end in `.json` are not changes. Anything else this module cannot read raises: the
guest does not start with a version it cannot derive, and a golden is not built from such a tree.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

DIRECTORY = Path(__file__).resolve().parent / "contract_changes"
"""The change files of this guest."""
BASE = "base.json"
"""`{"version": "<major>.<minor>.<patch>"}`: the version before the first change file."""
NAME_RE = re.compile(r"^[A-Z0-9][A-Za-z0-9._-]{0,63}$")
_VERSION_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


def changes(directory: Path = DIRECTORY) -> tuple[str, ...]:
    """The names of the change files of `directory`, sorted (`ValueError` for a `.json` file with another name)."""
    names: list[str] = []
    for path in directory.iterdir():
        if path.name.startswith(".") or path.suffix != ".json" or path.name == BASE or not path.is_file():
            continue
        if not NAME_RE.fullmatch(path.stem):
            raise ValueError(f"{path.name}: a change file is named <NAME>.json with NAME matching {NAME_RE.pattern}")
        names.append(path.stem)
    return tuple(sorted(names))


def base(directory: Path = DIRECTORY) -> tuple[int, int, int]:
    """The version of `base.json` (`ValueError` when it does not read as `{"version": "<major>.<minor>.<patch>"}`)."""
    try:
        document = json.loads((directory / BASE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError(f"{directory / BASE} is missing or no JSON") from None
    found = document.get("version") if isinstance(document, dict) else None
    match = _VERSION_RE.fullmatch(found) if isinstance(found, str) else None
    if match is None:
        raise ValueError(f'{directory / BASE}: not {{"version": "<major>.<minor>.<patch>"}}')
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def version(directory: Path = DIRECTORY) -> str:
    """The version of `base.json` with the minor raised by the number of change files."""
    major, minor, patch = base(directory)
    return f"{major}.{minor + len(changes(directory))}.{patch}"
