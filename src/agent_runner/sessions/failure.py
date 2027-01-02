"""Why a start failed, readable at the task (03-api.md section 10, `events/session.status` `details`).

The failure reason of a session is a closed code (`contracts/enums/session-failure-reasons.json`); `sandbox_failed`
alone does not say what the guest refused. `guest_details(step, error, restore=...)` gives the flat, non-confidential
`details` of the `session.status` event `{state: "failed", reason, details}` that `sessions.events.fail` writes into the
task's chat, which the web and `task show` read:

- `step`: the call of the guest that failed (`create_session`, `credential`);
- `guest_error`: the guest's error code (`request_invalid`, `sandbox_failed`, ...), or the client's code without one
  (`guest_protocol`, ...); `guest_status`: the HTTP status (null without one);
- `fields`: the JSON pointers the guest named for a request that failed its schema (`GuestRefused.pointers`), joined
  with spaces - field names of the runner's own request, never a value; the root pointer (the request itself, e.g. a
  missing field) is left out;
- `decision_missing`, `vm_fault`, `capacity`: at the step `vm`, the decision the hub left out (`sessions.vm`), what the
  device found wrong with the VM the hub named, or the resource it had no room in (`vm_details`);
- `restored_from`: the checkpoint the request restored (`restore.object_id`), when it restored one;
- `model_guest_change`: at the step `model`, the guest change the session's required model needs and the VM's golden
  lacks (`model_details`); a failure at that step never counts against a restored checkpoint (`model_step`);
- `cause`: one English sentence of all that, for the tool (`task show` returns the event); the web composes its own
  text in the reader's language from the fields above.

Every text is printable ASCII and at most `TEXT_MAX` characters (the contract's bound for `details`); `log_text`
renders the fields except `cause` for the runner's fact line (`runner.session start_failed ... step=... fields=...`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from agent_runner.guestlink.errors import GuestError, GuestRefused
from agent_runner.vm import named

TEXT_MAX = 256
_PRINTABLE_RE = re.compile(r"[^ -~]")
STEP_TEXT = {"create_session": "the session request", "credential": "the session credential"}


def _text(value: str) -> str:
    return _PRINTABLE_RE.sub("?", value)[:TEXT_MAX]


def restored_object(request: Mapping[str, Any] | None) -> str | None:
    """The checkpoint a create request restores, None without one."""
    restore = None if request is None else request.get("restore")
    found = restore.get("object_id") if isinstance(restore, Mapping) else None
    return found if isinstance(found, str) else None


def guest_details(step: str, error: GuestError, *, restore: str | None = None) -> dict[str, object]:
    """The `details` of a start that failed at the guest (module docstring)."""
    code = error.error if isinstance(error, GuestRefused) else error.code
    pointers = tuple(pointer for pointer in error.pointers if pointer) if isinstance(error, GuestRefused) else ()
    details: dict[str, object] = {"step": step, "guest_error": _text(code), "guest_status": error.status}
    status = "" if error.status is None else f"HTTP {error.status} "
    cause = f"The VM refused {STEP_TEXT.get(step, step)} ({status}{code})"
    if pointers:
        details["fields"] = _text(" ".join(pointers))
        cause += f" at {' '.join(pointers)}"
    if restore is not None:
        details["restored_from"] = restore
        cause += f"; the start restored the saved state {restore}"
    details["cause"] = _text(cause + ".")
    return details


CAPACITY_TEXT = {
    "disk": "disk space for its VM",
    "memory": "memory for its VM",
    "turn": "room for its VM while requests of another kind go first",
    "golden": "image for its VM yet",
}
VM_TEXT = {
    "instance_missing": "The VM the hub named is not on the device",
    "vm_foreign": "The VM the hub named belongs to another workgroup or task",
    "vm_moved": "The hub named another VM than the one that holds the conversation of this subagent",
    "guest_unsupported": "The guest of the VM the hub named is older than this runner supports",
}


def vm_details(code: str, name: str | None) -> dict[str, object] | None:
    """The `details` of a start or resume refused at the step `vm` (`vm.lifecycle.VmManager.ensure_vm`), each with
    `cause`, one English sentence: for lack of capacity (`capacity_exhausted`) `capacity`, the refused resource `name`;
    without a VM in the hub's order `decision_missing` `sessions.vm` (ADR-820 section 4, rule E-110); for a named VM
    the device cannot use `vm_fault`, what it found. None without a name. Where the session goes next is the hub's
    decision, not the device's."""
    if code != "capacity_exhausted":
        if name is None:
            return None
        if name == named.MISSING:
            cause = f"The hub named no VM for this session (decision_missing {name})."
            return {"step": "vm", "decision_missing": name, "cause": cause}
        cause = f"{VM_TEXT.get(name, 'The VM the hub named could not be used')} ({code}, {name})."
        return {"step": "vm", "vm_fault": _text(name), "cause": _text(cause)}
    resource = _text(name) if name else "unknown"
    text = CAPACITY_TEXT.get(resource, f"capacity for its VM ({resource})")
    cause = f"The device had no {text} (capacity_exhausted, {resource})."
    return {"step": "vm", "capacity": resource, "cause": _text(cause)}


MODEL_GUEST_CHANGE = "model_guest_change"
"""The detail of a start failure whose model the agent program of the VM's golden does not know."""
MODEL_STEP = "model"
"""The step of a start failure decided at the session's model (`model_details`; the hub's missing decision,
`sessions.start._hub_value`)."""


def model_step(details: Mapping[str, object] | None) -> bool:
    """The failure was decided at the step `model` (`MODEL_STEP`): the VM's golden lacks the guest change of the
    session's model, or the hub named no decision the model needs. Both are decided before the request of that attempt
    reaches the guest, so no checkpoint restored into the session caused them - also not one an earlier attempt of the
    same start restored: `sessions.events.fail` neither marks that checkpoint nor names it to the hub
    (decisions/CLI-355.md decision 9, amendment of 2026-12-23)."""
    return details is not None and details.get("step") == MODEL_STEP


def model_details(model: str, change: str) -> dict[str, object]:
    """The `details` of a start refused at the step `model` because the agent program of the VM's golden does not know
    its required model (`sessions.start.known_model`, decisions/CLI-355.md decision 9, amendment): `step` `model`,
    `model_guest_change` the guest change the model needs and `cause`, one English sentence of both; each text within
    the contract's bound (`_text`), whatever the length of the hub's model ID and change name."""
    cause = (
        f"The agent program of this VM's golden does not know the model {model}: it needs the guest change {change}"
        " (decisions/CLI-355.md decision 9)."
    )
    return {"step": MODEL_STEP, MODEL_GUEST_CHANGE: _text(change), "cause": _text(cause)}


def change_details(change: str) -> dict[str, object]:
    """The `details` of a start refused at the step `vm` because the guest of the VM made for it lacks the guest change
    the hub named for the session (`sessions.start`, `Desired.guest_change`): the device's golden is older."""
    cause = f"The device's VMs cannot run this session yet: their guest lacks the change {change}."
    return {"step": "vm", "guest_change": _text(change), "cause": _text(cause)}


def log_text(details: Mapping[str, object] | None) -> str:
    """The details as fields of a fact line (empty without details); values without spaces."""
    if not details:
        return ""
    parts = []
    for key in (
        "step",
        "decision_missing",
        "vm_fault",
        "capacity",
        "guest_error",
        "guest_status",
        "fields",
        "restored_from",
    ):
        value = details.get(key)
        if value is not None:
            parts.append(f"{key}={str(value).replace(' ', ',')}")
    return " " + " ".join(parts) if parts else ""
