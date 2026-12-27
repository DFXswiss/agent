"""Who used how much of which Claude subscription (ADR-103 section 2; 03-api.md section 4.8): the answer of `GET
/v1/me/subscriptions/usage`.

Periods (`period`):

- `five_hour` and `week`: the running window of each subscription as its newest reading names it (`five_hour`,
  `seven_day`): from `resets_at` minus 5 hours (7 days) until now, while `resets_at` lies in the future and the
  reading is readable; then `measured` carries the window's `used_percent`, `resets_at` and the reading's
  `fetched_at`. Without such a reading the last 5 hours (7 days) count and `measured` is null.
- `range`: `since` (required) to `until` (default now), at most 92 days (`agent_hub.analysis.reads.period`); the
  provider measures no quota for an arbitrary span, so `measured` is null.

The tokens are those of `hub.subscription_usage` (`agent_hub.subscriptions.outbox`) in the slots from the slot of the
start up to the end, so a span is exact to five minutes. Per person: requests, the four token counts, `tokens` (their
sum), `sessions` (distinct sessions), `token_share` (the person's tokens over the tokens of everybody on that
subscription in the span; 0 without any) and `estimated_percent` = `token_share` x `measured.used_percent` (null
without `measured`). The provider measures the quota per subscription only, so this share of the quota is an
**estimate**: it splits the measured use - also any use outside the platform - in proportion to the tokens the
platform saw.

Per person also `by_session` (ADR-103 section 5): the sessions that used the subscription in the span, the latest use
first (then the session ID), at most `BY_SESSION_MAX` (`by_session_truncated: true` when more were cut): the session
and task IDs, `readable` (the caller reads the session's workgroup, so its client may open the task's title) with
that workgroup's `wg_id` and `org_id` (null when not readable), the
first and the last use (the start of the first and the end of the last five-minute slot) and the person's requests and
four token counts in that session with their sum. The optional filter `session` and/or `task` keeps only the use of
that session or of that task's sessions in `by_session`, leaves out every person and subscription without such use (an
own subscription too) and changes no figure of a person or of the total: the shares stay those of the whole span.

Who sees what (ADR-103 section 3 as amended by ADR-896): every subscription the caller **owns** is listed (also
without any use), with every person and the `total`. A subscription of the caller's **workspace** - one of another owner
the caller's sessions may use through one of the caller's organizations (`shared.usable_by`, the scope of `shared` of
`GET /v1/me/subscriptions`) - is listed when anybody used it in the span, with `workspace: true`, every person of the
use by the sessions of its workspace organizations (`Shared.workspace`: the caller's organizations whose sessions may
use it) and the caller's own use, and their `total`. Any other subscription of another owner is listed when the caller
used it in the span, with the caller's own row only and `total` null. `token_share` is always over the tokens of
everybody on the subscription. Numbers only: no content, no name, no address (the clients name the people by the
organization's member list; the owner's client opens its own records for names; another person's subscription is named
by its owner, one of `shared` of `GET /v1/me/subscriptions` by its ID instead - ADR-703 section 6: every further one of
another owner, which the clients tell by its `primary` flag alone, also one that list does not hold).

Order: the caller's own subscriptions in the order of `GET /v1/me/subscriptions` (newest change first), then the
workspace's in the order of `shared` (newest change first), then the others by owner and ID; people by tokens
(descending), then user ID.

With `limit` (1 to 200) at most that many rows of each list, of `subscriptions` at most `ROWS_MAX` and of a list
inside a row at most `NESTED_MAX`, with `part` (`subscriptions`, `people`) one page of that
list (`answer`); every figure stays the one of the whole answer. `subscription` narrows a page of `people` to the use of
one subscription, so its figures and `people_total` are those of this subscription alone; `part=sessions` with
`subscription` and `user` is the whole `by_session` of a person page by page (`Asked`).

Per person across every subscription of the answer (`people` and `people_total`, `people_of`; the owner's decision of
2026-12-11: "ich will wissen welcher mitarbeiter wieviel kontigent verbraucht hat, von welchem abo er es verbraucht hat
ist absolutes detail"): each person listed in any entry once, with the sums of the entry rows' requests and token
counts, `sessions` (the distinct sessions of the person on the rows the caller sees of the entries the person is listed
in, whole span), `quota_percent` -
the person's consumption in percent of **one subscription's quota**: the sum of the person's `estimated_percent` over
the subscriptions with a measured window, so 100 means one full window of one subscription (null when none of the
person's subscriptions has a measured window, always for `range`) -, `quota_share` (the person's `quota_percent` over
the sum of everybody's; 0 when that sum is 0; null with `quota_percent` null), `token_share` (the person's tokens over
the tokens of every listed person; 0 without any) and `subscriptions`: per subscription the person used its ID,
`tokens`, `token_share` and `estimated_percent` as in the entry, the largest estimated share first (null last), then
the most tokens, then the ID. People by `quota_percent` (descending, null last), then tokens (descending), then user
ID. `people_total`: `people` (how many), the sums of the counts, `sessions` (distinct over everybody) and
`quota_percent` (the sum, null when nobody has one). Under the filter `session`/`task` the people are built from the
entries as the filter leaves them: a person left out of one entry and kept in another has only the sums, sessions and
`quota_percent` of the entries the person is kept in (each figure of an entry stays one of the whole span), and
`quota_share`, `token_share` and `people_total` are over the people kept.

`shared_rows(connection, caller, now, platform)` (ADR-703): `shared` of `GET /v1/me/subscriptions` - per subscription
of another owner the caller's sessions may use (`agent_hub.subscriptions.shared.usable_by`) its ID, `provider` (the
provider family of its agent program, as in the summary; ADR-1882 amendment of 2026-12-25), `via`, `owner_id`
(ADR-754: the owner's ID when `via` names an organization - the caller and the owner are both active members of it -,
null when only the operator's pool makes it usable; `Shared.owner_shown`), its newest
reading without the measuring device, the hub's `state` and `fable_state` by the rule of a further subscription
(`agent_hub.models.quotas.further_usage`; not usable while no device runs sessions on it, `unopened`), `mine`: per
running window (`five_hour`, `week`, as above) the caller's requests, tokens, sessions, `token_share` and
`estimated_percent` (the caller's row; zero without use, `estimated_percent` null without a measured window),
and `tasks`: the caller's tasks with their sessions on it in the running week, the newest use first
(at most `MAX_SESSIONS` sessions, `tasks_truncated` when that bound left some out;
only tasks whose workgroup the caller reads, as `readable` of `by_session`; `last_used_at` the end of the newest slot,
as `last_at` of `by_session`), and `address`: the subscription's address sealed for the members of one of the caller's
organizations through which the caller sees it, or why there is none (`agent_hub.subscriptions.addresses`,
ADR-1892 section 6c). Nothing else about the owner (no name - the caller's client reads it in the organization's member
list -, no plain address, no device, no owner ID of a pool-only one) and nothing of other people but the measured
percentage of the whole subscription. Every such subscription is listed, with no bound: what a session
may be placed on is shown (ADR-788 section 2 l; the page windows the list).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.analysis.reads import period
from agent_hub.credentials.records import MAX_SUBSCRIPTIONS
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.errors import HubError
from agent_hub.events import ordered
from agent_hub.events.routes import parse_uuid
from agent_hub.log.platform import PlatformState
from agent_hub.models import limits
from agent_hub.models.quotas import further_state as state_of
from agent_hub.models.quotas import unopened
from agent_hub.orgs import rights
from agent_hub.subscriptions import addresses
from agent_hub.subscriptions.outbox import SLOT, slot_of
from agent_hub.subscriptions.sessions import figures
from agent_hub.subscriptions.shared import LOG, SHARED_ANSWER, Shared, usable_by, without_device
from agent_hub.subscriptions.store import owner_records, reading_of, readings_of
from agent_hub.subscriptions.usagehours import USED_SPANS, hour_of, whole_from

Connection = psycopg.Connection[Any]
PERIODS = ("five_hour", "week", "range")
WINDOWS: Mapping[str, tuple[str, timedelta]] = {
    "five_hour": ("five_hour", timedelta(hours=5)),
    "week": ("seven_day", timedelta(days=7)),
}
COUNTS = ("requests", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
TOKENS = COUNTS[1:]
ROWS = (
    "SELECT s.place, u.user_id, u.org_id, u.session_id, u.first, u.last, "
    + ", ".join(f"u.{name}" for name in COUNTS)
    + " FROM unnest(%(ids)s::uuid[], %(sinces)s::timestamptz[]) WITH ORDINALITY AS s(id, since, place)"
    " CROSS JOIN LATERAL"
    " (SELECT r.user_id, r.org_id, r.session_id, min(r.slot) AS first, max(r.slot) AS last, "
    + ", ".join(f"sum(r.{name})::bigint AS {name}" for name in COUNTS)
    + " FROM hub.subscription_usage r WHERE r.credential_id = s.id AND r.slot >= s.since AND r.slot < %(until)s"
    " GROUP BY r.user_id, r.org_id, r.session_id) u"
)
"""The use of the records `ids`, each from its own start `sinces` to `until`: one row per person, organization and
session with the first and the last slot and the sums. Every figure of the answer comes from these rows, so an answer
reads the use of all of its subscriptions in one statement and one snapshot."""
_USED_ROWS = (
    " FROM unnest(%(ids)s::uuid[], %(sinces)s::timestamptz[], %(own)s::boolean[]) WITH ORDINALITY"
    " AS s(id, since, own, place) CROSS JOIN LATERAL (SELECT r.user_id, r.org_id, r.session_id, r.slot, "
    + ", ".join(f"r.{name}" for name in COUNTS)
    + " FROM hub.subscription_usage r WHERE r.credential_id = s.id AND r.slot >= s.since AND r.slot < %(until)s"
    " OFFSET 0) r"
)
_SEEN_ROWS = (
    " WHERE (s.own OR r.user_id = %(caller)s OR (s.place, r.org_id) IN"
    " (SELECT w.place, w.org FROM unnest(%(places)s::bigint[], %(orgs)s::uuid[]) AS w(place, org)))"
)
"""The rows of use the caller sees (`uses_of`): every one of an own record, else the own ones and those by the sessions
of the workspace organizations."""
COUNTED = (
    "SELECT s.place, r.user_id, count(DISTINCT r.session_id), "
    + ", ".join(f"sum(r.{name})::bigint" for name in COUNTS)
    + _USED_ROWS
    + _SEEN_ROWS
    + " GROUP BY GROUPING SETS ((s.place, r.user_id){more})"
)
"""The figures of a page without its sessions: the distinct sessions and the sums per person on a record and `more`, the
sets of `SETS` the page shows. 60,000 separate sessions take 45 ms with all of them, where `ROWS` sends each session
(ADR-1191)."""
SETS: Mapping[str | None, str] = {
    None: ", (s.place), (r.user_id), ()",
    "subscriptions": ", (s.place)",
    "people": ", (r.user_id), ()",
}
"""Per list of a page the further distinct sessions it names: of each record, of each person and of everybody."""
ALL_TOKENS = (
    "SELECT s.place, sum(" + " + ".join(f"r.{name}" for name in TOKENS) + ")::bigint" + _USED_ROWS + " GROUP BY s.place"
)
"""The tokens of everybody on each record, also of the rows the caller does not see."""
LATEST = (
    "SELECT x.place, x.user_id, x.session_id, x.first, x.last, "
    + ", ".join(f"x.{name}" for name in COUNTS)
    + " FROM (SELECT g.place, g.user_id, g.session_id, g.first, g.last, "
    + ", ".join(f"g.{name}" for name in COUNTS)
    + ", row_number() OVER (PARTITION BY g.place, g.user_id ORDER BY g.last DESC, g.session_id) AS number"
    " FROM (SELECT s.place, r.user_id, r.session_id, min(r.slot) AS first, max(r.slot) AS last, "
    + ", ".join(f"sum(r.{name})::bigint AS {name}" for name in COUNTS)
    + _USED_ROWS
    + _SEEN_ROWS
    + " AND (s.place, r.user_id) IN (SELECT p.place, p.person FROM"
    " unnest(%(pair_places)s::bigint[], %(pair_people)s::uuid[]) AS p(place, person))"
    " GROUP BY s.place, r.user_id, r.session_id) g) x WHERE x.number <= %(limit)s"
)
"""The latest sessions of some people on some records, at most `limit` of each."""
OF_PERSON = (
    "WITH u AS MATERIALIZED (SELECT r.session_id, min(r.slot) AS first, max(r.slot) AS last, "
    + ", ".join(f"sum(r.{name})::bigint AS {name}" for name in COUNTS)
    + " FROM hub.subscription_usage r WHERE r.credential_id = %(record)s AND r.user_id = %(user)s"
    " AND r.slot >= %(since)s AND r.slot < %(until)s AND (%(every)s OR r.org_id = ANY(%(orgs)s::uuid[]))"
    " GROUP BY r.session_id)"
    " SELECT n.total, p.session_id, p.first, p.last, "
    + ", ".join(f"p.{name}" for name in COUNTS)
    + " FROM (SELECT count(*) AS total FROM u) n LEFT JOIN LATERAL"
    " (SELECT u.session_id, u.first, u.last, "
    + ", ".join(f"u.{name}" for name in COUNTS)
    + " FROM u WHERE %(last)s::timestamptz IS NULL OR u.last < %(last)s::timestamptz"
    " OR (u.last = %(last)s::timestamptz AND u.session_id > %(session)s::uuid)"
    " ORDER BY u.last DESC, u.session_id LIMIT %(limit)s) p ON true ORDER BY p.last DESC, p.session_id"
)
"""The sessions of one person on one record in its span, the latest use first, from a place on, and in every row their
whole number - also in the one empty row of a page without a session."""
PLACES = "SELECT id, task_id, wg_id, org_id FROM hub.session WHERE id = ANY(%s::uuid[])"
READABLE = (
    "SELECT a.wg_id FROM hub.wg_access a JOIN hub.wg w ON w.id = a.wg_id"
    " JOIN hub.org_member m ON m.org_id = w.org_id AND m.principal_id = a.user_id AND m.removed_seq IS NULL"
    " WHERE a.user_id = %s AND a.revoked_seq IS NULL AND a.wg_id = ANY(%s::uuid[])"
)
"""The workgroups of `PLACES` the caller reads (`rights.wg_access` for many at once)."""
USED = (
    "SELECT DISTINCT credential_id FROM hub.subscription_usage"
    " WHERE credential_id = ANY(%s::uuid[]) AND slot >= %s AND slot < %s"
)
"""The subscriptions of the caller's workspace with any use in the widest span of the answer."""
BY_SESSION_MAX = 500
"""The sessions of one person in one entry, the latest use first (`by_session_truncated` when more were cut)."""
FOREIGN = (
    "SELECT DISTINCT u.credential_id, u.owner_id, c.is_primary FROM hub.subscription_usage u"
    " JOIN hub.credential c ON c.id = u.credential_id"
    " WHERE u.user_id = %s AND u.owner_id <> %s AND u.slot >= %s AND u.slot < %s ORDER BY u.owner_id, u.credential_id"
)
MAX_ANSWER = MAX_SUBSCRIPTIONS + SHARED_ANSWER + 1000
"""The most subscriptions one answer holds by its contract: every own record (`MAX_SUBSCRIPTIONS`), the workspace's
up to the bound of the list (`shared.SHARED_ANSWER`, ADR-896) and 1000 others the caller used. Above it the answer is
logged (`subscriptions_usage_over_answer`), never cut: what a member may see is shown, as the list does."""
PROVIDER = "claude"
"""The provider family of a shared subscription of the first program (`Shared.family` None), as
`summary.PROVIDER`."""
MAX_SESSIONS = 100
"""The most sessions of the caller one shared subscription names (the newest use first; `tasks_truncated` when the
bound left some out)."""
SHARED_FIGURES = ("requests", "tokens", "sessions", "token_share", "estimated_percent")


