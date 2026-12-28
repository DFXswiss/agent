"""U-HUB-usage (ADR-103 section 6, ADR-1191): the token use of a subscription per UTC hour
(`hub.subscription_usage_hour`), from which `shared` of `GET /v1/me/subscriptions` sums a running week and
`GET /v1/me/subscriptions/usage` its spans. The trigger adds every write of the five-minute rows, also one of the
previous hub code; the back-fill sums the hours stored before it, one per transaction, and never waits for a writer;
the answer is the same before, during and after it."""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.auth.jobs import USER_ROWS
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.subscriptions import jobs, usagehours
from agent_hub.subscriptions.outbox import slot_of
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import Actor, new_id
from tests.platform.hub.usage.support import Meter
from tests.platform.hub.usage.test_subscription_shared import _shared
from tests.platform.hub.usage.test_subscription_usage import _record, _usage, _use

Json = dict[str, Any]
SUMS = "sum(requests), sum(input_tokens), sum(output_tokens), sum(cache_read_tokens), sum(cache_write_tokens)"
RAW = (
    "SELECT credential_id::text, date_trunc('hour', slot, 'UTC'), user_id::text, session_id::text, max(slot),"
    f" {SUMS} FROM hub.subscription_usage WHERE slot >= %s GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4"
)
HOURS = (
    "SELECT credential_id::text, hour, user_id::text, session_id::text, last_slot, requests, input_tokens,"
    " output_tokens, cache_read_tokens, cache_write_tokens FROM hub.subscription_usage_hour WHERE hour >= %s"
    " ORDER BY 1, 2, 3, 4"
)
# the statement of every hub version so far (`agent_hub.subscriptions.outbox`): it knows no hours
WRITE = (
    "INSERT INTO hub.subscription_usage (credential_id, owner_id, user_id, org_id, session_id, slot, requests,"
    " input_tokens, output_tokens, cache_read_tokens, cache_write_tokens)"
    " VALUES (%s, %s, %s, %s, %s, %s, 1, %s, 2, 3, 4) ON CONFLICT (credential_id, slot, user_id, session_id)"
    " DO UPDATE SET requests = hub.subscription_usage.requests + 1,"
    " input_tokens = hub.subscription_usage.input_tokens + EXCLUDED.input_tokens"
)
IN_SPAN = (
    f"SELECT user_id::text, count(DISTINCT session_id), {SUMS} FROM hub.subscription_usage"
    " WHERE credential_id = %s AND slot >= %s AND slot < %s GROUP BY 1 ORDER BY 1"
)
MARK = "SELECT filled_from, filled_to FROM hub.subscription_usage_hour_fill"


class Used:
    """A subscription of `reader` both people use through the organization, one session each."""

    def __init__(self, meter: Meter) -> None:
        self.meter, self.writer, self.reader = meter, meter.scene.writer, meter.scene.reader
        self.record = _record(meter, self.reader, primary=False)
        _use(meter, self.record, self.reader, orgs=[meter.desk.org])
        self.sessions = {self.writer.id: meter.session("subscription")[1], self.reader.id: new_id()}

    def values(self, person: Actor, hours_ago: float, tokens: int) -> tuple[Any, ...]:
        slot = slot_of(self.meter.hub.clock() - timedelta(hours=hours_ago))
        return self.record, self.reader.id, person.id, self.meter.desk.org, self.sessions[person.id], slot, tokens

    def write(self, person: Actor, hours_ago: float, tokens: int) -> None:
        self.meter.execute(WRITE, *self.values(person, hours_ago, tokens))

    def history(self) -> None:
        """A week of use of both people, stored before the trigger existed: no hour of it is summed."""
        for index in range(30):
            self.write(self.writer if index % 3 else self.reader, index * 5.3 + 0.1, 10 + index)
        self.meter.execute("DELETE FROM hub.subscription_usage_hour")

    def answer(self) -> list[tuple[Any, ...]]:
        """What the page shows of the use: per person the figures of both spans and the tasks."""
        found = []
        for person in (self.writer, self.reader):
            for row in _shared(person):
                mine: Json = row["mine"]
                # a span without a reading starts with the request, so only its figures are compared
                spans = [{k: v for k, v in mine[name].items() if k not in ("since", "until")} for name in sorted(mine)]
                found.append((person.id, spans, row["tasks"], row["tasks_truncated"]))
        return found

    def equal(self, since: datetime) -> bool:
        return self.meter.rows(RAW, since) == self.meter.rows(HOURS, since)


