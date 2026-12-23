"""A double of `resource.getrlimit`/`setrlimit` for the tests of `agent_runner.rlimits` and its callers: a test process
never lowers its own limits."""

from __future__ import annotations

import resource

import pytest


class Limits:
    """`resource.getrlimit`/`setrlimit` per resource; `refuse` lists the (resource, value) pairs the system refuses."""

    def __init__(self, limits: dict[int, tuple[int, int]], refuse: frozenset[tuple[int, int]] = frozenset()) -> None:
        self.limits = dict(limits)
        self.refuse = refuse
        self.calls: list[tuple[int, tuple[int, int]]] = []

    def get(self, which: int) -> tuple[int, int]:
        return self.limits[which]

    def set(self, which: int, value: tuple[int, int]) -> None:
        self.calls.append((which, value))
        if (which, value[0]) in self.refuse:
            raise ValueError("not allowed")
        self.limits[which] = value

    def install(self, monkeypatch: pytest.MonkeyPatch) -> Limits:
        """Put this double in place of `resource.getrlimit` and `resource.setrlimit`."""
        monkeypatch.setattr(resource, "getrlimit", self.get)
        monkeypatch.setattr(resource, "setrlimit", self.set)
        return self


def launchd_start() -> dict[int, tuple[int, int]]:
    """A macOS daemon's start: launchd's soft limits below the hard ones."""
    infinity = resource.RLIM_INFINITY
    return {
        resource.RLIMIT_NPROC: (2666, 4000),
        resource.RLIMIT_NOFILE: (256, infinity),
        resource.RLIMIT_CORE: (0, infinity),
    }
