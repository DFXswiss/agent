"""The list of the core repositories (ADR-1137 section 1): the versioned file `core_repos.json` next to this module.

One entry per repository of the section "Core repositories" of `docs/a38.md`, in its order:

- `repo` (`owner/name`, as the document names it) or, for a repository the document names without its name, `alias`
  (`api`, `internal`); the hub's environment maps an alias to its `owner/name` (`AGENT_HUB_CORE_REPO_ALIASES`,
  `agent_hub.config`), so no private name enters this public repository;
- `branches`: the listed branches of the row (`Branches:`), in its order;
- `heavy_suites`: the names of its heavy suites, the code spans of its row `Heavy suites ...:` that are no file path
  (no `/`), in their order; `none` is the empty list;
- `when` (optional, only `reached`): the repository is listed only while the platform's GitHub App reaches it
  (`agent_hub.pulls.sync`), the row's line `Listed: once the App reaches it`; without the key it is always listed.

`tests/platform/hub/pulls/test_core_repos_doc.py` fails when the file and the document differ in a repository, a branch
or a heavy suite name. `load` refuses every form error (`CoreReposInvalid`); the job `pulls.sync_repos` loads the file
on every pass, so a file out of form fails the hub's start (the job runs at start).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PATH = Path(__file__).with_name("core_repos.json")
MAX_FILE_BYTES = 64 * 1024
REPO_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}")
"""`owner/name` as GitHub allows them (an owner of at most 39 characters)."""
ALIAS_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")
BRANCH_RE = re.compile(r"[A-Za-z0-9._/-]{1,255}")
MAX_SUITE_CHARS = 200
_ENTRY_KEYS = frozenset({"repo", "alias", "branches", "heavy_suites", "when"})
REACHED = "reached"
"""The one value of `when`."""


class CoreReposInvalid(ValueError):
    """`core_repos.json` is out of form; the message names the entry and the rule."""


@dataclass(frozen=True)
class CoreRepo:
    """One entry of the file: exactly one of `repo` and `alias`."""

    repo: str | None
    alias: str | None
    branches: tuple[str, ...]
    heavy_suites: tuple[str, ...]
    when_reached: bool = False
    """Whether the repository is listed only while the App reaches it (`when`)."""

    @property
    def key(self) -> str:
        """How the entry is named: `owner/name` in lower case, or `alias:<alias>`."""
        return f"alias:{self.alias}" if self.alias is not None else str(self.repo).lower()


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for key, value in pairs:
        if key in found:
            raise CoreReposInvalid(f"the key {key!r} is repeated")
        found[key] = value
    return found


def _names(value: object, what: str, where: str, pattern: re.Pattern[str] | None) -> tuple[str, ...]:
    """A list of unique, non-empty strings (each matching `pattern` when given)."""
    if not isinstance(value, list):
        raise CoreReposInvalid(f"{where}: {what} must be a list")
    names: list[str] = []
    for item in value:
        if not isinstance(item, str) or item.strip() != item or not item:
            raise CoreReposInvalid(f"{where}: every entry of {what} is a non-empty string without surrounding spaces")
        if pattern is not None and pattern.fullmatch(item) is None:
            raise CoreReposInvalid(f"{where}: {item!r} is no valid entry of {what}")
        if len(item) > MAX_SUITE_CHARS:
            raise CoreReposInvalid(f"{where}: an entry of {what} is longer than {MAX_SUITE_CHARS} characters")
        if item in names:
            raise CoreReposInvalid(f"{where}: {item!r} is named twice in {what}")
        names.append(item)
    return tuple(names)


def _entry(value: object, index: int) -> CoreRepo:
    where = f"entry {index + 1}"
    if not isinstance(value, dict):
        raise CoreReposInvalid(f"{where} must be an object")
    unknown = set(value) - _ENTRY_KEYS
    if unknown:
        raise CoreReposInvalid(f"{where}: unknown keys {sorted(unknown)}")
    repo, alias = value.get("repo"), value.get("alias")
    if (repo is None) == (alias is None):
        raise CoreReposInvalid(f"{where} names exactly one of repo and alias")
    if repo is not None and (not isinstance(repo, str) or REPO_RE.fullmatch(repo) is None):
        raise CoreReposInvalid(f"{where}: repo must be owner/name")
    if alias is not None and (not isinstance(alias, str) or ALIAS_RE.fullmatch(alias) is None):
        raise CoreReposInvalid(f"{where}: alias must be 1 to 32 of a-z, 0-9, '_' and '-', starting with a letter")
    if "branches" not in value or "heavy_suites" not in value:
        raise CoreReposInvalid(f"{where} needs branches and heavy_suites")
    branches = _names(value["branches"], "branches", where, BRANCH_RE)
    if not branches:
        raise CoreReposInvalid(f"{where} lists no branch")
    if "when" in value and (value["when"] != REACHED or repo is None):
        raise CoreReposInvalid(f"{where}: when is only {REACHED!r}, and only with repo")
    suites = _names(value["heavy_suites"], "heavy_suites", where, None)
    return CoreRepo(repo, alias, branches, suites, "when" in value)


def parse(document: object) -> tuple[CoreRepo, ...]:
    """The entries of a loaded document; refuses every form error."""
    if not isinstance(document, dict) or set(document) != {"repositories"}:
        raise CoreReposInvalid("the file is one object with the one key repositories")
    entries = document["repositories"]
    if not isinstance(entries, list) or not entries:
        raise CoreReposInvalid("repositories must be a non-empty list")
    found: list[CoreRepo] = []
    for index, value in enumerate(entries):
        entry = _entry(value, index)
        if any(other.key == entry.key for other in found):
            raise CoreReposInvalid(f"entry {index + 1}: the repository is listed twice")
        found.append(entry)
    return tuple(found)


def load(path: Path = PATH) -> tuple[CoreRepo, ...]:
    """Read and check the file (strict UTF-8 JSON without repeated keys, at most 64 KiB)."""
    raw = path.read_bytes()
    if len(raw) > MAX_FILE_BYTES:
        raise CoreReposInvalid("the file is larger than 64 KiB")
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=_object)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise CoreReposInvalid("the file is no UTF-8 JSON") from None
    return parse(document)