@pytest.fixture
def used(meter: Meter, migrated_db: HubDatabase) -> Used:
    """The hub before the first start of the release with the hours: the test hub's own start ran the back-fill on empty
    tables already (`at_start`), so its mark goes and no hour counts as summed. The hub never deletes the mark and
    has no right to, so the superuser does."""
    with migrated_db.admin() as connection:
        connection.execute("DELETE FROM hub.subscription_usage_hour_fill")
    return Used(meter)


def _context(meter: Meter) -> Any:
    return SimpleNamespace(pool=meter.hub.pool, clock=meter.hub.clock)


def _step(meter: Meter) -> bool:
    with transaction(meter.hub.pool) as connection:
        return usagehours.fill(connection)


def _enter(meter: Meter) -> bool:
    with transaction(meter.hub.pool) as connection:
        return usagehours.enter(connection, meter.hub.clock())


EVER = datetime.fromisoformat("2000-01-01T00:00:00+00:00")


def test_every_write_is_added_to_its_hour(meter: Meter, used: Used) -> None:
    """An insert, the update of a slot (only its difference) and a second slot of the hour, per person and session; the
    sums go with their record."""
    for person, ago, tokens in ((used.writer, 2, 5), (used.writer, 2, 7), (used.reader, 2, 11), (used.writer, 30, 13)):
        used.write(person, ago, tokens)
    assert used.equal(EVER)
    assert sum(row[6] for row in meter.rows(HOURS, EVER)) == 36
    assert len(meter.rows(HOURS, EVER)) == 3
    meter.execute("DELETE FROM hub.credential WHERE id = %s", used.record)
    assert meter.rows(HOURS, EVER) == []


def test_the_answer_is_the_same_before_during_and_after_the_back_fill(meter: Meter, used: Used) -> None:
    used.history()
    before = used.answer()
    assert before[0][1][1]["tokens"] > 0  # the week of the writer
    assert _enter(meter) is True
    assert _enter(meter) is True  # entered once: the mark stays
    [(start, end)] = meter.rows(MARK)
    assert (start - end, start) == (usagehours.SPAN, usagehours.whole_from(meter.hub.clock()))
    for _ in range(40):
        assert _step(meter) is True
    assert meter.rows(MARK) == [(start - timedelta(hours=40), end)]
    assert used.answer() == before
    # a late row of an hour that is not summed yet, and one of an hour that is: each counts once
    used.write(used.writer, 100, 1000)
    used.write(used.writer, 10, 2000)
    during = used.answer()
    assert during != before
    assert jobs.fill_usage_hours(_context(meter)) == 8 * 24 - 40
    assert meter.rows(MARK) == [(end, end)]
    assert used.equal(end)
    assert used.answer() == during
    # nothing is left: a further pass reads its row alone, and every later write is the trigger's
    assert jobs.fill_usage_hours(_context(meter)) == 0
    assert (_enter(meter), _step(meter)) == (False, False)
    used.write(used.reader, 0, 500)
    assert used.equal(end)


def test_a_span_of_the_usage_route_equals_its_five_minute_rows(meter: Meter, used: Used) -> None:
    """`GET /v1/me/subscriptions/usage` with `period=range`: every person's figures are those of the five-minute rows
    before, during and after the back-fill, wherever the mark and the hours lie in the span."""
    now = meter.hub.clock()
    hour = usagehours.hour_of(now) - timedelta(hours=3)
    # one hour with a row before, two in and one after the span inside it, the last at the excluded end
    for minute, person in ((5, used.writer), (10, used.reader), (20, used.writer), (40, used.writer)):
        meter.execute(WRITE, *used.values(person, 0, 0)[:5], hour + timedelta(minutes=minute), 100 + minute)
    used.history()
    spans = {
        "the mark of 40 hours inside": (now - timedelta(hours=100), now),
        "all before that mark": (now - timedelta(hours=120), now - timedelta(hours=60)),
        "ends in the middle of a past hour": (hour - timedelta(hours=30), hour + timedelta(minutes=20)),
        "within one hour": (hour + timedelta(minutes=10), hour + timedelta(minutes=40)),
        "whole hours": (hour - timedelta(hours=20), hour),
    }

    def check() -> None:
        for name, (since, until) in spans.items():
            asked = f"period=range&since={format_time(since)}&until={format_time(until)}"
            [entry] = _usage(used.reader, asked)["subscriptions"]
            found = sorted(
                (person["user_id"], person["sessions"], *(person[count] for count in usagehours.COUNTS))
                for person in entry["people"]
            )
            wanted = meter.rows(IN_SPAN, used.record, slot_of(since), until)
            assert found == wanted, name
            assert [row[0] for row in found] == sorted((used.writer.id, used.reader.id)), name

    check()
    assert _enter(meter) is True
    for _ in range(40):
        assert _step(meter) is True
    check()
    assert jobs.fill_usage_hours(_context(meter)) == 8 * 24 - 40
    check()


