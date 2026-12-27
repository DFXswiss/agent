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
from tests.platform.hub.models.steps_support import FILE_STEPS, RECORD_STEPS, drained
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_quotas import _subscription
from tests.platform.hub.models.test_subscription_history import _further
from tests.platform.hub.models.test_subscription_steps import (
    Steps,
    _file_reference,
    _file_table,
    _kept_from,
    _newest_expected,
    _newest_table,
    _record_sample,
    _reference,
    _store,
    _table,
)
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.usage.support import Meter, window

INSERT_SAMPLE = (
    "INSERT INTO hub.subscription_sample (credential_id, owner_id, bucket, at, reading, state, fable_state)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s)"
)
INSERT_FILE = "INSERT INTO hub.operator_sample (device_id, label, bucket, at, entry) VALUES (%s, %s, %s, %s, %s)"


def _kept(found: Steps, now: datetime) -> Steps:
    """The steps each length keeps at `now`."""
    return {key: value for key, value in found.items() if key[1] >= _kept_from(key[0], now)}


def _raw(meter: Meter, record: str, owner: str, at: datetime, values: tuple[dict[str, Any], ...]) -> None:
    """A sample kept before the write path existed: no step written."""
    meter.execute(INSERT_SAMPLE, record, owner, bucket_start(at), at, *(Jsonb(value) for value in values))


def _entry(rng: random.Random, moment: datetime, read: bool) -> dict[str, Any]:
    resets = format_time(moment + timedelta(minutes=rng.randint(5, 300)))
    windows = [window("five_hour", rng.randint(0, 100), resets), window("seven_day", rng.randint(0, 100))]
    return _subscription("seat-a", "usable", windows=windows, fetched_at=format_time(moment) if read else None)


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
        "SELECT record_id, record_bucket, records_done, device_id, label, file_bucket, done"
        " FROM hub.subscription_step_fill WHERE id = 1"
    )
    return tuple(rows[0])


def _xmins(meter: Meter, record: str) -> dict[tuple[Any, ...], str]:
    rows = meter.rows(f"SELECT step, ts, owner_id, version FROM {RECORD_STEPS} s WHERE credential_id = %s", record)
    return {(step, ts, owner): str(xmin) for step, ts, owner, xmin in rows}


def test_the_backfill_writes_the_steps_the_write_path_writes(keys: Keys) -> None:
    """The same samples once through the write path, once kept before it (no step): after the backfill, in steps of a
    few samples, both records and both token files hold the same steps - those of the computation from every sample,
    from the oldest step each length keeps on; a former owner's apart. The backfill rewrites none of the write path's
    rows (same sample, same figures)."""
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
    device, other = new_id(), new_id()
    for index, moment in enumerate(moments[1:]):
        entry = _entry(rng, moment, read=index % 4 != 1)  # every fourth from a device that never read the file
        with transaction(keys.hub.pool) as connection:
            assert history.store_file_sample(connection, UUID(device), "seat-a", moment, entry)
        meter.execute(INSERT_FILE, other, "seat-a", bucket_start(moment), moment, Jsonb(entry))
    assert _table(meter, kept, writer.id) == {}
    written = _xmins(meter, live)
    _start(meter)
    assert _fill(keys, now, samples=4) > 12
    done = _cursor(meter)
    assert (done[2], done[6]) == (True, True)
    for owner in (writer.id, reader.id):
        expected = _kept(_reference(meter, kept, owner), now)
        assert _table(meter, kept, owner) == expected
        assert _kept(_table(meter, live, owner), now) == expected
    assert _kept_from(300, now) > summary.ms_of(moments[0])
    assert all(ts >= _kept_from(length, now) for length, ts in _table(meter, kept, writer.id))
    assert _file_table(meter, other, "seat-a") == _kept(_file_reference(meter, other, "seat-a"), now)
    assert _kept(_file_table(meter, device, "seat-a"), now) == _file_table(meter, other, "seat-a")
    assert _xmins(meter, live) == written
    # the newest samples' rows: those of the write path, per owner, per device and read or never read
    assert _newest_table(meter) == _newest_expected(meter)
    assert {row[1] for row in _newest_table(meter) if row[0] == kept} == {writer.id, reader.id}
    # once done, a step finds nothing and a pass of the job reads only the cursor
    with transaction(keys.hub.pool) as connection:
        assert steps.fill(connection, now) is None
    assert jobs.fill_steps(keys.hub) == 0
    assert "subscriptions.fill_steps" in [job.name for job in jobs.JOBS]


