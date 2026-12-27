"""The session VMs' own links to the hub (ML-06 second part, contracts/changes/ML-06.md, ADR-2020 D-2020-7, D-2020-9).

The guest of a session VM reports its health to the hub itself once it signed in with a single-use code of the hub
(`POST /v1/hub-link` of the guest, `agent_guest.hublink`). The device's health pass (`lifecycle.VmManager.health_pass`)
then asks the guest of such a VM no more every 5 seconds: while the hub reads its link `live` (the guest reported within
the hub's bound and its control process answered its own check) and the device's own last answer of the VM is younger
than the hub's `own_ask_max_s`, the VM counts as answered without a call. Every other VM is asked as before, and a VM
the hub names no `live` link of is asked at every pass. The health of a VM never depends on the hub answering.

Only while the hub's device state names `guest_links` true (the existing switch `guest_hub_link`, `named`); else no
guest link route is called and nothing changes. The hub decides the states, the bound and every retry (E-76); the
device applies what the hub's answers name and decides nothing of its own:

- one read of the device's session VM links per pass (`GET /v1/device/guest-links?kind=session`, bounded by
  `READ_S`); a read that fails, does not answer in time or has another form than its contract (also a field the
  contract does not name, or a `report_s` other than its constant) spares no VM and asks for no code in that pass
  (`runner.vm guest_states_unread`), a `404` of it (the hub's switch off) asks no code in that pass; a read without an
  `own_ask_max_s` the device can apply spares no VM and asks for no code, and is logged once per change as
  `decision_missing` (`vm.guest_own_ask`, as `workvm.manager.WorkVms._own_ask_report`);
- a code only for a running VM whose guest has the change `GUEST-HUB-LINK` (its golden record, `GUEST_HUB_LINK`), that
  the hub names no enrolled link of and that holds no code within the lifetime the hub named (`code_until`). The codes
  are asked in work of their own (`want`, `_work`), never awaited by the health pass: one VM at a time, as the hub makes
  a device's links one after the other, each VM queued once, at most `LINKS_MAX`, a deleted VM's dropped (`end`) and a
  stopped VM's dropped or cancelled by the next pass, also one without a running VM (`prune`); the
  round stops at the first refusal or failure, and the rest is queued again by the next pass (as the work VM part's
  link phase, `workvm.manager.WorkVms._link_phase`). A read that finds `guest_links` withdrawn or the route off drops
  the queued codes and cancels the one asked (`_withdraw`), and the hub's current instruction is checked again before a
  code is asked and before it is handed (`_instructed`), so no code is asked or handed after a withdrawal;
- a refusal of a code holds only what the hub names in it: its `Retry-After` holds this VM's codes for a `404` (the hub
  does not place the VM on the device yet, `store.UNPLACED_AFTER_S`) and every new code of the device for any other
  refusal (`429`, `link_after`). A refusal that names no delay (a hub of the previous release answers `400`, a route
  that is off `404`) is no decision of the hub: it is logged as `decision_missing`, and the VM gets no further code
  while it runs (`no_code`) - it is asked by the device itself as before, the safe fallback of the contract;
- the end of the links of a deleted session VM (`POST /v1/device/guest-links/end`), in a task of its own, sent again
  only after a delay the hub named and only while `guest_links` is still named; an end before the device state is
  known (the startup reconciliation) waits for it (`ends_waiting`, `flush_ends`), so no deletion path leaves a link.

A guest's key ends with its VM: the hub ends the link on the end above, on a new link of the VM or by its own age bound;
the hub checks the VM row (`hub.vm`) only when it issues a link (`agent_hub.guestlink.store.issue`).
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from agent_runner.crypto.encoding import parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7
from agent_runner.github.app_form import TIME_RE
from agent_runner.guestlink.client import GuestClient
from agent_runner.guestlink.errors import GuestError
from agent_runner.relay.grants import TOKEN_RE
from agent_runner.sync.http import HubRefusal, HubTransportError

FIELD = "guest_links"
"""The field of the hub's device state that names the switch `guest_hub_link` for this device (as
`workvm.service.GUEST_LINKS_FIELD`)."""
ROUTE = "/v1/device/guest-links"
STATES_TARGET = f"{ROUTE}?kind=session"
END_ROUTE = f"{ROUTE}/end"
READ_S = 3.0
"""The bound of the pass's read of the hub's states: a read that takes longer spares no VM in that pass."""
LINK_S = 3.0
"""The bound of one ask of the hub for a code and of handing it to the guest, each."""
LINKS_MAX = 128
"""The entries of `links` the contract allows in one answer (its `maxItems`), and the VMs queued for a code at most."""
OWN_ASK_FORM = range(1, 3601)
"""The values the contract allows for `own_ask_max_s` (its `minimum` and `maximum`)."""
REPORT_FORM = 30
"""The value the contract allows for `report_s` (its `const`)."""
ANSWER_FIELDS = frozenset({"links", "report_s", "own_ask_max_s"})
STATES = frozenset({"live", "pending", "silent"})
ENTRY_FIELDS = frozenset({"vm_id", "link", "state", "enrolled"})
GRANT_FIELDS = frozenset({"link", "code", "expires_at", "hub"})
VM_ID = re.compile(r"vm-[0-9a-f]{8}")
"""A session VM's ID (`common.json#/$defs/vm_id`), matched whole."""
HUB = re.compile(r"https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?")
HUB_LENGTH = 256

