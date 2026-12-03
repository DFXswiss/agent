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
  text in the reader's language from the fields above;
- for `vm_disk_full` (ADR-541, `disk_details`) also `vm_id`, `disk_free_mib` and `disk_need_mib`, and the `cause`
  begins with the full disk.

Every text is printable ASCII and at most `TEXT_MAX` characters (the contract's bound for `details`); `log_text`
renders the fields except `cause` for the runner's fact line (`runner.session start_failed ... step=... fields=...`).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from agent_runner.guestlink.errors import GuestError, GuestRefused
from agent_runner.vm.room import DiskRoom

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


def disk_details(details: Mapping[str, object], vm_id: str, disk: DiskRoom) -> dict[str, object]:
    """The `details` of a start the guest refused while the VM's disk was short (`vm_disk_full`, ADR-541): those of
    the refusal plus `vm_id`, `disk_free_mib` and `disk_need_mib`, and a `cause` that says so first."""
    cause = f"The disk of VM {vm_id} was full ({disk.free_mib} MiB free, {disk.need_mib} MiB needed). "
    return {**details, "vm_id": vm_id, **disk.fields(), "cause": _text(cause + str(details.get("cause", "")))}


def log_text(details: Mapping[str, object] | None) -> str:
    """The details as fields of a fact line (empty without details); values without spaces."""
    if not details:
        return ""
    parts = []
    for key in ("step", "guest_error", "guest_status", "fields", "restored_from", "disk_free_mib", "disk_need_mib"):
        value = details.get(key)
        if value is not None:
            parts.append(f"{key}={str(value).replace(' ', ',')}")
    return " " + " ".join(parts) if parts else ""
