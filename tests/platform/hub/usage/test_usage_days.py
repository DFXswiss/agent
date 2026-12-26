"""U-HUB-usage (ADR-2880, ADR-1191): the token use per hour in one row per day (`agent_hub.subscriptions.usagedays`),
from which `GET /v1/orgs/{org}/usage/hours` and `GET /v1/me/subscriptions/usage/hours` read a span. The answers equal,
value for value, the sums of the five-minute rows they were read from before (`_org_reference`, `_me_reference`: the
former statements and their answers, kept here) - before, during and after the back-fill, for every minute an hour can
begin at, with late rows and corrections -; a push waits for no other push and for no sum, and the job for no push."""

from __future__ import annotations

import random
import secrets
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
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
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.usage.support import Meter

Connection = psycopg.Connection[Any]
NOW = datetime(2026, 10, 27, 9, 20, tzinfo=UTC)
FIRST = datetime(2026, 10, 21, 22, 0, tzinfo=UTC)
"""The first slot of the random use: the span to `NOW` holds the end of summer time (2026-10-25T01:00Z), so a viewer's
midnight lies at 22:00 UTC before it and at 23:00 UTC after it."""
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
SPAN = "u.slot >= %(since)s AND u.slot < %(until)s"
ORG_RAW = (
    f"SELECT {HOUR_OF} AS hour, u.user_id, u.access, sum({SUM}) FROM hub.token_usage u WHERE u.org_id = %(org)s"
    f" AND {SPAN} GROUP BY 1, 2, 3"
)
ME_RAW = (
    "SELECT hour, line, sum(tokens) FROM ("
    f" SELECT {HOUR_OF} AS hour,"
    " CASE WHEN u.credential_id = ANY(%(view)s::uuid[]) THEN 'view' ELSE 'workspace' END AS line,"
    f" {SUM} AS tokens FROM hub.subscription_usage u WHERE u.credential_id = ANY(%(own)s::uuid[]) AND {SPAN}"
    " UNION ALL"
    f" SELECT {HOUR_OF}, 'workspace', {SUM} FROM hub.subscription_usage u"
    f" WHERE u.credential_id = ANY(%(shared)s::uuid[]) AND {SPAN} AND (u.user_id = %(caller)s OR EXISTS ("
    " SELECT 1 FROM unnest(%(seen_ids)s::uuid[], %(seen_orgs)s::uuid[]) AS seen(id, org)"
    " WHERE seen.id = u.credential_id AND seen.org = u.org_id))"
    " UNION ALL"
    f" SELECT {HOUR_OF}, 'other', {SUM} FROM hub.subscription_usage u"
    f" WHERE u.user_id = %(caller)s AND {SPAN} AND NOT u.credential_id = ANY(%(listed)s::uuid[])"
    ") AS used GROUP BY hour, line"
)


def _count(query: Query) -> int:
    return -(-(query.until - query.since) // HOUR)


def _rest(lines: list[dict[str, Any]], count: int) -> dict[str, Any] | None:
    if len(lines) <= tokens.SERIES:
        return None
    beyond = lines[tokens.SERIES - 1 :]
    return {
        "count": len(beyond),
        "total": sum(line["total"] for line in beyond),
        "tokens": [sum(line["tokens"][index] for line in beyond) for index in range(count)],
    }


def _org_reference(connection: Connection, org: UUID, query: Query) -> dict[str, Any]:
    params = {"org": org, "since": query.since, "until": query.until}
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
    }


def _me_reference(connection: Connection, caller: UUID, query: Query, listed: hours.Listed) -> dict[str, Any]:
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
    }
    used: dict[str, dict[int, int]] = {}
    for hour, line, value in connection.execute(ME_RAW, params).fetchall():
        used.setdefault(line, {})[hour] = int(value)
    categories = listed.categories() + (["other"] if any(used.get("other", {}).values()) else [])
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
                "provider": "claude",
                "tokens": [used.get(category, {}).get(index, 0) for index in range(count)],
            }
            for category in categories
        ],
    }


# --- the scene ------------------------------------------------------------------------------------------------------


