"""The subagent limits of the platform, from the last desired state (ADR-088 section 2).

The hub keeps the subagent limits as settings (`AGENT_HUB_SUBAGENT_MAX_DEPTH`, `…_TOTAL`, `…_RUNTIME_SECONDS`; 0 = no
limit) and sends them in the section `limits` of `GET /v1/device/state` (`{"api": 1, "subagent_max_depth",
"subagent_max_running" (always 0 since ADR-075 addendum 2: no number of subagents running at once; read past),
"subagent_max_total", "subagent_max_runtime_seconds"}`). The runner keeps
no copy: it reads the section of the desired state of the last reconcile (`SessionEnv.desired`) for the pre-check of
`subagent.request`, the runtime end of children, `get_context.limits` and the harness context.

- `of(desired)` / `current(context)`: the limits, None when the hub sent no valid section (an older hub): then the
  runner does no local pre-check (the hub decides, check H4) and shows the limits as unknown.
- `depth_refusal`, `total_refusal`: the sentence of a refusal (`limit_exceeded`) that names the limit, its value and
  the setting; None within the limit, without limits or for a limit of 0.
- No refusal for room (HOT-32): a child is never refused because its parent's VM is full - that would refuse running
  work. A new child takes another VM of the workgroup instead (`vm.lifecycle`, ADR-075 addendum 9); a resumed child
  stays on its own VM, which holds its conversation, and waits there for room - no child starts on a VM without its
  reserve (ADR-364 addendum 1). The room for subagents is also kept when a **new** task is placed: it goes to a VM
  only while one more task as large as the largest one there, subagents included, still fits (`vm.room`,
  05-runner.md section 3.3.1).
- The waiting bounds (E-92-V5, ADR-088 section 2): a hub of E-92-V5 also sends the optional
  `subagent_max_task_live` (`SubagentLimits.max_task_live`, the sessions of a task that have not ended) and
  `subagent_max_device_waiting` (`SubagentLimits.max_device_waiting`, the first children that wait without a device
  for the sessions of the parent's device): while the hub switch `child_anywhere` is on, a first child waits for a
  device only below both. They bound the admission of a waiting child, not the subagents in total or at once, so they
  are named apart from the other limits; an older hub sends neither, and then nothing names them.
- `denied_message(found)`: the sentence of a hub `denied` `limit_exceeded` of `subagent.request` with the current
  limits (the hub's answer does not name the limit); it names a waiting bound's setting and value only when the hub
  sent it.
- `values(found)`: `(depth, running, total, runtime, task_live, device_waiting)` for the harness line, None each when
  unknown (the last two also from a hub that sends none); `running` is 0 (no limit) whenever the limits are known.
- `context_limits(found, current_guest, waiting)`: `get_context.limits`; for a guest before ADR-088 (`guest_features`)
  the values are clamped into its former contract (depth at most 2, parallel at most 3, total at most 10, no nulls, no
  runtime; 0 or unknown is the former maximum), so the guest's own validation of the answer passes. The waiting
  bounds go only to a guest with `guest_features.WAITING_BOUNDS` (`waiting`; an older guest's contract refuses
  further fields) and only when the hub sent them.
- `OLD_GUEST_MAX_DEPTH`: such a guest also refuses a session deeper than 2 (its `POST /v1/sessions` contract), so the
  pre-check refuses a deeper child on its VM.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

SECTION = "limits"
SERVICE_ATTRIBUTE = "session_service"
"""`sessions.service.ATTRIBUTE` (not imported: the session start reads this module; a test compares them)."""
FIELDS = ("subagent_max_depth", "subagent_max_total", "subagent_max_runtime_seconds")
TASK_LIVE = "subagent_max_task_live"
"""An optional field of the section (E-92-V5), absent from an older hub."""
DEVICE_WAITING = "subagent_max_device_waiting"
"""An optional field of the section (E-92-V5), absent from an older hub."""
Values = tuple[int | None, int | None, int | None, int | None, int | None, int | None]
"""`values`: depth, running, total, runtime, task_live, device_waiting."""
OLD_GUEST_MAX_DEPTH = 2
OLD_GUEST_MAX_PARALLEL = 3
OLD_GUEST_MAX_TOTAL = 10


@dataclass(frozen=True)
class SubagentLimits:
    """The settings of the hub; 0 = no limit (`max_task_live` and `max_device_waiting` are never 0). There is no number
    of subagents running at once (ADR-075 addendum 2): an older hub's `subagent_max_running` is read past, and no
    subagent is refused for the room of a VM (HOT-32: a new one takes another VM of the workgroup, ADR-075 addendum 9;
    the placement of new tasks keeps a reserve, `vm.room`)."""

    max_depth: int
    max_total: int
    max_runtime_seconds: int
    max_task_live: int | None = None
    """`subagent_max_task_live` (E-92-V5): while the hub's switch `child_anywhere` is on, a first child waits for a
    device only while its task has fewer sessions that have not ended; None from a hub that sends none. Only the hub
    enforces it (a denied `limit_exceeded`); the runner names it in that answer (`denied_message`), in
    `get_context.limits` and in the harness line."""
    max_device_waiting: int | None = None
    """`subagent_max_device_waiting` (E-92-V5): likewise, a first child waits for a device only while fewer first
    children of the sessions of its parent's device wait without a device; None from a hub that sends none, enforced and
    named as `max_task_live`."""


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def of(desired: Mapping[str, Any] | None) -> SubagentLimits | None:
    """The limits of the desired state; None without a valid section `limits` (an older hub)."""
    found = None if desired is None else desired.get(SECTION)
    if not isinstance(found, Mapping):
        return None
    api = found.get("api")
    numbers = [_count(found.get(name)) for name in FIELDS]
    if not isinstance(api, int) or isinstance(api, bool) or api < 1:
        return None
    depth, total, runtime = numbers
    if depth is None or total is None or runtime is None:
        return None
    # optional, and never 0 (E-92-V5)
    task_live = _count(found.get(TASK_LIVE)) or None
    device_waiting = _count(found.get(DEVICE_WAITING)) or None
    return SubagentLimits(
        max_depth=depth,
        max_total=total,
        max_runtime_seconds=runtime,
        max_task_live=task_live,
        max_device_waiting=device_waiting,
    )


def current(context: Any) -> SubagentLimits | None:
    """The limits of the last desired state the session area keeps; None before the first reconcile or without them."""
    service = getattr(context, SERVICE_ATTRIBUTE, None)
    env = getattr(service, "env", None)
    return of(getattr(env, "desired", None))


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def depth_refusal(found: SubagentLimits | None, parent_depth: int) -> str | None:
    if found is None or not found.max_depth or parent_depth + 1 <= found.max_depth:
        return None
    return (
        f"Subagents may be nested at most {_plural(found.max_depth, 'level')} deep, the limit of this platform"
        " (setting subagent_max_depth). Do this work in this session or let a subagent of a lower level request it."
    )


def old_guest_depth_refusal(parent_depth: int) -> str | None:
    """A child deeper than the former contract allows on a VM whose guest is older than ADR-088."""
    if parent_depth + 1 <= OLD_GUEST_MAX_DEPTH:
        return None
    return (
        f"Subagents may be nested at most {OLD_GUEST_MAX_DEPTH} levels deep on the computer of this task until it runs"
        " the current guest version. Do this work in this session."
    )


def total_refusal(found: SubagentLimits | None, total: int) -> str | None:
    if found is None or not found.max_total or total < found.max_total:
        return None
    return (
        f"This task already started {_plural(found.max_total, 'subagent')}, the limit of this platform (setting"
        " subagent_max_total). A subagent that ended counts as well, so an end frees no place. subagent.instruct still"
        " reaches a subagent of this session that has not ended."
    )


def waiting_phrase(task_live: int | None, device_waiting: int | None) -> str | None:
    """The admission of a child that waits for a device in words (module docstring), None when the hub sent neither
    bound. The runner's and the guest's harness line use the same words (`agent_runner.sessions.harness`)."""
    bounds: list[str] = []
    if task_live is not None:
        bounds.append(f"{task_live} live sessions of its task")
    if device_waiting is not None:
        bounds.append(f"{device_waiting} waiting subagents of its parent's device")
    return f"a subagent waits for a device only below {' and '.join(bounds)}" if bounds else None


def _phrases(found: SubagentLimits) -> list[str]:
    phrases = [
        f"depth {found.max_depth}" if found.max_depth else "no depth limit",
        f"{found.max_total} per task" if found.max_total else "no limit per task",
        f"runtime at most {found.max_runtime_seconds} s" if found.max_runtime_seconds else "no runtime limit",
    ]
    waiting = waiting_phrase(found.max_task_live, found.max_device_waiting)
    return phrases if waiting is None else [*phrases, waiting]


def _settings(found: SubagentLimits | None) -> list[str]:
    """The settings `denied_message` names: depth and total always, a waiting bound only when the hub sent it."""
    named = ["subagent_max_depth", "subagent_max_total"]
    if found is not None and found.max_task_live is not None:
        named.append(TASK_LIVE)
    if found is not None and found.max_device_waiting is not None:
        named.append(DEVICE_WAITING)
    return named


def denied_message(found: SubagentLimits | None) -> str:
    """The answer to a hub `denied` `limit_exceeded` of `subagent.request` (module docstring)."""
    current_values = "not known on this device" if found is None else ", ".join(_phrases(found))
    return (
        f"A subagent limit of this platform is reached (settings {', '.join(_settings(found))}; current limits:"
        f" {current_values}). Stop a subagent with subagent.stop or wait until one ends."
    )


def values(found: SubagentLimits | None) -> Values:
    if found is None:
        return None, None, None, None, None, None
    # 0: no number running at once
    return found.max_depth, 0, found.max_total, found.max_runtime_seconds, found.max_task_live, found.max_device_waiting


def _clamped(value: int | None, maximum: int) -> int:
    return maximum if not value else min(value, maximum)


def context_limits(found: SubagentLimits | None, current_guest: bool, waiting: bool = False) -> dict[str, int | None]:
    """`get_context.limits` (module docstring); `waiting`: the guest has `guest_features.WAITING_BOUNDS`."""
    depth, running, total, runtime, task_live, device_waiting = values(found)
    if not current_guest:
        return {
            "subagent_max_depth": _clamped(depth, OLD_GUEST_MAX_DEPTH),
            "subagent_max_parallel": _clamped(running, OLD_GUEST_MAX_PARALLEL),
            "subagent_max_total": _clamped(total, OLD_GUEST_MAX_TOTAL),
        }
    out: dict[str, int | None] = {
        "subagent_max_depth": depth,
        "subagent_max_parallel": running,
        "subagent_max_total": total,
        "subagent_max_runtime_seconds": runtime,
    }
    if waiting:
        # optional: only the bounds the hub sent (E-92-V5); an absent one stays absent, never null
        out |= {name: value for name, value in ((TASK_LIVE, task_live), (DEVICE_WAITING, device_waiting)) if value}
    return out