@dataclass(frozen=True)
class Span:
    """The span of one subscription and the measured window that belongs to it (None for none)."""

    since: datetime
    until: datetime
    measured: dict[str, Any] | None


def checked(name: str | None, since: str | None, until: str | None, now: datetime) -> tuple[str, Span | None]:
    """The period of a request: its name and, for `range`, its span (`400 request_invalid` with the pointer)."""
    if name not in PERIODS:
        raise HubError("request_invalid", detail={"pointers": ["/period"]})
    if name != "range":
        if since is not None or until is not None:
            raise HubError("request_invalid", detail={"pointers": ["/since" if since is not None else "/until"]})
        return name, None
    found = period({"since": since, "until": until}, now, since_required=True)
    return name, Span(found.since, found.until, None)


@dataclass(frozen=True)
class Narrow:
    """The optional filter of a request: only the use of this session and/or of this task's sessions."""

    session: UUID | None = None
    task: UUID | None = None

    @property
    def on(self) -> bool:
        return self.session is not None or self.task is not None


def narrowed(session: str | None, task: str | None) -> Narrow:
    """The filter of a request (`400 request_invalid` with the pointer of a value that is no UUID in canonical form)."""
    found: dict[str, UUID | None] = {}
    for name, value in (("session", session), ("task", task)):
        try:
            found[name] = parse_uuid(value)
        except ValueError:
            raise HubError("request_invalid", detail={"pointers": [f"/{name}"]}) from None
    return Narrow(**found)


