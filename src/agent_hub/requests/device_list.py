"""The devices of `GET /v1/me/devices` and one page of them (03-api.md section 4.1, contracts/changes/LISTS-ADMIN.md).

A device may be assigned to every workgroup of its organization, so the pairs of device and workgroup are many more than
the devices (300 devices in 500 workgroups: 150,000). The rows are therefore read in two steps from one snapshot: which
devices are in the list, in what order and how many (`_first`, `_places`), then the workgroups, the features and the
presence of the rows the answer holds (`_rows`). A page reads the second for its own rows alone (ADR-1191).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.credentials import eligibility
from agent_hub.crypto.encoding import format_time
from agent_hub.device import runner_version
from agent_hub.errors import HubError
from agent_hub.events import ahead, ordered, paging
from agent_hub.requests import purposes

Connection = psycopg.Connection[Any]
Item = dict[str, Any]


@dataclass(frozen=True)
class Scope:
    """Whose devices: those eligible for `user` (`eligibility.eligible_devices`), with `org` of that organization alone;
    with `holders` those that hold the credential key of `org` (`eligibility.ORG_KEY_HOLDER`, ADR-1892)."""

    user: UUID
    org: UUID | None = None
    holders: bool = False

    def workgroups(self) -> str:
        """The common table `u` of the statements, the workgroups whose devices count."""
        if self.holders:
            return eligibility.ORG_WORKGROUPS
        return eligibility.USER_WORKGROUPS if self.org is None else eligibility.USER_ORG_WORKGROUPS

    def found(self, more: str = "") -> str:
        """`workgroups` and `found`, the devices, with the columns `more` of `hub.device`."""
        return self.workgroups() + (eligibility.HOLDERS if self.holders else eligibility.ASSIGNED).format(more=more)

    def values(self) -> dict[str, Any]:
        """Their parameters."""
        return {"user": self.user, "org": self.org}


@dataclass(frozen=True)
class Choice:
    """What a request with `purpose` names: its workgroup, the device of its task and the central executors."""

    purpose: str
    wg: str | None
    first: str | None
    central: frozenset[str]


ASSIGNED_AHEAD = (
    " SELECT count(dv.state) FROM hub.device dv WHERE dv.id = ANY(ARRAY(SELECT d.device_id FROM u"
    " JOIN hub.wg_device d ON d.wg_id = u.wg_id AND d.unassigned_seq IS NULL))"
)
"""Run after `Scope.workgroups` before the statement of the list, its answer unused: it reads the devices of the
workgroups ahead (`agent_hub.events.ahead`). The list needs every one of them for its order and its total, and reads
them one after the other. The count names a column, since a scan that needs none skips the table."""
_NEWEST = (int, int, int)
"""The types of a place in the list without a purpose: newest enrolment first, then device and organization by their ID
descending, as `eligibility.eligible_devices`."""
_FIRST = (
    " SELECT c.total, p.id::text, p.kind, p.org_id::text, p.enrolled_at FROM (SELECT count(*) AS total FROM found) c"
    " LEFT JOIN (SELECT f.id, f.kind, f.org_id, f.enrolled_at FROM found f"
    " WHERE %(at)s::timestamptz IS NULL"
    " OR (f.enrolled_at, f.id, f.org_id) < (%(at)s, %(device)s::uuid, %(after)s::uuid)"
    " ORDER BY f.enrolled_at DESC, f.id DESC, f.org_id DESC LIMIT %(limit)s::bigint) p ON true"
    " ORDER BY p.enrolled_at DESC, p.id DESC, p.org_id DESC"
)
_PLACES = (
    " SELECT f.id::text, f.kind, f.org_id::text,"
    " COALESCE(s.disconnected_at IS NULL AND s.last_heartbeat_at > %(since)s, false),"
    " COALESCE(f.org_id = (SELECT u.org_id FROM u WHERE u.wg_id = %(wg)s::uuid) AND f.id IN"
    " (SELECT a.device_id FROM hub.wg_device a WHERE a.wg_id = %(wg)s::uuid AND a.unassigned_seq IS NULL), false),"
    " {meets}, {hosts}{features} FROM found f LEFT JOIN hub.device_presence s ON s.device_id = f.id"
    " ORDER BY f.org_id DESC"
)
"""What the order of a purpose compares (`purposes.choose`): the presence, the workgroup of the request, the runner's
version, for a login whether the device hosts logins (`purposes.HOSTS_LOGINS_SQL`), and the features the purpose asks
for; the rows of one device by the organization's ID descending."""
_WORKGROUPS = (
    " SELECT d.device_id::text, u.org_id::text, string_agg(d.wg_id::text, ',') FROM u JOIN hub.wg_device d"
    " ON d.wg_id = u.wg_id AND d.unassigned_seq IS NULL WHERE d.device_id = ANY(%(devices)s::uuid[])"
    " GROUP BY d.device_id, u.org_id"
)
_FACTS = (
    "SELECT d.id::text, d.features, s.last_heartbeat_at, s.disconnected_at IS NULL,"
    f" {runner_version.meets_sql('d')}, {purposes.HOSTS_LOGINS_SQL.format(device='d')}"
    " FROM hub.device d LEFT JOIN hub.device_presence s ON s.device_id = d.id"
    " WHERE d.id = ANY(%s::uuid[])"
)


