"""The work VM of a session (11-agent-access.md section 8.4, 13-work-vm.md sections 8 and 10, ADR-059; twin of
`web/src/core/chat/workvm.ts`, `ui/screens/session/WorkvmPanel.tsx` and `WorkvmRuntime.tsx`).

- `parse_run` / `parse_state`: a decrypted `workvm.run` / `workvm.state` body checked against
  `contracts/events/objects.json` (every field required except the optional `log` of a run, no other field);
  anything else is None and counted as `invalid` (the web shows a neutral row instead);
- `latest_runs`: of the `workvm.run` events of one job only the latest is kept (the final one replaces the running
  one), as in the chat timeline;
- `workvm_runtime`: per work VM the `runtime_ms` of its `deleted` event, else `now - started_at` while it runs;
- `session workvm --session`: the session panel of the web: the phase of the session's work VM (`none`, `starting`
  while a `workvm.request` operation of the session is open and no VM of the session runs, with the countdown to the
  10 s target, `running`, `deleted` with its reason); the VM's facts, the runtime of the session's and of the task's
  work VMs (the header), and the runs of the session (latest per job, newest start first). The events are the task's
  `workvm.*` events of the workgroup scope, opened and verified like the chat; the operations are the first page of the
  task's list (`ensureOperations`). There is no release command: only the session can request or release its VM
  (decision UI-1 of KOR-29).
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, cast
from urllib.parse import urlencode

from agent_platform import vmsize
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.eventio import open_all, pull, rows_of
from agent_platform.hub import segment
from agent_platform.orgs import find_org
from agent_platform.sessions import OPERATIONS_LIMIT, session_row
from agent_platform.weblinks import task_url
from agent_runner.crypto.encoding import parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.log.state import WG

RUN_KIND = "workvm.run"
STATE_KIND = "workvm.state"
REQUEST_TYPE = "workvm.request"
RUN_STATES = ("running", "exited", "killed", "timed_out", "lost")
REASONS = ("released", "idle", "session_ended", "task_closed", "failed", "restart", "resized")
"""`resized`: the VM was replaced by a larger one for a job's resource declaration (ADR-390)."""
FINAL_STATES = frozenset({"succeeded", "failed", "expired", "duplicate", "denied", "rejected"})
START_TARGET_MS = 10_000
MAX_SAFE_INTEGER = 2**53 - 1

Check = Callable[[object], bool]


def _pattern(expression: str) -> Check:
    compiled = re.compile(expression)
    return lambda value: isinstance(value, str) and compiled.fullmatch(value) is not None


def _one_of(*values: object) -> Check:
    """`values.includes(value)` of JavaScript: `true` is not `1`."""
    return lambda value: any(type(value) is type(item) and value == item for item in values)


def _integer(low: int, high: int) -> Check:
    """`Number.isSafeInteger` within the bounds (a JSON `5.0` is the number 5, a boolean is no number)."""
    return lambda value: (
        (type(value) is int or (type(value) is float and value.is_integer())) and low <= cast(float, value) <= high
    )


def _text(limit: int) -> Check:
    """JSON Schema `maxLength` counts code points."""
    return lambda value: isinstance(value, str) and len(value) <= limit


def _nullable(check: Check) -> Check:
    return lambda value: value is None or check(value)


def _time(value: object) -> bool:
    try:
        parse_time(value)
    except CryptoError:
        return False
    return True