@dataclass(frozen=True)
class Asked:
    """What a page of `people` or `sessions` is about: the use of one subscription only, of one person on it, and the
    order of the people."""

    subscription: UUID | None = None
    user: UUID | None = None
    sort: str | None = None


ALL_USE = Asked()
SHARE, BY_TOKENS = "share", "tokens"
"""The values of `sort` of `people`: by the share of the quota (`_consumed`, the list's own order), or by the tokens."""


def asked(part: str | None, narrow: Narrow, *, subscription: str | None, user: str | None, sort: str | None) -> Asked:
    """`subscription`, `user` and `sort` of a request; `400 request_invalid` with the pointer of the first one that is
    malformed, missing (`part=sessions` needs the first two) or no matter of the list `part`, as the filter `narrow` is
    none of `part=sessions`."""
    found: dict[str, UUID | None] = {}
    for name, value, parts in (("subscription", subscription, ("people", "sessions")), ("user", user, ("sessions",))):
        try:
            found[name] = parse_uuid(value)
        except ValueError:
            raise HubError("request_invalid", detail={"pointers": [f"/{name}"]}) from None
        if (value is None and part == "sessions") or (value is not None and part not in parts):
            raise HubError("request_invalid", detail={"pointers": [f"/{name}"]})
    if part == "sessions" and narrow.on:
        raise HubError("request_invalid", detail={"pointers": ["/session" if narrow.session is not None else "/task"]})
    if sort is not None and (part != "people" or sort not in (SHARE, BY_TOKENS)):
        raise HubError("request_invalid", detail={"pointers": ["/sort"]})
    return Asked(found["subscription"], found["user"], sort)


def window_span(name: str, reading: Mapping[str, Any] | None, now: datetime) -> Span:
    """The running window `name` of a subscription by its reading (module docstring)."""
    window_id, length = WINDOWS[name]
    if reading is not None and not reading["unreadable"]:
        for window in reading["windows"]:
            resets = window.get("resets_at")
            if window.get("window") != window_id or resets is None:
                continue
            end = parse_time(resets)
            if end <= now:
                break
            fetched = reading["fetched_at"]
            measured = {"used_percent": window["used_percent"], "resets_at": resets, "fetched_at": fetched}
            return Span(end - length, now, measured)
    return Span(now - length, now, None)


def _figures(values: tuple[Any, ...], sessions: int) -> dict[str, int]:
    found = {name: int(value) for name, value in zip(COUNTS, values, strict=True)}
    return {**found, "tokens": sum(found[name] for name in TOKENS), "sessions": sessions}


@dataclass(frozen=True)
class Listed:
    """One subscription of the answer: its place in the order of a page, the record, its span and, of a subscription of
    another owner in the caller's workspace (ADR-896), the caller's workspace organizations (None for one outside)."""

    place: tuple[int, int, int]
    record: UUID
    owner: UUID
    primary: bool
    span: Span
    workspace: list[str] | None = None


@dataclass
class Use:
    """What one person used of one subscription in one session: the first and the last slot and the sums."""

    first: datetime
    last: datetime
    sums: tuple[int, ...]

    def with_(self, other: Use) -> Use:
        sums = tuple(mine + more for mine, more in zip(self.sums, other.sums, strict=True))
        return Use(min(self.first, other.first), max(self.last, other.last), sums)


@dataclass
class Uses:
    """The use of one subscription in its span: the tokens of everybody (the base of every `token_share`, ADR-103
    section 2) and, of the rows the caller sees (module docstring), each person's sessions."""

    tokens: int = 0
    people: dict[UUID, dict[UUID, Use]] = field(default_factory=dict)


