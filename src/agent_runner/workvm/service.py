"""Production wiring of the work VMs (docs/platform/spec/13-work-vm.md sections 6 and 7).

`workvms_for(context)` builds the daemon's `WorkVms` once (None before enrollment and on a device where `agent-runner
workvm install` did not run: its first slot account is missing). Slots are the accounts `<prefix>wvm00 …`
(`accounts.slot_accounts`; their number `accounts.slot_count`: the RAM above the reserve times the overcommit in work
VMs of 4 cores, no setting, ADR-059 addendum 4), or
the runner's own account in `TEST_MODE` with `WORKVM_SLOTS_SELF`. A new VM is admitted by the device's one admission
(`agent_runner.admission.of(context)`, shared with the workgroup VMs: fewest active first, CPU, the RAM above the
reserve that every
VM and every admitted workgroup VM in flight leave) and the disk room. The boundary check (`boundary_ok`) renders the
pf anchor for the slot accounts and compares it with the live filter (`firewall.check`, read through `sudo -n` with the
exact read commands sudoers allows), cached for `BOUNDARY_TTL` seconds. The boundary holds whether or not the device's
Cloudflare client is up; without it the work VMs have no internet (`internet` false). Self mode needs no filter (refused
outside `TEST_MODE` by the configuration).

The lease of the tools with internet egress (`Deps.hub_lease`, ADR-087 section 4) is `sync.lease.held` over the
daemon's hub client and the last desired state.

Test runs (`testruns_for`, KOR-43): the daemon's `testrun.TestRuns` over the same work VMs; the host mirror of a run's
output keeps at most `decisions.log_max_mib` (its last part, for the tail). No log leaves the device: the hub stores no
full log (ADR-080, addendum of 2026-12-12). On a platform device an exhausted organization (`billing.state.exhausted` of
the last desired state) gets no new VM.

The platform browser (`browsers_for`, KOR-44): the daemon's `browser.Browsers` over the same work VMs with
`decisions.idle.browser_s` and `decisions.browser.search_url`, and its live picture (`browser_live.LiveStreams`, capped
by `decisions.browser.live_max_kbps`) that posts sealed frames to the hub with the device's signed client and the
workgroup's current key (`HubLink`) and runs the screencast over the slot's `limactl shell`.

Work images: in self mode the stopped image instance in the runner's Lima home is the clone base of every slot. With
slot accounts a slot with a VM has its own base `<prefix>wbase-<image hash>` in its Lima home, created from the image's
exported disk in `IMAGES_DIR` (readable by the slot accounts) before the clone (`image.base_suffix`); the daemon deletes
it with the slot's last VM (`WorkVms._end_bases`), and the base of an image `image build` retired
(`WorkVms._delete_orphans`, HOT-60).
"""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import json
import math
import os
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_runner import admission, bulkio, spawner, vm_size
from agent_runner.billing import state as billing_state
from agent_runner.contexts import store as context_store
from agent_runner.crypto.encoding import parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import is_uuid7
from agent_runner.errors import RunnerError
from agent_runner.github import review_records
from agent_runner.github.app_form import TIME_RE
from agent_runner.metrics.device import lima_home
from agent_runner.metrics.parsers import ProbeError, parse_top_mem
from agent_runner.metrics.probes import Tools, probe
from agent_runner.operations.extensions import OperationFailed
from agent_runner.queries.analysis_api import ENTITY_ID_RES
from agent_runner.relay.grants import TOKEN_RE
from agent_runner.sessions.events import session_event
from agent_runner.sessions.moving import moves_of
from agent_runner.sessions.records import LocalSession
from agent_runner.sync import lease
from agent_runner.sync.http import HubClient, HubRefusal, HubTransportError
from agent_runner.vm import diskfit
from agent_runner.vm import records as vm_records
from agent_runner.vm.capacity import SLOT_STATES as VM_SLOT_STATES
from agent_runner.vm.capacity import (
    Usage,
    allocated_bytes,
    compute,
    host_reserve_mib,
    measured_used_mib,
    physical_memory_mib,
    vm_footprint_mib,
)
from agent_runner.vm.lima import Lima, LimaError, blocking, settled
from agent_runner.vm.pool import warm_pool_named, warm_pool_unreadable
from agent_runner.workvm import (
    accounts,
    firewall,
    image,
    lifetime,
    records,
    resultfiles,
    runkeep,
    test_rule,
    volume,
    work_cap,
)
from agent_runner.workvm.browser import Browsers, BrowserSettings
from agent_runner.workvm.browser_live import Link, LiveStreams, spawn_process
from agent_runner.workvm.image import base_suffix
from agent_runner.workvm.jobs import WorkVmError
from agent_runner.workvm.manager import (
    ASK_AGAIN_S,
    NO_ANSWER,
    PLACED,
    POLL_AFTER,
    VOLUME_POLL,
    Deps,
    GuestGrant,
    GuestState,
    HubImpossible,
    Identity,
    ScopeRefused,
    Settings,
    WorkVms,
)
from agent_runner.workvm.manager import port_free as manager_port_free
from agent_runner.workvm.placed_source import FEATURE, Party, PlacedShell, PlacedSource
from agent_runner.workvm.records import WorkVm
from agent_runner.workvm.shell import SlotCommand, VmShell
from agent_runner.workvm.testrun import Store, TestRuns
from agent_runner.workvm.unquota import PGREP

ATTRIBUTE = "_workvms"
ABSENT_ATTRIBUTE = "_workvms_absent"
RUNS_ATTRIBUTE = "_testruns"
BROWSERS_ATTRIBUTE = "_browsers"
MIB = 1024 * 1024
GIB = 1024**3
BOUNDARY_TTL = 60.0
WATCHER_RECHECK = 10.0
"""While only the watcher is missing (`watcher_down`) the check is repeated this soon, so a device whose watcher is
back (the reload of `workvm install`) offers work VMs again within seconds."""
WATCHER_GRACE = 180.0
"""How long a missing watcher alone (`watcher_down`, the filter itself matches) is borne before the boundary counts as
not holding (HOT-57): the reload of every `workvm install` leaves a gap of seconds without a fresh state, and the pf
anchor stays loaded without the watcher. New work VMs wait for it; running ones go only after this time."""
VOLUME_TTL = 60.0
IMAGES_DIR = Path("/var/agent-workvm/images")
BANDWIDTH_MBIT = 500


def existing(context: Any) -> WorkVms | None:
    found = getattr(context, ATTRIBUTE, None)
    return found if isinstance(found, WorkVms) else None


def install(context: Any, workvms: WorkVms) -> WorkVms:
    setattr(context, ATTRIBUTE, workvms)
    return workvms


def testruns_for(context: Any) -> TestRuns | None:
    """The daemon's test runs; None where there are no work VMs."""
    workvms = workvms_for(context)
    return None if workvms is None else runs_of(context, workvms)


def runs_of(context: Any, workvms: WorkVms) -> TestRuns:
    """The daemon's test runs over its work VMs (built once)."""
    found = getattr(context, RUNS_ATTRIBUTE, None)
    if isinstance(found, TestRuns):
        return found
    deps = workvms.deps
    runs = TestRuns(
        workvms=workvms,
        store=Store(db=deps.db, emit=deps.emit, now=deps.now, log=deps.log),
        spool_keep=int(context.config.log_max_mib) * MIB,
        placed=_placed_source,
        served=_placed_served,
        cancel_placement=_placement_cancel(context),
        close_ticket=_ticket_close(context),
        report=TestVmSaid(context),
        files=resultfiles.Kept(
            directory=resultfiles.directory(context.config.tmp_dir),
            db=deps.db,
            now=deps.now,
            log=deps.log,
            policy=deps.run_files,
        ),
        keep=runkeep.Folder(directory=resultfiles.directory(context.config.tmp_dir), log=deps.log),
    )
    setattr(context, RUNS_ATTRIBUTE, runs)
    return runs


def _placed_source(context: Any) -> Any:
    """The session's side of a placed run (rule E-92, ADR-1776, `agent_runner.runplace.wiring.source_for`)."""
    from agent_runner.runplace.wiring import source_for  # noqa: PLC0415 - the placed runs import the work VMs

    return source_for(context)


def _placed_served(context: Any) -> bool | None:
    """Whether the hub's newest desired state places this device's test runs (`agent_runner.runplace.wiring.served`)."""
    from agent_runner.runplace.wiring import served  # noqa: PLC0415 - the placed runs import the work VMs

    return served(context)


def _placed_party(context: Any) -> Party | None:
    """This device as the source of a placed work VM's calls (ML-18, `agent_runner.runplace.wiring.party_for`)."""
    from agent_runner.runplace.wiring import party_for  # noqa: PLC0415 - the placed runs import the work VMs

    return party_for(context)


def _work_placed_announced(context: Any) -> bool:
    """Whether the device's current connection announced `work.placed` (`placed_source.FEATURE`): only then it reports
    the placements it holds (`PlacedSource.announced`) and asks for another device (`manager.Deps.asks_elsewhere`)."""
    from agent_runner.sync.runtime import runtime  # noqa: PLC0415 - the sync runtime imports every area's hooks

    found = runtime(context)
    return found is not None and FEATURE in found.ws.announced


def _placement_cancel(context: Any) -> Any:
    """Tell the hub to end the attempt of a placed run that ended in a restart (`TestRuns.reconcile`)."""

    async def cancel(placement: str) -> None:
        await HubLink(context).post(
            "/v1/device/run-placements/cancel", {"placement_id": placement, "reason": "restart"}
        )

    return cancel


def _ticket_close(context: Any) -> Any:
    """Tell the hub to close the ticket of a placed run nobody follows any more (`TestRuns.close_ticket`)."""

    async def close(start: Mapping[str, Any]) -> None:
        from agent_runner.runplace.source import WORK_START  # noqa: PLC0415 - the placed runs import the work VMs

        await HubLink(context).post(WORK_START, {**start, "action": "close"})

    return close


def browsers_for(context: Any) -> Browsers | None:
    """The daemon's platform browser; None where there are no work VMs."""
    workvms = workvms_for(context)
    return None if workvms is None else browsers_of(context, workvms)


