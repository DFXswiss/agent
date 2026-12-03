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

Who sees what (ADR-103 section 3): every subscription the caller **owns** is listed (also without any use), with every
person and the `total`; a subscription of another owner is listed when the caller used it in the span, with the
caller's own row only and `total` null. Numbers only: no content, no name, no address (the owner's client opens its
own records for names; another person's subscription is named by its owner).

Order: the caller's own subscriptions in the order of `GET /v1/me/subscriptions` (newest change first), then the
others by owner and ID; people by tokens (descending), then user ID.

`shared_rows(connection, caller, now, platform)` (ADR-528): `shared` of `GET /v1/me/subscriptions` - per subscription
of another owner the caller's sessions may use (`agent_hub.subscriptions.shared.usable_by`) its ID, `via`, its newest
reading without the measuring device, the hub's `state` and `fable_state` by the rule of a further subscription
(`agent_hub.models.quotas.subscription_usage`), `mine`: per running window (`five_hour`, `week`, as above) the
caller's requests, tokens, sessions, `token_share` and `estimated_percent` (the caller's row; zero without use,
`estimated_percent` null without a measured window), and `tasks`: the caller's tasks with their sessions on it in the
running week, the newest use first (at most `MAX_SESSIONS` sessions). Nothing about the owner (no owner ID, name,
address or device) and nothing of other people but the measured percentage of the whole subscription. Beside it
`shared_truncated`: whether the bound of `usable_by` (`MAX_SHARED`) left some of them out (ADR-086 section 2).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.analysis.reads import period
from agent_hub.crypto.encoding import format_time, parse_time
from agent_hub.errors import HubError
from agent_hub.log.platform import PlatformState
from agent_hub.models.quotas import subscription_usage as state_of
from agent_hub.subscriptions.outbox import slot_of
from agent_hub.subscriptions.shared import Shared, usable_by, without_device
from agent_hub.subscriptions.store import owner_records, reading_of

Connection = psycopg.Connection[Any]
PERIODS = ("five_hour", "week", "range")
WINDOWS: Mapping[str, tuple[str, timedelta]] = {
    "five_hour": ("five_hour", timedelta(hours=5)),
    "week": ("seven_day", timedelta(days=7)),
}
COUNTS = ("requests", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
TOKENS = COUNTS[1:]
PEOPLE = (
    "SELECT user_id, " + ", ".join(f"sum({name})" for name in COUNTS) + ", count(DISTINCT session_id)"
    " FROM hub.subscription_usage WHERE credential_id = %s AND slot >= %s AND slot < %s GROUP BY user_id"
)
SESSIONS = (
    "SELECT count(DISTINCT session_id) FROM hub.subscription_usage"
    " WHERE credential_id = %s AND slot >= %s AND slot < %s"
)
FOREIGN = (
    "SELECT DISTINCT u.credential_id, u.owner_id, c.is_primary FROM hub.subscription_usage u"
    " JOIN hub.credential c ON c.id = u.credential_id"
    " WHERE u.user_id = %s AND u.owner_id <> %s AND u.slot >= %s AND u.slot < %s ORDER BY u.owner_id, u.credential_id"
)
TASKS = (
    "SELECT s.task_id, s.org_id, u.session_id, max(u.slot) FROM hub.subscription_usage u"
    " JOIN hub.session s ON s.id = u.session_id WHERE u.credential_id = %s AND u.user_id = %s AND u.slot >= %s"
    " AND u.slot < %s GROUP BY s.task_id, s.org_id, u.session_id"
    " ORDER BY max(u.slot) DESC, u.session_id DESC LIMIT %s"
)
MAX_SESSIONS = 100
"""The most sessions of the caller one shared subscription names (the newest use first)."""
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
) -> dict[str, Any]:
    """One entry of the answer (module docstring)."""
    bounds = (record, slot_of(span.since), span.until)
    rows = connection.execute(PEOPLE, bounds).fetchall()
    people: list[dict[str, Any]] = [{"user_id": str(row[0]), **_figures(tuple(row[1:6]), int(row[6]))} for row in rows]
    total_tokens = sum(person["tokens"] for person in people)
    used = None if span.measured is None else float(span.measured["used_percent"])
    for person in people:
        share = person["tokens"] / total_tokens if total_tokens > 0 else 0.0
        person["token_share"] = share
        person["estimated_percent"] = None if used is None else share * used
    people.sort(key=lambda person: (-person["tokens"], person["user_id"]))
    own = owner == caller
    total = None
    if own:
        sums = {name: sum(person[name] for person in people) for name in COUNTS}
        sessions = connection.execute(SESSIONS, bounds).fetchone()
        assert sessions is not None
        total = _figures(tuple(sums[name] for name in COUNTS), int(sessions[0]))
    else:
        people = [person for person in people if person["user_id"] == str(caller)]
    return {
        "subscription_id": str(record),
        "owner_id": str(owner),
        "primary": primary,
        "own": own,
        "since": format_time(span.since),
        "until": format_time(span.until),
        "measured": span.measured,
        "total": total,
        "people": people,
    }


