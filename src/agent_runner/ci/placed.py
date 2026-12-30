"""A CI check on any device with room (ML-20 of docs/platform/runner-host-inventory.md, ADR-2020 D-2020-14, ADR-1774
V6; the hub's side: `agent_hub.ciplace`).

The owner's decision of 2026-12-22 (E-78 point 6): it must not matter on which device a VM runs. A CI check whose
controller's device has no room for its VM is not bound to that device: the hub places it on an eligible device of the
pull request's workgroup with room, and that device runs it.

**The source** (the controller's device, `Placer`, used by `agent_runner.ci.area.Area`): while the hub names
`ci_place` true in the device state (only while the switch `ci_check_anywhere` is on; `ci_placements` alone is no such
signal, the hub also sends it while the switch is off and placements on the device are open, and that list is the
target's, below), the area's `capacity` asks the hub whether another
device has room (`room`) when its own device has none, and answers `elsewhere`; the controller then names the head's
short-lived download link (`agent_runner.ci.github.AppGitHub.archive_url`) with its `check`, and the area hands the
check to the hub (`place`) instead of waiting. The order - the head, the check, the owner and the link - is sealed under
the workgroup key; the hub stores ciphertext only. The hub stores the request (`requested`) and its job places it
outside the request; the area follows it (`poll`), maps it onto its own record of the check, so `result`, `cancel` and
`report` answer the controller exactly as for a check of its own device, and opens the result. The device keeps no
deadline of its own for a request (E-76, Review 2 defect 1): the hub ends one it could not place within its own bound,
or at once while the switch is off, `gone` with `unplaced`. A check the hub refused to take, or that went back before it
ran (`gone` with `no_room`, `refused`, `lost` or `unplaced`: `BACK`), runs on the controller's device as before, from
the archive the controller already holds - only on that answer of the hub. A request whose answer was lost (the hub not
reached, or a server error) is asked again with the same ticket, which the hub answers idempotently. A refusal after a
lost answer proves nothing (the switch went off meanwhile): then, after a cancel, and after a restart of the runner that
kept no placement, the area settles the ticket at the hub (`withdraw`), served whatever the switch says. The check runs
here only once the hub answers that no device claimed it and none will; one a device claimed is followed.

**The ticket** (Review 2 defect 2): the digest of the check's key and the run nonce of the area's record of the check
(`Check.nonce`), made when the check starts and reused only for the repeats of a request whose answer was lost. A
re-run of the same key (after `superseded` or `stopped`) is a new record with a new nonce, so it gets a new ticket and
a new row at the hub and never adopts the ended placement of the earlier run.

**The target** (`device_step`, reconcile step 77): for each order of `ci_placements` the device opens the order with the
workgroup key of its epoch, checks that its link points to GitHub's codeload host (`allowed`), and runs the check in a
fresh CI VM of scope `ci` exactly as the controller's device would (`Area.placed_check`: the same unpacking, command,
environment, limits and end states) - except that the CI VM downloads the head's archive from that link itself, from
inside the VM (`agent_runner.ci.area.FETCH_SCRIPT`, at most `ARCHIVE_MAX` bytes, no redirect followed). It reports
`ended` with the sealed result (state, reason, exit code, times, summary, the log reference and the masked failure tail
of a red check), at most `RESULT_MAX` characters (`bounded`: the tail is cut from its start until it fits, else the
result is `error` `result_too_large` without a tail). A VM the device refused before it existed is reported `refused`
(ADR-1774 section 1.4): nothing ran, and the hub places the check on the next device. An order whose workgroup key of
its epoch the device does not hold is reported `refused` the same way, before its claim (Review 2 pass 2, defect 1):
nothing ran. A claimed check whose result cannot be sealed (the key is gone meanwhile) is reported `gone`, without a
result: the hub ends it `gone` `unsealed` and its source ends the check `error` with that reason. A cancel of the
controller reaches it through the order and cancels the check like the controller's own cancel. An end is reported
again every pass until the hub no longer lists the order; a check the hub no longer lists is cancelled in its area first
(its VM is deleted) and then forgotten - also when the hub sends no list at all any more while the device still keeps
one (the switch off and no open placement left, Review 2 pass 2, defect 3).

**The claim** (decision D-14, spec 16 section 18.1a; Review 1 pass 3, defect 1): before it obtains the VM the target
claims the check at the hub (`running`, `_claim`) and waits for the acknowledgement (`claimed`); only then does it
obtain the VM and start the command. A refused claim (the row is no longer placed on this device: re-placed after its
target was offline, or `lost` and run on the controller's device) starts nothing. So the hub's rule holds: a `placed`
row never ran anywhere, a `running` one may have. A restart of the target's runner hands a check whose job began over
to the next one: its area keeps the check with the placement (`Area.placed_check`, `ci.keep`), the first pass takes it
up (`Area.take_up`) and reports its end as if nothing had happened. Only an order in state `placed` starts the claim: a
listed `running` order this runner knows nothing of (it restarted after its claim and before the job began - the order's
download link would be too old by now - or no record of the job was left) is reported ended with
a sealed result `error` `runner_restarted` without starting a VM, so the target never runs a check again that may have
run: only its controller does, by the hub's retry schedule and as a new check (contracts/changes/CI-RETRY.md); a listed
`placed` order it does not know was never claimed, so it never ran, and its claim starts it.

**Sealing** (04-crypto.md section 4.11e): `MAGIC || epoch (4 bytes) || nonce (12) || AES-256-GCM(k, canonical JSON,
aad)`, base64url without padding; `k = HKDF(WK_e, info = P || "ci-placement")`; `aad = P || "ci-placement" || 0x00 ||
kind || 0x00 || wg_id || 0x00 || epoch || 0x00 || ref`, `kind` `order` (ref: the ticket) or `result` (ref: the
placement's ID), so an order never opens as a result and a result never opens for another placement.

Nothing new on macOS (D-2020-14): the runner on the target neither downloads the archive nor keeps a spool of its own.
It passes the sealed order's link into the start of the CI VM, which fetches it from inside the VM with the network it
has for everything else, and it relays the requests and reports over the hub client it already holds. The VM goes
through the work VMs as every CI VM. Log lines carry IDs and codes only, never the link.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import struct
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlsplit

from agent_runner.crypto import aead
from agent_runner.crypto.encoding import P, b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.kdf import hkdf

FEATURE = "ci.placed_check"
"""Announced by every runner but the container host's (`agent_runner.sync.ws`): it runs the checks the hub places on it,
or refuses them when it has no work VMs (`device_step`)."""
BASE = "/v1/device/ci-placements"
ROOM, POLL, CANCEL, REPORT = BASE + "/room", BASE + "/poll", BASE + "/cancel", BASE + "/report"
MAGIC = b"cip1"
INFO = P + b"ci-placement"
LABEL = P + b"ci-placement\x00"
ORDER, RESULT = "order", "result"
_HEAD = len(MAGIC) + 4
NO_ROOM = "no_room"
REQUESTED = "requested"
"""The state of a check the hub stored and has not placed yet (its job `ciplace.place` places it)."""
UNPLACED = "unplaced"
"""The hub's reason for a request its job did not place: not within the hub's bound, or the switch is off."""
BACK = frozenset({"refused", "lost", NO_ROOM, UNPLACED})
"""The reasons of a `gone` placement that never ran: the check goes back to its controller's device."""
RUNNER_RESTARTED = "runner_restarted"
"""The reason a target ends a listed `running` check it knows nothing of (its runner restarted, D-14). The
target never runs it again; its controller does, as a new check, by the hub's retry schedule."""
CODELOAD = "codeload.github.com"
"""The only host a target's CI VM downloads a head from (GitHub's archive host; the link comes from
`AppGitHub.archive_url`)."""
URL_MAX = 4096
STOPPED = "stopped"
"""The reason a target cancels a check with when the hub no longer lists its order (`agent_runner.ci.area.STOPPED`)."""
RESULT_MAX = 32768
"""The longest sealed result the hub takes (`agent_hub.ciplace.store.RESULT_MAX`): a longer one it refuses, so the
target bounds it before it reports (`bounded`)."""
TOO_LARGE = "result_too_large"
"""The reason of the `error` result a target reports when even the result without its tail exceeds `RESULT_MAX`."""
UNSEALED = "unsealed"
"""The reason the hub ends a placement with on a target's report `gone`: its result could not be sealed
(`agent_hub.ciplace.store.UNSEALED`)."""
CLAIM_RETRY_S = 2.0
"""How long a target waits before it asks again for a claim whose answer was lost (`_claim`): transport, the claim
itself and its answer are the hub's (`tests/platform/runner_decisions/not-decisions.json`)."""