def test_the_back_fill_sums_the_subscriptions_that_serve_sessions_alone(
    meter: Meter, used: Used, migrated_db: HubDatabase
) -> None:
    """The one writer of the five-minute rows (`subscriptions.outbox`) stores them for the subscriptions that serve
    sessions alone (`shared.SERVING_KIND`), so the back-fill looks up no other kind; every such record is summed, of
    either program, also one nobody shares."""
    used.history()
    alone, second, other = (_record(meter, used.writer, primary=False) for _ in range(3))
    for record, tokens in ((alone, 21), (second, 23), (other, 22)):
        values = (record, used.writer.id, used.writer.id, *used.values(used.writer, 3, tokens)[3:])
        meter.execute(WRITE, *values)
    meter.execute("DELETE FROM hub.subscription_usage_hour")
    # a row of another kind, which no hub writes: the superuser makes one
    with migrated_db.admin() as connection:
        for record, kind in ((second, "openai_subscription"), (other, "openai_api_key")):
            connection.execute(
                "UPDATE hub.credential SET kind = %(kind)s, is_primary = true,"
                " address = CASE WHEN %(kind)s = 'openai_subscription' THEN address END,"
                " address_epoch = CASE WHEN %(kind)s = 'openai_subscription' THEN address_epoch END WHERE id = %(id)s",
                {"kind": kind, "id": record},
            )
    assert jobs.fill_usage_hours(_context(meter)) == 8 * 24
    summed = {row[0]: row[6] for row in meter.rows(HOURS, EVER)}
    assert (set(summed), summed[alone], summed[second]) == ({used.record, alone, second}, 21, 23)


def test_an_hour_a_writer_holds_is_left_for_the_next_pass(meter: Meter, used: Used) -> None:
    """The back-fill waits for nobody: it ends its pass at the held hour, whose requests read the five-minute rows, and
    counts the held row once when it goes on."""
    used.history()
    hour = usagehours.hour_of(meter.hub.clock())
    with meter.hub.pool.connection() as writer, writer.transaction():
        writer.execute(WRITE, used.values(used.writer, 0, 9))
        assert jobs.fill_usage_hours(_context(meter)) == 0
        assert meter.rows(MARK)[0][0] == hour + usagehours.HOUR
    during = used.answer()
    assert jobs.fill_usage_hours(_context(meter)) == 8 * 24
    assert used.equal(meter.rows(MARK)[0][1])
    assert used.answer() == during


def test_one_hub_process_sums_at_a_time(meter: Meter, used: Used) -> None:
    assert _enter(meter) is True
    with transaction(meter.hub.pool) as other:
        assert usagehours.fill(other) is True
        assert _step(meter) is False  # the mark is held: this process leaves the hours to the other one
    assert _step(meter) is True


def test_the_back_fill_commits_without_waiting_for_the_disk_and_only_itself(meter: Meter, used: Used) -> None:
    """`synchronous_commit` is off for the transaction that enters the mark and for each that moves it (ADR-1191); the
    connection has it on again afterwards."""
    show = "SHOW synchronous_commit"
    steps = (lambda connection: usagehours.enter(connection, meter.hub.clock()), usagehours.fill)
    with meter.hub.pool.connection() as connection:
        for step in steps:
            with connection.transaction():
                assert step(connection) is True
                assert connection.execute(show).fetchone() == ("off",)
            with connection.transaction():
                assert connection.execute(show).fetchone() == ("on",)


def test_a_restore_fills_the_hours_without_their_locks(meter: Meter, used: Used) -> None:
    """A restore writes every row in one transaction (`agent_hub.restoring`): it takes no lock per hour."""
    count = "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid() AND classid = %s"
    [(key,)] = meter.rows("SELECT hashtext('hub.subscription_usage_hour')::bigint & 4294967295")
    for restoring, held in (("off", 1), ("on", 0)):
        with meter.hub.pool.connection() as connection, connection.transaction():
            connection.execute("SELECT set_config('agent_hub.restoring', %s, true)", (restoring,))
            connection.execute(WRITE, used.values(used.writer, 3, 1))
            row = connection.execute(count, (key,)).fetchone()
            assert row is not None
            assert row[0] == held
    assert used.equal(EVER)