def answer(connection: Connection, caller: UUID, name: str, fixed: Span | None, now: datetime) -> dict[str, Any]:
    """`GET /v1/me/subscriptions/usage` (module docstring)."""

    def span_of(record: UUID, owner: UUID, primary: bool) -> Span:
        return fixed if fixed is not None else window_span(name, reading_of(connection, record, owner, primary), now)

    found = []
    for identity in owner_records(connection, caller):
        span = span_of(identity.id, caller, identity.primary)
        found.append(
            subscription_usage(
                connection, record=identity.id, owner=caller, primary=identity.primary, span=span, caller=caller
            )
        )
    earliest = fixed.since if fixed is not None else now - WINDOWS[name][1]
    latest = fixed.until if fixed is not None else now
    for record, owner, primary in connection.execute(FOREIGN, (caller, caller, slot_of(earliest), latest)).fetchall():
        entry = subscription_usage(
            connection, record=record, owner=owner, primary=primary, span=span_of(record, owner, primary), caller=caller
        )
        if entry["people"]:
            found.append(entry)
    result: dict[str, Any] = {"period": name, "subscriptions": found}
    if fixed is not None:
        result.update(since=format_time(fixed.since), until=format_time(fixed.until))
    return result


def _window_use(connection: Connection, shared: Shared, span: Span, caller: UUID) -> dict[str, Any]:
    """The caller's use of another owner's subscription in one running window (`shared_rows`)."""
    entry = subscription_usage(
        connection, record=shared.id, owner=shared.owner, primary=False, span=span, caller=caller
    )
    figures: dict[str, Any] = {
        "requests": 0,
        "tokens": 0,
        "sessions": 0,
        "token_share": 0.0,
        "estimated_percent": None if span.measured is None else 0.0,
    }
    for person in entry["people"]:  # the caller's own row only (another owner's subscription, section 3 of ADR-103)
        figures = {name: person[name] for name in SHARED_FIGURES}
    return {"since": entry["since"], "until": entry["until"], "measured": entry["measured"], **figures}


def _tasks(connection: Connection, shared: Shared, span: Span, caller: UUID) -> list[dict[str, Any]]:
    """The caller's tasks with their sessions on the subscription in `span`, the newest use first (`shared_rows`)."""
    bounds = (shared.id, caller, slot_of(span.since), span.until, MAX_SESSIONS)
    tasks: dict[str, dict[str, Any]] = {}
    for task, org, session, last in connection.execute(TASKS, bounds).fetchall():
        # the rows come newest use first: the first row of a task is its newest use
        first = {"task_id": str(task), "org_id": str(org), "sessions": [], "last_used_at": format_time(last)}
        tasks.setdefault(str(task), first)["sessions"].append(str(session))
    return list(tasks.values())


def shared_rows(connection: Connection, caller: UUID, now: datetime, platform: PlatformState | None) -> dict[str, Any]:
    """`shared` and `shared_truncated` of `GET /v1/me/subscriptions` (ADR-528; module docstring)."""
    usable = usable_by(connection, caller, platform)
    found = []
    for shared in usable.found:
        reading = reading_of(connection, shared.id, shared.owner, False)
        spans = {name: window_span(name, reading, now) for name in WINDOWS}
        found.append(
            {
                "id": str(shared.id),
                "via": shared.via(),
                "reading": without_device(reading),
                "state": None if reading is None else state_of(reading["windows"], now),
                "fable_state": None if reading is None else state_of(reading["windows"], now, fable=True),
                "mine": {name: _window_use(connection, shared, span, caller) for name, span in spans.items()},
                "tasks": _tasks(connection, shared, spans["week"], caller),
            }
        )
    return {"shared": found, "shared_truncated": usable.truncated}