class SealError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _key(workgroup_key: bytes) -> bytes:
    return hkdf(workgroup_key, INFO)


def _aad(kind: str, wg_id: str, epoch: int, ref: str) -> bytes:
    return LABEL + b"\x00".join(part.encode("ascii") for part in (kind, wg_id, str(epoch), ref))


def seal(workgroup_key: bytes, epoch: int, value: Any, *, kind: str, wg_id: str, ref: str) -> str:
    """The sealed text of `value` (module docstring, **Sealing**)."""
    plain = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    blob = aead.seal_blob(_key(workgroup_key), plain, _aad(kind, wg_id, epoch, ref))
    return b64u_encode(MAGIC + struct.pack(">I", epoch) + blob)


def epoch_of(sealed: str) -> int:
    """The epoch a sealed text names (`SealError` `sealed_invalid` otherwise)."""
    try:
        raw = b64u_decode(sealed)
    except (ValueError, CryptoError):
        raise SealError("sealed_invalid") from None
    if len(raw) < _HEAD or raw[: len(MAGIC)] != MAGIC:
        raise SealError("sealed_invalid")
    return int(struct.unpack(">I", raw[len(MAGIC) : _HEAD])[0])


def open_(workgroup_key: bytes, sealed: str, *, kind: str, wg_id: str, ref: str) -> Any:
    """The value of a sealed text under the key of its epoch (`SealError` `sealed_invalid` when it does not open)."""
    epoch = epoch_of(sealed)
    raw = b64u_decode(sealed)
    try:
        plain = aead.open_blob(_key(workgroup_key), raw[_HEAD:], _aad(kind, wg_id, epoch, ref))
    except CryptoError:
        raise SealError("sealed_invalid") from None
    return json.loads(plain.decode("utf-8"))


