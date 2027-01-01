"""The repositories the hub measures (ADR-2852 point 10): the versioned file `repositories.json` next to this module. A
repository joins by its entry there and by nothing else.

- `repo` (`owner/name`) or `alias`, as `agent_hub.pulls.core_repos` names it;
- `endpoints_per_vm`: how many endpoints one VM measures, at most `rules.MAX_ROWS`;
- `seconds_per_endpoint`: how long one measurement takes with its set-up, for the order of the VMs;
- `least_cores` (optional): the fewest cores of the VM of a test run, for a repository whose test runs need the memory
  that comes with them;
- `least_cores_of` (optional): the same for the test runs whose name begins with a text, as `{"e2e/": 8}`, for a
  repository where only some need it. The cores in a row are those of its last run anywhere, also on a machine with
  more memory per core, so they alone may give a VM that cannot run the test;
- `beside` (optional): the repositories a VM needs next to the measured one, by their name or `alias:<alias>`. Each VM
  gets them at the head of develop the run was started with, in `/<alias>`, or in `/<name>` without the owner
  (`agent_hub.measuring.sources`);
- `folder` (optional): the directory a VM gets this repository in beside another one, in place of its name: the tests
  of the measured repository look for it there, also after GitHub renamed it.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from agent_hub import vm_size
from agent_hub.measuring.rules import MAX_ROWS
from agent_hub.pulls import core_repos

PATH = Path(__file__).with_name("repositories.json")
_NUMBERS = ("endpoints_per_vm", "seconds_per_endpoint")
_OPTIONAL = {"beside", "folder", "least_cores", "least_cores_of"}
_FOLDER = re.compile(r"[a-z0-9][a-z0-9_.-]{0,99}")
"""The form the device takes (`agent_runner.ci.measuring.FOLDER`)."""


class RepositoriesInvalid(ValueError):
    """`repositories.json` is out of form; the message names the entry and the rule."""


@dataclass(frozen=True)
class Repository:
    """One entry of the file; `key` as `CoreRepo.key`."""

    key: str
    endpoints_per_vm: int
    seconds_per_endpoint: int
    beside: tuple[str, ...] = ()
    least_cores: int = 1
    least_cores_of: tuple[tuple[str, int], ...] = ()
    folder: str | None = None

    def fewest_cores(self, test: str) -> int:
        """The fewest cores of the VM of this test run."""
        return max([self.least_cores, *(cores for start, cores in self.least_cores_of if test.startswith(start))])


def _is_size(value: object) -> bool:
    return type(value) is int and value in vm_size.ALL_SIZES


def _beside(value: object, where: str, own: str, known: frozenset[str]) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(key, str) for key in value):
        raise RepositoriesInvalid(f"{where}: beside is a list of names")
    keys = tuple(key.lower() for key in value)
    if own in keys or not set(keys) <= known:
        raise RepositoriesInvalid(f"{where}: beside names other core repositories with the branch develop")
    return keys


def _entry(value: object, index: int, known: frozenset[str]) -> Repository:
    where = f"entry {index + 1}"
    names = {"repo", "alias"} & set(value) if isinstance(value, dict) else set()
    if not isinstance(value, dict) or len(names) != 1 or set(value) - _OPTIONAL != names | set(_NUMBERS):
        raise RepositoriesInvalid(
            f"{where} has exactly one of repo and alias, and {', '.join(_NUMBERS)}; "
            f"{' and '.join(sorted(_OPTIONAL))} are optional"
        )
    key = f"alias:{value['alias']}" if "alias" in value else str(value["repo"]).lower()
    if key not in known:
        raise RepositoriesInvalid(f"{where}: {key} is no core repository with the branch develop")
    for name in _NUMBERS:
        if type(value[name]) is not int or value[name] < 1:
            raise RepositoriesInvalid(f"{where}: {name} is a whole number from 1")
    if value["endpoints_per_vm"] > MAX_ROWS:
        raise RepositoriesInvalid(f"{where}: endpoints_per_vm is at most {MAX_ROWS}")
    cores = value.get("least_cores", 1)
    sizes = ", ".join(map(str, vm_size.ALL_SIZES))
    if not _is_size(cores):
        raise RepositoriesInvalid(f"{where}: least_cores is one of {sizes}")
    some = value.get("least_cores_of", {})
    if not isinstance(some, dict) or "" in some or not all(map(_is_size, some.values())):
        raise RepositoriesInvalid(f"{where}: least_cores_of gives the beginning of a test run's name one of {sizes}")
    beside = _beside(value.get("beside", []), where, key, known)
    numbers = (value["endpoints_per_vm"], value["seconds_per_endpoint"])
    folder = value.get("folder")
    if "folder" in value and (not isinstance(folder, str) or _FOLDER.fullmatch(folder) is None):
        raise RepositoriesInvalid(f"{where}: folder is the name of a directory")
    return Repository(key, *numbers, beside, cores, tuple(some.items()), folder)


def parse(document: object) -> tuple[Repository, ...]:
    """The entries of a loaded document; refuses every form error."""
    entries = document["repositories"] if isinstance(document, dict) and set(document) == {"repositories"} else None
    if not isinstance(entries, list):
        raise RepositoriesInvalid("the file is one object with the one key repositories, a list")
    known = frozenset(repo.key for repo in core_repos.load() if "develop" in repo.branches)
    found = tuple(_entry(value, index, known) for index, value in enumerate(entries))
    if len({repo.key for repo in found}) != len(found):
        raise RepositoriesInvalid("a repository is named twice")
    folders = {repo.key: repo.folder for repo in found if repo.folder is not None}
    for repo in found:
        if len({folders.get(key, re.split("[/:]", key)[1]) for key in repo.beside}) != len(repo.beside):
            raise RepositoriesInvalid(f"{repo.key}: two repositories of beside share a directory")
    return found


@cache
def measured() -> tuple[Repository, ...]:
    """The entries of the file, read once per process: it is part of the hub's image."""
    return parse(json.loads(PATH.read_text(encoding="utf-8")))
