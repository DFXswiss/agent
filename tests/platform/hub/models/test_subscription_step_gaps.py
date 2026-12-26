"""U-HUB-subscriptions (the steps one request writes, migration 20261226092037_subscription_step_gap; ADR-1191: every
hub call within 100 ms): a kept sample writes in its request only the steps of each length near it (`steps.LIVE` on
each side of the step that holds it), whatever the gap before it, and names itself in `hub.subscription_step_gap` or
`hub.operator_step_gap` when it changes more; the job `subscriptions.fill_gaps` (`steps.fill_gap`) then writes every
step of it with the write path's own function. Every test compares what the request wrote with the computation from
every stored sample, and the table after the job with that computation and with the rows the write path gave before
the bound (`steps.record_rows`, `steps.file_rows` without it: the one function). The pruning of old samples
(`history.prune`) waits for the job: it keeps the samples of a record or token file with a gap row."""

from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.auth import jobs as auth_jobs
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.monitoring.rollup import bucket_start
from agent_hub.subscriptions import history, jobs, steps, summary
from tests.platform.hub.models.steps_support import drained
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_quotas import _subscription
from tests.platform.hub.models.test_subscription_history import _further
from tests.platform.hub.models.test_subscription_steps import (
    Steps,
    _file_reference,
    _file_table,
    _kept,
    _record_sample,
    _reference,
    _store,
    _table,
)
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.usage.support import Meter, window

BOUND = len(steps.STEPS) * steps.LIVE
"""The rows a sample without a later one writes in its request at most: 48."""
LATE_BOUND = len(steps.STEPS) * (2 * steps.LIVE - 1)
"""The rows a late sample writes in its request at most: 92."""


def _changed(before: Steps, after: Steps) -> set[tuple[int, int]]:
    """The steps a write added or changed."""
    return {key for key, value in after.items() if before.get(key) != value}


def _rows(found: dict[str, list[Any]]) -> Steps:
    """The rows of `steps.record_rows` / `steps.file_rows` in the form of the table."""
    return {
        (step, summary.ms_of(ts)): (summary.ms_of(at), general, fable)
        for step, ts, at, general, fable in zip(
            found["steps"], found["ts"], found["at"], found["general"], found["fable"], strict=True
        )
    }


def _gaps(meter: Meter) -> int:
    rows = meter.rows(
        "SELECT (SELECT count(*) FROM hub.subscription_step_gap) + (SELECT count(*) FROM hub.operator_step_gap)"
    )
    return int(rows[0][0])


def _entry(rng: random.Random, label: str, moment: datetime) -> dict[str, Any]:
    """A read entry of a token file of a snapshot, its resets spread over the next hours."""
    resets = format_time(moment + timedelta(minutes=rng.randint(5, 300)))
    windows = [window("five_hour", rng.randint(0, 100), resets), window("seven_day", rng.randint(0, 100))]
    return _subscription(label, "usable", windows=windows, fetched_at=format_time(moment))


