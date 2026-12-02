"""Desired sessions of `GET /v1/device/state` (03-api.md section 6.1, `contracts/api/device-state.response.json`).

The hub is untrusted (00-overview.md section 3, B2): only the fields the session step needs are read and each is
checked; a malformed list fails the step (`wire.ResponseInvalid`). Whether the device may act on a session is decided
against the verified membership log by the step, never by this list. `resume_from` and `vm_id_pref` (ADR-075 section 4)
are optional: absent, there is no previous session and no preferred VM. A preferred VM is only a preference: the VM
manager takes it only when it is a live VM of the session's workgroup. An older hub's `vm_new_allowed` is read past: no
fixed number of VMs per workgroup exists (ADR-075 addendum 2). `vm_dedicated` (ADR-112, optional, default false) marks
a session of a test workgroup: its task gets a fresh VM of its own (`VmManager.ensure_vm(dedicated=task)`,
`vm_choice`). `access` (ADR-818 section 5, optional) is the access order of the session: the model access the hub
decided for it, parsed by `model.orders.parse`; a malformed order fails the list like any other malformed field.
`binding` (ADR-791, optional) is the provider family and model the hub bound the session to (with its decision,
ADR-818 section 11); a malformed one fails the step like any other malformed field. A bound session is read with the
model of its binding as its required model (`model_id_pref`, `model_required`), whatever the entry's own fields say:
the runner executes the binding and decides nothing about it.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from agent_runner.model import orders
from agent_runner.reconcile import wire

SESSION_STATES = frozenset(
    {
        "requested",
        "vm_assigning",
        "vm_ready",
        "sandbox_ready",
        "agent_starting",
        "prompt_delivering",
        "working",
        "idle",
        "suspended",
        "resuming",
        "stopping",
        "stopped",
        "failed",
    }
)
PREFERENCES = frozenset({"auto", "subscription", "api_key", "platform"})
AGENT_KINDS = frozenset({"claude-code", "codex-app-server"})
_VM_ID_RE = re.compile(r"^vm-[0-9a-f]{8}$")


@dataclass(frozen=True)
class Desired:
    session_id: str
    task_id: str
    org_id: str
    wg_id: str
    state: str
    parent_session_id: str | None
    depth: int
    owner_id: str
    model_access_pref: str
    model_id_pref: str | None
    agent_kind: str = "claude-code"
    resume_from: str | None = None
    vm_id_pref: str | None = None
    vm_dedicated: bool = False
    """The session's workgroup is a test workgroup (ADR-112): its task runs in a fresh VM of its own."""
    model_required: bool = False
    """`model_id_pref` is a required model: the model chosen for the task (the hub's `model_required`, ADR-641 section
    2) or the `model_id` of a `subagent.request` (HOT-31). The hub orders only an access whose catalog allows that
    model, and the runner's check refuses any other (`model.ordered`); the session never runs silently on another
    model."""
    access: orders.Order | None = None
    """The access order of the session (the hub's `access`, ADR-818 section 5); None when the hub sent none."""
    bound_family: str | None = None
    """The provider family the session is bound to (`binding.family` of the hub, ADR-791), None while it is not bound:
    the hub orders only an access of that family, and the runner's check refuses any other (`model.access.serves`)."""
    bound_model_id: str | None = None
    """The model the session is bound to (`binding.model_id`), None for the family's default model."""


FAMILIES = frozenset({"claude", "openrouter"})


def _binding(value: object) -> tuple[str | None, str | None]:
    """`(family, model)` of the entry's `binding` (ADR-791), `(None, None)` when it has none."""
    if value is None:
        return None, None
    data = wire.obj(value, "sessions")
    model = data.get("model_id")
    return _text(data.get("family"), "sessions", FAMILIES), None if model is None else _text(model, "sessions")


def _text(value: object, what: str, allowed: frozenset[str] | None = None, *, maximum: int = 128) -> str:
    if not isinstance(value, str) or not 0 < len(value) <= maximum or (allowed is not None and value not in allowed):
        raise wire.ResponseInvalid(what)
    return value


def parse(item: object) -> Desired:
    data = wire.obj(item, "sessions")
    parent = data.get("parent_session_id")
    model = data.get("model_id_pref")
    depth = data.get("depth")
    if isinstance(depth, bool) or not isinstance(depth, int) or depth < 0:
        raise wire.ResponseInvalid("sessions")
    resume = data.get("resume_from")
    vm = data.get("vm_id_pref")
    if vm is not None and (not isinstance(vm, str) or not _VM_ID_RE.fullmatch(vm)):
        raise wire.ResponseInvalid("sessions")
    dedicated = data.get("vm_dedicated", False)
    if not isinstance(dedicated, bool):
        raise wire.ResponseInvalid("sessions")
    required = data.get("model_required", False)
    if not isinstance(required, bool):
        raise wire.ResponseInvalid("sessions")
    try:
        order = None if data.get("access") is None else orders.parse(data["access"])
    except ValueError:
        raise wire.ResponseInvalid("sessions") from None
    family, bound = _binding(data.get("binding"))
    if family is not None:
        # a bound session runs the model it is bound to, as a required model - the family's default for none -,
        # whatever the task and the owner name now (ADR-791; the hub decided its access for that model, ADR-818)
        model, required = bound, bound is not None
    return Desired(
        session_id=wire.uuid_text(data.get("session_id"), "sessions"),
        task_id=wire.uuid_text(data.get("task_id"), "sessions"),
        org_id=wire.uuid_text(data.get("org_id"), "sessions"),
        wg_id=wire.uuid_text(data.get("wg_id"), "sessions"),
        state=_text(data.get("state"), "sessions", SESSION_STATES),
        parent_session_id=None if parent is None else wire.uuid_text(parent, "sessions"),
        depth=depth,
        owner_id=wire.uuid_text(data.get("owner_id"), "sessions"),
        model_access_pref=_text(data.get("model_access_pref"), "sessions", PREFERENCES),
        model_id_pref=None if model is None else _text(model, "sessions"),
        agent_kind=_text(data.get("agent_kind", "claude-code"), "sessions", AGENT_KINDS),
        resume_from=None if resume is None else wire.uuid_text(resume, "sessions"),
        vm_id_pref=vm,
        vm_dedicated=dedicated,
        model_required=required,
        access=order,
        bound_family=family,
        bound_model_id=bound,
    )


def vm_choice(desired: Desired) -> dict[str, str]:
    """The extra argument of `ensure_vm` for the session: `dedicated` (its task) in a test workgroup (ADR-112)."""
    return {"dedicated": desired.task_id} if desired.vm_dedicated else {}


def desired_sessions(answer: Mapping[str, Any]) -> list[Desired]:
    return [parse(item) for item in wire.array(answer.get("sessions"), "sessions")]
