"""A pull request of result rows alone needs no review (CONTRIBUTING.md, "A merge never waives Review 2 or any fix").

A pull request whose whole change against its base is nothing but result rows of test runs - the list of test runs of
its repository and the files of the folder of entries beside it - gets neither Review 1 nor Review 2: none is ordered,
and no missing review record holds its light checks, its Ready or its merge. What still protects it is the check of
the rows in the CI, which judges every row the pull request brings; every other condition of a merge holds for it as
for any pull request. As soon as it touches anything else, both reviews of its head are owed as before.

- `RULED`: the repositories whose rules say so, each with the list its rule names. A definition of the method, no
  setting: nobody switches it, and a repository without the rule is never exempt.
- `alone`: whether GitHub's list of the changed files of a pull request names such files alone. It fails closed: a list
  that may be cut or did not read, no file at all, an entry without its name and a rename from or to any other path
  are not result rows alone.
- `KEY`: the kept fact of the facts build (`agent_hub.automerge.hubfacts`), written only while it holds, so the facts
  and the facts key of every other head stay as they were.
- `KEPT`: the same fact in a statement that reads the pull request `p` with its kept facts `f`
  (`hub.core_pull_facts`, one row per pull request): only of a build of exactly the head against exactly the base
  that did not fail.

The decisions read it in one place each: the facts of a head (`agent_hub.automerge.conditions.without_review`, which
every assessment of `conditions.Facts` passes), the start of the light checks on kept facts of any age
(`agent_hub.prflow.start.kept`, which reads `KEY` itself and builds its assessment without `conditions.Facts`, only of
a build of exactly the head that did not fail), the light checks the platform runs (`agent_hub.cicontrol.store.PULLS`),
a member's start of them (`agent_hub.cistart.store.PULL`) and the obligation after a merge
(`agent_hub.tasks.obligations.ROWS_ONLY`). A review that was recorded for such a head all the same and names a defect
still holds it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Any

from agent_hub import repo_names
from agent_hub.pulls import lists

RULED: Mapping[str, str] = MappingProxyType({"dfxswiss/agent": "docs/platform/test-results.csv"})
"""The list of test runs of each repository whose rules exempt its result rows, by the repository's lower-case name
(under every name it has or had, `agent_hub.repo_names`); the folder of its entries is the same path without `.csv`
(`agent_hub.pulls.lists`, `agent_hub.automerge.ignores`)."""
KEY = "rows_only"
"""The kept fact: exactly `True` for a head whose whole change is result rows (`alone`), absent otherwise."""
KEPT = (
    "coalesce(f.head_sha = p.head_sha AND f.base_ref = p.base AND f.failure IS NULL"
    f" AND f.facts -> '{KEY}' = 'true'::jsonb, false)"
)
"""Whether the kept facts `f` of the pull request `p` say so for exactly its head against exactly its base (module
docstring): the same head against another base is another change, which may hold any file."""


def _is_row(path: str, name: object) -> bool:
    """`name` is the list at `path` or a file of the folder of its entries, letter by letter as git names files."""
    folder = path.removesuffix(".csv") + "/"
    return isinstance(name, str) and (name == path or (name.startswith(folder) and len(name) > len(folder)))


def alone(files: Sequence[Mapping[str, Any]] | None, repo: str) -> bool:
    """Whether `files`, GitHub's entries of the changed files of a pull request of `repo` (None for a list that may be
    cut or did not read), are result rows alone (module docstring); the old path of a rename counts as a file."""
    path = repo_names.entry(RULED, repo)
    if path is None or path != (repo_names.entry(lists.PATHS, repo) or lists.DEFAULT)[lists.TESTS] or not files:
        return False
    for item in files:
        renamed = item.get("status") == "renamed" or "previous_filename" in item
        named = [item.get("filename"), *([item.get("previous_filename")] if renamed else [])]
        if not all(_is_row(path, name) for name in named):
            return False
    return True
