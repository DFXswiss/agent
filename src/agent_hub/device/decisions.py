"""The field `decisions` of `GET /v1/device/state`: what a device used to decide from its own settings (ADR-820, rule
E-76; work package WP-00 of `docs/platform/runner-logic-inventory/work-packages.md`).

A device decides nothing the hub can decide. The former device settings are rows of `hub.device_decision` (migration
`20261221211500_device_decision`): per field the platform default (no device, no kind), a default of one device kind
and the override of one device; the most specific row with a value wins (`resolve`), and an override is withdrawn by
setting its value to null (rule E-66: no row is deleted). `compose` reads them for the requesting device in one
statement, together with the device's kind and class, and builds `decisions` from the fields every area registers:

- three registries, so that a later work package adds a file of its own area instead of editing a shared one
  (`agent_hub.registry`): `<area>/decisions.py:FIELDS` - the fields of `decisions`, a mapping field name ->
  `provide(DecisionRequest)` (this module registers the fields of WP-00 below); `<area>/session_decisions.py:FIELDS` -
  fields of a `sessions[]` entry, a mapping field name -> `provide(StateRequest, entries)` returning the value per
  session ID (`session_fields`); `<area>/operation_decisions.py:FIELDS` - fields of the registration answer of an
  operation, a mapping field name -> `provide(OperationDecisionRequest)` (`operation_fields`). A field is provided by
  one area only, and a provider that returns `OMIT` leaves its field out.
- the fields of WP-00: `vm_size` `{cpus, memory_mib, disk_gib}` (the golden image; RAM and
  disk follow the cores in the table of the device's class, `agent_hub.vm_size`, and the field is left out for a device
  without a class or for cores its class does not offer), `idle` `{session_s, vm_s, workvm_s, workvm_keep_stopped_s,
  browser_s, mac_s, mac_lost_s}`, `queue` `{workvm_s, mac_s}`, `pool` (`NO_RESERVE`, always 0), `workvm` `{max_size,
  max_size_by_person}` (the cores of the largest work VM, and whether a person set them for this one device, `_workvm`:
  only such a value holds a test VM or a CI VM, ADR-2054 as corrected since), `context` `{interval_s,
  workspace_mib, transcript_mib, wait_s}`, `log_max_mib`, `browser` `{live_max_kbps, search_url}` and
  `guest_operator_root`. A leaf without a stored value is left out, and so
  is a group without any leaf: the device then refuses the work that needs it with `decision_missing <field>` and
  applies no default of its own (`agent_runner.decisions`).

**While sessions wait for room** (`_WAITS`: a session without a device, for want of capacity, in a workgroup the device
serves) the hub sends `idle.session_s` and `idle.vm_s` as at most `PRESSURE_IDLE_SECONDS` (`_idle`): on 2026-12-30 more
than half of the running session VMs were held by sessions that rested, some for over an hour, while others waited for a
VM. A resting session is suspended and its unused VM stopped within minutes then, and the next prompt brings it back;
once nobody waits the stored values apply again. The stored values never change, and a shorter stored one stays. Only a
runner that announced `idle.live` gets the shorter times (`compose`): an older one restarts itself for every changed
value of `decisions`, and on 2026-12-31 every device did so up to three times an hour, whenever sessions began or ceased
to wait, and ended the sessions that were starting there.

`LEAVES` holds the form of every stored leaf (the bounds the runner held for its settings), which `check` applies to
every value before it is written (`write`) and `compose` before it is sent, so a value outside them never reaches a
device. A size leaf (`SIZE_LEAVES`) takes only a size of the class table (`validate`, `400 vm_size_invalid`). An older
runner reads past the field and keeps its own former defaults, which the seeded platform and kind defaults equal, so
the hub's minimum runner version does not rise for it (ADR-1932): the hub refuses a decision of one device whose runner
is below `runner_version.DECISIONS_VERSION` (`409 decision_ignored`, `set_value`, `set_operator_root`); until
`MINIMUM` reaches that version, `set_value` takes as a platform or kind default only the former runner default
(`FORMER_DEFAULTS`), and a guard test holds the migrations' defaults there. One statement
per device state (ADR-1191): an index lookup of at most a few dozen rows, and the waiting sessions by the partial
indexes that hold nothing else.

The carry of a former operator root (`carry_operator_root`) is left by the device's outbox push as one row of
`hub.device_decision_carry` (`ask_carry`) and written by the job `device.decision_carry` (`carry_pass`), so the open
call `POST /v1/device/outbox` takes no lock of the device or of the audit chain for it.
"""

from __future__ import annotations

import hashlib
import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlsplit
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub import vm_size
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.crypto.ids import uuid7
from agent_hub.db import kept
from agent_hub.db.pool import transaction
from agent_hub.device import runner_version
from agent_hub.device.features import IDLE_LIVE
from agent_hub.errors import HubError
from agent_hub.registry import (
    DECISION_FIELDS,
    OPERATION_DECISION_FIELDS,
    SESSION_DECISION_FIELDS,
    ExtensionPoint,
    RegistryError,
    discover,
)
from agent_hub.stream.publish import hint

