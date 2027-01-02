"""The places of the automatic sign-ins of a device (05-runner.md section 11.3).

An automatic sign-in runs its program and a browser of its own, with a bound of memory for each (`login.container`).
Any number may be asked for at once. How many run, and in which order the others follow, the hub decides
(`POST /v1/device/sign-in-places`, `agent_hub.requests.places`, rule E-76); nothing here counts, ranks or prefers.

`place` holds a place while its block runs. The device reports every sign-in it holds and its free memory
(`login.memory`): at once when one comes or ends, and every `PERIOD_S` while there are any, since free memory announces
itself by no event. The answer names those that may run. A sign-in waits until the hub admits it, and the hub keeps
its time from running out meanwhile: each answer names the new expiry of its request, which `SignIn.extend` takes.

A list longer than one report takes goes in several, one round after the order of the hub's queue (`SignIn.since`). The
hub names where the next one begins, and says `again` when an earlier one has to be decided anew: the next round then
begins at once.

One bound is the device's own: with too little memory left (`login.memory.low`) it starts no sign-in, whatever it was
told. It reports that to the hub at once (`refused`), and the sign-in waits for its place again.

There is no number of places to fall back to. While the hub cannot be reached the sign-ins wait, and a request still
ends with the last expiry the hub named. An answer that refuses the report ends the waiting ones with
`upstream_error`, so an older hub without the route fails them visibly.

A sign-in a person confirms in a browser of their own needs no place, and an automatic one that falls back to the
person gives its place back first. The log names a sign-in that waits once: `waits_for_a_place place=<n>`.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from agent_runner.login import memory
from agent_runner.login.relay import LoginFailed
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.sync.runtime import runtime

TARGET = "/v1/device/sign-in-places"
REQUEST, RENEWAL = "request", "renewal"
PERIOD_S = 15.0
RETRY_S = 2.0
"""The pause after a report that did not get through."""
SERVER_ERROR = 500
"""From this status on, and for `rate_limited`, a refusal says nothing about the report: it is sent again."""
MOST = 5000
"""The sign-ins one report names (`contracts/api/device-sign-in-places.request.json`); a longer list takes several."""
ATTRIBUTE = "sign_in_places"
UNKNOWN = "~"
"""Before the hub named a time: behind every time."""
MEMORY_LOW = "memory_low"


def _unchanged(_expires_at: str) -> None:
    return None


@dataclass(eq=False)
class SignIn:
    """One automatic sign-in of the device."""

    id: str
    kind: str
    log: Callable[[str], None]
    extend: Callable[[str], None] = _unchanged
    """Takes the time at which the request expires now."""
    decided: asyncio.Event = field(default_factory=asyncio.Event)
    admitted: bool = False
    waited: bool = False
    since: str = UNKNOWN
    """Since when it stands in the hub's queue."""
    refused: str | None = None
    """Why the device did not start it although the hub had admitted it, until a report told the hub."""

    @property
    def key(self) -> tuple[bool, str, str]:
        """Where it stands in the list of the device (the contract): only how a long list is cut into reports."""
        return self.kind != REQUEST, self.since, self.id

    def named(self) -> dict[str, Any]:
        """How a report names it."""
        found: dict[str, Any] = {"id": self.id, "kind": self.kind, "running": self.admitted}
        return found if self.refused is None else {**found, "refused": self.refused}

    def answered(self, answer: dict[str, Any]) -> None:
        """What the hub says of this sign-in."""
        self.since = answer.get("since") or self.since
        if self.decided.is_set():
            return
        expires_at = answer.get("expires_at")
        if isinstance(expires_at, str):
            self.extend(expires_at)
        if answer.get("admitted") is True:
            self.admitted = True
            self.decided.set()
        elif not self.waited:
            self.waited = True
            self.log(f"waits_for_a_place place={answer.get('place')}")


def _key(sign_in: SignIn) -> tuple[bool, str, str]:
    return sign_in.key


