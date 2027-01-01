"""The names of a repository that GitHub renamed, for the sealed links of its pull requests (`GET /v1/me`,
`orgs[].former_repos`; contracts/changes/RENAMED-REPOS.md).

The tag of a pull request is computed from the name of its repository, so a link made before a rename is found under the
former name alone. `spans` gives every name to look under with the time it holds for: a former name that another
repository took later names the renamed one until then, and the other one from then on, so the two are never mixed. An
older hub sends no former names: then a repository has the given name alone.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Former:
    """One entry of `former_repos`: the names in lower case, the times as the hub writes them."""

    repo: str
    present: str
    taken_at: str | None


@dataclass(frozen=True)
class Span:
    """A name to look under, and the time a row under it must be of (None: no bound)."""

    repo: str
    since: str | None = None
    until: str | None = None
    present: str | None = None
    """The name the repository has now where `repo` is a former one."""

    def shown(self, named: str) -> str:
        """The name a link found under this one is shown with: as its body spells it (`named`), the present one in place
        of the former one."""
        return self.present if self.present is not None and named.lower() == self.repo.lower() else named

    def holds(self, at: object) -> bool:
        """Whether a row of the time `at` is of the repository. The hub writes every time in one form, so the texts
        compare as the times do."""
        time = str(at)
        return (self.since is None or time >= self.since) and (self.until is None or time < self.until)


def parsed(listed: object) -> tuple[Former, ...]:
    """The entries of the hub's answer; one of another form names nothing."""
    found: list[Former] = []
    for item in listed if isinstance(listed, list) else []:
        row: dict[str, Any] = item if isinstance(item, dict) else {}
        repo, present, taken = row.get("repo"), row.get("present"), row.get("taken_at")
        if isinstance(repo, str) and isinstance(present, str) and (taken is None or isinstance(taken, str)):
            found.append(Former(repo.lower(), present.lower(), taken))
    return tuple(found)


def present(former: Sequence[Former], repo: str) -> str:
    """The name the repository `repo` has now; `repo` as it is given where that is its name."""
    lower = repo.lower()
    return next((row.present for row in former if row.repo == lower and row.taken_at is None), repo)


def spans(former: Sequence[Former], repo: str) -> tuple[Span, ...]:
    """The names to look under for the repository `repo`, its present one first."""
    name = present(former, repo)
    lower = name.lower()
    since = max((row.taken_at for row in former if row.repo == lower and row.taken_at is not None), default=None)
    return Span(name, since), *(Span(row.repo, None, row.taken_at, name) for row in former if row.present == lower)
