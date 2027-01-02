"""Device request `process.profile` (`<area>/requests.py:HANDLERS`; 05-runner.md section 5.6, ADR-465): a py-spy
profile of a platform process for a platform operator.

Who: a request of a user with the platform role `operator` in the verified platform log (`orgs.book`), signed by the
user itself or by the user's agent with full access (ADR-4749 D11, ADR-5431): the device's own verified log of the
user's private organization names the agent as an active agent of that user with the kind of access `full`, and no
verified log shows it revoked (`requests.service.full_agent_of`). An agent of a session, an agent whose log proves no
kind and the agent of another person cannot start a capture. Right before the capture of an agent's request the device
asks the hub once more whether it still serves the request (`Flow.confirm`), so an agent revoked since is not served;
without an answer of the hub there is no capture either, answered `upstream_unreachable`.
Anyone else gets `failed` `forbidden` (log line `runner.profile refused`).

What (`contracts/requests/process.profile.request.json`): `target` `control` or `server` of the running VM `vm` of
this device (its VM ID or Lima instance name; `POST /v1/profile` of its control socket) or `runner` (this daemon
and its children, `profiling.host`, no `vm`), and the options of `agent_guest.profiler.parse_options`. At most one
capture per target at a time (`busy`); a body outside the contract, an unknown VM or a failed capture is
`upstream_error`.

Answer: the gzip of the profile in `chunk` responses of at most `CHUNK_BYTES` (`index` 0..n-1), then the final
`done` `{target, vm, mode, format, bytes, sha256, chunks}`; a profile whose gzip exceeds `MAX_CHUNKS` chunks is
`upstream_error` (`too_large`). Checking, decompressing and compressing run in a worker thread, never on the
daemon's event loop.

The request service keeps one active request per user and slot; the slot of this kind is its `vm` and `target`
(`requests.service.SLOTS`), so captures of different processes run side by side, and a newer request for the same
process replaces the older one (the capture already running in the guest goes on; the newer request then meets it
as `busy`).

Every request is journaled in the runner log - `runner.profile capture request_id=… user=… target=… vm=… mode=…
seconds=… rate=… flags=… result=ok|<code> bytes=…` - next to the hub's audit of the device request (who, kind,
state); a request the service cancels (replaced, 15 minutes over, shutdown) is journaled `result=cancelled`.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import re
from collections.abc import Callable
from typing import Any

from agent_guest import profiler
from agent_runner.errors import RunnerError
from agent_runner.guestlink.errors import GuestRefused
from agent_runner.model.operator import OPERATOR_ROLE
from agent_runner.orgs.book import book_for
from agent_runner.profiling import host
from agent_runner.requests.service import RequestClosed
from agent_runner.vm import records
from agent_runner.vm.tasks import manager_for

KIND = "process.profile"
TARGETS = ("control", "server", "runner")
CHUNK_BYTES = profiler.CHUNK_BYTES
MAX_CHUNKS = profiler.MAX_CHUNKS
"""Shared with the guest (`agent_guest.profiler`): what one hub answer to the command line can carry."""
_VM_RE = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
"""A VM ID (`vm-<8 hex>`) or a Lima instance name (`arp-<8 hex>`): `process.profile.request.json` `vm`."""
CAPTURES = profiler.Captures()
"""The runner's own record of running captures (`<vm>/<target>` or `runner`): a second request is `busy` at once."""


class Refusal(Exception):
    def __init__(self, code: str, reason: str) -> None:
        super().__init__(code)
        self.code = code
        self.reason = reason


def _line(flow: Any, text: str) -> None:
    flow.context.log.write(f"runner.profile {text} request_id={flow.id}\n")
    flow.context.log.flush()


def own_request(flow: Any) -> bool:
    """The user signed the request in person; otherwise one of the user's agents did. It is no check of a right: it
    tells which proof the request needs (`is_operator`), and whether the journal names an agent beside the person."""
    return bool(flow.requester == flow.user)


def is_operator(flow: Any) -> bool:
    """The user the request acts for holds the platform role `operator`, and the request is the user's own or that of
    the user's agent with full access (`Flow.full_agent`: proven by this device's verified log of the user's private
    organization, ADR-5431). An agent of a session, an agent whose log proves no kind, a revoked agent and the agent
    of another person are refused as before."""
    state = book_for(flow.context).platform_state
    if state is None or not state.has_role(flow.user, OPERATOR_ROLE):
        return False
    return own_request(flow) or bool(flow.full_agent())


def parse(body: dict[str, Any]) -> tuple[str, str | None, profiler.Options]:
    """`(target, vm, options)` of a request body; `ProfileError("request_invalid")` outside the contract."""
    target, vm = body.get("target"), body.get("vm")
    if target not in TARGETS or (target == "runner") != (vm is None):
        raise profiler.ProfileError("request_invalid")
    if vm is not None and (not isinstance(vm, str) or _VM_RE.fullmatch(vm) is None):
        raise profiler.ProfileError("request_invalid")
    rest = {key: value for key, value in body.items() if key not in ("target", "vm")}
    return str(target), vm, profiler.parse_options(rest)


