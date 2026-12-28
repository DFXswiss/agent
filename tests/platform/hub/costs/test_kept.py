"""U-HUB-costs-kept (ADR-1010 section 4a, migration `20261226115850_cost_day`): the computed costs kept per UTC day.

- every answer read from the kept sums is, byte for byte, the answer read from the hour rows: over random rows,
  corrections, a price that arrives later and deletions, before, between and after the folds, in zones whose midnight
  lies inside a UTC day and for spans that start and end at any time;
- a statement leaves its difference in its own transaction, none when it changes nothing, and waits for no other
  writer and for no fold;
- an organization whose hour rows are older than its sums (the migration, a restore) is answered from the hour rows
  until the job summed them all, also while they change;
- a wrong sum is found, logged, counted and repaired.
"""

from __future__ import annotations

import logging
import random
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest

from agent_hub.costs import kept, openers, pages, periods, read, value
from agent_hub.crypto.encoding import format_time
from agent_hub.jobs import Job
from agent_hub.registry import JOBS, concat_sequences
from tests.platform.hub.billing.support import Bill
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.costs.support import Costs
from tests.platform.hub.costs.value_support import Value
from tests.platform.hub.orgs.support import new_id

Admin = psycopg.Connection[Any]
H = timedelta(hours=1)
DAY = timedelta(days=1)
ROWS = 1500
"""The random hour rows: about 14 per day of the longest span, so most days hold several types, tasks and hours."""
ADD_ROW = (
    "INSERT INTO hub.cost_hour (hour, session_id, task_id, org_id, wg_id, source, model_id, price_id, quantity,"
    " value_micro_usd, spread) SELECT %s, s.id, s.task_id, s.org_id, s.wg_id, %s, %s, %s, %s, %s, %s FROM hub.session s"
    " WHERE s.id = %s ON CONFLICT (hour, session_id, source, model_id, price_id, spread) DO UPDATE SET"
    " quantity = cost_hour.quantity + EXCLUDED.quantity,"
    " value_micro_usd = cost_hour.value_micro_usd + EXCLUDED.value_micro_usd"
)
DIFFERENCES = "SELECT count(*)::int FROM hub.cost_day_delta"
TOKENS = ("cost_day_session", "cost_day_model", "cost_day_task_model")
SUMS = ("cost_day", "cost_day_task", "cost_day_task_hours", *TOKENS)


@pytest.fixture
def ai(bill: Bill) -> Value:
    return Value(Costs(bill))


@pytest.fixture
def admin(migrated_db: HubDatabase) -> Iterator[Admin]:
    with migrated_db.admin() as connection:
        yield connection


def _run(ai: Value) -> int:
    """One pass of the job without its pauses."""
    return kept.run(ai.costs.hub.app.state.hub, sleep=lambda _seconds: None)


def _state(admin: Admin, org: str) -> tuple[Any, ...]:
    found = admin.execute("SELECT state, cursor_day, drifts FROM hub.cost_day_org WHERE org_id = %s", (org,)).fetchone()
    assert found is not None
    return tuple(found)


def _source(ai: Value, period: str = "30d") -> str:
    span = periods.span(period=period, start=None, end=None, bucket=None, tz=None, now=ai.costs.now())
    with ai.costs.hub.pool.connection() as connection:
        return kept.source(connection, UUID(ai.org), span)


def _asks(ai: Value, people: list[str]) -> list[tuple[Callable[..., httpx.Response], dict[str, str]]]:
    """Every kind of request of the three routes with its parameters beside the span's."""

    def parts(names: tuple[str, ...]) -> list[dict[str, str]]:
        return [{"part": name, "limit": "200"} for name in names if name != pages.SUBSCRIPTIONS]

    some: list[dict[str, str]] = [{}, {"limit": "3"}]
    every = [*some, {"people": "all", "tasks": "all"}]
    return [
        *((ai.costs.get, choice) for choice in (*every, *parts(read.PARTS))),
        *((ai.get, choice) for choice in (*every, *parts(value.PARTS))),
        *(
            (partial(ai.costs.get_person, user), choice)
            for user in people
            for choice in (*some, *parts(read.PERSON_PARTS))
        ),
    ]


def _answers(ai: Value, people: list[str], span: dict[str, str]) -> list[bytes]:
    found = []
    for ask, choice in _asks(ai, people):
        response = ask(contract=False, params={**span, **choice})
        assert response.status_code == 200, response.text
        found.append(response.content)
    return found