class Use:
    """Six people of two organizations on six subscriptions: the caller's own (one "view only", one of the workspace),
    one shared with the caller by both organizations, one by one of them and one by none, and one the page does not
    list."""

    def __init__(self, meter: Meter) -> None:
        self.meter = meter
        self.random = random.Random(2880)
        self.caller = UUID(meter.scene.writer.id)
        self.owner = UUID(meter.scene.reader.id)
        self.people = [self.caller, self.owner, *(UUID(new_id()) for _ in range(4))]
        self.org, self.other_org = UUID(meter.desk.org), UUID(new_id())
        self.records = [self._record(self.caller), self._record(self.caller), *self._others()]
        view, workspace, both, one, none, self.unlisted = self.records
        self.listed = hours.Listed(
            {view: hours.VIEW, workspace: hours.WORKSPACE},
            {both: [str(self.org), str(self.other_org)], one: [str(self.org)], none: []},
        )

    def _others(self) -> list[UUID]:
        return [self._record(self.owner) for _ in range(4)]

    def _record(self, owner: UUID) -> UUID:
        record = UUID(new_id())
        self.meter.execute(
            "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
            " created_at, is_primary) VALUES (%s, %s, 'claude_subscription', 1, 1, 'h', %s, %s, now(), now(), false)",
            record,
            owner,
            secrets.token_bytes(32),
            secrets.token_bytes(64),
        )
        return record

    def token_row(self, slot: datetime, tokens_: int = 10, **fields: Any) -> tuple[Any, ...]:
        row = {"session": UUID(new_id()), "org": self.org, "person": self.caller, "access": "pool", **fields}
        return slot, row["session"], row["org"], row["person"], row["access"], tokens_, 0

    def usage_row(self, slot: datetime, tokens_: int = 10, **fields: Any) -> tuple[Any, ...]:
        row = {"record": self.records[0], "owner": self.caller, "org": self.org, "person": self.caller, **fields}
        return slot, row["record"], row["owner"], row["org"], row["person"], UUID(new_id()), tokens_, 0

    def write(self, count: int) -> None:
        """`count` random rows of each source; every tenth holds no input and output."""
        choice, slots = self.random.choice, range(SLOTS)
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
                    self.usage_row(slot, used, record=choice(self.records), org=org, person=choice(self.people)),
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

    def equal(self, minutes: Iterable[int] = FEW) -> None:
        """Both answers equal their former ones for every span, with hours that begin at each of `minutes`."""
        with transaction(self.meter.hub.pool) as connection:
            for since, until in self.spans():
                for minute in minutes:
                    query = Query(hours.hour_of(since, minute), until, minute)
                    for org in (self.org, self.other_org):
                        assert tokens.answer(connection, org, query) == _org_reference(connection, org, query), query
                    found = hours.answer(connection, self.caller, query)
                    assert found == _me_reference(connection, self.caller, query, self.listed), query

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
def use(meter: Meter, monkeypatch: pytest.MonkeyPatch) -> Use:
    found = Use(meter)
    monkeypatch.setattr(hours, "listed", lambda *_: found.listed)
    # the job is none of the start: no hour is summed yet
    assert meter.rows("SELECT * FROM hub.usage_day_fill") == []
    return found


def _context(meter: Meter, now: datetime = NOW) -> Any:
    return SimpleNamespace(pool=meter.hub.pool, clock=lambda: now)


def _step(meter: Meter, source: usagedays.Source, now: datetime = NOW) -> bool:
    with transaction(meter.hub.pool) as connection:
        return usagedays.step(connection, source, now)


def _enter(meter: Meter, now: datetime = NOW) -> None:
    with transaction(meter.hub.pool) as connection:
        for source in usagedays.SOURCES:
            usagedays.enter(connection, source, now)


def _all(meter: Meter, now: datetime = NOW) -> int:
    """Passes of the job until nothing is left; the number of steps."""
    pauses: list[float] = []
    while jobs.sum_usage_days(_context(meter, now), sleep=pauses.append):
        pass
    assert set(pauses) <= {jobs.DAY_PAUSE_SECONDS}
    return len(pauses)


def _total(meter: Meter, table: str) -> int:
    """The tokens of a day table for the full hour (`minute` 0)."""
    figures = " + ".join(usagedays.COLUMNS)
    return int(meter.rows(f"SELECT coalesce(sum({figures}), 0) FROM {table} WHERE minute = 0")[0][0])


# --- the answers ----------------------------------------------------------------------------------------------------


