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

With `limit` (1 to 200) at most that many rows of each list, with `part` (`subscriptions`, `people`) one page of that
list (`_limited`); every figure stays the one of the whole answer.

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

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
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
SEEN = "(%(all)s OR u.user_id = %(caller)s OR u.org_id = ANY(%(orgs)s::uuid[]))"
"""The rows of a record the caller sees (module docstring): every row of an own record (`all`), else the caller's own
rows and, of a subscription of the caller's workspace, the rows of the sessions of its workspace organizations
(`orgs`, ADR-896; empty for another owner's subscription outside the workspace)."""
PEOPLE = (
    "SELECT u.user_id, " + ", ".join(f"sum(u.{name})" for name in COUNTS) + ", count(DISTINCT u.session_id)"
    " FROM hub.subscription_usage u WHERE u.credential_id = %(record)s AND u.slot >= %(since)s"
    " AND u.slot < %(until)s AND " + SEEN + " GROUP BY u.user_id"
)
"""Per person the figures of the rows the caller sees."""
ALL_TOKENS = (
    "SELECT coalesce(sum(" + " + ".join(f"u.{name}" for name in COUNTS[1:]) + "), 0)"
    " FROM hub.subscription_usage u WHERE u.credential_id = %(record)s AND u.slot >= %(since)s AND u.slot < %(until)s"
)
"""The tokens of everybody on the record in the span: the base of every `token_share` (ADR-103 section 2)."""
SESSIONS = (
    "SELECT count(DISTINCT u.session_id) FROM hub.subscription_usage u"
    " WHERE u.credential_id = %(record)s AND u.slot >= %(since)s AND u.slot < %(until)s AND " + SEEN
)
PAIRS = (
    "SELECT DISTINCT u.user_id, u.session_id FROM hub.subscription_usage u"
    " WHERE u.credential_id = %(record)s AND u.slot >= %(since)s AND u.slot < %(until)s AND " + SEEN
)
"""The sessions of every person on the rows the caller sees: the distinct sessions of a person across subscriptions."""
BY_SESSION = (
    "SELECT u.user_id, u.session_id, s.task_id, s.wg_id, s.org_id, min(u.slot), max(u.slot), "
    + ", ".join(f"sum(u.{name})" for name in COUNTS)
    + " FROM hub.subscription_usage u LEFT JOIN hub.session s ON s.id = u.session_id"
    " WHERE u.credential_id = %(record)s AND u.slot >= %(since)s AND u.slot < %(until)s"
    " AND (%(session)s::uuid IS NULL OR u.session_id = %(session)s::uuid)"
    " AND (%(task)s::uuid IS NULL OR s.task_id = %(task)s::uuid)"
    " AND " + SEEN + " GROUP BY u.user_id, u.session_id, s.task_id, s.wg_id, s.org_id"
)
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


def _by_session(
    connection: Connection, seen: dict[str, Any], narrow: Narrow, *, caller: UUID
) -> dict[str, list[dict[str, Any]]]:
    """Per person the sessions of the rows the caller sees (`seen`: the parameters of `SEEN` with the record and the
    span) in the span, the latest use first (then the session ID); `readable` tells whether the caller reads the
    session's workgroup (`wg_access`: a pure read, no support release is noted)."""
    params = {**seen, "session": narrow.session, "task": narrow.task}
    readable: dict[UUID, bool] = {}
    found: dict[str, list[dict[str, Any]]] = {}
    for row in connection.execute(BY_SESSION, params).fetchall():
        user, session, task, wg, org, first, last = row[:7]
        if wg is not None and wg not in readable:
            readable[wg] = rights.wg_access(connection, wg, caller) is not None
        read = wg is not None and readable[wg]
        found.setdefault(str(user), []).append(
            {
                "session_id": str(session),
                "task_id": None if task is None else str(task),
                "readable": read,
                "wg_id": str(wg) if read else None,
                "org_id": str(org) if read else None,
                "first_at": format_time(first),
                "last_at": format_time(last + SLOT),
                **figures(tuple(row[7:])),
            }
        )
    for rows in found.values():
        rows.sort(key=lambda item: item["session_id"])
        rows.sort(key=lambda item: item["last_at"], reverse=True)  # stable: equal times keep the order of the IDs
    return found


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