def answer(
    connection: Connection,
    scope: Scope,
    now: datetime,
    window: int,
    wanted: ordered.Wanted | None,
    *,
    choice: Choice | None,
) -> dict[str, Any]:
    """The answer of `GET /v1/me/devices`: every row, or the page `wanted`; `choice` with a purpose. `connection` holds
    one snapshot (`agent_hub.db.snapshot`)."""
    # no JIT: compiling costs more than these short reads take (as `agent_hub.monitoring.read.overview`)
    connection.execute(f"SET LOCAL jit = off; {ahead.ON}")
    connection.execute(scope.workgroups() + ASSIGNED_AHEAD, scope.values())
    connection.execute(ahead.OFF)
    since = now - timedelta(seconds=window)
    if choice is None:
        page = _first(connection, scope, wanted)
        extra: dict[str, Any] = {}
    else:
        places = _places(connection, scope, choice, since)
        org = None if scope.org is None else str(scope.org)
        chosen, preferred = purposes.choose(
            places, choice.purpose, org=org, wg=choice.wg, first=choice.first, central=choice.central
        )
        page = ordered.Page(chosen, None, len(chosen))
        if wanted is not None:
            front = preferred if chosen and chosen[0]["device_id"] == preferred else None
            place = partial(purposes.position, purpose=choice.purpose, front=front, first=choice.first)
            page = ordered.page_of_sorted(chosen, place, purposes.POSITION, before=wanted.before, limit=wanted.limit)
        extra = {"preferred": preferred}
    paged = {} if wanted is None else page.extra()
    return {"devices": _rows(connection, scope, page.rows, since), **extra, **paged}


def _after(before: str | None) -> dict[str, Any]:
    """The values of the cursor in `_FIRST`; one that names no time or no ID is `400 request_invalid` at `/before`."""
    if before is None:
        return {"at": None, "device": None, "after": None}
    enrolled, device, org = ordered.parsed(before, _NEWEST)
    try:
        at = paging.EPOCH - timedelta(microseconds=int(enrolled))
        return {"at": at, "device": UUID(int=-int(device)), "after": UUID(int=-int(org))}
    except (OverflowError, ValueError):
        raise HubError("request_invalid", detail={"pointers": ["/before"]}) from None


