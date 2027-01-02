"""The screens of this device that wait for their owner (ADR-106 section 2).

A process that needs a human offers the screen of its sandbox while it waits: the check for humans of a login
(`agent_runner.login.requests.HumanCheck`) offers the login VM's screen under `("login", <request ID>)` from the
moment the check shows until it is gone or the login ends. `vnc.open` finds an offer only for its owner; `ended` is set
when the offer is withdrawn (the process went on or ended), which closes an open connection, and `viewers` counts the
connections open now (a check for humans waits for the owner as long as one is open). `hold` lasts from the offer to the
person until the connection ended: a session's browser stays open and its session does not act in it meanwhile
(`agent_runner.workvm.browser.Browsers.person`).
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from agent_runner.vnc.screen import Screen

ATTRIBUTE = "vnc_screens"


@dataclass(eq=False)
class Offer:
    kind: str
    target: str
    owner: str
    screen: Screen
    ended: asyncio.Event = field(default_factory=asyncio.Event)
    viewers: int = 0
    hold: Callable[[], contextlib.AbstractAsyncContextManager[None]] = contextlib.nullcontext


class Screens:
    """`start` and `stop` carry out the VNC server's commands of one screen one after the other, and the clean-up of a
    connection ends only its own server: a newer request for the same screen replaces a running one at once
    (`requests.service`), so the former one's `stop` may come while the new server starts or after it did."""

    def __init__(self) -> None:
        self.offers: dict[tuple[str, str], Offer] = {}
        self.turns: dict[tuple[str, str], asyncio.Lock] = {}
        self.newest: dict[tuple[str, str], object] = {}
        """Per screen the start whose server runs (`start`), until that server was stopped."""

    async def start(self, offer: Offer, password: str, mine: object) -> None:
        """Start the server of `offer` for `password` (`ScreenError` when it does not start). `mine` is the caller's own
        and stands for this start in `stop`: several connections may share one offer."""
        key = (offer.kind, offer.target)
        async with self.turns.setdefault(key, asyncio.Lock()):
            self.newest[key] = mine
            await offer.screen.start(password)

    async def stop(self, offer: Offer, mine: object) -> None:
        """Stop the server the caller started as `mine`, unless a newer start of the same screen replaced it."""
        key = (offer.kind, offer.target)
        turn = self.turns.setdefault(key, asyncio.Lock())
        async with turn:
            if self.newest.get(key) is mine:
                del self.newest[key]
                with contextlib.suppress(Exception):
                    await offer.screen.stop()
        if not turn.locked() and not getattr(turn, "_waiters", None) and key not in self.newest:
            self.turns.pop(key, None)

    def offer(self, kind: str, target: str, owner: str, screen: Screen) -> Offer:
        """Offer `screen` of `owner` under `(kind, target)`; a former offer of the same target ends."""
        former = self.offers.get((kind, target))
        if former is not None:
            self.withdraw(former)
        made = Offer(kind, target, owner, screen)
        self.offers[(kind, target)] = made
        return made

    def withdraw(self, offer: Offer) -> None:
        offer.ended.set()
        if self.offers.get((offer.kind, offer.target)) is offer:
            del self.offers[(offer.kind, offer.target)]

    def find(self, kind: str, target: str, owner: str) -> Offer | None:
        """The offer of `(kind, target)` when `owner` owns it."""
        found = self.offers.get((kind, target))
        return found if found is not None and found.owner == owner else None


def screens_for(context: Any) -> Screens:
    """The screens of this daemon (built on first use)."""
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Screens):
        return found
    made = Screens()
    setattr(context, ATTRIBUTE, made)
    return made
