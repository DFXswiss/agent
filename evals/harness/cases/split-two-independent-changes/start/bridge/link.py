"""Which session a chat is linked to."""

from __future__ import annotations


class Links:
    def __init__(self) -> None:
        self.session: dict[str, str] = {}

    def link(self, chat: str, session: str) -> None:
        self.session[chat] = session

    def replaced(self, old: str, new: str) -> None:
        """The platform put `new` in the place of the session `old`; the links are not touched yet."""