async def find_vm(context: Any, name: str) -> records.VmRow | None:
    """The running VM of this device whose ID or Lima instance name is `name`."""
    for row in await records.live(context.pool, "running"):
        if name in (row.id, row.lima_name):
            return row
    return None


async def guest_profile(context: Any, vm: str, target: str, options: profiler.Options) -> bytes:
    row = await find_vm(context, vm)
    if row is None:
        raise Refusal("upstream_error", "vm_unknown")
    request = {"process": target, **profiler.options_body(options)}
    try:
        async with await manager_for(context).client(row) as guest:
            answer = await guest.profile(request)
    except GuestRefused as refused:
        raise Refusal("busy" if refused.status == 409 else "upstream_error", f"guest_{refused.error}") from None
    except RunnerError as error:  # unreachable, a token that does not match, an answer outside the contract
        raise Refusal("upstream_error", error.code) from None
    try:
        return await asyncio.to_thread(profiler.unpack, answer)
    except profiler.ProfileError:
        raise Refusal("upstream_error", "guest_answer_invalid") from None


Capture = Callable[[profiler.Options], Any]


def chunks(data: bytes) -> list[str]:
    """The gzip of `data` (`profiler.compress`: `too_large` beyond `MAX_CHUNKS` chunks) in base64 slices of at most
    `CHUNK_BYTES` before encoding."""
    packed = profiler.compress(data)
    return [
        base64.b64encode(packed[start : start + CHUNK_BYTES]).decode("ascii")
        for start in range(0, len(packed), CHUNK_BYTES)
    ]


async def capture(flow: Any, *, runner: Capture = host.capture) -> None:
    fields: dict[str, object] = {"user": flow.requester}
    if not own_request(flow):
        fields["person"] = flow.user  # an agent's request: the journal names the agent and the person it acts for
    try:
        await _capture(flow, runner, fields)
    except asyncio.CancelledError:
        # replaced by a newer request for the same process, past the request's 15 minutes, or the daemon stops
        _line(flow, f"capture {profiler.fields_text({**fields, 'result': 'cancelled'})}")
        raise


async def _still_served(flow: Any) -> None:
    """Right before the capture of an agent's request the device asks the hub once more whether it still serves the
    request (`Flow.confirm`, ADR-4880 section 8): no capture for an agent revoked since the device fetched it
    (`forbidden`), and none without an answer of the hub, which is `upstream_unreachable` and never a refusal for want
    of a right. The person's own request needs no question."""
    if own_request(flow):
        return
    try:
        await flow.confirm()
    except RequestClosed as closed:
        if closed.unanswered:
            raise Refusal("upstream_unreachable", "hub_unanswered") from None
        raise Refusal("forbidden", "closed") from None


async def _capture(flow: Any, runner: Capture, fields: dict[str, object]) -> None:
    try:
        if not is_operator(flow):
            raise Refusal("forbidden", "refused")
        try:
            target, vm, options = parse(dict(flow.body))
        except profiler.ProfileError as error:
            raise Refusal("upstream_error", error.code) from None
        fields.update(target=target, vm=vm or "-", mode=options.mode)
        if options.mode == "record":
            fields.update(seconds=options.seconds, rate=options.rate)
        fields["flags"] = ",".join(options.flags) or "-"
        key = "runner" if vm is None else f"{vm}/{target}"
        await _still_served(flow)
        try:
            CAPTURES.acquire(key)
        except profiler.ProfileError:
            raise Refusal("busy", "busy") from None
        try:
            if vm is None:
                try:
                    data = await runner(options)
                except profiler.ProfileError as error:
                    raise Refusal("upstream_error", error.code) from None
            else:
                data = await guest_profile(flow.context, vm, target, options)
        finally:
            CAPTURES.release(key)
        try:
            parts = await asyncio.to_thread(chunks, data)
        except profiler.ProfileError as error:
            raise Refusal("upstream_error", error.code) from None
    except Refusal as refusal:
        _line(flow, f"capture {profiler.fields_text({**fields, 'result': refusal.reason})}")
        await flow.respond({"step": "failed", "code": refusal.code}, final=True)
        return
    _line(flow, f"capture {profiler.fields_text({**fields, 'result': 'ok', 'bytes': len(data)})}")
    for index, part in enumerate(parts):
        await flow.respond({"step": "chunk", "index": index, "data": part})
    done: dict[str, Any] = {"step": "done", "target": target, "vm": vm, "mode": options.mode, "format": options.format}
    digest = await asyncio.to_thread(lambda: hashlib.sha256(data).hexdigest())
    done.update(bytes=len(data), sha256=digest, chunks=len(parts))
    await flow.respond(done, final=True)


HANDLERS: dict[str, Callable[..., Any]] = {KIND: capture}
