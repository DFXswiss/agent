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
- `restored_from`: the checkpoint the request restored (`restore.object_id`), when it restored one;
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
}


def vm_details(code: str, name: str | None) -> dict[str, object] | None:
    """The `details` of a start refused at the step `vm` for lack of capacity (`capacity_exhausted` with the refused
    resource `name`, `vm.lifecycle.VmManager._refuse`; 2026-12-15: a subagent refused for the disk ended as a bare
    `failed`): `step` `vm`, `capacity` the resource and `cause`, one English sentence of both. None for any other
    failure; where the session goes next is the hub's decision, not the device's: a main session gets its next attempt
    (`agent_hub.sessions.retry`), a child session ends with this failure (a next attempt for it is the follow-up pull
    request 1310)."""
    if code != "capacity_exhausted":
        return None
    resource = _text(name) if name else "unknown"
    text = CAPACITY_TEXT.get(resource, f"capacity for its VM ({resource})")
    cause = f"The device had no {text} (capacity_exhausted, {resource})."
    return {"step": "vm", "capacity": resource, "cause": _text(cause)}


def log_text(details: Mapping[str, object] | None) -> str:
    """The details as fields of a fact line (empty without details); values without spaces."""
    if not details:
        return ""
    parts = []
    for key in ("step", "capacity", "guest_error", "guest_status", "fields", "restored_from"):
        value = details.get(key)
        if value is not None:
            parts.append(f"{key}={str(value).replace(' ', ',')}")
    return " " + " ".join(parts) if parts else ""