@pytest.mark.timeout(600)
def test_the_answers_equal_the_sums_of_the_five_minute_rows_at_every_moment(meter: Meter, use: Use) -> None:
    use.write(900)
    use.equal(MINUTES)  # no mark: everything from the five-minute rows
    _enter(meter)
    use.equal()
    use.steps(40)
    use.equal()  # in the middle of the past, whose mark lies within most spans
    use.write(200)
    use.correct()
    assert min(use.late()) > 0  # late rows of summed hours, and differences below zero
    use.equal(MINUTES)
    use.steps(1)  # the late rows go first
    use.equal()
    _all(meter)
    use.equal()
    use.write(100)
    use.correct()
    use.equal(MINUTES)  # everything summed, late rows beside it
    # three hours later: the hours that ended are summed, the slots of the running one are not
    _all(meter, NOW + 3 * HOUR)
    assert use.late() == [0, 0]
    for source in usagedays.SOURCES:
        [(_folded_from, folded_to, _fill_to)] = meter.rows(MARK, source.name)
        assert folded_to == datetime(2026, 10, 27, 12, tzinfo=UTC)
    use.equal(MINUTES)
    # a row older than the oldest slot of the back-fill is read from the five-minute rows
    meter.execute(TOKEN_WRITE, *use.token_row(FIRST - 28 * HOUR, 77))
    meter.execute(USAGE_WRITE, *use.usage_row(FIRST - 28 * HOUR, 77))
    use.equal()
    assert use.late() == [0, 0]


def test_a_span_without_use(meter: Meter, use: Use) -> None:
    """An empty hub: the marks meet at the hour of now, and every figure is zero."""
    _enter(meter)
    start = usagedays.hour_of(NOW)
    assert [meter.rows(MARK, source.name) for source in usagedays.SOURCES] == [[(start, start, start)]] * 2
    use.equal()
    assert _all(meter) == 0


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
            connection.execute("SET LOCAL lock_timeout = '200ms'")
            for slot in order:
                connection.execute(TOKEN_WRITE, use.token_row(slot))
                connection.execute(USAGE_WRITE, use.usage_row(slot))
        assert _all(meter) == 0
    use.equal()
    assert _all(meter) == 2
    use.equal()


def test_an_hour_a_writer_holds_is_left_for_the_next_pass(meter: Meter, use: Use) -> None:
    """The job waits for nobody: it leaves the held hour, which requests read from the five-minute rows, and counts the
    held row once when it goes on."""
    for slot in (NOW - 6 * HOUR, NOW - HOUR):
        meter.execute(TOKEN_WRITE, *use.token_row(slot))
        meter.execute(USAGE_WRITE, *use.usage_row(slot))
    with meter.hub.pool.connection() as writer, writer.transaction():
        writer.execute(TOKEN_WRITE, use.token_row(NOW - HOUR))
        writer.execute(USAGE_WRITE, use.usage_row(NOW - HOUR))
        assert _all(meter) == 0
        use.equal()
    assert _all(meter) == 12
    assert [_total(meter, table) for table in DAY_TABLES] == [39] * 4
    use.equal()


def test_one_hub_process_sums_at_a_time(meter: Meter, use: Use) -> None:
    use.write(50)
    _enter(meter)
    _enter(meter)  # entered once: the mark stays
    for source in usagedays.SOURCES:
        with transaction(meter.hub.pool) as other:
            assert usagedays.step(other, source, NOW) is True
            assert _step(meter, source) is False  # the mark is held: this process leaves the hours to the other one
        assert _step(meter, source) is True


def test_a_pass_ends_after_its_steps(meter: Meter, use: Use, monkeypatch: pytest.MonkeyPatch) -> None:
    use.write(50)
    monkeypatch.setattr(jobs, "DAY_STEPS", 3)
    pauses: list[float] = []
    assert jobs.sum_usage_days(_context(meter), sleep=pauses.append) == 6
    assert pauses == [jobs.DAY_PAUSE_SECONDS] * 6
    [job] = [job for job in jobs.JOBS if job.name == "subscriptions.sum_usage_days"]
    assert (job.at_start, job.run) == (False, jobs.sum_usage_days)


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
    use.equal()
    _all(meter)
    use.equal()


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
    for _ in range(3):
        assert _step(meter, usagedays.SUBSCRIPTION_USAGE) is True
    with transaction(meter.hub.pool) as connection:
        for statement in USER_ROWS:
            if "subscription_usage" in statement or "FROM hub.credential " in statement:
                connection.execute(statement, {"user": use.caller})
    use.equal()
    _all(meter)
    assert _total(meter, "hub.subscription_usage_org_day") == _total(meter, "hub.subscription_usage_person_day") == 20
    use.equal()