def uses_of(connection: Connection, listed: Sequence[Listed], caller: UUID) -> list[Uses]:
    """The use of each of `listed` (`ROWS`, one statement). The caller sees every row of an own record, else the own
    rows and, of a subscription of the caller's workspace, those of the sessions of its workspace organizations."""
    found = [Uses() for _ in listed]
    if not listed:
        return found
    seen = [None if item.owner == caller else frozenset(item.workspace or ()) for item in listed]
    params = {
        "ids": _uuids(item.record for item in listed),
        "sinces": _times(slot_of(item.span.since) for item in listed),
        "until": listed[0].span.until,
    }
    for place, user, org, session, first, last, *sums in connection.execute(ROWS, params).fetchall():
        uses, orgs = found[place - 1], seen[place - 1]
        uses.tokens += sum(sums[1:])
        if orgs is None or user == caller or str(org) in orgs:
            sessions = uses.people.setdefault(user, {})
            use, known = Use(first, last, tuple(sums)), sessions.get(session)
            sessions[session] = use if known is None else known.with_(use)
    return found


@dataclass(frozen=True)
class Person:
    """What one person used of one subscription: the sums and the number of the sessions."""

    sums: tuple[int, ...]
    sessions: int


@dataclass
class Counted:
    """The figures of one subscription as `Uses` gives them, without the sessions themselves."""

    tokens: int = 0
    sessions: int = 0
    people: dict[UUID, Person] = field(default_factory=dict)


def counted_uses(uses: Uses) -> Counted:
    people = {
        user: Person(tuple(sum(column) for column in zip(*(use.sums for use in own.values()), strict=True)), len(own))
        for user, own in uses.people.items()
    }
    distinct = {session for found in uses.people.values() for session in found}
    return Counted(uses.tokens, len(distinct), people)


def _seen(listed: Sequence[Listed], caller: UUID) -> dict[str, Any]:
    """The parameters of `_USED_ROWS` and `_SEEN_ROWS` for `listed` (at least one; every span ends at the same
    moment)."""
    workspace = [(place, org) for place, item in enumerate(listed, start=1) for org in item.workspace or ()]
    return {
        "ids": _uuids(item.record for item in listed),
        "sinces": _times(slot_of(item.span.since) for item in listed),
        "own": [item.owner == caller for item in listed],
        "until": listed[0].span.until,
        "caller": caller,
        "places": [place for place, _ in workspace],
        "orgs": _uuids(UUID(org) for _, org in workspace),
    }


def counted_of(
    connection: Connection, listed: Sequence[Listed], caller: UUID, part: str | None
) -> tuple[list[Counted], dict[str, int], int]:
    """The figures of each of `listed` as the caller sees them (`uses_of`), the distinct sessions of each person over
    all of them and those of everybody, as far as the list `part` names them (`COUNTED`, `SETS`; 0 else)."""
    found = [Counted() for _ in listed]
    people: dict[str, int] = {}
    everybody = 0
    if not listed:
        return found, people, everybody
    params = _seen(listed, caller)
    for place, user, sessions, *sums in connection.execute(COUNTED.format(more=SETS[part]), params).fetchall():
        if place is not None and user is not None:
            found[place - 1].people[user] = Person(tuple(sums), sessions)
            found[place - 1].tokens += sum(sums[1:])
        elif place is not None:
            found[place - 1].sessions = sessions
        elif user is not None:
            people[str(user)] = sessions
        else:
            everybody = sessions
    if not all(params["own"]):
        for place, tokens in connection.execute(ALL_TOKENS, params).fetchall():
            found[place - 1].tokens = tokens
    return found, people, everybody


def _latest(
    connection: Connection, listed: Sequence[Listed], people: Sequence[Sequence[str]], caller: UUID, limit: int
) -> dict[tuple[int, str], dict[UUID, Use]]:
    """The latest sessions of the `people` of each of `listed`, at most `limit` of each, by the place in `listed` and
    the person."""
    pairs = [(place, person) for place, shown in enumerate(people, start=1) for person in shown]
    found: dict[tuple[int, str], dict[UUID, Use]] = {}
    if not pairs:
        return found
    params = {
        **_seen(listed, caller),
        "pair_places": [place for place, _ in pairs],
        "pair_people": _uuids(UUID(person) for _, person in pairs),
        "limit": limit,
    }
    for place, user, session, first, last, *sums in connection.execute(LATEST, params).fetchall():
        found.setdefault((place - 1, str(user)), {})[session] = Use(first, last, tuple(sums))
    return found


@dataclass(frozen=True)
class Places:
    """The task, workgroup and organization of sessions and which of the workgroups the caller reads (a pure read, no
    support release is noted)."""

    of: Mapping[UUID, tuple[UUID, UUID, UUID]]
    readable: frozenset[UUID]


def places_of(connection: Connection, sessions: set[UUID], caller: UUID) -> Places:
    if not sessions:
        return Places({}, frozenset())
    rows = connection.execute(PLACES, (_uuids(sessions),)).fetchall()
    readable = connection.execute(READABLE, (caller, _uuids({row[2] for row in rows}))).fetchall()
    return Places({row[0]: (row[1], row[2], row[3]) for row in rows}, frozenset(row[0] for row in readable))


def _by_session(sessions: Mapping[UUID, Use], places: Places) -> list[dict[str, Any]]:
    """The sessions of one person, the latest use first (then the session ID); `readable` tells whether the caller reads
    the session's workgroup."""
    found = []
    for session, use in sorted(sessions.items(), key=lambda item: item[0]):
        task, wg, org = places.of.get(session, (None, None, None))
        read = wg in places.readable
        found.append(
            {
                "session_id": str(session),
                "task_id": None if task is None else str(task),
                "readable": read,
                "wg_id": str(wg) if read else None,
                "org_id": str(org) if read else None,
                "first_at": format_time(use.first),
                "last_at": format_time(use.last + SLOT),
                **figures(use.sums),
            }
        )
    found.sort(key=lambda item: str(item["last_at"]), reverse=True)  # stable: equal times keep the order of the IDs
    return found


def entry_of(item: Listed, uses: Counted, caller: UUID) -> dict[str, Any]:
    """One entry of the answer (module docstring) without the sessions of its people (`_with_sessions`)."""
    own = item.owner == caller
    used = None if item.span.measured is None else float(item.span.measured["used_percent"])
    people: list[dict[str, Any]] = []
    for user, used_by in uses.people.items():
        person: dict[str, Any] = {"user_id": str(user), **_figures(used_by.sums, used_by.sessions)}
        share = person["tokens"] / uses.tokens if uses.tokens > 0 else 0.0
        people.append({**person, "token_share": share, "estimated_percent": None if used is None else share * used})
    people.sort(key=lambda person: (-person["tokens"], person["user_id"]))
    total = None
    if own or item.workspace is not None:
        total = _figures(tuple(sum(person[name] for person in people) for name in COUNTS), uses.sessions)
    return {
        "subscription_id": str(item.record),
        "owner_id": str(item.owner),
        "primary": item.primary,
        "own": own,
        "workspace": not own and item.workspace is not None,
        "since": format_time(item.span.since),
        "until": format_time(item.span.until),
        "measured": item.span.measured,
        "total": total,
        "people": people,
    }


def _with_sessions(person: dict[str, Any], sessions: Mapping[UUID, Use], places: Places) -> dict[str, Any]:
    rows = _by_session(sessions, places)
    cut = {"by_session_truncated": True} if len(rows) > BY_SESSION_MAX else {}
    return {**person, "by_session": rows[:BY_SESSION_MAX], **cut}


