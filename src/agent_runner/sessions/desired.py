"""Desired sessions of `GET /v1/device/state` (03-api.md section 6.1, `contracts/api/device-state.response.json`).

The hub is untrusted (00-overview.md section 3, B2): only the fields the session step needs are read and each is
checked; a malformed list fails the step (`wire.ResponseInvalid`). Whether the device may act on a session is decided
against the verified membership log by the step, never by this list. `resume_from` and `vm_id_pref` (ADR-075 section 4)
are optional: absent, there is no previous session and no preferred VM. A preferred VM is only a preference: the VM
manager takes it only when it is a live VM of the session's workgroup. An older hub's `vm_new_allowed` is read past: no
fixed number of VMs per workgroup exists (ADR-075 addendum 2). `vm_dedicated` (ADR-112, optional, default false) marks
a session of a test workgroup: its task gets a fresh VM of its own (`VmManager.ensure_vm(dedicated=task)`,
`vm_choice`). `vm_cpus` (required; a size of the device class's table, 1, 2, 4, 8, 12 on M6 and 1, 2, 4, 8, 16 on M5,
with RAM and disk from that row; `agent_runner.vm_size`) is the size of a new workgroup VM for the session:
its workgroup's `session_vm_cpus`, which the hub owns; an entry without it, or with other cores, fails the list like
any other malformed field (there is no default size). `access` (ADR-818 section 5, optional) is the access order of
the session: the model access the hub decided for it, parsed by `model.orders.parse`; a malformed order fails the
list like any other malformed field. `binding` (ADR-791, optional) is the provider family and model the hub bound the
session to (with its decision, ADR-818 section 11); a malformed one fails the step like any other malformed field. A
bound session is read with the model of its binding as its required model (`model_id_pref`, `model_required`),
whatever the entry's own fields say:
the runner executes the binding and decides nothing about it. `agent_program` (ADR-1027, optional) is the program the
session's task is pinned to; every start and resume names it to the guest (`program_fields`), an unknown name fails
the list. `compact_tokens` (ADR-5798, optional) is at how many tokens of context the session compacts: the hub's decision, handed
to the guest of every start and resume. `program` (rule E-76, optional) is the hub's decision for a session of a further program - its model, the
family's allow-list and the tool lists (`Program`); the runner carries it over and chooses nothing.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from agent_runner import vm_size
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
_VM_ID_RE = re.compile(r"^vm-[0-9a-f]{8}$")
_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")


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
    vm_cpus: int | None
    """The cores of a new workgroup VM for the session (the hub's `vm_cpus`: its workgroup's `session_vm_cpus`, a size
    of the device's class with the RAM and disk of its row, `agent_runner.vm_size`); a running VM of another size keeps
    its sessions. Every entry of the hub names it, and the registration answer of a child names it as
    `child_vm_cpus`; None only for a session the hub does not list whose size the hub named nowhere (no
    `child_vm_cpus`, no listed entry of its workgroup, `workgroup_cpus`): `ensure_vm` then gives it only its own or its
    parent's VM and starts no new VM (`vm_start_failed` `vm_size_invalid`) - never one of the pool's size."""
    resume_from: str | None = None
    vm_id_pref: str | None = None
    vm_dedicated: bool = False
    """The session's workgroup is a test workgroup (ADR-112): its task runs in a fresh VM of its own."""
    model_required: bool = False
    """`model_id_pref` is a required model: the model chosen for the task (the hub's `model_required`, ADR-641 section
    2) or the model the hub decided for a `subagent.request` that named a `model_id` (HOT-31): that `model_id`, or the
    base's model of Review 2 the hub put in its place (ADR-1882 amendment of 2026-12-23, `subagents.controller.
    child_desired`, `subagents.remote.decided_model`). The hub orders only an access whose catalog allows that
    model, and the runner's check refuses any other (`model.ordered`); the session never runs silently on another
    model."""
    access: orders.Order | None = None
    """The access order of the session (the hub's `access`, ADR-818 section 5); None when the hub sent none."""
    bound_family: str | None = None
    """The provider family the session is bound to (`binding.family` of the hub, ADR-791), None while it is not bound:
    the hub orders only an access of that family, and the runner's check refuses any other (`model.access.serves`)."""
    bound_model_id: str | None = None
    """The model the session is bound to (`binding.model_id`), None for the family's default model."""
    agent_program: str | None = None
    """The agent program the session's task is pinned to (the hub's `agent_program`, ADR-1027 owner decision 6), None
    for a task that is not pinned: every start and resume of the session names it to the guest (`program_fields`),
    which runs exactly that program or refuses - never another one."""
    program: Program | None = None
    """The hub's decision for a session of a further agent program (the hub's `program`, rule E-76), None for every
    other session."""
    guest_change: str | None = None
    """The guest contract change the hub names that the guest of the session's VM must hold (the hub's `guest_change`,
    `agent_hub.agents.session_decisions`), None when it names none: the start goes to no other VM (`sessions.start`)."""
    compact_tokens: int | None = None
    """At how many tokens of context the session compacts its conversation (the hub's `compact_tokens`, ADR-5798), None
    for its program's own default (`sessions.start.model_body`)."""


@dataclass(frozen=True)
class Program:
    """The hub's `program` of a session of a further agent program (`agent_hub.agents.programs`): the model it runs
    (None: the program's own default), the provider family's allow-list with each model's context window, and the tool
    lists of the guest's start. The runner carries them over and chooses nothing: no catalog of the first program and
    no model choice of its own applies to such a session (`agent_runner.model.ordered`)."""

    model_id: str | None
    models_allowed: tuple[tuple[str, int], ...]
    permitted_kinds: tuple[str, ...]
    disabled_tools: tuple[str, ...]

    def models(self) -> list[dict[str, Any]]:
        """`models_allowed` of the relay form (`model.relay.placeholder`)."""
        return [{"model_id": model, "context_window": window} for model, window in self.models_allowed]

    def tools(self) -> dict[str, list[str]]:
        """`tools` of the guest's start (`guest/sessions-create.request.json`)."""
        return {"permitted_kinds": list(self.permitted_kinds), "disabled_tools": list(self.disabled_tools)}


FAMILIES = frozenset({"claude", "openrouter"})
FIRST_PROGRAM = "claude-code"
PROGRAMS = frozenset({FIRST_PROGRAM, "codex-app-server", "antigravity-cli"})
"""The agent programs of ADR-1027 (`agent_hub.agents.combinations.PROGRAMS`); any other name fails the list."""


def program_fields(desired: Desired) -> dict[str, Any]:
    """The field of a guest start or resume request that names the session's agent program (ADR-1027): `agent_program`
    for a task pinned to another program than the first one; none for the first program and for a task that is not
    pinned - the guest's absent is the first program (`guest/sessions-create.request.json`), so a golden from before
    ADR-1027, whose closed request schema does not know the field, keeps starting the first program's sessions."""
    if desired.agent_program is None or desired.agent_program == FIRST_PROGRAM:
        return {}
    fields: dict[str, Any] = {"agent_program": desired.agent_program}
    if desired.program is not None:
        # the hub's tool lists (rule E-76): without them the guest refuses the start (`decision_missing`)
        fields["tools"] = desired.program.tools()
    return fields


MIN_COMPACT_TOKENS, MAX_COMPACT_TOKENS = 100_000, 10_000_000
"""The bounds of `compact_tokens` in the contracts."""


def compact_tokens(value: object) -> int | None:
    """`compact_tokens` of an entry or `child_compact_tokens` of a registration answer, None without one;
    `wire.ResponseInvalid`, a ValueError, for any other form."""
    if value is None:
        return None
    if type(value) is not int or not MIN_COMPACT_TOKENS <= value <= MAX_COMPACT_TOKENS:
        raise wire.ResponseInvalid("sessions")
    return value


def _names(value: object) -> tuple[str, ...]:
    items = wire.array(value, "sessions")
    if len(items) > 64 or not all(isinstance(item, str) and _NAME_RE.fullmatch(item) for item in items):
        raise wire.ResponseInvalid("sessions")
    return tuple(items)


def _program(value: object) -> Program | None:
    """`program` of the entry (the hub's decision for a further program), None when it has none."""
    if value is None:
        return None
    data = wire.obj(value, "sessions")
    model = data.get("model_id")
    allowed: list[tuple[str, int]] = []
    for item in wire.array(data.get("models_allowed"), "sessions"):
        entry = wire.obj(item, "sessions")
        window = entry.get("context_window")
        if isinstance(window, bool) or not isinstance(window, int) or window < 1:
            raise wire.ResponseInvalid("sessions")
        allowed.append((_text(entry.get("model_id"), "sessions"), window))
    if not allowed:
        raise wire.ResponseInvalid("sessions")
    return Program(
        model_id=None if model is None else _text(model, "sessions"),
        models_allowed=tuple(allowed),
        permitted_kinds=_names(data.get("permitted_kinds")),
        disabled_tools=_names(data.get("disabled_tools")),
    )


def named_program(value: object) -> tuple[str, Program] | None:
    """`child_program` of a registration answer (`api/device-operations.response.json`): the program of a child this
    device starts before a device state lists it, and the hub's decision for it, as the child's entry names them
    (`agent_program`, `program`); None without one - the child runs the first program. `wire.ResponseInvalid`, a
    ValueError, for any other form."""
    if value is None:
        return None
    data = wire.obj(value, "sessions")
    found = _program(data.get("program"))
    if found is None or set(data) != {"agent_program", "program"}:
        raise wire.ResponseInvalid("sessions")
    return _text(data["agent_program"], "sessions", PROGRAMS), found


def with_program(desired: Desired, named: tuple[str, Program] | None) -> Desired:
    """The start of a child the hub does not list yet on the program its registration answer named (`child_program`):
    the program's model is the hub's, a required one, exactly as the child's entry of the device state names it. None:
    unchanged."""
    if named is None:
        return desired
    program, decision = named
    return replace(
        desired,
        agent_program=program,
        program=decision,
        model_id_pref=decision.model_id,
        model_required=decision.model_id is not None,
    )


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
    try:
        cpus = vm_size.cpus(data.get("vm_cpus"))  # required: no default size (`vm_size_invalid`)
    except vm_size.VmSizeInvalid:
        raise wire.ResponseInvalid("sessions") from None
    required = data.get("model_required", False)
    if not isinstance(required, bool):
        raise wire.ResponseInvalid("sessions")
    try:
        order = None if data.get("access") is None else orders.parse(data["access"])
    except ValueError:
        raise wire.ResponseInvalid("sessions") from None
    family, bound = _binding(data.get("binding"))
    program = data.get("agent_program")
    change = data.get("guest_change")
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
        vm_cpus=cpus,
        resume_from=None if resume is None else wire.uuid_text(resume, "sessions"),
        vm_id_pref=vm,
        vm_dedicated=dedicated,
        model_required=required,
        access=order,
        bound_family=family,
        bound_model_id=bound,
        agent_program=None if program is None else _text(program, "sessions", PROGRAMS),
        program=_program(data.get("program")),
        guest_change=None if change is None else _text(change, "sessions"),
        compact_tokens=compact_tokens(data.get("compact_tokens")),
    )


