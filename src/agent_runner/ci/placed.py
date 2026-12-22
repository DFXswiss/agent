"""A CI check on any device with room (ML-20 of docs/platform/runner-host-inventory.md, ADR-2020 D-2020-14, ADR-1774
V6; the hub's side: `agent_hub.ciplace`).

The owner's decision of 2026-12-22 (E-78 point 6): it must not matter on which device a VM runs. A CI check whose
controller's device has no room for its VM is not bound to that device: the hub places it on an eligible device of the
pull request's workgroup with room, and that device runs it.

**The source** (the controller's device, `Placer`, used by `agent_runner.ci.area.Area`): while the hub names
`ci_placements` in the device state (the switch `ci_check_anywhere`), the area's `capacity` asks the hub whether another
device has room (`room`) when its own device has none, and answers `elsewhere`; the controller then names the head's
short-lived download link (`agent_runner.ci.github.AppGitHub.archive_url`) with its `check`, and the area hands the
check to the hub (`place`) instead of waiting. The order - the head, the check, the owner and the link - is sealed under
the workgroup key; the hub stores ciphertext only. The area follows the placement (`poll`), maps it onto its own record
of the check, so `result`, `cancel` and `report` answer the controller exactly as for a check of its own device, and
opens the result. A check the hub could not place (`no_room`), or that went back before it ran (`gone` with `refused` or
`lost`), runs on the controller's device as before, from the archive the controller already holds.

**The target** (`device_step`, reconcile step 77): for each order of `ci_placements` the device opens the order with the
workgroup key of its epoch, downloads the head's archive from GitHub itself (`fetch`, the link of the order, at most
`ARCHIVE_MAX` bytes, only from GitHub's codeload host), runs the check in a fresh CI VM of scope `ci` exactly as the
controller's device would (`Area.placed_check`: the same unpacking, command, environment, limits and end states), and
reports `running` once the VM is ready and `ended` with the sealed result (state, reason, exit code, times, summary,
the log reference and the masked failure tail of a red check). A VM the device refused before it existed is reported
`refused` (ADR-1774 section 1.4): nothing ran, and the hub places the check on the next device. A cancel of the
controller reaches it through the order and cancels the check like the controller's own cancel. An end is reported again
every pass until the hub no longer lists the order.

**Sealing** (04-crypto.md section 4.11e): `MAGIC || epoch (4 bytes) || nonce (12) || AES-256-GCM(k, canonical JSON,
aad)`, base64url without padding; `k = HKDF(WK_e, info = P || "ci-placement")`; `aad = P || "ci-placement" || 0x00 ||
kind || 0x00 || wg_id || 0x00 || epoch || 0x00 || ref`, `kind` `order` (ref: the ticket) or `result` (ref: the
placement's ID), so an order never opens as a result and a result never opens for another placement.

Nothing new on macOS (D-2020-14): the requests go over the hub client the runner holds, the archive into the spool of
the CI area, the VM through the work VMs as every CI VM. Log lines carry IDs and codes only.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import struct
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx

from agent_runner import bulkio
from agent_runner.crypto import aead
from agent_runner.crypto.encoding import P, b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.kdf import hkdf

FEATURE = "ci.placed_check"
"""Announced by a runner with a CI area (`agent_runner.sync.ws`): it runs the checks the hub places on it."""
BASE = "/v1/device/ci-placements"
ROOM, POLL, CANCEL, REPORT = BASE + "/room", BASE + "/poll", BASE + "/cancel", BASE + "/report"
MAGIC = b"cip1"
INFO = P + b"ci-placement"
LABEL = P + b"ci-placement\x00"
ORDER, RESULT = "order", "result"
_HEAD = len(MAGIC) + 4
NO_ROOM = "no_room"
BACK = frozenset({"refused", "lost"})
"""The reasons of a `gone` placement that never ran: the check goes back to its controller's device."""
CODELOAD = "codeload.github.com"
"""The only host a target downloads a head from (GitHub's archive host; the link comes from `AppGitHub.archive_url`)."""
ARCHIVE_MAX = 2 * 1024**3
"""The largest head archive a target downloads (the controller's own bound, `agent_runner.ci.github.ARCHIVE_MAX`)."""
URL_MAX = 4096
SPOOL = "ci-placed"
"""The target's spool below its home: `<placement>.tar.gz` while the check runs."""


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