if TYPE_CHECKING:
    from agent_hub.device.state import StateRequest

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.device")
FIELD = "decisions"
"""The field of the device state."""
OMIT: Any = object()
"""The value a provider returns to leave its field out."""
KINDS = ("platform", "org")
"""The device kinds a default of one kind may name (`hub.device.kind`)."""
SEARCH_URL_CHARS = 2048
"""The longest search URL template (the bound the runner held for `BROWSER_SEARCH_URL`)."""


@dataclass(frozen=True)
class Leaf:
    """The form of one stored leaf: an integer within `low`..`high`, a boolean, or the search URL template."""

    kind: str
    low: int = 0
    high: int = 0


def _integer(low: int, high: int) -> Leaf:
    return Leaf("integer", low, high)


LEAVES: Mapping[str, Leaf] = {
    "vm_size.cpus": _integer(1, 16),
    "idle.session_s": _integer(60, 604_800),
    "idle.vm_s": _integer(60, 604_800),
    "idle.workvm_s": _integer(60, 604_800),
    "idle.workvm_keep_stopped_s": _integer(600, 2_592_000),
    "idle.browser_s": _integer(60, 3600),
    "idle.mac_s": _integer(60, 604_800),
    "idle.mac_lost_s": _integer(30, 86_400),
    "queue.workvm_s": _integer(0, 86_400),
    "queue.mac_s": _integer(0, 86_400),
    "workvm.max_size": _integer(1, 16),
    "context.interval_s": _integer(30, 86_400),
    "context.workspace_mib": _integer(0, 999_999_999),
    "context.transcript_mib": _integer(1, 999_999_999),
    "context.wait_s": _integer(0, 3600),
    "log_max_mib": _integer(1, 1_000_000),
    "browser.live_max_kbps": _integer(100, 100_000),
    "browser.search_url": Leaf("search_url"),
    "guest_operator_root": Leaf("boolean"),
}
"""Every stored leaf of WP-00 with its form (module docstring)."""
SIZE_LEAVES = ("vm_size.cpus", "workvm.max_size")
"""The leaves that are a VM size in cores (rule E-84, ADR-1085): `validate` takes only a size of the class table
(`agent_hub.vm_size.CLASSES`) - for a device override one its class offers, for a platform or kind default one every
class offers -, so a size no device can run (3 cores) is never stored; `check` holds only their outer bound."""
GROUPS = ("idle", "queue", "workvm", "context", "browser")
"""The fields of WP-00 that are objects of leaves (besides `vm_size`, which the class completes)."""
SCALARS = ("log_max_mib", "guest_operator_root")
"""The fields of WP-00 that are one leaf."""


class DecisionInvalid(ValueError):
    """A value outside the form of its leaf, or a field no leaf names."""


class DecisionSizeInvalid(DecisionInvalid):
    """A value of a size leaf (`SIZE_LEAVES`) that is no size the scope's classes offer; `error` is the refusal of
    `agent_hub.vm_size` (`400 vm_size_invalid`, `vm_size.invalid`)."""

    def __init__(self, field: str, error: vm_size.VmSizeInvalid) -> None:
        super().__init__(f"{field}: {error}")
        self.error = error


def _offered_everywhere() -> tuple[int, ...]:
    """The sizes every class of the catalogue offers: what a platform or kind default may name, so every device of the
    scope whose class is known can run it."""
    found = [set(entry.cpus) for entry in vm_size.CLASSES.values()]
    return tuple(sorted(set.intersection(*found))) if found else ()


def _check_size(connection: Connection, field: str, value: object, device_id: UUID | None) -> None:
    """`DecisionSizeInvalid` unless `value` is a size of the device's class (a device override; a device without a
    class or of a class the catalogue does not hold takes a size every class offers) or a size every class offers (a
    platform or kind default). One primary-key lookup of the device for an override."""
    found = None
    if device_id is not None:
        row = connection.execute("SELECT vm_class FROM hub.device WHERE id = %s", (device_id,)).fetchone()
        found = None if row is None or row[0] is None else vm_size.CLASSES.get(str(row[0]))
    allowed = _offered_everywhere() if found is None else found.cpus
    try:
        vm_size.check_cpus(value, allowed)
    except vm_size.VmSizeInvalid as error:
        raise DecisionSizeInvalid(field, error) from None


def check(field: str, value: object) -> object:
    """`value` when it has the form of `field` (`LEAVES`); `DecisionInvalid` otherwise."""
    leaf = LEAVES.get(field)
    if leaf is None:
        raise DecisionInvalid(f"{field} is no decision")
    if leaf.kind == "boolean" and type(value) is bool:
        return value
    if leaf.kind == "integer" and type(value) is int and leaf.low <= value <= leaf.high:
        return value
    if leaf.kind == "search_url" and isinstance(value, str) and _search_url(value):
        return value
    raise DecisionInvalid(f"{field} is out of its form")