def test_a_step_of_the_backfill_leaves_a_held_record_or_token_file_and_keeps_its_cursor(keys: Keys) -> None:
    """To-do of Review 1 of #3046 at 959f4cd2: while a request holds the lock of `steps.STEP_LOCK` of the record (token
    file) whose samples a step of the backfill would write, the step tries that lock without waiting, writes nothing,
    leaves its cursor where it was and answers None; the next step, once the request committed, does that step."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    record = _further(meter, writer)
    device = new_id()
    rng = random.Random(30464)
    now = meter.hub.clock()
    start = bucket_start(now) - timedelta(hours=5)
    for minutes in (3, 70, 140):
        moment = start + timedelta(minutes=minutes, seconds=rng.randint(0, 200))
        _raw(meter, record, writer.id, moment, _record_sample(rng, moment, meter.low.id))
        meter.execute(INSERT_FILE, device, "seat-a", bucket_start(moment), moment, Jsonb(_entry(rng, moment, True)))
    _start(meter)
    meter.execute("UPDATE hub.subscription_step_fill SET record_id = %s WHERE id = 1", record)
    for kind in ("record", "file"):
        if kind == "file":  # the records are done; the cursor at the token file
            meter.execute(
                "UPDATE hub.subscription_step_fill SET records_done = true, device_id = %s, label = 'seat-a'"
                " WHERE id = 1",
                device,
            )
        before = _cursor(meter)
        # the record's first reading, which made it, wrote its own steps through the write path
        rows = (_table(meter, record, writer.id), _file_table(meter, device, "seat-a"))
        with transaction(keys.hub.pool) as holding:  # a request of the record (the token file), not committed
            if kind == "record":
                steps.lock_record(holding, UUID(record))
            else:
                steps.lock_file(holding, UUID(device), "seat-a")
            with transaction(keys.hub.pool) as connection:
                assert steps.fill(connection, now) is None  # tries the lock without waiting, or it would never return
            assert _cursor(meter) == before
            assert (_table(meter, record, writer.id), _file_table(meter, device, "seat-a")) == rows  # nothing written
        with transaction(keys.hub.pool) as connection:
            written = steps.fill(connection, now)
        assert written is not None
        assert written > 0
        assert _cursor(meter) != before
        if kind == "record":
            found, reference = _table(meter, record, writer.id), _reference(meter, record, writer.id)
        else:
            found, reference = _file_table(meter, device, "seat-a"), _file_reference(meter, device, "seat-a")
        assert found != rows[0 if kind == "record" else 1]
        assert found.items() <= reference.items()  # the steps of the stored samples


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
    device = new_id()
    for index in range(10):
        moment = start + timedelta(minutes=40 * index, seconds=rng.randint(0, 250))
        meter.execute(INSERT_FILE, device, "seat-a", bucket_start(moment), moment, Jsonb(_entry(rng, moment, True)))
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
    assert _file_table(meter, device, "seat-a") == _kept(_file_reference(meter, device, "seat-a"), now)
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
    assert _cursor(meter)[6] is False
    for _ in range(10):
        pauses.clear()
        jobs.fill_steps(keys.hub, sleep=pauses.append)
        if len(pauses) < jobs.FILL_STEPS:
            break
    assert len(pauses) < jobs.FILL_STEPS  # the pass whose step found nothing left
    assert _cursor(meter)[6] is True
    pauses.clear()
    assert jobs.fill_steps(keys.hub, sleep=pauses.append) == 0
    assert pauses == []
    for record in records:
        assert _table(meter, record, writer.id) == _kept(_reference(meter, record, writer.id), now)


def test_the_backfill_finds_the_read_sample_before_a_token_file_sample_never_read(keys: Keys) -> None:
    """A token file whose sample before the oldest kept step was never read (the first step looks up the read one
    before it, `FILE_BEFORE_READ`) and whose steps end after a sample never read (the next step reads the read one by
    the bucket the cursor keeps, `FILE_SAMPLE`): the steps are those of the reference."""
    meter = keys.bill.meter
    rng = random.Random(71)
    now = meter.hub.clock()
    oldest = steps.kept_from(steps.STEPS[-1], now)  # where the backfill starts
    device = new_id()
    moments = [(oldest - timedelta(hours=2, seconds=11), True), (oldest - timedelta(hours=1, seconds=23), False)]
    for index, read in enumerate((True, False, False, True, False, True)):
        moments.append((bucket_start(now) - timedelta(hours=6 - index) + timedelta(seconds=rng.randint(0, 250)), read))
    for moment, read in moments:
        meter.execute(INSERT_FILE, device, "seat-a", bucket_start(moment), moment, Jsonb(_entry(rng, moment, read)))
    meter.execute("DELETE FROM hub.subscription_step_fill")
    meter.execute("INSERT INTO hub.subscription_step_fill (id, records_done) VALUES (1, true)")
    assert _fill(keys, now, samples=2) > 3
    assert _file_table(meter, device, "seat-a") == _kept(_file_reference(meter, device, "seat-a"), now)


def test_the_backfill_of_a_hub_without_samples_is_done_at_once(keys: Keys) -> None:
    """A fresh or restored hub without any sample: the first step finds no record and marks the records done, the
    second finds no token file and marks the steps done, two more do the same for the newest samples; then a step finds
    nothing."""
    meter = keys.bill.meter
    now = meter.hub.clock()
    meter.execute("DELETE FROM hub.subscription_sample")
    meter.execute("DELETE FROM hub.operator_sample")
    meter.execute("DELETE FROM hub.subscription_step_fill")
    _start(meter)
    with transaction(keys.hub.pool) as connection:
        assert steps.fill(connection, now) == 0
        # its commit does not wait for the disk (ADR-1191); the setting ends with the transaction
        assert connection.execute("SHOW synchronous_commit").fetchone() == ("off",)
    assert _cursor(meter) == (None, None, True, None, None, None, False)
    with transaction(keys.hub.pool) as connection:
        assert steps.fill(connection, now) == 0
    assert _cursor(meter) == (None, None, True, None, None, None, True)
    # then the newest samples the same way: no record, no token file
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
    records before token files, a file whose newest sample was never read with its newest read one too; a row a live
    sample wrote meanwhile stays."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    rng = random.Random(83)
    now = meter.hub.clock()
    records = [_further(meter, writer) for _ in range(5)]
    for record in records:
        for minutes in (400, 90, 7):
            moment = now - timedelta(minutes=minutes, seconds=rng.randint(0, 250))
            _raw(meter, record, writer.id, moment, _record_sample(rng, moment, meter.low.id))
    for label, reads in (("seat-a", (True, False)), ("seat-b", (False, True)), ("seat-c", (False, False))):
        for minutes, read in zip((200, 30), reads, strict=True):
            moment = now - timedelta(minutes=minutes)
            entry = {**_entry(rng, moment, read), "name": label}
            meter.execute(INSERT_FILE, keys.issuer.id, label, bucket_start(moment), moment, Jsonb(entry))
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
    assert len(_newest_table(meter)) == 5 + 4
    assert jobs.fill_steps(keys.hub) == 0


def _token_file(keys: Keys, rng: random.Random, start: datetime, *, newest: bool) -> str:
    """Two read samples of a device's token file kept before the write path, and the cursor at the steps of the token
    files (`newest`: at the rows of their newest samples)."""
    meter, device = keys.bill.meter, str(keys.issuer.id)
    for minutes in (0, 30):
        moment = start + timedelta(minutes=minutes, seconds=20)
        meter.execute(INSERT_FILE, device, "seat-a", bucket_start(moment), moment, Jsonb(_entry(rng, moment, True)))
    meter.execute("DELETE FROM hub.subscription_step_fill")
    meter.execute(
        "INSERT INTO hub.subscription_step_fill (id, records_done, done, newest_records_done)"
        " VALUES (1, true, %s, true)",
        newest,
    )
    return device


@pytest.mark.parametrize("newest", [False, True])
def test_a_read_sample_replaced_during_a_step_of_the_backfill_leaves_no_row(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, newest: bool
) -> None:
    """Review 2 of #2721: a step read a token file's read sample; before it writes, a sample never read replaces that
    one and commits. Rows of the replaced sample would beat every later one never read, so the step writes nothing and
    keeps its cursor; the next one writes what the stored samples give."""
    meter, rng, now = keys.bill.meter, random.Random(97), keys.hub.clock()
    start = bucket_start(now) - timedelta(hours=2)
    device = _token_file(keys, rng, start, newest=newest)
    hold = steps._hold_file
    answers: list[bool] = []

    def replaced_before(*args: Any) -> bool:
        if not answers:
            moment = start + timedelta(minutes=30, seconds=90)
            with transaction(keys.hub.pool) as push:
                assert history.store_file_sample(push, UUID(device), "seat-a", moment, _entry(rng, moment, False))
        answers.append(hold(*args))
        return answers[-1]

    monkeypatch.setattr(steps, "_hold_file", replaced_before)
    _fill(keys, now, samples=100)
    assert answers[:2] == [False, True]
    if not newest:
        assert _file_table(meter, device, "seat-a") == _kept(_file_reference(meter, device, "seat-a"), now)
    assert _newest_table(meter) == _newest_expected(meter)


@pytest.mark.parametrize("newest", [False, True])
def test_a_step_of_the_backfill_writes_nothing_while_a_push_of_the_device_runs(keys: Keys, newest: bool) -> None:
    """The push holds the device's `hub.device_stream` row until its commit (`agent_hub.outbox.process`): a step does
    not wait for it, writes nothing and leaves the cursor; after the commit it goes on."""
    meter, rng, now = keys.bill.meter, random.Random(101), keys.hub.clock()
    device = _token_file(keys, rng, bucket_start(now) - timedelta(hours=2), newest=newest)
    meter.execute(
        "INSERT INTO hub.device_stream (device_id, last_origin_seq) VALUES (%s, 0) ON CONFLICT (device_id) DO NOTHING",
        device,
    )
    cursor = "SELECT * FROM hub.subscription_step_fill"
    before = meter.rows(cursor)
    with transaction(keys.hub.pool) as push:
        push.execute("SELECT 1 FROM hub.device_stream WHERE device_id = %s FOR UPDATE", (device,))
        with transaction(keys.hub.pool) as connection:
            assert steps.fill(connection, now) == 0
    assert meter.rows(cursor) == before
    assert _file_table(meter, device, "seat-a") == {}
    assert _newest_table(meter) == []
    _fill(keys, now, samples=100)
    assert _newest_table(meter) == _newest_expected(meter) != []


def test_the_check_after_a_start_brings_the_newest_rows_up_to_samples_an_older_hub_stored(keys: Keys) -> None:
    """ADR-906 section 12, invariant 6: a hub of the release before the newest rows runs once more (a rollback) and
    keeps samples without them - a newer one of a known record, the first of a new one, and one never read in place of
    a token file's newest read one. The backfill is done, so it does not see them; the check of the next start does, one
    pair per step, and the second round changes nothing."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    rng = random.Random(107)
    now = meter.hub.clock()
    known, new = _further(meter, writer), _further(meter, writer)
    device = UUID(str(keys.issuer.id))
    first = bucket_start(now) - timedelta(hours=3)
    assert _store(keys, known, writer.id, first, _record_sample(rng, first, meter.low.id))
    for minutes in (0, 60):
        moment = first + timedelta(minutes=minutes, seconds=20)
        with transaction(keys.hub.pool) as connection:
            assert history.store_file_sample(connection, device, "seat-a", moment, _entry(rng, moment, True))
    _fill(keys, now, samples=100)
    assert _newest_table(meter) == _newest_expected(meter)
    # the older hub's writes
    for record, minutes in ((known, 90), (new, 100)):
        moment = first + timedelta(minutes=minutes)
        _raw(meter, record, writer.id, moment, _record_sample(rng, moment, meter.low.id))
    replacing = first + timedelta(minutes=60, seconds=50)
    meter.execute(
        "UPDATE hub.operator_sample SET at = %s, entry = %s WHERE label = 'seat-a' AND bucket = %s",
        replacing,
        Jsonb(_entry(rng, replacing, False)),
        bucket_start(replacing),
    )
    assert _newest_table(meter) != _newest_expected(meter)
    assert jobs.fill_steps(keys.hub) == 0
    pauses: list[float] = []
    check = jobs.NewestCheck()
    # two records; the read row of before the replaced sample and the row of the one never read
    assert check(keys.hub, sleep=pauses.append) == 4
    assert _newest_table(meter) == _newest_expected(meter)
    assert check.place.done
    # each pair, and the end of the records and of the token files; the same again over the rows themselves
    assert pauses == [jobs.FILL_PAUSE_SECONDS] * 10
    assert check(keys.hub, sleep=pauses.append) == 0
    assert len(pauses) == 10
    # after the next start: the same rows, none written
    assert jobs.NewestCheck()(keys.hub, sleep=pauses.append) == 0
    [job] = [job for job in jobs.JOBS if job.name == "subscriptions.check_newest"]
    assert (job.at_start, type(job.run)) == (False, jobs.NewestCheck)


