"""Which device polls the subscription quota of which owner (03-api.md section 6.1 `quota_poll_owners`, 05-runner.md
section 10.6).

An owner is a user with a stored subscription login (`SUBSCRIPTION_KINDS`: the first program's `claude_subscription`
and - since the owner decision of 2026-12-14, which handles the second agent program's credentials exactly like the
first program's - the second program's `openai_subscription`, whose login the polling device renews as the one
renewing party, `agent_hub.credentials.renewal`; only while the feature `multi_agent` is on, `subscription_kinds`).
The devices that may poll for the owner are the
**eligible** devices of the owner (`agent_hub.credentials.eligibility`: active, member of the org, assigned to a
workgroup in which the owner has access while the owner is an active member - exactly the devices that can decrypt the
owner's `CK`) that are **online** (`agent_hub.stream.presence`: a heartbeat within `DEVICE_ONLINE_SECONDS` of a
connection that has not ended). An organization that owns subscriptions (ADR-1892) is an owner as well: its devices are
those that hold its credential key now (`eligibility.ORG_KEY_HOLDER`: its active devices assigned to one of its
workgroups with a wrap of the key's current epoch); its key is never sealed for the platform key, so a central executor
measures it only while it is one of these devices. Of these,
the device with the newest runner polls, among equals the one with the smallest ID (below). The answer is computed on
every read, so the duty moves to the next device as soon as the polling device's heartbeat is older than the online
window, and back when it returns; a device that is not online itself polls for nobody. `poll_owners(connection, device,
now, window)` gives the owners of one device, sorted.

**Among central executors only** (rule E-62, ADR-538 section 2 and section 7 step P2; ADR-090 section 4): `central`
names the central executors that take the measurement (`agent_hub.central.store.measuring`: named in a valid central
certificate, their runner announced `central.measurement`). For an owner one of them is eligible for - online or not -
no other device is a candidate any more, so the election runs among the central executors only: no runner device of
the platform and no device of an organization (the owner's order of 2026-12-21, "ich will jetzt die richtige lösung wo
die abos auf dem hub gemanaged werden, nichts anderes"; before, the owner's devices of an organization stayed
candidates under the exception of ADR-538 section 6, and one that did not measure took the duty from the executor).
While no central executor of the owner is online, no other device takes the duty back, because a renewal by two
parties loses the provider's refresh token (ADR-092 section 2). An owner no central executor is eligible
for (its executor has not joined the owner's organization yet) keeps the election of before, and so does every owner
while `central` is empty: without a central executor nothing changes.

The same rule decides which `quota` items the hub accepts (`agent_hub.usage.outbox`) and which device renews a further
subscription (`agent_hub.subscriptions.routes`): only the polling device may report an owner's windows. That it could
not open a record every eligible device may say (`eligible`, below).

**One election for both programs** (ADR-1027 section 2, ADR-1882): the device elected for an owner reads the quota of
every subscription of the owner, of the first and of the second program (`quota.family`), and renews them, primary and
further ones alike. No program has an election, a candidate or a refusal of its own; without an eligible central
executor both share the election among the online devices and leave it together (KONZEPT part D, "E-95").

**The newest runner first**: without an eligible central executor the online device with the newest runner
(`hub.device.runner_version`, an unknown version last) polls, among equals the one with the smallest ID, for every owner
alike. A runner from before the release that reads both programs outside a central executor reads the first one alone
and would leave the owner's second program unread for as long as it held the duty; its version is lower than that of
every runner that reads both, so it holds the duty only while no online device of the owner has such a runner. Among
central executors the smallest ID decides alone: each reads both programs since the reading exists.

**A device that cannot open a record steps back**: a device that repeatedly fails to open a record it is elected for
says so (`quota.unopened`, `hub.quota_unopened`, `opened_failed`). Of the candidates above the one with the fewest such
records of the owner polls, then the newest runner and the smallest ID as before. A failure counts for `UNOPENED_S` and
only while the record has the version that did not open, so the duty returns with a new version or after that time. It
changes no candidate: with an eligible central executor only the online central executors are asked, one that fails
included, and an owner whose candidates all fail keeps the order of before. A round says it of one record after the
other, and the first word can move the duty: the others count all the same, from every eligible device, else the hub
would compare one failure of the former device with all of the next one. A device can only speak against itself. The
renewal stays with one device while the duty moves (`agent_hub.credentials.claims`).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.credentials.eligibility import ORG_KEY_HOLDER
from agent_hub.db import kept
from agent_hub.db.kept import Read
from agent_hub.features import MULTI_AGENT, Switches

Connection = psycopg.Connection[Any]
SUBSCRIPTION_KINDS = ("claude_subscription", "openai_subscription")
"""The credential kinds that make a user an owner whose subscriptions one device measures and renews (module
docstring)."""
FIRST_PROGRAM_KINDS = ("claude_subscription",)
"""`SUBSCRIPTION_KINDS` while the feature `multi_agent` is off (`subscription_kinds`): the second program's login
belongs to it (condition 3 of the owner decision of 2026-12-14), so no device is elected for an owner of that kind
alone."""


def subscription_kinds(switches: Switches) -> tuple[str, ...]:
    """The kinds that make an owner in a hub with `switches` (`SUBSCRIPTION_KINDS`, `FIRST_PROGRAM_KINDS`)."""
    return SUBSCRIPTION_KINDS if switches.enabled(MULTI_AGENT) else FIRST_PROGRAM_KINDS


# The eligibility rule of agent_hub.credentials.eligibility (_ELIGIBLE) for every owner of a subscription credential,
# with whether each device is online, a platform device and a central executor that measures; a test compares the
# rule with `_ELIGIBLE`. Device IDs compare as canonical text (= byte order).
_ONLINE = (
    " EXISTS (SELECT 1 FROM hub.device_presence dp WHERE dp.device_id = {device} AND dp.disconnected_at IS NULL"
    " AND dp.last_heartbeat_at > %(since)s) AS online"
)
_USER_ELIGIBLE = (
    "SELECT a.user_id AS owner_id, d.device_id, dv.kind = 'platform' AS platform,"
    " d.device_id = ANY(%(central)s::uuid[]) AS central, dv.runner_version,"
    + _ONLINE.format(device="d.device_id")
    + " FROM hub.wg_device d"
    " JOIN hub.wg w ON w.id = d.wg_id"
    " JOIN hub.org_member md ON md.org_id = w.org_id AND md.principal_id = d.device_id AND md.removed_seq IS NULL"
    " JOIN hub.wg_access a ON a.wg_id = d.wg_id AND a.revoked_seq IS NULL AND NOT a.inherited"
    " JOIN hub.org_member mu ON mu.org_id = w.org_id AND mu.principal_id = a.user_id AND mu.removed_seq IS NULL"
    " AND mu.consented"
    " JOIN hub.device dv ON dv.id = d.device_id AND dv.state = 'active'"
    " JOIN hub.principal p ON p.id = dv.id AND p.disabled_at IS NULL"
    " JOIN hub.credential c ON c.owner_id = a.user_id AND c.kind = ANY(%(kinds)s::text[])"
    " WHERE d.unassigned_seq IS NULL"
)
_ORG_ELIGIBLE = (
    # the devices that hold an organization's credential key now (ADR-1892, `eligibility.ORG_KEY_HOLDER`): its active
    # devices assigned to one of its workgroups with a wrap of its current epoch; no organization's key is sealed for
    # the platform key, so a central executor measures an organization only while it is one of these devices
    "SELECT DISTINCT w.org_id AS owner_id, d.device_id, dv.kind = 'platform' AS platform,"
    " d.device_id = ANY(%(central)s::uuid[]) AS central, dv.runner_version,"
    + _ONLINE.format(device="d.device_id")
    + ORG_KEY_HOLDER
    + " AND EXISTS (SELECT 1 FROM hub.credential c WHERE c.owner_id = w.org_id AND c.kind = ANY(%(kinds)s::text[]))"
)
UNOPENED_S = 3600
"""How long a record a device could not open counts against it (module docstring)."""
_UNOPENED = (
    "(SELECT count(*) FROM hub.credential uc JOIN hub.quota_unopened u ON u.credential_id = uc.id"
    " AND u.version = uc.version WHERE uc.owner_id = x.owner_id AND uc.kind = ANY(%(kinds)s::text[])"
    " AND u.device_id = x.device_id AND u.failed_at > %(unopened)s)"
)
_ELIGIBLE_OWNERS = (
    "SELECT x.owner_id, x.device_id, x.platform, x.central, x.runner_version, x.online,"
    f" {_UNOPENED} AS unopened FROM (" + _USER_ELIGIBLE + " UNION " + _ORG_ELIGIBLE + ") x WHERE {owner}"
)
"""The credentials of an owner are one probe of the index `credential_owner_kinds` (owner_id, kind) (hub migration
`20261217172331_quota_push_indexes`): without it the read scanned every stored credential (100,000 rows at the volume
of `tests/platform/hub/models/test_program_quota_timing.py`) on every quota push (ADR-1191). `{owner}` is the owner's
condition on `x.owner_id`, which the server pushes into each branch of the union: the owners a device can poll for
(`OWNERS`, from `_CANDIDATES`) or one (`ONE_OWNER`). An owner is a user (`_USER_ELIGIBLE`) or, for the subscriptions
an organization owns (ADR-1892), an organization (`_ORG_ELIGIBLE`). The read of one owner is a statement of its own,
so the server keeps one plan for it; with `owner IS NULL OR ...` it planned the join of nine tables anew on every
push."""
ONE_OWNER = "x.owner_id = %(owner)s::uuid"
_CANDIDATES = (
    "SELECT o.user_id FROM hub.wg_device od JOIN hub.wg_access o"
    " ON o.wg_id = od.wg_id AND o.revoked_seq IS NULL AND NOT o.inherited"
    " JOIN hub.credential oc ON oc.owner_id = o.user_id AND oc.kind = ANY(%(kinds)s::text[])"
    " WHERE od.device_id = %(device)s::uuid AND od.unassigned_seq IS NULL"
    " UNION SELECT w.org_id FROM hub.wg_device od JOIN hub.wg w ON w.id = od.wg_id"
    " JOIN hub.credential oc ON oc.owner_id = w.org_id AND oc.kind = ANY(%(kinds)s::text[])"
    " WHERE od.device_id = %(device)s::uuid AND od.unassigned_seq IS NULL"
    " ORDER BY 1"
)
"""The owners a device can poll for, read first (`poll_owners`): only an owner the device is eligible for can elect it
- the device is then one of the owner's rows, which needs the owner's own access to a workgroup the device is assigned
to and a subscription credential -, so the election runs for these owners alone (`OWNERS`), not for every owner of
every device, and not at all without one (ADR-1191: the election over every owner and device, a join of nine tables,
took up to 22 ms of `GET /v1/device/state` on one core); the answer is the same."""
OWNERS = "x.owner_id = ANY(%(owners)s::uuid[])"
# Per owner: with an eligible central executor only the online central executors are candidates, without one every
# online eligible device; of the candidates the one with the fewest records it could not open polls, without a central
# executor then the newest runner, then the smallest ID.
_POLL = (
    "SELECT e.owner_id FROM ({eligible}) e GROUP BY e.owner_id"
    " HAVING CASE WHEN bool_or(e.central)"
    " THEN (array_agg(e.device_id::text ORDER BY e.unopened, e.device_id::text)"
    " FILTER (WHERE e.online AND e.central))[1]"
    " ELSE (array_agg(e.device_id::text ORDER BY e.unopened, e.runner_version DESC NULLS LAST, e.device_id::text)"
    " FILTER (WHERE e.online))[1] END = %(device)s ORDER BY e.owner_id"
)
_POLL_OWNERS = _POLL.format(eligible=_ELIGIBLE_OWNERS.format(owner=OWNERS))
_POLL_OWNER = _POLL.format(eligible=_ELIGIBLE_OWNERS.format(owner=ONE_OWNER))
_ELIGIBLE_DEVICE = (
    f"SELECT 1 FROM ({_ELIGIBLE_OWNERS.format(owner=ONE_OWNER)}) e WHERE e.device_id = %(device)s::uuid LIMIT 1"
)
_CENTRAL_OWNER = f"SELECT 1 FROM ({_ELIGIBLE_OWNERS.format(owner=ONE_OWNER)}) e WHERE e.central LIMIT 1"


def _params(
    now: datetime,
    window: int,
    owner: UUID | str | None,
    central: Iterable[UUID | str],
    kinds: Sequence[str] = SUBSCRIPTION_KINDS,
) -> dict[str, object]:
    return {
        "kinds": list(kinds),
        "since": now - timedelta(seconds=window),
        "unopened": now - timedelta(seconds=UNOPENED_S),
        "owner": None if owner is None else str(owner),
        "central": sorted({str(UUID(str(item))) for item in central}),
    }


def candidates_read(device_id: UUID | str, kinds: Sequence[str]) -> Read:
    """The read of the owners a device can poll for (`_CANDIDATES`)."""
    return Read(_CANDIDATES, {"kinds": list(kinds), "device": str(UUID(str(device_id)))})


def poll_owners(
    connection: Connection,
    device_id: UUID | str,
    now: datetime,
    window: int,
    owner: UUID | str | None = None,
    *,
    central: Iterable[UUID | str] = (),
    kinds: Sequence[str] = SUBSCRIPTION_KINDS,
) -> list[UUID]:
    """The owners whose subscription quota the device polls (module docstring), only `owner` when given; `central`:
    the central executors that take the measurement; `kinds` the kinds that make an owner (`subscription_kinds`)."""
    params = {**_params(now, window, owner, central, kinds), "device": str(UUID(str(device_id)))}
    if owner is None:
        candidates = [row[0] for row in kept.rows(connection, candidates_read(device_id, kinds))]
        if not candidates:
            return []
        params["owners"] = candidates
    query = _POLL_OWNERS if owner is None else _POLL_OWNER
    return [UUID(str(row[0])) for row in connection.execute(query, params).fetchall()]


def polls_for(
    connection: Connection,
    device_id: UUID | str,
    owner_id: UUID | str,
    now: datetime,
    window: int,
    *,
    central: Iterable[UUID | str] = (),
    kinds: Sequence[str] = SUBSCRIPTION_KINDS,
) -> bool:
    """The device is the one that polls the owner's quota now."""
    return bool(poll_owners(connection, device_id, now, window, owner_id, central=central, kinds=kinds))


