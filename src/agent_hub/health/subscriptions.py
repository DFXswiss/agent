"""The subscriptions of one organization that wait for their owner (`GET /v1/health/subscriptions`, 03-api.md section
4.1, contracts/changes/HEALTH-SUBSCRIPTIONS.md): the count an outside monitor (the operators' dashboard on
dfxserve.com) watches, so a subscription that asks for a login or a check for humans is seen before its sessions stop.

**The scope.** Exactly one organization, `AGENT_HUB_HEALTH_SUBSCRIPTION_ORG` (`config.health_subscription_org`); while
it is not set the job reads nothing and the route answers `404 not_found`. Of it only the subscription records the
organization owns itself (ADR-1892: `store.owner_records` with the organization as owner), the records the page "My
subscriptions" lists to every admin of the organization under "Waiting for your login or check" (`owner_requests` of
`GET /v1/orgs/{org}/subscriptions`, `summary.org_owner_keys`), so the admins can always clear the count themselves
(owner decision of 2026-12-23).

Never counted: every record of another owner, also one its member owner released to the organization's sessions (a
member's records are shown only to that member), the operator's token files, also while the platform log grants them
to the organization (they are shown only to the role `operator`), and every record of another organization (another
tenant). No caller chooses the organization: the route takes no parameter.

**The rule** is the one behind that list and the admins' tile "Needs a decision" (`summary.owner_keys`, `Row.asks`,
`summary.org_requests`): a record the hub verifies (`verdict.of_records`, for an organization's record its key and its
admins' signatures) whose need (`store.need_of`: the stored need of the measuring device, else a block by the
provider, else an unreadable reading) names a blocker. A record that does not verify is not counted, as the page leaves
it out.

**Who reads it.** Only the internal monitor that holds the dedicated read-only token: the route answers only a request
with `Authorization: Bearer <token>` whose SHA-256 is `AGENT_HUB_HEALTH_SUBSCRIPTION_TOKEN_SHA256`
(`agent_hub.health.routes`), never an anonymous one, and never lets a shared cache keep the answer. The hub holds only
the hash; the token lives in the monitor's deployment environment, in no repository. Even then the answer holds no
name, label, record ID, owner, device, organization ID or free text - only the number of waiting subscriptions, their
number per cause and blocker (fixed words of the hub, `need.py`) and the oldest `since`. Which subscription waits is
shown only on the protected page "My subscriptions" (`/subscriptions?waiting=1`), behind the hub's login and its
unchanged rights: every admin of the organization sees there each subscription this count holds. The monitor links
there under the label "Meine Abos"; no new view or right is added for it.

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
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.log.platform import PlatformState
from agent_hub.models import limits
from agent_hub.subscriptions import verdict as verdict_rule
from agent_hub.subscriptions.store import blocked_since, need_of, owner_records, readings_of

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
    connection: Connection, records: Sequence[tuple[UUID, UUID]], now: datetime, platform: PlatformState | None
) -> list[Waiting]:
    """The further records `(ID, owner)` that wait for their owner (module docstring, "The rule"), in the order of
    `records`."""
    if not records:
        return []
    ids = [record for record, _owner in records]
    verdicts = verdict_rule.of_records(connection, records, platform)
    stored = _stored_needs(connection, ids)
    readings = readings_of(connection, ids)
    held = limits.active(connection, [str(record) for record in ids], now)
    found = []
    for record in ids:
        if verdicts.get(record) != verdict_rule.VERIFIED:
            continue
        wanted = need_of(stored.get(record), readings.get(record), blocked_since(held.get(str(record), [])))
        if wanted is not None and wanted["blocker"] is not None:
            found.append(Waiting(str(wanted["cause"]), str(wanted["blocker"]), _since(wanted.get("since"))))
    return found


def scope_waiting(connection: Connection, org: UUID, now: datetime, platform: PlatformState | None) -> list[Waiting]:
    """Every subscription the organization `org` owns itself that waits for its admins (module docstring): its own
    records (`store.owner_records`, the records of `summary.org_owner_keys`) - nothing else."""
    records = [(identity.id, org) for identity in owner_records(connection, org)]
    return record_waiting(connection, records, now, platform)


def compute(
    connection: Connection, org: UUID, now: datetime, platform: PlatformState | None
) -> SubscriptionState | None:
    """The state of the organization at `now` (the job, module docstring); None when the hub holds no such
    organization (a mistyped setting): the job then stores nothing and the route answers `503`, never a green it
    cannot prove."""
    if connection.execute("SELECT 1 FROM hub.org WHERE id = %s", (org,)).fetchone() is None:
        return None
    found = scope_waiting(connection, org, now, platform)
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