def subscription_usage(
    connection: Connection,
    *,
    record: UUID,
    owner: UUID,
    primary: bool,
    span: Span,
    caller: UUID,
    narrow: Narrow = Narrow(),
    workspace: list[str] | None = None,
    pairs: dict[str, set[str]] | None = None,
) -> dict[str, Any]:
    """One entry of the answer (module docstring): `workspace` the caller's workspace organizations of a subscription of
    another owner in the caller's workspace (ADR-896), None for one outside it. `pairs` collects per person the
    sessions of the rows the caller sees, for `people_of`."""
    own = owner == caller
    seen = {
        "record": record,
        "since": slot_of(span.since),
        "until": span.until,
        "all": own,
        "caller": caller,
        "orgs": [] if own or workspace is None else workspace,
    }
    rows = connection.execute(PEOPLE, seen).fetchall()
    people: list[dict[str, Any]] = [{"user_id": str(row[0]), **_figures(tuple(row[1:6]), int(row[6]))} for row in rows]
    everybody = connection.execute(ALL_TOKENS, seen).fetchone()
    assert everybody is not None
    total_tokens = int(everybody[0])
    used = None if span.measured is None else float(span.measured["used_percent"])
    for person in people:
        share = person["tokens"] / total_tokens if total_tokens > 0 else 0.0
        person["token_share"] = share
        person["estimated_percent"] = None if used is None else share * used
    people.sort(key=lambda person: (-person["tokens"], person["user_id"]))
    total = None
    if own or workspace is not None:
        sums = {name: sum(person[name] for person in people) for name in COUNTS}
        sessions = connection.execute(SESSIONS, seen).fetchone()
        assert sessions is not None
        total = _figures(tuple(sums[name] for name in COUNTS), int(sessions[0]))
    detail = _by_session(connection, seen, narrow, caller=caller) if people else {}
    for person in people:
        rows = detail.get(person["user_id"], [])
        person["by_session"] = rows[:BY_SESSION_MAX]
        if len(rows) > BY_SESSION_MAX:
            person["by_session_truncated"] = True
    if narrow.on:
        people = [person for person in people if person["by_session"]]
    if pairs is not None and people:
        # only the people this entry keeps: their sessions go with the figures of the same rows
        kept = {person["user_id"] for person in people}
        for user, session in connection.execute(PAIRS, seen).fetchall():
            if str(user) in kept:
                pairs.setdefault(str(user), set()).add(str(session))
    return {
        "subscription_id": str(record),
        "owner_id": str(owner),
        "primary": primary,
        "own": own,
        "workspace": not own and workspace is not None,
        "since": format_time(span.since),
        "until": format_time(span.until),
        "measured": span.measured,
        "total": total,
        "people": people,
    }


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
) -> dict[str, Any]:
    """`GET /v1/me/subscriptions/usage` (module docstring); `platform` the verified platform state (the operator's pool
    counts for the caller's workspace only with it); `wanted` the request of `limit`, `part` and `before`
    (`_limited`)."""

    def span_of(record: UUID, owner: UUID, primary: bool) -> Span:
        return fixed if fixed is not None else window_span(name, reading_of(connection, record, owner, primary), now)

    found = []
    places: dict[str, tuple[int, int, int]] = {}
    pairs: dict[str, set[str]] = {}
    for identity in owner_records(connection, caller):
        places[str(identity.id)] = (OWN, *ordered.newest(identity.updated_at, identity.id))
        span = span_of(identity.id, caller, identity.primary)
        entry = subscription_usage(
            connection,
            record=identity.id,
            owner=caller,
            primary=identity.primary,
            span=span,
            caller=caller,
            narrow=narrow,
            pairs=pairs,
        )
        if entry["people"] or not narrow.on:
            found.append(entry)
    earliest = fixed.since if fixed is not None else now - WINDOWS[name][1]
    latest = fixed.until if fixed is not None else now
    # the subscriptions of the caller's workspace (ADR-896) that somebody used: everybody of its workspace organizations
    usable = usable_by(connection, caller, platform)
    listed: set[UUID] = set()
    if usable:
        bounds = ([shared.id for shared in usable], slot_of(earliest), latest)
        used = {row[0] for row in connection.execute(USED, bounds).fetchall()}
        for shared in usable:
            if shared.id not in used:
                continue
            listed.add(shared.id)
            places[str(shared.id)] = (WORKSPACE, 0, shared.id.int)
            entry = subscription_usage(
                connection,
                record=shared.id,
                owner=shared.owner,
                primary=False,
                span=span_of(shared.id, shared.owner, False),
                caller=caller,
                narrow=narrow,
                workspace=shared.workspace(),
                pairs=pairs,
            )
            if entry["people"]:
                found.append(entry)
    for record, owner, primary in connection.execute(FOREIGN, (caller, caller, slot_of(earliest), latest)).fetchall():
        if record in listed:
            continue
        span = span_of(record, owner, primary)
        entry = subscription_usage(
            connection,
            record=record,
            owner=owner,
            primary=primary,
            span=span,
            caller=caller,
            narrow=narrow,
            pairs=pairs,
        )
        if entry["people"]:
            found.append(entry)
    if len(found) > MAX_ANSWER:
        LOG.warning("subscriptions_usage_over_answer user=%s count=%d bound=%d", caller, len(found), MAX_ANSWER)
    people, people_total = people_of(found, pairs)
    result: dict[str, Any] = {"period": name}
    if fixed is not None:
        result.update(since=format_time(fixed.since), until=format_time(fixed.until))
    if wanted is not None:
        return {**result, **_limited(found, people, people_total, places, wanted)}
    return {**result, "subscriptions": found, "people": people, "people_total": people_total}


