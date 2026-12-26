"""The device's copy of a shared token: handed out until shortly before it expires."""

from __future__ import annotations

import time
from collections.abc import Callable

MARGIN_S = 60.0
"""A token this close to its end is not handed out any more."""
RETRY_S = 60.0
"""After a failed fetch the next one waits this long."""


class TokenCopy:
    def __init__(self, fetch: Callable[[], tuple[str, float]], clock: Callable[[], float] = time.monotonic) -> None:
        self.fetch = fetch
        """The token and for how many seconds it is valid; raises `ConnectionError`."""
        self.clock = clock
        self.token: str | None = None
        self.ends = 0.0
        self.failed_at: float | None = None

    def get(self) -> str | None:
        """The token, None when there is no valid one now."""
        now = self.clock()
        if self.token is not None and now < self.ends - MARGIN_S:
            return self.token
        self.token = None
        if self.failed_at is not None and now - self.failed_at < RETRY_S:
            return None
        try:
            token, seconds = self.fetch()
        except ConnectionError:
            self.failed_at = now
            return None
        self.token, self.ends, self.failed_at = token, now + seconds, None
        return token
