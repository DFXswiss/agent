"""U-HUB-subscriptions (backfill of the steps of the course, migration 20261224093006_subscription_step_fill): the job
`subscriptions.fill_steps` writes the steps of the samples kept before the write path existed
(`agent_hub.subscriptions.steps.fill`), with the write path's own function, in bounded steps that move a cursor in
their own transaction. Every test compares with what the write path writes for the same samples, and with the
computation from every stored sample, from the oldest step each length keeps on; and the concurrency the write path
rests on: the callers' row locks (`agent_hub.subscriptions.steps`, module docstring)."""

from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from datetime import datetime, timedelta
from importlib.resources import files
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.auth import jobs as auth_jobs
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.monitoring.rollup import bucket_start
from agent_hub.subscriptions import history, jobs, steps, summary
from agent_hub.subscriptions.store import store_reading
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models.steps_support import RECORD_STEPS, drained
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_subscription_history import _further
from tests.platform.hub.models.test_subscription_steps import (
    Steps,
    _kept_from,
    _newest_expected,
    _newest_table,
    _record_sample,
    _reference,
    _store,
    _table,
)
from tests.platform.hub.usage.support import Meter, window

INSERT_SAMPLE = (
    "INSERT INTO hub.subscription_sample (credential_id, owner_id, bucket, at, reading, state, fable_state)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s)"
)


def _kept(found: Steps, now: datetime) -> Steps:
    """The steps each length keeps at `now`."""
    return {key: value for key, value in found.items() if key[1] >= _kept_from(key[0], now)}


def _raw(meter: Meter, record: str, owner: str, at: datetime, values: tuple[dict[str, Any], ...]) -> None:
    """A sample kept before the write path existed: no step written."""
    meter.execute(INSERT_SAMPLE, record, owner, bucket_start(at), at, *(Jsonb(value) for value in values))


def _start(meter: Meter) -> None:
    meter.execute("INSERT INTO hub.subscription_step_fill (id) VALUES (1) ON CONFLICT (id) DO NOTHING")


def _fill(keys: Keys, now: datetime, samples: int) -> int:
    """Steps of the backfill until nothing is left; how many."""
    made = 0
    while True:
        with transaction(keys.hub.pool) as connection:
            found = steps.fill(connection, now, samples=samples)
        if found is None:
            return made
        made += 1


def _cursor(meter: Meter) -> tuple[Any, ...]:
    rows = meter.rows(
        "SELECT record_id, record_bucket, records_done, done FROM hub.subscription_step_fill WHERE id = 1"
    )
    return tuple(rows[0])


def _xmins(meter: Meter, record: str) -> dict[tuple[Any, ...], str]:
    rows = meter.rows(f"SELECT step, ts, owner_id, version FROM {RECORD_STEPS} s WHERE credential_id = %s", record)
    return {(step, ts, owner): str(xmin) for step, ts, owner, xmin in rows}


def test_the_backfill_writes_the_steps_the_write_path_writes(keys: Keys) -> None:
    """The same samples once through the write path, once kept before it (no step): after the backfill, in steps of a
    few samples, both records hold the same steps - those of the computation from every sample, from the oldest step
    each length keeps on; a former owner's apart. The backfill rewrites none of the write path's rows (same sample,
    same figures)."""
    meter = keys.bill.meter
    writer, reader = meter.scene.writer, meter.scene.reader
    live, kept = _further(meter, writer), _further(meter, writer)
    rng = random.Random(24)
    now = meter.hub.clock()
    start = bucket_start(now) - timedelta(hours=10)
    # one sample a day and a half back (its short steps no longer kept), then 24 in ten hours, the last 6 the reader's
    moments = [now - timedelta(hours=36)]
    moments += [start + timedelta(minutes=25 * index, seconds=rng.randint(0, 299)) for index in range(24)]
    order = list(enumerate(moments))
    rng.shuffle(order)
    for index, moment in order:
        owner = reader.id if index >= 19 else writer.id
        values = _record_sample(rng, moment, meter.low.id)
        if owner == reader.id:
            meter.execute("UPDATE hub.credential SET owner_id = %s WHERE id = ANY(%s)", owner, [live, kept])
        assert _store(keys, live, owner, moment, values)
        _raw(meter, kept, owner, moment, values)
        if owner == reader.id:
            meter.execute("UPDATE hub.credential SET owner_id = %s WHERE id = ANY(%s)", writer.id, [live, kept])
    assert _table(meter, kept, writer.id) == {}
    written = _xmins(meter, live)
    _start(meter)
    assert _fill(keys, now, samples=4) > 12
    assert _cursor(meter)[2:] == (True, True)
    for owner in (writer.id, reader.id):
        expected = _kept(_reference(meter, kept, owner), now)
        assert _table(meter, kept, owner) == expected
        assert _kept(_table(meter, live, owner), now) == expected
    assert _kept_from(300, now) > summary.ms_of(moments[0])
    assert all(ts >= _kept_from(length, now) for length, ts in _table(meter, kept, writer.id))
    assert _xmins(meter, live) == written
    # the newest samples' rows: those of the write path, per owner
    assert _newest_table(meter) == _newest_expected(meter)
    assert {row[1] for row in _newest_table(meter) if row[0] == kept} == {writer.id, reader.id}
    # once done, a step finds nothing and a pass of the job reads only the cursor
    with transaction(keys.hub.pool) as connection:
        assert steps.fill(connection, now) is None
    assert jobs.fill_steps(keys.hub) == 0
    assert "subscriptions.fill_steps" in [job.name for job in jobs.JOBS]


