"""The steps of a start after its `vm_ready` go to the hub ahead of the outbox (ADR-048, a start passes the backlog).

`agent_runner.sync.confirm` has `vm_assigning` and `vm_ready` sent ahead, because the start waits for their answer. The
steps after them - `sandbox_ready`, `agent_starting` and `prompt_delivering`, or the `failed` that ends the start -
stood in the outbox behind every older item: the hub read a session whose agent had started as `vm_ready` for as long as
the outbox ran behind, and the parent of a child whose start had failed waited as long. The first turn goes with the
outbox, like its end. What goes ahead `outbox.passing` alone decides, from the order of the waiting items.

`Starts` follows the sessions this daemon starts (`follow`) until their first turn began or their start ended. It is
woken by every commit (`notify`, with the push loop), reads the states of the followed sessions in one statement and has
the steps of each that moved on sent (`Pusher.steps_ahead`), one request per session at a time. The steps keep their
numbers and stay in the outbox; what the hub answers decides nothing here, since the copy in the outbox is answered as
well. Without an answer the steps go again after `AGAIN_S`, until the hub has them one way or the other; they are read
anew for that, so nothing of a later turn takes their place.

A daemon that starts takes up the starts whose steps an earlier one left in the outbox (`outbox.begun`), once the hub
says that it takes them (`AHEAD`). When the hub has every step but the failure, the outbox does not tell the failure of
a start from that of a session that worked; the hub does: it still names such a session in a state of its start
(`unfinished`).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Collection, Mapping

import psycopg

from agent_runner.crypto.errors import CryptoError

AHEAD = "start_steps_ahead"
"""The field of the device state with which a hub says (`true`) that it takes these steps (`SyncRuntime.take`)."""
AGAIN_S = 10.0
"""Wait after a request without a usable answer, as `confirm.ASK_S`."""
CONFIRMING = frozenset({"requested", "vm_assigning", "vm_ready"})
"""States whose steps `agent_runner.sync.confirm` sends."""
STARTING = frozenset({"sandbox_ready", "agent_starting", "prompt_delivering"})
"""States after them in which the start goes on; any other state ends the following."""


def unfinished(desired: Mapping[str, object]) -> list[str]:
    """The sessions a device state names in a state of their start: the hub has neither their first turn nor an end."""
    sessions = desired.get("sessions")
    return [
        str(item.get("session_id"))
        for item in (sessions if isinstance(sessions, list) else ())
        if isinstance(item, Mapping) and item.get("state") in CONFIRMING | STARTING
    ]


class Starts:
    def __init__(
        self,
        *,
        states: Callable[[Collection[str]], Awaitable[Mapping[str, str]]],
        begun: Callable[[], Awaitable[Collection[str] | None]],
        send: Callable[[str], Awaitable[bool]],
        line: Callable[[str], None],
        again_s: float = AGAIN_S,
    ) -> None:
        """`states`: the local states of sessions; `begun`: the sessions whose steps an earlier daemon left, None while
        that cannot be said; `send`: has the steps of a session sent, False when they have to go again."""
        self._states = states
        self._begun = begun
        self._send = send
        self._line = line
        self.again_s = again_s
        self.enabled = False
        self._taken_up = False
        self._unfinished: Collection[str] = ()
        self._told: dict[str, str] = {}
        """session -> the newest state whose steps were sent, `requested` before the first."""
        self._joined: set[str] = set()
        """The sessions `follow` named since the newest read of the states began, which may not know them yet."""
        self._sending: dict[str, asyncio.Future[None]] = {}
        self._wake = asyncio.Event()

    def take(self, enabled: bool, unfinished: Collection[str] = ()) -> None:
        """What the newest device state says: whether the hub takes the steps (`AHEAD`), and the starts it has no end of
        (`unfinished`), which count until the starts of an earlier daemon are taken up."""
        self.enabled = enabled
        self._unfinished = unfinished
        self._wake.set()

    def follow(self, session_id: str) -> None:
        self._told.setdefault(session_id, "requested")
        self._joined.add(session_id)

    def notify(self) -> None:
        if self._told:
            self._wake.set()

    async def run(self) -> None:
        """Until cancelled; the requests on their way end with it."""
        try:
            while True:
                await self._wake.wait()
                self._wake.clear()
                try:
                    await self._look()
                except (psycopg.Error, CryptoError) as error:
                    self._line(f"starts_unread error={type(error).__name__}")
                    await asyncio.sleep(self.again_s)
                    self._wake.set()
        finally:
            sending = list(self._sending.values())
            for request in sending:
                request.cancel()
            await asyncio.gather(*sending, return_exceptions=True)

    async def _look(self) -> None:
        if self.enabled and not self._taken_up:
            begun = await self._begun()
            if begun is not None:
                self._taken_up = True
                for session_id in (*begun, *self._unfinished):
                    self.follow(session_id)
        if not self._told:
            return
        asked = list(self._told)
        self._joined.clear()
        states = await self._states(asked)
        for session_id in asked:  # never one that `follow` added during the read: its state was not asked for
            state = states.get(session_id)
            if session_id not in self._told or session_id in self._sending:
                continue
            if state is None and session_id in self._joined:
                continue  # the hub named it first, and its start was written during the read
            if state in CONFIRMING or state == self._told[session_id]:
                continue
            if state is None or (not self.enabled and state not in STARTING):
                del self._told[session_id]  # no session of this store, or its steps went with the outbox alone
            elif self.enabled:
                self._sending[session_id] = asyncio.ensure_future(self._one(session_id, state))

    async def _one(self, session_id: str, state: str) -> None:
        """Send the steps up to `state`; the session may move on meanwhile, so the loop looks again afterwards."""
        try:
            if not await self._send(session_id):
                await asyncio.sleep(self.again_s)
            elif state in STARTING:
                self._told[session_id] = state
            else:
                self._told.pop(session_id, None)
        finally:
            self._sending.pop(session_id, None)
            self._wake.set()
