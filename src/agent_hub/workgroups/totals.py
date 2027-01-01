"""The stored totals of the device lists (KONZEPT E-101, migration `20261229204500_list_totals`).

`hub.list_total` holds, per list and scope, what a page shows of the whole list beside its rows:

- `outdated_vms` of a workgroup: its live VMs with a switch status on its active devices (`outdated_total`,
  `agent_hub.workgroups.read.workgroup`);
- `device_candidates` of a workgroup: the platform devices it may take (`total`, `read.candidates`);
- `org_devices` of an organization: its devices, one number per choice of the filters `retired` and `kind` (`total`,
  `read.org_devices`).

A total of a search is counted with the rows: no table can hold one number per text a person may type.

The triggers of the tables these numbers come from write a mark into `hub.list_total_due` with every change that moves
one, in the change's own transaction. The job `workgroups.list_totals` (`agent_hub.workgroups.jobs`) runs `count` until
no mark is left: it reads the marks, counts their scopes again and removes the marks it read, in one transaction whose
statements each see what is committed when they start. So the count of a scope holds every change whose mark goes, and a
change committed meanwhile keeps its own mark for the next step. `TOTALS_LOCK` lets one process count at a time: two
could otherwise store the older of their counts last.

`stored` answers a total only while no mark of its scope stands, else None, until the job counted (`INTERVAL_SECONDS` of
the job): a page of devices then shows no number, never a wrong one, and `outdated_total` is counted from the rows the
request read (`read._outdated_total`), since a web client of an earlier release needs it for the way to all of them. No
change counts in its own transaction: two changes of one scope would wait for each other's lock of its row, and among
the writers are the placements and the reports of the devices. The caller reads it in the snapshot of the rows it stands
beside (`agent_hub.db.snapshot`); in a later one a change and its count could lie between the two."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any, LiteralString
from uuid import UUID

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.db.pool import transaction

Connection = psycopg.Connection[Any]
TOTALS_LOCK = 742182204
"""The advisory lock of the counting process (transaction-scoped, tried and never waited for)."""
MARKS_MAX = 1000
"""The marks one step reads and removes."""
SCOPES_MAX = 500
"""The scopes one statement counts, so that every statement stays within its maximum (ADR-1191)."""
WHOLE = "all"
"""The name of the total without a filter."""
OUTDATED, CANDIDATES, DEVICES = "outdated_vms", "device_candidates", "org_devices"
"""The lists (`list` of both tables)."""
RETIRED: dict[str, LiteralString] = {"none": " AND d.retired_at IS NULL", "only": " AND d.retired_at IS NOT NULL"}
"""The values of the query parameter `retired` of `GET /v1/orgs/{org}/devices` and the condition of each: the list
without the devices a platform operator retired, or only those (ADR-1006)."""
KINDS: dict[str, LiteralString] = {"org": " AND d.kind = 'org'", "platform": " AND d.kind = 'platform'"}
"""The values of the query parameter `kind` of `GET /v1/orgs/{org}/devices` and the condition of each: the
organization's own devices, or the platform devices that serve it."""


def choice(retired: str | None = None, kind: str | None = None) -> str:
    """The name of the total of `org_devices` for the two filters (None: without the filter)."""
    return ".".join(name for name in (retired, kind) if name is not None) or WHOLE


