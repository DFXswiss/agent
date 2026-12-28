"""The work VM of a session (11-agent-access.md section 8.4, 13-work-vm.md sections 8 and 10, ADR-059; twin of
`web/src/core/chat/workvm.ts`, `ui/screens/session/WorkvmPanel.tsx` and `WorkvmRuntime.tsx`).

- a work VM is not logged (ADR-3022): no event names its start, its end or its commands. What the platform keeps of one
  is its measured use (`workvms` of `GET /v1/tasks/{task}/consumption`, ADR-477);
- `parse_run`: a decrypted `workvm.run` body of an event written before that, checked against
  `contracts/events/objects.json` (every field required except the optional ones, no other field); anything else is
  None and counted as `invalid` (the web shows a neutral row instead);
- `latest_runs`: of the `workvm.run` events of one job only the latest is kept (the final one replaces the running
  one), as in the chat timeline;
- `session workvm --session`: the session panel of the web: the phase of the session's work VM (`starting` while a
  `workvm.request` operation of the session is open, with the countdown to the 10 s target; else `measured` once the
  hub measured one of the session, with its newest row as `vm` and `last_at` as the time of the last measurement;
  else `none`, which says only that nothing was measured) and the measured runtime of the session's and of the task's
  work VMs (the header). The hub lists at most the 1,000 work VMs of the task measured last (its sums count all):
  beyond them `runtime.partial` is true, `session_ms` is the least it was, and `none` becomes `unlisted`. The
  operations are the first page of the task's list (`ensureOperations`). There is no
  release command: only the session can request or release its VM (decision UI-1 of KOR-29).
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping, Sequence
from typing import Any, cast
from urllib.parse import urlencode

from agent_platform import vmsize
from agent_platform.account import Account, unverified
from agent_platform.commands import Context, Tree
from agent_platform.eventio import rows_of
from agent_platform.hub import segment
from agent_platform.orgs import find_org
from agent_platform.sessions import OPERATIONS_LIMIT, session_row
from agent_platform.weblinks import task_url
from agent_runner.crypto.encoding import parse_time
from agent_runner.crypto.errors import CryptoError

RUN_KIND = "workvm.run"
REQUEST_TYPE = "workvm.request"
RUN_STATES = ("running", "exited", "killed", "timed_out", "lost")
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


def workvm_panel(rows: Sequence[Mapping[str, Any]], requests: Sequence[Mapping[str, Any]], now: int) -> dict[str, Any]:
    """The state of the session's work VM (`workvmPanel`): `rows` are the session's measured work VMs, `requests` its
    `workvm.request` operations."""
    last = max(rows, key=lambda row: (_ms(row["last_at"]), str(row["workvm_id"])), default=None)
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
    phase = "none" if last is None else "measured"
    return {"phase": phase, "vm": last, "elapsed_ms": 0, "remaining_ms": 0, "overdue": False}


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


def _measured(account: Account, task: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The summary of the task's consumption and its rows of measured work VMs."""
    answer = account.call("GET", f"/v1/tasks/{segment(task)}/consumption")
    total = answer.get("total")
    if (
        answer.get("task_id") != task
        or not isinstance(total, dict)
        or not all(_COUNT(total.get(name)) for name in ("workvms", "workvm_measured_ms"))
    ):
        raise unverified("response_invalid")
    rows = rows_of(answer, "workvms")
    if not all(
        _WORKVM_ID(row.get("workvm_id")) and _COUNT(row.get("measured_ms")) and _time(row.get("last_at"))
        for row in rows
    ):
        raise unverified("response_invalid")
    return total, rows


def session_workvm(account: Account, session: str) -> dict[str, Any]:
    row = session_row(account, session)["session"]
    wg, task = str(row["wg_id"]), row.get("task_id")
    if not isinstance(task, str):
        raise unverified("response_invalid")
    total, rows = _measured(account, task)
    own = [vm for vm in rows if vm.get("session_id") == session]
    partial = total["workvms"] > len(rows)  # the hub's list left work VMs of the task out
    panel = workvm_panel(own, _requests(account, task, session), now_ms())
    if partial and panel["phase"] == "none":
        panel["phase"] = "unlisted"
    return {
        "session_id": session,
        "task_id": task,
        "url": task_url(account, find_org(account, wg), task),  # the task's page (`agent_platform.weblinks`)
        **panel,
        "runtime": {
            "session_ms": sum(int(vm["measured_ms"]) for vm in own),
            "task_ms": total["workvm_measured_ms"],
            "vms": total["workvms"],
            "partial": partial,
        },
    }


def _workvm(account: Account, args: Any, context: Context) -> dict[str, Any]:
    return session_workvm(account, args.session)


def register(tree: Tree) -> None:
    group = tree.group("session", "sessions of tasks")
    sub = tree.command(
        group,
        "workvm",
        _workvm,
        "the session's work VM: start, measured runtime, CPU and memory",
        example="agent-platform session workvm --session <session_id>",
        words="arbeitsmaschine laufzeit grösse sitzung virtual machine runtime cpu memory measured",
    )
    sub.add_argument("--session", required=True)
