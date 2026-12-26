"""Messages of a chat on their way to the session that reads them."""

from __future__ import annotations

from collections.abc import Callable


class Queue:
    def __init__(self, deliver: Callable[[str], bool]) -> None:
        self.deliver = deliver

    def message(self, text: str) -> bool:
        """Hand the message to the session; without a session that takes it, it is gone."""
        return self.deliver(text)