def _search_url(value: str) -> bool:
    """Empty (automated search off) or an http(s) URL template with a host and the placeholder `{q}`."""
    if value == "":
        return True
    try:
        parts = urlsplit(value.replace("{q}", "q"))
        host, port = parts.hostname, parts.port
    except ValueError:
        return False
    return (
        "{q}" in value
        and parts.scheme in ("http", "https")
        and bool(host)
        and port != 0
        and parts.username is None
        and parts.password is None
        and len(value) <= SEARCH_URL_CHARS
        and all(char.isprintable() and not char.isspace() for char in value)
    )


@dataclass(frozen=True)
class DecisionRequest:
    """What a provider of a field of `decisions` may use: the device state's request, the stored values of the device
    (the most specific with a value, by leaf), its kind, its class (None: no class), the leaves whose value is an
    override of this one device (`own`: a person set it, never a platform or kind default), and whether its idle times
    give way because sessions wait for room in a workgroup it serves (`waits`; never for a runner without
    `idle.live`)."""

    state: StateRequest
    stored: Mapping[str, object]
    kind: str
    vm_class: str | None
    own: frozenset[str] = frozenset()
    waits: bool = False


@dataclass(frozen=True)
class OperationDecisionRequest:
    """What a provider of a field of an operation's registration answer may use (`operation_fields`)."""

    connection: Connection
    device_id: UUID
    operation_id: UUID
    operation_type: str
    state: str
    task_id: UUID
    now: datetime


Provider = Callable[[DecisionRequest], object]
SessionProvider = Callable[["StateRequest", Sequence[Mapping[str, Any]]], Mapping[str, object]]
OperationProvider = Callable[[OperationDecisionRequest], object]


def resolve(rows: Sequence[tuple[str, object, int]]) -> dict[str, object]:
    """The stored value of each leaf from `(field, value, rank)` rows: the highest rank wins (2 device, 1 kind,
    0 platform); a value outside its form counts as none (`check`), so the next less specific one applies."""
    found: dict[str, tuple[int, object]] = {}
    for field, value, rank in rows:
        try:
            checked = check(field, value)
        except DecisionInvalid:
            continue
        if field not in found or rank > found[field][0]:
            found[field] = (rank, checked)
    return {field: value for field, (_rank, value) in found.items()}


def _group(name: str) -> Provider:
    prefix = name + "."

    def provide(request: DecisionRequest) -> object:
        leaves = {field[len(prefix) :]: value for field, value in request.stored.items() if field.startswith(prefix)}
        return leaves or OMIT

    return provide


def _scalar(name: str) -> Provider:
    def provide(request: DecisionRequest) -> object:
        return request.stored.get(name, OMIT)

    return provide


def _vm_size(request: DecisionRequest) -> object:
    """`vm_size` (module docstring): the cores stored, the RAM and disk of that size in the device's class."""
    cpus = request.stored.get("vm_size.cpus")
    if not isinstance(cpus, int) or request.vm_class is None or request.vm_class not in vm_size.CLASSES:
        return OMIT
    if cpus not in vm_size.CLASSES[request.vm_class].cpus:
        return OMIT
    return {
        "cpus": cpus,
        "memory_mib": vm_size.memory_mib(cpus, request.vm_class),
        "disk_gib": vm_size.disk_gib(cpus, request.vm_class),
    }


PRESSURE_IDLE_SECONDS = 300
"""The longest time a session rests, and a session VM stays unused, on a device while other sessions wait for room
(module docstring): long enough for a person to answer without a restart of the VM, a sixth of the default."""
GIVES_WAY = ("session_s", "vm_s")
"""The leaves of `idle` that give way to waiting sessions: only they hold a session VM."""
_stored_idle = _group("idle")


def _idle(request: DecisionRequest) -> object:
    """`idle`: its stored leaves; while sessions wait for room those of `GIVES_WAY` at most `PRESSURE_IDLE_SECONDS`."""
    leaves = _stored_idle(request)
    if not request.waits or not isinstance(leaves, dict):
        return leaves
    return {name: min(value, PRESSURE_IDLE_SECONDS) if name in GIVES_WAY else value for name, value in leaves.items()}


_stored_workvm = _group("workvm")


def _workvm(request: DecisionRequest) -> object:
    """`workvm`: its stored leaves and `max_size_by_person`, computed and never stored: whether `max_size` is an
    override of this one device, which only a person sets (`set_value`). The device holds the VM of a `test.run` or a
    CI check to `max_size` only then; the default holds the other VMs alone (ADR-2054 as corrected since)."""
    leaves = _stored_workvm(request)
    if not isinstance(leaves, dict):
        return OMIT
    return {**leaves, "max_size_by_person": "workvm.max_size" in request.own}


