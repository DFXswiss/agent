"""`GET /v1/device/state`: the desired state of a device (03-api.md section 6.1, ADR-027 section 4).

A device waiting for its certification gets `{state:"pending_certification", hub_time}`. An active device gets the
full form. This module writes the base fields

- `state` (`active`), `hub_time` (the hub clock),
- `last_origin_seq` (`device_stream`, 0 before the first outbox item),
- `orgs` (`{org_id, log_head}` of every org in which the device is an active member, `agent_hub.device.access`),
- `assigned` (`{org_id, wg_id}` of every assigned workgroup),
- `rotation_pending` (the scope IDs of `org.rotation_pending` that the device reads: the admin browser still owes
  their rotation; the device keeps re-wrapping per W2 and never rotates itself),

and composes every other field from the sections other areas register as `<area>/device_state.py:SECTION`, a
`Section(fields, provide)`: `provide(request)` returns exactly its `fields` (`sessions`, `pending_prompts`,
`delivered_prompt_event_ids`, `prompt_queue` from the sessions area, `requests`/`credentials_changed` from requests and
credentials, `pings` from notifications, `quota_poll_owners`/`platform_budget` from usage,
`github_defaults`/`github_enablement` from github, `orchestrators` from agents, KOR-57). A field may be
provided by one area only. A field no area provides is sent empty: `[]`, `{}` for
`delivered_prompt_event_ids`, `null` for `platform_budget`, empty lists in `prompt_queue`. The optional fields of KOR-50
(`model_fallback`, `dfx_keys`, `dfx_key_held`, from the models area) are left out while their value is `OMIT`:
`dfx_keys` goes to the elected issuer only, `dfx_key_held` to org devices only; so are `limits` (the subagent settings
of ADR-088, from the operations area), `subscriptions` (KOR-69, from the subscriptions area) and `central` (ADR-538
step P1, from the central area) while no area provides them. Every provider reads in the same
transaction as the base fields. `decisions` (ADR-820, work package WP-00) is composed last by
`agent_hub.device.decisions` from the fields areas register in `<area>/decisions.py:FIELDS`: the values a device used
to take from its own settings.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.config import HubConfig
from agent_hub.crypto.encoding import format_time
from agent_hub.device import decisions
from agent_hub.device.access import DeviceView, device_view
from agent_hub.registry import DEVICE_STATE_SECTIONS, RegistryError, discover

Connection = psycopg.Connection[Any]
OMIT: Any = object()
"""The value of an optional field that is left out of the answer."""
SECTION_FIELDS: Mapping[str, Callable[[], Any]] = {
    "sessions": list,
    "pending_prompts": list,
    "delivered_prompt_event_ids": dict,
    "requests": list,
    "pings": list,
    "credentials_changed": list,
    "quota_poll_owners": list,
    "platform_budget": lambda: None,
    "billing": lambda: {"api": 1, "active": False, "orgs": {}},
    "github_defaults": list,
    "github_enablement": list,
    "model_fallback": lambda: OMIT,
    "dfx_keys": lambda: OMIT,
    "dfx_key_held": lambda: OMIT,
    "prompt_queue": lambda: {"via_agent": [], "withdrawn": []},
    "failover_seconds": lambda: OMIT,
    "failovers": list,
    "limits": lambda: OMIT,
    "orchestrators": list,
    "remote_children": list,  # ADR-631 section 7: the children of the device's sessions on other devices
    "refused_children": lambda: OMIT,  # SUBAGENT-RETRY: only to a device that announced `subagent.retry`
    "subscriptions": lambda: OMIT,
    "vm_switch": list,
    "vm_switch_at": dict,  # HOT-24: the hub's time of each request of `vm_switch`
    "vm_upgrade_version": lambda: OMIT,  # HOT-24: always provided by `vmswitch` (2: `checkpoint_impossible` known)
    "agent_profiles": lambda: OMIT,
    "task_modes": lambda: OMIT,
    "monitor": lambda: OMIT,  # ADR-940: always provided by the monitor area (`agent_hub.monitor`)
    "restore_reports": lambda: OMIT,  # always provided by the sessions area (`agent_hub.contexts.start_failures`)
    "platform_join": lambda: OMIT,  # ADR-471: the organizations a platform device may still join
    "contexts": lambda: OMIT,  # ADR-111: the object limits; `size` of a chunk upload is accepted
    "central": lambda: OMIT,  # ADR-538 step P1: always provided by the central area (`agent_hub.central`)
    "central_builds": lambda: OMIT,  # ADR-538 section 4c: a runner of `ci.central_build` (`agent_hub.centralbuilds`)
    "capacity_move": lambda: OMIT,  # ADR-631: `agent_hub.capacity`, for a runner of `capacity.move` (ADR-1284)
    "run_placements": lambda: OMIT,  # rule E-92, ADR-1776: `agent_hub.runplace`, for a runner of `run.placed`
    "work_placements": lambda: OMIT,  # ML-18: `agent_hub.workplace`, for a runner of `work.placed`
    "queue_move": lambda: OMIT,  # ADR-953: always provided by `agent_hub.capacity` (the move of a stuck work start)
    "outside_claims": lambda: OMIT,  # ADR-775 section 3: only with a log login (`agent_hub.loki`)
    "vm_class": lambda: OMIT,  # the device classes: always provided by the sessions area (`hub.device.vm_class`)
    "default_cpus": lambda: OMIT,  # KONZEPT E-84 point 2: always provided by the sessions area (`vm_size`)
    "session_vm_order": lambda: OMIT,  # ADR-1872: always provided by the sessions area (`placement.density`)
    "test_rule": lambda: OMIT,  # ADR-1594: always provided by the sessions area (`sessions.test_rule`)
    "warm_pool": lambda: False,  # ADR-1824: always provided by the sessions area (the switch `warm_vm_pool`)
    "work_max_cpus": lambda: OMIT,  # ADR-1836: always provided by the sessions area (`sessions.work_cap`)
    "work_cap_scopes": lambda: OMIT,  # ADR-1836: always provided by the sessions area (`sessions.work_cap`)
    "report_vm_purpose": lambda: OMIT,  # ADR-1836: always provided by the sessions area (`sessions.work_cap`)
    "run_vm_lifetime": lambda: OMIT,  # ADR-1849: always provided by the sessions area (`sessions.run_lifetime`)
    "review2_models": lambda: OMIT,  # ADR-1882: always provided by the sessions area (`sessions.review2`)
    "moved_target_rule_version": lambda: OMIT,  # ADR-1316 P9b: always provided by `agent_hub.movedtarget`
    "ci_retry": lambda: OMIT,  # CI-RETRY: always provided by `agent_hub.capacity` (the retry schedule of CI checks)
    "ci_placements": lambda: OMIT,  # ML-20: a runner of `ci.placed_check`, switch on or placements open (`ciplace`)
    "ci_place": lambda: OMIT,  # ML-20: with `ci_placements`, true only while `ci_check_anywhere` is on (`ciplace`)
    "mac_bookings": lambda: OMIT,  # ADR-1106: only while the switch `mac_booking` is on (`agent_hub.macbooking`)
}
"""The fields sections provide, with the value of a field no area provides."""


@dataclass(frozen=True)
class DeviceRow:
    """The requesting device's row as the sections read it (`StateRequest.device`)."""

    kind: str | None
    features: frozenset[str]
    runner_meets: bool
    """Its stored runner meets `agent_hub.device.runner_version.MINIMUM` (`meets_sql`)."""
    vm_class: str | None
    """Its stored class (`agent_hub.vm_size.class_sql`)."""
    capacity: Any