def ticket_of(key: str, nonce: str) -> str:
    """The ticket of one run of a check at the hub (module docstring, **The ticket**): the first 32 hex digits of the
    SHA-256 of its key and its run nonce (the key names the repository, which the hub never sees)."""
    return hashlib.sha256(key.encode("utf-8") + b"\x00" + nonce.encode("utf-8")).hexdigest()[:32]


class Hub(Protocol):
    async def request(self, method: str, target: str, body: object | None = None) -> dict[str, object]: ...


Keys = Callable[[str, int | None], Awaitable[tuple[int, bytes] | None]]
"""`keys(wg_id, epoch)`: the workgroup key of `epoch` (None: the newest) with its epoch, None when the device holds
none."""


def keys_of(db: Any, storage_key: bytes) -> Keys:
    """The workgroup keys of the device's store (`runner.scope_key`)."""
    from agent_runner.contexts.checkpoint import current_key  # noqa: PLC0415 - the context area imports the service
    from agent_runner.orgs.keys import load_scope_key  # noqa: PLC0415

    async def keys(wg_id: str, epoch: int | None) -> tuple[int, bytes] | None:
        async with db.connection() as conn:
            if epoch is None:
                found: tuple[int, bytes] | None = await current_key(conn, storage_key, wg_id)
                return found
            key = await load_scope_key(conn, storage_key, "wg", wg_id, epoch)
            return None if key is None else (epoch, key)

    return keys


class Unsure(Exception):
    """The hub's answer was lost (not reached, or a server error): the request may have taken effect or not."""


