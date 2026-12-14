"""A CI check of a device short of room runs on a device with room (`ci.handover`, ADR-631 section 8).

**Source** (the device the CI controller asks, `agent_runner.ci.area.Area.check`): when the hub sends `capacity_move`
and the device's admission would not start the check's VM now, `hand` first asks the hub whether a device would take
it (`has_room`, `POST /v1/device/ci-handovers/room`: no write, no audit row of its own; a refusal uploads nothing,
and `403` - the owner's session is not one of this device's - raises `Forbidden`: the check stays without a back-off),
then packs the controller's head archive with the check (`objects.pack`: `spec.json`, `head.tar.gz`), uploads it as a
sealed object of the owner's session (`objects.upload`) and asks the hub for a device with room (`POST
/v1/device/ci-handovers`). With a `target` the check is handed: the area answers the controller's `result` from
`answer` - the state and result the hub lists in `ci_handovers_out` of the device state, kept by `reconcile` - and
forwards its `cancel` (`cancel`, `POST /v1/device/ci-handovers/{handover}/cancel`; a forward that fails is kept in
`cancels` and sent again on every `reconcile` until the hub took it or lists the check ended, gone or not at all).
Without a target, or when the hub refused the handover (a `4xx` refusal rolls the booking back), the check stays
queued (the hub released the copy, kept). A handover whose answer was lost (a timeout, a transport error, a `5xx`: the
hub may have booked it all the same) is kept per check key with the check's cores (`pending`, `spec["cpus"]`,
`agent_runner.vm_size`): the area backs off no size for it (`unanswered`), its capacity probe answers `fits` for those
cores whatever the hint (`waiting`), and the next
`check` of the key sends the same body again (`repeat`, before the admission decides: the same handover ID and object
ID, no new room request or upload), and the hub answers a repeated `handover_id` as the first one
(`agent_hub.handover.checks`), so a booking it made is handed once and never booked a second time. Once the hub lists
the handover in `ci_handovers_out` (`reconcile`), the next `check` of the key joins it without a request - also once it
is listed ended (the check takes the target's result) or gone (`never_ran` or `not_found`, as for any handed check) -
and the entry goes when that `check` took it or the hub no longer lists it (an hour after the check's end; the hub
keeps every one). One listed open whose key no `check` asks for `UNASKED_S` is cancelled `superseded` (the
controller dropped the key). Each lost send restarts the entry's clock (`Kept.at`); only a device state received
`KEPT_S` after the last lost send that does not list it drops it (`_list_kept`: the hub lists a booking for at least
`KEPT_S` from its commit, so it was never booked) - never the clock alone - and its size then no longer `fits`. Else the
source gives up on a kept handover only when the hub refuses the repeat with a `4xx` (the first send may have booked it:
recorded as handed away - `outgoing`, `fresh` - and cancelled, `superseded`, sent again like every cancel until the hub
took it; a `404` answers that the hub never booked it, and the record goes) or answers it with `target: null` (nothing
booked). `pending` lives in memory only: after a restart of the runner a booking whose answer was lost is not known here
(as D-14). A check `gone` with `started_at` (the target lost it in a restart after it started) and a handover the hub no
longer lists answer `None` (`not_found`), as a check this runner lost in a restart does: the controller marks the status
`error` (decision D-14 stays open). One `gone` without `started_at` never ran there (`never_ran`: no CI area there, a
booking the hub expired, or a copy the target cannot read now - `restore_failed`, `context_unavailable`): the area takes
it back and keeps it queued at the controller until its own admission would start its VM
(`agent_runner.ci.area.Area.result`). The controller sets the commit status itself, as for every check.

**Target** (`reconcile`, every reconcile of the device state): each check of `ci_handovers` this runner does not run yet
is fetched (`objects.fetch`), unpacked into the scratch directory and run by the area like a local check (`Area.take`),
which reports `running` once its VM is there and `ended` with the controller's answer at its end (`report`, `POST
/v1/device/ci-handovers/{handover}/report`). Its `spec.json` carries the controller's head next to the check (`head`),
so the command gets the same `AGENT_CI_*` as on the source (ADR-817); a head the area refuses ends the check `error`
(`request_invalid`) like a refused spec. A listed `cancel` cancels it. A check listed `running` that this runner
does not know (it restarted) is reported `gone`. One this device cannot read now (`restore_failed`,
`context_unavailable` - the hub or the object not reachable, a key epoch this device does not know yet) is reported
`gone` before it started, so the source takes it back and keeps it queued (`never_ran`); one whose object or payload is
broken (`context_invalid`, `payload_invalid`) ends `error` (`transfer_failed`).

Every step is a log line with IDs only (`runner.handover ...`).
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_runner import bulkio, vm_size
from agent_runner.contexts.env import ContextEnv
from agent_runner.crypto.ids import uuid7
from agent_runner.handover import objects
from agent_runner.handover.objects import HandoverFailed, Owner
from agent_runner.sync.http import HubRefusal

HEAD = "head.tar.gz"
FORBIDDEN = 403
NOT_FOUND = 404
SERVER_ERROR = 500
GIVEN_UP = "superseded"
"""The reason of the cancel forwarded for a kept handover whose repeat the hub refused (`_abandon`), or whose key the
controller no longer asks for (`UNASKED_S`)."""
KEPT_S = 3600.0
"""How long after its last lost send a kept handover the hub has not listed is held (`CiHandover._list_kept`): a device
state received that long after it that does not list it drops it. Its job is to hold an unlisted lost booking, bounded
by the hub's `checks.KEEP` (1 h), the shortest time a committed booking stays listed: a `booked` check ends `gone`
an hour after its commit and is listed for another hour, an ended one is listed for an hour after its end. It is not the
area's `KEEP_S`, whose job is to prune an ended check's result; the two hours are equal, the jobs are not."""
UNASKED_S = 600.0
"""How long a kept handover the hub lists open (booked or running) waits for a `check` of its key before it is
cancelled `superseded` (`CiHandover._list_kept`): the area never stored the check (it refused it `handover_deferred`),
so no controller `cancel` can reach it. While the controller wants the key it asks every tick
(`agent_runner.ci.controller.TICK_S`, 10 s), as `waiting` keeps its size fitting: ten minutes without one means it
dropped the key (a newer head, a closed pull request). A later `check` of the key is decided anew, as after `_abandon`.
Not the area's `DEFER_S` (the back-off of a refused size) nor `KEPT_S` (an unlisted booking)."""
ci_final = frozenset({"passed", "failed", "timed_out", "cancelled", "error"})
PAYLOAD = "payload.tar"
UNREADABLE = frozenset({"restore_failed", "context_unavailable"})
"""Fetch failures of this device, not of the check: reported `gone`, the source keeps the check (module docstring)."""
API = 1
WAITING = {
    "state": "queued",
    "exit_code": None,
    "duration_ms": 0,
    "ready_ms": None,
    "summary": None,
    "log": None,
    "reason": None,
    "workvm_id": None,
}