NO_RESERVE: Mapping[str, int] = {"session": 0, "workvm": 0}
"""`pool`, the same for every device: no device keeps a VM before a request. It is sent only for a runner from before
contracts/changes/ADR-5856.md: that one sets up no work VM service without `pool.workvm` (`decision_missing
pool.workvm`, `agent_runner.workvm.service.workvms_for`) and holds a VM it still has in reserve, instead of giving it
back, without `pool.session` (`agent_runner.vm.pool.VmEnv.pool_unknown`). No value is stored or can be set: `resolve`
reads past the two rows migration `20261221211500_device_decision` stored. It leaves with the contract's field once no
such runner is connected."""


def _pool(_request: DecisionRequest) -> object:
    return dict(NO_RESERVE)


FIELDS: Mapping[str, Provider] = {
    "vm_size": _vm_size,
    **{name: _group(name) for name in GROUPS},
    "idle": _idle,
    "pool": _pool,
    "workvm": _workvm,
    **{name: _scalar(name) for name in SCALARS},
}
"""The fields of `decisions` of WP-00 (`<area>/decisions.py:FIELDS` of the area `device`)."""

_lock = threading.Lock()
_registered: dict[str, Mapping[str, Callable[..., Any]]] = {}


def collect(found: Sequence[tuple[str, object]], point: ExtensionPoint) -> dict[str, Callable[..., Any]]:
    """The providers of one registry: a mapping of callables per area, every field by one area only."""
    providers: dict[str, Callable[..., Any]] = {}
    owners: dict[str, str] = {}
    for area, value in found:
        if not isinstance(value, Mapping):
            raise RegistryError(f"{area}/{point.module}.py {point.attribute} must be a mapping")
        for name, provide in value.items():
            if not isinstance(name, str) or not name or not callable(provide):
                raise RegistryError(f"{area}/{point.module}.py {point.attribute}: {name!r} needs a name and a provider")
            if name in owners:
                raise RegistryError(f"{point.module} field {name!r} is provided by {owners[name]} and {area}")
            owners[name] = area
            providers[name] = provide
    return providers


def configure(
    point: ExtensionPoint, found: Sequence[tuple[str, object]] | None = None
) -> Mapping[str, Callable[..., Any]]:
    """Set the providers of the registry `point` (`DECISION_FIELDS`, `SESSION_DECISION_FIELDS`,
    `OPERATION_DECISION_FIELDS`); None discovers them."""
    providers = collect(discover(point) if found is None else found, point)
    with _lock:
        _registered[point.module] = providers
    return providers


def providers(point: ExtensionPoint) -> Mapping[str, Callable[..., Any]]:
    """The providers of the registry `point` (discovered on first use)."""
    current = _registered.get(point.module)
    return current if current is not None else configure(point)


DEVICE_RANK = 2
"""The rank of an override of one device in `STORED_SQL` (1 a kind default, 0 the platform default)."""
_WAITING = " s.device_id IS NULL AND s.state = 'requested'"
_WAITS = (
    # a main session, whose task names the scheduler's reason, or an attempt of a child (`session_waiting_ordinary`)
    "(EXISTS (SELECT 1 FROM hub.wg_device a JOIN hub.session s ON s.wg_id = a.wg_id JOIN hub.task t ON t.id = s.task_id"
    f" WHERE a.device_id = d.id AND a.unassigned_seq IS NULL AND{_WAITING}"
    " AND (s.parent_session_id IS NULL OR s.retry_of IS NOT NULL) AND t.state <> 'closed'"
    " AND CASE WHEN s.parent_session_id IS NULL THEN t.state_reason ELSE s.state_reason END = 'capacity_exhausted')"
    # a child that waits since its registration (`session_waiting_first`)
    " OR EXISTS (SELECT 1 FROM hub.session s JOIN hub.task t ON t.id = s.task_id"
    f" WHERE{_WAITING} AND s.parent_session_id IS NOT NULL"
    " AND s.retry_of IS NULL AND s.state_reason = 'capacity_exhausted' AND t.state <> 'closed'"
    " AND EXISTS (SELECT 1 FROM hub.wg_device a"
    " WHERE a.wg_id = s.wg_id AND a.device_id = d.id AND a.unassigned_seq IS NULL)))"
)
"""SQL over `hub.device d`: a session of an open task waits for want of capacity in a workgroup the device serves
(module docstring)."""
STORED_SQL = (
    f"SELECT d.kind, {vm_size.class_sql('d')}, COALESCE((SELECT jsonb_agg(jsonb_build_array(c.field, c.value, c.rank))"
    " FROM (SELECT o.field, o.value, 2 AS rank FROM hub.device_decision o WHERE o.device_id = d.id"
    " UNION ALL SELECT k.field, k.value, 1 FROM hub.device_decision k WHERE k.device_kind = d.kind"
    " UNION ALL SELECT p.field, p.value, 0 FROM hub.device_decision p"
    " WHERE p.device_id IS NULL AND p.device_kind IS NULL) c WHERE c.value IS NOT NULL), '[]'::jsonb),"
    f" {_WAITS} FROM hub.device d WHERE d.id = %s"
)
"""The kind, the class and every stored value that applies to one device, and whether sessions wait for room in a
workgroup it serves, in one statement (module docstring): each part of the values one of the three partial unique
indexes of the table."""