def _narrowed(uses: Uses, narrow: Narrow, places: Places) -> dict[str, dict[UUID, Use]]:
    """Per person the sessions the filter keeps (all without one); a person without such a session is missing."""
    found = {}
    for user, sessions in uses.people.items():
        kept = {
            session: use
            for session, use in sessions.items()
            if narrow.session in (None, session)
            and (narrow.task is None or (session in places.of and places.of[session][0] == narrow.task))
        }
        if kept:
            found[str(user)] = kept
    return found


def _listed(
    connection: Connection,
    caller: UUID,
    name: str,
    fixed: Span | None,
    now: datetime,
    platform: PlatformState | None,
) -> list[Listed]:
    """Every subscription the answer may list, in its order: the caller's own, those of the caller's workspace (ADR-896)
    that somebody used, the others the caller used."""
    earliest = fixed.since if fixed is not None else now - WINDOWS[name][1]
    latest = fixed.until if fixed is not None else now
    own = owner_records(connection, caller)
    usable = usable_by(connection, caller, platform)
    used: set[UUID] = set()
    if usable:
        bounds = ([shared.id for shared in usable], slot_of(earliest), latest)
        used = {row[0] for row in connection.execute(USED, bounds).fetchall()}
    workspace = [shared for shared in usable if shared.id in used]
    foreign = [
        (record, owner, primary)
        for record, owner, primary in connection.execute(
            FOREIGN, (caller, caller, slot_of(earliest), latest)
        ).fetchall()
        if record not in used
    ]
    readings: dict[UUID, dict[str, Any]] = {}
    if fixed is None:
        further = [identity.id for identity in own if not identity.primary]
        further += [shared.id for shared in workspace]
        readings = readings_of(connection, [*further, *(record for record, _, primary in foreign if not primary)])

    def span_of(record: UUID, owner: UUID, primary: bool) -> Span:
        if fixed is not None:
            return fixed
        reading = reading_of(connection, record, owner, True) if primary else readings.get(record)
        return window_span(name, reading, now)

    return [
        *(
            Listed(
                (OWN, *ordered.newest(identity.updated_at, identity.id)),
                identity.id,
                caller,
                identity.primary,
                span_of(identity.id, caller, identity.primary),
            )
            for identity in own
        ),
        *(
            Listed(
                (WORKSPACE, 0, shared.id.int),
                shared.id,
                shared.owner,
                False,
                span_of(shared.id, shared.owner, False),
                shared.workspace(),
            )
            for shared in workspace
        ),
        *(
            Listed((OTHER, 0, record.int), record, owner, primary, span_of(record, owner, primary))
            for record, owner, primary in foreign
        ),
    ]


def answer(
    connection: Connection,
    caller: UUID,
    name: str,
    fixed: Span | None,
    now: datetime,
    *,
    narrow: Narrow = Narrow(),
    platform: PlatformState | None = None,
    wanted: ordered.Wanted | None = None,
    about: Asked = ALL_USE,
) -> dict[str, Any]:
    """`GET /v1/me/subscriptions/usage` (module docstring); `platform` the verified platform state (the operator's pool
    counts for the caller's workspace only with it); `wanted` the request of `limit`, `part` and `before`
    (module docstring), `about` what its page is about: a subscription the answer does not list for the caller has no
    use here, as one nobody used."""
    listed = _listed(connection, caller, name, fixed, now, platform)
    if about.subscription is not None:
        listed = [item for item in listed if item.record == about.subscription]
    result: dict[str, Any] = {"period": name}
    if fixed is not None:
        result.update(since=format_time(fixed.since), until=format_time(fixed.until))
    if wanted is not None and wanted.part == "sessions":
        return {**result, "part": wanted.part, **_sessions(connection, caller, listed, about.user, wanted)}
    if wanted is not None and not narrow.on:
        return {**result, **_page(connection, caller, listed, wanted, about)}
    read = uses_of(connection, listed, caller)
    # the sessions of everybody are placed only where the answer holds them all or a task chooses among them
    everybody = {session for uses in read for sessions in uses.people.values() for session in sessions}
    places = places_of(connection, everybody if wanted is None or narrow.task is not None else set(), caller)
    found: list[tuple[Listed, dict[str, Any], dict[str, dict[UUID, Use]]]] = []
    pairs: dict[str, set[UUID]] = {}
    for item, uses in zip(listed, read, strict=True):
        entry, kept = entry_of(item, counted_uses(uses), caller), _narrowed(uses, narrow, places)
        entry["people"] = [person for person in entry["people"] if person["user_id"] in kept]
        if not entry["people"] and (narrow.on or item.owner != caller):
            continue
        for user, sessions in uses.people.items():
            if str(user) in kept:
                pairs.setdefault(str(user), set()).update(sessions)
        found.append((item, entry, kept))
    _warned(caller, len(found))
    counts = {user: len(sessions) for user, sessions in pairs.items()}
    people, people_total = people_of(
        [entry for _, entry, _ in found], counts, len({session for sessions in pairs.values() for session in sessions})
    )
    if wanted is None:
        for _, entry, kept in found:
            entry["people"] = [_with_sessions(row, kept[row["user_id"]], places) for row in entry["people"]]
        entries = [entry for _, entry, _ in found]
        return {**result, "subscriptions": entries, "people": people, "people_total": people_total}
    body: dict[str, Any] = {} if wanted.part is None else {"part": wanted.part}
    if wanted.part in (None, "subscriptions"):
        rows = {item.record: (entry, kept) for item, entry, kept in found}
        items = [item for item, _, _ in found]
        page = ordered.page(items, _place, _PLACE, before=wanted.before, limit=_rows_of(wanted))
        entries = [rows[item.record][0] for item in page.rows]
        latest = {
            (place, person["user_id"]): _newest_of(rows[item.record][1][person["user_id"]], _nested(wanted))
            for place, item in enumerate(page.rows)
            for person in entries[place]["people"][: _nested(wanted)]
        }
        numbers = [{user: len(kept) for user, kept in rows[item.record][1].items()} for item in page.rows]
        body["subscriptions"] = _shown(connection, caller, entries, latest, numbers, _nested(wanted))
        body |= {"subscriptions_total": page.total} if wanted.part is None else page.extra()
    if wanted.part in (None, "people"):
        body |= _people(people, people_total, wanted, about.sort)
    return {**result, **body}


def _warned(caller: UUID, count: int) -> None:
    """Log an answer above its contract's bound (`MAX_ANSWER`)."""
    if count > MAX_ANSWER:
        LOG.warning("subscriptions_usage_over_answer user=%s count=%d bound=%d", caller, count, MAX_ANSWER)