def _first(connection: Connection, scope: Scope, wanted: ordered.Wanted | None) -> ordered.Page[Item]:
    """The devices without a purpose: all of them, or the page `wanted`."""
    limit = None if wanted is None else wanted.limit + 1
    values = {**scope.values(), **_after(None if wanted is None else wanted.before), "limit": limit}
    found = connection.execute(scope.found() + _FIRST, values).fetchall()
    total = int(found[0][0])
    rows = [row for row in found if row[1] is not None]
    items = [{"device_id": device, "kind": kind, "org_id": org} for _, device, kind, org, _ in rows]
    if wanted is None:
        return ordered.Page(items, None, total)
    kept, more = paging.cut(items, wanted.limit)
    if not more:
        return ordered.Page(kept, None, total)
    _, device, _, org, enrolled = rows[len(kept) - 1]
    following = ordered.cursor((*ordered.newest(enrolled, UUID(device)), -UUID(org).int))
    return ordered.Page(kept, following, total)


def _places(connection: Connection, scope: Scope, choice: Choice, since: datetime) -> list[Item]:
    """Every device as `purposes.choose` compares it: `can` names the asked purpose alone, `wg_ids` the asked
    workgroup alone."""
    asked = purposes.READS.get(choice.purpose, ())
    names = {f"feature_{place}": feature for place, feature in enumerate(asked)}
    features = "".join(f", %({name})s = ANY(f.features)" for name in names)
    # only a login asks it: no other purpose reads the capacity of every device
    login = choice.purpose in purposes.ORG_KEY_PURPOSES
    hosts = purposes.HOSTS_LOGINS_SQL.format(device="f") if login else "false"
    query = scope.found(f", dv.features, dv.runner_version{', dv.capacity' if login else ''}") + _PLACES.format(
        meets=runner_version.meets_sql("f"), hosts=hosts, features=features
    )
    values = {**scope.values(), "since": since, "wg": choice.wg, **names}
    able: dict[tuple[bool, ...], list[str]] = {}
    inner: list[str | None] = [choice.wg]
    outer: list[str | None] = []  # shared by the rows: nothing changes them
    items: list[Item] = []
    for device, kind, org, online, inside, meets, hosted, *announced in connection.execute(query, values):
        key = (meets, hosted, *announced)
        if key not in able:
            held = [name for name, found in zip(asked, announced, strict=True) if found]
            served = purposes.can(held, hosts_logins=hosted) if meets else []
            able[key] = [choice.purpose] if choice.purpose in served else []
        items.append(
            {
                "device_id": device,
                "kind": kind,
                "org_id": org,
                "wg_ids": inner if inside else outer,
                "online": online,
                "can": able[key],
            }
        )
    return items


def _rows(connection: Connection, scope: Scope, items: Iterable[Item], since: datetime) -> list[Item]:
    """The devices `items` as the answer names them, in their order."""
    listed = list(items)
    if not listed:
        return []
    devices = sorted({item["device_id"] for item in listed})
    workgroups = {
        (device, org): sorted(found.split(","))
        for device, org, found in connection.execute(
            scope.workgroups() + _WORKGROUPS, {**scope.values(), "devices": devices}
        )
    }
    facts: dict[str, Item] = {}
    # a row whose connection ended keeps the last contact time but is offline (agent_hub.stream.presence)
    for device, features, heartbeat, connected, meets, hosted in connection.execute(_FACTS, (devices,)):
        facts[device] = {
            "online": heartbeat is not None and connected and heartbeat > since,
            "last_seen_at": None if heartbeat is None else format_time(heartbeat),
            "features": sorted(features),
            # KONZEPT E-89: a device whose runner is below the minimum runner version serves no purpose (no new request)
            "can": purposes.can(features, hosts_logins=hosted) if meets else [],
        }
    return [
        {
            "device_id": item["device_id"],
            "kind": item["kind"],
            "org_id": item["org_id"],
            "wg_ids": workgroups[item["device_id"], item["org_id"]],
            **facts[item["device_id"]],
            **({"in_wg": item["in_wg"]} if "in_wg" in item else {}),
        }
        for item in listed
    ]