def stored_read(device_id: UUID) -> kept.Read:
    """The read of `compose`."""
    return kept.Read(STORED_SQL, (device_id,))


def compose(state: StateRequest) -> dict[str, Any]:
    """`decisions` of the device of `state` (module docstring): every registered field whose provider names a value."""
    row = next(iter(kept.rows(state.connection, stored_read(state.device_id))), None)
    if row is None:
        return {}
    rows = [(str(item[0]), item[1], int(item[2])) for item in cast(list[list[Any]], row[2])]
    own = frozenset(resolve([item for item in rows if item[2] == DEVICE_RANK]))
    waits = bool(row[3]) and state.announced(IDLE_LIVE)  # an older runner restarts itself for every changed value
    request = DecisionRequest(
        state=state, stored=resolve(rows), kind=str(row[0]), vm_class=row[1], own=own, waits=waits
    )
    found: dict[str, Any] = {}
    for name, provide in providers(DECISION_FIELDS).items():
        value = provide(request)
        if value is not OMIT:
            found[name] = value
    return found


def session_fields(state: StateRequest, sessions: list[dict[str, Any]]) -> None:
    """Add the fields of `<area>/session_decisions.py:FIELDS` to the `sessions[]` entries; a provider names the value
    per session ID (one read for all entries, ADR-1191) and never a field the entry has already."""
    for name, provide in providers(SESSION_DECISION_FIELDS).items():
        values = provide(state, sessions)
        for item in sessions:
            if item["session_id"] in values and name not in item:
                item[name] = values[item["session_id"]]


def operation_fields(request: OperationDecisionRequest, body: dict[str, Any]) -> None:
    """Add the fields of `<area>/operation_decisions.py:FIELDS` to an operation's registration answer `body`; never a
    field the answer has already."""
    for name, provide in providers(OPERATION_DECISION_FIELDS).items():
        value = provide(request)
        if value is not OMIT and name not in body:
            body[name] = value


def _platform_default(connection: Connection, field: str) -> bool:
    """Whether `field` has a platform default with a value (one index lookup)."""
    row = connection.execute(
        "SELECT 1 FROM hub.device_decision WHERE field = %s AND device_id IS NULL AND device_kind IS NULL"
        " AND value IS NOT NULL",
        (field,),
    ).fetchone()
    return row is not None


def write(
    connection: Connection,
    field: str,
    value: object,
    *,
    now: datetime,
    device_id: UUID | None = None,
    kind: str | None = None,
    actor: UUID | None = None,
) -> None:
    """Store `value` (None withdraws an override) of `field` for one device, one kind, or the platform (neither); a
    value outside its form is `DecisionInvalid` and nothing is written. The platform default is never withdrawn."""
    validate(connection, field, value, device_id=device_id, kind=kind)
    _insert(connection, field, value, now=now, device_id=device_id, kind=kind, actor=actor)


def validate(
    connection: Connection, field: str, value: object, *, device_id: UUID | None = None, kind: str | None = None
) -> None:
    """`DecisionInvalid` unless `value` may be stored for `field` in that scope: a field `LEAVES` names (a computed
    leaf such as `vm_size.memory_mib` is never stored), a value of its form, a size of the scope's classes for a size
    leaf (`SIZE_LEAVES`, `DecisionSizeInvalid`), null only for an override or a kind default that a platform default
    stands behind."""
    if field not in LEAVES:
        raise DecisionInvalid(f"{field} is no stored decision")
    if value is not None:
        check(field, value)
    if device_id is not None and kind is not None:
        raise DecisionInvalid("a decision is for one device or one kind")
    if kind is not None and kind not in KINDS:
        raise DecisionInvalid(f"{kind} is no device kind")
    if value is not None and field in SIZE_LEAVES:
        _check_size(connection, field, value, device_id)
    if value is None and device_id is None and kind is None:
        raise DecisionInvalid("the platform default is never withdrawn")
    if value is None and kind is not None and not _platform_default(connection, field):
        # the kind default is the only value of its field for the devices of that kind (`guest_operator_root`): they
        # would lose the decision
        raise DecisionInvalid(f"{field} has no platform default: its kind default is never withdrawn")


def _insert(
    connection: Connection,
    field: str,
    value: object,
    *,
    now: datetime,
    device_id: UUID | None,
    kind: str | None,
    actor: UUID | None,
) -> None:
    """The upsert of one validated decision (`write`)."""
    if device_id is not None:
        conflict = "(device_id, field) WHERE device_id IS NOT NULL"
    elif kind is not None:
        conflict = "(device_kind, field) WHERE device_kind IS NOT NULL"
    else:
        conflict = "(field) WHERE device_id IS NULL AND device_kind IS NULL"
    connection.execute(
        "INSERT INTO hub.device_decision (id, device_id, device_kind, field, value, updated_at, updated_by)"
        f" VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT {conflict}"
        " DO UPDATE SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at, updated_by = EXCLUDED.updated_by",
        (UUID(uuid7()), device_id, kind, field, None if value is None else Jsonb(value), now, actor),
    )