def test_a_record_sample_after_90_days_writes_at_most_the_bound_and_the_job_the_rest(keys: Keys) -> None:
    """The defect of #2448 (merge blocker, ADR-1191): a sample 90 days after the one before wrote every kept step
    between them in its request (1,352 rows). It writes at most `BOUND`, each the one of every sample; the job writes
    the rest - exactly the rows the write path gave before the bound."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    record = _further(meter, writer)
    rng = random.Random(2792)
    clock = meter.hub.clock()
    first, second = bucket_start(clock) - timedelta(days=90) + timedelta(seconds=40), clock - timedelta(seconds=30)
    one, two = _record_sample(rng, first, meter.low.id), _record_sample(rng, second, meter.low.id)
    assert _store(keys, record, writer.id, first, one)
    before = _table(meter, record, writer.id)
    assert _store(keys, record, writer.id, second, two, drain=False)
    live = _table(meter, record, writer.id)
    changed = _changed(before, live)
    assert 0 < len(changed) <= BOUND
    reference = _reference(meter, record, writer.id)
    assert {key: live[key] for key in changed} == {key: reference[key] for key in changed}
    assert meter.rows("SELECT bucket FROM hub.subscription_step_gap WHERE credential_id = %s", record) == [
        (bucket_start(second),)
    ]
    assert drained(keys.hub) > 0
    found = _table(meter, record, writer.id)
    unbounded = _rows(steps.record_rows((first, *one), second, two, None, horizon=second))
    assert len(unbounded) > 10 * BOUND
    assert {key: found[key] for key in unbounded} == unbounded
    assert found == _kept(reference, second)
    assert _gaps(meter) == 0


def _pruned(keys: Keys, now: datetime) -> int:
    """One pass of the job `subscriptions.prune_history` at `now`; the samples it removed."""
    with transaction(keys.hub.pool) as connection:
        return history.prune(connection, now)


def test_the_pruning_keeps_the_sample_before_a_record_gap_until_the_job_wrote_its_steps(keys: Keys) -> None:
    """Review 2 of #2792 (merge blocker, harm regression): a sample more than the retention after the one before it
    leaves a gap; the pruning deleted that older sample before the job's pass, and the job then deleted the gap row
    without writing the steps the older sample holds (before #2792 the request wrote them at once). The pruning keeps a
    record's samples while it has a gap row, so the job writes every step as the write path gave it before the bound,
    and the next pruning takes the old sample."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    record = _further(meter, writer)
    rng = random.Random(27921)
    clock = meter.hub.clock()
    first = bucket_start(clock) - history.RETENTION - timedelta(days=1) + timedelta(seconds=40)
    second = clock - timedelta(seconds=30)
    one, two = _record_sample(rng, first, meter.low.id), _record_sample(rng, second, meter.low.id)
    assert _store(keys, record, writer.id, first, one)
    assert _store(keys, record, writer.id, second, two, drain=False)
    assert _gaps(meter) == 1
    reference = _reference(meter, record, writer.id)
    assert _pruned(keys, clock) == 0
    assert meter.rows("SELECT at FROM hub.subscription_sample WHERE credential_id = %s ORDER BY at", record) == [
        (first,),
        (second,),
    ]
    assert drained(keys.hub) > 0
    found = _table(meter, record, writer.id)
    unbounded = _rows(steps.record_rows((first, *one), second, two, None, horizon=second))
    assert len(unbounded) > 10 * BOUND
    assert {key: found[key] for key in unbounded} == unbounded
    assert found == _kept(reference, second)
    assert _gaps(meter) == 0
    # the next pass takes the old sample and leaves the steps
    assert _pruned(keys, clock) == 1
    assert meter.rows("SELECT at FROM hub.subscription_sample WHERE credential_id = %s", record) == [(second,)]
    assert _table(meter, record, writer.id) == found


def test_the_pruning_keeps_the_sample_before_a_token_file_gap_until_the_job_wrote_its_steps(keys: Keys) -> None:
    """The same of a device's token file (`history.PRUNE_OPERATOR`): its samples stay while it has a gap row."""
    meter = keys.bill.meter
    rng = random.Random(27922)
    device, label = new_id(), "seat-a"
    clock = meter.hub.clock()
    # whole seconds: the snapshot names its time as text (`fetched_at`), which the hub keeps as the sample's time
    first = bucket_start(clock) - history.RETENTION - timedelta(days=1) + timedelta(seconds=20)
    second = bucket_start(clock) - timedelta(seconds=290)
    old, new = _entry(rng, label, first), _entry(rng, label, second)
    with transaction(keys.hub.pool) as connection:
        history.record_operator(connection, UUID(device), [old], first)
    drained(keys.hub)
    with transaction(keys.hub.pool) as connection:
        history.record_operator(connection, UUID(device), [new], second)
    assert _gaps(meter) == 1
    reference = _file_reference(meter, device, label)
    assert _pruned(keys, clock) == 0
    samples = "SELECT at FROM hub.operator_sample WHERE device_id = %s AND label = %s ORDER BY at"
    assert meter.rows(samples, device, label) == [(first,), (second,)]
    assert drained(keys.hub) > 0
    found = _file_table(meter, device, label)
    unbounded = _rows(steps.file_rows((first, old), (first, old), second, new, None, horizon=second))
    assert len(unbounded) > 10 * BOUND
    assert {key: found[key] for key in unbounded} == unbounded
    assert found == _kept(reference, second)
    assert _gaps(meter) == 0
    # the next pass takes the old sample, the new one is within the retention
    assert _pruned(keys, clock) == 1
    assert meter.rows(samples, device, label) == [(second,)]
    assert _file_table(meter, device, label) == found


def test_a_snapshot_of_ten_token_files_after_90_days_writes_at_most_the_bound_per_file(keys: Keys) -> None:
    """The measured case of the defect: one snapshot of ten token files of a device (`history.record_operator`, the
    `operator_quota` item of `POST /v1/device/outbox`) 90 days after the one before. Each file writes at most `BOUND`
    rows in the request and names its sample; the job completes every file as the write path gave it before."""
    meter = keys.bill.meter
    rng = random.Random(2448)
    device = new_id()
    labels = [f"seat-{index}" for index in range(10)]
    clock = meter.hub.clock()
    # whole seconds: the snapshot names its time as text (`fetched_at`), which the hub keeps as the sample's time
    first = bucket_start(clock) - timedelta(days=90) + timedelta(seconds=20)
    second = bucket_start(clock) - timedelta(seconds=290)
    snapshots = {moment: [_entry(rng, label, moment) for label in labels] for moment in (first, second)}
    with transaction(keys.hub.pool) as connection:
        history.record_operator(connection, UUID(device), snapshots[first], first)
    drained(keys.hub)
    before = {label: _file_table(meter, device, label) for label in labels}
    with transaction(keys.hub.pool) as connection:
        history.record_operator(connection, UUID(device), snapshots[second], second)
    for label in labels:
        live = _file_table(meter, device, label)
        changed = _changed(before[label], live)
        assert 0 < len(changed) <= BOUND, label
        reference = _file_reference(meter, device, label)
        assert {key: live[key] for key in changed} == {key: reference[key] for key in changed}, label
    assert _gaps(meter) == len(labels)
    drained(keys.hub)
    for index, label in enumerate(labels):
        found = _file_table(meter, device, label)
        old, new = snapshots[first][index], snapshots[second][index]
        unbounded = _rows(steps.file_rows((first, old), (first, old), second, new, None, horizon=second))
        assert {key: found[key] for key in unbounded} == unbounded, label
        assert found == _kept(_file_reference(meter, device, label), second), label
    assert _gaps(meter) == 0


def test_a_late_sample_writes_at_most_the_bound_on_both_sides_and_the_job_the_rest(keys: Keys) -> None:
    """A sample between two that lie 60 days apart: it changes the steps from the one before it to the one after it;
    the request writes those near it on both sides, at most `LATE_BOUND`, the job the rest."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    record = _further(meter, writer)
    rng = random.Random(61)
    clock = meter.hub.clock()
    oldest, newest = clock - timedelta(days=60, seconds=11), clock - timedelta(seconds=50)
    for moment in (oldest, newest):
        assert _store(keys, record, writer.id, moment, _record_sample(rng, moment, meter.low.id))
    before = _table(meter, record, writer.id)
    late = clock - timedelta(days=30, seconds=7)
    assert _store(keys, record, writer.id, late, _record_sample(rng, late, meter.low.id), drain=False)
    live = _table(meter, record, writer.id)
    changed = _changed(before, live)
    assert 0 < len(changed) <= LATE_BOUND
    late_ms = summary.ms_of(late)
    assert all(live[key][0] == late_ms for key in changed)
    assert len(changed) > len(steps.STEPS)  # not only the steps that hold it: those after it as well
    assert _gaps(meter) == 1
    drained(keys.hub)
    assert _table(meter, record, writer.id) == _kept(_reference(meter, record, writer.id), newest)


def test_a_pass_of_the_job_completes_at_most_its_samples_each_with_a_pause(keys: Keys) -> None:
    """The job itself: a pass completes `GAP_STEPS` samples with the pause after each and stops there, the next one the
    rest and ends early; a bucket without a sample any more only loses its row; with no row a step finds nothing."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    rng = random.Random(73)
    clock = meter.hub.clock()
    records = [_further(meter, writer) for _ in range(jobs.GAP_STEPS + 3)]
    newest = clock - timedelta(seconds=40)
    for moment, drain in ((clock - timedelta(days=2, seconds=5), True), (newest, False)):
        for record in records:
            assert _store(keys, record, writer.id, moment, _record_sample(rng, moment, meter.low.id), drain=drain)
    assert _gaps(meter) == len(records)
    assert "subscriptions.fill_gaps" in [job.name for job in jobs.JOBS]
    pauses: list[float] = []
    assert jobs.fill_gaps(keys.hub, sleep=pauses.append) > 0
    assert pauses == [jobs.FILL_PAUSE_SECONDS] * jobs.GAP_STEPS
    assert _gaps(meter) == 3
    pauses.clear()
    assert jobs.fill_gaps(keys.hub, sleep=pauses.append) > 0
    assert pauses == [jobs.FILL_PAUSE_SECONDS] * 3
    assert _gaps(meter) == 0
    for record in records:
        assert _table(meter, record, writer.id) == _kept(_reference(meter, record, writer.id), newest)
    gone = bucket_start(clock) - timedelta(days=200)
    meter.execute("INSERT INTO hub.subscription_step_gap (credential_id, bucket) VALUES (%s, %s)", records[0], gone)
    meter.execute(
        "INSERT INTO hub.operator_step_gap (device_id, label, bucket) VALUES (%s, 'seat-a', %s)", new_id(), gone
    )
    for _ in range(2):
        with transaction(keys.hub.pool) as connection:
            assert steps.fill_gap(connection) == 0
    assert _gaps(meter) == 0
    with transaction(keys.hub.pool) as connection:
        assert steps.fill_gap(connection) is None
    pauses.clear()
    assert jobs.fill_gaps(keys.hub, sleep=pauses.append) == 0
    assert pauses == []


def _replaced_during_a_step(keys: Keys, device: str, label: str, at: datetime, entry: dict[str, Any]) -> bool:
    """A request that keeps `entry` of the device's token file at `at` during a step of the job (`_during_a_step`)."""
    return _during_a_step(
        keys, lambda connection: history.store_file_sample(connection, UUID(device), label, at, entry)
    )


def _during_a_step(keys: Keys, request: Callable[[Any], bool]) -> bool:
    """A request (`request`, which keeps a sample in the connection it gets) holds its transaction open while a step of
    the job starts in another one, then commits; whether the step waited for the request (a lock not granted), after
    both ended without an error and the step took a gap row."""
    stored, release = threading.Event(), threading.Event()
    errors: list[BaseException] = []
    results: list[int | None] = []

    def replace() -> None:
        try:
            with transaction(keys.hub.pool) as connection:
                assert request(connection)
                stored.set()
                assert release.wait(30)
        except BaseException as error:  # handed to the test's thread
            errors.append(error)
            stored.set()

    def step() -> None:
        try:
            with transaction(keys.hub.pool) as connection:
                results.append(steps.fill_gap(connection))
        except BaseException as error:  # handed to the test's thread
            errors.append(error)

    replacer = threading.Thread(target=replace)
    replacer.start()
    assert stored.wait(30)
    worker = threading.Thread(target=step)
    worker.start()
    waited = False
    for _ in range(200):  # until the step waits for the request's row of the bucket
        if not worker.is_alive():
            break
        if keys.bill.meter.rows("SELECT count(*) FROM pg_locks WHERE NOT granted")[0][0]:
            waited = True
            break
        time.sleep(0.05)
    release.set()
    replacer.join(timeout=30)
    worker.join(timeout=30)
    assert not replacer.is_alive()
    assert not worker.is_alive()
    assert errors == []
    assert results == [results[0]]
    assert results[0] is not None
    return waited


def test_a_step_of_the_job_waits_for_a_request_that_replaces_the_sample_of_its_bucket(keys: Keys) -> None:
    """Review 2 of #2792 (merge blocker, harm data): a request replaces a read sample whose steps wait for the job with
    one never read of the same bucket and resets the steps that held it, while a step of the job is about to write the
    steps of that bucket. The step locks the bucket's sample, so it runs after the request has committed and writes the
    replacing sample's steps; before, it upserted the read sample's rows over the reset ones and deleted the gap row."""
    meter = keys.bill.meter
    rng = random.Random(2793)
    device, label = new_id(), "seat-a"
    clock = meter.hub.clock()
    first = bucket_start(clock) - timedelta(days=90) + timedelta(seconds=20)
    second = bucket_start(clock) - timedelta(seconds=290)
    replacing = second + timedelta(seconds=60)
    assert bucket_start(replacing) == bucket_start(second)
    with transaction(keys.hub.pool) as connection:
        history.record_operator(connection, UUID(device), [_entry(rng, label, first)], first)
    drained(keys.hub)
    with transaction(keys.hub.pool) as connection:
        history.record_operator(connection, UUID(device), [_entry(rng, label, second)], second)
    assert _gaps(meter) == 1
    unread = _subscription(label, "usable", windows=[window("five_hour", 40.0), window("seven_day", 50.0)])
    assert _replaced_during_a_step(keys, device, label, replacing, unread)
    drained(keys.hub)
    assert _gaps(meter) == 0
    assert _file_table(meter, device, label) == _kept(_file_reference(meter, device, label), replacing)


def test_a_step_of_the_job_waits_for_a_request_that_replaces_the_sample_before_its_gap(keys: Keys) -> None:
    """Review 2 of #2792 (merge blocker, harm data): a step of the job writes the steps after the sample before its
    gap's sample from that one; a request replaced it at the same time with other figures and had not committed, so the
    step read the old figures and its rows (the same time, other figures) overwrote those the request wrote. The step
    locks the sample before (`steps.HOLD_RECORD`) and reads it again, so it runs after the request and its rows are the
    replacing sample's - checked before the job takes the request's own gap row."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    record = _further(meter, writer)
    rng = random.Random(2981)
    clock = meter.hub.clock()
    first, second = bucket_start(clock) - timedelta(days=90) + timedelta(seconds=40), clock - timedelta(seconds=30)
    one, two = _record_sample(rng, first, meter.low.id), _record_sample(rng, second, meter.low.id)
    assert _store(keys, record, writer.id, first, one)
    assert _store(keys, record, writer.id, second, two, drain=False)
    assert _gaps(meter) == 1
    again = _record_sample(rng, first, meter.low.id)
    assert again != one

    def replace(connection: Any) -> bool:
        reading, state, fable = again
        return history.store_sample(
            connection,
            UUID(record),
            UUID(writer.id),
            kind="claude_subscription",
            primary=False,
            at=first,
            reading=reading,
            state=state,
            fable=fable,
        )

    assert _during_a_step(keys, replace)
    # the step took the gap of the second sample; the request's own gap row (of the first bucket) is still there
    assert meter.rows("SELECT bucket FROM hub.subscription_step_gap WHERE credential_id = %s", record) == [
        (bucket_start(first),)
    ]
    reference = _reference(meter, record, writer.id)
    assert _table(meter, record, writer.id) == _kept(reference, second)
    drained(keys.hub)
    assert _gaps(meter) == 0
    assert _table(meter, record, writer.id) == _kept(reference, second)


def test_the_deletion_of_a_former_owner_meets_a_step_of_the_job_in_progress(keys: Keys) -> None:
    """A step of the job that writes the steps of a record's former owner commits them before that owner's deletion
    (`auth.jobs.USER_ROWS`, an orphaned registration) deletes the owner's steps: the deletion deletes the gap rows of
    the owner's samples first, so it waits for the step that holds one, then sees and deletes its rows; nothing of the
    deleted owner is left, and a later step finds no gap of it."""
    meter = keys.bill.meter
    writer, reader = meter.scene.writer, meter.scene.reader
    record = _further(meter, writer)  # the writer's now, transferred from the reader
    rng = random.Random(83)
    clock = meter.hub.clock()
    moments = (clock - timedelta(days=3, seconds=9), clock - timedelta(hours=1, seconds=3))
    for moment in moments:
        values = _record_sample(rng, moment, meter.low.id)
        meter.execute(
            "INSERT INTO hub.subscription_sample (credential_id, owner_id, bucket, at, reading, state, fable_state)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s)",
            record,
            reader.id,
            bucket_start(moment),
            moment,
            *(Jsonb(value) for value in values),
        )
    gap = bucket_start(moments[1])
    meter.execute("INSERT INTO hub.subscription_step_gap (credential_id, bucket) VALUES (%s, %s)", record, gap)
    deletion = [s for s in auth_jobs.USER_ROWS if "subscription_step" in s or "subscription_sample" in s]
    errors: list[BaseException] = []

    def delete() -> None:
        try:
            with transaction(keys.hub.pool) as connection:
                for statement in deletion:
                    connection.execute(statement, {"user": reader.id})
        except BaseException as error:  # handed to the test's thread
            errors.append(error)

    thread = threading.Thread(target=delete)
    waited = False
    with transaction(keys.hub.pool) as connection:
        assert steps.fill_gap(connection)  # the former owner's steps, not yet committed
        thread.start()
        for _ in range(200):  # until the deletion waits for the step (or, without the gap rows' deletion, is done)
            if not thread.is_alive():
                break
            if meter.rows("SELECT count(*) FROM pg_locks WHERE NOT granted")[0][0]:
                waited = True
                break
            time.sleep(0.05)
    thread.join(timeout=30)
    assert not thread.is_alive()
    assert errors == []
    assert waited
    assert meter.rows("SELECT count(*) FROM hub.subscription_sample WHERE owner_id = %s", reader.id)[0][0] == 0
    assert _table(meter, record, reader.id) == {}
    assert _gaps(meter) == 0
    with transaction(keys.hub.pool) as connection:
        assert steps.fill_gap(connection) is None
    assert _table(meter, record, reader.id) == {}
