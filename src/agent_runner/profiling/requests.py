"""Device request `process.profile` (`<area>/requests.py:HANDLERS`; 05-runner.md section 5.6, ADR-465): a py-spy
profile of a platform process for a platform operator.

Who: only a request the user signed itself (not one of the user's agents: no session, also not a hosted orchestrator,
can start a capture) of a user with the platform role `operator` in the verified platform log (`orgs.book`).
Anyone else gets `failed` `forbidden` (log line `runner.profile refused`).

What (`contracts/requests/process.profile.request.json`): `target` `control` or `server` of the running VM `vm` of
this device (its VM ID or Lima instance name; `POST /v1/profile` of its control socket) or `runner` (this daemon
and its children, `profiling.host`, no `vm`), and the options of `agent_guest.profiler.parse_options`. At most one
capture per target at a time (`busy`); a body outside the contract, an unknown VM or a failed capture is
`upstream_error`.

Answer: the gzip of the profile in `chunk` responses of at most `CHUNK_BYTES` (`index` 0..n-1), then the final
`done` `{target, vm, mode, format, bytes, sha256, chunks}`; a profile above `MAX_CHUNKS` chunks is `upstream_error`.

Every request is journaled in the runner log - `runner.profile capture request_id=… user=… target=… vm=… mode=…
seconds=… rate=… flags=… result=ok|<code> bytes=…` - next to the hub's audit of the device request (who, kind,
state).
"""

from __future__ import annotations

import base64
import gzip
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
from agent_runner.vm import records
from agent_runner.vm.tasks import manager_for

KIND = "process.profile"
TARGETS = ("control", "server", "runner")
CHUNK_BYTES = 160 * 1024
MAX_CHUNKS = 24
"""The command line reads every response of a request in one hub answer of at most `sync.http.MAX_RESPONSE_BYTES`
(8 MiB); a sealed full chunk is about 291 000 characters, so 24 chunks (3.75 MiB of gzip) and `done` stay below it
(and far below the hub's 100 responses)."""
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


def is_operator(flow: Any) -> bool:
    """The request is the user's own (no agent) and the user holds the platform role `operator`."""
    state = book_for(flow.context).platform_state
    return flow.requester == flow.user and state is not None and state.has_role(flow.user, OPERATOR_ROLE)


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
        return profiler.unpack(answer)
    except profiler.ProfileError:
        raise Refusal("upstream_error", "guest_answer_invalid") from None


Capture = Callable[[profiler.Options], Any]


def chunks(data: bytes) -> list[str]:
    """The gzip of `data` (no time stamp) in base64 slices of at most `CHUNK_BYTES` before encoding."""
    packed = gzip.compress(data, mtime=0)
    return [
        base64.b64encode(packed[start : start + CHUNK_BYTES]).decode("ascii")
        for start in range(0, len(packed), CHUNK_BYTES)
    ]


async def capture(flow: Any, *, runner: Capture = host.capture) -> None:
    fields: dict[str, object] = {"user": flow.requester}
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
        parts = chunks(data)
        if len(parts) > MAX_CHUNKS:
            raise Refusal("upstream_error", "too_large")
    except Refusal as refusal:
        _line(flow, f"capture {profiler.fields_text({**fields, 'result': refusal.reason})}")
        await flow.respond({"step": "failed", "code": refusal.code}, final=True)
        return
    _line(flow, f"capture {profiler.fields_text({**fields, 'result': 'ok', 'bytes': len(data)})}")
    for index, part in enumerate(parts):
        await flow.respond({"step": "chunk", "index": index, "data": part})
    done: dict[str, Any] = {"step": "done", "target": target, "vm": vm, "mode": options.mode, "format": options.format}
    done.update(bytes=len(data), sha256=hashlib.sha256(data).hexdigest(), chunks=len(parts))
    await flow.respond(done, final=True)


HANDLERS: dict[str, Callable[..., Any]] = {KIND: capture}