def _compared(
    ai: Value,
    monkeypatch: pytest.MonkeyPatch,
    people: list[str],
    spans: list[dict[str, str]],
    expected: str = kept.DAYS,
) -> None:
    """Every answer is that of the hour rows alone, and was read from `expected`. (The hub's limit of 600 signed
    requests a minute per browser key is lifted: the comparisons send more, and it is not what they are about.)"""
    monkeypatch.setattr(ai.costs.hub.app.state.hub.limiter, "hit", lambda _kind, _identity: None)
    real = kept.source
    for span in spans:
        used: set[str] = set()

        def seen(*asked: Any, used: set[str] = used) -> str:
            found = real(*asked)
            used.add(found)
            return found

        with monkeypatch.context() as patch:
            patch.setattr(kept, "source", seen)
            answers = _answers(ai, people, span)
        assert used == {expected}, span
        with monkeypatch.context() as patch:
            patch.setattr(kept, "source", lambda *_asked: kept.HOURS)
            assert answers == _answers(ai, people, span), span


def _spans(ai: Value) -> list[dict[str, str]]:
    """The longest span from midnight to midnight, spans in zones east and west of it with whole and half hours, and
    two that start and end inside an hour, one of them with a single whole UTC day."""
    now = ai.costs.now()
    night = now.replace(hour=0, minute=0, second=0, microsecond=0)

    def span(start: datetime, end: datetime, tz: str = "UTC") -> dict[str, str]:
        return {"period": "range", "from": format_time(start), "to": format_time(end), "tz": tz}

    return [
        span(night - 92 * DAY, night),
        span(now - 92 * DAY + H, now, "Europe/Zurich"),
        span(now - 45 * DAY, now - 3 * H, "Asia/Kolkata"),
        span(night - 40 * DAY + timedelta(hours=5, minutes=17), now, "America/St_Johns"),
        span(night - 9 * DAY - timedelta(minutes=30), night - 8 * DAY + timedelta(hours=11), "Pacific/Auckland"),
    ]