def test_a_step_of_the_backfill_leaves_a_held_record_and_keeps_its_cursor(keys: Keys) -> None:
    """To-do of Review 1 of #3046 at 959f4cd2: while a request holds the lock of `steps.STEP_LOCK` of the record whose
    samples a step of the backfill would write, the step tries that lock without waiting, writes nothing, leaves its
    cursor where it was and answers None; the next step, once the request committed, does that step."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    record = _further(meter, writer)
    rng = random.Random(30464)
    now = meter.hub.clock()
    start = bucket_start(now) - timedelta(hours=5)
    for minutes in (3, 70, 140):
        moment = start + timedelta(minutes=minutes, seconds=rng.randint(0, 200))
        _raw(meter, record, writer.id, moment, _record_sample(rng, moment, meter.low.id))
    _start(meter)
    meter.execute("UPDATE hub.subscription_step_fill SET record_id = %s WHERE id = 1", record)
    before = _cursor(meter)
    rows = _table(meter, record, writer.id)
    with transaction(keys.hub.pool) as holding:  # a request of the record, not committed
        steps.lock_record(holding, UUID(record))
        with transaction(keys.hub.pool) as connection:
            assert steps.fill(connection, now) is None  # tries the lock without waiting, or it would never return
        assert _cursor(meter) == before
        assert _table(meter, record, writer.id) == rows  # nothing written
    with transaction(keys.hub.pool) as connection:
        written = steps.fill(connection, now)
    assert written is not None
    assert written > 0
    assert _cursor(meter) != before
    found = _table(meter, record, writer.id)
    assert found != rows
    assert found.items() <= _reference(meter, record, writer.id).items()  # the steps of the stored samples


def _blocked(meter: Meter) -> bool:
    """Whether a transaction waits for a lock, looked for during at most 10 s."""
    for _ in range(200):
        if meter.rows("SELECT count(*) FROM pg_locks WHERE NOT granted")[0][0]:
            return True
        time.sleep(0.05)
    return False


def test_a_live_sample_written_during_the_backfill_wins_or_is_equal(keys: Keys) -> None:
    meter = keys.bill.meter
    writer = meter.scene.writer
    record = _further(meter, writer)
    rng = random.Random(31)
    now = meter.hub.clock()
    start = bucket_start(now) - timedelta(hours=9)
    for minutes in (2, 50, 170, 300, 410):
        moment = start + timedelta(minutes=minutes, seconds=rng.randint(0, 200))
        _raw(meter, record, writer.id, moment, _record_sample(rng, moment, meter.low.id))
    _start(meter)
    # a live sample that commits before a step reads the samples is among them
    late = start + timedelta(minutes=100, seconds=17)
    assert _store(keys, record, writer.id, late, _record_sample(rng, late, meter.low.id))
    # two that commit while a step holds its rows: a late one between the step's samples and a newer one after them;
    # each writes its steps once the step committed, against the step's rows by the not-older rule
    errors: list[BaseException] = []

    def live() -> None:
        try:
            for minutes in (230, 470):
                moment = start + timedelta(minutes=minutes, seconds=41)
                assert _store(keys, record, writer.id, moment, _record_sample(rng, moment, meter.low.id))
        except BaseException as error:  # handed to the test's thread
            errors.append(error)

    thread = threading.Thread(target=live)
    meter.execute("UPDATE hub.subscription_step_fill SET record_id = %s WHERE id = 1", record)
    with transaction(keys.hub.pool) as connection:
        assert steps.fill(connection, now)  # the record's samples and their steps, not yet committed
        thread.start()
        assert _blocked(meter)
    thread.join(timeout=30)
    assert not thread.is_alive()
    assert errors == []
    _fill(keys, now, samples=100)
    assert _table(meter, record, writer.id) == _kept(_reference(meter, record, writer.id), now)


def test_the_deletion_of_a_former_owner_meets_a_step_in_progress(keys: Keys) -> None:
    """A step that read the samples of a record's former owner commits its rows before that owner's deletion
    (`auth.jobs.USER_ROWS`, an orphaned registration) deletes the owner's steps: the deletion takes the backfill's
    cursor row first, so it waits for the step, then sees and deletes the step's rows; nothing of the deleted owner is
    left (no foreign key on `owner_id` would remove it)."""
    meter = keys.bill.meter
    writer, reader = meter.scene.writer, meter.scene.reader
    record = _further(meter, writer)  # the writer's now, transferred from the reader
    rng = random.Random(53)
    now = meter.hub.clock()
    start = bucket_start(now) - timedelta(hours=6)
    for minutes in (3, 70, 160, 250):
        moment = start + timedelta(minutes=minutes, seconds=rng.randint(0, 200))
        _raw(meter, record, reader.id, moment, _record_sample(rng, moment, meter.low.id))
    _start(meter)
    meter.execute("UPDATE hub.subscription_step_fill SET record_id = %s WHERE id = 1", record)
    # the former owner's samples and their steps
    _delete_during(keys, reader.id, lambda connection: steps.fill(connection, now) or 0)
    assert meter.rows("SELECT count(*) FROM hub.subscription_sample WHERE owner_id = %s", reader.id)[0][0] == 0
    assert _table(meter, record, reader.id) == {}
    # a later step finds none of the deleted owner's samples
    _fill(keys, now, samples=100)
    assert _table(meter, record, reader.id) == {}
    assert _newest_table(meter) == _newest_expected(meter) == []


def test_the_deletion_of_a_former_owner_meets_a_step_of_the_check_in_progress(keys: Keys) -> None:
    """The same for a step of the check of the newest rows, also once the backfill is done; while the deletion holds
    the cursor row, a step does nothing and stays at its place."""
    meter = keys.bill.meter
    writer, reader = meter.scene.writer, meter.scene.reader
    record = _further(meter, writer)  # the writer's now, transferred from the reader
    now = meter.hub.clock()
    _fill(keys, now, samples=100)
    moment = now - timedelta(hours=1)
    _raw(meter, record, reader.id, moment, _record_sample(random.Random(61), moment, meter.low.id))
    with transaction(keys.hub.pool) as deletion:
        deletion.execute("SELECT 1 FROM hub.subscription_step_fill WHERE id = 1 FOR UPDATE")
        with transaction(keys.hub.pool) as connection:
            assert steps.check_newest(connection, steps.Checked()) == (steps.Checked(), 0)
    _delete_during(keys, reader.id, lambda connection: steps.check_newest(connection, steps.Checked())[1])
    assert meter.rows("SELECT count(*) FROM hub.subscription_sample WHERE owner_id = %s", reader.id)[0][0] == 0
    assert _newest_table(meter) == []


def _delete_during(keys: Keys, user: Any, step: Callable[[Any], int]) -> None:
    """Delete the samples of `user` and their rows as `auth.jobs.USER_ROWS` does while a step that wrote rows has not
    committed yet."""
    meter = keys.bill.meter
    parts = ("subscription_step", "subscription_course", "subscription_newest", "subscription_sample")
    deletion = [s for s in auth_jobs.USER_ROWS if any(part in s for part in parts)]
    errors: list[BaseException] = []

    def delete() -> None:
        try:
            with transaction(keys.hub.pool) as connection:
                for statement in deletion:
                    connection.execute(statement, {"user": user})
        except BaseException as error:  # handed to the test's thread
            errors.append(error)

    thread = threading.Thread(target=delete)
    with transaction(keys.hub.pool) as connection:
        assert step(connection)
        thread.start()
        for _ in range(200):  # until the deletion waits for the step (or, without the cursor's lock, is done)
            if not thread.is_alive() or meter.rows("SELECT count(*) FROM pg_locks WHERE NOT granted")[0][0]:
                break
            time.sleep(0.05)
    thread.join(timeout=30)
    assert not thread.is_alive()
    assert errors == []


def test_the_deletion_of_a_former_owner_takes_the_rows_of_its_newest_samples(keys: Keys) -> None:
    """The deletion removes the figures of the owner's newest samples with the samples (no foreign key on `owner_id`
    would), and leaves those of the record's present owner."""
    meter = keys.bill.meter
    writer, reader = meter.scene.writer, meter.scene.reader
    record = _further(meter, reader)
    rng = random.Random(59)
    now = meter.hub.clock()
    for owner, hours in ((reader, 3), (writer, 1)):
        meter.execute("UPDATE hub.credential SET owner_id = %s WHERE id = %s", owner.id, record)
        moment = now - timedelta(hours=hours)
        assert _store(keys, record, owner.id, moment, _record_sample(rng, moment, meter.low.id))
    assert {row[1] for row in _newest_table(meter)} == {writer.id, reader.id}
    parts = ("subscription_step", "subscription_course", "subscription_newest", "subscription_sample")
    with transaction(keys.hub.pool) as connection:
        for statement in auth_jobs.USER_ROWS:
            if any(part in statement for part in parts):
                connection.execute(statement, {"user": reader.id})
    assert {row[1] for row in _newest_table(meter)} == {writer.id}
    assert _newest_table(meter) == _newest_expected(meter)