@dataclass(frozen=True)
class StateRequest:
    """What a section provider may use: the transaction, the device, its verified view, the hub clock and config."""

    connection: Connection
    device_id: UUID
    view: DeviceView
    now: datetime
    config: HubConfig
    _device: list[DeviceRow | None] = field(default_factory=list, compare=False, repr=False)

    def device(self) -> DeviceRow | None:
        """The requesting device's row, read once per request (ADR-1191, V1): the sections asked for its kind, its
        features, its runner's version and its class in 11 statements of the same row. Every provider reads in the
        request's one repeatable-read snapshot (`agent_hub.device.routes`), so the one read gives each the value its
        own read gave. None for a device without a row (the signature gate admits none)."""
        if not self._device:
            from agent_hub import vm_size  # noqa: PLC0415 - the sessions area's class rule imports this module
            from agent_hub.device import runner_version  # noqa: PLC0415 - as above

            row = self.connection.execute(
                f"SELECT d.kind, d.features, {runner_version.meets_sql('d')}, {vm_size.class_sql('d')}, d.capacity"
                " FROM hub.device d WHERE d.id = %s",
                (self.device_id,),
            ).fetchone()
            self._device.append(
                None
                if row is None
                else DeviceRow(
                    kind=row[0],
                    features=frozenset() if row[1] is None else frozenset(str(token) for token in row[1]),
                    runner_meets=bool(row[2]),
                    vm_class=row[3],
                    capacity=row[4],
                )
            )
        return self._device[0]

    def announced(self, feature: str) -> bool:
        """The device announced `feature` on its last connection (`agent_hub.device.features.announced`)."""
        found = self.device()
        return found is not None and feature in found.features

    def runner_below(self) -> bool:
        """Its stored runner is below the minimum or unknown (`agent_hub.device.runner_version.device_below`)."""
        found = self.device()
        return found is None or not found.runner_meets


