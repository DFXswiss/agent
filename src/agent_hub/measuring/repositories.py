"""The repositories the hub measures (ADR-2852 point 10): the versioned file `repositories.json` next to this module. A
repository joins by its entry there and by nothing else.

- `repo` (`owner/name`) or `alias`, as `agent_hub.pulls.core_repos` names it;
- `endpoints_per_vm`: how many endpoints one VM measures, at most `rules.MAX_ROWS`;
- `seconds_per_endpoint`: how long one measurement takes with its set-up, for the order of the VMs.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from agent_hub.measuring.rules import MAX_ROWS
from agent_hub.pulls import core_repos

PATH = Path(__file__).with_name("repositories.json")
_NUMBERS = ("endpoints_per_vm", "seconds_per_endpoint")


class RepositoriesInvalid(ValueError):
    """`repositories.json` is out of form; the message names the entry and the rule."""


@dataclass(frozen=True)
class Repository:
    """One entry of the file; `key` as `CoreRepo.key`."""

    key: str
    endpoints_per_vm: int
    seconds_per_endpoint: int


def _entry(value: object, index: int, known: frozenset[str]) -> Repository:
    where = f"entry {index + 1}"
    names = {"repo", "alias"} & set(value) if isinstance(value, dict) else set()
    if not isinstance(value, dict) or len(names) != 1 or set(value) != names | set(_NUMBERS):
        raise RepositoriesInvalid(f"{where} has exactly one of repo and alias, and {', '.join(_NUMBERS)}")
    key = f"alias:{value['alias']}" if "alias" in value else str(value["repo"]).lower()
    if key not in known:
        raise RepositoriesInvalid(f"{where}: {key} is no core repository with the branch develop")
    for name in _NUMBERS:
        if type(value[name]) is not int or value[name] < 1:
            raise RepositoriesInvalid(f"{where}: {name} is a whole number from 1")
    if value["endpoints_per_vm"] > MAX_ROWS:
        raise RepositoriesInvalid(f"{where}: endpoints_per_vm is at most {MAX_ROWS}")
    return Repository(key, value["endpoints_per_vm"], value["seconds_per_endpoint"])


def parse(document: object) -> tuple[Repository, ...]:
    """The entries of a loaded document; refuses every form error."""
    entries = document["repositories"] if isinstance(document, dict) and set(document) == {"repositories"} else None
    if not isinstance(entries, list):
        raise RepositoriesInvalid("the file is one object with the one key repositories, a list")
    known = frozenset(repo.key for repo in core_repos.load() if "develop" in repo.branches)
    found = tuple(_entry(value, index, known) for index, value in enumerate(entries))
    if len({repo.key for repo in found}) != len(found):
        raise RepositoriesInvalid("a repository is named twice")
    return found


@cache
def measured() -> tuple[Repository, ...]:
    """The entries of the file, read once per process: it is part of the hub's image."""
    return parse(json.loads(PATH.read_text(encoding="utf-8")))
