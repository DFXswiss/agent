"""Who used how much of which subscription (ADR-103 section 2; 03-api.md section 4.8): the answer of `GET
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

Per person also `by_session` (ADR-103 section 5), only when the request asks for one subscription (`subscription`, the
answer then holds that entry alone, with `people` over it) or with the filter `session` or `task`: the sessions of every
person on every subscription together do not fit into 100 ms (ADR-1191), and no client shows them at once. They are the
sessions that used the subscription in the span, the latest use
first (then the session ID), at most `BY_SESSION_MAX`, or fewer with the parameter `by_session` (LISTS-SUBSCRIPTIONS;
`by_session_truncated: true` when more were cut): the session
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
used it in the span, also one the caller held at the use and gave away since, with the caller's own row only and
`total` null. An entry of another owner's subscription names the owner of the use the caller sees in its span
(`HOLDERS`). `token_share` is always over the tokens of
everybody on the subscription. Numbers only: no content, no name, no address (the clients name the people by the
organization's member list and title every subscription by its e-mail address, never by
its owner, ADR-1892 section 6c; its `primary` flag alone tells them a further one of another owner, also one that
`shared` of `GET /v1/me/subscriptions` does not hold, ADR-703 section 6; the flag means the same for both programs,
`FOREIGN`). All of it is read in one snapshot (`answer`).

Order: the caller's own subscriptions in the order of `GET /v1/me/subscriptions` (newest change first, those of the
further agent programs after the first program's), then the
workspace's in the order of `shared` (newest change first), then the others by owner and ID; people by tokens
(descending), then user ID.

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

With the parameter `people` (1 to `PEOPLE_MAX`, never with `subscription`, `session` or `task`; LISTS-ADMIN) the answer
is what a page of the first people shows: `people` only that many, each with at most `PERSON_SUBSCRIPTIONS` of its
`subscriptions` and `subscriptions_total`, the number of all; `subscriptions` empty, with `subscriptions_total`, the
entries the whole answer has, and `subscriptions_unused`, those nobody used. Every figure stays the one of the whole.
As no entry is there, a person's subscription of another owner carries the sealed `address` of its entry itself, so
the page titles it by its address and never by its ID (ADR-1892 section 6e).

`shared_rows(connection, caller, now, platform)` (ADR-703): `shared` of `GET /v1/me/subscriptions` - per subscription
of another owner the caller's sessions may use (`agent_hub.subscriptions.shared.usable_by`) its ID, `provider` (the
provider family of its agent program, as in the summary; ADR-1882 amendment of 2026-12-25), `via`, `owner_id`
(ADR-754: when `via` names an organization a person's user ID - the caller and the owner are both active members of
it -, or for one an organization owns that organization's ID, ADR-1892; null when only the operator's pool makes it
usable; `Shared.owner_shown`), its newest
reading without the measuring device, the hub's `state` and `fable_state` by the rule of a further subscription
(`agent_hub.models.quotas.further_usage`; not usable while no device runs sessions on it, `unopened`), `mine`: per
running window (`five_hour`, `week`, as above) the caller's requests, tokens, sessions, `token_share` and
`estimated_percent` (the caller's row; zero without use, `estimated_percent` null without a measured window),
and `tasks`: the caller's tasks with their sessions on it in the running week, the newest use first
(at most `MAX_SESSIONS` sessions, `tasks_truncated` when that bound left some out;
only tasks whose workgroup the caller reads, as `readable` of `by_session`; `last_used_at` the end of the newest slot,
as `last_at` of `by_session`), and `address`: the subscription's address sealed for the members of one of the caller's
organizations through which the caller sees it (`agent_hub.subscriptions.addresses`, ADR-1892 section 6e). Nothing else
about the owner (no name - a client titles the row by the opened address, or by the record's ID when it does not open -,
no plain address, no device, no owner ID of a pool-only one) and nothing of other people but the measured
percentage of the whole subscription. Every such subscription is listed, with no bound: what a session
may be placed on is shown (ADR-788 section 2 l; the page windows the list).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence, Set
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.analysis.reads import MAX_DAYS, period
from agent_hub.credentials.records import MAX_SUBSCRIPTIONS
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.errors import HubError
from agent_hub.events import ordered
from agent_hub.events.routes import parse_uuid
from agent_hub.log.platform import PlatformState
from agent_hub.models import limits
from agent_hub.models.quotas import further_state as state_of
from agent_hub.models.quotas import unopened, unread
from agent_hub.orgs import rights
from agent_hub.subscriptions import addresses, need, outcomes
from agent_hub.subscriptions.outbox import SLOT, slot_of
from agent_hub.subscriptions.shared import KINDS, LOG, SHARED_ANSWER, Shared, usable_by, without_device
from agent_hub.subscriptions.store import (
    blocked_since,
    family_records,
    need_of,
    owner_records,
    provider_of,
    readings_for,
    readings_of,
)
from agent_hub.subscriptions.usagehours import LISTED_SPANS, SPAN_PARTS, USED_SPANS, hour_of, whole_from

Connection = psycopg.Connection[Any]
PERIODS = ("five_hour", "week", "range")
WINDOWS: Mapping[str, tuple[str, timedelta]] = {
    "five_hour": ("five_hour", timedelta(hours=5)),
    "week": ("seven_day", timedelta(days=7)),
}
COUNTS = ("requests", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
TOKENS = COUNTS[1:]
USES = (
    LISTED_SPANS
    + " SELECT g.k, g.user_id::text, string_agg(g.session_id::text, ',') FILTER (WHERE g.user_id IS NOT NULL), "
    + ", ".join(f"sum(g.{name})::bigint" for name in COUNTS)
    + " FROM (SELECT x.k, x.session_id, "
    + ", ".join(f"x.{name}" for name in COUNTS)
    + ", CASE WHEN x.own OR x.user_id = %(caller)s OR (cardinality(x.orgs) > 0 AND"
    " coalesce((SELECT ss.org_id FROM hub.session ss WHERE ss.id = x.session_id),"
    " (SELECT o.org_id FROM hub.subscription_usage o WHERE o.session_id = x.session_id LIMIT 1)) = ANY(x.orgs))"
    " THEN x.user_id END AS user_id"
    " FROM (SELECT s.k, s.own, s.orgs, u.* FROM s CROSS JOIN LATERAL (SELECT t.user_id, t.session_id, "
    + ", ".join(f"sum(t.{name}) AS {name}" for name in COUNTS)
    + " FROM ("
    + " UNION ALL ".join(
        f"SELECT r.user_id, r.session_id, {', '.join(f'r.{name}' for name in COUNTS)} FROM hub.{table} r"
        f" WHERE r.credential_id = s.id AND {span}"
        for table, span in SPAN_PARTS
    )
    + ") t GROUP BY t.user_id, t.session_id) u) x) g GROUP BY g.k, g.user_id"
)
"""Per subscription `k` (from 1) of a list and per person the sessions and the sums of its span, up to `USES_AT_ONCE`
subscriptions in one read, from the sums per hour with the five-minute rows only at the edges
(`agent_hub.subscriptions.usagehours`). The caller sees (module docstring) every row of an own record (`own`), else the
caller's own rows and, of a subscription of the caller's workspace, the rows of the sessions of its workspace
organizations (`orgs`, ADR-896; empty for another owner's subscription outside the workspace). The organization of a
row is its session's (`agent_hub.subscriptions.outbox` writes it from there); a session the hub does not have is asked
for in the five-minute rows. Everybody else's rows share the one group without a person: only their tokens are read,
for the base of every `token_share` (ADR-103 section 2)."""
USES_AT_ONCE = 20
"""The subscriptions one statement of `USES` reads for a span of up to `USES_SPAN`: a few statements for all of them,
none of which grows with the use of the whole workspace (one for 82 subscriptions with a week's 75,078 rows took up to
118.8 ms, ADR-1191)."""
USES_SPAN = timedelta(days=8)
"""A longer span has more rows per subscription: its statements read as many fewer subscriptions (`at_once`)."""
SESSIONS = (
    "WITH p AS MATERIALIZED (SELECT w.k, w.id, w.since, w.own, w.orgs::uuid[] AS orgs"
    " FROM unnest(%(ids)s::uuid[], %(sinces)s::timestamptz[], %(own)s::boolean[], %(orgs)s::text[])"
    " WITH ORDINALITY AS w(id, since, own, orgs, k))"
    " SELECT g.k, g.user_id::text, g.session_id::text, ss.task_id::text, ss.wg_id, ss.org_id::text, g.first, g.last, "
    + ", ".join(f"g.{name}::bigint" for name in COUNTS)
    + " FROM (SELECT p.k, u.user_id, u.session_id, min(u.slot) AS first, max(u.slot) AS last, "
    + ", ".join(f"sum(u.{name}) AS {name}" for name in COUNTS)
    + " FROM p JOIN {rows} u ON u.credential_id = p.id AND u.slot >= p.since AND u.slot < %(until)s"
    " WHERE p.own OR u.user_id = %(caller)s OR u.org_id = ANY(p.orgs) GROUP BY 1, 2, 3) g"
    " LEFT JOIN hub.session ss ON ss.id = g.session_id ORDER BY g.last DESC, g.session_id"
)
SESSIONS_OF_ONE = SESSIONS.format(rows="hub.subscription_usage")
SESSIONS_ASKED = SESSIONS.format(
    rows="(SELECT * FROM hub.subscription_usage WHERE session_id = ANY(%(sessions)s::uuid[]) OFFSET 0)"
)
"""The sessions of `by_session` with their first and last slot, the latest use first (then the session ID), as far as
the caller sees them (`USES`): those of the one subscription asked for, or the sessions asked for on every subscription
of the list, found by the index of the session. The five-minute rows of so few sessions are read alone: only they hold
the first slot."""
OF_TASK = "SELECT id FROM hub.session WHERE task_id = %s"
OPENED = (
    "SELECT a.wg_id FROM hub.wg_access a JOIN hub.wg w ON w.id = a.wg_id"
    " JOIN hub.org_member m ON m.org_id = w.org_id AND m.principal_id = a.user_id AND m.removed_seq IS NULL"
    " WHERE a.user_id = %s AND a.wg_id = ANY(%s::uuid[]) AND a.revoked_seq IS NULL"
)
"""`rights.wg_access` for a list of workgroups."""
USED = (
    "SELECT w.id FROM unnest(%s::uuid[]) AS w(id) CROSS JOIN LATERAL (SELECT 1 FROM hub.subscription_usage u"
    " WHERE u.credential_id = w.id AND u.slot >= %s AND u.slot < %s LIMIT 1) found"
)
"""The subscriptions of the caller's workspace with any use in the widest span of the answer: one row of each is
looked up, not all of them."""
BY_SESSION_MAX = 500
"""The sessions of one person in one entry, the latest use first (`by_session_truncated` when more were cut)."""
PEOPLE_MAX = 100
PERSON_SUBSCRIPTIONS = 10
"""The most people an answer to `people` lists, and the most subscriptions of each (`first_people`)."""
FOREIGN = (
    "SELECT u.credential_id, c.owner_id, c.is_primary AND c.owner_kind = 'user', c.kind,"
    " array_agg(DISTINCT u.org_id::text)"
    " FROM hub.subscription_usage u"
    " JOIN hub.credential c ON c.id = u.credential_id"
    " WHERE u.user_id = %s AND NOT u.credential_id = ANY(%s::uuid[]) AND u.slot >= %s AND u.slot < %s"
    " GROUP BY u.credential_id, c.owner_id, c.is_primary, c.owner_kind, c.kind"
)
"""The subscriptions the caller used in the widest span of the answer beyond the ones listed already, each once with its
present holder and the organizations of the sessions it served, whoever held it then; `HOLDERS` finds the owner its
entry names. `primary` is true for a person's own subscription of either program and false for every other one: the
clients name a subscription of the workspace by its ID (ADR-703 section 6)."""
HOLDERS = (
    "WITH p AS MATERIALIZED (SELECT w.k, w.id, w.holder, w.since, w.orgs::uuid[] AS orgs"
    " FROM unnest(%(ids)s::uuid[], %(holders)s::uuid[], %(sinces)s::timestamptz[], %(orgs)s::text[])"
    " WITH ORDINALITY AS w(id, holder, since, orgs, k))"
    " SELECT p.k, CASE WHEN EXISTS (SELECT 1 FROM hub.subscription_usage u WHERE {seen} AND u.owner_id = p.holder)"
    " THEN p.holder ELSE (SELECT u.owner_id FROM hub.subscription_usage u WHERE {seen} ORDER BY u.owner_id LIMIT 1) END"
    " FROM p"
).format(
    seen="u.credential_id = p.id AND u.slot >= p.since AND u.slot < %(until)s"
    " AND (u.user_id = %(caller)s OR u.org_id = ANY(p.orgs))"
)
"""Per subscription `k` (from 1) of another owner the owner its entry names, by the use the caller sees in the span of
that entry alone (`USES`): the present holder when it held the subscription at such a use, one row looked up, else of
the owners at the use, which a transfer keeps (`orgowned.MIRRORS`), the first by ID; none without such use. That owner
may be the caller, who gave the subscription away since: it is another owner's now, so its entry is never an own
one."""
MAX_ANSWER = MAX_SUBSCRIPTIONS * len(KINDS) + SHARED_ANSWER + 1000
"""The most subscriptions one answer holds by its contract: every own record (`MAX_SUBSCRIPTIONS` of each program), the
workspace's up to the bound of the list (`shared.SHARED_ANSWER`, ADR-896) and 1000 others the caller used. Above it the
answer is logged (`subscriptions_usage_over_answer`), never cut: what a member may see is shown, as the list does."""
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


def open_span(span: Span, at: datetime) -> Span:
    """The checked span of a request without `until`, read at `at`: it ends then, so nothing between the request and
    its work is left out, but at most `MAX_DAYS` days after its start, however long the work waited."""
    return Span(span.since, min(at, span.since + timedelta(days=MAX_DAYS)), None)


@dataclass(frozen=True)
class Narrow:
    """The optional filter of a request: only the use of this session and/or of this task's sessions, and only this
    subscription."""

    session: UUID | None = None
    task: UUID | None = None
    subscription: UUID | None = None
    most: int | None = None
    """The most sessions listed per person (`by_session`), None: `BY_SESSION_MAX`."""
    first: int | None = None
    """Only the first people and no entry of a subscription (`people`), None: the whole answer."""

    @property
    def on(self) -> bool:
        """People and subscriptions without a session of the filter are left out."""
        return self.session is not None or self.task is not None

    @property
    def lists(self) -> bool:
        """The answer lists the sessions of its people (`by_session`)."""
        return self.on or self.subscription is not None


def _number(name: str, text: str, most: int, *, fits: bool) -> int:
    """The number `text` of the parameter `name`, 1 to `most` (three digits); `400 request_invalid` for any other text
    and where the parameter does not fit the request."""
    digits = text.isascii() and text.isdecimal() and not text.startswith("0")
    if not fits or not digits or len(text) > 3 or int(text) > most:
        raise HubError("request_invalid", detail={"pointers": [f"/{name}"]})
    return int(text)


def narrowed(
    session: str | None,
    task: str | None,
    subscription: str | None = None,
    by_session: str | None = None,
    people: str | None = None,
) -> Narrow:
    """The filter of a request (`400 request_invalid` with the pointer of a value that is no UUID in canonical form, of
    a `by_session` outside 1 to `BY_SESSION_MAX` or in a request that lists no session, and of a `people` outside 1 to
    `PEOPLE_MAX` or in one that does)."""
    found: dict[str, UUID | None] = {}
    for name, value in (("session", session), ("task", task), ("subscription", subscription)):
        try:
            found[name] = parse_uuid(value)
        except ValueError:
            raise HubError("request_invalid", detail={"pointers": [f"/{name}"]}) from None
    narrow = Narrow(session=found["session"], task=found["task"], subscription=found["subscription"])
    if by_session is not None:
        narrow = replace(narrow, most=_number("by_session", by_session, BY_SESSION_MAX, fits=narrow.lists))
    if people is not None:
        narrow = replace(narrow, first=_number("people", people, PEOPLE_MAX, fits=not narrow.lists))
    return narrow


@dataclass(frozen=True)
class Wanted:
    """One subscription of the answer: its record, its owner, `primary` as the entry names it and the kind of its
    record, from which the entry names its provider (`provider_of`); `own` whether the caller holds it now, which alone
    shows everybody's use - never told by `owner`, of another one the owner at the use (`_under_holders`); `workspace`
    the caller's workspace organizations of a subscription of another owner in the caller's workspace (ADR-896), None
    for an own one and for one outside it; `address` the sealed address of a subscription of another owner (ADR-1892
    section 6e), None for an own one, whose record names it."""

    record: UUID
    owner: UUID
    primary: bool
    kind: str
    own: bool
    workspace: list[str] | None = None
    address: Mapping[str, Any] | None = None


@dataclass
class Use:
    """What `USES` found of one subscription: per person the caller sees the sessions and the counts, and the tokens of
    everybody."""

    people: dict[str, tuple[list[str], tuple[int, ...]]]
    tokens: int = 0


def _listed_values(wanted: Sequence[Wanted], spans: Sequence[Span], caller: UUID) -> dict[str, Any]:
    """The parameters of `USES` and `SESSIONS` for the subscriptions `wanted`, each with its span of `spans` (at least
    one; every span ends at the same moment)."""
    return {
        **_span_values([item.record for item in wanted], spans, caller),
        "own": [item.own for item in wanted],
        "orgs": ["{" + ",".join(item.workspace or ()) + "}" for item in wanted],
    }


def at_once(spans: Sequence[Span]) -> int:
    """How many subscriptions one statement of `USES` reads: `USES_AT_ONCE`, fewer for spans above `USES_SPAN`."""
    longest = max((span.until - span.since for span in spans), default=USES_SPAN)
    return max(1, int(USES_AT_ONCE * (USES_SPAN / max(longest, USES_SPAN))))


def _uses(connection: Connection, wanted: Sequence[Wanted], spans: Sequence[Span], caller: UUID) -> list[Use]:
    """The use of each subscription of `wanted` in its span of `spans`."""
    found, count = [Use({}) for _ in wanted], at_once(spans)
    for start in range(0, len(wanted), count):
        end = start + count
        params = _listed_values(wanted[start:end], spans[start:end], caller)
        for k, user, sessions, *counts in connection.execute(USES, params).fetchall():
            use = found[start + k - 1]
            use.tokens += sum(counts[1:])
            if user is not None:
                use.people[user] = (sessions.split(","), tuple(counts))
    return found


def _sessions(
    connection: Connection, wanted: Sequence[Wanted], spans: Sequence[Span], caller: UUID, narrow: Narrow
) -> list[dict[str, list[tuple[Any, ...]]]]:
    """Per subscription of `wanted` and person the rows of `SESSIONS` the filter asks for."""
    found: list[dict[str, list[tuple[Any, ...]]]] = [{} for _ in wanted]
    if not wanted:
        return found
    params = _listed_values(wanted, spans, caller)
    statement = SESSIONS_OF_ONE
    if narrow.on:
        asked = None if narrow.session is None else {narrow.session}
        if narrow.task is not None:
            of_task = {row[0] for row in connection.execute(OF_TASK, (narrow.task,)).fetchall()}
            asked = of_task if asked is None else asked & of_task
        if not asked:
            return found
        statement, params["sessions"] = SESSIONS_ASKED, _uuids(asked)
    for row in connection.execute(statement, params).fetchall():
        found[row[0] - 1].setdefault(row[1], []).append(row)
    return found


def _under_holders(
    connection: Connection, wanted: Sequence[Wanted], spans: Sequence[Span], caller: UUID
) -> tuple[list[Wanted], list[Span]]:
    """The subscriptions `wanted` with their spans, each of another owner under the owner its entry names (`HOLDERS`),
    known only once its span is; `primary` stays with the present holder alone. The order is the one of the answer
    (module docstring): those outside the workspace, which come last, by that owner and ID."""
    found, asked = list(wanted), [at for at, item in enumerate(wanted) if not item.own]
    if asked:
        params = _listed_values([wanted[at] for at in asked], [spans[at] for at in asked], caller)
        params["holders"] = [wanted[at].owner for at in asked]
        for k, owner in connection.execute(HOLDERS, params).fetchall():
            item = found[asked[k - 1]]
            if owner is not None and owner != item.owner:
                found[asked[k - 1]] = replace(item, owner=owner, primary=False)

    def place(at: int) -> tuple[Any, ...]:
        item = found[at]
        return (0,) if item.own or item.workspace is not None else (1, item.owner, item.record)

    order = sorted(range(len(found)), key=place)
    return [found[at] for at in order], [spans[at] for at in order]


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


def _opened(connection: Connection, caller: UUID, wgs: Set[UUID]) -> set[UUID]:
    """The workgroups of `wgs` the caller reads, each as `rights.wg_access` answers it, in one statement: a pure read,
    no support release is asked or noted."""
    return {row[0] for row in connection.execute(OPENED, (caller, list(wgs))).fetchall()}


def _by_session(
    rows: Iterable[tuple[Any, ...]], readable: Set[UUID], text: Callable[[datetime], str]
) -> list[dict[str, Any]]:
    """The sessions of one person on one subscription (rows of `SESSIONS` in their order); `readable` the workgroups
    the caller reads."""
    found = []
    for _k, _user, session, task, wg, org, first, last, *counts in rows:
        read = wg in readable
        found.append(
            {
                "session_id": session,
                "task_id": task,
                "readable": read,
                "wg_id": str(wg) if read else None,
                "org_id": org if read else None,
                "first_at": text(first),
                "last_at": text(last + SLOT),
                **dict(zip(COUNTS, counts, strict=True)),
                "tokens": sum(counts[1:]),
            }
        )
    return found


def subscription_usage(
    connection: Connection,
    wanted: Sequence[Wanted],
    spans: Sequence[Span],
    *,
    caller: UUID,
    narrow: Narrow = Narrow(),
    pairs: dict[str, set[str]] | None = None,
) -> list[dict[str, Any]]:
    """The entries of the answer (module docstring) of the subscriptions `wanted`, each with its span of `spans`: their
    use is read in one statement per `at_once` of them (ADR-1191), and only for a filter that lists sessions
    those in one more, with the workgroups the caller reads. `pairs` collects per person the sessions of the rows the
    caller sees, for `people_of`."""
    listed: list[dict[str, list[tuple[Any, ...]]]] = [{} for _ in wanted]
    readable: set[UUID] = set()
    most = BY_SESSION_MAX if narrow.most is None else narrow.most
    if narrow.lists:
        listed = _sessions(connection, wanted, spans, caller, narrow)
        if narrow.on:
            # a subscription without such a session is left out: its use is not read
            kept = [at for at, people in enumerate(listed) if people]
            wanted, spans, listed = [wanted[at] for at in kept], [spans[at] for at in kept], [listed[at] for at in kept]
        named = {row[4] for people in listed for rows in people.values() for row in rows[:most] if row[4] is not None}
        readable = _opened(connection, caller, named) if named else set()
    uses = _uses(connection, wanted, spans, caller)
    # many sessions share their slots: each time is written once
    written: dict[datetime, str] = {}

    def text(moment: datetime) -> str:
        if moment not in written:
            written[moment] = format_time(moment)
        return written[moment]

    found = []
    for item, span, use, rows_of in zip(wanted, spans, uses, listed, strict=True):
        own = item.own
        used = None if span.measured is None else float(span.measured["used_percent"])
        people: list[dict[str, Any]] = []
        for user, (sessions, counts) in use.people.items():
            person: dict[str, Any] = {"user_id": user, **_figures(counts, len(sessions))}
            share = person["tokens"] / use.tokens if use.tokens > 0 else 0.0
            person["token_share"] = share
            person["estimated_percent"] = None if used is None else share * used
            people.append(person)
        people.sort(key=lambda person: (-person["tokens"], person["user_id"]))
        total = None
        if own or item.workspace is not None:
            sums = tuple(sum(person[name] for person in people) for name in COUNTS)
            everybody: set[str] = set().union(*(sessions for sessions, _counts in use.people.values()))
            total = _figures(sums, len(everybody))
        if narrow.on:
            people = [person for person in people if person["user_id"] in rows_of]
        if narrow.lists:
            for person in people:
                rows = rows_of.get(person["user_id"], [])
                person["by_session"] = _by_session(rows[:most], readable, text)
                if len(rows) > most:
                    person["by_session_truncated"] = True
        if pairs is not None:
            # only the people this entry keeps: their sessions go with the figures of the same rows
            for person in people:
                user = person["user_id"]
                pairs.setdefault(user, set()).update(use.people[user][0])
        found.append(
            {
                "subscription_id": str(item.record),
                "owner_id": str(item.owner),
                "primary": item.primary,
                "provider": provider_of(item.kind),
                "own": own,
                "workspace": not own and item.workspace is not None,
                "since": text(span.since),
                "until": text(span.until),
                "measured": span.measured,
                "total": total,
                "people": people,
                **({} if item.address is None else {"address": item.address}),
            }
        )
    return found


def _addressed(connection: Connection, wanted: Sequence[Wanted], served: Mapping[UUID, Sequence[str]]) -> list[Wanted]:
    """`wanted` with the sealed address of every subscription of another owner: stored for one of the caller's workspace
    organizations of the row, else for one of the organizations whose sessions of the caller it served (`served`); one
    without is not listed (ADR-1892 section 6e). One statement."""
    others = [
        addresses.Wanted(item.record, item.workspace or served.get(item.record, ())) for item in wanted if not item.own
    ]
    found = dict(zip((item.record for item in others), addresses.annotate(connection, others), strict=True))
    return [
        replace(item, address=found.get(item.record))
        for item in wanted
        if item.own or found.get(item.record) is not None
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
) -> dict[str, Any]:
    """`GET /v1/me/subscriptions/usage` (module docstring); `platform` the verified platform state (the operator's pool
    counts for the caller's workspace only with it). The caller's transaction reads one snapshot: who holds a
    subscription, who may use it and who used it are read one after the other, and a transfer between them would list
    the subscription twice or not at all."""

    # the caller's records of the further programs come with their reading in the one read that lists them
    further = family_records(connection, caller)
    # each record once, whichever source names it first: an entry holds the whole use of its record
    records = {
        identity.id: Wanted(identity.id, caller, identity.primary, identity.kind, True)
        for identity in (*owner_records(connection, caller), *(record.identity for record in further))
    }
    earliest = fixed.since if fixed is not None else now - WINDOWS[name][1]
    latest = fixed.until if fixed is not None else now
    # the subscriptions of the caller's workspace (ADR-896) that somebody used: everybody of its workspace organizations
    usable = usable_by(connection, caller, platform)
    listed: set[UUID] = set()
    if usable:
        bounds = ([shared.id for shared in usable], slot_of(earliest), latest)
        listed = {row[0] for row in connection.execute(USED, bounds).fetchall()}
        for shared in usable:
            if shared.id in listed:
                item = Wanted(shared.id, shared.owner, False, shared.kind, False, shared.workspace())
                records.setdefault(shared.id, item)
    foreign = connection.execute(FOREIGN, (caller, list(records), slot_of(earliest), latest)).fetchall()
    served: dict[UUID, list[str]] = {}  # the organizations of its sessions, under whichever owner it served them
    for record, holder, primary, kind, orgs in foreign:
        records.setdefault(record, Wanted(record, holder, primary, kind, False))
        served[record] = sorted(orgs)
    # in no list before its measurement has an outcome (ADR-1892 section 6d); the listed ones were read by that rule
    waiting = outcomes.pending(connection, [record for record in records if record not in listed])
    wanted = _addressed(connection, [item for item in records.values() if item.record not in waiting], served)
    if narrow.subscription is not None:
        wanted = [item for item in wanted if item.record == narrow.subscription]
    if fixed is not None:
        spans = [fixed] * len(wanted)
    else:
        named = {record.identity.id: record.reading for record in further}
        read = [(item.record, item.owner, item.kind, item.primary) for item in wanted if item.record not in named]
        readings: dict[UUID, dict[str, Any] | None] = {**named, **readings_for(connection, read)}
        spans = [window_span(name, readings.get(item.record), now) for item in wanted]
    # the readings went by the present holder; the entries name the owner at the use
    wanted, spans = _under_holders(connection, wanted, spans, caller)
    pairs: dict[str, set[str]] = {}
    entries = subscription_usage(connection, wanted, spans, caller=caller, narrow=narrow, pairs=pairs)
    # an own subscription is listed without use too, but not under a filter
    found = [entry for entry in entries if entry["people"] or (entry["own"] and not narrow.on)]
    if len(found) > MAX_ANSWER:
        LOG.warning("subscriptions_usage_over_answer user=%s count=%d bound=%d", caller, len(found), MAX_ANSWER)
    people, people_total = people_of(found, pairs)
    result: dict[str, Any] = {"period": name, "subscriptions": found, "people": people, "people_total": people_total}
    if narrow.first is not None:
        result.update(first_people(found, people, narrow.first))
    if fixed is not None:
        result.update(since=format_time(fixed.since), until=format_time(fixed.until))
    return result


def _fullest(item: Mapping[str, Any]) -> tuple[bool, float, int, str]:
    """The order of the subscriptions of one person: the largest estimated share first (null last), the most tokens,
    the ID."""
    estimated = item["estimated_percent"]
    return (estimated is None, -(estimated or 0.0), -item["tokens"], item["subscription_id"])


def _consumed(person: Mapping[str, Any]) -> tuple[bool, float, int, str]:
    """The order of `people`: the most consumed first (null last), the most tokens, the user ID."""
    quota = person["quota_percent"]
    return (quota is None, -(quota or 0.0), -person["tokens"], person["user_id"])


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
                    "provider": entry["provider"],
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


def first_people(entries: list[dict[str, Any]], people: list[dict[str, Any]], first: int) -> dict[str, Any]:
    """The lists of an answer to `people` (module docstring) from the entries and the people of the whole one."""
    carried = {entry["subscription_id"]: {"address": entry["address"]} for entry in entries if "address" in entry}
    return {
        "subscriptions": [],
        "subscriptions_total": len(entries),
        "subscriptions_unused": sum(not entry["people"] for entry in entries),
        "people": [
            {
                **person,
                "subscriptions": [
                    {**use, **carried.get(use["subscription_id"], {})}
                    for use in person["subscriptions"][:PERSON_SUBSCRIPTIONS]
                ],
                "subscriptions_total": len(person["subscriptions"]),
            }
            for person in people[:first]
        ],
    }


def _span_values(ids: Sequence[UUID], spans: Sequence[Span], caller: UUID) -> dict[str, Any]:
    """The parameters of `USES`, `WINDOW_USES` and `SHARED_TASKS` for the pairs of `ids` and `spans` (at least one;
    every span ends at the same moment)."""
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
    workspace, section 3 of ADR-103: `USES`), zero without use - every pair in one read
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
        # the caller's own row (`USES` without the workspace's people): a subscription without it is not read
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
        if which.provider in (None, provider_of(shared.kind))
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
    # the failures before the readings, as in `store.rows_for`, and a row with neither is left out: its subscription was
    # removed or replaced since `usable` was read
    failed = outcomes.failures(connection, [shared.id for shared in usable])
    readings = readings_of(connection, [shared.id for shared in usable])
    failure = {shared.id: outcomes.beside(failed.get(shared.id), readings.get(shared.id)) for shared in usable}
    usable = [shared for shared in usable if shared.id in readings or failure[shared.id] is not None]
    needs = need.of_records(connection, [shared.id for shared in usable])
    # the address sealed for one of the caller's organizations through which the caller sees the row; a login that ended
    # it since `usable_by` read it takes the row out as well (ADR-1892 section 6e), here and in the reads below
    sealed = addresses.annotate(connection, [addresses.Wanted(shared.id, shared.workspace()) for shared in usable])
    kept = [(shared, address) for shared, address in zip(usable, sealed, strict=True) if address is not None]
    usable = [shared for shared, _address in kept]
    found: list[dict[str, Any]] = []
    for shared, address in kept:
        reading = readings.get(shared.id)
        limit = held.get(str(shared.id))
        windows = None if reading is None else reading["windows"]
        state, fable_state = (state_of(windows, now, limit, fable=fable) for fable in (False, True))
        if not shared.opened:  # a further login no device of the organization runs sessions on (ADR-1882)
            state, fable_state = unopened(state), unopened(fable_state)
        blocked = None if limit is None else blocked_since([limit])
        found.append(
            {
                "id": str(shared.id),
                "provider": provider_of(shared.kind),
                "via": shared.via(),
                "owner_id": shared.owner_shown(),
                "reading": without_device(reading),
                "failure": failure[shared.id],
                "state": unread(state, reading),
                "fable_state": unread(fable_state, reading),
                "need": need_of(needs.get(shared.id), reading, blocked),
                "address": address,
            }
        )
    if brief or not found:
        return found
    spans = [{name: window_span(name, readings.get(shared.id), now) for name in WINDOWS} for shared in usable]
    pairs = [(shared.id, span) for shared, each in zip(usable, spans, strict=True) for span in each.values()]
    uses = iter(_window_uses(connection, [pair[0] for pair in pairs], [pair[1] for pair in pairs], caller))
    tasks = _shared_tasks(connection, [shared.id for shared in usable], [each["week"] for each in spans], caller)
    for row, each, (listed, cut) in zip(found, spans, tasks, strict=True):
        row.update({"mine": {name: next(uses) for name in each}, "tasks": listed, "tasks_truncated": cut})
    return found