def existing_browsers(context: Any) -> Browsers | None:
    found = getattr(context, BROWSERS_ATTRIBUTE, None)
    return found if isinstance(found, Browsers) else None


def browsers_of(context: Any, workvms: WorkVms) -> Browsers:
    """The daemon's platform browser over its work VMs, with its live picture (built once)."""
    found = existing_browsers(context)
    if found is not None:
        return found
    config = context.config
    browsers = Browsers(
        workvms=workvms,
        settings=BrowserSettings(idle_seconds=config.browser_idle_seconds, search_url=config.browser_search_url),
    )
    link = HubLink(context)
    browsers.live = LiveStreams(
        browsers,
        Link(post=link.post, key=link.key, spawn=workvms.deps.spawn),
        max_kbps=config.browser_live_max_kbps,
    )
    setattr(context, BROWSERS_ATTRIBUTE, browsers)
    return browsers


GUEST_LINKS_FIELD = "guest_links"
"""The field of the hub's device state that names the switch `guest_hub_link` for this device (ML-06)."""
GUEST_LINKS = "/v1/device/guest-links"
"""The hub's route of the guests' own links (ML-06, first part): `POST` asks for one, `GET` reads their state."""
GUEST_LINKS_END = "/v1/device/guest-links/end"
"""The hub's route that ends the links of a work VM the device deleted (ML-06, D-2020-9)."""
OWN_ASK_FIELD = "own_ask_max_s"
"""The field of an answer of `GET /v1/device/guest-links` that names the hub's bound of a VM's own asks (ML-06)."""
OWN_ASK_FORM = range(1, 3601)
"""The values the contract allows for `own_ask_max_s` of `GET /v1/device/guest-links` (its `minimum` and `maximum`,
`contracts/api/device-guest-links.response.json`): the form of the hub's figure, which `own_ask_of` checks; it decides
nothing, the figure itself is the hub's."""
GUEST_STATES = frozenset({"live", "pending", "silent"})
"""The states of a guest link the contract allows in an entry of `GET /v1/device/guest-links` (its `state` enum,
`contracts/api/device-guest-links.response.json`, which the hub's `store.LinkState.state` answers): the device's copy of
the contract's form, tied to the contract by `tests/platform/runner/workvm/test_guest_hub_link.py`; the hub decides
which state a link has."""
GUEST_ENTRY_FIELDS = frozenset({"vm_id", "link", "state", "enrolled"})
"""The fields of an entry of `GET /v1/device/guest-links`: all required, no other (the contract closes the object)."""
GUEST_LINKS_MAX = 128
"""The entries of `links` the contract allows in one answer (its `maxItems`, the hub's `store.LINKS_MAX`)."""
GUEST_VM_ID = ENTITY_ID_RES["workvm"]
"""The form of a work VM's ID (`contracts/common.json#/$defs/workvm_id`), matched whole: the analysis reads' form."""
GUEST_GRANT_FIELDS = frozenset({"link", "code", "expires_at", "hub"})
"""The fields of an answer of `POST /v1/device/guest-links`: all required, no other (the contract closes the object)."""
GUEST_HUB = re.compile(r"https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?")
"""The form of the hub's origin of the answer (its `pattern`, matched whole; `GUEST_HUB_LENGTH` its `maxLength`)."""
GUEST_HUB_LENGTH = 256
"""The most characters of the hub's origin the contract allows (`maxLength`)."""
PLACEMENT_FIELDS = ("placement_id", "device_id", "placement_state", "reason")
"""What the answer `placed` of a work start names (`contracts/api/device-work-start.response.json`)."""
IMPOSSIBLE = "impossible"
"""The hub's final answer to a work start that no device of its session can ever hold (WORK-DISK.md)."""
IMPOSSIBLE_TEXT = "No device this session may use can ever hold the disk of this VM size. Ask for fewer cores."
"""The message of `IMPOSSIBLE` when the hub's answer names none."""


def guest_links_named(desired: Mapping[str, Any] | None) -> bool:
    """Whether the hub's device state names `guest_links` true (ML-06, the switch `guest_hub_link`): only then does the
    health pass call the hub's guest link routes; no device state yet, an absent field (the switch off, an
    organization's own device, an older hub) and any other value are no, and the device asks every work VM itself as
    before. The hub decides (rule E-76)."""
    return desired is not None and desired.get(GUEST_LINKS_FIELD) is True


def guest_links_unreadable(desired: Mapping[str, Any] | None) -> bool:
    """True when the device state names `guest_links` with a value that is no boolean (ADR-820 §4 and §5, as
    `vm.pool.warm_pool_unreadable`): the device calls no guest link route, as for false, and says so visibly
    (`WorkVms._guest_links_switch`, logged with `cause=decision_missing`), never as a silent off. An absent field (the
    switch off, an organization's own device, an older hub) is no such value."""
    return desired is not None and GUEST_LINKS_FIELD in desired and not isinstance(desired[GUEST_LINKS_FIELD], bool)


def own_ask_of(answer: Mapping[str, Any]) -> int | None:
    """The hub's `own_ask_max_s` of an answer of `GET /v1/device/guest-links` (ML-06, Review 2 of #2235, C2): how many
    seconds after a VM last answered the device's own ask the device may take the hub's `live` as its answer. None for
    an answer without it (an older hub) or with a value outside the contract (`OWN_ASK_FORM`, also a boolean or a
    float): then no state spares a VM its own ask, and the device asks every VM itself as before the feature; why is
    `own_ask_fault`, which the health pass reports."""
    found = answer.get(OWN_ASK_FIELD)
    return found if type(found) is int and found in OWN_ASK_FORM else None


def own_ask_fault(answer: Mapping[str, Any]) -> str | None:
    """Why an answer of `GET /v1/device/guest-links` names no `own_ask_max_s` the device can apply (`own_ask_of` is
    None): `missing` without the field, `unreadable` for a value outside the contract; None when it names one. The
    health pass logs it as `decision_missing` (`WorkVms._own_ask_report`, ADR-820 §4 and §5): the device decides
    nothing, it asks every VM itself and says so."""
    if OWN_ASK_FIELD not in answer:
        return "missing"
    return None if own_ask_of(answer) is not None else "unreadable"


def guest_entry_valid(item: object) -> bool:
    """Whether one entry of the `links` of `GET /v1/device/guest-links` has exactly the form its contract requires
    (`contracts/api/device-guest-links.response.json`, Review 2 of #2235 at 94bde651): an object of exactly the fields
    `GUEST_ENTRY_FIELDS` (the contract closes it), a work VM ID (`wvm-<8 hex>`), a UUIDv7 `link`, a `state` of
    `GUEST_STATES` and the boolean `enrolled`. The route is new with ML-06, so no hub answers another form. A `live`
    entry whose VM did not sign in (`enrolled` false) is no answer of the hub either, which reads `live` only from the
    reports of a signed-in guest (`agent_hub.guestlink.store.LinkState.state`): its VM would be spared its ask and need
    a code at once, so such an entry fails the read like any other (Review 2 of #2336 at 245e78c6)."""
    return (
        isinstance(item, dict)
        and set(item) == GUEST_ENTRY_FIELDS
        and isinstance(item["vm_id"], str)
        and GUEST_VM_ID.fullmatch(item["vm_id"]) is not None
        and is_uuid7(item["link"])
        and isinstance(item["state"], str)
        and item["state"] in GUEST_STATES
        and isinstance(item["enrolled"], bool)
        and (item["enrolled"] is True or item["state"] != "live")
    )


def guest_grant_valid(answer: object) -> bool:
    """Whether an answer of `POST /v1/device/guest-links` has exactly the form its contract requires
    (`contracts/api/device-guest-link.response.json`, Review 2 of #2235 at 94bde651): the fields `GUEST_GRANT_FIELDS`
    and no other, a UUIDv7 `link`, the code as b64u of 32 bytes, the time `expires_at` and the hub's origin. Any other
    answer raises in `HubLink.guest_link`, so no VM is handed a code or an address outside the contract."""
    return (
        isinstance(answer, Mapping)
        and set(answer) == GUEST_GRANT_FIELDS
        and is_uuid7(answer["link"])
        and all(isinstance(answer[name], str) for name in ("code", "expires_at", "hub"))
        and TOKEN_RE.fullmatch(answer["code"]) is not None  # b64u of 32 bytes, `common.json#/$defs/b64u_32`
        and TIME_RE.fullmatch(answer["expires_at"]) is not None
        and len(answer["hub"]) <= GUEST_HUB_LENGTH
        and GUEST_HUB.fullmatch(answer["hub"]) is not None
    )


def guest_grant_expiry(answer: object) -> datetime | None:
    """The end of the code's lifetime an answer of `POST /v1/device/guest-links` names (`expires_at`, UTC), when the
    whole answer has its contract's form (`guest_grant_valid`) and the time is a real one; None otherwise, so the caller
    hands no code (Review 1 of #2336 at aa314625: the device keeps the hub's lifetime of a code it handed and chooses
    none of its own). The time is read by the protocol's one reader of that form (`crypto.encoding.parse_time`, the
    inverse of `format_time`); its refusal is this answer's None (Review 2 of #2336 at 245e78c6)."""
    if not isinstance(answer, Mapping) or not guest_grant_valid(answer):
        return None
    try:
        return parse_time(answer["expires_at"])
    except CryptoError:  # the form of a time, but no date of the calendar (`2026-02-31`)
        return None