def test_a_withdrawn_registration_leaves_no_hour(meter: Meter, used: Used) -> None:
    """`USER_ROWS`: the hours of the use of the person's records go with the five-minute rows they sum."""
    used.write(used.writer, 2, 5)
    _withdraw(meter, used)
    assert meter.rows(HOURS, EVER) == meter.rows(RAW, EVER) == []


@pytest.mark.parametrize("own_minutes", [(0, 5), (50, 55)])
def test_a_withdrawn_registration_keeps_the_use_of_another_owner(
    meter: Meter, used: Used, own_minutes: tuple[int, int]
) -> None:
    """A subscription that moved to an organization within an hour has five-minute rows of both owners in it: only the
    person's go, the hour keeps the sum and the newest slot of the organization's, whichever came first."""
    hour = usagehours.hour_of(meter.hub.clock()) - timedelta(hours=3)
    values = used.values(used.writer, 3, 0)
    for owner, minutes, tokens in (
        (used.reader.id, own_minutes, 100),
        (meter.desk.org, (20, 25), 7),
    ):
        for minute in minutes:
            slot = hour + timedelta(minutes=minute)
            meter.execute(WRITE, values[0], owner, *values[2:5], slot, tokens)
    [before] = meter.rows(HOURS, EVER)
    assert (before[5], before[6]) == (4, 214)
    _withdraw(meter, used)
    assert used.equal(EVER)
    [after] = meter.rows(HOURS, EVER)
    assert (after[4], after[5], after[6]) == (hour + timedelta(minutes=25), 2, 14)


def test_a_withdrawn_registration_takes_no_more_than_an_unsummed_hour_holds(meter: Meter, used: Used) -> None:
    """An hour the back-fill has not reached holds its late rows alone, less than the person's rows sum: no figure falls
    below zero and nothing is refused; the back-fill sums what stays."""
    hour = usagehours.hour_of(meter.hub.clock()) - timedelta(hours=3)
    values = used.values(used.writer, 3, 0)
    for _ in range(2):
        meter.execute(WRITE, *values[:5], hour, 100)
    meter.execute("DELETE FROM hub.subscription_usage_hour")
    meter.execute(WRITE, values[0], meter.desk.org, *values[2:5], hour + timedelta(minutes=30), 7)
    assert [row[5:7] for row in meter.rows(HOURS, EVER)] == [(1, 7)]
    _withdraw(meter, used)
    assert [row[5:7] for row in meter.rows(HOURS, EVER)] == [(0, 0)]
    assert jobs.fill_usage_hours(_context(meter)) == 8 * 24
    assert [row[6] for row in meter.rows(HOURS, EVER)] == [7]
    assert used.equal(EVER)


def test_a_withdrawn_registration_keeps_an_hour_whose_rest_counts_no_request(meter: Meter, used: Used) -> None:
    """What decides whether an hour goes is whether a five-minute row of it stays, not its figure of requests."""
    hour = usagehours.hour_of(meter.hub.clock()) - timedelta(hours=3)
    values = used.values(used.writer, 3, 0)
    meter.execute(WRITE, *values[:5], hour, 100)
    meter.execute(WRITE, values[0], meter.desk.org, *values[2:5], hour + timedelta(minutes=30), 7)
    meter.execute("UPDATE hub.subscription_usage SET requests = 0 WHERE owner_id = %s", meter.desk.org)
    _withdraw(meter, used)
    assert [row[5:7] for row in meter.rows(HOURS, EVER)] == [(0, 7)]
    assert used.equal(EVER)


def _withdraw(meter: Meter, used: Used) -> None:
    """The statements of `USER_ROWS` about the use, for the owner of the subscription, in one transaction as there:
    three for the hours, two for the day sums, of which the second removes the five-minute rows (`test_usage_days`)."""
    statements = [found for found in USER_ROWS if "subscription_usage" in found]
    assert (len(statements), sum("usage_day_fill" in found for found in statements)) == (5, 2)
    with transaction(meter.hub.pool) as connection:
        for statement in statements:
            connection.execute(statement, {"user": UUID(used.reader.id)})


def test_the_back_fill_runs_before_the_hub_serves_a_request() -> None:
    [job] = [job for job in jobs.JOBS if job.name == "subscriptions.fill_usage_hours"]
    assert (job.at_start, job.run) == (True, jobs.fill_usage_hours)


def test_the_hours_of_a_span() -> None:
    at = datetime.fromisoformat("2026-12-25T10:20:00+02:00")
    assert usagehours.hour_of(at).isoformat() == "2026-12-25T08:00:00+00:00"
    assert usagehours.whole_from(at).isoformat() == "2026-12-25T09:00:00+00:00"
    assert usagehours.whole_from(usagehours.hour_of(at)) == usagehours.hour_of(at)