def _page(
    connection: Connection, caller: UUID, listed: list[Listed], wanted: ordered.Wanted, about: Asked
) -> dict[str, Any]:
    """The answer to `limit` or `part` without the filter `session` and `task`: the database counts the sessions
    (`counted_of`), and only those the page shows are read (`_latest`)."""
    # no JIT: compiling costs more than these reads take (as `agent_hub.monitoring.read.overview`)
    connection.execute("SET LOCAL jit = off")
    # the sorts of the distinct sessions fit into it: with the default of 4 MB they spill to disk
    connection.execute("SET LOCAL work_mem = '16MB'")
    unread: list[Listed] = []
    if wanted.part == "subscriptions":
        # an own subscription is listed with and without use: only those of the page are read
        own = [item for item in listed if item.owner == caller]
        front = ordered.page(own, _place, _PLACE, before=wanted.before, limit=_rows_of(wanted))
        shown = {item.record for item in front.rows}
        unread = [item for item in own if item.record not in shown]
        listed = [item for item in listed if item.owner != caller or item.record in shown]
    counted, sessions, everybody = counted_of(connection, listed, caller, wanted.part)
    found = {
        item.record: entry_of(item, uses, caller)
        for item, uses in zip(listed, counted, strict=True)
        if uses.people or item.owner == caller
    }
    _warned(caller, len(found) + len(unread))
    body: dict[str, Any] = {} if wanted.part is None else {"part": wanted.part}
    if wanted.part in (None, "subscriptions"):
        rows = [*(item for item in listed if item.record in found), *unread]
        page = ordered.page(rows, _place, _PLACE, before=wanted.before, limit=_rows_of(wanted))
        entries = [found[item.record] for item in page.rows]
        people = [[person["user_id"] for person in entry["people"][: _nested(wanted)]] for entry in entries]
        latest = _latest(connection, page.rows, people, caller, _nested(wanted))
        numbers = [{person["user_id"]: person["sessions"] for person in entry["people"]} for entry in entries]
        body["subscriptions"] = _shown(connection, caller, entries, latest, numbers, _nested(wanted))
        body |= {"subscriptions_total": page.total} if wanted.part is None else page.extra()
    if wanted.part in (None, "people"):
        body |= _people(*people_of(list(found.values()), sessions, everybody), wanted, about.sort)
    return body


NESTED_MAX = 10
"""The most rows of a list inside a row of a page, whatever its `limit`: every such list has its number beside it and
pages of its own. With `limit=200` a list of its own length in each of three levels would be an answer of 15 MB."""


ROWS_MAX = 20
"""The most rows of `subscriptions` in a page, whatever its `limit`: each holds up to `NESTED_MAX` people with up to
`NESTED_MAX` sessions, and 61 of them took 129 to 163 ms at 60,000 sessions (ADR-1191)."""


def _nested(wanted: ordered.Wanted) -> int:
    return min(wanted.limit, NESTED_MAX)


def _rows_of(wanted: ordered.Wanted) -> int:
    return min(wanted.limit, ROWS_MAX)


def _newest_of(sessions: Mapping[UUID, Use], limit: int) -> dict[UUID, Use]:
    """The latest `limit` of `sessions`."""
    return dict(sorted(sessions.items(), key=lambda item: (-item[1].last.timestamp(), item[0]))[:limit])


PARTS = ("subscriptions", "people", "sessions")
"""The lists of the answer a request with `part` reads page by page."""
OWN, WORKSPACE, OTHER = range(3)
"""The groups of `subscriptions` in the order of a page: the own ones as in the whole list, then the workspace's, then
the others, by ID."""
_PLACE = (int, int, int)


def _place(item: Listed) -> tuple[int, int, int]:
    return item.place


def _shown(
    connection: Connection,
    caller: UUID,
    entries: Sequence[dict[str, Any]],
    latest: Mapping[tuple[int, str], Mapping[UUID, Use]],
    numbers: Sequence[Mapping[str, int]],
    limit: int,
) -> list[dict[str, Any]]:
    """The entries of a page: of each at most `limit` people with their number (`people_count`) and of these their
    `latest` sessions, by the place of the entry and the person, with the number of all (`by_session_count`)."""
    places = places_of(connection, {session for sessions in latest.values() for session in sessions}, caller)
    return [
        {
            **entry,
            "people": [
                {
                    **person,
                    "by_session": _by_session(latest[place, person["user_id"]], places),
                    "by_session_count": numbers[place][person["user_id"]],
                }
                for person in entry["people"][:limit]
            ],
            "people_count": len(entry["people"]),
        }
        for place, entry in enumerate(entries)
    ]


