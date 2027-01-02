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
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.config import HubConfig
from agent_hub.crypto.encoding import format_time
from agent_hub.db import kept
from agent_hub.device import decisions
from agent_hub.device import row as device_row
from agent_hub.device.access import DeviceView, device_view_read
from agent_hub.orgs.logs import member_orgs_at_head_read
from agent_hub.registry import DEVICE_STATE_SECTIONS, RegistryError, discover

Connection = psycopg.Connection[Any]
After = Callable[[Connection], None]
"""A write that follows a read of the state (`StateRequest.after`)."""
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
    "refusal_reports": lambda: OMIT,  # ADR-5880: always provided by the sessions area (`agent_hub.scheduler.refusals`)
    "platform_join": lambda: OMIT,  # ADR-471: the organizations a platform device may still join
    "contexts": lambda: OMIT,  # ADR-111: the object limits; `size` of a chunk upload is accepted
    "central": lambda: OMIT,  # ADR-538 step P1: always provided by the central area (`agent_hub.central`)
    "central_builds": lambda: OMIT,  # ADR-538 section 4c: a runner of `ci.central_build` (`agent_hub.centralbuilds`)
    "vm_images": lambda: OMIT,  # ML-05: a runner of `vm.image_build` or `central.images` (`agent_hub.images`)
    "capacity_move": lambda: OMIT,  # ADR-631: `agent_hub.capacity`, for a runner of `capacity.move` (ADR-1284)
    "run_placements": lambda: OMIT,  # rule E-92, ADR-1776: `agent_hub.runplace`, for a runner of `run.placed`
    "work_placements": lambda: OMIT,  # ML-18: `agent_hub.workplace`, for a runner of `work.placed`
    "queue_move": lambda: OMIT,  # ADR-953: always provided by `agent_hub.capacity` (the move of a stuck work start)
    "outside_claims": lambda: OMIT,  # ADR-775 section 3: only with a log login (`agent_hub.loki`)
    "vm_class": lambda: OMIT,  # the device classes: always provided by the sessions area (`hub.device.vm_class`)
    "default_cpus": lambda: OMIT,  # KONZEPT E-84 point 2: always provided by the sessions area (`vm_size`)
    "session_vm_order": lambda: OMIT,  # ADR-1872: always provided by the sessions area (`placement.density`)
    "test_rule": lambda: OMIT,  # ADR-1594: always provided by the sessions area (`sessions.test_rule`)
    "question_rule": lambda: OMIT,  # ADR-2194: always provided by the sessions area (`sessions.question_rule`)
    "warm_pool": lambda: False,  # ADR-1824: always provided by the sessions area (the switch `warm_vm_pool`)
    "work_max_cpus": lambda: OMIT,  # ADR-1836: always provided by the sessions area (`sessions.work_cap`)
    "work_cap_scopes": lambda: OMIT,  # ADR-1836: always provided by the sessions area (`sessions.work_cap`)
    "report_vm_purpose": lambda: OMIT,  # ADR-1836: always provided by the sessions area (`sessions.work_cap`)
    "report_vm_assignment": lambda: OMIT,  # FLEET-ASSIGNMENT: always provided by the sessions area (`work_cap`)
    "report_job_disk": lambda: OMIT,  # JOB-DISK: always provided by the sessions area (`work_cap`)
    "work_start_scope": lambda: OMIT,  # ML-18: always provided by the sessions area (`work_cap`)
    "run_vm_lifetime": lambda: OMIT,  # ADR-1849: always provided by the sessions area (`sessions.run_lifetime`)
    "transition_resets": lambda: OMIT,  # always provided by the sessions area (`sessions.device_state`)
    "starts_ahead": lambda: OMIT,  # ADR-048: always provided by the sessions area (`sessions.device_state`)
    "start_steps_ahead": lambda: OMIT,  # ADR-048: always provided by the sessions area (`sessions.device_state`)
    "test_run_files": lambda: OMIT,  # ADR-2488: always provided by the sessions area (`sessions.run_files`)
    "review2_models": lambda: OMIT,  # ADR-1882: always provided by the sessions area (`sessions.review2`)
    "review2_fallbacks": lambda: OMIT,  # ADR-1882 amendment of 2026-12-23: by the sessions area (`sessions.review2`)
    "review2_task_models": lambda: OMIT,  # ADR-1882 second amendment of 2026-12-23: by `sessions.review2`
    "moved_target_rule_version": lambda: OMIT,  # ADR-1316 P9b: always provided by `agent_hub.movedtarget`
    "early_stop_rule_version": lambda: OMIT,  # #2194: `agent_hub.earlystop`, only while `work_through` is on
    "ci_retry": lambda: OMIT,  # CI-RETRY: always provided by `agent_hub.capacity` (the retry schedule of CI checks)
    "ci_placements": lambda: OMIT,  # ML-20: a runner of `ci.placed_check`, switch on or placements open (`ciplace`)
    "ci_place": lambda: OMIT,  # ML-20: with `ci_placements`, true only while `ci_check_anywhere` is on (`ciplace`)
    "ci_checks": lambda: OMIT,  # ADR-1316 P11b: the checks of the hub's own queue on the device (`cicontrol`)
    "measuring": lambda: OMIT,  # ADR-2852: the measuring VMs placed on a runner of `ci.measuring` (`measuring`)
    "guest_links": lambda: OMIT,  # ML-06: true to a platform device while `guest_hub_link` is on (`guestlink`)
    "mac_bookings": lambda: OMIT,  # ADR-1106: only while the switch `mac_booking` is on (`agent_hub.macbooking`)
    "org_names": lambda: OMIT,  # ADR-2813: `agent_hub.orgs`, while an organization the device reads has or had a name
}
"""The fields sections provide, with the value of a field no area provides."""


