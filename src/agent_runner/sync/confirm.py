"""The hub's confirmation of a start before the session exists in its VM (ADR-2928).

The hub places a session that got no VM in a short time on another device (`agent_hub.failover.watchdog`) and ends the
former one. The device that held it may still be making its VM ready, or may have lost the hub meanwhile, so it learns
of the end late. Nothing may run twice: a start therefore creates the guest session only after the hub took its
`vm_ready` (`agent_runner.sessions.start`). The hub decides under the lock of the session's row: it either takes the
transition - from then on the session has its VM and is no longer placed again for the want of one - or it had ended
the session, refuses the transition and names its state. The device decides nothing (E-76); it waits for the answer.
A start taken up again after a restart of the daemon asks too, before it goes to another VM (`ask`).

`Pusher` reports the answer to every `vm_ready` it sent (`answered`), which names the outcome whatever number the item
had in the outbox. Two answers do not say it: a `replayed` one (the first answer was lost, and the hub does not repeat
a refusal), and none at all (a stopped push). Then, and every `ASK_S` while an answer is missing, `outcome` reads the
device state (`GET /v1/device/state`): a session it does not list, or lists as ending, was withdrawn; one listed
at `vm_ready` or later is confirmed. While the hub cannot be reached the start waits: nothing of the session runs yet,
so nothing is lost, and only the hub knows whether another device took it.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field

from agent_runner.sync.codes import SESSION_STATES
from agent_runner.sync.http import HubRefusal, HubTransportError

CONFIRMED_BY = "vm_ready"
"""The transition whose acceptance confirms the start."""
ASK_S = 10.0
"""Longest wait for the answer to the push before the device state is read, and between two reads."""
BEFORE = frozenset({"requested", "vm_assigning"})
"""States the hub still names while it did not take `CONFIRMED_BY`: no answer yet."""
ENDING = frozenset({"stopping", "stopped", "failed"})
CONFIRMED = "confirmed"
WITHDRAWN = "withdrawn"


def _outcome(state: object) -> str:
    """The outcome for a session the hub names in `state`: a live state confirms the start."""
    if not isinstance(state, str) or state not in SESSION_STATES:
        return WITHDRAWN
    return state if state in ENDING else CONFIRMED


@dataclass
class _Waiting:
    answered: asyncio.Event = field(default_factory=asyncio.Event)
    outcome: str | None = None
    """`CONFIRMED`, or the state the hub ended the session in (`WITHDRAWN` when it named none); None: no answer."""
    looked: float = 0.0
    """When the start began to wait, got an answer to its push or last saw a device state: only a read that began later
    tells it something new (`Confirmations._read`)."""


class Confirmations:
    """The starts of this daemon that wait for the hub (module docstring). In memory: a start does not outlive the
    daemon (`SessionService._interrupted`)."""

    def __init__(self, state: Callable[[], Awaitable[Mapping[str, object]]], *, ask_s: float = ASK_S) -> None:
        self._state = state
        self.ask_s = ask_s
        self._waiting: dict[str, _Waiting] = {}
        self._reading = asyncio.Lock()
        self._last: tuple[float, Mapping[str, object] | None] | None = None
        """When the newest read of the device state began, and its answer (None: the hub did not answer)."""

    def expect(self, session_id: str) -> None:
        """Before the transition is written: its answer may come before `outcome` is called."""
        self._waiting.setdefault(session_id, _Waiting(looked=time.monotonic()))

    def ask(self, session_id: str) -> None:
        """For a start a restart of the daemon cut off after its `vm_ready` was written (`Starter.take_up`): the hub may
        have answered the daemon before, so `outcome` reads the device state at once."""
        self.expect(session_id)
        self._waiting[session_id].looked = time.monotonic()
        self._waiting[session_id].answered.set()

    def drop(self, session_id: str) -> None:
        self._waiting.pop(session_id, None)

    def answered(self, session_id: str, status: str, hub_state: object = None) -> None:
        """The hub's answer to the session's `vm_ready`: `ok`, `replayed`, or `rejected` with the hub's state. A
        refusal that names no live state (an unknown session, or one of another device) withdraws the start too."""
        waiting = self._waiting.get(session_id)
        if waiting is None:
            return
        if status == "ok":
            waiting.outcome = CONFIRMED
        elif status == "rejected":
            waiting.outcome = _outcome(hub_state)
        waiting.looked = time.monotonic()
        waiting.answered.set()

    async def outcome(self, session_id: str) -> str:
        """Wait for the hub's answer: `CONFIRMED` when it took the start, else the state it ended the session in
        (`WITHDRAWN` when it named none)."""
        waiting = self._waiting[session_id]
        while waiting.outcome is None:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(self.ask_s):
                    await waiting.answered.wait()
            if waiting.outcome is None:
                waiting.answered.clear()
                listed = await self._listed(session_id)
                waiting.outcome = waiting.outcome or listed
        return waiting.outcome

    async def _listed(self, session_id: str) -> str | None:
        """What the device state says of the session; None while it says nothing yet or the hub does not answer."""
        waiting = self._waiting[session_id]
        state = await self._read(waiting.looked)
        waiting.looked = time.monotonic()
        if state is None:
            return None
        sessions = state.get("sessions")
        if state.get("state") != "active" or not isinstance(sessions, list):
            return None
        for item in sessions:
            if isinstance(item, Mapping) and item.get("session_id") == session_id:
                found = item.get("state")
                return None if found in BEFORE else _outcome(found)
        return WITHDRAWN

    async def _read(self, since: float) -> Mapping[str, object] | None:
        """A device state read after `since`, None when the hub did not answer: the newest read when it began after it,
        else a new one, one at a time. The starts share the reads, because the state lists every session of the device
        and is one of the hub's most expensive answers: when each start read its own every `ASK_S`, a device with
        thirty waiting starts asked three times a second."""
        async with self._reading:
            if self._last is None or self._last[0] <= since:
                began = time.monotonic()
                try:
                    self._last = began, await self._state()
                except (HubRefusal, HubTransportError):
                    self._last = began, None
            return self._last[1]
