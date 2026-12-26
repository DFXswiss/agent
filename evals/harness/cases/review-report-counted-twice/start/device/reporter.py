"""Usage reports of a device to the hub; the hub adds them up and bills the sum."""

from __future__ import annotations

from collections.abc import Callable


class NotReached(Exception):
    """No connection: the hub has not seen the report."""


class NoAnswer(Exception):
    """The report was sent, and no answer came in time."""


class Reporter:
    def __init__(self, send: Callable[[dict[str, int]], None]) -> None:
        self.send = send
        self.waiting: list[dict[str, int]] = []

    def report(self, usage: dict[str, int]) -> None:
        self.waiting.append(usage)
        self.flush()

    def flush(self) -> None:
        """Send what waits, oldest first; a report without an answer stays for the next time."""
        while self.waiting:
            try:
                self.send(self.waiting[0])
            except (NotReached, NoAnswer):
                return
            self.waiting.pop(0)