Request = Callable[[str, str, Mapping[str, Any] | None], Awaitable[Mapping[str, Any]]]
Log = Callable[[str, dict[str, str | int]], None]
"""The device's fact lines (`VmEnv.log`)."""
Opener = Callable[[], Awaitable[GuestClient]]
"""A new control client of one VM (`VmEnv.client`), opened by the work that hands its code."""


def named(desired: Mapping[str, Any] | None) -> bool:
    """Whether the hub's device state names `guest_links` true; anything else is no, and nothing changes."""
    return desired is not None and desired.get(FIELD) is True


@dataclass(frozen=True)
class Entry:
    """The hub's state of one session VM's link."""

    state: str
    enrolled: bool


@dataclass(frozen=True)
class States:
    """One read of the hub's states: the links by VM ID and the hub's bound of a VM's own asks (None: spares none)."""

    links: Mapping[str, Entry]
    own_ask_max_s: int | None
    own_ask_fault: str | None = None
    """Why `own_ask_max_s` is None: `missing` without the field, `unreadable` for a value outside the contract."""


@dataclass(frozen=True)
class Code:
    """The hub's single-use code of a session VM's link, as the guest takes it, and the end of its lifetime."""

    code: str
    hub: str
    expires_text: str
    expires_at: datetime


def _entry_valid(item: object) -> bool:
    """One entry of `links` in the contract's form; a `live` entry of a guest that never signed in is none."""
    return (
        isinstance(item, dict)
        and set(item) == ENTRY_FIELDS
        and isinstance(item["vm_id"], str)
        and VM_ID.fullmatch(item["vm_id"]) is not None
        and is_uuid7(item["link"])
        and item["state"] in STATES
        and isinstance(item["enrolled"], bool)
        and (item["enrolled"] is True or item["state"] != "live")
    )


def states_of(answer: Mapping[str, Any]) -> States:
    """The states of an answer of `GET /v1/device/guest-links?kind=session`; `HubTransportError` for another form - a
    field the contract does not name, a `report_s` other than its constant, an entry outside its form, two entries of
    one VM -, so the pass spares no VM and asks for no code on it (Review 2 of #2885 at fff51d75)."""
    links = answer.get("links")
    if not isinstance(links, list) or len(links) > LINKS_MAX or not all(_entry_valid(item) for item in links):
        raise HubTransportError("guest_links_invalid")
    report = answer.get("report_s")
    if set(answer) - ANSWER_FIELDS or type(report) is not int or report != REPORT_FORM:
        raise HubTransportError("guest_links_invalid")
    found = {str(item["vm_id"]): Entry(str(item["state"]), item["enrolled"] is True) for item in links}
    if len(found) != len(links):
        raise HubTransportError("guest_links_invalid")
    if "own_ask_max_s" not in answer:
        return States(found, None, "missing")
    own = answer["own_ask_max_s"]
    if type(own) is int and own in OWN_ASK_FORM:
        return States(found, own)
    return States(found, None, "unreadable")


