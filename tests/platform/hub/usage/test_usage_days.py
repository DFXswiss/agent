"""U-HUB-usage (ADR-2880, ADR-1191): the token use per hour in one row per day (`agent_hub.subscriptions.usagedays`),
from which `GET /v1/orgs/{org}/usage/hours` and `GET /v1/me/subscriptions/usage/hours` read a span. The answers equal,
value for value, the sums of the five-minute rows they were read from before (`_org_reference`, `_me_reference`: the
former statements and their answers, kept here, the second with a line per provider) - before, during and after the
back-fill, for every minute an hour can begin at, before and after 1970, with late rows and corrections. Each of their
statements reads a bounded number of rows in each of these states (SUB-HOURS-PREPARED). An answer leaves out only the
past that is not summed (`_gone`), and says so when it holds use of the asker. A push waits for no other push, only for
a step that sums its own hour right then, and the job for no push."""

from __future__ import annotations

import itertools
import json
import random
import secrets
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from functools import partial
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub.auth.jobs import USER_ROWS
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.subscriptions import hours, jobs, tokens, usagedays
from agent_hub.subscriptions.hours import HOUR, Query
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.subscriptions.outcome_support import all_measured
from tests.platform.hub.usage.support import Meter

Connection = psycopg.Connection[Any]
NOW = datetime(2026, 10, 27, 9, 20, tzinfo=UTC)
FIRST = datetime(2026, 10, 21, 22, 0, tzinfo=UTC)
"""The first slot of the random use: the span to `NOW` holds the end of summer time (2026-10-25T01:00Z), so a viewer's
midnight lies at 22:00 UTC before it and at 23:00 UTC after it."""
EARLIEST, LATEST = datetime(1, 1, 1, tzinfo=UTC), datetime(9999, 12, 31, 23, 59, 59, 999000, tzinfo=UTC)
"""The first and the last time a request can name (`agent_hub.crypto.encoding.parse_time`)."""
LAST_HOURS = datetime(9999, 12, 31, 19, tzinfo=UTC)
SLOTS = int((NOW - FIRST) / timedelta(minutes=5)) + 1
MINUTES = range(0, 60, 5)
FEW = (0, 45)
TOKEN_WRITE = (
    "INSERT INTO hub.token_usage (slot, session_id, org_id, user_id, access, model_id, requests, input_tokens,"
    " output_tokens, cache_read_tokens, cache_write_tokens) VALUES (%s, %s, %s, %s, %s, 'm', 1, %s, %s, 2, 1)"
)
USAGE_WRITE = (
    "INSERT INTO hub.subscription_usage (slot, credential_id, owner_id, org_id, user_id, session_id, requests,"
    " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens) VALUES (%s, %s, %s, %s, %s, %s, 1, %s, %s,"
    " 2, 1)"
)
MARK = "SELECT folded_from, folded_to, fill_to FROM hub.usage_day_fill WHERE source = %s"
DAY_TABLES = tuple(days.table for source in usagedays.SOURCES for days in source.days)

# --- the former reads -----------------------------------------------------------------------------------------------

SUM = "u.input_tokens + u.output_tokens + u.cache_read_tokens + u.cache_write_tokens"
HOUR_OF = "floor(extract(epoch FROM u.slot - %(since)s) / 3600)::int"
SPAN = (
    "u.slot >= %(since)s AND u.slot < %(until)s AND NOT EXISTS (SELECT 1 FROM"
    " unnest(%(gone_from)s::timestamptz[], %(gone_to)s::timestamptz[]) AS gone(first, next)"
    " WHERE u.slot >= gone.first AND u.slot < gone.next)"
)
Gone = Sequence[tuple[datetime, datetime]]
Left = tuple[Gone, bool]
"""The hours a read leaves out and the `prepared` of its answer."""
WHOLE: Left = ((), True)
ORG_RAW = (
    f"SELECT {HOUR_OF} AS hour, u.user_id, u.access, sum({SUM}) FROM hub.token_usage u WHERE u.org_id = %(org)s"
    f" AND {SPAN} GROUP BY 1, 2, 3"
)
ME_RAW = (
    "SELECT used.hour, used.line, c.kind, sum(used.tokens) FROM ("
    f" SELECT u.credential_id AS record, {HOUR_OF} AS hour,"
    " CASE WHEN u.credential_id = ANY(%(view)s::uuid[]) THEN 'view' ELSE 'workspace' END AS line,"
    f" {SUM} AS tokens FROM hub.subscription_usage u WHERE u.credential_id = ANY(%(own)s::uuid[]) AND {SPAN}"
    " UNION ALL"
    f" SELECT u.credential_id, {HOUR_OF}, 'workspace', {SUM} FROM hub.subscription_usage u"
    f" WHERE u.credential_id = ANY(%(shared)s::uuid[]) AND {SPAN} AND (u.user_id = %(caller)s OR EXISTS ("
    " SELECT 1 FROM unnest(%(seen_ids)s::uuid[], %(seen_orgs)s::uuid[]) AS seen(id, org)"
    " WHERE seen.id = u.credential_id AND seen.org = u.org_id))"
    " UNION ALL"
    f" SELECT u.credential_id, {HOUR_OF}, 'other', {SUM} FROM hub.subscription_usage u"
    f" WHERE u.user_id = %(caller)s AND {SPAN} AND NOT u.credential_id = ANY(%(listed)s::uuid[])"
    ") AS used JOIN hub.credential c ON c.id = used.record GROUP BY 1, 2, 3"
)
PROVIDERS = {"claude_subscription": "claude", "openai_subscription": "openai"}
"""The provider of each kind of subscription, written out: the reference does not ask the hub's mapping."""
LINES = ("workspace", "view", "other")