def eligible(
    connection: Connection,
    device_id: UUID | str,
    owner_id: UUID | str,
    now: datetime,
    window: int,
    *,
    kinds: Sequence[str] = SUBSCRIPTION_KINDS,
) -> bool:
    """The device is one of those that can open the owner's subscriptions, elected or not."""
    params = {**_params(now, window, owner_id, (), kinds), "device": str(UUID(str(device_id)))}
    return connection.execute(_ELIGIBLE_DEVICE, params).fetchone() is not None


def opened_failed(
    connection: Connection, *, record: UUID, owner: UUID, device: UUID, version: int, at: datetime, now: datetime
) -> None:
    """Keep that the device could not open the owner's record at `version`; nothing for a record that has another
    version by now or belongs to another owner, nor for one stored after the device said it (`at`): that word is about
    a record removed before, whose ID and first version the stored one has again. A device says it only
    `agent_runner.quota.unopened.AFTER_S` after its first failure, so its clock may run behind by that much."""
    connection.execute(
        "INSERT INTO hub.quota_unopened (credential_id, device_id, version, failed_at)"
        " SELECT c.id, %s, c.version, %s FROM hub.credential c WHERE c.id = %s AND c.owner_id = %s AND c.version = %s"
        " AND c.kind = ANY(%s::text[]) AND c.created_at <= %s"
        " ON CONFLICT (credential_id, device_id) DO UPDATE SET version = EXCLUDED.version,"
        " failed_at = EXCLUDED.failed_at",
        (device, now, record, owner, version, list(SUBSCRIPTION_KINDS), at),
    )


def central_for(
    connection: Connection,
    owner_id: UUID | str,
    now: datetime,
    window: int,
    central: Iterable[UUID | str],
    *,
    kinds: Sequence[str] = SUBSCRIPTION_KINDS,
) -> bool:
    """The owner's subscriptions are measured centrally (module docstring): one of the central executors that take
    the measurement is eligible for the owner, online or not."""
    return connection.execute(_CENTRAL_OWNER, _params(now, window, owner_id, central, kinds)).fetchone() is not None