def enabled(desired: Mapping[str, Any] | None) -> bool:
    """The hub sends `capacity_move` (ADR-631): it takes handed runs and checks."""
    found = None if desired is None else desired.get("capacity_move")
    return isinstance(found, Mapping) and isinstance(found.get("api"), int) and found["api"] >= API


class Forbidden(Exception):
    """The hub refused the room request with `403`: the owner's session is not one of the calling device's sessions
    (spec 16 section 18.6). The area refuses the check `handover_deferred` without a back-off for its size: it stays
    queued at the controller (never in this device's VM queue) and starts here once the admission would start its VM."""


Report = Callable[[str, Mapping[str, Any]], Awaitable[None]]
"""Reports a step of a handed check to the hub (`handover_id`, the report body)."""


@dataclass
class Kept:
    """A handover whose answer was lost (`CiHandover.pending`)."""

    cpus: int
    """The check's cores (`agent_runner.vm_size`): the area's capacity probe answers `fits` for them
    (`CiHandover.waiting`)."""
    body: dict[str, Any]
    """The body sent again as it was."""
    at: float = 0.0
    """The clock when its last send was lost (`CiHandover._send`): a device state received `kept_s` after it that does
    not list it drops it (`CiHandover._list_kept`)."""
    listed: bool = False
    """The hub lists it in `ci_handovers_out`, in any state: the next `check` of the key joins it without a request."""
    listed_at: float = 0.0
    """The clock when the hub first listed it: listed open and its key not asked for `unasked_s` since, it is cancelled
    (`CiHandover._list_kept`)."""


