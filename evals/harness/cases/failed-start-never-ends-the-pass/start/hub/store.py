"""The starts the hub keeps, in memory: the shape of the database reads `hub.starts` goes by."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Start:
    key: str
    org: str
    repo: str
    position: int
    """Its place in the order of the recording; no two starts share one."""


class Store:
    def __init__(self, starts: Sequence[Start], workflows: Mapping[str, tuple[str, ...]]) -> None:
        self.starts = sorted(starts, key=lambda start: start.position)
        self.trusted = dict(workflows)
        self.runs: dict[str, str] = {}
        """The record of each claimed start: `claimed`, then its result. A start with a record is never read again."""

    def pending(self, after: int | None, limit: int) -> list[Start]:
        """The next starts without a record after a position, the oldest first; None reads from the oldest."""
        rows = [s for s in self.starts if s.key not in self.runs and (after is None or s.position > after)]
        return rows[:limit]

    def workflows(self, repo: str) -> tuple[str, ...]:
        """The trusted workflows of a repository; an error when they cannot be read."""
        return self.trusted[repo]

    def claim(self, key: str) -> bool:
        if key in self.runs:
            return False
        self.runs[key] = "claimed"
        return True

    def finish(self, key: str, result: str) -> None:
        self.runs[key] = result