def _sessions(
    connection: Connection, caller: UUID, listed: Sequence[Listed], user: UUID | None, wanted: ordered.Wanted
) -> dict[str, Any]:
    """A page of the sessions of the person `user` on one subscription (`listed`: at most one), the latest use first,
    then the session ID, as `by_session` lists them. The database orders and cuts them (`OF_PERSON`), whatever number of
    sessions a person has; only those of the page are placed."""
    after = None if wanted.before is None else ordered.parsed(wanted.before, (int, str))
    if after is not None:
        try:
            after = (_EPOCH + timedelta(microseconds=-int(after[0])), str(UUID(str(after[1]))))
        except (ValueError, OverflowError):
            raise HubError("request_invalid", detail={"pointers": ["/before"]}) from None
    rows: list[tuple[UUID, Use]] = []
    total = 0
    for item in listed:
        params = {
            "record": item.record,
            "user": user,
            "since": slot_of(item.span.since),
            "until": item.span.until,
            "every": caller in (item.owner, user),
            "orgs": item.workspace or [],
            "last": None if after is None else after[0],
            "session": None if after is None else after[1],
            "limit": wanted.limit + 1,
        }
        for count, session, first, last, *sums in connection.execute(OF_PERSON, params).fetchall():
            total = count
            if session is not None:
                rows.append((session, Use(first, last, tuple(sums))))
    kept, more = ordered.paging.cut(rows, wanted.limit)
    places = places_of(connection, {session for session, _ in kept}, caller)
    cursor = None
    if more:
        session, use = kept[-1]
        cursor = ordered.cursor((-((use.last - _EPOCH) // timedelta(microseconds=1)), str(session)))
    return {"sessions": _by_session(dict(kept), places), "next_before": cursor, "total": total}


_EPOCH = ordered.paging.EPOCH


def _people(
    people: list[dict[str, Any]], people_total: dict[str, Any], wanted: ordered.Wanted, sort: str | None
) -> dict[str, Any]:
    """`people` with `limit`: at most that many people, each with at most `_nested` `subscriptions` and their number
    (`subscriptions_count`); with `part` a page of them in the order `sort`. `people_total` is of all of them."""
    place = _most_tokens if sort == BY_TOKENS else _consumed
    page = ordered.page(people, place, (int, float, int, str), before=wanted.before, limit=wanted.limit)
    rows = [
        {
            **person,
            "subscriptions": person["subscriptions"][: _nested(wanted)],
            "subscriptions_count": len(person["subscriptions"]),
        }
        for person in page.rows
    ]
    return {"people": rows, "people_total": people_total, **({} if wanted.part is None else page.extra())}


def _most_tokens(person: Mapping[str, Any]) -> tuple[int, float, int, str]:
    """The order `tokens` of `people`: the most tokens, the user ID, in the form of `_consumed`."""
    return (0, 0.0, -person["tokens"], person["user_id"])


def _fullest(item: Mapping[str, Any]) -> tuple[bool, float, int, str]:
    """The order of the subscriptions of one person: the largest estimated share first (null last), the most tokens,
    the ID."""
    estimated = item["estimated_percent"]
    return (estimated is None, -(estimated or 0.0), -item["tokens"], item["subscription_id"])


def _consumed(person: Mapping[str, Any]) -> tuple[int, float, int, str]:
    """The order of `people`: the most consumed first (null last), the most tokens, the user ID."""
    quota = person["quota_percent"]
    return (int(quota is None), -float(quota or 0), -person["tokens"], person["user_id"])


def people_of(
    entries: list[dict[str, Any]], sessions: Mapping[str, int], everybody: int
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """`people` and `people_total` of the answer (module docstring) from its entries and the number of the distinct
    sessions per person and of everybody."""
    found: dict[str, dict[str, Any]] = {}
    for entry in entries:
        for person in entry["people"]:
            user = person["user_id"]
            row = found.setdefault(
                user, {"user_id": user, **dict.fromkeys((*COUNTS, "tokens"), 0), "quota_percent": None, "subs": []}
            )
            for name in (*COUNTS, "tokens"):
                row[name] += person[name]
            estimated = person["estimated_percent"]
            if estimated is not None:
                row["quota_percent"] = (row["quota_percent"] or 0.0) + estimated
            row["subs"].append(
                {
                    "subscription_id": entry["subscription_id"],
                    "tokens": person["tokens"],
                    "token_share": person["token_share"],
                    "estimated_percent": estimated,
                }
            )
    all_tokens = sum(row["tokens"] for row in found.values())
    quotas = [row["quota_percent"] for row in found.values() if row["quota_percent"] is not None]
    all_quota = sum(quotas) if quotas else None
    people = []
    for row in found.values():
        quota = row["quota_percent"]
        people.append(
            {
                "user_id": row["user_id"],
                **{name: row[name] for name in (*COUNTS, "tokens")},
                "sessions": sessions.get(row["user_id"], 0),
                "quota_percent": quota,
                "quota_share": None if quota is None else (quota / all_quota if all_quota else 0.0),
                "token_share": row["tokens"] / all_tokens if all_tokens > 0 else 0.0,
                "subscriptions": sorted(row["subs"], key=_fullest),
            }
        )
    people.sort(key=_consumed)
    total = {
        "people": len(people),
        **{name: sum(row[name] for row in people) for name in (*COUNTS, "tokens")},
        "sessions": everybody,
        "quota_percent": all_quota,
    }
    return people, total


def _span_values(ids: list[UUID], spans: list[Span], caller: UUID) -> dict[str, Any]:
    """The parameters of `WINDOW_USES` and `SHARED_TASKS` for the pairs of `ids` and `spans` (at least one; every span
    ends at the same moment)."""
    sinces = [slot_of(span.since) for span in spans]
    until = spans[0].until
    return {
        "ids": _uuids(ids),
        "sinces": _times(sinces),
        "wholes": _times(whole_from(since) for since in sinces),
        "first": hour_of(min(sinces)),
        "last": hour_of(until),
        "until": until,
        "caller": caller,
    }


def _window_uses(connection: Connection, ids: list[UUID], spans: list[Span], caller: UUID) -> list[dict[str, Any]]:
    """The caller's use of other owners' subscriptions, one entry per pair of `ids` and `spans` (`shared_rows`): the
    figures `entry_of` gives the caller's own row in that span (another owner's subscription outside the
    workspace, section 3 of ADR-103: `uses_of`), zero without use - every pair in one read
    (`WINDOW_USES`), so the list of many subscriptions does not read each of them twice per window."""
    rows = connection.execute(WINDOW_USES, _span_values(ids, spans, caller))
    found = {int(row[0]): row[1:] for row in rows.fetchall()}
    # the spans of many subscriptions share their times (every span ends now, one without a reading starts a window
    # before it): each written once
    written: dict[datetime, str] = {}

    def text(moment: datetime) -> str:
        if moment not in written:
            written[moment] = format_time(moment)
        return written[moment]

    uses = []
    for index, span in enumerate(spans, start=1):
        values = found.get(index)
        use: dict[str, Any] = {
            "requests": 0,
            "tokens": 0,
            "sessions": 0,
            "token_share": 0.0,
            "estimated_percent": None if span.measured is None else 0.0,
        }
        # the caller's own row (`entry_of` without the workspace's people): a subscription without it is not read
        if values is not None and int(values[5]) > 0:
            figures_of = _figures(tuple(values[0:5]), int(values[5]))
            total_tokens = int(values[6])
            share = figures_of["tokens"] / total_tokens if total_tokens > 0 else 0.0
            used = None if span.measured is None else float(span.measured["used_percent"])
            person = {**figures_of, "token_share": share, "estimated_percent": None if used is None else share * used}
            use = {name: person[name] for name in SHARED_FIGURES}
        uses.append({"since": text(span.since), "until": text(span.until), "measured": span.measured, **use})
    return uses


def _uuids(values: Iterable[UUID]) -> str:
    """`values` as one array literal for a `::uuid[]` parameter: a list of hundreds of IDs is sent as one text, not
    dumped item by item (`_window_uses`, `_shared_tasks`)."""
    return "{" + ",".join(str(value) for value in values) + "}"


def _times(values: Iterable[datetime]) -> str:
    """`values` (aware times) as one array literal for a `::timestamptz[]` parameter (`_uuids`)."""
    return "{" + ",".join(f'"{value.isoformat()}"' for value in values) + "}"


SPAN_PARTS = (
    ("subscription_usage_hour", "r.hour >= s.lo AND r.hour < %(last)s"),
    ("subscription_usage", "r.slot >= s.since AND r.slot < least(s.lo, %(until)s)"),
    ("subscription_usage", "r.slot >= greatest(s.lo, %(last)s) AND r.slot < %(until)s"),
)
"""The three parts of a span of `USED_SPANS`: its whole hours up to the hour of now from the sums, the five-minute rows
before and after them (`agent_hub.subscriptions.usagehours`)."""
WINDOW_USES = (
    USED_SPANS
    + " SELECT g.k, "
    + ", ".join(f"coalesce(sum(g.{name}) FILTER (WHERE g.session_id IS NOT NULL), 0)" for name in COUNTS)
    + ", count(g.session_id), coalesce(sum("
    + " + ".join(f"g.{name}" for name in TOKENS)
    + "), 0) FROM (SELECT s.k, u.session_id, "
    + ", ".join(f"sum(u.{name}) AS {name}" for name in COUNTS)
    + " FROM s CROSS JOIN LATERAL ("
    + " UNION ALL ".join(
        f"SELECT CASE WHEN r.user_id = %(caller)s THEN r.session_id END AS session_id,"
        f" {', '.join(f'r.{name}' for name in COUNTS)} FROM hub.{table} r WHERE r.credential_id = s.id AND {span}"
        for table, span in SPAN_PARTS
    )
    + ") u GROUP BY s.k, u.session_id) g GROUP BY g.k"
)
"""Per pair `k` (from 1) of a subscription the caller used and the start slot of a span: the caller's counts and
sessions and the tokens of everybody on the subscription in the span (`_window_uses`; the hours of
`agent_hub.subscriptions.usagehours`, the five-minute rows only at the edges). Everybody else's rows share the group
without a session, so no row is sorted to count the caller's sessions."""
SHARED_TASKS = (
    USED_SPANS + " SELECT s.k, t.task_id, t.wg_id, t.org_id, t.session_id, t.last FROM s"
    " CROSS JOIN LATERAL (SELECT ss.task_id, ss.wg_id, ss.org_id, u.session_id, u.last"
    " FROM (SELECT x.session_id, max(x.last) AS last FROM ("
    + " UNION ALL ".join(
        f"SELECT r.session_id, r.{'last_slot' if table.endswith('hour') else 'slot'} AS last FROM hub.{table} r"
        f" WHERE r.credential_id = s.id AND r.user_id = %(caller)s AND {span}"
        for table, span in SPAN_PARTS
    )
    + ") x GROUP BY x.session_id) u JOIN hub.session ss ON ss.id = u.session_id"
    " ORDER BY u.last DESC, u.session_id DESC LIMIT %(limit)s) t ORDER BY s.k, t.last DESC, t.session_id DESC"
)
"""Per pair `k` (from 1) of a subscription the caller used and the start slot of its week: the caller's sessions on it
with their task, workgroup and organization and their newest slot, the newest use first (then the session ID
descending), at most `limit` of them - every subscription of the list in one read."""


def _shared_tasks(
    connection: Connection, ids: list[UUID], spans: list[Span], caller: UUID
) -> list[tuple[list[dict[str, Any]], bool]]:
    """The caller's tasks with their sessions on each subscription of `ids` in its span of `spans`, the newest use
    first, and whether the bound `MAX_SESSIONS` left sessions out (`shared_rows`; `SHARED_TASKS`, one read). Only
    tasks whose workgroup the caller reads (`wg_access`, as `readable` of `by_session`, asked once per workgroup): a
    task of a workgroup the caller left or does not read is not named; its use still counts in `mine`."""
    params = {**_span_values(ids, spans, caller), "limit": MAX_SESSIONS + 1}
    rows: dict[int, list[tuple[Any, ...]]] = {}
    for row in connection.execute(SHARED_TASKS, params).fetchall():
        rows.setdefault(int(row[0]), []).append(tuple(row[1:]))
    readable: dict[UUID, bool] = {}
    found = []
    for index in range(1, len(ids) + 1):
        listed = rows.get(index, [])
        tasks: dict[str, dict[str, Any]] = {}
        for task, wg, org, session, last in listed[:MAX_SESSIONS]:
            if wg not in readable:
                readable[wg] = wg is not None and rights.wg_access(connection, wg, caller) is not None
            if not readable[wg]:
                continue
            # the rows come newest use first: the first row of a task is its newest use
            # the end of the newest slot, as `last_at` of `by_session` (ADR-103 section 5)
            first = {"task_id": str(task), "org_id": str(org), "sessions": [], "last_used_at": format_time(last + SLOT)}
            tasks.setdefault(str(task), first)["sessions"].append(str(session))
        found.append((list(tasks.values()), len(listed) > MAX_SESSIONS))
    return found


def shared_rows(
    connection: Connection, caller: UUID, now: datetime, platform: PlatformState | None, *, brief: bool = False
) -> dict[str, Any]:
    """`shared` of `GET /v1/me/subscriptions` (ADR-703; module docstring). The readings, the caller's use per window
    and the caller's tasks of every subscription are read once for all of them (owner rule 2026-12-12: the page loads
    within 100 ms, also with hundreds of shared subscriptions); `brief` (`?shared=brief`, SUB-SHARED-BRIEF): the rows
    without `mine`, `tasks` and `tasks_truncated`, which are then not read."""
    return {"shared": _shared_rows(connection, caller, now, usable_by(connection, caller, platform), brief=brief)}


POOL = "pool"
"""The value of `via` for the operator's pool."""


@dataclass(frozen=True)
class Usable:
    """What `shared` names: the subscriptions of one provider family, and those usable through one organization (its ID)
    or through the operator's pool (`POOL`)."""

    provider: str | None = None
    via: str | None = None


ANY_USABLE = Usable()


def _through(shared: Shared) -> list[str]:
    """The groups a subscription is in: every organization that names it, and the pool."""
    return [*shared.orgs, *([POOL] if shared.pool else [])]


def shared_page(
    connection: Connection,
    caller: UUID,
    now: datetime,
    platform: PlatformState | None,
    wanted: ordered.Wanted,
    *,
    brief: bool = False,
    which: Usable = ANY_USABLE,
) -> tuple[ordered.Page[dict[str, Any]], list[dict[str, Any]]]:
    """One page of `shared` by ID (`limit`, or `part=shared`) and `groups`: only the page's rows are read, whatever the
    number of the subscriptions the caller's sessions may use. `groups` counts the subscriptions of the asked provider
    per organization and for the pool, by the ID and the pool last, whatever `via` says; one usable through several
    counts in each."""
    usable = [
        shared
        for shared in usable_by(connection, caller, platform)
        if which.provider in (None, shared.family or PROVIDER)
    ]
    counted = Counter(group for shared in usable for group in _through(shared))
    groups = [{"via": via, "total": counted[via]} for via in sorted(counted, key=lambda via: (via == POOL, via))]
    listed = usable if which.via is None else [shared for shared in usable if which.via in _through(shared)]
    page = ordered.page(listed, lambda shared: (str(shared.id),), (str,), before=wanted.before, limit=wanted.limit)
    rows = _shared_rows(connection, caller, now, page.rows, brief=brief)
    return ordered.Page(rows, page.next_before, page.total), groups


def _shared_rows(
    connection: Connection, caller: UUID, now: datetime, usable: list[Shared], *, brief: bool
) -> list[dict[str, Any]]:
    """The rows of the subscriptions `usable` in their order."""
    if not usable:
        return []
    # the limits the hub keeps centrally (ADR-818 section 6) are part of the state every reader sees
    held = limits.states(connection, [str(shared.id) for shared in usable], now)
    readings = readings_of(connection, [shared.id for shared in usable])
    # the address sealed for one of the caller's organizations through which the caller sees the row, or why there is
    # none (ADR-1892 section 6c): three statements for every row
    sealed = addresses.annotate(
        connection, [addresses.Wanted(shared.id, shared.owner, shared.workspace()) for shared in usable]
    )
    found: list[dict[str, Any]] = []
    for shared, address in zip(usable, sealed, strict=True):
        reading = readings.get(shared.id)
        limit = held.get(str(shared.id))
        windows = None if reading is None else reading["windows"]
        state, fable_state = (state_of(windows, now, limit, fable=fable) for fable in (False, True))
        if not shared.opened:  # a further login no device of the organization runs sessions on (ADR-1882)
            state, fable_state = unopened(state), unopened(fable_state)
        found.append(
            {
                "id": str(shared.id),
                "provider": shared.family or PROVIDER,
                "via": shared.via(),
                "owner_id": shared.owner_shown(),
                "reading": without_device(reading),
                "state": state,
                "fable_state": fable_state,
                "address": address,
            }
        )
    if brief:
        return found
    spans = [{name: window_span(name, readings.get(shared.id), now) for name in WINDOWS} for shared in usable]
    pairs = [(shared.id, span) for shared, each in zip(usable, spans, strict=True) for span in each.values()]
    uses = iter(_window_uses(connection, [pair[0] for pair in pairs], [pair[1] for pair in pairs], caller))
    tasks = _shared_tasks(connection, [shared.id for shared in usable], [each["week"] for each in spans], caller)
    for row, each, (listed, cut) in zip(found, spans, tasks, strict=True):
        row.update({"mine": {name: next(uses) for name in each}, "tasks": listed, "tasks_truncated": cut})
    return found