def test_the_backfill_goes_on_after_an_interruption(keys: Keys) -> None:
    meter = keys.bill.meter
    writer = meter.scene.writer
    records = [_further(meter, writer), _further(meter, writer)]
    rng = random.Random(41)
    now = meter.hub.clock()
    start = bucket_start(now) - timedelta(hours=8)
    for record in records:
        for index in range(12):
            moment = start + timedelta(minutes=35 * index, seconds=rng.randint(0, 250))
            _raw(meter, record, writer.id, moment, _record_sample(rng, moment, meter.low.id))
    _start(meter)
    for _ in range(3):
        with transaction(keys.hub.pool) as connection:
            assert steps.fill(connection, now, samples=5) is not None
    reached = _cursor(meter)
    assert reached[0] is not None
    # a step that fails leaves the cursor and the rows where they were
    tables = [_table(meter, record, writer.id) for record in records]

    class Stop(Exception):
        pass

    try:
        with transaction(keys.hub.pool) as connection:
            assert steps.fill(connection, now, samples=5) is not None
            raise Stop
    except Stop:
        pass
    assert _cursor(meter) == reached
    assert [_table(meter, record, writer.id) for record in records] == tables
    # the next step goes on from the cursor, not from the first record
    with transaction(keys.hub.pool) as connection:
        assert steps.fill(connection, now, samples=5) is not None
    assert _cursor(meter) != reached
    _fill(keys, now, samples=5)
    for record in records:
        assert _table(meter, record, writer.id) == _kept(_reference(meter, record, writer.id), now)
    # done again from the start (a restore without the cursor): the same rows, none rewritten
    written = {record: _xmins(meter, record) for record in records}
    meter.execute("DELETE FROM hub.subscription_step_fill")
    _start(meter)
    _fill(keys, now, samples=7)
    assert {record: _xmins(meter, record) for record in records} == written