LIVE_SQL = (
    "SELECT s.id, s.wg_id FROM hub.session s WHERE s.device_id = %s AND s.state NOT IN ('stopped', 'failed')"
    " AND NOT (s.state = 'requested' AND s.parent_session_id IS NOT NULL AND EXISTS (SELECT 1"
    " FROM hub.access_pending a WHERE a.occasion = 'session' AND a.subject = s.id::text AND a.trigger = 'child'"
    " AND a.decided_at IS NULL)) ORDER BY s.created_at, s.id"
)
"""The device's sessions that have not ended (`StateRequest.live_sessions`), by the partial index
`session_device_open`. A child whose start an open row of `hub.access_pending` still holds, as the hub before #4724 left
one after the answer of a registration (`agent_hub.sessions.first_start`), is left out until then: its runner would
fail a session without an access order (`access_order_missing`). The open rows of `hub.access_pending` are read once,
and only when the device has a child that has not started (figures: `docs/platform/hub-call-inventory/V33.md`)."""


def live_read(device: UUID) -> kept.Read:
    """The read of `StateRequest.live_sessions`."""
    return kept.Read(LIVE_SQL, (device,))


@dataclass(frozen=True)
class StateRequest:
    """What a section provider may use: the transaction, the device, its verified view, the hub clock and config."""

    connection: Connection
    device_id: UUID
    view: DeviceView
    now: datetime
    config: HubConfig
    device_kind: str | None = None
    """The device's kind (`platform` or `org`) as the signature gate read it with the device's key
    (`keys.resolve_device`), so a section needs no statement for it; None where the caller did not pass it."""
    named: frozenset[str] | None = None
    """The abilities the request itself names (`agent_hub.device.features.renewal_abilities`)."""
    after: list[After] = field(default_factory=list)
    """What a section has to store because of this read: the route runs it after the read, in a transaction of its own
    (`agent_hub.device.routes`). In the repeatable-read one a row that another read of the device wrote meanwhile would
    fail the whole request."""

    def device(self) -> device_row.DeviceRow | None:
        """The requesting device's row: the one `active_state` read once and keeps for the request
        (`agent_hub.device.row`, ADR-1191, V1), read again only for a section called on its own. None for a device
        without a row (the signature gate admits none)."""
        return device_row.of(self.connection, self.device_id)

    def announced(self, feature: str) -> bool:
        """The device announced `feature` on its last connection (`agent_hub.device.features.announced`), from the kept
        row: no statement of its own."""
        found = self.device()
        return found is not None and feature in found.features

    def live_sessions(self) -> list[tuple[UUID, UUID]]:
        """The device's sessions that have not ended, `(session, workgroup)`, oldest first: read once for the sections
        that need them (`agent_hub.db.kept`)."""
        return kept.once(
            self.connection,
            (LIVE_SQL, self.device_id),
            lambda: [(row[0], row[1]) for row in kept.rows(self.connection, live_read(self.device_id))],
        )

    def runner_below(self) -> bool:
        """Its stored runner is below the minimum or unknown (`agent_hub.device.runner_version.device_below`, from the
        kept row)."""
        from agent_hub.device import runner_version  # noqa: PLC0415 - the runner rule imports this module's area

        return runner_version.device_below(self.connection, self.device_id)