@dataclass
class Placer:
    """The source's requests at the hub (module docstring, **The source**). A request the hub refused answers as the
    hub had said no; one whose answer was lost answers so too, except `place` and `withdraw`, which say they do not
    know (None)."""

    hub: Hub
    keys: Keys
    log: Callable[[str], None]

    async def _send(self, target: str, body: Mapping[str, Any]) -> dict[str, Any] | None:
        """The hub's answer; None for a refusal (4xx: a definite no); `Unsure` when the answer was lost."""
        from agent_runner.sync.http import HubRefusal, HubTransportError  # noqa: PLC0415 - the sync area imports ci

        try:
            return dict(await self.hub.request("POST", target, dict(body)))
        except HubRefusal as refused:
            self.log(f"runner.ci placement_refused target={target.rsplit('/', 1)[-1]} code={refused.code}")
            if refused.status >= 500:
                raise Unsure from None
        except HubTransportError as failed:
            self.log(f"runner.ci placement_unreachable {failed.describe()}")
            raise Unsure from None
        return None

    async def _request(self, target: str, body: Mapping[str, Any]) -> dict[str, Any] | None:
        try:
            return await self._send(target, body)
        except Unsure:
            return None

    async def room(self, session_id: str, cpus: int) -> bool:
        """Whether another device of the session's workgroup has room for the check now."""
        answer = await self._request(ROOM, {"session_id": session_id, "cpus": cpus})
        return answer is not None and answer.get("room") is True

    async def place(
        self, wg_id: str, session_id: str, key: str, cpus: int, order: Mapping[str, Any]
    ) -> dict[str, Any] | None:
        """Hand the check to the hub: its row (`requested` until the hub's job placed it), or `{state: no_room}` when
        the hub refused the request or this device holds no key of the workgroup (nothing stored); None when the
        answer was lost - a row of the ticket may exist, so the caller asks again with the same order (the hub answers
        a known ticket with its row). The ticket binds the run: `order` names the run nonce (**The ticket**)."""
        found = await self.keys(wg_id, None)
        if found is None:
            return {"state": NO_ROOM}
        epoch, key_bytes = found
        ticket = ticket_of(key, str(order["nonce"]))
        sealed = seal(key_bytes, epoch, dict(order), kind=ORDER, wg_id=wg_id, ref=ticket)
        body = {"session_id": session_id, "ticket": ticket, "cpus": cpus, "epoch": epoch, "order_sealed": sealed}
        try:
            answer = await self._send(BASE, body)
        except Unsure:
            return None
        return {"state": NO_ROOM} if answer is None else answer

    async def withdraw(self, session_id: str, key: str, nonce: str, cpus: int, reason: str) -> dict[str, Any] | None:
        """Settle the check of the ticket at the hub, whatever became of its request: its row as it stands afterwards
        (`agent_hub.ciplace.store.withdraw`). `ended` without a result proves that nothing ran and nothing will; a
        check a device claimed is left untouched. None when the answer was lost, an empty one when the hub refused the
        question (one before `contracts/changes/PR-4544.md`): neither says anything about the check."""
        body = {"ticket": ticket_of(key, nonce), "session_id": session_id, "cpus": cpus, "reason": reason}
        try:
            answer = await self._send(CANCEL, body)
        except Unsure:
            return None
        return {} if answer is None else answer

    async def poll(self, ident: str) -> dict[str, Any] | None:
        """The placement's state at the hub, None when the hub was not reached."""
        answer = await self._request(POLL, {"ids": [ident]})
        found = None if answer is None else answer.get("placements")
        if not isinstance(found, list):
            return None
        return next((dict(item) for item in found if isinstance(item, dict) and item.get("id") == ident), None)

    async def cancel(self, ident: str, reason: str) -> bool:
        return await self._request(CANCEL, {"id": ident, "reason": reason}) is not None

    async def result(self, wg_id: str, ident: str, sealed: str) -> dict[str, Any] | None:
        """The opened result of placement `ident`; None when it does not open (then the check ends `error`)."""
        try:
            found = await self.keys(wg_id, epoch_of(sealed))
            if found is None:
                return None
            value = open_(found[1], sealed, kind=RESULT, wg_id=wg_id, ref=ident)
        except SealError:
            return None
        return value if isinstance(value, dict) else None


# -- the target ------------------------------------------------------------------------------------------------------


def allowed(url: object) -> bool:
    """A download link a target's CI VM follows: `https://codeload.github.com/...` without credentials in the
    address."""
    if not isinstance(url, str) or len(url) > URL_MAX:
        return False
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.netloc == CODELOAD and parts.username is None and parts.password is None


@dataclass
class TargetState:
    """What a target keeps of the checks placed on it, by placement ID."""

    tasks: dict[str, asyncio.Task[None]] = field(default_factory=dict)
    checks: dict[str, Any] = field(default_factory=dict)
    """The area's record of each check (`Area.placed_check`), so a cancel of the order reaches it."""
    outcomes: dict[str, dict[str, Any]] = field(default_factory=dict)
    """The report of a check's end, sent again every pass until the hub no longer lists the order."""
    dropped: set[str] = field(default_factory=set)
    """The placements the hub no longer lists whose check is still being stopped: no end of theirs is kept or sent."""
    done: dict[str, Any] = field(default_factory=dict)
    """The area's record of each check that ended: its file goes once the hub no longer lists the order (`_drop`)."""
    resumed: dict[str, Any] = field(default_factory=dict)
    """The checks the runner before this one began and the area took up (`Area.take_up`), until the next `step`."""
    left: set[str] = field(default_factory=set)
    """The checks this runner leaves to the next one because it stops: never reported here (`_attend`)."""
    area: Any = None
    """The CI area the checks run in (`Area`); None until the first pass with work VMs (`device_step`)."""
    keys: Any = None
    """The device's workgroup keys (`keys_of`); None as long as `area`."""