def code_of(answer: Mapping[str, Any]) -> Code:
    """The code of an answer of `POST /v1/device/guest-links`; `HubTransportError` for another form, so no VM is
    handed a code or an address outside the contract."""
    valid = (
        set(answer) == GRANT_FIELDS
        and is_uuid7(answer["link"])
        and all(isinstance(answer[name], str) for name in ("code", "expires_at", "hub"))
        and TOKEN_RE.fullmatch(answer["code"]) is not None
        and TIME_RE.fullmatch(answer["expires_at"]) is not None
        and len(answer["hub"]) <= HUB_LENGTH
        and HUB.fullmatch(answer["hub"]) is not None
    )
    if not valid:
        raise HubTransportError("guest_link_invalid")
    try:
        expires = parse_time(answer["expires_at"])
    except CryptoError:
        raise HubTransportError("guest_link_invalid") from None
    return Code(answer["code"], answer["hub"], answer["expires_at"], expires)


def _delay(error: BaseException) -> int | None:
    """The delay a refusal of the hub names for asking again (`HubRefusal.retry_after`), else None."""
    delay = getattr(error, "retry_after", None)
    return delay if type(delay) is int and delay > 0 else None


def _cause(error: BaseException) -> str:
    """The closed code or reason of a failure, never a message."""
    if isinstance(error, HubRefusal):
        return f"status={error.status} code={error.code}"
    if isinstance(error, HubTransportError):
        return f"reason={error.reason}"
    return f"error={type(error).__name__}"


