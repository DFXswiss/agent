"""The request quota: how many requests a key may take within a window."""

from __future__ import annotations

from collections.abc import Callable

WINDOW_S = 3600.0


class Quota:
    """Counts the requests of a sliding window; a request at its very edge no longer counts.

    `reserve` of the limit is kept free for people.
    """

    def __init__(
        self, limit: int, now: Callable[[], float], *, window_s: float = WINDOW_S, reserve: int = 0
    ) -> None:
        if limit < 1:
            raise ValueError("limit is at least 1")
        self.limit, self.now, self.window_s, self.reserve = limit, now, window_s, reserve
        self._taken: dict[str, list[float]] = {}

    def _current(self, key: str) -> list[float]:
        """The requests of the window; older ones are forgotten, so the memory stays bounded."""
        since = self.now() - self.window_s
        self._taken[key] = [at for at in self._taken.get(key, []) if at > since]
        return self._taken[key]

    def take(self, key: str, count: int = 1, *, person: bool = False) -> bool:
        if count < 1:
            raise ValueError("count is at least 1")
        taken = self._current(key)
        limit = self.limit if person else self.limit - self.reserve
        if len(taken) + count > limit:
            return False
        taken.extend([self.now()] * count)
        return True