def _random_rows(ai: Value, admin: Admin, chance: random.Random) -> list[str]:
    """`ROWS` random hour rows of ten sessions of eight tasks, five of them `writer`'s, with charges; the three people.
    The memory rows have no price yet, the vCPU rows one of two, one of which rounds at exactly half a micro-USD."""
    costs = ai.costs
    now = costs.now()
    sessions = [costs.session() for _ in range(8)]
    sessions += [costs.session(sessions[index][0]) for index in (0, 6)]
    first, second = new_id(), new_id()
    for index, user in ((5, first), (6, first), (7, second)):
        costs.execute("UPDATE hub.task SET assignee_id = %s WHERE id = %s", user, sessions[index][0])
    prices = {"vcpu": [costs.price("vcpu", "1.8", now)]}
    for resource, number in admin.execute("SELECT resource, id FROM hub.market_price ORDER BY id").fetchall():
        if number not in prices.setdefault(resource, []):
            prices[resource].append(number)
    sources = ["tokens"] * 3 + [*kept.COMPUTED[1:], "held"]
    top = ai.hour()
    rows = []
    for _ in range(ROWS):
        source = chance.choice(sources)
        tokens = source == "tokens"
        rows.append(
            (
                top - chance.randrange(95 * 24) * H,
                source,
                f"m-{chance.randrange(5)}" if tokens and chance.random() < 0.9 else "",
                0 if source in ("tokens", "held", "memory") else chance.choice(prices[source]),
                chance.choice((1, 999, chance.randrange(1, 10**4), chance.randrange(1, 10**10))),
                chance.randrange(10**6) if tokens else 0,
                chance.random() < 0.2,
                chance.choice(sessions)[1],
            )
        )
    for row in rows:
        admin.execute(ADD_ROW, row)
    for index, (_task, session) in enumerate(sessions):
        costs.charge_tokens(session, 10 * index + 1, f"m-{index}", at=now - index * 9 * DAY - H)
        assert costs.bill.usage(session, tokens={"input_tokens": index + 1, "cost_micro_usd": index}) == ("ok", None)
    return [ai.scene.writer.id, first, second]


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_every_answer_is_byte_for_byte_that_of_the_hour_rows(
    ai: Value, admin: Admin, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    """The rows as they come in, their corrections, a price in place of no price and deletions, each compared before
    the fold, with a part of the differences folded and after it; the check of the job then finds nothing."""
    chance = random.Random(seed)
    people = _random_rows(ai, admin, chance)
    spans = _spans(ai)
    _compared(ai, monkeypatch, people, spans[seed % len(spans) :][:1])  # nothing folded yet
    _run(ai)
    assert admin.execute(DIFFERENCES).fetchone() == (0,)
    assert ai.costs.overview(**spans[0])["totals"]["tasks"] == 8
    _compared(ai, monkeypatch, people, spans)

    # corrections of random rows, up and down, some to nothing
    admin.execute("SELECT setseed(%s)", (seed / 10,))
    admin.execute(
        "UPDATE hub.cost_hour SET quantity = quantity / 3, value_micro_usd = value_micro_usd * 2 WHERE random() < 0.1"
    )
    admin.execute("UPDATE hub.cost_hour SET quantity = 0, value_micro_usd = 0 WHERE random() < 0.02")
    # the price of the memory arrives later: one statement moves the rows from no price to it
    price = admin.execute("SELECT max(id) FROM hub.market_price WHERE resource = 'memory'").fetchone()
    assert price is not None
    moved = admin.execute(
        "UPDATE hub.cost_hour SET price_id = %s WHERE source = 'memory' AND price_id = 0 AND random() < 0.7", price
    ).rowcount
    assert moved > 0
    assert admin.execute("DELETE FROM hub.cost_hour WHERE random() < 0.05").rowcount > 0
    _compared(ai, monkeypatch, people, spans[:2])
    monkeypatch.setattr(kept, "FOLD_ROWS", 37)
    with ai.costs.hub.pool.connection() as connection, connection.transaction():
        assert kept.fold(connection) == 37
    _compared(ai, monkeypatch, people, spans[2:4])
    _run(ai)
    _compared(ai, monkeypatch, people, spans)

    admin.execute("UPDATE hub.cost_day_org SET checked_at = NULL")
    _run(ai)
    assert _state(admin, ai.org) == ("ready", None, 0)


def test_a_task_whose_hour_rows_are_deleted_has_no_computed_cost(
    ai: Value, admin: Admin, monkeypatch: pytest.MonkeyPatch
) -> None:
    """All hour rows of a person's only task deleted: its kept sums are zero, and its charges alone list it."""
    people = _random_rows(ai, admin, random.Random(7))
    _run(ai)
    gone = ai.costs.rows("SELECT id::text FROM hub.task WHERE assignee_id = %s", people[2])[0][0]
    admin.execute("DELETE FROM hub.cost_hour WHERE task_id = %s", (gone,))
    _run(ai)
    _compared(ai, monkeypatch, people, _spans(ai)[:2])
    listed = ai.costs.overview(people="all", tasks="all", **_spans(ai)[0])
    computed = {row["task_id"]: row["computed_micro_usd"] for row in listed["top_tasks"]}
    assert (computed.pop(gone), len(computed), 0 in computed.values()) == (0, 7, False)


def test_a_statement_leaves_its_difference_in_its_own_transaction(ai: Value, admin: Admin) -> None:
    _task, session = ai.costs.session()
    hour = ai.hour() - 30 * H
    ai.tokens(session, hour, 10, 7, "m")
    changed = "SELECT quantity, amount, unpriced FROM hub.cost_day_delta ORDER BY id"
    assert admin.execute(changed).fetchall() == [(10, 7, 0)]
    # an upsert that adds, one that adds nothing, a change of nothing, a deletion that is rolled back
    admin.execute(ADD_ROW, (hour, "tokens", "m", 0, 5, 1, False, session))
    admin.execute(ADD_ROW, (hour, "tokens", "m", 0, 0, 0, False, session))
    admin.execute("UPDATE hub.cost_hour SET quantity = quantity WHERE session_id = %s", (session,))
    with admin.transaction(force_rollback=True):
        admin.execute("DELETE FROM hub.cost_hour WHERE session_id = %s", (session,))
        assert len(admin.execute(changed).fetchall()) == 3
    assert admin.execute(changed).fetchall() == [(10, 7, 0), (5, 1, 0)]
    # a resource without a price is a quantity without an amount, until one statement gives it its price
    (price,) = admin.execute("SELECT id FROM hub.market_price WHERE resource = 'vcpu' ORDER BY id LIMIT 1").fetchall()
    admin.execute(ADD_ROW, (hour, "vcpu", "", 0, 3_600_000, 0, False, session))
    admin.execute("UPDATE hub.cost_hour SET price_id = %s WHERE source = 'vcpu'", price)
    added, priced = admin.execute(changed).fetchall()[2:]
    assert added == (3_600_000, 0, 3_600_000)
    assert (priced[0], priced[1] > 0, priced[2]) == (0, True, -3_600_000)


def test_writers_wait_for_no_other_writer_and_for_no_fold(ai: Value, admin: Admin, migrated_db: HubDatabase) -> None:
    """Two sessions of one organization write the same hour, one of them not committed yet: the other one, a fold and
    the check beside them wait for nothing, and the open writer's difference is folded once it is there."""
    hour = ai.hour() - 30 * H
    sessions = [ai.costs.session()[1] for _ in range(3)]
    tokens = "SELECT sum(tokens)::int FROM hub.cost_day_session"
    with migrated_db.admin(autocommit=False) as slow, migrated_db.admin(autocommit=False) as other:
        for connection in (slow, other):
            connection.execute("SET lock_timeout = '500ms'")
        slow.execute(ADD_ROW, (hour, "tokens", "", 0, 1, 1, False, sessions[0]))
        other.execute(ADD_ROW, (hour, "tokens", "", 0, 10, 1, False, sessions[1]))
        other.commit()
        _run(ai)
        assert admin.execute(tokens).fetchone() == (10,)
        # a fold that is not committed holds up no writer, and a second one leaves the work to it
        other.execute(ADD_ROW, (hour, "tokens", "", 0, 100, 1, False, sessions[1]))
        other.commit()
        assert kept.fold(other) == 1
        slow.execute(ADD_ROW, (hour, "tokens", "", 0, 2, 1, False, sessions[0]))
        ai.tokens(sessions[2], hour, 1000, 1)
        with ai.costs.hub.pool.connection() as connection, connection.transaction():
            assert kept.fold(connection) == 0
            assert kept.step(connection, ai.costs.now()) is False
        slow.commit()
        other.commit()
    _run(ai)
    assert admin.execute(tokens).fetchone() == (1113,)
    assert _state(admin, ai.org) == ("ready", None, 0)


def test_an_organization_is_read_from_its_hour_rows_until_they_are_summed(
    ai: Value, admin: Admin, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hour rows written by a restore (as those a migration finds) leave no difference: the organization is `building`,
    and every answer is right at each step of the job, also when rows of summed and of other days change meanwhile."""
    admin.execute("SET agent_hub.restoring = 'on'")
    people = _random_rows(ai, admin, random.Random(11))
    admin.execute("RESET agent_hub.restoring")
    _run_folds(ai)
    assert _state(admin, ai.org)[0] == "building"
    spans = _spans(ai)[:1]
    _compared(ai, monkeypatch, people, spans, kept.HOURS)
    now = ai.costs.now()
    for _ in range(40):
        with ai.costs.hub.pool.connection() as connection, connection.transaction():
            assert kept.step(connection, now)
    state, cursor, _drifts = _state(admin, ai.org)
    assert state == "building"
    middle = datetime(cursor.year, cursor.month, cursor.day, tzinfo=UTC)
    for change in ("hour < %s", "hour >= %s"):
        admin.execute(f"UPDATE hub.cost_hour SET quantity = quantity + 3 WHERE {change} AND random() < 0.3", (middle,))
    _compared(ai, monkeypatch, people, spans, kept.HOURS)
    _run(ai)
    assert _state(admin, ai.org) == ("ready", None, 0)
    _compared(ai, monkeypatch, people, _spans(ai))
    admin.execute("UPDATE hub.cost_day_org SET checked_at = NULL")
    _run(ai)
    assert _state(admin, ai.org) == ("ready", None, 0)


def _run_folds(ai: Value) -> None:
    """Folds alone, until no difference is left."""
    moved = 1
    while moved:
        with ai.costs.hub.pool.connection() as connection, connection.transaction():
            moved = kept.fold(connection)


def test_a_wrong_sum_is_found_logged_counted_and_repaired(
    ai: Value, admin: Admin, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    people = _random_rows(ai, admin, random.Random(13))
    _run(ai)
    before = {table: admin.execute(f"SELECT * FROM hub.{table} ORDER BY 1, 2, 3, 4").fetchall() for table in SUMS}
    day = admin.execute("SELECT max(day) - 5 FROM hub.cost_day").fetchone()
    assert day is not None
    for change in (
        "UPDATE hub.cost_day SET amount[24] = amount[24] + 1 WHERE day = %s",
        "UPDATE hub.cost_day_task SET unpriced_memory = unpriced_memory + 1 WHERE day = %s",
        "UPDATE hub.cost_day_task_hours SET amount[30] = amount[30] - 1 WHERE day = %s",
        *(f"DELETE FROM hub.{table} WHERE day = %s" for table in TOKENS),
    ):
        admin.execute(change, day)
    _run(ai)
    assert _state(admin, ai.org) == ("ready", None, 0)  # not due yet
    admin.execute("UPDATE hub.cost_day_org SET checked_at = checked_at - %s", (kept.CHECK_INTERVAL + H,))
    with caplog.at_level(logging.WARNING, logger=kept.LOG.name):
        _run(ai)
    assert [record.getMessage().split(" rows=")[0] for record in caplog.records if record.name == kept.LOG.name] == [
        f"costs.day_drift day={day[0]}"
    ]
    assert _state(admin, ai.org) == ("ready", None, 1)
    for table in SUMS:
        assert admin.execute(f"SELECT * FROM hub.{table} ORDER BY 1, 2, 3, 4").fetchall() == before[table], table
    _compared(ai, monkeypatch, people, _spans(ai)[:1])


@pytest.mark.parametrize("state", [kept.READY, kept.BUILDING])
def test_a_wrong_row_alone_on_its_day_is_found_in_every_kept_table(
    ai: Value, admin: Admin, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, state: str
) -> None:
    """A day without an hour row on which one kept table alone holds a row, one such day per table: the check and the
    backfill take each of these days, and the answers are those of the hour rows again."""
    session = ai.costs.session()[1]
    hour = ai.hour() - 2 * DAY
    ai.tokens(session, hour, 10, 7, "m")
    _run(ai)
    days = [hour.date() - (place + 1) * DAY for place in range(len(SUMS))]
    for day, table in zip(days, SUMS, strict=True):
        added = admin.execute(
            f"INSERT INTO hub.{table} SELECT (jsonb_populate_record(k, jsonb_build_object('day', %s::date))).*"
            f" FROM hub.{table} k",
            (day,),
        ).rowcount
        assert added == 1, table
    admin.execute("UPDATE hub.cost_day_org SET state = %s, checked_at = NULL, cursor_day = NULL", (state,))
    with caplog.at_level(logging.WARNING, logger=kept.LOG.name):
        _run(ai)
    found = [record.getMessage() for record in caplog.records if record.name == kept.LOG.name]
    logged = [f"costs.day_drift day={day} rows=1" for day in sorted(days)] if state == kept.READY else []
    assert found == logged
    assert _state(admin, ai.org) == ("ready", None, len(logged))
    _compared(ai, monkeypatch, [ai.scene.writer.id], _spans(ai)[:1])
    admin.execute("UPDATE hub.cost_day_org SET checked_at = NULL")
    _run(ai)
    assert _state(admin, ai.org) == ("ready", None, len(logged))


def test_the_backfill_takes_a_day_with_a_difference_alone(ai: Value, admin: Admin) -> None:
    """Hour rows of a restore deleted before the backfill came to their days leave a negative difference alone, on the
    first day and on one behind the only day with an hour row: the backfill takes both days, so the later fold brings
    their sums to zero and not below it."""
    session = ai.costs.session()[1]
    _run(ai)
    top = ai.hour()
    first, middle, last = (top - days * DAY for days in (6, 4, 2))
    admin.execute("SET agent_hub.restoring = 'on'")
    for hour in (first, middle, last):
        admin.execute(ADD_ROW, (hour, "tokens", "m", 0, 10, 7, False, session))
    admin.execute("RESET agent_hub.restoring")
    assert (_state(admin, ai.org)[0], admin.execute(DIFFERENCES).fetchone()) == ("building", (0,))
    admin.execute("DELETE FROM hub.cost_hour WHERE hour IN (%s, %s)", (first, last))
    assert admin.execute(DIFFERENCES).fetchone() == (2,)
    cursors = []
    for _ in range(3):
        with ai.costs.hub.pool.connection() as connection, connection.transaction():
            assert kept.step(connection, ai.costs.now())
        cursors.append(_state(admin, ai.org)[:2])
    assert cursors == [("building", middle.date()), ("building", last.date()), ("ready", None)]
    _run_folds(ai)
    sums = admin.execute("SELECT day, sum(tokens)::int FROM hub.cost_day_session GROUP BY day ORDER BY day").fetchall()
    assert sums == [(first.date(), 0), (middle.date(), 10), (last.date(), 0)]
    admin.execute("UPDATE hub.cost_day_org SET checked_at = NULL")
    _run(ai)
    assert _state(admin, ai.org) == ("ready", None, 0)


def test_what_a_read_takes_from_the_sums(ai: Value, admin: Admin) -> None:
    """An organization without a row had no hour row when the triggers came: its sums are complete. Hour buckets, a span
    without a whole UTC day and an organization that is `building` read the hour rows."""
    assert (_source(ai), _source(ai, "today")) == (kept.DAYS, kept.HOURS)
    _run(ai)
    assert _state(admin, ai.org)[0] == "ready"
    assert _source(ai) == kept.DAYS
    admin.execute("UPDATE hub.cost_day_org SET state = 'building'")
    assert _source(ai) == kept.HOURS


def test_the_backfill_takes_the_organization_whose_costs_are_read_first(
    ai: Value, admin: Admin, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Of two organizations that are `building` the other one is begun; a read of the first one's costs puts it before
    it, and once it is ready the other one goes on."""
    monkeypatch.setattr(kept, "_ASKED", set())
    other = new_id()
    admin.execute(
        "INSERT INTO hub.org (id, private, default_wg, created_by, created_at, log_head_seq, log_head_hash)"
        " SELECT %s, false, %s, o.created_by, o.created_at, 0, '' FROM hub.org o WHERE o.id = %s",
        (other, new_id(), ai.org),
    )
    _run(ai)
    ai.tokens(ai.costs.session()[1], ai.hour() - 30 * H, 10, 7)
    _run_folds(ai)
    begun = datetime(2026, 1, 1, tzinfo=UTC).date()
    admin.execute("UPDATE hub.cost_day_org SET state = 'building', cursor_day = NULL")
    admin.execute("UPDATE hub.cost_day_org SET cursor_day = %s WHERE org_id = %s", (begun, other))

    def next_state() -> str:
        with ai.costs.hub.pool.connection() as connection, connection.transaction():
            assert kept.step(connection, ai.costs.now())
        return str(_state(admin, ai.org)[0])

    assert _source(ai) == kept.HOURS
    assert {UUID(ai.org)} == kept._ASKED
    assert next_state() == "ready"  # its only day, while the one that was begun waits
    assert (_state(admin, other)[:2], kept._ASKED) == (("building", begun), set())
    next_state()
    assert _state(admin, other)[0] == "ready"


@pytest.mark.parametrize("zone", ["UTC", "Europe/Zurich", "America/St_Johns"])
def test_the_pieces_cover_each_whole_hour_once_in_its_bucket(zone: str) -> None:
    span = periods.span(
        period="range",
        start="2026-09-20T07:10:00.000Z",
        end="2026-11-20T13:20:00.000Z",
        bucket=None,
        tz=zone,
        now=datetime(2026, 12, 1, tzinfo=UTC),
    )
    first, last = kept.whole_days(span)
    assert (first, last) == (datetime(2026, 9, 21, tzinfo=UTC), datetime(2026, 11, 20, tzinfo=UTC))
    found = {}
    for day, since, until, bucket in kept.pieces(span):
        for hour in range(since, until):
            moment = datetime(day.year, day.month, day.day, hour, tzinfo=UTC)
            assert moment not in found
            found[moment] = bucket
    assert sorted(found) == [first + step * H for step in range(int((last - first) / H))]
    for moment, bucket in found.items():
        assert bucket == sum(edge <= moment for edge in span.edges) - 1


def test_the_jobs_are_registered() -> None:
    found = {job.name: job for job in concat_sequences(JOBS) if isinstance(job, Job)}
    assert (found["costs.days"].interval_seconds, found["costs.days"].run) == (10, kept.run)
    assert (found["costs.openers"].interval_seconds, found["costs.openers"].run) == (86_400, openers.run)