_state: dict[int, TargetState] = {}


def state_of(context: Any) -> TargetState:
    return _state.setdefault(id(context), TargetState())


def result_of(found: Any) -> dict[str, Any]:
    """The result a target seals for the source: the area's record of the ended check (module docstring)."""
    return {
        "state": found.state,
        "reason": found.reason,
        "exit_code": found.exit_code,
        "duration_ms": found.duration_ms,
        "ready_ms": found.ready_ms,
        "output_bytes": found.output_bytes,
        "summary": found.summary,
        "log": found.log,
        "tail": found.tail,
        "workvm_id": found.workvm_id,
        "job_id": found.job_id,
        "started": found.started,
        "finished": found.finished,
    }


async def _report(hub: Hub, body: Mapping[str, Any], log: Callable[[str], None] | None = None) -> dict[str, Any] | None:
    """Send a report; None when the hub refused it or was not reached (sent again on the next pass). A refusal is
    logged with its status and code (Review 2 pass 2, defect 2), never silently resent."""
    from agent_runner.sync.http import HubRefusal, HubTransportError  # noqa: PLC0415 - the sync area imports ci

    try:
        return dict(await hub.request("POST", REPORT, dict(body)))
    except HubRefusal as refused:
        if log is not None:
            log(
                f"runner.ci placed_report_refused placement={body.get('id')} state={body.get('state')}"
                f" status={refused.status} code={refused.code}"
            )
        return None
    except HubTransportError:
        return None


def _cost(text: str) -> int:
    """The bytes one character takes in the canonical JSON of `seal`."""
    return len(json.dumps(text, ensure_ascii=False).encode("utf-8")) - 2