IGNORED = "decision_ignored"
"""The refusal of a decision that runners below `runner_version.DECISIONS_VERSION` would ignore (`409`)."""
FORMER_DEFAULTS: Mapping[tuple[str | None, str], object] = {
    (None, "vm_size.cpus"): 4,
    (None, "idle.session_s"): 1800,
    (None, "idle.vm_s"): 1800,
    (None, "idle.workvm_s"): 600,
    (None, "idle.workvm_keep_stopped_s"): 86_400,
    (None, "idle.browser_s"): 600,
    (None, "idle.mac_s"): 3600,
    (None, "idle.mac_lost_s"): 300,
    (None, "queue.workvm_s"): 900,
    (None, "queue.mac_s"): 3600,
    (None, "workvm.max_size"): 8,
    (None, "context.interval_s"): 600,
    (None, "context.workspace_mib"): 4096,
    (None, "context.transcript_mib"): 4096,
    (None, "context.wait_s"): 180,
    (None, "log_max_mib"): 256,
    (None, "browser.live_max_kbps"): 3000,
    (None, "browser.search_url"): "",
    ("platform", "guest_operator_root"): True,
    ("org", "guest_operator_root"): False,
}
"""The defaults a runner before `runner_version.DECISIONS_VERSION` holds in its own code (`agent_runner.config` of
`develop` c9625021, the last before WP-00), by device kind (None: every kind) and leaf - the seeds of the migration
`20261221211500_device_decision`. Such a runner ignores `decisions` and runs with these."""
_NO_FORMER = object()


def _takes_decisions(version: int | None, pointer: str) -> None:
    """`409 decision_ignored` with the pointer of the device unless its running runner takes `decisions`
    (`runner_version.DECISIONS_VERSION`): a runner before it ignores a decision of its own device, so no admin or
    operator may believe it took effect. The version comes from the device row the caller reads anyway (no extra
    statement)."""
    if version is None or version < runner_version.DECISIONS_VERSION:
        raise HubError(IGNORED, detail={"pointers": [pointer]})


def _former_default_only(field: str, value: object, kind: str | None) -> None:
    """`409 decision_ignored` (pointer `/value`) for a platform or kind default other than the former runner default
    (`FORMER_DEFAULTS`) while the hub still accepts runners that ignore `decisions` (`runner_version.MINIMUM` below
    `DECISIONS_VERSION`): those runners would keep the former default. The former default itself, and a withdrawal
    (null) of a kind default, stay allowed. Memory only, no statement."""
    if runner_version.MINIMUM >= runner_version.DECISIONS_VERSION or value is None:
        return
    former = FORMER_DEFAULTS.get((kind, field), FORMER_DEFAULTS.get((None, field), _NO_FORMER))
    if not _same(former, value):
        raise HubError(IGNORED, detail={"pointers": ["/value"]})


ACTION = "device.decision"
"""The audit action of a changed decision (`set_value`, `set_operator_root`)."""
SCOPES = ("platform", "kind", "device")
OPERATOR_ROOT = "guest_operator_root"


def _stored(connection: Connection, field: str, *, device_id: UUID | None, kind: str | None) -> object:
    """The value stored for `field` in exactly one scope (None: none), one index lookup."""
    params: tuple[object, ...]
    if device_id is not None:
        where, params = "device_id = %s", (device_id,)
    elif kind is not None:
        where, params = "device_kind = %s", (kind,)
    else:
        where, params = "device_id IS NULL AND device_kind IS NULL", ()
    row = connection.execute(
        f"SELECT value FROM hub.device_decision WHERE {where} AND field = %s", (*params, field)
    ).fetchone()
    return None if row is None else row[0]


def _flat(value: object) -> dict[str, str | int | None]:
    """The audit form of a value: a number or a boolean as it is, a text by its SHA-256 (a search URL may be longer
    than a flat audit value)."""
    if isinstance(value, str):
        return {"value": None, "value_sha256": hashlib.sha256(value.encode()).hexdigest()}
    return {"value": cast(int | None, value), "value_sha256": None}


def _same(stored: object, value: object) -> bool:
    """Whether the stored value is `value` itself: equal and of the same type (`True` is no `1`)."""
    return type(stored) is type(value) and stored == value


