"""What keeps a workgroup VM on its device and what it costs there: the `stand` of a VM in `GET /v1/platform/fleet`,
`GET /v1/orgs/{org}/devices` and `GET /v1/workgroups/{wg}` (contracts/changes/VM-STAND.md, ADR-093 addendum
VM-STAND).

The count `sessions` of a VM in those answers holds only the sessions that take a place on it
(`agent_hub.scheduler.load.OCCUPYING`). A suspended session takes none on purpose, so a stopped VM whose sessions are
all suspended reads 0 there although each of them comes back to it and its work lies on its disk. `sessions` keeps that
meaning, because the placement and the active work follow from it; `stand.sessions` counts every session that is bound
to the VM and has not ended, per state.

The device measures and reports, the hub stores and serves (rule E-76): the golden and the holds as the device reported
them (`hub.vm`), the time of the stop as the hub derived it from the reports (`hub.vm.stopped_at`,
`agent_hub.outbox.handlers_vm`), the written blocks of the disk from the newest sample of the VM.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

from agent_hub.crypto.encoding import format_time
from agent_hub.scheduler.load import OCCUPYING

SUSPENDED = "suspended"
OCCUPYING_SQL = ", ".join(f"'{state}'" for state in OCCUPYING)
STATES_SQL = (
    "(SELECT jsonb_object_agg(g.state, g.n) FROM (SELECT b.state, count(*) AS n FROM ("
    "SELECT s.state FROM hub.session s WHERE s.vm_id = {vm} AND s.vm_id IS NOT NULL"
    f" AND s.state IN ({OCCUPYING_SQL})"
    " UNION ALL SELECT s.state FROM hub.session s WHERE s.vm_id = {vm} AND s.vm_id IS NOT NULL"
    f" AND s.state = '{SUSPENDED}') b GROUP BY b.state) g)"
)
"""The sessions bound to the VM `{vm}` that have not ended, as a JSON object of their number per state; NULL without
one. Each half is a probe of its partial index (`session_vm_occupying`, `session_vm_suspended`), which the planner can
prove only from literals, so the read never meets the ended sessions of the VM."""
DISK_SQL = (
    "(SELECT m.disk_used_bytes FROM hub.metric_latest l JOIN hub.metric_sample m ON m.entity_kind = l.entity_kind"
    " AND m.entity_id = l.entity_id AND m.ts = l.ts WHERE l.entity_kind = 'vm' AND l.entity_id = {vm})"
)
"""The written blocks of the disk of the VM `{vm}` by its newest sample: two probes of primary keys."""
OUTDATED_SQL = (
    "(v.upgrade IS NOT NULL OR EXISTS (SELECT 1 FROM hub.device g WHERE g.id = v.device_id AND g.goldens @>"
    " jsonb_build_object('goldens', jsonb_build_array("
    "jsonb_build_object('version', v.golden_version, 'state', 'retired')))))"
)
"""Whether the VM `v` has an older golden than its device: the device reported it as waiting for or at the switch, or
it reported the VM's golden as retired. The second names a VM set aside after a failed restart (HOT-34), which keeps its
retired golden and has no `upgrade` from a runner before PR-5895. A probe of a primary key."""


def occupying(states: Mapping[str, int] | None) -> int:
    """`sessions` of a VM from its `STATES_SQL`: the sessions that take a place on it, never a suspended one."""
    return sum(int(count) for state, count in (states or {}).items() if state != SUSPENDED)


def causes(holds: Iterable[Mapping[str, Any]] | None) -> list[dict[str, Any]]:
    """The holds of a VM (`vm_upgrade_hold`) per cause: how many there are and since when the oldest stands, the oldest
    cause first. No session is named: the answers go to readers who may not read its workgroup."""
    found: dict[str, tuple[int, datetime]] = {}
    for hold in holds or ():
        since = datetime.fromisoformat(hold["since"])
        count, first = found.get(hold["reason"], (0, since))
        found[hold["reason"]] = (count + 1, min(first, since))
    ordered = sorted(found.items(), key=lambda item: (item[1][1], item[0]))
    return [{"reason": reason, "count": count, "since": format_time(since)} for reason, (count, since) in ordered]


def stand_json(
    golden: str,
    states: Mapping[str, int] | None,
    stopped_at: datetime | None,
    holds: Iterable[Mapping[str, Any]] | None,
    *,
    outdated: bool,
    disk: int | None,
) -> dict[str, Any]:
    """`common.json#/$defs/vm_stand` of one workgroup or pool VM; `outdated` is its `OUTDATED_SQL`. `outdated_total` of
    a workgroup counts only the VMs the device reported (`hub.vm.upgrade`)."""
    return {
        "golden_version": golden,
        "outdated": outdated,
        "sessions": {state: int(count) for state, count in sorted((states or {}).items())},
        "stopped_at": None if stopped_at is None else format_time(stopped_at),
        "disk_used_bytes": disk,
        "holds": causes(holds),
    }