_CHOICES: LiteralString = ", ".join(
    f"'{retired + '.' + kind if retired and kind else retired or kind or 'all'}', count(d.id) FILTER (WHERE true{r}{k})"
    for retired, r in (("", ""), ("none", RETIRED["none"]), ("only", RETIRED["only"]))
    for kind, k in (("", ""), ("org", KINDS["org"]), ("platform", KINDS["platform"]))
)
"""Every choice of the two filters by its name (`choice`) with its count."""
_KEEP: LiteralString = (
    " ON CONFLICT (list, scope_id) DO UPDATE SET totals = EXCLUDED.totals WHERE t.totals <> EXCLUDED.totals"
)
_INTO: LiteralString = "INSERT INTO hub.list_total AS t (list, scope_id, totals) "
COUNTS: dict[str, LiteralString] = {
    # the devices first, then their live VMs by the partial index `vm_device_counted`: the deleted VMs of a workgroup
    # stay for good, and a read by the workgroup would pass all of them
    OUTDATED: (
        "WITH a AS MATERIALIZED (SELECT a.wg_id, a.device_id FROM hub.wg_device a JOIN hub.wg w ON w.id = a.wg_id"
        " JOIN hub.org_member m ON m.org_id = w.org_id AND m.principal_id = a.device_id AND m.removed_seq IS NULL"
        " JOIN hub.device d ON d.id = a.device_id AND d.state = 'active'"
        " WHERE a.wg_id = ANY(%(ids)s::uuid[]) AND a.unassigned_seq IS NULL),"
        " v AS MATERIALIZED (SELECT v.wg_id, v.device_id FROM hub.vm v WHERE v.state <> 'deleted'"
        " AND v.upgrade IS NOT NULL AND v.device_id IN (SELECT a.device_id FROM a)),"
        " c AS (SELECT a.wg_id, count(*) AS vms FROM a JOIN v ON v.wg_id = a.wg_id AND v.device_id = a.device_id"
        " GROUP BY a.wg_id) " + _INTO + "SELECT 'outdated_vms', w.id, jsonb_build_object('all', COALESCE(c.vms, 0))"
        " FROM hub.wg w LEFT JOIN c ON c.wg_id = w.id WHERE w.id = ANY(%(ids)s::uuid[])" + _KEEP
    ),
    CANDIDATES: (
        "WITH p AS MATERIALIZED (SELECT d.id FROM hub.device d WHERE d.kind = 'platform' AND d.state = 'active'"
        " AND d.certified_seq IS NOT NULL),"
        " a AS (SELECT a.wg_id, count(*) AS taken FROM hub.wg_device a JOIN p ON p.id = a.device_id"
        " WHERE a.wg_id = ANY(%(ids)s::uuid[]) AND a.unassigned_seq IS NULL GROUP BY a.wg_id) "
        + _INTO
        + "SELECT 'device_candidates', w.id, jsonb_build_object('all', CASE WHEN o.platform_access"
        " THEN (SELECT count(*) FROM p) - COALESCE(a.taken, 0) ELSE 0 END)"
        " FROM hub.wg w JOIN hub.org o ON o.id = w.org_id LEFT JOIN a ON a.wg_id = w.id"
        " WHERE w.id = ANY(%(ids)s::uuid[])" + _KEEP
    ),
    DEVICES: (
        _INTO + "SELECT 'org_devices', o.id, jsonb_build_object(" + _CHOICES + ")"
        " FROM hub.org o LEFT JOIN (hub.org_member m JOIN hub.device d ON d.id = m.principal_id)"
        " ON m.org_id = o.id AND m.kind = 'device' AND m.removed_seq IS NULL"
        " WHERE o.id = ANY(%(ids)s::uuid[]) GROUP BY o.id" + _KEEP
    ),
}
"""The statement that counts a list for the scopes `ids` and stores what changed."""
SCOPES: dict[str, LiteralString] = {
    OUTDATED: "SELECT id FROM hub.wg ORDER BY id",
    CANDIDATES: "SELECT id FROM hub.wg ORDER BY id",
    DEVICES: "SELECT id FROM hub.org ORDER BY id",
}
"""Every scope of a list, for a mark that names none."""
MARKS: LiteralString = "SELECT id, list, scope_id FROM hub.list_total_due ORDER BY id LIMIT %s"
STORED: LiteralString = (
    "SELECT (t.totals ->> %(name)s)::bigint FROM hub.list_total t WHERE t.list = %(list)s AND t.scope_id = %(scope)s"
    " AND NOT EXISTS (SELECT 1 FROM hub.list_total_due d WHERE d.list = %(list)s"
    " AND (d.scope_id = %(scope)s OR d.scope_id IS NULL))"
)


def stored(connection: Connection, listed: str, scope: UUID, name: str = WHOLE) -> int | None:
    """The stored total `name` of the list `listed` of `scope`; None while a change of it waits for the job or the job
    never counted it (module docstring)."""
    row = connection.execute(STORED, {"list": listed, "scope": scope, "name": name}).fetchone()
    return None if row is None else int(row[0])


def _recount(connection: Connection, listed: str, scopes: Collection[UUID | None]) -> None:
    """Count the list for `scopes`, for every scope there is when one of them is None."""
    if None in scopes:
        ids = [row[0] for row in connection.execute(SCOPES[listed])]
    else:
        ids = sorted(scope for scope in scopes if scope is not None)
    for start in range(0, len(ids), SCOPES_MAX):
        # never prepared: one plan kept for all values would not know how many scopes are asked for
        connection.execute(COUNTS[listed], {"ids": ids[start : start + SCOPES_MAX]}, prepare=False)


def step(connection: Connection) -> int:
    """One step of the job in the caller's transaction: the number of marks it settled; 0 without one and while another
    process counts."""
    locked = connection.execute("SELECT pg_catalog.pg_try_advisory_xact_lock(%s)", (TOTALS_LOCK,)).fetchone()
    # a function call always answers one row
    assert locked is not None
    if not locked[0]:
        return 0
    marks = connection.execute(MARKS, (MARKS_MAX,)).fetchall()
    due: dict[str, set[UUID | None]] = {}
    for _id, listed, scope in marks:
        due.setdefault(listed, set()).add(scope)
    if marks:
        # compiling a statement over many scopes would take longer than running it (ADR-1191, `read.NO_JIT`)
        connection.execute("SET LOCAL jit = off")
        for listed, scopes in sorted(due.items()):
            _recount(connection, listed, scopes)
        connection.execute("DELETE FROM hub.list_total_due WHERE id = ANY(%s::bigint[])", ([row[0] for row in marks],))
    return len(marks)


def count(pool: ConnectionPool[Connection]) -> int:
    """Count every marked scope (module docstring); the number of marks settled."""
    settled = 0
    while True:
        with transaction(pool) as connection:
            found = step(connection)
        settled += found
        if found < MARKS_MAX:
            return settled