@dataclass(frozen=True)
class Section:
    """The fields one area provides and its provider."""

    fields: tuple[str, ...]
    provide: Callable[[StateRequest], Mapping[str, Any]]


_lock = threading.Lock()
_state: dict[str, tuple[Section, ...]] = {}


def collect(found: Iterable[tuple[str, object]]) -> tuple[Section, ...]:
    """Check the discovered sections: a `Section` each, known fields, every field by one area only."""
    owners: dict[str, str] = {}
    sections: list[Section] = []
    for area, value in found:
        if not isinstance(value, Section) or not callable(value.provide) or not value.fields:
            raise RegistryError(f"{area}/device_state.py SECTION must be a Section with fields and a provider")
        for name in value.fields:
            if name not in SECTION_FIELDS:
                raise RegistryError(f"{area}/device_state.py: {name!r} is no section field of GET /v1/device/state")
            if name in owners:
                raise RegistryError(f"device-state field {name!r} is provided by {owners[name]} and {area}")
            owners[name] = area
        sections.append(value)
    return tuple(sections)


def configure(sections: Iterable[tuple[str, object]] | None = None) -> tuple[Section, ...]:
    """Set the sections (None discovers them) and return them."""
    found = collect(discover(DEVICE_STATE_SECTIONS) if sections is None else sections)
    with _lock:
        _state["sections"] = found
    return found


def sections() -> tuple[Section, ...]:
    """The current sections (discovered on first use)."""
    current = _state.get("sections")
    return current if current is not None else configure()


def last_origin_seq(connection: Connection, device: UUID) -> int:
    """The last accepted outbox `origin_seq` of the device (0 before the first item)."""
    row = connection.execute("SELECT last_origin_seq FROM hub.device_stream WHERE device_id = %s", (device,)).fetchone()
    return 0 if row is None else int(row[0])


def pending_state(now: datetime) -> dict[str, Any]:
    """The answer to a device waiting for its certification."""
    return {"state": "pending_certification", "hub_time": format_time(now)}


def active_state(connection: Connection, device: UUID, config: HubConfig, now: datetime) -> dict[str, Any]:
    """The desired state of an active device (module docstring)."""
    view = device_view(connection, device, config.platform_root_key)
    answer: dict[str, Any] = {
        "state": "active",
        "last_origin_seq": last_origin_seq(connection, device),
        "orgs": [
            {"org_id": item.org_id, "log_head": {"seq": item.org.head_seq, "hash": item.org.head_hash}}
            for item in view.orgs
        ],
        "assigned": [{"org_id": org, "wg_id": wg} for org, wg in view.assigned()],
        "rotation_pending": sorted({scope_id for item in view.orgs for scope_id in item.rotation_pending()}),
    }
    answer.update({name: empty() for name, empty in SECTION_FIELDS.items()})
    request = StateRequest(connection=connection, device_id=device, view=view, now=now, config=config)
    for section in sections():
        provided = dict(section.provide(request))
        if set(provided) != set(section.fields):
            raise RegistryError("a device-state section returned other fields than it declares")
        answer.update(provided)
    # ADR-820 (WP-00): what the device used to decide from its own settings, from the hub's store and the registered
    # fields of every area (`agent_hub.device.decisions`); an older runner reads past it
    answer[decisions.FIELD] = decisions.compose(request)
    answer["hub_time"] = format_time(now)
    return {name: value for name, value in answer.items() if value is not OMIT}