def _change(
    connection: Connection,
    user: UUID,
    field: str,
    value: object,
    *,
    scope: str,
    kind: str | None,
    device_id: UUID | None,
    now: datetime,
    org: UUID | None = None,
    actor_kind: str = "user",
) -> dict[str, Any]:
    """Write one decision and its audit row (`org`: the organization that owns the device, so the row shows in its
    audit); the value is validated first, and the same value again writes nothing (`changed` false)."""
    answer: dict[str, Any] = {
        "field": field,
        "scope": scope,
        "kind": kind,
        "device_id": None if device_id is None else str(device_id),
        "value": value,
    }
    validate(connection, field, value, device_id=device_id, kind=kind)
    if _same(_stored(connection, field, device_id=device_id, kind=kind), value):
        unchanged()  # an idempotent repeat writes no audit row (ADR-063 section 1)
        return {**answer, "changed": False}
    _insert(connection, field, value, now=now, device_id=device_id, kind=kind, actor=user)
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind=actor_kind,
            actor_id=user,
            action=ACTION,
            result="ok",
            org_id=org,
            device_id=device_id,
            target_kind="device" if device_id is not None else "platform",
            target_id=str(device_id) if device_id is not None else field,
            detail={"field": field, "scope": scope, "kind": kind, **_flat(value)},
        ),
    )
    return {**answer, "changed": True}


def set_value(
    connection: Connection,
    user: UUID,
    *,
    field: str,
    value: object,
    scope: str,
    kind: str | None,
    device_id: UUID | None,
    now: datetime,
) -> dict[str, Any]:
    """`PUT /v1/platform/decisions` (03-api.md section 4.11): a platform operator sets the value of `field` for the
    platform (`scope` platform), one device kind or one device; null withdraws a kind default or a device override
    (`write`). `403 forbidden` without the platform role `operator`, `404 not_found` for an unknown or removed device,
    `409 decision_ignored` for a device override of a device whose runner ignores `decisions` (`/device_id`) and, while
    `runner_version.MINIMUM` is below `DECISIONS_VERSION`, for a default other than the former runner default
    (`/value`), `400 vm_size_invalid` (pointer `/value`) for a size the scope's classes do not offer (`SIZE_LEAVES`),
    `400 request_invalid` for any other field, value or scope outside the form."""
    from agent_hub.platform.fleet import is_admin  # noqa: PLC0415 - the platform area imports the device area
    from agent_hub.platform.pause import OPERATOR_ROLES  # noqa: PLC0415

    if not is_admin(connection, user, OPERATOR_ROLES):
        raise HubError("forbidden")
    if scope not in SCOPES or (scope == "kind") != (kind is not None) or (scope == "device") != (device_id is not None):
        raise HubError("request_invalid", detail={"pointers": ["/scope"]})
    org = None
    if device_id is not None:
        found = connection.execute(
            # `agent_hub.platform.pause.DEVICE_ROW_LOCK`: the device row before the audit lock, never `FOR UPDATE`
            "SELECT owner_org, runner_version FROM hub.device WHERE id = %s AND state <> 'removed' FOR NO KEY UPDATE",
            (device_id,),
        ).fetchone()
        if found is None:
            raise HubError("not_found")
        _takes_decisions(found[1], "/device_id")
        org = found[0]  # an organization's device: the row shows in that organization's audit
    try:
        if device_id is None:  # a default: the form first, then only the former runner default (Review 1 of #1966)
            validate(connection, field, value, kind=kind)
            _former_default_only(field, value, kind)
        return _change(connection, user, field, value, scope=scope, kind=kind, device_id=device_id, now=now, org=org)
    except DecisionSizeInvalid as error:
        raise vm_size.invalid(error.error, "/value") from None
    except DecisionInvalid:
        raise HubError("request_invalid", detail={"pointers": ["/value"]}) from None


OPERATOR_ROOT_ALERTS: Mapping[str, bool] = {"guest_operator_root_on": True, "guest_operator_root_off": False}
"""The `runner.alert`s of a runner whose former `GUEST_OPERATOR_ROOT` was explicitly `on` or `off`
(`agent_runner.decisions.reconcile`), with the value each reports."""
CARRIED_KIND: Mapping[bool, str] = {True: "org", False: "platform"}
"""The device kind whose default the reported value differs from (`FORMER_DEFAULTS`): `on` on an organization's device
(default off), `off` on a platform device (default on, ADR-465 section 6)."""


def carry_operator_root(connection: Connection, device: UUID, value: bool, *, now: datetime) -> bool:
    """Carry an earlier explicit choice over once (ADR-820, Review 1 of #1966): a runner reported its former
    `GUEST_OPERATOR_ROOT` (`runner.alert guest_operator_root_on` or `guest_operator_root_off`). Where the value differs
    from the default of the device's kind - `on` on an organization's device, `off` on a platform device
    (`CARRIED_KIND`) - and the device has no override row of `guest_operator_root` yet, the hub writes the override
    with that value and the audit row `device.decision` (actor the device, `org_id` its organization, none for a
    platform device); for any other device or value, or once a row exists (also one an admin withdrew), it writes
    nothing, so afterwards only the hub decides. Whether it wrote. Two index lookups and at most one upsert (ADR-1191);
    run by the job `device.decision_carry` (`carry_pass`), never inside the device's push (`ask_carry`)."""
    # `agent_hub.platform.pause.DEVICE_ROW_LOCK`: the device row before the audit lock, never `FOR UPDATE`
    found = connection.execute(
        "SELECT owner_org FROM hub.device WHERE id = %s AND kind = %s AND state <> 'removed' FOR NO KEY UPDATE",
        (device, CARRIED_KIND[value]),
    ).fetchone()
    if found is None:
        return False
    row = connection.execute(
        "SELECT 1 FROM hub.device_decision WHERE device_id = %s AND field = %s", (device, OPERATOR_ROOT)
    ).fetchone()
    if row is not None:
        return False
    _change(
        connection,
        device,
        OPERATOR_ROOT,
        value,
        scope="device",
        kind=None,
        device_id=device,
        now=now,
        org=found[0],
        actor_kind="device",
    )
    return True


