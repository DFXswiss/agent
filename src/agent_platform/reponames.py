"""The names of a repository that GitHub renamed, for the sealed links of its pull requests (`GET /v1/me`,
`orgs[].former_repos`; contracts/changes/RENAMED-REPOS.md).

The tag of a pull request is computed from the name of its repository, so a link made before a rename is found under the
former name alone. `spans` gives every name to look under with the time it holds for: a former name names the renamed
repository from when the one before it no longer had it until another one took it, so the repositories that had one name
after each other are never mixed. An older hub sends no former names: then a repository has the given name alone.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

Period = tuple[str | None, str | None]
"""From the first time on and before the second one (None: no bound)."""


@dataclass(frozen=True)
class Former:
    """One entry of `former_repos`: the names in lower case, the times as the hub writes them."""

    repo: str
    present: str
    held_from: str | None
    taken_at: str | None


@dataclass(frozen=True)
class Span:
    """A name to look under, and the times a row under it must be of one of."""

    repo: str
    periods: tuple[Period, ...] = ((None, None),)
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
        return any(
            (since is None or time >= since) and (until is None or time < until) for since, until in self.periods
        )


def parsed(listed: object) -> tuple[Former, ...]:
    """The entries of the hub's answer; one of another form names nothing."""
    found: list[Former] = []
    for item in listed if isinstance(listed, list) else []:
        row: dict[str, Any] = item if isinstance(item, dict) else {}
        repo, present, since, taken = (row.get(key) for key in ("repo", "present", "held_from", "taken_at"))
        if not isinstance(repo, str) or not isinstance(present, str):
            continue
        if (since is None or isinstance(since, str)) and (taken is None or isinstance(taken, str)):
            found.append(Former(repo.lower(), present.lower(), since, taken))
    return tuple(found)


def present(former: Sequence[Former], repo: str) -> str:
    """The name the repository `repo` has now; `repo` as it is given where that is its name."""
    lower = repo.lower()
    return next((row.present for row in former if row.repo == lower and row.taken_at is None), repo)


def spans(former: Sequence[Former], repo: str) -> tuple[Span, ...]:
    """The names to look under for the repository `repo`, its present one first, each once with every time it had it."""
    name = present(former, repo)
    lower = name.lower()
    since = max((row.taken_at for row in former if row.repo == lower and row.taken_at is not None), default=None)
    periods: dict[str, list[Period]] = {lower: [(since, None)]}
    for row in former:
        if row.present == lower:
            periods.setdefault(row.repo, []).append((row.held_from, row.taken_at))
    return tuple(
        Span(name, tuple(times)) if had == lower else Span(had, tuple(times), name) for had, times in periods.items()
    )