class Places:
    """The sign-ins of one daemon and the task that reports them."""

    def __init__(self, context: Any) -> None:
        self.context = context
        self.held: dict[str, SignIn] = {}
        self.changed = asyncio.Event()
        self.task: asyncio.Task[None] | None = None

    def add(self, sign_in: SignIn) -> None:
        self.held[sign_in.id] = sign_in
        self.tell()

    def refuse(self, sign_in: SignIn) -> None:
        """The device has too little memory left for an admitted sign-in: the hub hears it and decides anew."""
        sign_in.log(f"place_refused reason={MEMORY_LOW}")
        sign_in.admitted, sign_in.refused = False, MEMORY_LOW
        sign_in.decided.clear()
        self.tell()

    def tell(self) -> None:
        """Report at once."""
        self.changed.set()
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self.run(), name="sign-in-places")

    def remove(self, sign_in: SignIn) -> None:
        if self.held.get(sign_in.id) is sign_in:
            del self.held[sign_in.id]
            self.changed.set()

    def waiting(self) -> list[SignIn]:
        return [item for item in self.held.values() if not item.decided.is_set()]

    def body(self, named: Sequence[SignIn], after: Any = None, *, more: bool = False) -> dict[str, Any]:
        """The report of the sign-ins `named`, which follow `after` in the list."""
        body: dict[str, Any] = {
            "memory_available_mib": memory.available_mib(),
            "sign_ins": [item.named() for item in named],
        }
        if more or after is not None:
            running = sum(1 for item in self.held.values() if item.admitted)
            body |= {"after": after, "more": more, "running": running}
        return body

    async def report(self) -> float:
        """Report the whole list; the seconds until the next time. After a report that did not get through the pause
        passes here, so a sign-in that comes or ends meanwhile sends no report before the hub wants one."""
        sync = runtime(self.context)
        if sync is None:
            raise LoginFailed("upstream_error")
        listed, after = sorted(self.held.values(), key=_key), None
        try:
            for start in range(0, max(len(listed), 1), MOST):
                named = [item for item in listed[start : start + MOST] if self.held.get(item.id) is item]
                body = self.body(named, after, more=start + MOST < len(listed))
                answer = await sync.client.request("POST", TARGET, body)
                self.answered(named, answer)
                if answer.get("again") is True:
                    return 0.0
                after = answer.get("after")
        except HubTransportError:
            await asyncio.sleep(RETRY_S)
            return 0.0
        except HubRefusal as refusal:
            if refusal.code != "rate_limited" and refusal.status < SERVER_ERROR:
                raise
            await asyncio.sleep(float(refusal.retry_after or RETRY_S))
            return 0.0
        return PERIOD_S

    def answered(self, named: Sequence[SignIn], answer: dict[str, Any]) -> None:
        for sign_in in named:
            sign_in.refused = None  # the hub knows it now
        for item in answer["places"]:
            found = self.held.get(item["id"])
            if found is not None:
                found.answered(item)

    async def run(self) -> None:
        """Report until no sign-in is left; the last report names none. One that does not get through costs nothing:
        the hub counts only what a report names."""
        try:
            while True:
                self.changed.clear()
                pause = await self.report()
                if not self.held and not self.changed.is_set():
                    return
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(self.changed.wait(), timeout=pause)
        except Exception as error:
            # the hub refused the report or its answer makes no sense: nobody is left waiting for a place
            code = error.code if isinstance(error, HubRefusal) else type(error).__name__
            for sign_in in self.waiting():
                sign_in.log(f"no_place code={code}")
                sign_in.decided.set()


def places_for(context: Any) -> Places:
    """The places of this daemon."""
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, Places):
        return found
    made = Places(context)
    setattr(context, ATTRIBUTE, made)
    return made


@asynccontextmanager
async def place(context: Any, sign_in: SignIn | None) -> AsyncIterator[None]:
    """Hold a place while the block runs (module docstring); None: a sign-in without a browser needs none.
    `LoginFailed` when the hub refuses to decide."""
    if sign_in is None:
        yield
        return
    places = places_for(context)
    places.add(sign_in)
    try:
        while True:
            await sign_in.decided.wait()
            if not sign_in.admitted:
                raise LoginFailed("upstream_error")
            if not memory.low():
                break
            places.refuse(sign_in)
        yield
    finally:
        places.remove(sign_in)