def _count(query: Query) -> int:
    return -(-(query.until - query.since) // HOUR)


Mark = tuple[datetime, datetime, datetime]


def _cut(query: Query) -> datetime:
    """The start of the hour the end of the span cuts, else its end."""
    return query.since + (query.until - query.since) // HOUR * HOUR


def _gone(mark: Mark | None, query: Query) -> Gone:
    """The hours of the span an answer leaves out (`usagedays.BOUNDED`): the past that is not summed, which without a
    mark is all of the span but the hour its end cuts."""
    ends = _cut(query) if mark is None else min(mark[0], _cut(query))
    return [(query.since, ends)] if query.since < ends else []


def _lacks(gone: Gone) -> dict[str, list[datetime]]:
    return {"gone_from": [first for first, _next in gone], "gone_to": [next_ for _first, next_ in gone]}


def _rest(lines: list[dict[str, Any]], count: int) -> dict[str, Any] | None:
    if len(lines) <= tokens.SERIES:
        return None
    beyond = lines[tokens.SERIES - 1 :]
    return {
        "count": len(beyond),
        "total": sum(line["total"] for line in beyond),
        "tokens": [sum(line["tokens"][index] for line in beyond) for index in range(count)],
    }


def _org_reference(connection: Connection, org: UUID, query: Query, left: Left = WHOLE) -> dict[str, Any]:
    """The former answer; `left`: the one of a bounded read, which leaves these hours out."""
    gone, prepared = left
    params = {"org": org, "since": query.since, "until": query.until, **_lacks(gone)}
    people: dict[str, dict[int, int]] = {}
    kinds: dict[str, dict[int, int]] = {}
    found: dict[int, int] = {}
    for hour, user, access, value in connection.execute(ORG_RAW, params).fetchall():
        for values in (people.setdefault(str(user), {}), kinds.setdefault(access, {}), found):
            values[hour] = values.get(hour, 0) + int(value)
    count = _count(query)
    totals = {user: sum(values.values()) for user, values in people.items()}
    persons = [
        {"user_id": user, "total": totals[user], "tokens": [people[user].get(index, 0) for index in range(count)]}
        for user in sorted(people, key=lambda user: (-totals[user], user))
        if totals[user] > 0
    ]
    categories = [
        {
            "category": kind,
            "total": sum(kinds[kind].values()),
            "tokens": [kinds[kind].get(index, 0) for index in range(count)],
        }
        for kind in tokens.ACCESS
        if kind in kinds and any(kinds[kind].values())
    ]
    return {
        "since": format_time(query.since),
        "until": format_time(query.until),
        "minute": query.minute,
        "total": sum(found.values()),
        "hours": [
            {"start": format_time(query.since + index * HOUR), "tokens": found.get(index, 0)} for index in range(count)
        ],
        "people": persons,
        "categories": categories,
        "people_rest": _rest(persons, count),
        "categories_rest": _rest(categories, count),
        "prepared": prepared,
    }


def _written(body: dict[str, Any]) -> bytes:
    """The bytes the hub sent for `body` before it put the workspace's answer together from text."""
    return json.dumps(body, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def _me_reference(
    connection: Connection, caller: UUID, query: Query, listed: hours.Listed, left: Left = WHOLE
) -> dict[str, Any]:
    gone, prepared = left
    pairs = [(record, org) for record, orgs in listed.shared.items() for org in orgs]
    params = {
        "caller": caller,
        "since": query.since,
        "until": query.until,
        "own": list(listed.own),
        "view": [record for record, category in listed.own.items() if category == hours.VIEW],
        "shared": list(listed.shared),
        "seen_ids": [record for record, _org in pairs],
        "seen_orgs": [org for _record, org in pairs],
        "listed": [*listed.own, *listed.shared],
        **_lacks(gone),
    }
    used: dict[tuple[str, str], dict[int, int]] = {}
    for hour, category, kind, value in connection.execute(ME_RAW, params).fetchall():
        used.setdefault((category, PROVIDERS[kind]), {})[hour] = int(value)
    records = [*listed.own.items(), *((record, "workspace") for record in listed.shared)]
    held = {(category, PROVIDERS[listed.kinds[record]]) for record, category in records}
    held |= {line for line, values in used.items() if any(values.values())}
    lines = sorted(held, key=lambda line: (LINES.index(line[0]), line[1]))
    count = _count(query)
    return {
        "since": format_time(query.since),
        "until": format_time(query.until),
        "minute": query.minute,
        "hours": [
            {
                "start": format_time(query.since + index * HOUR),
                "tokens": sum(values.get(index, 0) for values in used.values()),
            }
            for index in range(count)
        ],
        "lines": [
            {
                "category": category,
                "provider": provider,
                "tokens": [used.get((category, provider), {}).get(index, 0) for index in range(count)],
            }
            for category, provider in lines
        ],
        "prepared": prepared,
    }


# --- the scene ------------------------------------------------------------------------------------------------------


class Use:
    """Six people of two organizations on six subscriptions of each provider: the caller's own (one "view only", one of
    the workspace), one shared with the caller by both organizations, one by one of them and one by none, and one the
    page does not list. So every category holds subscriptions of both providers, also "view only", which the hub does
    not give a person's subscription of the second program today."""

    def __init__(self, meter: Meter) -> None:
        self.meter = meter
        self.random = random.Random(2880)
        self.caller = UUID(meter.scene.writer.id)
        self.owner = UUID(meter.scene.reader.id)
        self.people = [self.caller, self.owner, *(UUID(new_id()) for _ in range(4))]
        self.org, self.other_org = UUID(meter.desk.org), UUID(new_id())
        self.listed = hours.Listed({}, {}, {})
        self.records, self.seconds = (self._provided(kind) for kind in PROVIDERS)

    def _provided(self, kind: str) -> list[UUID]:
        """The six subscriptions of one kind."""
        records = [self._record(owner, kind) for owner in (*[self.caller] * 2, *[self.owner] * 4)]
        view, workspace, both, one, none, _unlisted = records
        self.listed.own.update({view: hours.VIEW, workspace: hours.WORKSPACE})
        self.listed.shared.update({both: [str(self.org), str(self.other_org)], one: [str(self.org)], none: []})
        self.listed.kinds.update(dict.fromkeys(records[:-1], kind))
        return records

    def _record(self, owner: UUID, kind: str) -> UUID:
        """A further subscription of `owner`. A person holds no further one of the second program
        (`credential_primary_check`), so the organization holds those; `listed` alone says what each is to the
        caller."""
        held = kind == "openai_subscription"
        record = UUID(new_id())
        self.meter.execute(
            "INSERT INTO hub.credential (id, owner_id, owner_kind, kind, version, epoch, header_text, ct, sig,"
            " updated_at, created_at, is_primary) VALUES (%s, %s, %s, %s, 1, 1, 'h', %s, %s, now(), now(), false)",
            record,
            self.org if held else owner,
            "org" if held else "user",
            kind,
            secrets.token_bytes(32),
            secrets.token_bytes(64),
        )
        all_measured(self.meter.execute)
        return record

    def token_row(self, slot: datetime, tokens_: int = 10, **fields: Any) -> tuple[Any, ...]:
        row = {"session": UUID(new_id()), "org": self.org, "person": self.caller, "access": "pool", **fields}
        return slot, row["session"], row["org"], row["person"], row["access"], tokens_, 0

    def usage_row(self, slot: datetime, tokens_: int = 10, **fields: Any) -> tuple[Any, ...]:
        row = {"record": self.records[0], "owner": self.caller, "org": self.org, "person": self.caller, **fields}
        return slot, row["record"], row["owner"], row["org"], row["person"], UUID(new_id()), tokens_, 0

    def write(self, count: int) -> None:
        """`count` random rows of each source; every tenth holds no input and output."""
        choice, slots, records = self.random.choice, range(SLOTS), [*self.records, *self.seconds]
        with transaction(self.meter.hub.pool) as connection, connection.cursor() as cursor:
            for index in range(count):
                slot = FIRST + choice(slots) * timedelta(minutes=5)
                used = 0 if index % 10 == 0 else self.random.randrange(1, 10**9)
                org = choice((self.org, self.org, self.other_org))
                access = choice(tokens.ACCESS)
                cursor.execute(
                    TOKEN_WRITE, self.token_row(slot, used, org=org, person=choice(self.people), access=access)
                )
                cursor.execute(
                    USAGE_WRITE,
                    self.usage_row(slot, used, record=choice(records), org=org, person=choice(self.people)),
                )

    def correct(self) -> None:
        """Rows of every age grow, shrink and stay as they are."""
        for table in ("token_usage", "subscription_usage"):
            for change, part in (("input_tokens * 2 + 5", 0), ("input_tokens / 3", 1), ("input_tokens", 2)):
                self.meter.execute(
                    f"UPDATE hub.{table} SET input_tokens = {change}"
                    f" WHERE mod(extract(epoch FROM slot)::bigint / 300, 7) = {part}"
                )

    def spans(self) -> Iterator[tuple[datetime, datetime]]:
        """`since` and `until`: 1 h, 5 h, 24 h and the whole use up to now, the hours around the change of the clock,
        days that begin at a viewer's midnight, ends within an hour and at its start, before the use and after now."""
        change = datetime(2026, 10, 25, 1, 0, tzinfo=UTC)
        for back in (HOUR, 5 * HOUR, 24 * HOUR, NOW - FIRST):
            yield NOW - back, NOW
        yield change - 3 * HOUR, change + 3 * HOUR
        yield change - timedelta(hours=27), change + timedelta(hours=22)
        yield FIRST - 30 * HOUR, FIRST + timedelta(minutes=35)
        yield NOW - timedelta(hours=50, minutes=7), NOW - timedelta(minutes=20)
        yield NOW - timedelta(minutes=3), NOW + timedelta(minutes=1, microseconds=1)
        yield NOW - 26 * HOUR, NOW + 3 * HOUR

    def left(self, connection: Connection, query: Query, org: UUID | None = None) -> tuple[Gone, bool]:
        """What the bounded answer of an organization, or of the caller, leaves out and whether it says that nothing is
        missing."""
        source = usagedays.SUBSCRIPTION_USAGE if org is None else usagedays.TOKEN_USAGE
        mark: Any = connection.execute(MARK, (source.name,)).fetchone()
        missed = self.missed(connection, query, _cut(query) if mark is None else mark[0], org)
        return _gone(mark, query), not missed

    def missed(self, connection: Connection, query: Query, summed: datetime, org: UUID | None = None) -> bool:
        """Whether the span holds use before `summed` that counts in the answer of an organization, or of the caller:
        every row of the caller's records and by the caller, and of a shared one those of its workspace organizations
        (ADR-896 section 2)."""
        whose: tuple[Any, ...] = (org,)
        asked = "hub.token_usage u WHERE u.org_id = %s"
        if org is None:
            pairs = [(record, of) for record, orgs in self.listed.shared.items() for of in orgs]
            whose = list(self.listed.own), self.caller, [record for record, _of in pairs], [of for _record, of in pairs]
            asked = (
                "hub.subscription_usage u WHERE (u.credential_id = ANY(%s) OR u.user_id = %s OR EXISTS (SELECT 1"
                " FROM unnest(%s::uuid[], %s::uuid[]) AS p(id, org) WHERE p.id = u.credential_id AND p.org = u.org_id))"
            )
        found = connection.execute(
            f"SELECT EXISTS (SELECT 1 FROM {asked} AND u.slot >= %s AND u.slot < %s)",
            (*whose, query.since, min(summed, _cut(query))),
        ).fetchone()
        return found == (True,)

    def equal(
        self,
        minutes: Iterable[int] = FEW,
        spans: Iterable[tuple[datetime, datetime]] | None = None,
        now: datetime | None = None,
    ) -> bool:
        """Both answers equal their former ones for every span, with hours that begin at each of `minutes`, in every
        state, but for the hours they leave out, and say whether they lack any: the result is whether none did."""
        whole = True
        listed = list(self.spans() if spans is None else spans)
        with transaction(self.meter.hub.pool) as connection:
            for since, until in listed:
                for minute in minutes:
                    query = Query(hours.hour_of(since, minute), until, minute, now)
                    for org in (self.org, self.other_org):
                        left = self.left(connection, query, org)
                        former = _written(_org_reference(connection, org, query, left))
                        assert tokens.answer(connection, org, query) == former, query
                        whole = whole and left[1]
                    left = self.left(connection, query)
                    theirs = _me_reference(connection, self.caller, query, self.listed, left)
                    assert hours.answer(connection, self.caller, query) == theirs, query
                    whole = whole and left[1]
        return whole

    def steps(self, count: int, now: datetime = NOW) -> None:
        for source in usagedays.SOURCES:
            for _ in range(count):
                assert _step(self.meter, source, now) is True

    def late(self) -> list[int]:
        return [
            int(self.meter.rows(f"SELECT count(*) FROM hub.{table}")[0][0])
            for table in ("token_usage_late", "subscription_usage_late")
        ]


@pytest.fixture
def use(meter: Meter, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch) -> Use:
    found = Use(meter)
    monkeypatch.setattr(hours, "listed", lambda *_: found.listed)
    # no release of these subscriptions is stored; `test_hours_orders.py` holds what the check at the fetch takes away
    monkeypatch.setattr(hours, "still_shown", lambda *_: True)
    # the hub's start entered the marks of the empty tables; every test begins as the first start of the release does
    with migrated_db.admin() as admin:
        admin.execute("DELETE FROM hub.usage_day_fill")
    return found


def _context(meter: Meter, now: datetime = NOW) -> Any:
    return SimpleNamespace(pool=meter.hub.pool, clock=lambda: now)


def _step(meter: Meter, source: usagedays.Source, now: datetime = NOW) -> bool | None:
    with transaction(meter.hub.pool) as connection:
        return usagedays.step(connection, source, now)


def _enter(meter: Meter, now: datetime = NOW) -> None:
    with transaction(meter.hub.pool) as connection:
        for source in usagedays.SOURCES:
            usagedays.enter(connection, source, now)


def _all(meter: Meter, now: datetime = NOW, pause: float = 0) -> int:
    """Passes of the job until nothing is left, ``pause`` seconds between two steps; the number of steps."""
    steps = 0
    while found := jobs.sum_usage_days(_context(meter, now), sleep=lambda _seconds: time.sleep(pause)):
        steps += found
    return steps


def _total(meter: Meter, table: str) -> int:
    """The tokens of a day table for the full hour (`minute` 0)."""
    figures = " + ".join(usagedays.COLUMNS)
    return int(meter.rows(f"SELECT coalesce(sum({figures}), 0) FROM {table} WHERE minute = 0")[0][0])


# --- the answers ----------------------------------------------------------------------------------------------------


@pytest.mark.timeout(600)
def test_the_answers_equal_the_sums_of_the_five_minute_rows_at_every_moment(meter: Meter, use: Use) -> None:
    use.write(900)
    assert not use.equal(MINUTES)  # no mark: nothing is summed, so all of the span is past
    _enter(meter)
    assert not use.equal()
    use.steps(8)
    assert not use.equal()  # in the middle of the past, whose mark lies within most spans
    use.write(200)
    use.correct()
    assert min(use.late()) > 0  # late rows of summed hours, and differences below zero
    assert not use.equal(MINUTES)
    use.steps(1)  # the late rows go first
    assert not use.equal()
    _all(meter)
    assert use.equal()
    use.write(100)
    use.correct()
    # everything summed, late rows beside it; as in a request, the hours of a span after now are none that are missing
    assert use.equal(MINUTES, now=NOW)
    # three hours later: the hours that ended are summed, the slots of the running one are not
    _all(meter, NOW + 3 * HOUR)
    assert use.late() == [0, 0]
    for source in usagedays.SOURCES:
        [(_folded_from, folded_to, _fill_to)] = meter.rows(MARK, source.name)
        assert folded_to == datetime(2026, 10, 27, 12, tzinfo=UTC)
    assert use.equal(MINUTES)
    # a row older than the oldest slot of the back-fill is no late row: a bounded read says that it lacks it until the
    # job has summed the hours down to it
    meter.execute(TOKEN_WRITE, *use.token_row(FIRST - 28 * HOUR, 77))
    meter.execute(USAGE_WRITE, *use.usage_row(FIRST - 28 * HOUR, 77))
    assert not use.equal()
    assert use.equal(spans=[(FIRST, NOW)])
    assert use.late() == [0, 0]
    use.steps(1, NOW + 3 * HOUR)
    assert not use.equal()
    assert _all(meter, NOW + 3 * HOUR) > 0
    assert use.equal(MINUTES)


def test_every_category_holds_a_line_per_provider(meter: Meter, use: Use) -> None:
    """The mixed case the comparisons above rest on: both providers in every category, from the day rows and from the
    five-minute rows beside them, each line with the tokens of its own subscriptions."""
    places = {"view": 0, "workspace": 1, "other": 5}

    def write(slot: datetime) -> None:
        for place in places.values():
            for tokens_, records in ((100, use.records), (2000, use.seconds)):
                meter.execute(USAGE_WRITE, *use.usage_row(slot, tokens_ + place, record=records[place]))

    def expected(times: int) -> list[dict[str, Any]]:
        return [
            {"category": category, "provider": provider, "tokens": times * (tokens_ + places[category] + 3)}
            for category in LINES
            for provider, tokens_ in (("claude", 100), ("openai", 2000))
        ]

    def lines() -> list[dict[str, Any]]:
        query = Query(hours.hour_of(NOW - 24 * HOUR, 0), NOW, 0, NOW)
        with transaction(meter.hub.pool) as connection:
            found = hours.answer(connection, use.caller, query)["lines"]
        return [{**line, "tokens": sum(line["tokens"])} for line in found]

    write(NOW - 9 * HOUR)
    _all(meter)
    assert _total(meter, "hub.subscription_usage_org_day") == sum(line["tokens"] for line in expected(1))
    assert lines() == expected(1)
    write(NOW - timedelta(minutes=5))
    assert lines() == expected(2)
    assert use.equal()


def test_use_written_long_after_its_time_is_summed_and_read_by_no_request(
    meter: Meter, use: Use, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Devices report old use when they come back: hours long before the past the job summed, with weeks without any use
    between them. A bounded read takes none of these rows, however many there are, and says so; the job passes over the
    weeks in steps of `EMPTY` and sums the rest, and then every answer is whole."""
    use.write(100)
    _all(meter)
    assert use.equal()
    old = FIRST - timedelta(days=60)
    for slot in (old, old + HOUR, old + timedelta(days=9), old + timedelta(days=40)):
        for _ in range(20):
            meter.execute(TOKEN_WRITE, *use.token_row(slot))
            meter.execute(USAGE_WRITE, *use.usage_row(slot))
    spans = [(old, NOW), (old + timedelta(days=8), NOW), (old - HOUR, old + 4 * HOUR)]
    assert use.late() == [0, 0]
    assert not use.equal(spans=spans)
    assert use.equal()  # no such use in these spans: nothing is missing there
    query = Query(hours.hour_of(old, 0), NOW, 0, NOW)
    with transaction(meter.hub.pool) as connection:
        read = connection.execute(
            f"WITH {usagedays.BOUNDED.format(source='token_usage')} SELECT count(*) FROM r JOIN hub.token_usage u"
            " ON u.slot >= r.lo AND u.slot < r.hi",
            {"org": use.org, **usagedays.span_of(query.since, query.until, 0, NOW).params},
        ).fetchone()
        raw = connection.execute(
            "SELECT count(*) FROM hub.token_usage WHERE slot >= %s", (NOW - (usagedays.RAW_HOURS + 1) * HOUR,)
        ).fetchone()
    assert read is not None
    assert raw is not None
    assert read[0] <= raw[0] < 80
    steps = _all(meter)
    assert 0 < steps < 2 * 24 * 20, steps  # a step per hour of the gaps would be 2 * 24 * 60
    for source in usagedays.SOURCES:
        [(folded_from, _folded_to, fill_to)] = meter.rows(MARK, source.name)
        assert folded_from == fill_to == usagedays.hour_of(old)
    assert use.equal(spans=[*spans, *use.spans()])


def _bounded(meter: Meter, use: Use, org: UUID | None) -> bytes:
    """The bounded answer of an organization, or of the caller, over a span that begins before all use."""
    query = Query(hours.hour_of(FIRST - 30 * HOUR, 0), NOW, 0, NOW)
    with transaction(meter.hub.pool) as connection:
        if org is not None:
            return tokens.answer(connection, org, query)
        return _written(hours.answer(connection, use.caller, query))


def _until_summed(meter: Meter, use: Use, org: UUID | None) -> list[bytes]:
    """The same answer now, after each step of the job on its past, and once nothing is left."""
    found = [_bounded(meter, use, org)]
    source = usagedays.SUBSCRIPTION_USAGE if org is None else usagedays.TOKEN_USAGE
    while _step(meter, source):
        found.append(_bounded(meter, use, org))
    assert len(found) > 2, "the job had no past to sum"
    return found


def test_late_use_of_another_organization_changes_nothing_in_an_answer(meter: Meter, use: Use) -> None:
    """ADR-896 section 2: use a reader does not see leaves the bounded answer the same, byte for byte - when it is
    written, while the job sums down to it and after that. It lies on subscriptions the reader's organization shares
    (`one`) or that serve none of the reader's organizations (`none`), and before the past the job has summed."""
    use.write(200)
    _all(meter)
    _view, _workspace, _both, one, none, _unlisted = use.records
    before = _bounded(meter, use, None), _bounded(meter, use, use.org)
    assert [json.loads(answer)["prepared"] for answer in before] == [True, True]
    old = FIRST - 28 * HOUR
    for record in (one, none):
        meter.execute(USAGE_WRITE, *use.usage_row(old, record=record, org=use.other_org, person=use.owner))
    meter.execute(USAGE_WRITE, *use.usage_row(old, record=none, org=use.org, person=use.owner))
    meter.execute(TOKEN_WRITE, *use.token_row(old, org=use.other_org, person=use.owner))
    assert set(_until_summed(meter, use, None)) == {before[0]}
    assert set(_until_summed(meter, use, use.org)) == {before[1]}


@pytest.mark.parametrize("whose", ["organization", "caller", "record"])
def test_late_use_a_reader_sees_is_named_missing_until_it_is_summed(meter: Meter, use: Use, whose: str) -> None:
    """The other side of the same rule: late use by the reader's organization on a shared subscription, by the reader
    for another organization, and by another organization on the reader's own subscription each counts in the answer."""
    use.write(200)
    _all(meter)
    view, _workspace, _both, one, _none, _unlisted = use.records
    fields: dict[str, Any] = {
        "organization": {"record": one, "org": use.org, "person": use.owner},
        "caller": {"record": one, "org": use.other_org, "person": use.caller},
        "record": {"record": view, "org": use.other_org, "person": use.owner},
    }[whose]
    answers: list[tuple[UUID | None, dict[str, Any]]] = [(None, json.loads(_bounded(meter, use, None)))]
    meter.execute(USAGE_WRITE, *use.usage_row(FIRST - 28 * HOUR, **fields))
    if whose == "organization":  # the chart of the workspace
        answers.append((use.org, json.loads(_bounded(meter, use, use.org))))
        meter.execute(TOKEN_WRITE, *use.token_row(FIRST - 28 * HOUR, person=use.owner))
    for org, before in answers:
        *missing, whole = [json.loads(answer) for answer in _until_summed(meter, use, org)]
        assert before["prepared"] is True
        assert missing == [{**before, "prepared": False}] * len(missing)
        assert whole["prepared"] is True
        assert sum(hour["tokens"] for hour in whole["hours"]) == sum(hour["tokens"] for hour in before["hours"]) + 13


def test_the_first_start_passes_over_the_weeks_before_the_use(meter: Meter, use: Use) -> None:
    """One very old slot does not cost the start a step for each hour since."""
    meter.execute(TOKEN_WRITE, *use.token_row(NOW - timedelta(days=700)))
    meter.execute(USAGE_WRITE, *use.usage_row(NOW - timedelta(days=700)))
    meter.execute(TOKEN_WRITE, *use.token_row(NOW - HOUR))
    meter.execute(USAGE_WRITE, *use.usage_row(NOW - HOUR))
    assert jobs.start_usage_days(_context(meter)) < 2 * 200
    assert use.equal(spans=[(NOW - timedelta(days=700), NOW - timedelta(days=610)), (NOW - timedelta(days=5), NOW)])


def test_the_parameter_of_older_clients_changes_nothing(meter: Meter, use: Use) -> None:
    """SUB-HOURS-PREPARED: every answer reads a bounded number of rows and says whether it lacks hours, with `partial`
    and without it: none passes a part off as the whole. Any other value than `true` is refused."""
    use.write(200)
    _enter(meter)
    now = meter.hub.clock()
    since = NOW - timedelta(days=4)
    asked = {"since": format_time(since), "until": format_time(NOW)}
    query = Query(hours.hour_of(since, 0), NOW, 0, now)
    with transaction(meter.hub.pool) as connection:
        org = _org_reference(connection, use.org, query, use.left(connection, query, use.org))
        me = _me_reference(connection, use.caller, query, use.listed, use.left(connection, query))
        whole = _org_reference(connection, use.org, query)
    assert (org["prepared"], me["prepared"]) == (False, False)
    assert org["total"] < whole["total"]
    get = meter.scene.writer.browser.get
    for path, former in ((f"/v1/orgs/{use.org}/usage/hours", org), ("/v1/me/subscriptions/usage/hours", me)):
        for further in ({}, {"partial": "true"}):
            response = get(path, params={**asked, **further})
            assert (response.status_code, response.json()) == (200, former), further
        refused = get(path, params={**asked, "partial": "false"}, extensions={"contract": False, "one_answer": True})
        assert (refused.status_code, refused.json()["detail"]) == (400, {"pointers": ["/partial"]})


class Seen:
    """A connection that keeps the parameters of the statements `usagedays.rest` runs."""

    def __init__(self, connection: Connection) -> None:
        self.connection = connection
        self.steps: list[timedelta] = []
        self.pages: list[int] = []

    def execute(self, statement: str, params: Any = None) -> Any:
        if params and "ends" in params:
            self.steps.append(params["ends"] - params["begins"])
        if params and "last" in params:
            table = "token_usage_late" if "org" in params else "subscription_usage_late"
            read = f"SELECT count(*) FROM hub.{table} WHERE id > %(after)s AND id <= %(last)s"
            found = self.connection.execute(read, {"after": params["after"], "last": params["last"]}).fetchone()
            self.pages.append(0 if found is None else found[0])
        return self.connection.execute(statement, params)


def test_the_hours_a_late_job_left_are_all_read(meter: Meter, use: Use) -> None:
    """The job stood still for half a day, or the span ends after now, where no use is: every hour is in the answer,
    each statement reads `RAW_HOURS` at most, and once the job went on there is one statement again."""
    use.write(200)
    _all(meter)
    later = NOW + 12 * HOUR
    for hour in range(13):
        meter.execute(TOKEN_WRITE, *use.token_row(NOW + hour * HOUR))
        meter.execute(USAGE_WRITE, *use.usage_row(NOW + hour * HOUR))
    spans = [(NOW - 24 * HOUR, until) for until in (later, later + 20 * HOUR)]
    spans += [(NOW + 5 * HOUR, later), (NOW + 2 * HOUR, NOW + timedelta(hours=8, minutes=25))]

    def steps() -> list[timedelta]:
        query = Query(hours.hour_of(NOW - 24 * HOUR, 0), later, 0, later)
        with transaction(meter.hub.pool) as connection:
            seen = Seen(connection)
            reads: Any = seen
            tokens.answer(reads, use.org, query)
            hours.answer(reads, use.caller, query)
        return seen.steps

    assert use.equal(MINUTES, spans=spans, now=later)
    found = steps()
    # from 09:00, where the summed hours end, to three hours before 21:00, where the last whole hour does
    assert found == 6 * [usagedays.RAW_HOURS * HOUR]
    assert _all(meter, later) > 0
    assert use.equal(MINUTES, spans=spans, now=later)
    assert steps() == []


def test_what_the_hub_has_left_for_others_changes_no_answer(
    meter: Meter, use: Use, monkeypatch: pytest.MonkeyPatch
) -> None:
    """More late rows of another organization, on a subscription the caller does not see, than an answer's first
    statement takes: the bytes of an answer stay the same, and a later row of the asker still counts in it. The rows are
    read in pages of `LATE_PAGE`."""
    monkeypatch.setattr(usagedays, "LATE_PAGE", 60)
    slot = NOW - 3 * HOUR
    use.write(100)
    meter.execute(TOKEN_WRITE, *use.token_row(slot))
    meter.execute(USAGE_WRITE, *use.usage_row(slot))
    _all(meter)
    query = Query(hours.hour_of(FIRST, 0), NOW, 0, NOW)

    def answers() -> tuple[bytes, dict[str, Any], list[int]]:
        with transaction(meter.hub.pool) as connection:
            seen: Any = Seen(connection)
            return tokens.answer(seen, use.org, query), hours.answer(seen, use.caller, query), seen.pages

    before = answers()
    assert (before[1]["prepared"], before[2]) == (True, [])
    count = usagedays.LATE_READ + 100
    foreign: dict[str, Any] = {"org": use.other_org, "person": use.owner}
    with transaction(meter.hub.pool) as connection, connection.cursor() as cursor:
        for _ in range(count):
            cursor.execute(TOKEN_WRITE, use.token_row(slot, **foreign))
            cursor.execute(USAGE_WRITE, use.usage_row(slot, record=use.records[-1], owner=use.owner, **foreign))
    assert use.late() == [count, count]
    after = answers()
    assert after[:2] == before[:2]
    assert after[2] == [60, 40] * 2
    meter.execute(TOKEN_WRITE, *use.token_row(slot, 1000))
    meter.execute(USAGE_WRITE, *use.usage_row(slot, 1000))
    assert use.equal(MINUTES)
    grown = answers()
    assert json.loads(grown[0])["total"] == json.loads(before[0])["total"] + 1003
    assert sum(hour["tokens"] for hour in grown[1]["hours"]) == sum(h["tokens"] for h in before[1]["hours"]) + 1003


@pytest.mark.parametrize("route", ["workspace", "caller"])
def test_a_job_between_two_statements_of_an_answer_changes_nothing_in_it(
    meter: Meter, use: Use, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    """The statements of an answer read one moment (`usagedays.SNAPSHOT`): the job sums every hour and every late row
    after the first one, and nothing counts twice or not at all."""
    use.write(100)
    slot, later = NOW - 3 * HOUR, NOW + 12 * HOUR
    meter.execute(TOKEN_WRITE, *use.token_row(slot))
    meter.execute(USAGE_WRITE, *use.usage_row(slot))
    _all(meter)
    with transaction(meter.hub.pool) as connection, connection.cursor() as cursor:
        for _ in range(usagedays.LATE_READ + 10):
            cursor.execute(TOKEN_WRITE, use.token_row(slot))
            cursor.execute(USAGE_WRITE, use.usage_row(slot))
        for hour in range(13):
            cursor.execute(TOKEN_WRITE, use.token_row(NOW + hour * HOUR))
            cursor.execute(USAGE_WRITE, use.usage_row(NOW + hour * HOUR))
    query = Query(hours.hour_of(FIRST, 0), later, 0, later)
    with transaction(meter.hub.pool) as connection:
        org = _org_reference(connection, use.org, query)
        me = _me_reference(connection, use.caller, query, use.listed)
    path, former = {
        "workspace": (f"/v1/orgs/{use.org}/usage/hours", org),
        "caller": ("/v1/me/subscriptions/usage/hours", me),
    }[route]
    steps: list[int] = []

    def rest(*args: Any, _real: Any = usagedays.rest) -> Iterator[Any]:
        steps.append(_all(meter, later))
        yield from _real(*args)

    monkeypatch.setattr(usagedays, "rest", rest)
    asked = {"since": format_time(FIRST), "until": format_time(later)}
    response = meter.scene.writer.browser.get(path, params=asked)
    assert (response.status_code, response.json()) == (200, former)
    assert steps[0] > 0
    assert use.late() == [0, 0]


def test_the_hours_around_1970_lie_in_their_own_days(meter: Meter, use: Use) -> None:
    """Both sides of the time the days are counted from: a slot of 1969-12-31T23:55Z is in hour 23 of that day, and the
    slot of 1970-01-01T00:00Z is in the day before for hours that begin at :30. The answers
    equal the sums of the five-minute rows, for a figure of its own in every slot, also with late rows."""
    epoch = datetime(1970, 1, 1, tzinfo=UTC)
    now = epoch + timedelta(hours=30, minutes=20)
    slots = [epoch + place * timedelta(minutes=5) for place in range(-12 * 30, 12 * 30)]
    with transaction(meter.hub.pool) as connection, connection.cursor() as cursor:
        cursor.executemany(TOKEN_WRITE, [use.token_row(slot, place) for place, slot in enumerate(slots, 1)])
        cursor.executemany(USAGE_WRITE, [use.usage_row(slot, place) for place, slot in enumerate(slots, 1)])

    def sums() -> list[Any]:
        found: list[Any] = []
        with transaction(meter.hub.pool) as connection:
            for minute in (0, 30):
                query = Query(hours.hour_of(slots[0], minute), now, minute)
                found.append(_org_reference(connection, use.org, query))
                found.append(_me_reference(connection, use.caller, query, use.listed))
        return found

    def answers() -> list[Any]:
        found: list[Any] = []
        with transaction(meter.hub.pool) as connection:
            for minute in (0, 30):
                query = Query(hours.hour_of(slots[0], minute), now, minute)
                found.append(json.loads(tokens.answer(connection, use.org, query)))
                found.append(hours.answer(connection, use.caller, query))
        return found

    raw = sums()
    assert not use.equal((0, 30), [(slots[0], now)])
    _all(meter, now)
    for source in usagedays.SOURCES:
        [(folded_from, folded_to, _fill_to)] = meter.rows(MARK, source.name)
        assert (folded_from, folded_to) == (slots[0], epoch + 30 * HOUR)
    assert answers() == raw
    last, first = epoch - timedelta(minutes=5), epoch
    for table in DAY_TABLES:
        for minute, slot, day, column in ((0, last, last, "h23"), (0, first, first, "h0"), (30, first, last, "h23")):
            begins = hours.hour_of(slot, minute)
            stored = sum(place + 3 for place, at in enumerate(slots, 1) if begins <= at < begins + HOUR)
            found = meter.rows(f"SELECT {column} FROM {table} WHERE minute = %s AND day = %s", minute, day.date())
            assert found == [(stored,)], (table, minute, slot)
    for slot in (last, first):
        meter.execute(TOKEN_WRITE, *use.token_row(slot, 5000))
        meter.execute(USAGE_WRITE, *use.usage_row(slot, 5000))
    assert use.late() == [2, 2]
    late = answers()
    assert late == sums() != raw
    assert _all(meter, now) == 2
    assert use.late() == [0, 0]
    assert answers() == late


def _mark(meter: Meter, at: datetime, goal: datetime) -> None:
    """The marks of a job that summed no hour yet and began at `at`, with the past back to `goal` ahead of it."""
    with transaction(meter.hub.pool) as connection:
        for source in usagedays.SOURCES:
            connection.execute(usagedays.ENTER, {"source": source.name, "start": at, "goal": goal})


@pytest.mark.parametrize(
    ("first", "spans"),
    [
        # `since` and `until` in minutes from `first`, and `minute`
        (EARLIEST, ((0, 30, 0), (5, 35, 5), (0, 60, 0), (0, 310, 0), (30, 200, 30), (0, 92 * 24 * 60, 0))),
        (LAST_HOURS, ((240, None, 0), (299, None, 55), (170, None, 45), (0, None, 0), (300 - 91 * 24 * 60, None, 30))),
    ],
    ids=["earliest", "latest"],
)
def test_both_routes_at_the_ends_of_time(
    meter: Meter, use: Use, first: datetime, spans: tuple[tuple[int, int | None, int], ...]
) -> None:
    """The earliest and the latest time a request may name: both routes answer the sums of the five-minute rows but for
    the hours they leave out, before and after the hours are summed."""
    slots = [first + place * timedelta(minutes=5) for place in range(60)]
    with transaction(meter.hub.pool) as connection, connection.cursor() as cursor:
        cursor.executemany(TOKEN_WRITE, [use.token_row(slot, place) for place, slot in enumerate(slots, 1)])
        cursor.executemany(USAGE_WRITE, [use.usage_row(slot, place) for place, slot in enumerate(slots, 1)])

    def equal() -> None:
        for begin, end, minute in spans:
            since = first + timedelta(minutes=begin)
            until = LATEST if end is None else first + timedelta(minutes=end)
            query = Query(hours.hour_of(since, minute), until, minute, meter.hub.clock())
            asked = {"since": format_time(since), "until": format_time(until), "minute": str(minute)}
            with transaction(meter.hub.pool) as connection:
                assert _org_reference(connection, use.org, query)["total"] > 0, query
                org = _org_reference(connection, use.org, query, use.left(connection, query, use.org))
                me = _me_reference(connection, use.caller, query, use.listed, use.left(connection, query))
            for path, former in ((f"/v1/orgs/{use.org}/usage/hours", org), ("/v1/me/subscriptions/usage/hours", me)):
                response = meter.scene.writer.browser.get(path, params=asked)
                assert (response.status_code, response.json()) == (200, former), (path, asked)

    equal()  # no mark
    now = first + 3 * HOUR
    _mark(meter, now, first)
    use.steps(1, now)
    for source in usagedays.SOURCES:
        assert meter.rows(MARK, source.name) == [(first, now, first)]
    equal()


def test_the_last_step_of_the_past_at_the_earliest_time(meter: Meter, use: Use) -> None:
    """A step sums up to `BACK_HOURS`, also where that many hours before its mark are no time any more."""
    for slot in (EARLIEST, EARLIEST + 2 * HOUR):
        meter.execute(TOKEN_WRITE, *use.token_row(slot))
        meter.execute(USAGE_WRITE, *use.usage_row(slot))
    now = EARLIEST + 3 * HOUR
    _mark(meter, now, EARLIEST)
    for source in usagedays.SOURCES:
        assert _step(meter, source, now) is True
        assert meter.rows(MARK, source.name) == [(EARLIEST, now, EARLIEST)]
        assert _step(meter, source, now) is False
    assert [_total(meter, table) for table in DAY_TABLES] == [26] * 4


def test_a_span_without_use(meter: Meter, use: Use) -> None:
    """An empty hub: the marks meet at the hour of now, and every figure is zero."""
    _enter(meter)
    start = usagedays.hour_of(NOW)
    assert [meter.rows(MARK, source.name) for source in usagedays.SOURCES] == [[(start, start, start)]] * 2
    assert use.equal()
    assert _all(meter) == 0


def test_neither_a_new_mark_nor_a_step_waits_for_the_disk(meter: Meter, use: Use) -> None:
    """`synchronous_commit` is off for the transaction that enters a mark and for each step (ADR-1191), and on again for
    what the connection does next."""
    show = "SHOW synchronous_commit"
    for source in usagedays.SOURCES:
        with meter.hub.pool.connection() as connection:
            with connection.transaction():
                usagedays.enter(connection, source, NOW)
                assert connection.execute(show).fetchone() == ("off",)
            with connection.transaction():
                usagedays.step(connection, source, NOW + HOUR)
                assert connection.execute(show).fetchone() == ("off",)
            assert connection.execute(show).fetchone() == ("on",)


def test_the_hours_of_a_span() -> None:
    since = datetime(2026, 10, 24, 22, 45, tzinfo=UTC)
    span = usagedays.span_of(since, since + timedelta(hours=26, minutes=10), 45)
    assert (span.count, span.whole) == (27, 26)
    params = span.params
    assert (params["first_day"].isoformat(), params["last_day"].isoformat()) == ("2026-10-24", "2026-10-25")
    assert (params["shift"], params["cut"]) == (22, since + 26 * HOUR)
    line = span.line()
    span.put(line, -22, list(range(24)))  # of the first day only its last two hours
    span.put(line, 2, [100] * 24)
    span.put(line, 26, [1000] * 24)  # the hour the end cuts counts no day row
    span.put(line, 26, [7])
    assert line == [22, 23, *([100] * 24), 7]
    # less than an hour: no whole hour, so no day row counts
    short = usagedays.span_of(since, since + timedelta(minutes=5), 45)
    assert (short.count, short.whole, short.params["first_day"]) == (1, 0, short.params["last_day"])


def test_a_line_keeps_the_text_of_its_whole_days() -> None:
    """A day whose hours all lie in the span is written as it came; the days the span cuts and those a single hour is
    added to are read as numbers, a day without a row is one without use."""
    since = datetime(2026, 10, 24, 22, 45, tzinfo=UTC)
    span = usagedays.span_of(since, since + timedelta(hours=74, minutes=10), 45)
    line = usagedays.Line(span)
    assert line.written() == (",".join(["0"] * 75), 0)
    # of the first day only its last two hours; the rows of a line come in any order
    line.put((2, -22, 50), ";".join(("text of the day", ",".join(map(str, range(24))), ",".join(["7"] * 24))), 1444)
    line.add(60, 5)
    line.add(74, 9)  # the hour the end cuts counts no day row
    text, total = line.written()
    days = ["22,23", "text of the day", ",".join(["0"] * 24), ",".join(["7"] * 10 + ["12"] + ["7"] * 13), "9"]
    assert (text, total) == (",".join(days), 45 + 1000 + 168 + 5 + 9)
    other = usagedays.Line(span)
    other.add(74, 9)
    assert other.written() == (",".join(["0"] * 74 + ["9"]), 9)
    # full days alone: nothing is read as a number
    whole = usagedays.Line(usagedays.span_of(since - timedelta(hours=22), since + timedelta(hours=26), 45))
    whole.put((0, 24), "first;second", 3)
    assert whole.written() == ("first,second", 3)


# --- the writers and the job ----------------------------------------------------------------------------------------


def test_only_a_write_of_a_summed_hour_is_a_late_row(meter: Meter, use: Use) -> None:
    summed, open_ = NOW - 3 * HOUR, NOW
    rows = use.token_row(summed), use.usage_row(summed)
    meter.execute(TOKEN_WRITE, *rows[0])
    meter.execute(USAGE_WRITE, *rows[1])
    _all(meter)
    assert [_total(meter, table) for table in DAY_TABLES] == [13] * 4
    # one row per minute an hour can begin at
    assert [meter.rows(f"SELECT count(*) FROM {table}")[0][0] for table in DAY_TABLES] == [12] * 4
    meter.execute(TOKEN_WRITE, *use.token_row(open_))
    meter.execute(USAGE_WRITE, *use.usage_row(open_))
    assert use.late() == [0, 0]
    for table in ("token_usage", "subscription_usage"):
        # no token more or less: nothing late; then a difference below zero
        meter.execute(f"UPDATE hub.{table} SET requests = requests + 1")
        meter.execute(f"UPDATE hub.{table} SET input_tokens = 4 WHERE slot = %s", summed)
        assert meter.rows(f"SELECT slot, tokens FROM hub.{table}_late") == [(summed, -6)]
    assert _all(meter) == 2
    assert [_total(meter, table) for table in DAY_TABLES] == [7] * 4
    assert use.late() == [0, 0]


def test_a_push_waits_for_no_other_push(meter: Meter, use: Use) -> None:
    """Two open transactions add to the same summed hour of the same person, organization and subscription, in opposite
    orders: neither waits, and the job, which runs beside them, waits for neither."""
    slots = NOW - 5 * HOUR, NOW - 3 * HOUR
    for slot in slots:
        meter.execute(TOKEN_WRITE, *use.token_row(slot))
        meter.execute(USAGE_WRITE, *use.usage_row(slot))
    _all(meter)
    pool = meter.hub.pool
    with pool.connection() as one, one.transaction(), pool.connection() as two, two.transaction():
        for connection, order in ((one, slots), (two, slots[::-1])):
            connection.execute("SET LOCAL lock_timeout = '40ms'")
            for slot in order:
                connection.execute(TOKEN_WRITE, use.token_row(slot))
                connection.execute(USAGE_WRITE, use.usage_row(slot))
        assert _all(meter) == 0
    assert use.equal()
    assert _all(meter) == 2
    assert use.equal()


def test_an_hour_a_writer_holds_is_left_for_the_next_pass(meter: Meter, use: Use) -> None:
    """The job waits for nobody: it leaves the hours of its step when one of them is held, which an answer names
    missing, and counts the held row once when it goes on."""
    for slot in (NOW - 6 * HOUR, NOW - HOUR):
        meter.execute(TOKEN_WRITE, *use.token_row(slot))
        meter.execute(USAGE_WRITE, *use.usage_row(slot))
    _enter(meter)
    with meter.hub.pool.connection() as writer, writer.transaction():
        writer.execute(TOKEN_WRITE, use.token_row(NOW - 3 * HOUR))  # neither the first nor the last hour of the step
        writer.execute(USAGE_WRITE, use.usage_row(NOW - 3 * HOUR))
        assert [_step(meter, source) for source in usagedays.SOURCES] == [None, None]
        assert not use.equal()
        # a pass beside the requests takes the past hour by hour, up to the held one
        assert _all(meter) == 2 * 2
        assert not use.equal()
    assert _all(meter) == 2 * 4
    assert [_total(meter, table) for table in DAY_TABLES] == [39] * 4
    assert use.equal()


@pytest.mark.parametrize("ends", ["commit", "rollback"])
def test_a_write_of_the_hour_a_step_sums_counts_once(meter: Meter, use: Use, ends: str) -> None:
    """A write that comes while a step sums its hour waits for that step alone and then sees its mark: a late row after
    a commit; after a step that was cut off (a stopped hub) none, as the hour is not summed and the mark stayed."""
    slot = NOW - 3 * HOUR
    writes = (TOKEN_WRITE, use.token_row(slot)), (USAGE_WRITE, use.usage_row(slot))
    for statement, values in writes:
        meter.execute(statement, *values)
    _enter(meter)
    pool = meter.hub.pool
    for place, (source, (statement, _values)) in enumerate(zip(usagedays.SOURCES, writes, strict=True)):
        [before] = meter.rows(MARK, source.name)
        row = use.token_row(slot, 100) if place == 0 else use.usage_row(slot, 100)
        with pool.connection() as job, job.transaction():
            assert usagedays.step(job, source, NOW) is True
            [writer], failed = _beside(partial(meter.execute, statement, *row))
            _until_a_writer_waits(job)
            if ends == "rollback":
                raise psycopg.Rollback
        writer.join(10)
        assert (writer.is_alive(), failed) == (False, [])
        [after] = meter.rows(MARK, source.name)
        assert after[0] == (before[0] - 3 * HOUR if ends == "commit" else before[0])
        assert use.late()[place] == (1 if ends == "commit" else 0)
    assert use.equal() is (ends == "commit")
    _all(meter)
    assert [_total(meter, table) for table in DAY_TABLES] == [116] * 4
    assert use.equal()


def _until_a_writer_waits(connection: Connection) -> None:
    """Until another connection waits for an advisory lock; read often, so that writer's statement stays short."""
    deadline = time.monotonic() + 10
    waiting = "SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
    while connection.execute(waiting).fetchone() is None:
        assert time.monotonic() < deadline, "the writer never waited for the hour's lock"
        time.sleep(0.002)


def _beside(work: Callable[[], object], count: int = 1) -> tuple[list[threading.Thread], list[BaseException]]:
    """`work` on `count` threads that have started, and what they raised."""
    failed: list[BaseException] = []

    def run() -> None:
        try:
            work()
        except BaseException as error:  # shown by the caller, in the test's thread
            failed.append(error)

    threads = [threading.Thread(target=run) for _ in range(count)]
    for thread in threads:
        thread.start()
    return threads, failed


@pytest.mark.timeout(600)
def test_a_request_beside_the_job_reads_one_moment(meter: Meter, use: Use) -> None:
    """Nobody writes, so every answer is the one of a state between two steps, each lacking no more than the one before:
    an hour, its mark and the late rows change for a request at once."""
    use.write(300)
    _enter(meter)
    use.steps(3)
    use.write(100)
    use.correct()
    query = Query(hours.hour_of(FIRST, 45), NOW, 45)
    org_states: list[bytes] = []
    me_states: list[dict[str, Any]] = []
    with transaction(meter.hub.pool) as connection:
        for source in usagedays.SOURCES:
            [(folded_from, folded_to, goal)] = meter.rows(MARK, source.name)
            [(first,)] = meter.rows(f"SELECT min(slot) FROM hub.{source.name}")
            assert usagedays.hour_of(first) == goal
            while True:
                mark = folded_from, folded_to, goal
                of = use.org if source is usagedays.TOKEN_USAGE else None
                missed = use.missed(connection, query, folded_from, of)
                state = _gone(mark, query), not missed
                if source is usagedays.TOKEN_USAGE:
                    org_states.append(_written(_org_reference(connection, use.org, query, state)))
                else:
                    me_states.append(_me_reference(connection, use.caller, query, use.listed, state))
                if folded_from == goal:
                    break
                folded_from = max(goal, folded_from - usagedays.BESIDE_HOURS * HOUR)
    [job], failed = _beside(lambda: _all(meter, pause=0.03))
    seen: list[tuple[int, int]] = []
    while job.is_alive():
        with transaction(meter.hub.pool) as connection:
            found = tokens.answer(connection, use.org, query), hours.answer(connection, use.caller, query)
        seen.append((org_states.index(found[0]), me_states.index(found[1])))  # ValueError: the answer of no state
    job.join()
    assert failed == []
    assert len(set(seen)) > 1, "no step committed between two requests"
    assert [sorted(places) for places in zip(*seen, strict=True)] == [
        list(places) for places in zip(*seen, strict=True)
    ]
    assert use.equal()


@pytest.mark.timeout(600)
def test_two_passes_at_once_sum_every_hour_once(meter: Meter, use: Use) -> None:
    """Two hub processes run the job at the same time, from the first mark on."""
    use.write(300)
    threads, failed = _beside(lambda: _all(meter), 2)
    for thread in threads:
        thread.join(300)
    assert (any(thread.is_alive() for thread in threads), failed) == (False, [])
    _all(meter)  # what a pass left to the other one
    for source in usagedays.SOURCES:
        [(folded_from, _folded_to, fill_to)] = meter.rows(MARK, source.name)
        assert folded_from == fill_to
    assert use.equal()


def test_one_process_enters_the_marks_and_nobody_waits_for_it(
    meter: Meter, use: Use, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two hub processes start at once and one is still in the transaction of its first step: the other one enters no
    mark, waits in no statement and ends its start in time; once the first one committed it goes on with that mark."""
    use.write(50)
    monkeypatch.setattr(jobs, "DAY_START_SECONDS", 1.0)
    source = usagedays.TOKEN_USAGE
    with meter.hub.pool.connection() as one, one.transaction():
        assert usagedays.enter(one, source, NOW) is True
        with transaction(meter.hub.pool) as two:
            two.execute("SET LOCAL statement_timeout = '500ms'")
            assert usagedays.enter(two, source, NOW + HOUR) is False
        assert jobs.sum_usage_days(_context(meter), sleep=lambda _seconds: None) > 0  # the other source alone
        begun = time.monotonic()
        assert jobs.start_usage_days(_context(meter)) > 0
        assert time.monotonic() - begun < 10
        assert meter.rows(MARK, source.name) == []
        [(folded_from, _folded_to, fill_to)] = meter.rows(MARK, usagedays.SUBSCRIPTION_USAGE.name)
        assert folded_from == fill_to
    with transaction(meter.hub.pool) as two:
        assert usagedays.enter(two, source, NOW + HOUR) is True
    [(start, folded_to, _fill_to)] = meter.rows(MARK, source.name)
    assert start == folded_to == usagedays.hour_of(NOW)  # the first one's mark stands
    _all(meter)
    assert use.equal()


def test_many_processes_enter_the_marks_at_once(meter: Meter, use: Use) -> None:
    """Six at the same moment, each with a bound far below a wait for the others: one mark per source, no error."""
    use.write(50)
    gate = threading.Barrier(6)

    def begin() -> None:
        gate.wait()
        for source in usagedays.SOURCES:
            with transaction(meter.hub.pool) as connection:
                connection.execute("SET LOCAL lock_timeout = '40ms'")
                usagedays.enter(connection, source, NOW)
                time.sleep(0.2)

    threads, failed = _beside(begin, 6)
    for thread in threads:
        thread.join(30)
    assert (any(thread.is_alive() for thread in threads), failed) == (False, [])
    assert meter.rows("SELECT count(*) FROM hub.usage_day_fill") == [(2,)]
    _all(meter)
    assert use.equal()


def test_a_subscription_a_request_holds_is_left_for_the_next_pass(meter: Meter, use: Use) -> None:
    """The job does not wait for a request that changes or deletes a subscription: neither its hour nor its late rows
    move until that request ends."""
    source, slot = usagedays.SUBSCRIPTION_USAGE, NOW - HOUR
    meter.execute(USAGE_WRITE, *use.usage_row(slot))
    _enter(meter)
    for late in (0, 1):
        assert use.late() == [0, late]
        with meter.hub.pool.connection() as request, request.transaction():
            request.execute("SELECT 1 FROM hub.credential WHERE id = %s FOR UPDATE", (use.records[0],))
            assert _step(meter, source) is None
        assert use.equal() is (late == 1)  # an hour not summed is missing in a bounded answer, a late row is not
        assert _all(meter) == 1
        assert use.equal()
        meter.execute(USAGE_WRITE, *use.usage_row(slot))
    assert _total(meter, "hub.subscription_usage_org_day") == 26


def test_the_late_rows_of_a_job_that_stands_still(meter: Meter, use: Use) -> None:
    """While no pass runs, only a write of an hour that was summed before leaves a late row, one per write; the hours
    since then leave none, however long it lasts. More late rows than one step takes go in several, and more than
    `LATE_READ` of them an answer reads in further statements."""
    slot = NOW - 3 * HOUR
    meter.execute(TOKEN_WRITE, *use.token_row(slot))
    meter.execute(USAGE_WRITE, *use.usage_row(slot))
    _all(meter)
    for days in range(3):
        meter.execute(TOKEN_WRITE, *use.token_row(NOW + timedelta(days=days)))
        meter.execute(USAGE_WRITE, *use.usage_row(NOW + timedelta(days=days)))
    assert use.late() == [0, 0]
    count = 2 * usagedays.LATE_ROWS + 100
    for table, values, statement in (
        ("token_usage", use.token_row(slot, 5), TOKEN_WRITE),
        ("subscription_usage", use.usage_row(slot, 5), USAGE_WRITE),
    ):
        place = 1 if table == "token_usage" else 5  # the session of each row is a new one
        with transaction(meter.hub.pool) as connection, connection.cursor() as cursor:
            for _ in range(count):
                cursor.execute(statement, (*values[:place], UUID(new_id()), *values[place + 1 :]))
    assert use.late() == [count, count]
    assert count > usagedays.LATE_READ
    assert use.equal(MINUTES)
    for left in (count - usagedays.LATE_ROWS, 100, 0):
        use.steps(1)
        assert use.late() == [left, left]
        assert use.equal()


def test_one_hub_process_sums_at_a_time(meter: Meter, use: Use) -> None:
    use.write(50)
    _enter(meter)
    _enter(meter)  # entered once: the mark stays
    for source in usagedays.SOURCES:
        with transaction(meter.hub.pool) as other:
            assert usagedays.step(other, source, NOW) is True
            assert _step(meter, source) is None  # the mark is held: this process leaves the hours to the other one
        assert _step(meter, source) is True


def test_the_pass_before_the_hub_serves_sums_the_whole_past(
    meter: Meter, use: Use, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first pass of a hub makes no pause and knows no number of steps; every later pass ends after its steps, each
    followed by a pause."""
    use.write(50)
    monkeypatch.setattr(jobs, "DAY_STEPS", 3)
    pauses: list[float] = []
    past = [
        -(-(usagedays.hour_of(NOW) - usagedays.hour_of(first)) // (usagedays.BACK_HOURS * HOUR))
        for table in ("token_usage", "subscription_usage")
        for (first,) in meter.rows(f"SELECT min(slot) FROM hub.{table}")
    ]
    monkeypatch.setattr(jobs, "sum_usage_days", partial(jobs.sum_usage_days, sleep=pauses.append))
    run, hub = jobs.DaySums(), _context(meter)
    assert run(hub) == sum(past) > 2 * jobs.DAY_STEPS
    for source in usagedays.SOURCES:
        [(folded_from, _folded_to, fill_to)] = meter.rows(MARK, source.name)
        assert folded_from == fill_to
    assert pauses == []
    hub.clock = lambda: NOW + 5 * HOUR
    assert run(hub) == 6
    assert pauses == [jobs.DAY_PAUSE_SECONDS] * 6
    # the next start of the hub: all the hours that ended meanwhile, again without a pause
    assert run(_context(meter, NOW + 12 * HOUR)) == 18
    assert len(pauses) == 6
    [job] = [job for job in jobs.JOBS if job.name == "subscriptions.sum_usage_days"]
    assert (job.at_start, job.interval_seconds, type(job.run)) == (True, jobs.DAY_SECONDS, jobs.DaySums)


def test_the_first_pass_does_not_hold_up_the_start_for_long(
    meter: Meter, use: Use, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After `DAY_START_SECONDS` the hub serves with the newest hours of both sources summed: a bounded answer over them
    is whole, one over older hours says it lacks some, and the passes beside the requests or the next start sum what is
    left."""
    use.write(50)
    seconds = itertools.count()  # each look at the time is one second later
    with monkeypatch.context() as patch:
        patch.setattr(jobs, "time", SimpleNamespace(monotonic=lambda: next(seconds)))
        patch.setattr(jobs, "DAY_START_SECONDS", 5)
        assert jobs.start_usage_days(_context(meter)) == 4
    for source in usagedays.SOURCES:
        [(folded_from, folded_to, fill_to)] = meter.rows(MARK, source.name)
        assert folded_to - folded_from == 2 * usagedays.BACK_HOURS * HOUR
        assert folded_from > fill_to
    assert not use.equal()
    assert use.equal(spans=[(folded_to - 2 * usagedays.BACK_HOURS * HOUR, NOW)], minutes=(0,))
    use.steps(1)
    assert jobs.start_usage_days(_context(meter)) > 2
    for source in usagedays.SOURCES:
        [(folded_from, _folded_to, fill_to)] = meter.rows(MARK, source.name)
        assert folded_from == fill_to
    assert use.equal()
    assert _all(meter) == 0


HELD: dict[str, Callable[[Use], tuple[str, tuple[Any, ...]]]] = {
    "mark": lambda _use: ("SELECT 1 FROM hub.usage_day_fill WHERE source = 'subscription_usage' FOR UPDATE", ()),
    "hour": lambda use: (USAGE_WRITE, use.usage_row(NOW - 9 * HOUR)),
    "subscription": lambda use: ("SELECT 1 FROM hub.credential WHERE id = %s FOR UPDATE", (use.records[0],)),
}


@pytest.mark.parametrize("held", HELD)
def test_the_first_pass_waits_for_what_is_held(meter: Meter, use: Use, held: str) -> None:
    """A lock of a moment costs the start no source: it sums the other one meanwhile, tries again after a pause and ends
    with the whole past summed."""
    use.write(100)
    meter.execute(USAGE_WRITE, *use.usage_row(NOW - 9 * HOUR))
    _enter(meter)
    pauses: list[float] = []
    with ExitStack() as holder:
        connection = holder.enter_context(meter.hub.pool.connection())
        holder.enter_context(connection.transaction())
        connection.execute(*HELD[held](use))

        def release(seconds: float) -> None:
            pauses.append(seconds)
            holder.close()

        jobs.start_usage_days(_context(meter), sleep=release)
    assert pauses == [jobs.DAY_HELD_SECONDS]
    for source in usagedays.SOURCES:
        [(folded_from, _folded_to, fill_to)] = meter.rows(MARK, source.name)
        assert folded_from == fill_to
    assert use.equal()


@pytest.mark.parametrize("held", HELD)
def test_what_stays_held_over_the_start_is_summed_beside_the_requests(
    meter: Meter, use: Use, monkeypatch: pytest.MonkeyPatch, held: str
) -> None:
    """The start ends in time with the other source summed. Until the lock goes, the bounded answers say that they lack
    hours and hold the others; the next pass then sums them."""
    use.write(100)
    meter.execute(USAGE_WRITE, *use.usage_row(NOW - 9 * HOUR))
    _enter(meter)
    monkeypatch.setattr(jobs, "DAY_START_SECONDS", 2.0)
    run, hub = jobs.DaySums(), _context(meter)
    with meter.hub.pool.connection() as connection, connection.transaction():
        connection.execute(*HELD[held](use))
        run(hub)
        [(folded_from, _folded_to, fill_to)] = meter.rows(MARK, "token_usage")
        assert folded_from == fill_to
        [(folded_from, _folded_to, fill_to)] = meter.rows(MARK, "subscription_usage")
        assert folded_from > fill_to
        assert not use.equal()
        run(hub)  # a pass beside the requests waits for nobody either
        assert not use.equal()
    assert run(hub) > 0
    _all(meter)
    assert use.equal()


def test_a_restore_takes_no_lock_per_hour(meter: Meter, use: Use) -> None:
    """A restore writes every row in one transaction (`agent_hub.restoring`): it takes no lock per hour and leaves no
    late row, as no hour is summed."""
    for restoring, held in (("off", 2), ("on", 0)):
        with meter.hub.pool.connection() as connection, connection.transaction():
            connection.execute("SELECT set_config('agent_hub.restoring', %s, true)", (restoring,))
            connection.execute(TOKEN_WRITE, use.token_row(NOW))
            connection.execute(USAGE_WRITE, use.usage_row(NOW))
            row = connection.execute(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid() AND classid IN"
                " (hashtext('hub.usage_day.token_usage')::bigint & 4294967295,"
                " hashtext('hub.usage_day.subscription_usage')::bigint & 4294967295)"
            ).fetchone()
            assert row == (held,)
    assert use.late() == [0, 0]


# --- the removals ---------------------------------------------------------------------------------------------------


def test_the_sums_and_the_late_rows_go_with_their_subscription(meter: Meter, use: Use) -> None:
    use.write(200)
    _all(meter)
    use.write(50)
    record = use.records[2]
    meter.execute("DELETE FROM hub.credential WHERE id = %s", record)
    for table in ("subscription_usage_org_day", "subscription_usage_person_day", "subscription_usage_late"):
        assert meter.rows(f"SELECT 1 FROM hub.{table} WHERE credential_id = %s", record) == []
    assert use.equal()
    _all(meter)
    assert use.equal()


def test_a_withdrawn_registration_without_use_waits_for_no_step(meter: Meter, use: Use) -> None:
    """`USER_ROWS`: only a user with five-minute rows waits for the step that holds the mark now."""
    meter.execute(USAGE_WRITE, *use.usage_row(NOW))
    _enter(meter)
    statements = [statement for statement in USER_ROWS if "hub.usage_day_fill" in statement]
    assert len(statements) == 2
    with transaction(meter.hub.pool) as job:
        assert usagedays.step(job, usagedays.SUBSCRIPTION_USAGE, NOW + HOUR) is True
        with transaction(meter.hub.pool) as connection:
            connection.execute("SET LOCAL lock_timeout = '40ms'")
            for statement in statements:
                connection.execute(statement, {"user": UUID(new_id())})
            with pytest.raises(psycopg.errors.LockNotAvailable), connection.transaction():
                connection.execute(statements[0], {"user": use.caller})


def test_a_withdrawn_registration_leaves_the_use_of_another_owner(meter: Meter, use: Use) -> None:
    """`USER_ROWS`: a subscription that moved to an organization has five-minute rows of both owners. The person's go
    from the sums as well, in the hours that are summed and in those that are not; the organization's stay."""
    record = use.records[0]
    meter.execute("UPDATE hub.credential SET owner_id = %s WHERE id = %s", use.org, record)
    for slot in (NOW - 9 * HOUR, NOW - 2 * HOUR, NOW):
        meter.execute(USAGE_WRITE, *use.usage_row(slot, 100))
        meter.execute(USAGE_WRITE, *use.usage_row(slot, 7, owner=use.org))
        # the person's own subscription, which goes with its rows, sums and late rows
        meter.execute(USAGE_WRITE, *use.usage_row(slot, 1000, record=use.records[1]))
    _enter(meter)
    assert _step(meter, usagedays.SUBSCRIPTION_USAGE) is True  # the last six hours: the first slot is not summed
    with transaction(meter.hub.pool) as connection:
        for statement in USER_ROWS:
            if "subscription_usage" in statement or "FROM hub.credential " in statement:
                connection.execute(statement, {"user": use.caller})
    assert not use.equal()  # the first slot's hour is not summed
    _all(meter)
    assert _total(meter, "hub.subscription_usage_org_day") == _total(meter, "hub.subscription_usage_person_day") == 20
    assert use.equal()