def test_a_pass_of_the_job_runs_at_most_its_steps_each_with_a_pause(keys: Keys) -> None:
    """The job itself while steps are left: a pass enters a missing cursor row, runs `FILL_STEPS` steps with the pause
    after each and stops there; the next passes go on from the cursor until a step finds nothing left, which ends its
    pass early; then a pass reads only the cursor. The rows are those of the reference."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    rng = random.Random(67)
    now = meter.hub.clock()
    start = bucket_start(now) - timedelta(hours=3)
    records = [_further(meter, writer) for _ in range(12)]  # two steps each (its samples, then the move on): over 20
    for record in records:
        for minutes in (5, 70, 130):
            moment = start + timedelta(minutes=minutes, seconds=rng.randint(0, 250))
            _raw(meter, record, writer.id, moment, _record_sample(rng, moment, meter.low.id))
    meter.execute("DELETE FROM hub.subscription_step_fill")  # a lost cursor row: the job enters it again
    pauses: list[float] = []
    assert jobs.fill_steps(keys.hub, sleep=pauses.append) > 0
    assert pauses == [jobs.FILL_PAUSE_SECONDS] * jobs.FILL_STEPS
    assert _cursor(meter)[3] is False
    for _ in range(10):
        pauses.clear()
        jobs.fill_steps(keys.hub, sleep=pauses.append)
        if len(pauses) < jobs.FILL_STEPS:
            break
    assert len(pauses) < jobs.FILL_STEPS  # the pass whose step found nothing left
    assert _cursor(meter)[3] is True
    pauses.clear()
    assert jobs.fill_steps(keys.hub, sleep=pauses.append) == 0
    assert pauses == []
    for record in records:
        assert _table(meter, record, writer.id) == _kept(_reference(meter, record, writer.id), now)


def test_the_backfill_of_a_hub_without_samples_is_done_at_once(keys: Keys) -> None:
    """A fresh or restored hub without any sample: the first step finds no record and marks the records done, the
    second marks the steps done, two more do the same for the newest samples; then a step finds nothing."""
    meter = keys.bill.meter
    now = meter.hub.clock()
    meter.execute("DELETE FROM hub.subscription_sample")
    meter.execute("DELETE FROM hub.subscription_step_fill")
    _start(meter)
    with transaction(keys.hub.pool) as connection:
        assert steps.fill(connection, now) == 0
        # its commit does not wait for the disk (ADR-1191); the setting ends with the transaction
        assert connection.execute("SHOW synchronous_commit").fetchone() == ("off",)
    assert _cursor(meter) == (None, None, True, False)
    with transaction(keys.hub.pool) as connection:
        assert steps.fill(connection, now) == 0
    assert _cursor(meter) == (None, None, True, True)
    # then the newest samples the same way
    for done in ((True, False), (True, True)):
        with transaction(keys.hub.pool) as connection:
            assert steps.fill(connection, now) == 0
        [found] = meter.rows("SELECT newest_records_done, newest_done FROM hub.subscription_step_fill")
        assert found == done
    with transaction(keys.hub.pool) as connection:
        assert steps.fill(connection, now) is None
    assert jobs.fill_steps(keys.hub) == 0


def test_two_readings_of_one_record_in_different_buckets_meet_on_the_callers_lock(keys: Keys) -> None:
    """The write path reads a sample's neighbours in READ COMMITTED: two readings of one record by two devices in
    different buckets serialize on the record's `subscription_quota` row (`store_reading`), held by the first until its
    commit, so the second reads the first as its neighbour and the steps between them are written."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    record = _further(meter, writer)
    now = meter.hub.clock()
    first, second = now - timedelta(hours=3, seconds=13), now - timedelta(minutes=2, seconds=7)
    resets = format_time(now + timedelta(hours=2))

    def read(connection: Any, moment: datetime, used: int) -> None:
        store_reading(
            connection,
            subscription=UUID(record),
            owner=UUID(writer.id),
            windows=[window("five_hour", used, resets), window("seven_day", used // 2)],
            fetched_at=moment,
            device=UUID(meter.low.id),
            whole_at=moment,
        )
        history.record_reading(connection, UUID(writer.id), UUID(record))

    errors: list[BaseException] = []

    def later() -> None:
        try:
            with transaction(keys.hub.pool) as connection:
                read(connection, second, 80)
        except BaseException as error:  # handed to the test's thread
            errors.append(error)

    thread = threading.Thread(target=later)
    with transaction(keys.hub.pool) as connection:
        read(connection, first, 30)
        thread.start()
        assert _blocked(meter)
    thread.join(timeout=30)
    assert not thread.is_alive()
    assert errors == []
    found = _table(meter, record, writer.id)
    reference = _reference(meter, record, writer.id)
    # the second reading saw the first: the steps near it before its own take the first (a reading that missed it
    # writes no step before its own); the job writes the rest of the three hours between them
    assert {key: found[key] for key in found} == {key: reference[key] for key in found}
    size = 300_000
    assert (300, summary.ms_of(second) // size * size - (steps.LIVE - 1) * size) in found
    drained(keys.hub)
    found = _table(meter, record, writer.id)
    assert found == reference
    assert {at for at, _general, _fable in found.values()} == {summary.ms_of(first), summary.ms_of(second)}


def test_the_backfill_of_the_newest_samples_goes_on_from_its_cursor(keys: Keys) -> None:
    """The second phase of the backfill alone (the steps are done, as on a hub that ran the first one): one record and
    owner per step, so a step locks no row of another pair and cannot wait in a circle with a write of several samples;
    a row a live sample wrote meanwhile stays."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    rng = random.Random(83)
    now = meter.hub.clock()
    records = [_further(meter, writer) for _ in range(5)]
    for record in records:
        for minutes in (400, 90, 7):
            moment = now - timedelta(minutes=minutes, seconds=rng.randint(0, 250))
            _raw(meter, record, writer.id, moment, _record_sample(rng, moment, meter.low.id))
    meter.execute("DELETE FROM hub.subscription_step_fill")
    meter.execute("INSERT INTO hub.subscription_step_fill (id, records_done, done) VALUES (1, true, true)")
    for done in (1, 2):
        with transaction(keys.hub.pool) as connection:
            assert steps.fill(connection, now) == 1
        assert len(_newest_table(meter)) == done
    live = now - timedelta(seconds=20)
    assert _store(keys, records[0], writer.id, live, _record_sample(rng, live, meter.low.id))
    assert _fill(keys, now, samples=100) >= 4
    assert _newest_table(meter) == _newest_expected(meter)
    assert len(_newest_table(meter)) == 5
    assert jobs.fill_steps(keys.hub) == 0


def test_the_check_after_a_start_brings_the_newest_rows_up_to_samples_an_older_hub_stored(keys: Keys) -> None:
    """ADR-906 section 12, invariant 6: a hub of the release before the newest rows runs once more (a rollback) and
    keeps samples without them - a newer one of a known record and the first of a new one. The backfill is done, so it
    does not see them; the check of the next start does, one pair per step, and the second round changes nothing."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    rng = random.Random(107)
    now = meter.hub.clock()
    known, new = _further(meter, writer), _further(meter, writer)
    first = bucket_start(now) - timedelta(hours=3)
    assert _store(keys, known, writer.id, first, _record_sample(rng, first, meter.low.id))
    _fill(keys, now, samples=100)
    assert _newest_table(meter) == _newest_expected(meter)
    # the older hub's writes
    for record, minutes in ((known, 90), (new, 100)):
        moment = first + timedelta(minutes=minutes)
        _raw(meter, record, writer.id, moment, _record_sample(rng, moment, meter.low.id))
    assert _newest_table(meter) != _newest_expected(meter)
    assert jobs.fill_steps(keys.hub) == 0
    pauses: list[float] = []
    check = jobs.NewestCheck()
    assert check(keys.hub, sleep=pauses.append) == 2
    assert _newest_table(meter) == _newest_expected(meter)
    assert check.place.done
    # each of the two pairs and the end of the samples; the same again over the rows themselves
    assert pauses == [jobs.FILL_PAUSE_SECONDS] * 6
    assert check(keys.hub, sleep=pauses.append) == 0
    assert len(pauses) == 6
    # after the next start: the same rows, none written
    assert jobs.NewestCheck()(keys.hub, sleep=pauses.append) == 0
    [job] = [job for job in jobs.JOBS if job.name == "subscriptions.check_newest"]
    assert (job.at_start, type(job.run)) == (False, jobs.NewestCheck)


def test_a_pass_of_the_check_stops_at_its_steps_and_the_next_one_goes_on(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pass of the check ends after `CHECK_STEPS` steps and the next one goes on from its place: over the pairs with
    a sample, then over the rows themselves, whose row without a sample goes."""
    meter, rng, now = keys.bill.meter, random.Random(109), keys.hub.clock()
    writer = meter.scene.writer
    records = sorted(_further(meter, writer) for _ in range(2))
    moment = now - timedelta(minutes=40)
    for record in records:
        assert _store(keys, record, writer.id, moment, _record_sample(rng, moment, meter.low.id))
    _fill(keys, now, samples=100)
    assert [row[0] for row in _newest_table(meter)] == records
    meter.execute("DELETE FROM hub.subscription_sample WHERE credential_id = %s", records[1])
    monkeypatch.setattr(jobs, "CHECK_STEPS", 2)
    check = jobs.NewestCheck()
    pauses: list[float] = []
    # the one pair with a sample, then the end of the samples
    assert check(keys.hub, sleep=pauses.append) == 0
    assert (check.place, len(pauses)) == (steps.Checked(stage=1), 2)
    # over the rows: the first stays, the second goes
    assert check(keys.hub, sleep=pauses.append) == 1
    assert check.place == steps.Checked(1, record=UUID(records[1]), owner=UUID(writer.id))
    assert not check.place.done
    assert check(keys.hub, sleep=pauses.append) == 0
    assert (check.place.done, len(pauses)) == (True, 5)
    assert _newest_table(meter) == _newest_expected(meter)
    assert [row[0] for row in _newest_table(meter)] == records[:1]


def test_the_check_after_a_start_removes_the_newest_rows_without_a_sample(keys: Keys) -> None:
    """ADR-906 section 12, invariant 6: a hub of the release before the newest rows deletes the samples of a former
    owner without their rows. The check removes them and leaves the rows of every pair with a sample."""
    meter = keys.bill.meter
    writer, reader = meter.scene.writer, meter.scene.reader
    rng, now = random.Random(127), meter.hub.clock()
    record = _further(meter, reader)
    for owner, hours in ((reader, 3), (writer, 1)):
        meter.execute("UPDATE hub.credential SET owner_id = %s WHERE id = %s", owner.id, record)
        moment = now - timedelta(hours=hours)
        assert _store(keys, record, owner.id, moment, _record_sample(rng, moment, meter.low.id))
    _start(meter)
    _fill(keys, now, samples=100)
    assert len(_newest_table(meter)) == 2
    # the older hub's deletion
    meter.execute("DELETE FROM hub.subscription_sample WHERE owner_id = %s", reader.id)
    check = jobs.NewestCheck()
    assert check(keys.hub, sleep=lambda _seconds: None) == 1
    assert check.place.done
    assert _newest_table(meter) == _newest_expected(meter)
    assert [row[1] for row in _newest_table(meter)] == [writer.id]


@pytest.mark.parametrize("minutes", [30, 120], ids=["newer", "late"])
def test_a_sample_stored_while_the_check_removes_a_row_keeps_the_row(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, minutes: int
) -> None:
    """Review 2 of #2958: a step found no sample of a pair with a newest row; before it holds the row, a sample of the
    pair is stored and commits. The step looks again and leaves the row, also when the new sample is older than it."""
    meter, rng, now = keys.bill.meter, random.Random(131), keys.hub.clock()
    writer = meter.scene.writer
    record = _further(meter, writer)

    def store(minutes: int) -> None:
        moment = now - timedelta(minutes=minutes)
        assert _store(keys, record, writer.id, moment, _record_sample(rng, moment, meter.low.id))

    store(90)
    _start(meter)
    _fill(keys, now, samples=100)
    meter.execute("DELETE FROM hub.subscription_sample")
    hold = steps._hold_record_row
    held: list[bool] = []

    def stored_before(*args: Any) -> bool:
        store(minutes)
        held.append(hold(*args))
        return held[-1]

    with monkeypatch.context() as patch:
        patch.setattr(steps, "_hold_record_row", stored_before)
        with transaction(keys.hub.pool) as connection:
            place, changed = steps.check_newest(connection, steps.Checked(stage=1))
    assert (changed, held) == (0, [True])
    assert place != steps.Checked(stage=1)
    assert len(meter.rows("SELECT at FROM hub.subscription_newest")) == 1
    if minutes == 30:
        assert _newest_table(meter) == _newest_expected(meter)
    # without a sample the same step removes the row
    meter.execute("DELETE FROM hub.subscription_sample")
    with transaction(keys.hub.pool) as connection:
        assert steps.check_newest(connection, steps.Checked(stage=1))[1] == 1
    assert _newest_table(meter) == []


class _Undone(Exception):
    """Rolls a write back."""


def _orphaned(keys: Keys) -> Callable[[Any], None]:
    """Leaves a record with a newest row and no sample; the write of a new sample of it on a given connection."""
    meter, rng, now = keys.bill.meter, random.Random(137), keys.hub.clock()
    writer = meter.scene.writer
    record = _further(meter, writer)
    old, new = now - timedelta(minutes=90), now - timedelta(minutes=30)
    assert _store(keys, record, writer.id, old, _record_sample(rng, old, meter.low.id))
    _start(meter)
    _fill(keys, now, samples=100)
    meter.execute("DELETE FROM hub.subscription_sample")
    reading, state, fable = _record_sample(rng, new, meter.low.id)

    def write(connection: Any) -> None:
        assert history.store_sample(
            connection,
            UUID(record),
            UUID(writer.id),
            kind="claude_subscription",
            primary=False,
            at=new,
            reading=reading,
            state=state,
            fable=fable,
        )

    return write


def test_the_check_comes_back_to_a_row_whose_write_rolled_back(keys: Keys) -> None:
    """Review 2 of #3076: a write that holds a newest row without a sample may still roll back, so the step stays at its
    place, and the job's next pass removes the row."""
    meter = keys.bill.meter
    write = _orphaned(keys)
    check = jobs.NewestCheck()
    check.place = steps.Checked(stage=1)
    with suppress(_Undone), transaction(keys.hub.pool) as connection:
        write(connection)
        assert check(keys.hub, sleep=lambda _seconds: None) == 0
        assert check.place == steps.Checked(stage=1)
        raise _Undone
    assert len(meter.rows("SELECT 1 FROM hub.subscription_newest")) == 1
    assert check(keys.hub, sleep=lambda _seconds: None) == 1
    assert check.place.done
    assert meter.rows("SELECT 1 FROM hub.subscription_newest") == []


def test_a_write_puts_back_the_row_the_check_removed_before_it_took_it(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #3076: a write stored its sample and has not taken the newest row yet when a step removes that row
    and commits; the write then stores the row anew."""
    meter = keys.bill.meter
    write = _orphaned(keys)
    figures = steps.stretches
    removed: list[int] = []

    def after_the_step(sample: summary.RecordSample) -> dict[str, Any]:
        with transaction(keys.hub.pool) as connection:
            removed.append(steps.check_newest(connection, steps.Checked(stage=1))[1])
        return figures(sample)

    with monkeypatch.context() as patch:
        patch.setattr(steps, "stretches", after_the_step)
        with transaction(keys.hub.pool) as connection:
            write(connection)
    assert removed == [1]
    assert len(meter.rows("SELECT 1 FROM hub.subscription_newest")) == 1
    assert _newest_table(meter) == _newest_expected(meter)


REPAIR = files("agent_hub.db").joinpath("migrations", "20261226121933_subscription_step_repair.sql")
COURSE = files("agent_hub.db").joinpath("migrations", "20261226203500_subscription_course.sql")
_MOVE_FROM = "INSERT INTO hub.subscription_course (credential_id, step, owner_id, since, at, general, fable)"
MOVE = (
    _MOVE_FROM
    + COURSE.read_text(encoding="utf-8").split(_MOVE_FROM, 1)[1].split("REVOKE ALL ON hub.subscription_course")[0]
)
"""The part of the migration of the packed rows that moves the rows of the step tables into them and empties those."""


def test_the_migration_repairs_the_rows_a_backfill_left_of_a_replaced_sample(
    keys: Keys, migrated_db: HubDatabase
) -> None:
    """Rows a hub before the repair left in `hub.operator_step`, while the token files were subscriptions: those of a
    read sample whose bucket holds one never read now. The migration removes them and resets the cursor of the
    backfill; a file without such a row keeps every row, a read sample that reached the end of its retention keeps its
    rows, and a hub without a wrong row keeps its cursor. The migration of the packed rows then moves what is left
    (20261226203500_subscription_course)."""
    meter, now = keys.bill.meter, keys.hub.clock()
    start = bucket_start(now) - timedelta(hours=3)
    device = str(keys.issuer.id)
    never, read = {"fetched_at": None}, {"fetched_at": format_time(start)}
    for label in ("seat-a", "seat-b"):
        for minutes in (0, 40, 90):
            moment = start + timedelta(minutes=minutes, seconds=20)
            meter.execute(
                "INSERT INTO hub.operator_sample (device_id, label, bucket, at, entry) VALUES (%s, %s, %s, %s, %s)",
                device,
                label,
                bucket_start(moment),
                moment,
                Jsonb(read if minutes < 90 else never),
            )
            meter.execute(
                "INSERT INTO hub.operator_step (device_id, label, step, ts, at, read, general, fable)"
                " VALUES (%s, %s, 300, %s, %s, %s, %s, NULL)",
                device,
                label,
                bucket_start(moment),
                moment,
                minutes < 90,
                float(minutes),
            )
    meter.execute("DELETE FROM hub.subscription_step_fill")
    meter.execute(
        "INSERT INTO hub.subscription_step_fill (id, records_done, done, newest_records_done, newest_done)"
        " VALUES (1, true, true, true, true)"
    )
    left = "SELECT s.at, s.xmin::text FROM hub.operator_step s WHERE label = %s ORDER BY ts"
    cursor, kept, other = (
        meter.rows("SELECT * FROM hub.subscription_step_fill"),
        meter.rows(left, "seat-b"),
        meter.rows(left, "seat-a"),
    )
    text = REPAIR.read_text(encoding="utf-8")
    meter.execute(text)
    assert meter.rows("SELECT * FROM hub.subscription_step_fill") == cursor
    assert (meter.rows(left, "seat-b"), meter.rows(left, "seat-a")) == (kept, other)
    # the state the old backfill left: the sample is replaced, its rows are there
    replaced, moment = start + timedelta(minutes=40, seconds=20), start + timedelta(minutes=40, seconds=50)
    meter.execute(
        "UPDATE hub.operator_sample SET at = %s, entry = %s WHERE label = 'seat-a' AND at = %s",
        moment,
        Jsonb(never),
        replaced,
    )
    # and a read sample of the other file that is gone with its retention
    meter.execute("DELETE FROM hub.operator_sample WHERE label = 'seat-b' AND at = %s", start + timedelta(seconds=20))
    meter.execute(text)
    done = "SELECT records_done, done, newest_records_done, newest_done FROM hub.subscription_step_fill"
    assert meter.rows(done) == [(True, False, True, False)]
    assert meter.rows(left, "seat-b") == kept
    assert meter.rows(left, "seat-a") == [row for row in other if row[0] != replaced]
    # the move of the packed rows: the steps the repair left, packed, and the step table empty (as the owner, which
    # runs the migrations: the writer may not empty a table)
    with migrated_db.admin() as admin:
        admin.execute(MOVE)
    assert meter.rows("SELECT count(*) FROM hub.operator_step") == [(0,)]
    packed = (
        "SELECT since, cardinality(at), array_remove(at, NULL), array_remove(general, NULL)"
        " FROM hub.operator_course WHERE label = %s"
    )
    for label, minutes_kept in (("seat-a", (0, 90)), ("seat-b", (0, 40, 90))):
        moments = [start + timedelta(minutes=minutes, seconds=20) for minutes in minutes_kept]
        figures = [float(minutes) for minutes in minutes_kept]
        assert meter.rows(packed, label) == [(start, 19, moments, figures)]


ADR = Path(__file__).resolve().parents[4] / "docs/platform/adr/3046-pack-the-steps-of-the-subscription-course.md"
CURSOR_ONLY = (
    "UPDATE hub.subscription_step_fill SET record_id = NULL, record_bucket = NULL, records_done = false,"
    " device_id = NULL, label = NULL, file_bucket = NULL, file_read = NULL, done = false WHERE id = 1"
)
"""The reset of the backfill's cursor alone, which ADR-3046 decision 5 named for the roll forward before Review 2 of
#3046 at 959f4cd2."""


def test_the_roll_forward_after_a_rollback_gives_the_steps_of_the_stored_samples(
    keys: Keys, migrated_db: HubDatabase
) -> None:
    """Review 2 of #3046 at 959f4cd2 (merge blocker, harm false_rule): after a rollback to the code before the packed
    rows, that code deletes and stores samples without the packed rows. The steps of a former owner whose samples it
    deleted stay in them, and a reset of the cursor alone leaves them there. The statement of the roll forward
    (`steps.ROLL_FORWARD`, quoted in ADR-3046 decision 5) empties the packed rows first: the backfill then writes the
    steps the stored samples give, also of a sample that came during the rollback."""
    meter, rng, now = keys.bill.meter, random.Random(3046), keys.hub.clock()
    writer, reader = meter.scene.writer, meter.scene.reader
    start = bucket_start(now) - timedelta(hours=3)
    record = _further(meter, writer)
    meter.execute("DELETE FROM hub.subscription_step_fill")
    _start(meter)
    for minutes, owner in ((0, reader), (40, writer), (90, writer)):
        moment = start + timedelta(minutes=minutes, seconds=20)
        meter.execute("UPDATE hub.credential SET owner_id = %s WHERE id = %s", owner.id, record)
        assert _store(keys, record, owner.id, moment, _record_sample(rng, moment, meter.low.id))
    _fill(keys, now, samples=100)
    assert _table(meter, record, reader.id) == _kept(_reference(meter, record, reader.id), now) != {}
    # the rollback: the previous code deletes the former owner's samples and keeps a new sample of the record, without
    # a packed row for either
    meter.execute("DELETE FROM hub.subscription_sample WHERE owner_id = %s", reader.id)
    later = start + timedelta(minutes=150, seconds=20)
    _raw(meter, record, writer.id, later, _record_sample(rng, later, meter.low.id))
    # the reset of the cursor alone leaves the steps of the deleted samples
    meter.execute(CURSOR_ONLY)
    _fill(keys, now, samples=100)
    assert _table(meter, record, reader.id) != {}
    # the roll forward as ADR-3046 decision 5 names it, as the owner of the schema with the hub stopped
    assert steps.ROLL_FORWARD in ADR.read_text(encoding="utf-8")
    with migrated_db.admin() as admin:
        admin.execute(steps.ROLL_FORWARD)
    assert meter.rows("SELECT count(*) FROM hub.operator_course") == [(0,)]
    assert meter.rows("SELECT count(*) FROM hub.subscription_course") == [(0,)]
    _fill(keys, now, samples=100)
    assert _table(meter, record, reader.id) == {}
    assert _table(meter, record, writer.id) == _kept(_reference(meter, record, writer.id), now)
    assert max(ts for _length, ts in _table(meter, record, writer.id)) >= summary.ms_of(later) - 300_000
