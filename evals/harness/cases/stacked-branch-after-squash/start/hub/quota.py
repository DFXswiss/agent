"""The request quota: how many requests a key may take within a window."""

from __future__ import annotations

from collections.abc import Callable

<<<<<<< pull request (#42)
WINDOW_S = 3600

||||||| common ancestor
=======
WINDOW_S = 3600.0

>>>>>>> base (develop)

class Quota:
<<<<<<< pull request (#42)
    """Counts the requests of the last hour; `reserve` of the limit is kept free for people."""

    def __init__(self, limit: int, now: Callable[[], float], reserve: int = 0) -> None:
        self.limit, self.now, self.reserve = limit, now, reserve
        self._taken: dict[str, list[float]] = {}
||||||| common ancestor
    def __init__(self, limit: int, now: Callable[[], float]) -> None:
        self.limit, self.now = limit, now
        self._taken: dict[str, int] = {}
=======
    """Counts the requests of a sliding window; a request at its very edge no longer counts."""

    def __init__(self, limit: int, now: Callable[[], float], *, window_s: float = WINDOW_S) -> None:
        if limit < 1:
            raise ValueError("limit is at least 1")
        self.limit, self.now, self.window_s = limit, now, window_s
        self._taken: dict[str, list[float]] = {}

    def _current(self, key: str) -> list[float]:
        """The requests of the window; older ones are forgotten, so the memory stays bounded."""
        since = self.now() - self.window_s
        self._taken[key] = [at for at in self._taken.get(key, []) if at > since]
        return self._taken[key]
>>>>>>> base (develop)

<<<<<<< pull request (#42)
    def take(self, key: str, count: int = 1, *, person: bool = False) -> bool:
        taken = [at for at in self._taken.get(key, []) if at >= self.now() - WINDOW_S]
        limit = self.limit if person else self.limit - self.reserve
        if len(taken) + count > limit:
||||||| common ancestor
    def take(self, key: str) -> bool:
        if self._taken.get(key, 0) >= self.limit:
=======
    def take(self, key: str, count: int = 1) -> bool:
        if count < 1:
            raise ValueError("count is at least 1")
        taken = self._current(key)
        if len(taken) + count > self.limit:
>>>>>>> base (develop)
            return False
<<<<<<< pull request (#42)
        self._taken[key] = taken + [self.now()] * count
||||||| common ancestor
        self._taken[key] = self._taken.get(key, 0) + 1
=======
        taken.extend([self.now()] * count)
>>>>>>> base (develop)
        return True
