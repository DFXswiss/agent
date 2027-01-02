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

The wait is for the hub's answer, never for the rest of the device's outbox: `outcome` has the steps of the start sent
ahead of it at once (`ahead`, `Pusher.start_ahead`, ADR-048), and the first answer to one of the two copies counts.
Both copies and the device state answer on requests of their own, so an old `ok` may come late: the end of the session
counts more than any `ok` (`_Waiting.outcome`). After a `replayed` no `ok` confirms by itself, whether it came before or
after it: only a device state read since then does, or lets the `ok` count, and a read that fails leaves the start
waiting (`_Waiting.doubts`).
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
AHEAD = "starts_ahead"
"""The field of the device state with which a hub says (`true`) that it takes the steps of a start ahead of the outbox;
an older hub refuses such a push, so none is sent to it (`SyncRuntime.take`)."""
ASK_S = 10.0
"""Wait for the answer to the push before the device state is read; the reads after it are about as far apart
(`Confirmations._until_read`)."""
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
    taken: bool = False
    """An answer or the device state said that the hub took the start."""
    ended: str | None = None
    """The state the hub ended the session in (`WITHDRAWN` when it named none)."""
    doubts: int = 0
    """The `replayed` answers since the last device state that was read: the hub may have ended the session before
    them, so `taken` counts for nothing until such a state names the session as alive (`Confirmations._listed`)."""
    looked: float = 0.0
    """When the start began to wait, got an answer to its push or last saw a device state: only a read that began later
    tells it something new (`Confirmations._read`)."""

    @property
    def outcome(self) -> str | None:
        """`CONFIRMED`, or the state the hub ended the session in; None: not known yet. A session the hub ended never
        starts again, so its end counts whatever comes before or after it: a late `ok` is older than the end."""
        return self.ended or (CONFIRMED if self.taken and not self.doubts else None)

    def learn(self, outcome: str) -> None:
        """Keep what an answer or the device state says; the first end stays."""
        if outcome == CONFIRMED:
            self.taken = True
        else:
            self.ended = self.ended or outcome


class Confirmations:
    """The starts of this daemon that wait for the hub (module docstring). In memory: a start does not outlive the
    daemon (`SessionService._interrupted`)."""

    def __init__(
        self,
        state: Callable[[], Awaitable[Mapping[str, object]]],
        *,
        ahead: Callable[[str], Awaitable[None]] | None = None,
        begun: Callable[[str], None] | None = None,
        ask_s: float = ASK_S,
    ) -> None:
        self._state = state
        self._ahead = ahead
        self._begun = begun
        self.ask_s = ask_s
        self._waiting: dict[str, _Waiting] = {}
        self._reading = asyncio.Lock()
        self._last: tuple[float, float, Mapping[str, object] | None] | None = None
        """When the newest read of the device state began and ended, and its answer (None: the hub did not answer)."""

    def begin(self, session_id: str) -> None:
        """A start of this daemon begins: what it reports after its `vm_ready`, and its failure at any step, goes to
        the hub ahead of the outbox as well (`agent_runner.sync.starts`)."""
        if self._begun is not None:
            self._begun(session_id)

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
            waiting.learn(CONFIRMED)
        elif status == "rejected":
            waiting.learn(_outcome(hub_state))
        else:
            waiting.doubts += 1
        waiting.looked = time.monotonic()
        waiting.answered.set()

    async def outcome(self, session_id: str) -> str:
        """Wait for the hub's answer: `CONFIRMED` when it took the start, else the state it ended the session in
        (`WITHDRAWN` when it named none). The steps of the start go ahead of the outbox at once, and again after a wait
        of `ask_s` that brought no answer; one such request is on the way at a time, and it ends with the wait."""
        waiting = self._waiting[session_id]
        sending: asyncio.Future[None] | None = None
        due = True
        wait_s = self.ask_s
        try:
            while waiting.outcome is None:
                if self._ahead is not None and due and not waiting.answered.is_set():
                    if sending is None or sending.done():
                        sending = asyncio.ensure_future(self._ahead(session_id))
                    due = False
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(wait_s):
                        await waiting.answered.wait()
                due = due or not waiting.answered.is_set()
                if waiting.outcome is None:
                    waiting.answered.clear()
                    found = await self._listed(session_id)
                    if found is not None:
                        waiting.learn(found)
                    wait_s = self._until_read()
        finally:
            if sending is not None:
                sending.cancel()
                await asyncio.gather(sending, return_exceptions=True)
        # the request that just ended may have brought a `replayed`: then the start waits for the device state after all
        return waiting.outcome or await self.outcome(session_id)

    async def _listed(self, session_id: str) -> str | None:
        """What the device state says of the session; None while it says nothing yet or the hub does not answer. One
        that names the session settles the `replayed` answers from before the read, never one that came during it."""
        waiting = self._waiting[session_id]
        doubts = waiting.doubts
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
                waiting.doubts -= doubts
                return None if found in BEFORE else _outcome(found)
        return WITHDRAWN

    def _until_read(self) -> float:
        """How long a start that read the device state waits before its next read: until the next full `ask_s` of the
        clock, or the one after it when that is less than half of `ask_s` away. All starts of the daemon read at these
        times, so they share the read."""
        left = self.ask_s - time.monotonic() % self.ask_s
        return left if left >= self.ask_s / 2 else left + self.ask_s

    async def _read(self, since: float) -> Mapping[str, object] | None:
        """A device state read after `since`, None when the hub did not answer; one read at a time. Starts that ask
        while a read is on its way share it, because the state lists every session of the device and is one of the
        hub's most expensive answers: when each start read its own every `ASK_S`, a device with thirty waiting starts
        asked three times a second. A read that ended before the start asked is never taken: the hub may have ended the
        session since, and the start would create its guest from the older state."""
        asked = time.monotonic()
        async with self._reading:
            if self._last is None or self._last[0] <= since or self._last[1] <= asked:
                began = time.monotonic()
                state: Mapping[str, object] | None = None
                with contextlib.suppress(HubRefusal, HubTransportError):
                    state = await self._state()
                self._last = began, time.monotonic(), state
            return self._last[2]