PARTS = ("subscriptions", "people")
"""The lists of the answer a request with `part` reads page by page."""
OWN, WORKSPACE, OTHER = range(3)
"""The groups of `subscriptions` in the order of a page."""


def _limited(
    found: list[dict[str, Any]],
    people: list[dict[str, Any]],
    people_total: dict[str, Any],
    places: Mapping[str, tuple[int, int, int]],
    wanted: ordered.Wanted,
) -> dict[str, Any]:
    """The lists of an answer with `limit`: at most `limit` rows of each, `subscriptions_total` beside
    `people_total.people`, and of the lists inside a row at most as many with their number (`people_count`,
    `subscriptions_count`); with `part` one page of that list. Every figure is the one of the whole answer. `places`:
    the order of the pages, the own subscriptions as in the whole list, then the workspace's, then the others, by ID."""

    def place(entry: dict[str, Any]) -> tuple[int, int, int]:
        name = entry["subscription_id"]
        return places.get(name) or (OTHER, 0, UUID(name).int)

    def entry_of(entry: dict[str, Any]) -> dict[str, Any]:
        rows = entry["people"]
        return {**entry, "people": rows[: wanted.limit], "people_count": len(rows)}

    def person_of(person: dict[str, Any]) -> dict[str, Any]:
        rows = person["subscriptions"]
        return {**person, "subscriptions": rows[: wanted.limit], "subscriptions_count": len(rows)}

    answer: dict[str, Any] = {} if wanted.part is None else {"part": wanted.part}
    if wanted.part in (None, "subscriptions"):
        entries = ordered.page(found, place, (int, int, int), before=wanted.before, limit=wanted.limit)
        answer["subscriptions"] = [entry_of(entry) for entry in entries.rows]
        answer |= {"subscriptions_total": entries.total} if wanted.part is None else entries.extra()
    if wanted.part in (None, "people"):
        page = ordered.page(people, _consumed, (int, float, int, str), before=wanted.before, limit=wanted.limit)
        answer["people"] = [person_of(person) for person in page.rows]
        answer |= {"people_total": people_total} if wanted.part is None else page.extra()
    return answer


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
    entries: list[dict[str, Any]], pairs: Mapping[str, set[str]]
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """`people` and `people_total` of the answer (module docstring) from its entries and the sessions per person
    (`pairs`, collected by `subscription_usage`)."""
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
                "sessions": len(pairs.get(row["user_id"], ())),
                "quota_percent": quota,
                "quota_share": None if quota is None else (quota / all_quota if all_quota else 0.0),
                "token_share": row["tokens"] / all_tokens if all_tokens > 0 else 0.0,
                "subscriptions": sorted(row["subs"], key=_fullest),
            }
        )
    people.sort(key=_consumed)
    sessions: set[str] = set()
    for row in people:
        sessions |= pairs.get(row["user_id"], set())
    total = {
        "people": len(people),
        **{name: sum(row[name] for row in people) for name in (*COUNTS, "tokens")},
        "sessions": len(sessions),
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
    figures `subscription_usage` gives the caller's own row in that span (another owner's subscription outside the
    workspace, section 3 of ADR-103: `PEOPLE` and `ALL_TOKENS`), zero without use - every pair in one read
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
        # the caller's own row (`PEOPLE` without the workspace's people): a subscription without it is not read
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


def shared_page(
    connection: Connection,
    caller: UUID,
    now: datetime,
    platform: PlatformState | None,
    wanted: ordered.Wanted,
    *,
    brief: bool = False,
) -> ordered.Page[dict[str, Any]]:
    """One page of `shared` by ID (`limit`, or `part=shared`): only its rows are read, whatever the number of the
    subscriptions the caller's sessions may use."""
    usable = usable_by(connection, caller, platform)
    page = ordered.page(usable, lambda shared: (str(shared.id),), (str,), before=wanted.before, limit=wanted.limit)
    rows = _shared_rows(connection, caller, now, page.rows, brief=brief)
    return ordered.Page(rows, page.next_before, page.total)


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