@dataclass(frozen=True)
class Section:
    """The fields one area provides, its provider, and the lists that provider reads which are often empty (`lists`):
    `active_state` counts the rows of all areas' lists in one statement, and the provider's `agent_hub.db.kept.rows`
    then sends no statement for one without rows. Only a list whose values are known before any provider runs, and only
    one that usually has no rows: any other is counted for nothing. Which lists an area names, and the types of their
    values, follow the device's kind and the hub's switches alone, never its features, workgroups or work: the count is
    then one statement per kind, and the one device per kind the preparation reads (`agent_hub.device.rehearsal`)
    prepares it for all of them."""

    fields: tuple[str, ...]
    provide: Callable[[StateRequest], Mapping[str, Any]]
    lists: Callable[[StateRequest], Sequence[kept.Read]] = lambda _request: ()
    ahead: Callable[[StateRequest], Sequence[kept.Read]] = lambda _request: ()
    """The reads the provider needs for this device in any case: all of them go out together, beside the count."""
    of_sessions: Callable[[StateRequest], Sequence[kept.Read]] = lambda _request: ()
    """The reads whose values come from `StateRequest.live_sessions`: all of them go out together once it is read."""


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


def last_origin_seq_read(device: UUID) -> kept.Read:
    """The read of `last_origin_seq`."""
    return kept.Read("SELECT last_origin_seq FROM hub.device_stream WHERE device_id = %s", (device,))


def last_origin_seq(connection: Connection, device: UUID) -> int:
    """The last accepted outbox `origin_seq` of the device (0 before the first item)."""
    found = kept.rows(connection, last_origin_seq_read(device))
    return int(found[0][0]) if found else 0


def pending_state(now: datetime) -> dict[str, Any]:
    """The answer to a device waiting for its certification."""
    return {"state": "pending_certification", "hub_time": format_time(now)}


def active_state(
    connection: Connection,
    device: UUID,
    config: HubConfig,
    now: datetime,
    *,
    device_kind: str | None,
    named: frozenset[str] | None = None,
    after: list[After] | None = None,
) -> dict[str, Any]:
    """The desired state of an active device (module docstring); `device_kind` is the kind its key names (None for a
    key without one), required, so no caller leaves a section such as `guest_links` without it; `named` are the
    abilities the request names (`StateRequest.named`); the writes that have to follow the read are added to `after`
    (`StateRequest.after`), and a caller that gives none only reads. The device's own row is read once and kept for
    every section (`agent_hub.device.row`: about twelve probes of it per request before, #2290), and so is what several
    sections read alike (`agent_hub.db.kept`). The transaction is a repeatable-read one without JIT compilation
    (`agent_hub.device.routes.STATE_SNAPSHOT`). A device without work waits for the database twice: for its row,
    organizations and stream position, then for what the areas read for every device."""
    with kept.snapshot(connection):
        first = [device_row.row_read(device), member_orgs_at_head_read(str(device)), last_origin_seq_read(device)]
        kept.foresee(connection, (), first)
        with device_row.kept(device_row.read(connection, device)):
            return _active_state(
                connection,
                device,
                config,
                now,
                device_kind=device_kind,
                named=named,
                after=[] if after is None else after,
            )


def _active_state(
    connection: Connection,
    device: UUID,
    config: HubConfig,
    now: datetime,
    *,
    device_kind: str | None,
    named: frozenset[str] | None,
    after: list[After],
) -> dict[str, Any]:
    view = device_view_read(connection, device, config.platform_root_key)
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
    request = StateRequest(
        connection=connection,
        device_id=device,
        view=view,
        now=now,
        config=config,
        device_kind=device_kind,
        named=named,
        after=after,
    )
    areas = sections()
    kept.foresee(
        connection,
        [live_read(device), *(read for section in areas for read in section.lists(request))],
        [
            decisions.stored_read(device),
            *(read for section in areas for read in section.ahead(request)),
        ],
    )
    kept.foresee(connection, (), [read for section in areas for read in section.of_sessions(request)])
    for section in areas:
        provided = dict(section.provide(request))
        if set(provided) != set(section.fields):
            raise RegistryError("a device-state section returned other fields than it declares")
        answer.update(provided)
    # ADR-820 (WP-00): what the device used to decide from its own settings, from the hub's store and the registered
    # fields of every area (`agent_hub.device.decisions`); an older runner reads past it
    answer[decisions.FIELD] = decisions.compose(request)
    answer["hub_time"] = format_time(now)
    return {name: value for name, value in answer.items() if value is not OMIT}
