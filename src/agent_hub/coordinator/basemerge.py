"""The hub prepares the base merge of the working mode `coordinator` (ADR-1469; switch `coordinator_base_merge` of
`src/agent_hub/features.json`).

- **Read** (`overlap`): for a pull request of a task in the mode whose head GitHub reports as conflicting, the hub's
  pull reader lists the files both sides changed since their merge base - the head's (`GET /compare/{base}...{head}`)
  and the base's (`GET /compare/{head}...{base}`), each with the old path of a rename - with its read-only App
  (ADR-1137), on its own loop and budget, right after it built auto-merge's facts of that head
  (`agent_hub.automerge.hubfacts.build_due`). The conflicts of a merge are among these files. Paths and a count are no
  copy of code (E-67). A list GitHub may have cut (`COMPARE_FILES` or more entries) or one that does not read leaves
  the list unknown (None); a failure of the budget is raised like every other read of the build.
- **Kept** (`with_overlap`): the list is kept with the facts of the head under `KEY` (`hub.core_pull_facts.facts`),
  at most `KEPT` paths in their order and the count of all; auto-merge decides nothing on it (its `Facts` do not
  name it) and the facts of its parity with the device are built without it.
- **Taken** (`taken`): the coordinator takes it from the fresh facts of exactly the head (`agent_hub.coordinator.store`)
  and names it in the conflict job (`agent_hub.coordinator.texts`).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from agent_hub.automerge.rules.read import is_holding
from agent_hub.features import COORDINATOR_BASE_MERGE, Switches
from agent_hub.pulls.github_app import GitHubAppError

if TYPE_CHECKING:
    from agent_hub.automerge.hubfacts import Built

FEATURE = COORDINATOR_BASE_MERGE
KEY = "conflict_paths"
"""The key of the list in the facts of the head."""
COMPARE_FILES = 300
"""GitHub lists at most this many files of a comparison: a list this long may be cut."""
KEPT = 100
"""The paths kept and named at most; the count names all."""


def enabled(switches: Switches | None) -> bool:
    """Whether the switch is on in this hub's environment."""
    return switches is not None and switches.enabled(FEATURE)


def misses_old_path(item: Mapping[str, Any]) -> bool:
    """Whether an entry of GitHub's changed files is or may be a rename that does not name its old path: one of the
    status `renamed`, or one without a status."""
    status, old = item.get("status"), item.get("previous_filename")
    may_be_one = status == "renamed" or not (isinstance(status, str) and status)
    return may_be_one and not (isinstance(old, str) and old)


def changed_paths(answer: object) -> frozenset[str] | None:
    """The paths of a comparison's files with the old path of a rename; None for a list GitHub may have cut or one out
    of form, an entry without the old path it has or may have included (`misses_old_path`)."""
    files = answer.get("files") if isinstance(answer, dict) else None
    if not isinstance(files, list) or len(files) >= COMPARE_FILES:
        return None
    found: set[str] = set()
    for item in files:
        if not isinstance(item, dict) or not isinstance(item.get("filename"), str) or misses_old_path(item):
            return None
        found.update(name for name in (item["filename"], item.get("previous_filename")) if isinstance(name, str))
    return frozenset(found)


async def overlap(read: Any, repo: str, head: str, base_ref: str) -> dict[str, Any] | None:
    """The files both sides changed since the merge base of `head` and the base branch, `{"paths": [...], "total": n}`
    (module docstring, "Read"); None when it is unknown."""
    base = quote(base_ref, safe="/")
    try:
        ours = changed_paths(await read.get(f"/repos/{repo}/compare/{base}...{head}"))
        theirs = changed_paths(await read.get(f"/repos/{repo}/compare/{head}...{base}"))
    except GitHubAppError as error:
        if is_holding(error):
            raise
        return None
    if ours is None or theirs is None:
        return None
    both = sorted(ours & theirs)
    return {"paths": both[:KEPT], "total": len(both)}


async def with_overlap(read: Any, repo: str, built: Built) -> Built:
    """The build with the list of its head under `KEY` (module docstring, "Kept")."""
    found = await overlap(read, repo, built.head_sha, built.base_ref)
    return replace(built, facts={**built.facts, KEY: found})


def taken(facts: Mapping[str, Any] | None) -> tuple[tuple[str, ...], int] | None:
    """The kept list of fresh facts as the coordinator names it - the paths and the count of all -, None when the facts
    hold none or one out of form (module docstring, "Taken")."""
    found = facts.get(KEY) if facts is not None else None
    if not isinstance(found, dict):
        return None
    paths, total = found.get("paths"), found.get("total")
    if not isinstance(paths, list) or not all(isinstance(path, str) for path in paths):
        return None
    if type(total) is not int or total < len(paths):
        return None
    return tuple(paths), total