def test_the_check_of_the_newest_rows_waits_for_a_push_and_stops_at_its_steps(
    keys: Keys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While a push of the device runs a step of the check writes nothing and stays at its place; a pass ends after
    `CHECK_STEPS` steps and the next one goes on. The rows of a file no read sample is left of go."""
    meter, rng, now = keys.bill.meter, random.Random(109), keys.hub.clock()
    device = _token_file(keys, rng, bucket_start(now) - timedelta(hours=2), newest=True)
    meter.execute(
        "INSERT INTO hub.device_stream (device_id, last_origin_seq) VALUES (%s, 0) ON CONFLICT (device_id) DO NOTHING",
        device,
    )
    _fill(keys, now, samples=100)
    assert [row[2] for row in _newest_table(meter)] == [True]
    entry = _entry(rng, now, False)
    meter.execute("UPDATE hub.operator_sample SET at = at + interval '9 seconds', entry = %s", Jsonb(entry))
    monkeypatch.setattr(jobs, "CHECK_STEPS", 2)
    check = jobs.NewestCheck()
    with transaction(keys.hub.pool) as push:
        push.execute("SELECT 1 FROM hub.device_stream WHERE device_id = %s FOR UPDATE", (device,))
        pauses: list[float] = []
        assert check(keys.hub, sleep=pauses.append) == 0
    assert len(pauses) == 1  # the held step ended the pass
    assert check.place == steps.Checked(stage=1)
    assert check(keys.hub, sleep=lambda _seconds: None) == 1
    assert check.place == steps.Checked(stage=2)
    assert check(keys.hub, sleep=lambda _seconds: None) == 0
    assert check.place.stage == 3
    assert check(keys.hub, sleep=lambda _seconds: None) == 0
    assert check.place.done
    assert _newest_table(meter) == _newest_expected(meter)
    assert meter.rows("SELECT read FROM hub.operator_newest") == [(False,)]


@pytest.mark.parametrize("backfill", [False, True])
def test_a_read_sample_pushed_during_a_step_of_the_newest_rows_keeps_its_row(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, backfill: bool
) -> None:
    """Review 1 of #2958: a step read a token file's newest sample; before it takes the device's row, a push stores a
    newer read one in a new bucket and commits its row. The step leaves that row: its sample is stored."""
    meter, rng, now = keys.bill.meter, random.Random(113), keys.hub.clock()
    start = bucket_start(now) - timedelta(hours=2)
    device = _token_file(keys, rng, start, newest=True)
    if not backfill:
        _fill(keys, now, samples=100)
    pushed = start + timedelta(minutes=60, seconds=20)
    hold = steps._hold_file
    held: list[bool] = []

    def pushed_before(*args: Any) -> bool:
        if not held:
            with transaction(keys.hub.pool) as push:
                assert history.store_file_sample(push, UUID(device), "seat-a", pushed, _entry(rng, pushed, True))
        held.append(hold(*args))
        return held[-1]

    monkeypatch.setattr(steps, "_hold_file", pushed_before)
    with transaction(keys.hub.pool) as connection:
        if backfill:
            assert steps.fill(connection, now) == 0
        else:
            assert steps.check_newest(connection, steps.Checked(stage=1))[1] == 0
    assert held == [True]
    assert meter.rows("SELECT read, at FROM hub.operator_newest") == [(True, pushed)]
    assert _newest_table(meter) == _newest_expected(meter)


def test_the_check_after_a_start_removes_the_newest_rows_without_a_sample(keys: Keys) -> None:
    """ADR-906 section 12, invariant 6: a hub of the release before the newest rows deletes the samples of a former
    owner, or of a token file, without their rows. The check removes them, waits for a push of the device, and leaves
    the rows of every pair with a sample."""
    meter = keys.bill.meter
    writer, reader = meter.scene.writer, meter.scene.reader
    rng, now = random.Random(127), meter.hub.clock()
    record, device = _further(meter, reader), str(keys.issuer.id)
    for owner, hours in ((reader, 3), (writer, 1)):
        meter.execute("UPDATE hub.credential SET owner_id = %s WHERE id = %s", owner.id, record)
        moment = now - timedelta(hours=hours)
        assert _store(keys, record, owner.id, moment, _record_sample(rng, moment, meter.low.id))
    for label in ("seat-a", "seat-b"):
        for minutes, read in ((90, True), (30, False)):
            moment = now - timedelta(minutes=minutes)
            entry = {**_entry(rng, moment, read), "name": label}
            with transaction(keys.hub.pool) as connection:
                assert history.store_file_sample(connection, UUID(device), label, moment, entry)
    meter.execute(
        "INSERT INTO hub.device_stream (device_id, last_origin_seq) VALUES (%s, 0) ON CONFLICT (device_id) DO NOTHING",
        device,
    )
    _start(meter)
    _fill(keys, now, samples=100)
    assert len(_newest_table(meter)) == 2 + 4
    # the older hub's deletions
    meter.execute("DELETE FROM hub.subscription_sample WHERE owner_id = %s", reader.id)
    meter.execute("DELETE FROM hub.operator_sample WHERE label = 'seat-b'")
    with transaction(keys.hub.pool) as push:
        push.execute("SELECT 1 FROM hub.device_stream WHERE device_id = %s FOR UPDATE", (device,))
        place = steps.Checked(stage=3, device=UUID(device), label="seat-a")
        with transaction(keys.hub.pool) as connection:
            assert steps.check_newest(connection, place) == (place, 0)
    check = jobs.NewestCheck()
    assert check(keys.hub, sleep=lambda _seconds: None) == 1 + 2
    assert check.place.done
    assert _newest_table(meter) == _newest_expected(meter)
    assert len(_newest_table(meter)) == 1 + 2


@pytest.mark.parametrize(
    ("kind", "minutes"), [("record", 30), ("file", 30), ("record", 120)], ids=["record", "file", "late record"]
)
def test_a_sample_stored_while_the_check_removes_a_row_keeps_the_row(
    keys: Keys, monkeypatch: pytest.MonkeyPatch, kind: str, minutes: int
) -> None:
    """Review 2 of #2958: a step found no sample of a pair with newest rows; before it holds the record's row, or the
    device's, a sample of the pair is stored and commits. The step looks again and leaves the rows, also the row of a
    record whose new sample is older than it."""
    meter, rng, now = keys.bill.meter, random.Random(131), keys.hub.clock()
    writer, device = meter.scene.writer, UUID(str(keys.issuer.id))
    record = _further(meter, writer)
    stage, name = (2, "_hold_record_row") if kind == "record" else (3, "_hold_file")

    def store(minutes: int) -> None:
        moment = now - timedelta(minutes=minutes)
        if kind == "record":
            assert _store(keys, record, writer.id, moment, _record_sample(rng, moment, meter.low.id))
            return
        with transaction(keys.hub.pool) as connection:
            assert history.store_file_sample(connection, device, "seat-a", moment, _entry(rng, moment, True))

    store(90)
    _start(meter)
    _fill(keys, now, samples=100)
    meter.execute("DELETE FROM hub.subscription_sample")
    meter.execute("DELETE FROM hub.operator_sample")
    hold = getattr(steps, name)
    held: list[bool] = []

    def stored_before(*args: Any) -> bool:
        store(minutes)
        held.append(hold(*args))
        return held[-1]

    with monkeypatch.context() as patch:
        patch.setattr(steps, name, stored_before)
        with transaction(keys.hub.pool) as connection:
            place, changed = steps.check_newest(connection, steps.Checked(stage))
    assert (changed, held) == (0, [True])
    assert place != steps.Checked(stage)
    kept = meter.rows("SELECT at FROM hub.subscription_newest UNION ALL SELECT at FROM hub.operator_newest")
    assert len(kept) == 1
    if minutes == 30:
        assert len(_newest_table(meter)) == 1
        assert _newest_table(meter) == _newest_expected(meter)
    # without a sample the same step removes the row
    meter.execute("DELETE FROM hub.subscription_sample")
    meter.execute("DELETE FROM hub.operator_sample")
    with transaction(keys.hub.pool) as connection:
        assert steps.check_newest(connection, steps.Checked(stage))[1] == 1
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
    check.place = steps.Checked(stage=2)
    with suppress(_Undone), transaction(keys.hub.pool) as connection:
        write(connection)
        assert check(keys.hub, sleep=lambda _seconds: None) == 0
        assert check.place == steps.Checked(stage=2)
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

    def after_the_step(sample: summary.Sample) -> dict[str, Any]:
        with transaction(keys.hub.pool) as connection:
            removed.append(steps.check_newest(connection, steps.Checked(stage=2))[1])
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


def _unpacked(meter: Meter) -> None:
    """The token files' steps back in `hub.operator_step`, as a hub before the packed rows kept them."""
    meter.execute(
        "INSERT INTO hub.operator_step (device_id, label, step, ts, at, read, general, fable)"
        f" SELECT device_id, label, step, ts, at, read, general, fable FROM {FILE_STEPS} s"
    )
    meter.execute("DELETE FROM hub.operator_course")


def test_the_migration_repairs_the_rows_a_backfill_left_of_a_replaced_sample(
    keys: Keys, migrated_db: HubDatabase
) -> None:
    """Rows a hub before the repair left in `hub.operator_step`: those of a read sample whose bucket holds one never
    read now. The migration removes them and lets the backfill do the token files again; a file without such a row
    keeps every row, a read sample that reached the end of its retention keeps its rows, and a hub without a wrong row
    keeps its cursor. The migration of the packed rows then moves what is left (20261226203500_subscription_course),
    and the backfill writes the token files again into the packed rows."""
    meter, rng, now = keys.bill.meter, random.Random(103), keys.hub.clock()
    start = bucket_start(now) - timedelta(hours=3)
    device = str(keys.issuer.id)
    meter.execute("DELETE FROM hub.subscription_step_fill")
    _start(meter)
    for label in ("seat-a", "seat-b"):
        for minutes in (0, 40, 90):
            moment = start + timedelta(minutes=minutes, seconds=20)
            entry = {**_entry(rng, moment, minutes < 90), "name": label}
            with transaction(keys.hub.pool) as connection:
                assert history.store_file_sample(connection, UUID(device), label, moment, entry)
    _fill(keys, now, samples=100)
    packed = _file_table(meter, device, "seat-b")
    _unpacked(meter)
    right = "SELECT s.*, s.xmin::text FROM hub.operator_step s WHERE label = 'seat-b' ORDER BY step, ts"
    cursor, kept = meter.rows("SELECT * FROM hub.subscription_step_fill"), meter.rows(right)
    text = REPAIR.read_text(encoding="utf-8")
    meter.execute(text)
    assert meter.rows("SELECT * FROM hub.subscription_step_fill") == cursor
    # the state the old backfill left: the sample is replaced, its rows are there
    replaced, moment = start + timedelta(minutes=40, seconds=20), start + timedelta(minutes=40, seconds=50)
    meter.execute(
        "UPDATE hub.operator_sample SET at = %s, entry = %s WHERE label = 'seat-a' AND at = %s",
        moment,
        Jsonb(_entry(rng, moment, False)),
        replaced,
    )
    # and a read sample of the other file that is gone with its retention
    meter.execute("DELETE FROM hub.operator_sample WHERE label = 'seat-b' AND at = %s", start + timedelta(seconds=20))
    meter.execute(text)
    done = "SELECT records_done, done, newest_records_done, newest_done FROM hub.subscription_step_fill"
    assert meter.rows(done) == [(True, False, True, False)]
    assert meter.rows(right) == kept
    # the move of the packed rows: the steps the repair left, packed, and the step table empty (as the owner, which
    # runs the migrations: the writer may not empty a table)
    with migrated_db.admin() as admin:
        admin.execute(MOVE)
    assert meter.rows("SELECT count(*) FROM hub.operator_step") == [(0,)]
    assert _file_table(meter, device, "seat-b") == packed
    assert _file_table(meter, device, "seat-a") != _kept(_file_reference(meter, device, "seat-a"), now)
    _fill(keys, now, samples=100)
    assert _file_table(meter, device, "seat-a") == _kept(_file_reference(meter, device, "seat-a"), now)
    assert _newest_table(meter) == _newest_expected(meter)
    assert _file_table(meter, device, "seat-b") == packed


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
    rows, that code stores samples without writing the packed rows. A read sample of a token file that a sample never
    read replaced in its bucket meanwhile kept its steps in the packed rows, and a reset of the cursor alone left them
    there, because an element keeps a read sample against one never read. The statement of the roll forward
    (`steps.ROLL_FORWARD`, quoted in ADR-3046 decision 5) empties the packed rows first: the backfill then writes the
    steps the stored samples give, of the token file and of a record whose sample came during the rollback."""
    meter, rng, now = keys.bill.meter, random.Random(3046), keys.hub.clock()
    writer = meter.scene.writer
    start = bucket_start(now) - timedelta(hours=3)
    device, record = new_id(), _further(meter, writer)
    meter.execute("DELETE FROM hub.subscription_step_fill")
    _start(meter)
    for minutes in (0, 40, 90):
        moment = start + timedelta(minutes=minutes, seconds=20)
        with transaction(keys.hub.pool) as connection:
            assert history.store_file_sample(connection, UUID(device), "seat-a", moment, _entry(rng, moment, True))
        assert _store(keys, record, writer.id, moment, _record_sample(rng, moment, meter.low.id))
    _fill(keys, now, samples=100)
    assert _file_table(meter, device, "seat-a") == _kept(_file_reference(meter, device, "seat-a"), now)
    # the rollback: the previous code replaces the read sample of minute 40 by one never read in its bucket, and keeps a
    # new sample of the record, without a packed row for either
    replaced, moment = start + timedelta(minutes=40, seconds=20), start + timedelta(minutes=40, seconds=50)
    meter.execute(
        "UPDATE hub.operator_sample SET at = %s, entry = %s WHERE device_id = %s AND at = %s",
        moment,
        Jsonb(_entry(rng, moment, False)),
        device,
        replaced,
    )
    later = start + timedelta(minutes=150, seconds=20)
    _raw(meter, record, writer.id, later, _record_sample(rng, later, meter.low.id))
    # the reset of the cursor alone leaves the steps of the replaced sample
    meter.execute(CURSOR_ONLY)
    _fill(keys, now, samples=100)
    assert _file_table(meter, device, "seat-a") != _kept(_file_reference(meter, device, "seat-a"), now)
    stale = "SELECT count(*) FROM hub.operator_course s, unnest(s.at) AS e(at) WHERE s.device_id = %s AND e.at = %s"
    assert meter.rows(stale, device, replaced)[0][0] > 0
    # the roll forward as ADR-3046 decision 5 names it, as the owner of the schema with the hub stopped
    assert steps.ROLL_FORWARD in ADR.read_text(encoding="utf-8")
    with migrated_db.admin() as admin:
        admin.execute(steps.ROLL_FORWARD)
    assert meter.rows("SELECT count(*) FROM hub.operator_course") == [(0,)]
    assert meter.rows("SELECT count(*) FROM hub.subscription_course") == [(0,)]
    _fill(keys, now, samples=100)
    assert meter.rows(stale, device, replaced) == [(0,)]
    assert _file_table(meter, device, "seat-a") == _kept(_file_reference(meter, device, "seat-a"), now)
    assert _table(meter, record, writer.id) == _kept(_reference(meter, record, writer.id), now)
    assert max(ts for _length, ts in _table(meter, record, writer.id)) >= summary.ms_of(later) - 300_000