def bounded(workgroup_key: bytes, epoch: int, outcome: Mapping[str, Any], *, wg_id: str, ref: str) -> str:
    """The sealed result of `outcome`, at most `RESULT_MAX` characters (module docstring, **The target**): as it is
    when it fits; else with the longest end of its tail that fits (the end of a failure tail is its most telling part);
    else, when even the result without a tail does not fit, `error` `TOO_LARGE` without a tail."""
    sealed = seal(workgroup_key, epoch, dict(outcome), kind=RESULT, wg_id=wg_id, ref=ref)
    if len(sealed) <= RESULT_MAX:
        return sealed
    tail = outcome.get("tail")
    if isinstance(tail, str) and tail:
        bare = {**outcome, "tail": ""}
        plain = len(json.dumps(bare, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
        # base64url of MAGIC, epoch, nonce, ciphertext and tag: 4 characters per 3 bytes
        room = RESULT_MAX * 3 // 4 - (_HEAD + 12 + 16) - plain
        start, used = len(tail), 0
        while start > 0 and used + _cost(tail[start - 1]) <= room:
            start -= 1
            used += _cost(tail[start])
        sealed = seal(workgroup_key, epoch, {**outcome, "tail": tail[start:]}, kind=RESULT, wg_id=wg_id, ref=ref)
        if len(sealed) <= RESULT_MAX:
            return sealed
    return seal(workgroup_key, epoch, {**ERROR_RESULT, "reason": TOO_LARGE}, kind=RESULT, wg_id=wg_id, ref=ref)


ERROR_RESULT: dict[str, Any] = {
    "state": "error",
    "reason": "transfer_failed",
    "exit_code": None,
    "duration_ms": 0,
    "ready_ms": None,
    "output_bytes": 0,
    "summary": None,
    "log": None,
    "tail": None,
    "workvm_id": None,
    "job_id": None,
    "started": None,
    "finished": None,
}
"""The result of a check whose order did not open or whose link is not GitHub's archive host (`allowed`): it ends
`error` like a check whose archive did not reach its VM (`transfer_failed`; a download that fails inside the VM ends so
by the area itself)."""
RESTARTED_RESULT: dict[str, Any] = {**ERROR_RESULT, "reason": RUNNER_RESTARTED}
"""The result of a listed `running` check this runner knows nothing of (`step`): `error` `runner_restarted`, no VM."""


def open_order(workgroup_key: bytes, order: Mapping[str, Any]) -> dict[str, Any]:
    """The opened order of a placement (`SealError` `sealed_invalid` when it does not open, names another workgroup or
    its key and run nonce do not give its ticket)."""
    wg_id, ticket = str(order["wg_id"]), str(order["ticket"])
    body = open_(workgroup_key, str(order["order_sealed"]), kind=ORDER, wg_id=wg_id, ref=ticket)
    owner = body.get("owner") if isinstance(body, dict) else None
    if (
        not isinstance(body, dict)
        or not isinstance(owner, dict)
        or owner.get("wg_id") != wg_id
        or ticket_of(str(body.get("key")), str(body.get("nonce"))) != ticket
    ):
        raise SealError("sealed_invalid")
    return body


async def carry(hub: Hub, keys: Keys, order: Mapping[str, Any], kept: TargetState) -> None:
    """One check placed on this device, from its order to its reported end (module docstring, **The target**)."""
    from agent_runner.ci.area import class_of, owner_of, spec_of  # noqa: PLC0415 - the area imports this module

    area = kept.area
    ident = str(order["id"])
    found_key = await keys(str(order["wg_id"]), int(order["epoch"]))
    if found_key is None:
        # no key of the order's epoch here: nothing ran and nothing can be sealed, so the check is refused before its
        # claim and the hub places it on the next device or sends it back (Review 2 pass 2, defect 1)
        area.log(f"runner.ci placed_key_missing placement={ident} epoch={int(order['epoch'])}")
        if ident not in kept.dropped:
            kept.outcomes[ident] = {"id": ident, "state": "refused"}
            await _report(hub, kept.outcomes[ident], area.log)
        return
    try:
        body = open_order(found_key[1], order)
        url = body.get("url")
        if not allowed(url):
            raise SealError("url_refused")
        owner = owner_of(body["owner"])
        spec = spec_of(body["check"], class_of(area.workvms))
    except Exception as error:  # every failure before the VM is an end of its own, never a silent wait
        area.log(f"runner.ci placed_order_failed placement={ident} error={type(error).__name__}")
        if ident not in kept.dropped:
            await _ended(hub, keys, order, ERROR_RESULT, kept)
        return
    # the claim before the VM (module docstring, **The claim**): no VM and no command without the hub's acknowledgement
    claim = await _claim(hub, ident, kept)
    if claim is None:
        area.log(f"runner.ci placed_claim_refused placement={ident}")
        return
    cancel = claim.get("cancel")
    if isinstance(cancel, str):  # cancelled by the controller after the claim: nothing started, no VM
        await _ended(hub, keys, order, {**ERROR_RESULT, "state": "cancelled", "reason": cancel}, kept)
        return
    # the CI VM downloads the head from the link itself (module docstring): nothing is fetched on this host
    found = area.placed_check(owner, str(body["key"]), spec, str(url), body.get("head"), order=ident)
    kept.checks[ident] = found
    await _attend(hub, keys, order, found, kept)


async def _attend(hub: Hub, keys: Keys, order: Mapping[str, Any], found: Any, kept: TargetState) -> None:
    """Wait for the end of a check of this device's area and report it: one just started (`carry`), or one the runner
    before this one began and the area took up (`step`)."""
    from agent_runner.ci.area import FINAL  # noqa: PLC0415 - the area imports this module
    from agent_runner.ci.central_build import refused_before_start  # noqa: PLC0415 - it imports the area

    area, ident = kept.area, str(order["id"])
    if found.task is not None:
        await asyncio.gather(found.task, return_exceptions=True)
    if ident in kept.dropped:  # the hub no longer lists it: stopped in the area, nothing to report (`step`)
        area.log(f"runner.ci placed_dropped placement={ident} state={found.state}")
        await area.forget(found)
        return
    if found.state not in FINAL:  # this runner stops and leaves the check to the next one, which reports its end
        area.log(f"runner.ci placed_left placement={ident}")
        kept.left.add(ident)
        return
    kept.done[ident] = found
    if refused_before_start(found):  # no VM, no command: the hub places it on the next device (ADR-1774 section 1.4)
        area.log(f"runner.ci placed_refused placement={ident}")
        kept.outcomes[ident] = {"id": ident, "state": "refused"}
        await _report(hub, kept.outcomes[ident], area.log)
        return
    await _ended(hub, keys, order, result_of(found), kept)


async def _claim(hub: Hub, ident: str, kept: TargetState) -> dict[str, Any] | None:
    """Claim the check at the hub (`running`) and wait for the acknowledgement: the hub's answer when it says
    `claimed`, None when it refused the claim (the row is no longer placed on this device, or the hub does not know the
    check here: a 4xx) or the hub stopped listing the order meanwhile. A lost answer (not reached, or a server error) is
    asked again every `CLAIM_RETRY_S`: the hub answers a repeated claim of its own row `claimed` again."""
    from agent_runner.sync.http import HubRefusal, HubTransportError  # noqa: PLC0415 - the sync area imports ci

    while ident not in kept.dropped:
        try:
            answer = dict(await hub.request("POST", REPORT, {"id": ident, "state": "running"}))
        except HubRefusal as refused:
            if refused.status < 500:
                return None
        except HubTransportError:
            pass
        else:
            return answer if answer.get("claimed") is True else None
        await asyncio.sleep(CLAIM_RETRY_S)
    return None


async def _ended(hub: Hub, keys: Keys, order: Mapping[str, Any], outcome: Mapping[str, Any], kept: TargetState) -> None:
    """Seal and report the end (at most `RESULT_MAX` characters, `bounded`); kept, so the next passes send it again
    until the hub no longer lists the order. Without the key of the order's epoch nothing can be sealed: the end is
    reported `gone` without a result, which the hub ends `gone` `UNSEALED` (Review 2 pass 2, defect 1) - never a
    silence that would keep the row `running`."""
    ident, wg_id = str(order["id"]), str(order["wg_id"])
    log = None if kept.area is None else kept.area.log
    found_key = await keys(wg_id, int(order["epoch"]))
    if found_key is None:
        if log is not None:
            log(f"runner.ci placed_unsealed placement={ident} epoch={int(order['epoch'])}")
        kept.outcomes[ident] = {"id": ident, "state": "gone"}
    else:
        sealed = bounded(found_key[1], found_key[0], outcome, wg_id=wg_id, ref=ident)
        kept.outcomes[ident] = {"id": ident, "state": "ended", "result_sealed": sealed}
    await _report(hub, kept.outcomes[ident], log)


def _settled(kept: TargetState) -> None:
    for ident, task in list(kept.tasks.items()):
        if task.done():
            del kept.tasks[ident]
            kept.checks.pop(ident, None)
            if ident in kept.dropped:
                kept.dropped.discard(ident)
                kept.outcomes.pop(ident, None)
            if not task.cancelled():
                task.exception()  # retrieved: a failed pass is logged by its own lines


async def _drop(kept: TargetState, ident: str) -> None:
    """Forget a check the hub no longer lists: its area's check is cancelled first, so its VM is deleted (one still
    waiting for its VM ends without one), and its data go once its carrier ended (`_settled`)."""
    from agent_runner.ci.link import LinkRefused  # noqa: PLC0415 - the link imports the area, which imports this

    kept.outcomes.pop(ident, None)
    done = kept.done.pop(ident, None)
    if done is not None:
        await kept.area.forget(done)
    task = kept.tasks.get(ident)
    if task is None:
        kept.checks.pop(ident, None)
        return
    if ident in kept.dropped:
        return  # stopped on an earlier pass: its carrier ends with its check
    kept.dropped.add(ident)
    found = kept.checks.get(ident)
    if found is None:
        task.cancel()  # still opening its order or claiming it: no VM, nothing started
        return
    with contextlib.suppress(LinkRefused):  # a check the area forgot already has no VM left
        await kept.area.cancel({"check_id": found.check_id, "reason": STOPPED})


async def step(hub: Hub, keys: Keys, orders: Sequence[Mapping[str, Any]], kept: TargetState) -> None:
    """One pass over the orders of `ci_placements` (module docstring, **The target**): claim and start each new `placed`
    order (**The claim**), end a `running` one this runner knows nothing of without a VM (`RESTARTED_RESULT`, D-14),
    pass the controller's cancel on, report a kept end again, and stop and forget a check the hub no longer lists. A
    check taken up after a restart is attended first, like one started here."""
    _settled(kept)
    listed = {str(order["id"]): order for order in orders}
    for ident in list(kept.resumed):
        found = kept.resumed.pop(ident)
        if ident not in listed:  # ended elsewhere meanwhile: stopped and forgotten, never reported (`_drop`)
            kept.dropped.add(ident)
            await kept.area.cancel({"check_id": found.check_id, "reason": STOPPED})
        kept.checks[ident] = found
        kept.tasks[ident] = asyncio.ensure_future(_attend(hub, keys, listed.get(ident, {"id": ident}), found, kept))
    for ident in [ident for ident in {*kept.tasks, *kept.outcomes} if ident not in listed]:
        await _drop(kept, ident)
    for ident, order in listed.items():
        cancel = order.get("cancel")
        found = kept.checks.get(ident)
        if isinstance(cancel, str) and found is not None and found.cancel is None:
            await kept.area.cancel({"check_id": found.check_id, "reason": cancel})
        if ident in kept.outcomes:
            # again, until the hub no longer lists it
            await _report(hub, kept.outcomes[ident], None if kept.area is None else kept.area.log)
        elif ident in kept.tasks or ident in kept.left:
            continue
        elif order.get("state") == "placed":
            # never claimed, so it never ran (**The claim**): also after a restart its claim may start it
            kept.tasks[ident] = asyncio.ensure_future(carry(hub, keys, order, kept))
        else:
            # `running` at the hub, unknown here: this runner restarted after its claim and before the check was kept,
            # or no record of it was left (`Area.take_up`; the work VM reconciliation deletes its VM). Ended without a
            # VM: this target never runs a check again that may have run (D-14, spec 16 section 18.1a point 3)
            if kept.area is not None:
                kept.area.log(f"runner.ci placed_restarted placement={ident}")
            await _ended(hub, keys, order, RESTARTED_RESULT, kept)


async def device_step(run: Any) -> None:
    """The reconcile step (module docstring, **The target**): while the hub names `ci_placements`, whatever `ci_place`
    says (a placement made before the switch went off still finishes). A desired state without the list while this
    device still keeps checks or ends of placements counts as an empty list (Review 2 pass 2, defect 3): the hub omits
    it once the switch is off and no placement on the device is open, so a check it no longer lists is stopped and its
    data go (spec 16 section 18.1a step 4). Without a desired state (none read yet) the pass changes nothing.

    The first pass with work VMs makes the area and takes up the checks the runner before this one began, whether the
    hub sends the list or not: one it no longer lists is stopped. A pass without work VMs refuses the `placed` orders
    and takes nothing up."""
    context, desired = run.context, run.desired
    if desired is None:
        return
    from agent_runner.ci.area import Area  # noqa: PLC0415 - the area imports this module
    from agent_runner.credentials import cache  # noqa: PLC0415 - the credentials area imports the service
    from agent_runner.sessions.service import service_for  # noqa: PLC0415 - the service imports the extension points
    from agent_runner.workvm.service import kept_files, workvms_for  # noqa: PLC0415

    kept, listed = state_of(context), desired.get("ci_placements")
    orders = [dict(order) for order in listed] if isinstance(listed, list) else []
    if kept.area is None:
        workvms, service = workvms_for(context), service_for(context)
        if workvms is None or service is None:
            # every device announces the feature, also one without work VMs: it claims nothing and refuses, so the hub
            # places the check on the next device instead of waiting for this one
            for order in orders:
                if order.get("state") == "placed":
                    refused = {"id": str(order["id"]), "state": "refused"}
                    await _report(cache._sync(context).client, refused, lambda text: _line(context, text))
            return
        keep = kept_files(context, workvms)
        area = Area(workvms, _no_audit, lambda text: _line(context, text), env=service.env, keep=keep)
        kept.keys = keys_of(service.env.db, service.env.storage_key)
        kept.resumed = {str(found.order): found for found in await area.take_up(placed=True)}
        kept.area = area
    if not isinstance(listed, list) and not (kept.tasks or kept.outcomes or kept.resumed):
        return
    await step(cache._sync(context).client, kept.keys, orders, kept)


async def _no_audit(item: Mapping[str, Any]) -> None:
    """A placed check writes no `ci.job` row on its target: its controller's device writes them (spec 16 section
    18.1)."""
    del item


def _line(context: Any, text: str) -> None:
    context.log.write(text + "\n")
    context.log.flush()