@dataclass
class CiHandover:
    env: ContextEnv
    desired: Callable[[], Mapping[str, Any] | None]
    outgoing: dict[str, Mapping[str, Any]] = field(default_factory=dict)
    """The checks this device handed away: handover ID -> their item of `ci_handovers_out`."""
    fresh: set[str] = field(default_factory=set)
    """Handed checks the hub has not listed yet (kept until it does)."""
    room_epoch: int = 0
    """How often the hint `handover_room` came on (`room`)."""
    cancels: dict[str, str] = field(default_factory=dict)
    """Forwarded cancels the hub has not taken yet: handover ID -> reason (sent again by `reconcile`)."""
    pending: dict[str, Kept] = field(default_factory=dict)
    """Check key -> a handover whose answer was lost: sent again (or joined) by the next `check` of the key."""
    kept_s: float = KEPT_S
    unasked_s: float = UNASKED_S
    clock: Callable[[], float] = time.monotonic
    _hint: bool = False

    def line(self, text: str) -> None:
        self.env.line(f"runner.handover {text}")

    # -- source -------------------------------------------------------------------------------------------------

    def available(self) -> bool:
        """The hub takes handed checks: the controller may start a check whose VM would not start here now."""
        return enabled(self.desired())

    async def hand(
        self, owner: Owner, spec: Mapping[str, Any], archive: Path, memory_mib: int, *, key: str
    ) -> str | None:
        """Hand the check of `key` over (module docstring); the handover ID, None when it stays here, `Forbidden`
        (raised by `has_room`) when the hub never hands a check of the owner's session from this device. A handover of
        the key whose answer was lost is sent again as it was (`repeat`)."""
        if self.unanswered(key):
            return await self.repeat(key)
        if not enabled(self.desired()):
            return None  # nothing packed, uploaded, booked or deleted
        body = await self._fresh_body(owner, spec, archive, memory_mib)
        if body is None:
            return None
        return await self._send(key, Kept(vm_size.cpus(spec.get("cpus")), body))

    async def repeat(self, key: str) -> str | None:
        """The kept handover of `key` (module docstring): joined once the hub lists it, else sent again as it was -
        also while the hub sends no `capacity_move`, since it may hold the booking. The handover ID, or None: lost
        again (kept, `unanswered`), refused with a `4xx` (cancelled) or answered without a target (nothing booked)."""
        kept = self.pending.pop(key)
        handover = str(kept.body["handover_id"])
        if kept.listed:
            self.line(f"joined handover_id={handover}")
            return handover
        return await self._send(key, kept, repeat=True)

    async def _send(self, key: str, kept: Kept, *, repeat: bool = False) -> str | None:
        handover = str(kept.body["handover_id"])
        try:
            answer = await self.env.hub.request("POST", "/v1/device/ci-handovers", kept.body)
        except Exception as error:
            self.line(f"hand_failed handover_id={handover} error={type(error).__name__}")
            if not isinstance(error, HubRefusal) or error.status >= SERVER_ERROR:
                # the hub may have booked it (now, or with this repeat): the next `check` of the key sends it again,
                # and only a device state `kept_s` after this loss that does not list it drops it (`_list_kept`)
                kept.at = self.clock()
                self.pending[key] = kept
            elif repeat:  # the first send may have booked it: cancelled, never run unseen
                await self._abandon(handover)
            return None  # a first send the hub refused booked nothing: the check waits for this device
        chosen = answer.get("target")
        if not isinstance(chosen, str):
            self.line(f"kept handover_id={handover}")
            return None
        self.outgoing[handover] = {"handover_id": handover, "target_id": chosen, "state": "booked", "result": None}
        self.fresh.add(handover)
        self.line(f"handed handover_id={handover} target_id={chosen}" + (" replayed=yes" if repeat else ""))
        return handover

    async def _fresh_body(
        self, owner: Owner, spec: Mapping[str, Any], archive: Path, memory_mib: int
    ) -> dict[str, Any] | None:
        """Ask for room, pack and upload the check: the body of a new handover, None when it stays here."""
        if not await self.has_room(owner, memory_mib):
            return None  # nothing packed, uploaded, booked or deleted
        payload = self.env.scratch / f"handover-{uuid7()}.tar"
        try:
            await bulkio.run(objects.pack, payload, spec, HEAD, archive)
            object_id = await objects.upload(self.env, owner, payload)
        except (HandoverFailed, OSError):
            return None
        finally:
            await bulkio.run(payload.unlink, missing_ok=True)
        if object_id is None:
            return None
        session = owner.session_id
        return {"handover_id": uuid7(), "session_id": session, "object_id": object_id, "memory_mib": memory_mib}

    def unanswered(self, key: str) -> bool:
        """A handover of the check's key lost its answer: the area backs off no size, the next `check` repeats it."""
        return key in self.pending

    def waiting(self, cpus: int) -> bool:
        """A handover of a check of `cpus` cores lost its answer: the area's capacity probe answers `fits` for those
        cores whatever the hint, so the controller sends the `check` that repeats it (`repeat`)."""
        return any(kept.cpus == cpus for kept in self.pending.values())

    async def _abandon(self, handover: str) -> None:
        """Record a handover the hub may have booked as handed away and forward its cancel (`cancels` repeats it)."""
        self.outgoing.setdefault(
            handover, {"handover_id": handover, "target_id": None, "state": "booked", "result": None}
        )
        self.fresh.add(handover)
        self.line(f"given_up handover_id={handover}")
        await self.cancel(handover, GIVEN_UP)

    async def has_room(self, owner: Owner, memory_mib: int) -> bool:
        """Ask the hub before the upload (`POST /v1/device/ci-handovers/room`): the same plan as the handover for the
        owner's session, without a write and without an audit row of its own (the hub's windowed generic row of
        ADR-063 only). A refusal or a failure keeps the check queued; `403` (the owner's session is not one of this
        device's, spec 16 section 18.6) raises `Forbidden`: the check is never handed and backs off no size."""
        body = {"session_id": owner.session_id, "memory_mib": memory_mib}
        try:
            answer = await self.env.hub.request("POST", "/v1/device/ci-handovers/room", body)
        except Exception as error:
            if isinstance(error, HubRefusal) and error.status == FORBIDDEN:
                self.line(f"room_forbidden session_id={owner.session_id}")
                raise Forbidden from None
            self.line(f"room_failed session_id={owner.session_id} error={type(error).__name__}")
            return False
        if answer.get("room") is not True:
            self.line(f"no_room session_id={owner.session_id}")
            return False
        return True

    def answer(self, handover: str) -> Mapping[str, Any] | None:
        """The controller's `result` of a handed check; None for one that is gone or unknown (`not_found`)."""
        found = self.outgoing.get(handover)
        if found is None or found["state"] == "gone":
            return None
        if found["state"] == "ended" and isinstance(found["result"], Mapping):
            return dict(found["result"])
        return {**WAITING, "state": "running" if found["state"] == "running" else "queued"}

    def never_ran(self, handover: str) -> bool:
        """The hub lists the handed check `gone` without `started_at`: the target never started it (it has no CI
        area, lost it before its VM, or one whose copy it cannot read now: `restore_failed`, `context_unavailable`),
        so the check may run here after all. One that started is never repeated silently (D-14)."""
        found = self.outgoing.get(handover)
        return found is not None and found["state"] == "gone" and found.get("started_at") is None

    def started(self, handover: str) -> str | None:
        """The hub time the target reported the handed check `running` (`started_at` of `ci_handovers_out`), for the
        event `ci.check` of the source (`agent_runner.ci.area.Area.report`); None while it has not started there or
        the hub no longer lists it."""
        found = self.outgoing.get(handover)
        started = None if found is None else found.get("started_at")
        return started if isinstance(started, str) else None

    def room(self) -> bool:
        """The hub lists `handover_room`: another device would take a check now (the hint of the capacity probe).
        Each time the hint comes back after it was off, `room_epoch` counts up: a new hint ends the area's back-off
        after a refused handover (`agent_runner.ci.area.DEFER_S`)."""
        desired = self.desired()
        hint = self.available() and desired is not None and desired.get("handover_room") is True
        if hint and not self._hint:
            self.room_epoch += 1
        self._hint = hint
        return hint

    async def cancel(self, handover: str, reason: str) -> None:
        """Forward the controller's cancel; a failure keeps it in `cancels`, and `reconcile` sends it again until the
        hub took it (the hub keeps the first reason, so a repeat changes nothing there). A `404` says the hub knows no
        such handover (a refused repeat cancelled one it never booked): nothing to repeat, and a
        record it never listed goes."""
        try:
            await self.env.hub.request("POST", f"/v1/device/ci-handovers/{handover}/cancel", {"reason": reason})
        except Exception as error:
            self.line(f"cancel_failed handover_id={handover} error={type(error).__name__}")
            if not isinstance(error, HubRefusal) or error.status != NOT_FOUND:
                self.cancels.setdefault(handover, reason)
                return
            if handover in self.fresh:
                self.fresh.discard(handover)
                self.outgoing.pop(handover, None)
        self.cancels.pop(handover, None)

    async def _resend_cancels(self) -> None:
        """The cancels a failed forward left (`cancels`): dropped once the hub lists the check ended or gone, or no
        longer lists it; else sent again."""
        for handover, reason in list(self.cancels.items()):
            found = self.outgoing.get(handover)
            if found is None or found.get("state") in ("ended", "gone"):
                self.cancels.pop(handover, None)
                continue
            await self.cancel(handover, reason)

    # -- target -------------------------------------------------------------------------------------------------

    async def report(self, handover: str, body: Mapping[str, Any]) -> None:
        try:
            await self.env.hub.request("POST", f"/v1/device/ci-handovers/{handover}/report", dict(body))
        except Exception as error:  # the next reconcile lists the check again; an end is reported as gone then
            self.line(f"report_failed handover_id={handover} error={type(error).__name__}")

    async def reconcile(self, desired: Mapping[str, Any], area: Any) -> None:
        """Both lists of the device state (module docstring)."""
        self.room()  # every state counts for the hint's epoch, not only the controller's probes
        listed: dict[str, Mapping[str, Any]] = {}
        for item in _items(desired.get("ci_handovers_out")):
            if isinstance(item.get("handover_id"), str):
                listed[item["handover_id"]] = item
        # the hub no longer lists a check an hour after its end: nor does this device (a fresh one is kept until listed)
        for forgotten in [found for found in self.outgoing if found not in listed and found not in self.fresh]:
            self.outgoing.pop(forgotten, None)
        self.fresh -= set(listed)
        self.outgoing.update(listed)
        for unasked in self._list_kept(listed):
            await self.cancel(unasked, GIVEN_UP)
        await self._resend_cancels()
        for item in _items(desired.get("ci_handovers")):
            handover = item.get("handover_id")
            if not isinstance(handover, str):
                continue
            if area.handed(handover):
                await self._known(item, area)
            elif item.get("state") == "running":
                self.line(f"gone handover_id={handover}")
                await self.report(handover, {"state": "gone"})
            elif isinstance(item.get("cancel"), str):  # cancelled before this device took it: nothing to fetch
                result = {**WAITING, "state": "cancelled", "reason": item["cancel"]}
                await self.report(handover, {"state": "ended", "result": result})
            else:
                await self._take(item, area)

    def _list_kept(self, listed: Mapping[str, Mapping[str, Any]]) -> list[str]:
        """The kept handovers against a device state (module docstring); the ones to cancel `superseded`.

        One the hub lists was booked: it is in `outgoing` now (with its state and result) and the next `check` of its
        key joins it, whatever its state - unless it is listed open and no `check` asked for the key `unasked_s` after
        its first listing, then it goes and its cancel is forwarded (`UNASKED_S`). One the hub listed and no longer
        lists (an hour after its end) goes. One never listed goes only when this state came `kept_s` after its last
        lost send (`KEPT_S`): a booking is listed for at least that long from its commit."""
        now, cancels = self.clock(), []
        for key, kept in list(self.pending.items()):
            handover = str(kept.body["handover_id"])
            if handover in listed:
                if not kept.listed:
                    kept.listed, kept.listed_at = True, now
                elif listed[handover].get("state") in ("booked", "running") and now - kept.listed_at >= self.unasked_s:
                    del self.pending[key]  # a later `check` of the key is decided anew, as after `_abandon`
                    self.line(f"kept_cancelled handover_id={handover} reason=unasked")
                    cancels.append(handover)
            elif kept.listed:
                del self.pending[key]
                self.line(f"kept_dropped handover_id={handover} reason=delisted")
            elif now - kept.at >= self.kept_s:
                del self.pending[key]
                self.line(f"kept_dropped handover_id={handover} reason=unlisted")
        return cancels

    async def _known(self, item: Mapping[str, Any], area: Any) -> None:
        """A check this device runs or ran: a listed cancel ends it, and a step the hub missed (its report failed) is
        reported again - `ended` for a check that ended, `running` for one the hub still lists `booked`."""
        handover = str(item["handover_id"])
        if isinstance(item.get("cancel"), str):
            area.cancel_handed(handover, item["cancel"])
        answer = area.taken_answer(handover)
        if answer["state"] in ci_final:
            await self.report(handover, {"state": "ended", "result": dict(answer)})
        elif answer["state"] == "running" and item.get("state") == "booked":
            await self.report(handover, {"state": "running"})

    async def _take(self, item: Mapping[str, Any], area: Any) -> None:
        handover = str(item["handover_id"])
        owner = Owner(str(item["org_id"]), str(item["wg_id"]), str(item["task_id"]), str(item["session_id"]))
        payload = self.env.scratch / f"handover-{handover}.tar"
        head = self.env.scratch / f"handover-{handover}.tar.gz"
        try:
            await objects.fetch(self.env, owner, str(item["object_id"]), payload)
            spec = await bulkio.run(objects.unpack, payload, HEAD, head)
        except HandoverFailed as failed:
            await bulkio.run(head.unlink, missing_ok=True)
            if str(failed) in UNREADABLE:  # not this check's fault: the source takes it back (module docstring)
                self.line(f"gone handover_id={handover} reason={failed}")
                await self.report(handover, {"state": "gone"})
                return
            await self.report(
                handover, {"state": "ended", "result": {**WAITING, "state": "error", "reason": "transfer_failed"}}
            )
            return
        finally:
            await bulkio.run(payload.unlink, missing_ok=True)

        async def report(state: str, answer: Mapping[str, Any]) -> None:
            if state == "ended":
                with contextlib.suppress(OSError):
                    await bulkio.run(head.unlink, missing_ok=True)
                await self.report(handover, {"state": "ended", "result": dict(answer)})
            else:
                await self.report(handover, {"state": state})

        if not await area.take(handover, owner, spec, head, report):
            await bulkio.run(head.unlink, missing_ok=True)
            await self.report(
                handover, {"state": "ended", "result": {**WAITING, "state": "error", "reason": "request_invalid"}}
            )
            return
        self.line(f"taken handover_id={handover}")


def _items(value: object) -> list[Mapping[str, Any]]:
    return [item for item in value if isinstance(item, Mapping)] if isinstance(value, list) else []