def vm_size_choice(desired: Desired) -> dict[str, Any]:
    """The size arguments of `ensure_vm` for the session: the cores of a new VM (`cpus`, the hub's `vm_cpus`), or
    `size_named` False when the hub named no size for it (`Desired.vm_cpus` None): no new VM then, never one of the
    pool's size (Review 2 of #1085)."""
    return {"size_named": False} if desired.vm_cpus is None else {"cpus": desired.vm_cpus}


def vm_program(desired: Desired) -> dict[str, Any]:
    """The argument `program` of `ensure_vm`: the session's agent program, left out where the hub named none."""
    return {} if desired.agent_program is None else {"program": desired.agent_program}


def vm_choice(desired: Desired) -> dict[str, Any]:
    """The extra arguments of `ensure_vm` for the session: its size (`vm_size_choice`), `program`, its agent program
    where the hub named one (a VM holds the sessions of one program, ADR-3028), and `dedicated` (its task) in a test
    workgroup (ADR-112)."""
    found = {**vm_size_choice(desired), **vm_program(desired)}
    if desired.vm_dedicated:
        found["dedicated"] = desired.task_id
    return found


def workgroup_cpus(answer: Mapping[str, Any] | None, wg_id: str) -> int | None:
    """The hub's `vm_cpus` of the first well-formed entry of the workgroup `wg_id` in the device state (every entry of a
    workgroup names its `session_vm_cpus`), None when none lists it - for a session the hub does not list yet."""
    for item in (answer or {}).get("sessions") or []:
        if isinstance(item, dict) and item.get("wg_id") == wg_id:
            try:
                return vm_size.cpus(item.get("vm_cpus"))
            except vm_size.VmSizeInvalid:
                continue
    return None


def desired_sessions(answer: Mapping[str, Any]) -> list[Desired]:
    return [parse(item) for item in wire.array(answer.get("sessions"), "sessions")]