def guest_links_of(answer: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    """The `links` of an answer of `GET /v1/device/guest-links` when the list and every entry have the contract's form
    (a list of at most `GUEST_LINKS_MAX` entries, each `guest_entry_valid`, and one entry per work VM, as the hub names
    one link per VM: 03-api.md section 6.1); None for any other form, so two entries of one VM - the hub's decisions
    contradicting each other - are never resolved here by keeping one (Review 2 of #2336 at 5bf70206)."""
    links = answer.get("links")
    if not isinstance(links, list) or len(links) > GUEST_LINKS_MAX:
        return None
    if not all(guest_entry_valid(item) for item in links):
        return None
    return links if len({item["vm_id"] for item in links}) == len(links) else None


class HubLink:
    """The live picture's way to the hub: the device's signed client and the workgroup's current key."""

    def __init__(self, context: Any) -> None:
        self.context = context

    def _env(self) -> Any:
        from agent_runner.contexts.env import contexts_for  # noqa: PLC0415 - the context area imports the sessions

        env = contexts_for(self.context)
        if env is None:
            raise HubTransportError("not_enrolled")
        return env

    async def post(self, target: str, body: Mapping[str, Any]) -> Mapping[str, Any]:
        answer: Mapping[str, Any] = await self._env().hub.request("POST", target, dict(body))
        return answer

    async def start_request(self, body: Mapping[str, Any]) -> str | Mapping[str, Any]:
        """Only a verified answer from the hub can grant a work VM start. A hub that does not answer now (transport,
        429, 5xx) gives `NO_ANSWER`: the caller polls the same ticket again until its deadline. Any other refusal ends
        the start, retryable (an older hub without the route answers 404). The hub's final answer `impossible`
        (contracts/changes/WORK-DISK.md) ends the start at once with the hub's message: for good with the reason `disk`
        (no device the session may use can ever hold the VM's disk), retryable with `wait` (the hub's backstop ended
        this ticket's wait); it is raised as `manager.HubImpossible`, so a start that waits for another device alone
        tells it from every other refusal (`WorkVms._ask_hub`, ML-18). The state `grant_yield` (`manager.GRANT_YIELD`)
        is a grant with the hub's order to give the ready agent pool's disk to the start. An answer that names why the
        start waits (`held_back`, ML-16), how soon to ask again (`poll_after_ms`, ML-19) or that a rollout holds the
        device closed (`rollout`, PR 3021) is handed on with its state and these fields alone (`manager._hub_held`,
        `manager.poll_after`, `WorkVms._central_start`), and the answer `placed` with its placement (ML-18,
        `placed_source`); every other answer as its state.

        The one place of the fallback for the field `scope`, which every sender of a work start uses (the polls, the
        refusals and the close of `WorkVms`, the polls of a placed VM's ticket in `placed_source`): a request that names
        `scope` and is refused `400 request_invalid` (a hub before `work_start_scope`, a rollback) is sent once more
        without it, and that answer or refusal counts. Only for that one request: the next one names the scope again
        while the device state carries `work_start_scope`, so a hub that comes back with it gets it at once, and no
        request is sent more than twice."""
        try:
            return await self._start_request(body)
        except ScopeRefused:
            return await self._start_request({name: value for name, value in body.items() if name != "scope"})

    async def _start_request(self, body: Mapping[str, Any]) -> str | Mapping[str, Any]:
        """One request of `start_request`; `manager.ScopeRefused` for a body naming `scope` that the hub refuses
        `400 request_invalid`."""
        try:
            result = await self.post("/v1/device/work-start", body)
        except HubTransportError:
            return NO_ANSWER
        except HubRefusal as exc:
            if exc.status == 429 or exc.status >= 500:
                return NO_ANSWER
            if "scope" in body and exc.status == 400 and exc.code == "request_invalid":
                raise ScopeRefused(
                    "workvm_unavailable",
                    retryable=True,
                    retry_after=ASK_AGAIN_S,
                    message="Central VM admission unavailable.",
                ) from exc
            raise OperationFailed(
                "workvm_unavailable",
                retryable=True,
                retry_after=exc.retry_after or 60,
                message="Central VM admission unavailable.",
            ) from exc
        state = str(result.get("state"))
        if state == IMPOSSIBLE:
            # `disk`: no device of the session can ever hold the size, asking again does not help; `wait`: the hub's
            # backstop ended this ticket's wait, a later request may find the disk free
            waited = result.get("reason") == "wait"
            raise HubImpossible(
                "workvm_unavailable",
                retryable=waited,
                retry_after=ASK_AGAIN_S if waited else None,
                message=str(result.get("message") or IMPOSSIBLE_TEXT)[:400],
            )
        if state == PLACED:  # the VM is on the device the hub chose: the answer goes on with its placement (ML-18)
            return {name: result.get(name) for name in ("state", *PLACEMENT_FIELDS)}
        held = result.get("held_back")
        named: dict[str, Any] = {"held_back": held} if isinstance(held, Mapping) else {}
        if POLL_AFTER in result:
            named[POLL_AFTER] = result[POLL_AFTER]
        if result.get("rollout") is True:
            named["rollout"] = True
        return {"state": state, **named} if named else state

    async def guest_link(self, vm: WorkVm) -> GuestGrant | None:
        """The hub's link of the work VM's guest (ML-06, `POST /v1/device/guest-links`): the stdin of `jobs.link_argv`
        - the single-use code and the hub's address, kept nowhere else - and the end of the code's lifetime the hub
        named (`expires_at`, `GuestGrant`). None while the hub has no such route (`404`: the switch `guest_hub_link` is
        off, or an older hub); any other refusal or failure raises, and the caller logs it (`WorkVms._guest_link`), also
        an answer without a valid `expires_at`: the device then hands no code rather than choose a lifetime itself."""
        try:
            found = await self.post(GUEST_LINKS, {"vm_kind": "work", "vm_id": vm.id})
        except HubRefusal as exc:
            if exc.status == 404:
                return None
            raise
        expires = guest_grant_expiry(found)
        if expires is None:  # never hand a VM a code or an address outside the contract
            raise HubTransportError("guest_link_invalid")
        stdin = json.dumps({"hub": found["hub"], "code": found["code"]}, separators=(",", ":")).encode("ascii")
        return GuestGrant(stdin=stdin, expires_at=expires)

    async def guest_end(self, vm: WorkVm) -> None:
        """The device deleted `vm`: the hub ends its guest links (ML-06, `POST /v1/device/guest-links/end`). A hub
        without the route (`404`) has no link to end; any other refusal or failure raises, and the caller logs it
        (`WorkVms._end_guest_link`)."""
        try:
            await self.post(GUEST_LINKS_END, {"vm_id": vm.id})
        except HubRefusal as exc:
            if exc.status != 404:
                raise

    async def guest_states(self) -> Mapping[str, GuestState]:
        """The hub's state of the device's guest links per work VM ID (ML-06, `GET /v1/device/guest-links`): the state,
        whether the VM's guest signed in, and the answer's `own_ask_max_s` (`own_ask_of`); empty while the hub has no
        such route (`404`). The hub decides the state and the bound; this only reads them. An answer whose `links` is
        no list, holds an entry outside its form (`guest_entry_valid`) or names one VM twice raises (`guest_links_of`),
        so the caller logs the read as failed
        (`guest_states_unread`) and asks for no link in that pass, never leaving a VM out silently."""
        try:
            answer = await self._env().hub.request("GET", GUEST_LINKS)
        except HubRefusal as exc:
            if exc.status == 404:
                return {}
            raise
        links = guest_links_of(answer)
        if links is None:
            raise HubTransportError("guest_links_invalid")
        own_ask, fault = own_ask_of(answer), own_ask_fault(answer)
        return {
            str(item["vm_id"]): GuestState(
                state=str(item["state"]),
                enrolled=item["enrolled"] is True,
                own_ask_max_s=own_ask,
                own_ask_fault=fault,
            )
            for item in links
        }

    async def key(self, wg_id: str) -> tuple[int, bytes] | None:
        from agent_runner.contexts.checkpoint import current_key  # noqa: PLC0415

        env = self._env()
        async with env.sessions.transaction() as conn:
            return await current_key(conn, env.sessions.storage_key, wg_id)


async def audit_alert(context: Any, target: str, alert: str, seconds: int) -> None:
    """An audit row `runner.alert` `{alert, value: <seconds>}` with target the work VM `target` (its ID), through the
    outbox to the hub; nothing before enrollment (no sessions service)."""
    from agent_runner.sessions.service import service_for  # noqa: PLC0415 - the service imports the extensions

    service = service_for(context)
    if service is None:
        return
    env = service.env
    row = {
        "action": "runner.alert",
        "result": "failed",
        "target_kind": "workvm",
        "target_id": target,
        "detail": {"alert": alert, "value": seconds},
    }
    async with env.transaction() as conn:
        await env.outbox.enqueue(conn, "audit", row)


class Alarm:
    """The alarm of a work VM that does not answer (HOT-45): an audit row `runner.alert` `{alert:
    "workvm_unresponsive", value: <seconds>}` with target the work VM (`audit_alert`)."""

    def __init__(self, context: Any) -> None:
        self.context = context

    async def __call__(self, vm: WorkVm, seconds: int) -> None:
        await audit_alert(self.context, vm.id, "workvm_unresponsive", seconds)


START_WAIT_ALERT = "workvm_start_wait"


class SlowStartAlarm:
    """The alarm of a start that waited longer than `manager.SLOW_QUEUE_SECONDS` in the queue (owner, 2026-12-03): an
    audit row `runner.alert` `{alert: "workvm_start_wait", value: <seconds>}` with target the work VM (`audit_alert`)
    - the release's operational check counts these rows after the restart."""

    def __init__(self, context: Any) -> None:
        self.context = context

    async def __call__(self, target: str, seconds: int, _held_back: str) -> None:
        await audit_alert(self.context, target, START_WAIT_ALERT, seconds)


class WaitSaid:
    """Hands the hub's word on the waiting start of an operation to the pipeline, which tells the session
    (`manager.Deps.wait_said`, `Pipeline.vm_wait`); without a pipeline nobody is told."""

    def __init__(self, context: Any) -> None:
        self.context = context

    def __call__(self, operation_id: str, said: str | None, end: float) -> None:
        from agent_runner.operations import pipeline  # noqa: PLC0415 - the pipeline imports the extension points

        found = pipeline.existing(self.context)
        if found is not None:
            found.vm_wait(operation_id, said, end)


class TestVmSaid:
    """Hands to the pipeline whether the VM of a test runs its command, which it reports to the hub
    (`testrun.TestRuns.report`, `Pipeline.test_vm`); without a pipeline nobody is told."""

    def __init__(self, context: Any) -> None:
        self.context = context

    async def __call__(self, operation_id: str, word: str) -> None:
        from agent_runner.operations import pipeline  # noqa: PLC0415 - the pipeline imports the extension points

        found = pipeline.existing(self.context)
        if found is not None:
            await found.test_vm(operation_id, word)


class DeviceName:
    """The name of this device in an organization for the texts of the work VM queue (`manager.Deps.device_name`): the
    label of its latest `device.profile`, read as `list_members` reads it (`projection.device_label`); None while it
    has none. Raises while the device is not enrolled or cannot read its store (the manager then says "this
    device")."""

    def __init__(self, context: Any) -> None:
        self.context = context

    async def __call__(self, org_id: str) -> str | None:
        from agent_runner.orgs.book import book_for  # noqa: PLC0415 - the book imports the session service
        from agent_runner.queries import common, projection  # noqa: PLC0415 - the reads import the extension points

        device_id = book_for(self.context).device_id
        async with common.store(self.context) as (conn, key):
            return await projection.device_label(conn, key, org_id, device_id)


def run_command(argv: Sequence[str], timeout: float) -> subprocess.CompletedProcess[str]:
    """`argv` through `agent_runner.spawner` (`posix_spawn`); a failure to run is a failed command."""
    try:
        return spawner.run(list(argv), capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return subprocess.CompletedProcess(list(argv), 1, "", "")


BOUNDARY_ALERT = "workvm_boundary"


class BoundaryAlarm:
    """The alarm of a boundary that does not hold (HOT-57): an audit row `runner.alert` `{alert: "workvm_boundary",
    value: <number of problems>}` with target kind `workvm_boundary` and as target the first problem code (for
    example `watcher_down`, `anchor_mismatch`), through the outbox to the hub; an operator sees it in the audit."""

    def __init__(self, context: Any) -> None:
        self.context = context

    async def __call__(self, problems: Sequence[str]) -> None:
        await device_alert(self.context, BOUNDARY_ALERT, problems[0] if problems else "unknown", len(problems))


async def device_alert(context: Any, alert: str, target: str, value: int) -> None:
    """An alarm of the device's work VMs as a whole (`BoundaryAlarm`, `VolumeAlarm`): the audit row `runner.alert`
    `{alert, value}` with target kind `alert` and target `target`, through the outbox to the hub; nothing before the
    session service exists."""
    from agent_runner.sessions.service import service_for  # noqa: PLC0415 - the service imports the extensions

    service = service_for(context)
    if service is None:
        return
    env = service.env
    row = {
        "action": "runner.alert",
        "result": "failed",
        "target_kind": alert,
        "target_id": target,
        "detail": {"alert": alert, "value": value},
    }
    async with env.transaction() as conn:
        await env.outbox.enqueue(conn, "audit", row)


async def _no_boundary_alarm(_problems: Sequence[str]) -> None:
    return None


def boundary_status(
    slots: Sequence[tuple[int, str, int]],
    run: Any = run_command,
    watcher_state: Callable[[], str | None] = firewall.read_state,
    uids: dict[str, int] | None = None,
) -> firewall.Status | None:
    """The device's boundary as the runner account sees it: the watcher's fresh state (`firewall.state_problem`, first
    problem) and the live filter against the rendered anchor (`firewall.check` through `sudo -n`); None when a slot's
    UID cannot be read or the anchor refuses it (fail-closed).

    `uids` keeps the slot accounts' UIDs between the checks of one `Boundary`: a UID found there is not read again with
    `id -u <account>`, a directory lookup each (every minute per slot before; on 2026-12-22 a production runner
    device's `opendirectoryd` answered none for 13 hours: each read would have run into its time limit, the check
    would have failed closed and the guard would have torn every work VM down). A check
    that finds a problem empties it, so the next one reads every UID afresh (an account `workvm install` made again)."""
    known = {} if uids is None else uids
    found: list[firewall.Slot] = []
    for index, account, port in slots:
        uid = known.get(account)  # read once: another check may empty the shared cache at any moment
        if uid is None:
            read = run(["/usr/bin/id", "-u", account], 10.0)
            if read.returncode != 0 or not read.stdout.strip().isdigit():
                return None
            uid = known[account] = int(read.stdout.strip())
        found.append(firewall.Slot(index=index, account=account, uid=uid, ssh_port=port))
    try:
        status = firewall.check(firewall.sudo_run(run), found, BANDWIDTH_MBIT)
    except RunnerError:  # a slot UID or port the anchor refuses: fail closed, never raise
        known.clear()
        return None
    if status.problems:
        known.clear()
    problem = firewall.state_problem(watcher_state())
    if problem is None:
        return status
    return dataclasses.replace(status, problems=(problem, *status.problems))


class Boundary:
    """The cached boundary check of the device (host filter and its watcher; egress through the device's Cloudflare
    client). Calling it answers whether a new work VM may start: everything holds (`ok`). `holds` answers whether the
    running ones may stay: `ok`, or only the watcher is missing (`watcher_down`) and for less than `WATCHER_GRACE`
    (HOT-57: the reload of `workvm install` must not tear down the work VMs of a device being updated; the anchor stays
    loaded without the watcher). While only the watcher is missing the check is repeated after `WATCHER_RECHECK`.
    When it stops holding the alarm goes up once: log line `runner.alert workvm_boundary problems=<codes>` and `alert`
    (`BoundaryAlarm`: audit row, in a task of its own, since the store may hang and no end of a VM waits for it);
    `runner.workvm boundary_restored` when it is `ok` again. `problems` keeps the codes of
    the last check (`unreadable`: no status could be read). With `anchor_mismatch` the line also names what deviates,
    `missing=<count>*<kind>,…` and `additional=…` (`-`: none; `firewall.Status`), without addresses, accounts or
    interface numbers. A listing of the rules cut off by a load of the filter is no failure: `firewall.check` reads it
    again before it answers."""

    def __init__(
        self,
        config: Any,
        slots: Sequence[tuple[int, str, int]],
        run: Any = run_command,
        *,
        watcher_state: Callable[[], str | None] = firewall.read_state,
        log: Callable[[str], None] = lambda _text: None,
        alert: Callable[[Sequence[str]], Any] = _no_boundary_alarm,
    ) -> None:
        self.config = config
        self.slots = slots
        self.run = run
        self.watcher_state = watcher_state
        self.log = log
        self.alert = alert
        self.checked_at = -BOUNDARY_TTL
        self.ok = False
        self.internet = False
        self.problems: tuple[str, ...] = ()
        self.deviation = ""
        """What deviates with `anchor_mismatch`, as the alarm's log line names it."""
        self.alerted = False
        self.raising: asyncio.Task[None] | None = None
        """The alarm on its way (`_raise`); kept here so it is not collected before it ended."""
        self.held = False
        self.down_since: float | None = None
        self.uids: dict[str, int] = {}
        """The slot accounts' UIDs from the last checks (`boundary_status`)."""

    async def __call__(self) -> bool:
        await self._refresh()
        return self.ok

    async def fresh(self) -> bool:
        """`ok` from a check begun after the call, never a cached answer (the proof of an update, `proof.prove`)."""
        self.checked_at = -math.inf
        return await self()

    async def holds(self) -> bool:
        """The running work VMs may stay (see the class)."""
        await self._refresh()
        return self.held

    async def _refresh(self) -> None:
        if self.config.workvm_slots_self:
            self.internet = self.ok = self.held = bool(self.config.test_mode)
            return
        ttl = WATCHER_RECHECK if self.down_since is not None else BOUNDARY_TTL
        if time.monotonic() - self.checked_at < ttl:
            return
        status = await asyncio.to_thread(boundary_status, self.slots, self.run, self.watcher_state, self.uids)
        self.problems = ("unreadable",) if status is None else status.problems
        self.deviation = ""
        if status is not None and "anchor_mismatch" in status.problems:
            missing, additional = (
                ",".join(kinds) or "-" for kinds in (status.anchor_missing, status.anchor_additional)
            )
            self.deviation = f" missing={missing} additional={additional}"
        self.ok, self.internet = not self.problems, status is not None and status.internet
        self.checked_at = now = time.monotonic()
        if self.problems == ("watcher_down",):
            self.down_since = now if self.down_since is None else self.down_since
        else:
            self.down_since = None
        self.held = self.ok or (self.down_since is not None and now - self.down_since < WATCHER_GRACE)
        self._alarm()

    def _alarm(self) -> None:
        if not self.held and not self.alerted:
            self.alerted = True
            self.log(f"runner.alert {BOUNDARY_ALERT} problems={','.join(self.problems)}{self.deviation}")
            self.raising = asyncio.create_task(self._raise(self.problems), name="workvm boundary alarm")
        elif self.ok and self.alerted:
            self.alerted = False
            self.log("runner.workvm boundary_restored")

    async def _raise(self, problems: Sequence[str]) -> None:
        try:
            await self.alert(problems)
        except Exception as error:  # the alarm is best effort; the log line of `_alarm` keeps it
            self.log(f"runner.workvm boundary_alert_failed error={type(error).__name__}")


def image_disk(image: str, images: Path | None = None) -> Path:
    return (IMAGES_DIR if images is None else images) / f"{image}.img"


def base_template(template: str, disk: Path, disk_gib: int | None = None) -> str:
    """The work template with the image location replaced by the exported disk of the image (no digest), and its
    `disk:` by `disk_gib` when given (`Bases.disk_gib`)."""
    lines, skip = [], False
    for line in template.splitlines():
        if line.startswith("images:"):
            lines += ["images:", f'- location: "{disk}"', "  arch: aarch64"]
            skip = True
            continue
        if skip and (line.startswith("-") or line.startswith("  ")):
            continue
        skip = False
        lines.append(f"disk: {disk_gib}GiB" if disk_gib is not None and line.startswith("disk:") else line)
    return "\n".join(lines) + "\n"


def smallest_disk_gib(vm_class: str) -> int:
    """The smallest disk of the table of the device's class (`contracts/vm/packages.json`, `vm_size`)."""
    return min(vm_size.disk_gib(cores, vm_class) for cores in vm_size.offered(vm_class))


class Bases:
    """Clone bases per slot (see the module docstring).

    `images` is the directory of the exported disks (`IMAGES_DIR`); None (self mode) clones the image instance itself.
    A missing exported disk ends the start with `workvm_image_missing` and the line
    `runner.workvm.base.failed slot=<n> path=<disk>` in `log`, before Lima is asked.

    A base has the disk `disk_gib`: the smallest disk of the device class's table, so every clone grows it
    to exactly the disk of its cores (rule E-84, ADR-1085 D3), but never less than the exported disk of the
    image - Lima creates no disk smaller than its source image ("specified size ... is smaller than the
    original image size"), and the image has the disk of its build VM (`images/workvm.yaml`). Its template is
    written for its creation alone and removed after it, so a VM leaves no file beside the exported disk; the one a
    crash of the daemon left goes at its next start (`clear_templates`).
    A caller holds the slot's base lock (`WorkVms._base_lock`), and a cancelled one leaves only once the deletion or
    the creation of its base ended (`lima.settled`).
    A base of a larger disk than that (made before) is deleted and created again: the start that
    asks holds the slot, so no other clone from this slot's base is in flight, and a clone made from it
    before is a copy of its own (`runner.workvm.base.replaced`). When the deletion fails the base stays and
    the clone keeps its larger disk (`WorkVms._clone_disk`, `runner.workvm.base.replace_failed`).
    """

    def __init__(
        self,
        command: SlotCommand,
        prefix: str,
        template: Path,
        images: Path | None = IMAGES_DIR,
        log: Callable[[str], None] = lambda _text: None,
        *,
        vm_class: str = vm_size.DEFAULT_CLASS,
    ) -> None:
        self.command = command
        self.prefix = prefix
        self.template = template
        self.images = images
        self.log = log
        self.vm_class = vm_class
        self.disks: dict[str, int] = {}
        """The disk of the base per image, once its exported disk was found: an exported image never changes under its
        name (it carries the image's source tag, `image.retire_superseded` removes it with the image)."""

    async def disk_gib(self, image: str) -> int:
        """The disk of a slot's base of `image` (class docstring); 0 in self mode (the image instance, read from Lima
        before every clone). The exported disk is a raw file: its size is the disk's size. Its `stat` runs in the
        runner's pool of file work (`bulkio.run`), never on the event loop or in its default pool, once per image
        (`disks`); without the exported disk (yet) nothing is kept."""
        if self.images is None:
            return 0
        found = self.disks.get(image)
        if found is not None:
            return found
        size = await bulkio.run(_file_size, image_disk(image, self.images))
        wanted = max(smallest_disk_gib(self.vm_class), math.ceil((size or 0) / GIB))
        if size is not None:
            self.disks[image] = wanted
        return wanted

    async def __call__(self, slot: int, image: str) -> str:
        if self.images is None:
            return image
        lima = self.command.lima(slot, self.prefix)
        name = lima.name(base_suffix(image))
        wanted = await self.disk_gib(image)
        found = await blocking(lima.get, name)  # before every clone: never in the default pool (`lima.blocking`)
        if found is not None and found.disk_bytes > wanted * GIB:
            try:
                await settled(lima.delete, name)
            except LimaError as error:
                self.log(f"runner.workvm.base.replace_failed slot={slot} code={error.code}")
            else:
                self.log(
                    f"runner.workvm.base.replaced slot={slot} from_gib={math.ceil(found.disk_bytes / GIB)}"
                    f" to_gib={wanted}"
                )
                found = None
        if found is None:
            disk = image_disk(image, self.images)
            if not await bulkio.run(disk.is_file):
                self.log(f"runner.workvm.base.failed slot={slot} path={disk}")
                raise WorkVmError("workvm_image_missing", image)
            path = self.images / f".{image}.{slot}.yaml"  # one per slot: another slot may create its base meanwhile
            await settled(self._create, lima, name, path, disk, wanted)
        return name

    def _create(self, lima: Lima, name: str, path: Path, disk: Path, wanted: int) -> None:
        """Create the base from its template `path`, readable for the slot account and gone once Lima ended; one call
        of the pool of `limactl` calls, so no cancelled caller parts the template from the creation that reads it."""
        try:
            path.write_text(base_template(self.template.read_text(encoding="utf-8"), disk, wanted), encoding="utf-8")
            path.chmod(0o644)
            lima.create(name, str(path))
        finally:
            path.unlink(missing_ok=True)

    async def clear_templates(self, slot: int) -> None:
        """Remove the templates of the slot's bases a crashed daemon left (class docstring); the caller holds the
        slot's base lock, so none of them is in use. Nothing in self mode."""
        if self.images is not None:
            await bulkio.run(_unlink_all, self.images, f".*.{slot}.yaml")


def _unlink_all(directory: Path, pattern: str) -> None:
    for path in directory.glob(pattern):
        path.unlink(missing_ok=True)


def _file_size(path: Path) -> int | None:
    """The size of the file, None when it cannot be read (missing)."""
    try:
        return path.stat().st_size
    except OSError:
        return None


def installed(slots: Sequence[tuple[int, str, int]]) -> bool:
    """The work VMs of this device are installed: the first slot account exists (`agent-runner workvm install`)."""
    return run_command(["/usr/bin/id", "-u", slots[0][1]], 10.0).returncode == 0


def _wrapper_text(path: str = accounts.WRAPPER_PATH) -> str:
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""


def installed_slots(
    slots: Sequence[tuple[int, str, int]], wrapper_text: Callable[[], str] = _wrapper_text
) -> list[tuple[int, str, int]]:
    """The slots whose account exists, from the first one on (HOT-45). The RAM decides how many there could be
    (`accounts.slot_count`), but only `agent-runner workvm install` (root) creates the accounts: a device installed with
    fewer (an older install, less RAM or a larger reserve then) offers those it has instead of failing its boundary
    check for an account that does not exist, and logs `slots_short` (run `workvm install` again to add the others).

    The accounts come from the UID table `workvm install` writes into the slot wrapper (`accounts.wrapper_accounts`),
    a file read with no directory lookup: on 2026-12-22 a production runner device's directory service answered no
    lookup for 13 hours, and each `id -u <account>` of the daemon's start ran into its 10 s limit. Only beside a wrapper
    of an older installation (no table) is each account asked with `id -u`, a subprocess bounded to 10 s."""
    named = accounts.wrapper_accounts(wrapper_text())
    found: list[tuple[int, str, int]] = []
    for slot in slots:
        if not (slot[1] in named if named is not None else installed([slot])):
            break
        found.append(slot)
    return found


def _anchor_text(path: str = firewall.ANCHOR_PATH) -> str:
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""


def _account_of(uid: int, run: Any = run_command) -> str | None:
    """The name of the account `uid`, asked with `id -un <uid>` in a subprocess bounded to 10 s, never in the runner's
    own process (a lookup there has no time limit, 2026-12-22); None when it is unknown or no answer came in time."""
    done = run(["/usr/bin/id", "-un", str(uid)], 10.0)
    name = done.stdout.strip()
    return name if done.returncode == 0 and name else None


def retired_slots(
    prefix: str,
    count: int,
    port_base: int,
    anchor_text: Callable[[], str] = _anchor_text,
    account_of: Callable[[int], str | None] = _account_of,
) -> frozenset[int]:
    """The slots beyond `count` that `workvm install` retired (HOT-57): their account's UID is blocked entirely by the
    anchor file it wrote (`firewall.retired_uids`). Unknown (no file, an unknown UID): not retired."""
    index_of = {account: index for index, account, _ in accounts.slot_accounts(prefix, firewall.MAX_SLOTS, port_base)}
    found = set()
    for uid in firewall.retired_uids(anchor_text()):
        index = index_of.get(account_of(uid) or "")
        if index is not None and index >= count:
            found.add(index)
    return frozenset(found)


def _logger(context: Any) -> Any:
    def line(text: str) -> None:
        context.log.write(text + "\n")
        context.log.flush()

    return line


def default_template() -> Path:
    return Path(__file__).resolve().parents[3] / "images" / "workvm.yaml"


VOLUME_ALERT = "workvm_volume"


class VolumeAlarm:
    """The alarm of a volume of the slot homes that is not at its mount point: an audit row `runner.alert` `{alert:
    "workvm_volume", value: 1}` with target kind `workvm_volume` and as target the problem (`missing`, `not_mounted`,
    `unreadable`), through the outbox to the hub; an operator sees it in the audit."""

    def __init__(self, context: Any) -> None:
        self.context = context

    async def __call__(self, problem: str) -> None:
        await device_alert(self.context, VOLUME_ALERT, problem, 1)


async def _no_volume_alarm(_problem: str) -> None:
    return None


class VolumeCheck:
    """The cached check that the volume of the slot homes hangs at its mount point (HOT-25), asked by every start and
    by the daemon task every round (`WorkVms.volume_pass`). A volume that does not is mounted back (`volume.
    keep_in_place`): log line `runner.workvm volume_remounted mountpoint=<path>` or `runner.workvm
    volume_remount_failed mountpoint=<where it hangs|->` (a device installed before the rule: run `workvm install`).
    While it stays away the alarm goes up once: log line `runner.alert workvm_volume problem=<missing|not_mounted|
    unreadable> mountpoint=<where it hangs|->` and `alert` (`VolumeAlarm`: audit row); `runner.workvm volume_restored`
    once it is back. Meanwhile the check and the remount are repeated every `retry` seconds (`manager.VOLUME_POLL`, the
    interval a start waits in) instead of `ttl`, and a failed remount is logged once per absence. One look at a time
    (`lock`): starts waiting for the volume and the daemon round never mount it twice at once.

    The cached answer (`__call__`, at most `ttl` old) serves the starts and the holds of the passes; `fresh` always
    looks (a look begun before the call does not count): the daemon round (`WorkVms.volume_pass`) and every deletion
    decided because an instance or a job list is absent (`WorkVms.volume_gone`) - a cached "in place" may be up to
    `ttl` old, and in that time Lima lists no instance and every VM would look gone (review of HOT-25). A look that
    finds the volume away, also one that then mounts it back, records when (`away_at`): a fresh look that mounted it
    back answers "in place", yet a listing taken before it lacked every instance, so `WorkVms.volume_gone` holds every
    deletion whose evidence was gathered since then."""

    def __init__(
        self,
        self_mode: bool,
        run: Any = volume.run_command,
        ttl: float = VOLUME_TTL,
        *,
        retry: float = VOLUME_POLL,
        log: Callable[[str], None] = lambda _text: None,
        alert: Callable[[str], Any] = _no_volume_alarm,
    ) -> None:
        self.self_mode = self_mode
        self.run = run
        self.ttl = ttl
        self.retry = retry
        self.log = log
        self.alert = alert
        self.checked_at = -ttl
        self.looked_from = -ttl
        """When the last look that returned began (a look that raised leaves it as it was): a fresh look counts only
        when it began after the caller asked."""
        self.away_at = -math.inf
        """When a look last found the volume away (`time.monotonic` at its end), also one that mounted it back."""
        self.ok = False
        self.alerted = False
        self.lock = asyncio.Lock()

    def _due(self) -> bool:
        ttl = self.ttl if self.ok else min(self.ttl, self.retry)
        return time.monotonic() - self.checked_at >= ttl

    async def __call__(self) -> bool:
        """The cached answer, looked at again once it is due."""
        return await self._answer(asked=None)

    async def fresh(self) -> bool:
        """A look begun after this call: never the cached answer."""
        return await self._answer(asked=time.monotonic())

    def last_away(self) -> float:
        """When a look last found the volume away (`away_at`; `Deps.volume_away_at`)."""
        return self.away_at

    def _stale(self, asked: float | None) -> bool:
        return self._due() if asked is None else self.looked_from < asked

    async def _answer(self, *, asked: float | None) -> bool:
        if self.self_mode:
            return True
        if self._stale(asked):
            async with self.lock:
                if self._stale(asked):  # a concurrent caller may have looked (and mounted) while this one waited
                    begun = time.monotonic()
                    placed = await asyncio.to_thread(volume.keep_in_place, self.run)
                    # only a look that returned counts: one that raised leaves a fresh caller to look again
                    self.looked_from = begun
                    self.checked_at = time.monotonic()
                    if not placed.ok or placed.remount is not None:  # away during the look, mounted back or not
                        self.away_at = self.checked_at
                    self.ok = placed.ok
                    await self._report(placed)
        return self.ok

    async def _report(self, placed: volume.Placed) -> None:
        where = placed.mountpoint or "-"
        if placed.remount == "remounted" or (placed.remount is not None and not self.alerted):
            self.log(f"runner.workvm volume_{placed.remount} mountpoint={where}")
        if not placed.ok and not self.alerted:
            self.alerted = True
            self.log(f"runner.alert {VOLUME_ALERT} problem={placed.problem} mountpoint={where}")
            try:
                await self.alert(str(placed.problem))
            except Exception as error:  # the alarm is best effort; the log line above keeps it
                self.log(f"runner.workvm volume_alert_failed error={type(error).__name__}")
        elif placed.ok and self.alerted:
            self.alerted = False
            self.log("runner.workvm volume_restored")


GIB_BYTES = 1024**3


def volume_bytes(path: str, usage: Callable[[str], Any] = shutil.disk_usage) -> tuple[int, int] | None:
    """`(total, free)` bytes of the volume holding `path`, None when it cannot be read."""
    try:
        found = usage(path)
    except OSError:
        return None
    return int(found.total), int(found.free)


def work_volume_limited(container: tuple[int, int] | None, work: tuple[int, int] | None) -> bool:
    """The work volume has a limit of its own (a legacy APFS quota, #1855): it is a volume whose size is below that of
    the container the VMs share. An APFS volume without a quota reports the container's size."""
    return container is not None and work is not None and work[0] < container[0]


def disk_measured_of(
    db: Any,
    home: Callable[[], str],
    work_home: Callable[[int], str | None],
    *,
    work_root: str = accounts.HOME_ROOT,
    allocated: Callable[[str, str], int | None] | None = None,
    usage: Callable[[str], Any] = shutil.disk_usage,
    mounted: Callable[[str], bool] = os.path.ismount,
    in_flight: Callable[[], int] = lambda: 0,
    slot_allocated: Callable[[int, Sequence[str]], Mapping[str, int | None]] | None = None,
    base_of: Callable[[str], str | None] = lambda _image: None,
) -> Callable[[int], Awaitable[diskfit.Figures | None]]:
    """`Deps.disk_measured` of the device (`agent_runner.vm.diskfit`, #1855): the free bytes of the container of the
    session VMs' Lima home `home()` and, while it has a limit of its own, of the work volume at `work_root`; and every
    VM disk that is not deleted with its nominal size and its allocated blocks - the session VMs in the container, the
    work VMs and the pool entries (each with the disk its clone really got, `Pooled.disk_gib`, else `pool_gib`) in
    their slot's Lima home `work_home(slot)` (None: the
    runner's own home in self mode), on the work volume when that is where their homes lie; and the session VMs' disk
    in flight without a row (`in_flight`, `Admission.disk_in_flight`). Measured only; the hub computes the room (rule
    E-76).

    Each disk counts its nominal size less what it provably wrote on its own - its allocated blocks less those of the
    base it was cloned from, which bound what it shares (`diskfit.Disk.shared_bytes`) - so a written block counts once
    (review 1 of #1855): a session VM beside its golden, a work VM or pool entry beside its slot's clone base of its
    image (`base_of`, the base's Lima name). A slot home is the slot account's (0700): `slot_allocated(slot, names)`
    answers the allocated bytes of those instance directories as the slot's wrapper last reported them
    (`SlotAllocations`: a read of what the daemon task `workvm_disk` measured, never a process, since this runs also
    under the device's lock); without it (self mode) they are measured in `work_home(slot)`. Whatever is unknown counts
    in full."""
    measure = allocated or (lambda lima_home_dir, name: allocated_bytes_of(Path(lima_home_dir) / name))

    def read(
        pool_gib: int,
        vms: list[dict[str, Any]],
        goldens: dict[str, str],
        works: list[dict[str, Any]],
        pool: list[Any],
    ) -> diskfit.Figures | None:
        container = volume_bytes(home(), usage)
        work = volume_bytes(work_root, usage) if mounted(work_root) else None
        limited = work_volume_limited(container, work)
        # the session VMs that are not stopped (a stopped one cannot grow; its restart books its disk as in flight),
        # each less what it provably wrote on its own beside its golden: a written block counts once
        disks = diskfit.session_disks(vms, goldens, lambda name: measure(home(), name), GIB_BYTES)
        # the session VMs' disk in flight that no row shows yet (a clone, a restart): a transient reservation
        disks.append(diskfit.Disk(in_flight() * GIB_BYTES, None, work_volume=False))
        # the work VMs - also a stopped one, whose resume is judged by nobody else (`_resume_queued`), so what it
        # may still take stays reserved for it - and the pool entries, each beside its slot's base of its image
        by_slot: dict[int, list[tuple[str, int, str | None, bool]]] = {}
        for slot, name, gib, of_image, boots in [
            *(
                (int(w["slot"]), str(w["lima_name"]), int(w["disk_gib"]), w.get("image"), w["state"] == "starting")
                for w in works
            ),
            # a pool entry with the disk its clone really got (#1858: one of an older, larger base keeps it), as
            # `records.disk_in_use` books it; `pool_gib` only for an entry made before the runner recorded it
            *(
                (
                    entry.slot,
                    entry.lima_name,
                    pool_gib if entry.disk_gib is None else int(entry.disk_gib),
                    entry.image,
                    entry.state == "starting",
                )
                for entry in pool
            ),
        ]:
            base = None if of_image is None else base_of(str(of_image))
            by_slot.setdefault(slot, []).append((name, gib, base, boots))
        # the VMs being started, whose blocks the free space does not show yet (`diskfit.Figures.room_mib`)
        starting: list[tuple[int, bool]] = [(in_flight(), False)]
        for slot, entries in by_slot.items():
            where = work_home(slot)
            on_work = where is not None and where.startswith(work_root + "/")
            # each instance and base once, in the order the rows came (a slot's call names them all at once)
            names = list(
                dict.fromkeys([*(name for name, _, _, _ in entries), *(b for _, _, b, _ in entries if b is not None)])
            )
            if slot_allocated is not None:
                found = dict(slot_allocated(slot, names))
            else:
                found = {name: None if where is None else measure(where, name) for name in names}
            for name, gib, base, boots in entries:
                if boots:
                    starting.append((diskfit.start_gib(gib), on_work))
                shared = None if base is None else found.get(base)
                disks.append(diskfit.Disk(gib * GIB_BYTES, found.get(name), on_work, shared, name))
        # the container's size from the same read (FREE-FIGURE.md): the whole of the hub's disk share, measured only
        return diskfit.figures(
            None if container is None else container[1],
            work[1] if limited and work is not None else None,
            disks,
            None if container is None else container[0],
            starting,
        )

    async def disk_measured_now(pool_gib: int) -> diskfit.Figures | None:
        vms = await vm_records.disks(db)
        goldens = await vm_records.golden_names(db)
        works = await records.disks(db)
        pool = await records.pool(db)
        return await asyncio.to_thread(read, pool_gib, vms, goldens, works, pool)

    return disk_measured_now


def held_bytes_of(
    work_home: Callable[[int], str | None],
    *,
    slot_allocated: Callable[[int, Sequence[str]], Mapping[str, int | None]] | None = None,
) -> Callable[[Sequence[WorkVm]], Awaitable[dict[str, int | None]]]:
    """`Deps.allocated` of the device (ADR-5898): per work VM ID the bytes its disk holds now, None where they are not
    known. Read like the disks of `disk_measured_of`: as the slot's wrapper last answered them (`slot_allocated`), and
    in self mode measured in the slot's Lima home `work_home(slot)`."""

    def read(vms: Sequence[WorkVm]) -> dict[str, int | None]:
        found: dict[str, int | None] = {}
        for vm in vms:
            if slot_allocated is not None:
                found[vm.id] = slot_allocated(vm.slot, [vm.lima_name]).get(vm.lima_name)
            else:
                where = work_home(vm.slot)
                found[vm.id] = None if where is None else allocated_bytes_of(Path(where) / vm.lima_name)
        return found

    async def held(vms: Sequence[WorkVm]) -> dict[str, int | None]:
        return await asyncio.to_thread(read, vms)

    return held


def checkpointed_of(db: Any) -> Callable[[Sequence[str], datetime | None], Awaitable[bool]]:
    """`Deps.checkpointed`: nothing holds the newest checkpoint of any of the sessions (`checkpoint_holds` of
    `contexts.store`), and with `since` each was taken after it (`saved_since`)."""

    async def checkpointed(session_ids: Sequence[str], since: datetime | None) -> bool:
        async with db.connection() as conn:
            holds = await context_store.checkpoint_holds(conn, list(session_ids))
            saved = since is None or await context_store.saved_since(conn, list(session_ids), since)
        return saved and all(reason is None for reason in holds.values())

    return checkpointed


ALLOCATED_TTL_S = 30.0
"""How old an answer of a slot's wrapper may be before `SlotAllocations.refresh` asks again. A running disk only grows,
so an older answer deducts less and counts more growth - the safe side; a disk that gave blocks back (a trim in the
guest) is read again within this time and one refresh interval (`tasks.DISK_INTERVAL`)."""


@dataclass
class SlotAllocations:
    """`slot_allocated` of `disk_measured_of` with slot accounts (review 1 of #1855): the allocated bytes of instance
    directories as the slot's wrapper last answered them (`SlotCommand.allocated`).

    Reading (`__call__`) never starts a process: the figures are asked also under the device's one admission lock
    (`WorkVms._disk_fits`, `Pool.disk_room_mib` through `VmEnv.figures`, both inside `slot_lock`), where a `sudo` and a
    `du` per slot would hold every start of the device. It answers the last known value - None for a name never
    answered, which counts in full - and notes the name as wanted. `refresh` asks the wrappers for the wanted names
    whose answer is older than `ttl`, outside every lock: the daemon task `workvm_disk` runs it every
    `tasks.DISK_INTERVAL` seconds, each slot's call in a thread of its own pool. A name nobody asked for in ten times
    `ttl` is forgotten. Both run in threads (`asyncio.to_thread`): `lock` guards the two dictionaries, never a
    process."""

    command: SlotCommand
    ttl: float = ALLOCATED_TTL_S
    clock: Callable[[], float] = time.monotonic
    seen: dict[tuple[int, str], tuple[float, int | None]] = field(default_factory=dict)
    wanted: dict[tuple[int, str], float] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def __call__(self, slot: int, names: Sequence[str]) -> dict[str, int | None]:
        now = self.clock()
        with self.lock:
            for name in names:
                self.wanted[(slot, name)] = now
            return {name: self.seen.get((slot, name), (0.0, None))[1] for name in names}

    def refresh(self) -> int:
        """Ask the wrappers for every wanted name whose answer is older than `ttl` (class docstring); the number of
        slots asked."""
        now = self.clock()
        with self.lock:
            for key in [key for key, at in self.wanted.items() if now - at > 10 * self.ttl]:
                del self.wanted[key]
                self.seen.pop(key, None)  # a VM that is gone
            due: dict[int, list[str]] = {}
            for slot, name in self.wanted:
                answered = self.seen.get((slot, name))
                if answered is None or now - answered[0] >= self.ttl:
                    due.setdefault(slot, []).append(name)
        for slot, names in due.items():
            answers = self.command.allocated(slot, names)  # no lock held: a slow wrapper holds nobody
            with self.lock:
                at = self.clock()
                for name, value in answers.items():
                    self.seen[(slot, name)] = (at, value)
        return len(due)


VM_PROCESS = "com.apple.Virtua"
"""The start of the name of the process that holds a VM's memory (`com.apple.Virtualization.VirtualMachine`): the kernel
keeps 16 characters of a name, and which form `pgrep -l` prints is not verified on a device."""


def _vm_pid(text: str) -> int:
    """The one VM process in `pgrep -l` output (`<pid> <name>` per line); none or several is no answer."""
    named = [line.strip().partition(" ") for line in text.splitlines()]
    found = [pid for pid, _, name in named if name.strip().startswith(VM_PROCESS)]
    if len(found) != 1 or not found[0].isdigit():
        raise ProbeError("pgrep")
    return int(found[0])


def footprints_of(
    slot_accounts: Sequence[str], tools: Tools | None = None, wrapper_text: Callable[[], str] = _wrapper_text
) -> Callable[[Sequence[int]], Awaitable[dict[int, int]]]:
    """`Deps.footprints_mib` with slot accounts: the physical footprint of the VM process each slot account runs, from
    the process table (`pgrep`) and `top` of the host, so no guest has a say in it. `metrics.vm` finds the process
    through the disk file, which the runner may not see in a slot account's home. That both commands show the processes
    of another account to the runner is assumed for macOS, not verified on a device. `pgrep` gets the numeric UID of the
    table in the slot wrapper (`installed_slots`), never a name, which it would ask the directory service for (E-96). A
    slot without a UID there, without exactly one VM process or without a footprint, and every slot in self mode, is
    left out."""
    host = tools or Tools()

    async def footprints(slots: Sequence[int]) -> dict[int, int]:
        from agent_runner.metrics.vm import top_argv  # noqa: PLC0415 - the monitoring imports the VM area

        uids = accounts.wrapper_accounts(await host.blocking(wrapper_text)) or {}  # a file: never on the event loop
        pids: dict[int, int] = {}
        for slot in slots:
            uid = uids.get(slot_accounts[slot]) if slot < len(slot_accounts) else None
            pid = None if uid is None else await probe(host, (PGREP, "-l", "-u", str(uid)), _vm_pid)
            if pid is not None:
                pids[slot] = pid
        found = (await probe(host, top_argv(list(pids.values())), parse_top_mem) if pids else None) or {}
        return {slot: found[pid] // MIB for slot, pid in pids.items() if pid in found}

    return footprints


def slot_lima_homes(slots: Sequence[Any], home: Callable[[], str], *, self_mode: bool) -> Callable[[int], str | None]:
    """The Lima home of a slot's work VMs: `<HOME_ROOT>/<account>/lima` of the slot account on the work volume
    (`accounts.slot_home`), the runner's own Lima home `home()` in self mode; None for a slot that is not installed."""
    accounts_of = {int(slot[0]): str(slot[1]) for slot in slots}

    def lima_home_of(slot: int) -> str | None:
        if self_mode:
            return home()
        account = accounts_of.get(slot)
        return None if account is None else f"{accounts.HOME_ROOT}/{account}/lima"

    return lima_home_of


def base_names(prefix: str, *, self_mode: bool) -> Callable[[str], str]:
    """The Lima name of a slot's clone base of an image (`Bases`): `<prefix>wbase-<hash>` in a slot account's home,
    the image instance itself in self mode."""

    def base_of(image: str) -> str:
        return image if self_mode else prefix + base_suffix(image)

    return base_of


def allocated_bytes_of(path: Path) -> int | None:
    """The allocated bytes below an instance directory (`vm.capacity.allocated_bytes`), None when unreadable."""
    return allocated_bytes(path)


async def agent_pool_gib(context: Any) -> int:
    """`Deps.agent_pool_gib`: the disk of the ready agent pool VMs of this daemon (`vm.pool.Pool.ready_disk_gib`)."""
    from agent_runner.vm.tasks import manager_for  # noqa: PLC0415 - the VM area builds its manager on first use

    return await manager_for(context).pool.ready_disk_gib()


async def claim_agent_pool(context: Any) -> Callable[[], Awaitable[None]] | None:
    """`Deps.claim_agent_pool`: claim one ready agent pool VM of this daemon on the hub's order
    (`vm.pool.Pool.claim_ready`; the caller holds the slot lock, the device's one admission lock)."""
    from agent_runner.vm.tasks import manager_for  # noqa: PLC0415 - the VM area builds its manager on first use

    return await manager_for(context).pool.claim_ready()


async def room_mib(db: Any, config: Any, device_admission: admission.Admission, *, settled: bool) -> int:
    """The RAM a new VM may take now (ADR-364), negative when the host is short: the memory the host really has free
    beyond its base need, less the VMs of every kind still booting (`Admission.settling_mib`) and the pool entries that
    boot (`records.settling_mib`; `vm.capacity.compute`, ADR-364 addendum of 2026-12-15; without a measurement the
    bounded promise of the VMs of every kind counts), less a workgroup VM admitted and in flight
    (`Deps.free_memory_mib`). `settled`: without the VMs still booting - the figure of the pressure pass
    (`Deps.real_free_memory_mib`, `WorkVms.pressure_pass`), which stops idle VMs only while the memory really free is
    under the reserve."""
    live = await records.live(db, *records.MEMORY_STATES)
    pooled = await records.pool(db)
    settling = 0
    if not settled:
        # a settling entry counts while its VM holds memory: the work VMs here, the workgroup VMs of the VM area
        workgroup = {row.id for row in await vm_records.live(db, *VM_SLOT_STATES)}
        alive = records.memory_keys(live, pooled) | workgroup
        settling = records.settling_mib(pooled) + device_admission.settling_mib(alive)
    found = compute(
        physical_mib=int(physical_memory_mib()),
        reserve_mib=config.memory_reserve_mib,
        vm_memory_mib=config.vm_pool_memory_mib,
        vms=await vm_records.slot_rows(db),
        other=Usage(vms=len(live) + len(pooled), memory_mib=await records.memory_in_use(db), settling_mib=settling),
        measured_used_mib=await asyncio.to_thread(measured_used_mib),
    )
    return found.balance_mib - device_admission.pending()


def run_max_cpus(config: Any) -> int:
    """The cores of the largest VM of a `test.run` or a CI check on this device (ADR-2054 as corrected since): the
    largest size of the table of its class whose cores the machine physically has and whose RAM fits beside the host's
    base need, at least the smallest size; less only where a person limited this one device
    (`Config.workvm_run_limit`), never for the hub's default. What is free now is the admission's (`WorkVms._fits`)."""
    cores = os.cpu_count() or 1
    room = int(physical_memory_mib()) - host_reserve_mib(config.memory_reserve_mib)
    fitting = [
        cpus
        for cpus in vm_size.offered(config.vm_class)
        if cpus <= cores and vm_footprint_mib(vm_size.memory_mib(cpus, config.vm_class)) <= room
    ]
    physical = max(fitting, default=vm_size.MIN_CPUS)
    limit = config.workvm_run_limit
    return physical if limit is None else min(physical, limit)


def kept_files(context: Any, workvms: WorkVms) -> runkeep.Folder | None:
    """The device's files that outlive a restart of the runner (`runkeep`), where the CI area keeps its checks too."""
    return runs_of(context, workvms).keep


def workvms_for(context: Any) -> WorkVms | None:
    """The daemon's work VMs; None on a device without slots or before enrollment."""
    found = existing(context)
    if found is not None:
        return found
    config = context.config
    if getattr(context, ABSENT_ATTRIBUTE, False) or getattr(config, "container_host", False):
        return None  # the central executor's Linux host has no work, login or CI VM (ADR-538 sections 1 and 2)
    count = accounts.slot_count(physical_memory_mib(), config.memory_reserve_mib)
    slots = accounts.slot_accounts(config.vm_prefix, count, config.workvm_ssh_port_base)
    if not config.workvm_slots_self:
        slots = installed_slots(slots)
        if not slots:
            setattr(context, ABSENT_ATTRIBUTE, True)  # not installed: no work VMs until the next start
            return None
        if len(slots) < count:
            _logger(context)(f"runner.workvm slots_short installed={len(slots)} possible={count}")
            count = len(slots)
    from agent_runner.sessions.service import service_for  # noqa: PLC0415 - the service imports the extension points

    service = service_for(context)
    if service is None:
        return None
    command = SlotCommand(() if config.workvm_slots_self else tuple(account for _, account, _ in slots))
    db = service.env.db
    wall = service.env.wall
    device_admission = admission.of(context)

    # `Deps.free_memory_mib` with the VMs still booting, `Deps.real_free_memory_mib` without them (`room_mib`)
    free_memory_mib = functools.partial(room_mib, db, config, device_admission, settled=False)
    real_free_memory_mib = functools.partial(room_mib, db, config, device_admission, settled=True)

    shell_log = _logger(context)

    placed = PlacedSource(
        db=db,
        storage_key=lambda: service.env.storage_key,
        post=HubLink(context).post,
        party=functools.partial(_placed_party, context),
        log=shell_log,
        announced=functools.partial(_work_placed_announced, context),
        ask=HubLink(context).start_request,
        names_scope=lambda: work_cap.names_scope(service.env.desired),
    )

    def shell_for(vm: WorkVm) -> VmShell | PlacedShell:
        if vm.remote_placement is not None:  # on another device: its calls go there (ML-18)
            return placed.shell(vm)
        return VmShell(command, vm.slot, vm.lima_name, log=shell_log)

    settings = Settings(
        slots=count,
        max_cpus=config.workvm_max_cpus,
        run_max_cpus=run_max_cpus(config),
        idle_seconds=config.workvm_idle_seconds,
        queue_seconds=config.workvm_queue_seconds,
        ssh_port_base=config.workvm_ssh_port_base,
        test_mode=config.test_mode,
        pool_size=config.workvm_pool_size,
        vm_class=config.vm_class,
        retired=frozenset()
        if config.workvm_slots_self
        else retired_slots(config.vm_prefix, count, config.workvm_ssh_port_base),
    )

    async def emit(identity: Identity, kind: str, body: Mapping[str, Any]) -> None:
        local = LocalSession(
            id=identity.session_id,
            task_id=identity.task_id,
            org_id=identity.org_id,
            wg_id=identity.wg_id,
            vm_id=None,
            parent_id=None,
            depth=0,
            state="working",
            claude_session_id=None,
            model_access=None,
            model_id=None,
            owner_id=None,
            created_at=datetime.fromtimestamp(0, UTC),
            ready_at=None,
            ended_at=None,
        )
        async with service.env.transaction() as conn:
            await session_event(conn, service.env.outbox, local, kind=kind, body=body, ts=service.env.at())

    async def report_memory(body: dict[str, Any]) -> None:
        """The memory timeline of an ended job as the outbox item `job_memory` (JOB-TIMELINE)."""
        async with service.env.transaction() as conn:
            await service.env.outbox.enqueue(conn, "job_memory", body)

    async def audit(row: Mapping[str, Any]) -> None:
        """One runner audit row through the outbox (`vault.ssh`, ADR-904 stage S1d)."""
        async with service.env.transaction() as conn:
            await service.env.outbox.enqueue(conn, "audit", dict(row))

    async def spawn(vm: WorkVm, argv: Sequence[str]) -> Any:
        """A long-lived process in the VM (the relay of a job's SSH agent socket, ADR-904 stage S1d)."""
        return await spawn_process(shell_for(vm), argv)

    boundary = Boundary(config, slots, log=_logger(context), alert=BoundaryAlarm(context))
    volume_check = VolumeCheck(config.workvm_slots_self, log=_logger(context), alert=VolumeAlarm(context))
    # the slots' allocated bytes: read under the device's lock from what the daemon task `workvm_disk` measured
    allocations = None if config.workvm_slots_self else SlotAllocations(command)

    async def refresh_disk() -> int:
        return 0 if allocations is None else await asyncio.to_thread(allocations.refresh)

    bases = Bases(
        command,
        config.vm_prefix,
        config.workvm_template or default_template(),
        None if config.workvm_slots_self else IMAGES_DIR,
        _logger(context),
        vm_class=config.vm_class,
    )
    deps = Deps(
        start_request=HubLink(context).start_request,
        placed=placed,
        asks_elsewhere=functools.partial(_work_placed_announced, context),
        guest_links=lambda: guest_links_named(service.env.desired),
        guest_links_unreadable=lambda: guest_links_unreadable(service.env.desired),
        guest_link=HubLink(context).guest_link,
        guest_end=HubLink(context).guest_end,
        guest_states=HubLink(context).guest_states,
        db=db,
        settings=settings,
        now=lambda: datetime.fromtimestamp(wall(), UTC),
        lima_for=lambda slot: command.lima(slot, config.vm_prefix),
        shell_for=shell_for,
        base_for=bases,
        base_disk_gib=bases.disk_gib,
        clear_templates=bases.clear_templates,
        boundary_ok=boundary,
        boundary_holds=boundary.holds,
        boundary_look=boundary.fresh,
        free_memory_mib=free_memory_mib,
        real_free_memory_mib=real_free_memory_mib,
        # the workgroup VMs' disk in flight counts as well (`Admission.disk_in_flight`: reads `pending_disk`, which the
        # VM manager sets later, at each call)
        disk_measured=disk_measured_of(
            db,
            lambda: str(lima_home(context.host.env)),
            slot_lima_homes(slots, lambda: str(lima_home(context.host.env)), self_mode=config.workvm_slots_self),
            in_flight=device_admission.disk_in_flight,
            slot_allocated=allocations,
            base_of=base_names(config.vm_prefix, self_mode=config.workvm_slots_self),
        ),
        footprints_mib=footprints_of(command.accounts),
        allocated=held_bytes_of(
            slot_lima_homes(slots, lambda: str(lima_home(context.host.env)), self_mode=config.workvm_slots_self),
            slot_allocated=allocations,
        ),
        refresh_disk=refresh_disk,
        agent_pool_gib=functools.partial(agent_pool_gib, context),
        claim_agent_pool=functools.partial(claim_agent_pool, context),
        admission=device_admission,
        log=_logger(context),
        emit=emit,
        sleep=context.host.sleep,
        scratch=config.home / "tmp",
        exhausted=lambda org_id: (
            service.env.device_kind == "platform" and billing_state.exhausted(service.env.desired, org_id)
        ),
        report_memory=report_memory,
        hub_lease=lambda: lease.held(runtime_client(context), service.env.desired),
        default_cpus=lambda: vm_size.default_cpus(service.env.desired),
        test_rule=lambda: test_rule.of(service.env.desired),
        warm_pool=lambda: warm_pool_named(service.env.desired),
        warm_pool_unreadable=lambda: warm_pool_unreadable(service.env.desired),
        work_max_cpus=lambda: work_cap.of(service.env.desired),
        reports_purpose=lambda: work_cap.reports_purpose(service.env.desired),
        reports_assignment=lambda: work_cap.reports_assignment(service.env.desired),
        reports_job_disk=lambda: work_cap.reports_job_disk(service.env.desired),
        names_scope=lambda: work_cap.names_scope(service.env.desired),
        run_lifetime=lambda: lifetime.of(service.env.desired),
        run_files=lambda: resultfiles.of(service.env.desired),
        volume_ok=volume_check,
        volume_look=volume_check.fresh,
        volume_away_at=volume_check.last_away,
        alert=Alarm(context),
        image_tag=image.own_tag(config.workvm_template or default_template()),
        review_facts=functools.partial(review_records.read, context),
        slow_start=SlowStartAlarm(context),
        wait_said=WaitSaid(context),
        moves=moves_of(context),
        device_name=DeviceName(context),
        spawn=spawn,
        audit=audit,
        port_free=manager_port_free,
        checkpointed=checkpointed_of(db),
    )
    return install(context, WorkVms(deps))


def runtime_client(context: Any) -> HubClient | None:
    """The daemon's hub client (None while the device is not enrolled)."""
    from agent_runner.sync.runtime import runtime  # noqa: PLC0415 - the sync runtime imports every area's hooks

    found = runtime(context)
    return None if found is None else found.client