def ticket_of(key: str) -> str:
    """The ticket of a check at the hub: the first 32 hex digits of the SHA-256 of its key (the key names the
    repository, which the hub never sees)."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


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


@dataclass
class Placer:
    """The source's requests at the hub (module docstring, **The source**). Every request that fails answers as the
    hub had said no: the check stays on its own device."""

    hub: Hub
    keys: Keys
    log: Callable[[str], None]

    async def _request(self, target: str, body: Mapping[str, Any]) -> dict[str, Any] | None:
        from agent_runner.sync.http import HubRefusal, HubTransportError  # noqa: PLC0415 - the sync area imports ci

        try:
            return dict(await self.hub.request("POST", target, dict(body)))
        except HubRefusal as refused:
            self.log(f"runner.ci placement_refused target={target.rsplit('/', 1)[-1]} code={refused.code}")
        except HubTransportError as failed:
            self.log(f"runner.ci placement_unreachable {failed.describe()}")
        return None

    async def room(self, session_id: str, cpus: int) -> bool:
        """Whether another device of the session's workgroup has room for the check now."""
        answer = await self._request(ROOM, {"session_id": session_id, "cpus": cpus})
        return answer is not None and answer.get("room") is True

    async def place(self, wg_id: str, session_id: str, key: str, cpus: int, order: Mapping[str, Any]) -> dict[str, Any]:
        """Hand the check to the hub: its placement, or `{state: no_room}` (also when the hub is not reached or this
        device holds no key of the workgroup)."""
        found = await self.keys(wg_id, None)
        if found is None:
            return {"state": NO_ROOM}
        epoch, key_bytes = found
        ticket = ticket_of(key)
        sealed = seal(key_bytes, epoch, dict(order), kind=ORDER, wg_id=wg_id, ref=ticket)
        body = {"session_id": session_id, "ticket": ticket, "cpus": cpus, "epoch": epoch, "order_sealed": sealed}
        answer = await self._request(BASE, body)
        return {"state": NO_ROOM} if answer is None else answer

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


Fetch = Callable[[str, Path], Awaitable[int]]
"""`fetch(url, target)`: the head's archive into `target`, the bytes written."""


def allowed(url: object) -> bool:
    """A download link a target follows: `https://codeload.github.com/...` without credentials in the address."""
    if not isinstance(url, str) or len(url) > URL_MAX:
        return False
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.netloc == CODELOAD and parts.username is None and parts.password is None


async def download(url: str, target: Path) -> int:
    """The archive of `url` into `target` (mode 0600, at most `ARCHIVE_MAX` bytes, no redirect followed)."""
    if not allowed(url):
        raise ValueError("url_refused")
    total = 0
    sink = await bulkio.run(lambda: target.open("wb"))
    try:
        async with (
            httpx.AsyncClient(timeout=httpx.Timeout(60.0), follow_redirects=False) as client,
            client.stream("GET", url) as response,
        ):
            if response.status_code != 200:
                raise ValueError(f"status_{response.status_code}")
            async for chunk in response.aiter_bytes():
                total += len(chunk)
                if total > ARCHIVE_MAX:
                    raise ValueError("archive_too_large")
                await bulkio.run(sink.write, chunk)
    finally:
        await bulkio.run(sink.close)
    await bulkio.run(target.chmod, 0o600)
    return total


@dataclass
class TargetState:
    """What a target keeps of the checks placed on it, by placement ID."""

    tasks: dict[str, asyncio.Task[None]] = field(default_factory=dict)
    checks: dict[str, Any] = field(default_factory=dict)
    """The area's record of each check (`Area.placed_check`), so a cancel of the order reaches it."""
    outcomes: dict[str, dict[str, Any]] = field(default_factory=dict)
    """The report of a check's end, sent again every pass until the hub no longer lists the order."""
    fetch: Fetch = download
    area: Any = None
    """The CI area the checks run in (`Area`); None until the first order."""
    keys: Any = None
    """The device's workgroup keys (`keys_of`); None until the first order."""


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


async def _report(hub: Hub, body: Mapping[str, Any]) -> dict[str, Any] | None:
    from agent_runner.sync.http import HubRefusal, HubTransportError  # noqa: PLC0415 - the sync area imports ci

    try:
        return dict(await hub.request("POST", REPORT, dict(body)))
    except (HubRefusal, HubTransportError):
        return None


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
"""The result of a check whose order did not open or whose head did not download: it ends `error` like a check of the
controller's device whose archive did not reach its VM (`transfer_failed`)."""


def open_order(workgroup_key: bytes, order: Mapping[str, Any]) -> dict[str, Any]:
    """The opened order of a placement (`SealError` `sealed_invalid` when it does not open, names another workgroup or
    its key does not give its ticket)."""
    wg_id, ticket = str(order["wg_id"]), str(order["ticket"])
    body = open_(workgroup_key, str(order["order_sealed"]), kind=ORDER, wg_id=wg_id, ref=ticket)
    owner = body.get("owner") if isinstance(body, dict) else None
    if (
        not isinstance(body, dict)
        or not isinstance(owner, dict)
        or owner.get("wg_id") != wg_id
        or ticket_of(str(body.get("key"))) != ticket
    ):
        raise SealError("sealed_invalid")
    return body


