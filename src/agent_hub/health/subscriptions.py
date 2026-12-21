"""The subscriptions of one organization that wait for their owner (`GET /v1/health/subscriptions`, 03-api.md section
4.1, contracts/changes/HEALTH-SUBSCRIPTIONS.md): the count an outside monitor (the operators' dashboard on
dfxserve.com) watches, so a subscription that asks for a login or a check for humans is seen before its sessions stop.

**The scope.** Exactly one organization, `AGENT_HUB_HEALTH_SUBSCRIPTION_ORG` (`config.health_subscription_org`); while
it is not set the job reads nothing and the route answers `404 not_found`. Of it only the subscriptions its sessions
may use, by the one rule of the hub (`agent_hub.subscriptions.shared.released_in`, ADR-788 section 1, the rows of the
organization's figure "net free", `summary.org_rows`, ADR-1148 section 1):

- every further subscription record whose use names that organization while its owner is an active member of it, or
  that sits in the operator's pool while the verified platform log grants the operator's subscriptions to it;
- the token files of that organization while the log grants it (`operator_subscriptions`, once per label by
  `summary.newest_files`).

Never counted: a member's primary record and every record whose use does not release it to that organization (a
private subscription serves only its owner's sessions), a record released only to another organization (another
tenant), and a record released by naming the organization whose owner left it (a record in the operator's pool counts
through the grant, as the one rule has it). No caller chooses the organization: the route takes no parameter.

**The rule** is the one behind the list "Waiting for your login or check" of "My subscriptions" and the tile "Needs a
decision" (`summary.owner_keys`, `Row.asks`), applied for each subscription's own owner: a record the hub verifies
(`verdict.of_records`) whose need (`store.need_of`: the stored need of the measuring device, else a block by the
provider, else an unreadable reading) names a blocker, or a token file that cannot be read. A record that does not
verify is not counted, as the page leaves it out.

**Who reads it.** Only the internal monitor that holds the dedicated read-only token: the route answers only a request
with `Authorization: Bearer <token>` whose SHA-256 is `AGENT_HUB_HEALTH_SUBSCRIPTION_TOKEN_SHA256`
(`agent_hub.health.routes`), never an anonymous one, and never lets a shared cache keep the answer. The hub holds only
the hash; the token lives in the monitor's deployment environment, in no repository. Even then the answer holds no
name, label, record ID, owner, device, organization ID or free text - only the number of waiting subscriptions, their
number per cause and blocker (fixed words of the hub, `need.py`) and the oldest `since`. The count is organization-wide;
which subscription waits is shown only on the protected page "My subscriptions" (`/subscriptions?waiting=1`), behind
the hub's login and its unchanged rights, and there only the cases the signed-in person may see: their own
subscriptions and, for the holder of the role `operator`, the granted token files - never another member's record. The
monitor links there under the label "Meine Abos" and says so; no new view or right is added for it.

**When.** The job `health.subscription_state` (`agent_hub.health.jobs`) computes the state every `REFRESH_SECONDS`
and puts it into `STATES`; the route reads only that and never the database (ADR-1191 section 4). A stored state older
than `CACHE_SECONDS`, or none, is `503 unavailable` (the code of `GET /v1/health`): the monitor shows "No data",
never a green it cannot prove. `ok` and `waiting` are both `200`: the answer was computed, the monitor judges it. A
recovered subscription leaves the count with the next run of the job: the need is cleared by the device's next
reading, the block by a new login (`store.need_of`), so the state goes back to `ok` by itself.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.log.platform import PlatformState
from agent_hub.models import limits
from agent_hub.models.quotas import operator_subscriptions
from agent_hub.subscriptions import summary
from agent_hub.subscriptions import verdict as verdict_rule
from agent_hub.subscriptions.shared import Release, admin_orgs_of, released_in
from agent_hub.subscriptions.store import MANUAL, UNREADABLE, blocked_since, need_of, readings_of

Connection = psycopg.Connection[Any]

OK = "ok"
WAITING = "waiting"
UNKNOWN = "unknown"
CACHE_SECONDS = 300
"""A stored state is served for this long after its computation: five runs of the job."""
REFRESH_SECONDS = 60.0
"""The job `health.subscription_state` computes the state this often."""
MAX_TOKEN_CHARS = 512
"""A longer bearer token is refused without hashing it."""
FILE_CAUSE = UNREADABLE
"""The cause of a token file that cannot be read: its operator logs it in on the device (`summary.file_row`)."""
NEEDS_SELECT = "SELECT credential_id, cause, blocker, since FROM hub.subscription_need WHERE credential_id = ANY(%s)"


@dataclass(frozen=True)
class Waiting:
    """One subscription of the scope that waits for its owner: only its cause, blocker and since leave this module."""

    cause: str
    blocker: str
    since: datetime | None


@dataclass(frozen=True)
class SubscriptionState:
    """The state the route answers (module docstring): `ok` (none waits), `waiting` (at least one) or `unknown`."""

    status: str
    checked_at: datetime | None
    waiting: tuple[Waiting, ...] = ()

    @property
    def known(self) -> bool:
        return self.status != UNKNOWN

    def body(self) -> dict[str, Any]:
        """The `200` body (contracts/api/health-subscriptions.response.json): counts and fixed words only."""
        counts = Counter((item.cause, item.blocker) for item in self.waiting)
        times = [item.since for item in self.waiting if item.since is not None]
        return {
            "status": self.status,
            "checked_at": None if self.checked_at is None else format_time(self.checked_at),
            "waiting": len(self.waiting),
            "causes": [
                {"cause": cause, "blocker": blocker, "count": count}
                for (cause, blocker), count in sorted(counts.items())
            ],
            "oldest_since": format_time(min(times)) if times else None,
        }


UNKNOWN_STATE = SubscriptionState(UNKNOWN, None)


def _since(text: Any) -> datetime | None:
    if not isinstance(text, str):
        return None
    try:
        return parse_time(text)
    except (CryptoError, ValueError):
        return None


def _stored_needs(connection: Connection, records: Sequence[UUID]) -> dict[UUID, dict[str, Any]]:
    """The stored needs of `records` in one read, as `need.of_owner` gives them for one owner."""
    if not records:
        return {}
    rows = connection.execute(NEEDS_SELECT, (list(records),)).fetchall()
    return {UUID(str(row[0])): {"cause": row[1], "blocker": row[2], "since": format_time(row[3])} for row in rows}


def record_waiting(
    connection: Connection, releases: Sequence[Release], now: datetime, platform: PlatformState | None
) -> list[Waiting]:
    """The released records that wait for their owner (module docstring, "The rule"), in the order of `releases`."""
    if not releases:
        return []
    ids = [release.id for release in releases]
    verdicts = verdict_rule.of_records(connection, [(release.id, release.owner) for release in releases], platform)
    stored = _stored_needs(connection, ids)
    readings = readings_of(connection, ids)
    held = limits.active(connection, [str(record) for record in ids], now)
    found = []
    for release in releases:
        if verdicts.get(release.id) != verdict_rule.VERIFIED:
            continue
        wanted = need_of(stored.get(release.id), readings.get(release.id), blocked_since(held.get(str(release.id), [])))
        if wanted is not None and wanted["blocker"] is not None:
            found.append(Waiting(str(wanted["cause"]), str(wanted["blocker"]), _since(wanted.get("since"))))
    return found


def file_waiting(entries: Iterable[dict[str, Any]]) -> list[Waiting]:
    """The token files that cannot be read (`summary.file_row`: `asks`), since their last read."""
    return [Waiting(FILE_CAUSE, MANUAL, _since(entry.get("fetched_at"))) for entry in entries if not entry["readable"]]


def scope_waiting(
    connection: Connection, org: UUID, now: datetime, platform: PlatformState | None, *, admin: bool = False
) -> list[Waiting]:
    """Every subscription of the organization `org` that waits for its owner (module docstring): its token files while
    the platform log grants it, then the further records the one rule releases for it - nothing else. For an admin's
    private organization while the switch `admin_private_accesses` is on (`admin`, ADR-1907) also those of the
    organizations its sessions are served for (`shared.admin_orgs_of`); never the other way."""
    served = [org, *(UUID(found) for found in admin_orgs_of(connection, [str(org)], on=admin))]
    granted = [found for found in served if platform is not None and platform.operator_subscribed(str(found))]
    files = summary.newest_files(operator_subscriptions(connection, granted_org, now) for granted_org in granted)
    releases = released_in(connection, [str(found) for found in served], platform)
    return [*file_waiting(files), *record_waiting(connection, releases, now, platform)]


def compute(
    connection: Connection, org: UUID, now: datetime, platform: PlatformState | None, *, admin: bool = False
) -> SubscriptionState | None:
    """The state of the organization at `now` (the job, module docstring); None when the hub holds no such
    organization (a mistyped setting): the job then stores nothing and the route answers `503`, never a green it
    cannot prove. `admin`: the switch `admin_private_accesses` (`scope_waiting`)."""
    if connection.execute("SELECT 1 FROM hub.org WHERE id = %s", (org,)).fetchone() is None:
        return None
    found = scope_waiting(connection, org, now, platform, admin=admin)
    return SubscriptionState(WAITING if found else OK, now, tuple(found))


@dataclass(frozen=True)
class Served:
    """A state and the seconds it stays fresh (the route sends `no-store` whatever they are)."""

    state: SubscriptionState
    keep_seconds: int


class StateStore:
    """The last state per organization of this hub process, written only by the job and read by the route without a
    wait, as `agent_hub.health.backup.StateStore`: one dict item replaced or read in one atomic step. A state older than
    `CACHE_SECONDS`, one from the future (the clock went back) and none at all are `UNKNOWN_STATE` with `keep_seconds`
    0."""

    def __init__(self) -> None:
        self._entries: dict[str, SubscriptionState] = {}

    def put(self, org: str, state: SubscriptionState) -> None:
        self._entries[org] = state

    def served(self, org: str, now: datetime) -> Served:
        state = self._entries.get(org)
        if state is None or state.checked_at is None:
            return Served(UNKNOWN_STATE, 0)
        age = (now - state.checked_at).total_seconds()
        if 0 <= age < CACHE_SECONDS:
            return Served(state, math.floor(CACHE_SECONDS - age))
        return Served(UNKNOWN_STATE, 0)


STATES = StateStore()
"""The states of this hub process: the job `health.subscription_state` writes them, the route reads them."""