_COUNT = _integer(0, MAX_SAFE_INTEGER)
_WORKVM_ID = _pattern(r"wvm-[0-9a-f]{8}")
_UUID = _pattern(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


LOG_KEPT = ("machine", "nowhere")
"""Where the complete output of a run or job is kept (`kept` of a log reference): on its machine while that lives, or
nowhere - the hub stores no full log (ADR-080, addendum of 2026-12-12)."""


def _log_ref(value: object) -> bool:
    """`log_ref` of `contracts/ops/objects.json`: null, `{bytes, kept}` (since the ADR-080 addendum of 2026-12-12), or
    `{object_id, bytes, stored_bytes, truncated}` of a log the hub stored before (the kept bytes never more than the
    full output)."""
    if value is None:
        return True
    if isinstance(value, dict) and "object_id" not in value:
        return _matches(value, {"bytes": _COUNT, "kept": _one_of(*LOG_KEPT)})
    shape: Mapping[str, Check] = {
        "object_id": _UUID,
        "bytes": _COUNT,
        "stored_bytes": _COUNT,
        "truncated": _one_of(True, False),
    }
    return _matches(value, shape) and int(cast(dict[str, Any], value)["stored_bytes"]) <= int(
        cast(dict[str, Any], value)["bytes"]
    )


LOG_REF: Check = _log_ref
_SOURCE = _pattern(r"[^\x00-\x1f]{1,4190}:[0-9]{1,9}")
_NEED_SHAPE: Mapping[str, Check] = {
    "cpus": _integer(1, 256),
    "memory_mib": _integer(1, 4194304),
    "disk_gib": _nullable(_integer(1, 65536)),
    "sources": lambda value: isinstance(value, list) and 1 <= len(value) <= 16 and all(_SOURCE(item) for item in value),
}
OLD_SIZE: Check = _one_of(*vmsize.OLD_SIZES)
"""A size name of a record written before the VM packages (history only, `agent_platform.vmsize`)."""
PACKAGE_CPUS: Check = _one_of(*vmsize.STORED_SIZES)
"""The cores of a VM a record names: a size of any class (`agent_platform.vmsize.STORED_SIZES`, the enum of
`common.json#/$defs/vm_cpus`; 16 on class M5)."""
_RESOURCES_SHAPE: Mapping[str, Check] = {
    "declared": lambda value: value is None or _matches(value, _NEED_SHAPE),
    "reason": _one_of("declared", "not_declared", "enlarged", "requested"),
    "message": _pattern(r"[ -~]{1,1024}"),
}
_RESOURCES_OPTIONAL: Mapping[str, Check] = {
    "size": OLD_SIZE,
    "cpus": PACKAGE_CPUS,
    "memory_mib": _integer(1, 4194304),
    "disk_gib": _integer(1, 65536),
}


def _resources(value: object) -> bool:
    """`workvm_resources` of `contracts/ops/objects.json`: the size a job or a test run got and why (ADR-390): the
    cores (`cpus`, with `memory_mib` and `disk_gib`) of a record of the VM packages, the old size name of one written
    before (history); one of the two."""
    shape = optional(value, _RESOURCES_SHAPE, _RESOURCES_OPTIONAL)
    return _matches(value, shape) and ("size" in shape or "cpus" in shape)


RESOURCES: Check = _resources
"""The optional `resources` of a `workvm.run` and a `test.run` body."""

RUN_SHAPE: Mapping[str, Check] = {
    "workvm_id": _pattern(r"(wvm|mac)-[0-9a-f]{8}"),  # a command on a dedicated Mac names its mac_id (ADR-325)
    "job_id": _pattern(r"j-[0-9a-f]{12}"),
    "kind": _one_of("exec", "browse"),
    "command": _text(4096),
    "state": _one_of(*RUN_STATES),
    "exit_code": _nullable(_integer(0, 255)),
    "started_at": _time,
    "ended_at": _nullable(_time),
    "duration_ms": _COUNT,
    "output_bytes": _COUNT,
}

VM_STATES = ("created", "deleted", "starting", "stopped")
"""The states of `body_workvm_state` (contracts/events/objects.json)."""
COUNTED_STATES = ("created", "deleted")
"""The states the work VM panel reads: a VM is up from `created` until its `deleted` (the runtime reads every state,
`workvm_runtime`)."""

STATE_SHAPE: Mapping[str, Check] = {
    "workvm_id": _WORKVM_ID,
    "state": _one_of(*VM_STATES),
    "scope": _one_of("task", "session"),
    "cpus": _integer(1, 64),
    "memory_mib": _integer(512, 262144),
    "disk_gib": _integer(1, 4096),
    "implicit": _one_of(True, False),
    "reason": _nullable(_one_of(*REASONS)),
    "started_at": _time,
    "ended_at": _nullable(_time),
    "runtime_ms": _COUNT,
}


def _matches(body: object, shape: Mapping[str, Check]) -> bool:
    return isinstance(body, dict) and set(body) == set(shape) and all(shape[key](body[key]) for key in shape)


def optional(body: object, shape: Mapping[str, Check], extra: Mapping[str, Check]) -> Mapping[str, Check]:
    """`shape` with each optional field of `extra` that `body` holds."""
    present = {key: check for key, check in extra.items() if isinstance(body, dict) and key in body}
    return {**shape, **present}


COMMAND_MEASURES: Mapping[str, Check] = {
    "command_bytes": _COUNT,
    "command_sha256": _pattern(r"[0-9a-f]{64}"),
    "command_lines": _COUNT,
}
"""The whole command's size, SHA-256 and line count beside its program name in a `workvm.run` and a `test.run` body
(`stored_command`, owner decision of 2026-12-12); absent in events written before."""


def parse_run(body: object) -> dict[str, Any] | None:
    """A `workvm.run` body, or None when it does not follow the contract (`log` and `resources` are optional; `output`
    only in events written before 2026-12-12, the command's measures only in events written since: the hub stores
    no output and only the program name, owner decision of 2026-12-12)."""
    extra = {"log": LOG_REF, "resources": RESOURCES, "output": _text(65536), **COMMAND_MEASURES}
    shape = optional(body, RUN_SHAPE, extra)
    return cast(dict[str, Any], body) if _matches(body, shape) else None


STATE_OPTIONAL: Mapping[str, Check] = {"requested_at": _time, "size": OLD_SIZE}
"""The optional fields of a `workvm.state` body: when the request that obtained the VM came (ADR-477 section 6), and
the size name of a body written before the VM packages (history; a body written since names only its cores, memory
and disk)."""


def parse_state(body: object) -> dict[str, Any] | None:
    """A `workvm.state` body, or None when it does not follow the contract (`requested_at` and `size` are optional;
    `cpus` up to 64, as a VM of the old size names had up to 16 cores)."""
    shape = optional(body, STATE_SHAPE, STATE_OPTIONAL)
    return cast(dict[str, Any], body) if _matches(body, shape) else None


def output_truncated(run: Mapping[str, Any]) -> bool:
    """Whether the output is only the tail of the job's output (`output_bytes` counts the whole output in UTF-8); false
    for a run without stored output."""
    if "output" not in run:
        return False
    return len(str(run["output"]).encode("utf-8", "surrogatepass")) < int(run["output_bytes"])


def latest_runs(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """`events` (in timeline order) without the `workvm.run` events a later event of the same job replaces; events
    with an invalid body are kept."""
    seen: set[str] = set()
    kept: list[dict[str, Any]] = []
    for event in reversed(events):
        run = parse_run(event.get("body")) if event["kind"] == RUN_KIND else None
        if run is not None:
            if run["job_id"] in seen:
                continue
            seen.add(run["job_id"])
        kept.append(event)
    kept.reverse()
    return kept


def _ms(text: object) -> int:
    return int(parse_time(text).timestamp() * 1000)


def _by_vm(states: Iterable[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """Per work VM its `deleted` state if there is one, else its first state."""
    found: dict[str, Mapping[str, Any]] = {}
    for state in states:
        if state["workvm_id"] not in found or state["state"] == "deleted":
            found[state["workvm_id"]] = state
    return found


ENDED_STATES = ("deleted", "stopped")
"""The states that end a VM's running time: their `runtime_ms` counts."""


def _current(states: Iterable[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """Per work VM its newest state (in log order); a `deleted` state stays, nothing follows it."""
    found: dict[str, Mapping[str, Any]] = {}
    for state in states:
        if state["workvm_id"] not in found or found[state["workvm_id"]]["state"] != "deleted":
            found[state["workvm_id"]] = state
    return found


def workvm_runtime(states: Iterable[Mapping[str, Any]], now: int) -> dict[str, Any]:
    """The summed runtime (ms) of the work VMs of `states` (in log order), their number and whether one still runs - as
    the web's `workvmRuntime`: per VM its current state other than `starting`; a `deleted` or `stopped` one counts its
    `runtime_ms`, a `created` one the time since its `started_at`."""
    total = 0
    running = False
    vms = _current(state for state in states if state["state"] != "starting")
    for state in vms.values():
        if state["state"] in ENDED_STATES:
            total += int(state["runtime_ms"])
        else:
            running = True
            total += max(0, now - _ms(state["started_at"]))
    return {"ms": total, "vms": len(vms), "running": running}


def workvm_panel(
    states: Sequence[Mapping[str, Any]], requests: Sequence[Mapping[str, Any]], now: int
) -> dict[str, Any]:
    """The state of the session's work VM (`workvmPanel`): `states` are the session's state bodies, `requests` its
    `workvm.request` operations."""
    vms = _by_vm(states)
    last: Mapping[str, Any] | None = None
    for state in vms.values():
        if last is None or _ms(state["started_at"]) >= _ms(last["started_at"]):
            last = state
    running = next((state for state in vms.values() if state["state"] == "created"), None)
    idle = {"elapsed_ms": 0, "remaining_ms": 0, "overdue": False}
    if running is not None:
        return {"phase": "running", "vm": running, **idle}
    opened = [_ms(row["created_at"]) for row in requests if row["state"] not in FINAL_STATES]
    if opened:
        elapsed = max(0, now - min(opened))
        return {
            "phase": "starting",
            "vm": last,
            "elapsed_ms": elapsed,
            "remaining_ms": max(0, START_TARGET_MS - elapsed),
            "overdue": elapsed > START_TARGET_MS,
        }
    return {"phase": "none" if last is None else "deleted", "vm": last, **idle}


def now_ms() -> int:
    return int(time.time() * 1000)


def _requests(account: Account, task: str, session: str) -> list[dict[str, Any]]:
    """The `workvm.request` operations of `session` on the first page of the task's operations."""
    query = urlencode({"limit": OPERATIONS_LIMIT})
    answer = account.call("GET", f"/v1/tasks/{segment(task)}/operations?{query}")
    found = []
    for row in rows_of(answer, "operations"):
        if (row.get("task_id"), row.get("type"), row.get("session_id")) != (task, REQUEST_TYPE, session):
            continue
        if not isinstance(row.get("state"), str) or not _time(row.get("created_at")):
            continue
        found.append({key: row.get(key) for key in ("operation_id", "state", "error_code", "created_at")})
    return found


def session_workvm(account: Account, session: str) -> dict[str, Any]:
    row = session_row(account, session)["session"]
    wg, task = str(row["wg_id"]), row.get("task_id")
    if not isinstance(task, str):
        raise unverified("response_invalid")
    items, _last = pull(account, wg, {"kinds": f"{RUN_KIND},{STATE_KIND}", "task": task})
    org = find_org(account, wg)
    events, skipped = open_all(account, org, (WG, wg), items)
    invalid = 0
    states: list[tuple[object, dict[str, Any]]] = []
    runs: dict[str, dict[str, Any]] = {}
    own: set[str] = set()
    for event in sorted(events, key=lambda found: int(found["seq"])):
        if event.get("locked"):
            continue
        if event["task"] != task or event["kind"] not in (RUN_KIND, STATE_KIND):
            skipped += 1  # slipped in by the hub
            continue
        if event["kind"] == RUN_KIND:
            run = parse_run(event.get("body"))
            invalid += run is None
            if run is not None and event["session"] == session:
                own.add(run["workvm_id"])
                runs.pop(run["job_id"], None)
                runs[run["job_id"]] = run
            continue
        state = parse_state(event.get("body"))
        invalid += state is None
        if state is not None:
            states.append((event["session"], state))
            if event["session"] == session:
                own.add(state["workvm_id"])
    of_task = [state for _session, state in states]
    of_session = [state for state in of_task if state["workvm_id"] in own]
    now = now_ms()
    # the panel reads the created and deleted states; the runtime every state, as the web's `workvmRuntime`
    panel = workvm_panel(
        [state for state in of_session if state["state"] in COUNTED_STATES], _requests(account, task, session), now
    )
    task_runtime = workvm_runtime(of_task, now)
    ordered = sorted(enumerate(runs.values()), key=lambda pair: (-_ms(pair[1]["started_at"]), pair[0]))
    return {
        "session_id": session,
        "task_id": task,
        "url": task_url(account, org, task),  # the task's page (`agent_platform.weblinks`)
        **panel,
        "runtime": {
            "session_ms": workvm_runtime(of_session, now)["ms"],
            "task_ms": task_runtime["ms"],
            "vms": task_runtime["vms"],
            "running": task_runtime["running"],
        },
        "runs": [{**run, "output_truncated": output_truncated(run)} for _index, run in ordered],
        "locked": sum(1 for event in events if event.get("locked")),
        "invalid": invalid,
        "unverified": skipped,
    }


def _workvm(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return session_workvm(account, args.session)


def register(tree: Tree) -> None:
    group = tree.group("session", "sessions of tasks")
    sub = tree.command(
        group,
        "workvm",
        _workvm,
        "the session's work VM: state, size, runtime and runs",
        example="agent-platform session workvm --session <session_id>",
        words="arbeitsmaschine laufzeit grösse sitzung virtual machine runtime size runs",
    )
    sub.add_argument("--session", required=True)