async def carry(hub: Hub, keys: Keys, order: Mapping[str, Any], spool: Path, kept: TargetState) -> None:
    """One check placed on this device, from its order to its reported end (module docstring, **The target**)."""
    from agent_runner.ci.area import class_of, owner_of, spec_of  # noqa: PLC0415 - the area imports this module
    from agent_runner.ci.central_build import refused_before_start  # noqa: PLC0415 - it imports the area

    area = kept.area
    ident = str(order["id"])
    archive = spool / f"{ident}.tar.gz"
    try:
        found_key = await keys(str(order["wg_id"]), int(order["epoch"]))
        if found_key is None:
            raise SealError("key_missing")
        body = open_order(found_key[1], order)
        owner = owner_of(body["owner"])
        spec = spec_of(body["check"], class_of(area.workvms))
        head = body.get("head")
        await kept.fetch(str(body["url"]), archive)
        found = area.placed_check(owner, str(body["key"]), spec, archive, head)
    except Exception as error:  # every failure before the VM is an end of its own, never a silent wait
        area.log(f"runner.ci placed_order_failed placement={ident} error={type(error).__name__}")
        await bulkio.run(archive.unlink, missing_ok=True)
        await _ended(hub, keys, order, ERROR_RESULT, kept)
        return
    kept.checks[ident] = found
    reported = False
    try:
        while found.task is not None and not found.task.done():
            if found.state == "running" and not reported:
                reported = await _report(hub, {"id": ident, "state": "running"}) is not None
            await asyncio.wait({found.task}, timeout=1.0)
    finally:
        await bulkio.run(archive.unlink, missing_ok=True)
    if refused_before_start(found):  # no VM, no command: the hub places it on the next device (ADR-1774 section 1.4)
        area.log(f"runner.ci placed_refused placement={ident}")
        kept.outcomes[ident] = {"id": ident, "state": "refused"}
        await _report(hub, kept.outcomes[ident])
        return
    if found.state != "error" or found.started is not None:
        await _report(hub, {"id": ident, "state": "running"})  # a short check: its start before its end
    await _ended(hub, keys, order, result_of(found), kept)


async def _ended(hub: Hub, keys: Keys, order: Mapping[str, Any], outcome: Mapping[str, Any], kept: TargetState) -> None:
    """Seal and report the end; kept, so the next passes send it again until the hub no longer lists the order."""
    ident, wg_id = str(order["id"]), str(order["wg_id"])
    found_key = await keys(wg_id, int(order["epoch"]))
    if found_key is None:
        return  # nothing can be sealed: the hub ends the check `vm_lost` once it stops hearing of it
    sealed = seal(found_key[1], found_key[0], dict(outcome), kind=RESULT, wg_id=wg_id, ref=ident)
    kept.outcomes[ident] = {"id": ident, "state": "ended", "result_sealed": sealed}
    await _report(hub, kept.outcomes[ident])


def _settled(kept: TargetState) -> None:
    for ident, task in list(kept.tasks.items()):
        if task.done():
            del kept.tasks[ident]
            kept.checks.pop(ident, None)
            if not task.cancelled():
                task.exception()  # retrieved: a failed pass is logged by its own lines


async def step(hub: Hub, keys: Keys, orders: list[Mapping[str, Any]], spool: Path, kept: TargetState) -> None:
    """One pass over the orders of `ci_placements` (module docstring, **The target**): start each new order, pass the
    controller's cancel on, report a kept end again, and stop and forget a check the hub no longer lists."""
    _settled(kept)
    listed = {str(order["id"]): order for order in orders}
    for ident in [ident for ident in (*kept.tasks, *kept.outcomes) if ident not in listed]:
        task = kept.tasks.pop(ident, None)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        kept.outcomes.pop(ident, None)
        kept.checks.pop(ident, None)
    for ident, order in listed.items():
        cancel = order.get("cancel")
        found = kept.checks.get(ident)
        if isinstance(cancel, str) and found is not None and found.cancel is None:
            await kept.area.cancel({"check_id": found.check_id, "reason": cancel})
        if ident in kept.outcomes:
            await _report(hub, kept.outcomes[ident])  # again, until the hub no longer lists it
        elif ident not in kept.tasks:
            kept.tasks[ident] = asyncio.ensure_future(carry(hub, keys, order, spool, kept))


async def device_step(run: Any) -> None:
    """The reconcile step (module docstring, **The target**): only while the hub names `ci_placements`."""
    context, desired = run.context, run.desired
    orders = None if desired is None else desired.get("ci_placements")
    if not isinstance(orders, list):
        return
    from agent_runner.ci.area import Area  # noqa: PLC0415 - the area imports this module
    from agent_runner.credentials import cache  # noqa: PLC0415 - the credentials area imports the service
    from agent_runner.sessions.service import service_for  # noqa: PLC0415 - the service imports the extension points
    from agent_runner.workvm.service import workvms_for  # noqa: PLC0415

    kept = state_of(context)
    if kept.area is None:
        workvms, service = workvms_for(context), service_for(context)
        if workvms is None or service is None:
            return
        kept.area = Area(workvms, _no_audit, lambda text: _line(context, text))
        kept.keys = keys_of(service.env.db, service.env.storage_key)
    spool = Path(context.config.home) / SPOOL
    await bulkio.run(lambda: spool.mkdir(mode=0o700, exist_ok=True))
    await step(cache._sync(context).client, kept.keys, [dict(order) for order in orders], spool, kept)


async def _no_audit(item: Mapping[str, Any]) -> None:
    """A placed check writes no `ci.job` row on its target: its controller's device writes them (spec 16 section
    18.1)."""
    del item


def _line(context: Any, text: str) -> None:
    context.log.write(text + "\n")
    context.log.flush()