def carried_value(detail: Mapping[str, object]) -> bool | None:
    """The former value a device's `runner.alert` reports for `carry_operator_root` (`OPERATOR_ROOT_ALERTS`); None for
    every other alert, which is only its audit row."""
    alert = detail.get("alert")
    return OPERATOR_ROOT_ALERTS.get(alert) if isinstance(alert, str) else None


CARRY_JOB_SECONDS = 30.0
"""The period of the job `device.decision_carry` (`agent_hub.device.jobs`)."""
CARRY_BATCH = 100
"""The open carries one run of the job takes; the next run takes the rest."""
_ASK_CARRY = (
    "INSERT INTO hub.device_decision_carry (device_id, value, requested_at) VALUES (%s, %s, %s)"
    " ON CONFLICT (device_id) DO NOTHING"
)
"""The one statement inside the device's outbox push (`ask_carry`): a primary-key insert that waits for no lock of
another device and takes neither the device's row nor the audit chain."""
_OPEN_CARRIES = (
    "SELECT device_id, value FROM hub.device_decision_carry WHERE decided_at IS NULL ORDER BY requested_at LIMIT %s"
)
"""The open carries in the order they were asked for (`device_decision_carry_open`)."""
_CARRIED = "UPDATE hub.device_decision_carry SET decided_at = %s WHERE device_id = %s AND decided_at IS NULL"


def ask_carry(connection: Connection, device: UUID, value: bool, *, now: datetime) -> None:
    """Leave the carry of a former operator root for the job (ADR-1191 section 4, "accept and return"; the pattern of
    `agent_hub.models.pending`): the device's outbox push (`POST /v1/device/outbox`, `agent_hub.outbox.handlers_audit`)
    writes one row of `hub.device_decision_carry` in its own transaction and nothing else, so the open call takes no
    lock of the device or of the audit chain for it; a device asks once - a later report finds its row and writes
    nothing. `value` is the former setting the device reported (`carried_value`)."""
    connection.execute(_ASK_CARRY, (device, value, now))


def carry_pass(context: Any) -> list[UUID]:
    """The job `device.decision_carry`: `carry_operator_root` for each open carry, each device in a transaction of its
    own that also closes its row, and after the commit the hint `reconcile` to a device whose override was written, so
    it takes it at once. A failing device is logged and stays open for the next run; the others go on. The devices it
    wrote an override for."""
    with transaction(context.pool) as connection:
        devices = [(row[0], bool(row[1])) for row in connection.execute(_OPEN_CARRIES, (CARRY_BATCH,)).fetchall()]
    carried: list[UUID] = []
    for device, value in devices:
        try:
            with transaction(context.pool) as connection:
                now = context.clock()
                wrote = carry_operator_root(connection, device, value, now=now)
                connection.execute(_CARRIED, (now, device))
        except Exception:
            LOG.error("the carry of a former operator root failed", exc_info=True)
            continue
        if wrote:
            carried.append(device)
            hint(device, "reconcile")
    return carried


def set_operator_root(
    connection: Connection, user: UUID, org: UUID, device: UUID, value: bool | None, *, now: datetime
) -> dict[str, Any]:
    """`PUT /v1/orgs/{org}/devices/{device}/operator-root` (03-api.md section 4.5): an admin of the organization that
    owns the device sets whether the runner account gets root in the guest VMs of that one device (ADR-465 section 6,
    ADR-820); null withdraws the override and the kind default (off) applies. `403 forbidden` for anyone but an admin
    of the organization, `404 not_found` for a device that is not an active device of the organization."""
    from agent_hub.orgs.rights import org_role  # noqa: PLC0415 - the orgs area imports the device area

    if org_role(connection, org, user) != "admin":
        raise HubError("forbidden")
    found = connection.execute(
        "SELECT runner_version FROM hub.device WHERE id = %s AND kind = 'org' AND owner_org = %s"
        " AND state <> 'removed' FOR NO KEY UPDATE",  # never `FOR UPDATE` (`platform.pause.DEVICE_ROW_LOCK`)
        (device, org),
    ).fetchone()
    if found is None:
        raise HubError("not_found")
    _takes_decisions(found[0], "/device")
    return _change(
        connection, user, OPERATOR_ROOT, value, scope="device", kind=None, device_id=device, now=now, org=org
    )