@dataclass
class SessionLinks:
    """The device's part of the session VMs' own links (module docstring)."""

    request: Request
    desired: Callable[[], Mapping[str, Any] | None]
    holds_change: Callable[[str], Awaitable[bool]]
    now: Callable[[], datetime]
    log: Log
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    answered: dict[str, datetime] = field(default_factory=dict)
    """The time of the device's own last healthy answer of each running VM (`heard`)."""
    code_until: dict[str, datetime] = field(default_factory=dict)
    """The end of the lifetime of the code last handed to each VM, or of the hub's delay for it: no code before it."""
    link_after: datetime | None = None
    """The end of the delay a refusal of the hub named for every new code of the device."""
    without_change: set[str] = field(default_factory=set)
    """Running VMs whose guest lacks `GUEST_HUB_LINK`: handed no code while they run."""
    no_code: set[str] = field(default_factory=set)
    """Running VMs whose code the hub refused without naming a delay (`decision_missing`): asked by the device itself
    as before, and handed no code while they run."""
    ends: set[asyncio.Task[None]] = field(default_factory=set)
    ends_waiting: set[str] = field(default_factory=set)
    """VMs deleted before the device state was known: their ends are sent once it names `guest_links` (`flush_ends`)."""
    queue: dict[str, Opener] = field(default_factory=dict)
    """The VMs whose code the work of the codes asks next, in their order (`want`)."""
    worker: asyncio.Task[None] | None = None
    current: str | None = None
    """The VM whose code the work asks now."""
    own_ask_seen: str | None = None
    """How the last read named `own_ask_max_s` (`named`, `missing`, `unreadable`): each change is logged once."""
    _no_route: bool = False

    def prune(self, running: set[str]) -> None:
        """Forget what concerns VMs that no longer run: their answers, holds and queued codes, and cancel the code asked
        now for a VM that stopped. The health pass calls it at once, before its read and also when no VM runs, so a
        stopped VM's code is never asked or handed after the pass that found it stopped."""
        for gone in set(self.answered) - running:
            del self.answered[gone]
        for gone in set(self.queue) - running:
            del self.queue[gone]
        self.code_until = {vm_id: until for vm_id, until in self.code_until.items() if vm_id in running}
        self.without_change &= running
        self.no_code &= running
        if self.current is not None and self.current not in running and self.worker is not None:
            self.worker.cancel()  # its done callback starts the work again for the rest of the queue

    async def read(self, running: set[str]) -> States | None:
        """The hub's states for this pass, None while `guest_links` is not named or the read failed (logged)."""
        self.prune(running)
        self._no_route = False
        if not named(self.desired()):
            self._withdraw()
            return None
        if not running:
            return None
        try:
            async with asyncio.timeout(READ_S):
                states = states_of(await self.request("GET", STATES_TARGET, None))
        except HubRefusal as error:
            self._no_route = error.status == 404
            if self._no_route:
                self._withdraw()  # the hub's route is off: it asks for no code now
            self.log("vm.guest_states_unread", {"cause": _cause(error)})
            return None
        except Exception as error:  # the hub's state only spares asks: without it every VM is asked
            self.log("vm.guest_states_unread", {"cause": _cause(error)})
            return None
        self._own_ask_report(states)
        return states

    def _withdraw(self) -> None:
        """The hub withdrew the links (`guest_links` no longer named, or its route off): the queued codes are dropped
        and the code asked now is cancelled, so no code is asked or handed after the withdrawal."""
        self.queue.clear()
        if self.current is not None and self.worker is not None:
            self.worker.cancel()

    def _instructed(self) -> bool:
        """The hub's current instruction still asks for codes: the device state names `guest_links` and the last read
        did not find the route off."""
        return named(self.desired()) and not self._no_route

    def _own_ask_report(self, states: States) -> None:
        """Each change of how the hub's read names `own_ask_max_s` is logged once; a missing or unreadable figure as
        `cause=decision_missing`: no state spares a VM its own ask then, and the device says so (ADR-820 §4 and §5, as
        `workvm.manager.WorkVms._own_ask_report`)."""
        state = states.own_ask_fault or "named"
        if state == self.own_ask_seen:
            return
        self.own_ask_seen = state
        if state == "named":
            self.log("vm.guest_own_ask", {"state": state})
        else:
            self.log("vm.guest_own_ask", {"state": state, "cause": "decision_missing"})

    def spares(self, vm_id: str, states: States | None) -> bool:
        """The hub's `live` stands for the VM's answer: its link is live and the device's own last answer is younger
        than the hub's bound."""
        if states is None or states.own_ask_max_s is None:
            return False
        entry, answered = states.links.get(vm_id), self.answered.get(vm_id)
        if entry is None or entry.state != "live" or answered is None:
            return False
        return (self.now() - answered).total_seconds() < states.own_ask_max_s

    def heard(self, vm_id: str) -> None:
        """The VM answered the device's own ask."""
        self.answered[vm_id] = self.now()

    def failed(self, vm_id: str) -> None:
        """The VM's own ask failed: no earlier answer spares a later ask."""
        self.answered.pop(vm_id, None)

    def wants_code(self, vm_id: str, states: States | None) -> bool:
        """The VM needs a code now: the read of this pass is whole (it names the hub's bound) and names no enrolled
        link of it, no code of it is within its lifetime and no delay of the hub holds new codes."""
        if states is None or states.own_ask_fault is not None or self._no_route:
            return False
        if vm_id in self.without_change or vm_id in self.no_code:
            return False
        entry = states.links.get(vm_id)
        if entry is not None and entry.enrolled:
            self.code_until.pop(vm_id, None)
            return False
        now = self.now()
        until = self.code_until.get(vm_id)
        if until is not None and now < until:
            return False
        return self.link_after is None or now >= self.link_after

    def want(self, vm_id: str, opener: Opener) -> None:
        """Queue the VM's code for the work of the codes (module docstring): never awaited, each VM queued once, at most
        `LINKS_MAX`."""
        if vm_id == self.current or vm_id in self.queue or len(self.queue) >= LINKS_MAX:
            return
        self.queue[vm_id] = opener
        self._kick()

    def _kick(self) -> None:
        """Start the work of the codes while VMs wait for it and none runs (also after a deleted VM's was cancelled)."""
        if self.queue and (self.worker is None or self.worker.done()):
            self.worker = asyncio.create_task(self._work())
            self.worker.add_done_callback(lambda _task: self._kick())

    async def _work(self) -> None:
        """The queued VMs' codes, one after the other; the first refusal or failure ends the round."""
        while self.queue:
            vm_id = next(iter(self.queue))
            opener = self.queue.pop(vm_id)
            self.current = vm_id
            try:
                going = await self._one(vm_id, opener)
            finally:
                self.current = None
            if not going:
                self.queue.clear()  # the rest is queued again by the next pass

    async def _one(self, vm_id: str, opener: Opener) -> bool:
        """The code of one queued VM over a control client of its own (the probe's client has closed)."""
        try:
            async with await opener() as client:
                return await self.link(vm_id, client)
        except Exception as error:  # its client could not be opened: the next pass queues it again
            self.log("vm.guest_link_unhanded", {"vm_id": vm_id, "cause": _cause(error)})
            return True

    async def link(self, vm_id: str, client: GuestClient) -> bool:
        """Ask the hub for the VM's code and hand it to its guest; every failure is logged and changes nothing of the
        VM's health. The code binds the VM until its end before it is handed, whatever the hand-over gives. Whether the
        round of codes goes on: not after a refusal or failure of the hub."""
        try:
            holds = await self.holds_change(vm_id)
        except Exception as error:  # the golden record could not be read: no code in this pass
            self.log("vm.guest_link_unread", {"vm_id": vm_id, "cause": _cause(error)})
            return True
        if not holds:
            self.without_change.add(vm_id)  # a running VM keeps its golden: its record is not read again
            return True
        held = self.link_after is not None and self.now() < self.link_after
        if not self._instructed() or vm_id in self.no_code or held:
            return False
        code = await self._code(vm_id)
        if code is None:
            return False
        self.code_until[vm_id] = code.expires_at
        return await self._hand(vm_id, client, code)

    async def _hand(self, vm_id: str, client: GuestClient, code: Code) -> bool:
        """Hand the code to the VM's guest while the hub still asks for codes; withdrawn while it was asked, it is not
        handed (logged) and the round ends."""
        if not self._instructed():
            self.log("vm.guest_link_unhanded", {"vm_id": vm_id, "cause": "withdrawn"})
            return False
        try:
            await client.hub_link(code.code, code.hub, code.expires_text, timeout=LINK_S)
        except GuestError as error:
            self.log("vm.guest_link_unhanded", {"vm_id": vm_id, "cause": f"code={error.code}"})
            return True
        self.log("vm.guest_link", {"vm_id": vm_id})
        return True

    async def _code(self, vm_id: str) -> Code | None:
        """The hub's code of the VM, None for a refusal or failure (logged). A refusal holds only what the hub names in
        it (module docstring): its delay for this VM after a `404`, for every new code of the device after any other;
        without a delay it is no decision of the hub (`decision_missing`), and the VM is asked itself as before."""
        try:
            async with asyncio.timeout(LINK_S):
                return code_of(await self.request("POST", ROUTE, {"vm_kind": "session", "vm_id": vm_id}))
        except HubRefusal as error:
            delay = _delay(error)
            if delay is None:
                self.no_code.add(vm_id)
                fields: dict[str, str | int] = {"vm_id": vm_id, "refusal": _cause(error), "cause": "decision_missing"}
                self.log("vm.guest_link_unread", fields)
                return None
            until = self.now() + timedelta(seconds=delay)
            if error.status == 404:
                self.code_until[vm_id] = until
            else:
                self.link_after = until
            self.log("vm.guest_link_unread", {"vm_id": vm_id, "cause": _cause(error), "held_s": delay})
        except Exception as error:  # without a code the VM is asked as before
            self.log("vm.guest_link_unread", {"vm_id": vm_id, "cause": _cause(error)})
        return None

    def end(self, vm_id: str) -> None:
        """The VM was deleted: its queued code is dropped (and cancelled while it is asked), and the hub ends its links,
        in a task of its own, while `guest_links` is named; before the device state is known the end waits for it."""
        self.answered.pop(vm_id, None)
        self.code_until.pop(vm_id, None)
        self.without_change.discard(vm_id)
        self.no_code.discard(vm_id)
        self.queue.pop(vm_id, None)
        if self.current == vm_id and self.worker is not None:
            self.worker.cancel()  # its done callback starts the work again for the rest of the queue
        desired = self.desired()
        if desired is None:
            self.ends_waiting.add(vm_id)
            return
        if named(desired):
            self._start_end(vm_id)

    def flush_ends(self) -> None:
        """The ends of the VMs deleted before the device state was known (`ends_waiting`), once it is: sent while it
        names `guest_links`, else dropped (the routes are off; the hub's age bound ends such links)."""
        if not self.ends_waiting:
            return
        desired = self.desired()
        if desired is None:
            return
        waiting, self.ends_waiting = self.ends_waiting, set()
        if named(desired):
            for vm_id in sorted(waiting):
                self._start_end(vm_id)

    def _start_end(self, vm_id: str) -> None:
        task = asyncio.create_task(self._send_end(vm_id))
        self.ends.add(task)
        task.add_done_callback(self.ends.discard)

    async def _send_end(self, vm_id: str) -> None:
        """The end of the VM's links, sent again only after a delay the hub named and while `guest_links` is named."""
        while named(self.desired()):
            try:
                async with asyncio.timeout(LINK_S):
                    await self.request("POST", END_ROUTE, {"vm_id": vm_id})
            except Exception as error:  # the deletion stands; the link ends by the hub's own bounds otherwise
                delay = _delay(error)
                if delay is None or (isinstance(error, HubRefusal) and error.status == 404):
                    self.log("vm.guest_end_unsent", {"vm_id": vm_id, "cause": _cause(error)})
                    return
                await self.sleep(float(delay))
                continue
            return
