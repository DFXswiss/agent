"""Log lines of a condition that repeats (2026-12-11): once per change, not once per poll.

On 2026-12-11 a device wrote `runner.inbox key_waiting scope=<id> seq=1 epoch=1` several times a second (2521 lines in
13 minutes) and `runner.telegram status_refused owner=<id> code=device_not_assigned` every few seconds, for the same
unchanged condition; the daemon log grew to 182 MB. `Repeats` writes such a line when its condition begins or changes
(another text for the same key), then counts the repeats silently and writes the line once more every `REMIND_S` with
`repeated=<n>` (the repeats since the last line), so a condition that lasts stays visible without filling the disk.
`end(key, text)` writes `text` with the repeats since the last line when the condition of the key ends, and nothing
when it was never logged. The memory is bounded (`MAX_KEYS`; the oldest condition is forgotten first).
"""

from __future__ import annotations

from collections.abc import Callable, Hashable
from dataclasses import dataclass

REMIND_S = 600.0
"""A condition that lasts is logged again after this long, with its count."""
MAX_KEYS = 1000


@dataclass
class _Open:
    text: str
    said: float
    repeats: int = 0


class Repeats:
    """The module docstring; `write` takes one complete line without its newline."""

    def __init__(self, write: Callable[[str], None], clock: Callable[[], float], *, remind_s: float = REMIND_S) -> None:
        self.write = write
        self.clock = clock
        self.remind_s = remind_s
        self.open: dict[Hashable, _Open] = {}

    def say(self, key: Hashable, text: str) -> None:
        """The condition `key` holds with `text` now: written when it is new or changed, else counted."""
        now = self.clock()
        found = self.open.get(key)
        if found is None or found.text != text:
            self.open.pop(key, None)
            if len(self.open) >= MAX_KEYS:
                self.open.pop(next(iter(self.open)))
            self.open[key] = _Open(text, now)
            self.write(text)
            return
        found.repeats += 1
        if now - found.said >= self.remind_s:
            self.write(f"{text} repeated={found.repeats}")
            found.said, found.repeats = now, 0

    def end(self, key: Hashable, text: str) -> None:
        """The condition `key` ended: `text` with the repeats since the last line, only when it was logged."""
        found = self.open.pop(key, None)
        if found is not None:
            self.write(f"{text} repeated={found.repeats}")
