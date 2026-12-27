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
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.auth import jobs as auth_jobs
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.monitoring.rollup import bucket_start
from agent_hub.subscriptions import history, jobs, steps, summary
from tests.platform.hub.models.steps_support import FILE_STEPS, RECORD_STEPS, drained
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_quotas import _subscription
from tests.platform.hub.models.test_subscription_history import _further
from tests.platform.hub.models.test_subscription_steps import (
    Steps,
    _file_reference,
    _file_table,
    _kept,
    _kept_from,
    _record_sample,
    _reference,
    _store,
    _store_file,
    _table,
)
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.usage.support import Meter, window

BOUND = len(steps.STEPS) * steps.LIVE
"""The rows a sample without a later one writes in its request at most: 48."""
LATE_BOUND = len(steps.STEPS) * (2 * steps.LIVE - 1)
"""The rows a late sample writes in its request at most: 92."""
WAITING = (
    "SELECT count(*) FROM pg_catalog.pg_locks l WHERE l.locktype = 'advisory' AND l.objsubid = 2"
    " AND l.classid::bigint = %s AND NOT l.granted"
)
"""The transactions that wait for a lock of the class `steps.STEP_LOCK` now."""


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


def _keep_record(record: str, owner: str, at: datetime, values: tuple[dict[str, Any], ...]) -> Callable[[Any], bool]:
    """An item of a push that keeps a sample of a record (`history.store_sample`) in the connection it gets."""
    reading, state, fable = values

    def keep(connection: Any) -> bool:
        return history.store_sample(
            connection,
            UUID(record),
            UUID(owner),
            kind="claude_subscription",
            primary=False,
            at=at,
            reading=reading,
            state=state,
            fable=fable,
        )

    return keep


def _keep_file(device: str, label: str, at: datetime, entry: dict[str, Any]) -> Callable[[Any], bool]:
    """The same of a device's token file (`history.store_file_sample`)."""
    return lambda connection: history.store_file_sample(connection, UUID(device), label, at, entry)


def _step_during_a_push(keys: Keys, first: Callable[[Any], bool], then: Callable[[Any], bool] | None = None) -> bool:
    """A push keeps a sample (`first`) and holds its transaction open while a step of the job runs in another one; then
    it keeps the sample of its next item (`then`, when given) in the same transaction and commits. Whether the step
    left its gap row to the next pass (`steps.fill_gap` None) without waiting for the push - a step that waited would
    still run when the push goes on, and a push whose next item waits for that step would wait in a circle with it -
    after both ended without an error."""
    stored, stepped = threading.Event(), threading.Event()
    errors: list[BaseException] = []
    results: list[int | None] = []

    def push() -> None:
        try:
            with transaction(keys.hub.pool) as connection:
                assert first(connection)
                stored.set()
                assert stepped.wait(30)
                if then is not None:
                    assert then(connection)
        except BaseException as error:  # handed to the test's thread
            errors.append(error)
            stored.set()

    def step() -> None:
        try:
            with transaction(keys.hub.pool) as connection:
                results.append(steps.fill_gap(connection))
        except BaseException as error:  # handed to the test's thread
            errors.append(error)

    pusher = threading.Thread(target=push)
    pusher.start()
    assert stored.wait(30)
    worker = threading.Thread(target=step)
    worker.start()
    worker.join(timeout=10)
    waited = worker.is_alive()
    stepped.set()
    pusher.join(timeout=30)
    worker.join(timeout=30)
    assert not pusher.is_alive()
    assert not worker.is_alive()
    assert errors == []
    assert not waited
    return results == [None]


def test_a_step_of_the_job_leaves_its_gap_to_a_request_that_replaces_the_sample_of_its_bucket(keys: Keys) -> None:
    """Review 2 of #2792 (merge blocker, harm data): a request replaces a read sample whose steps wait for the job with
    one never read of the same bucket and resets the steps that held it, while a step of the job is about to write the
    steps of that bucket; the step upserted the read sample's rows over the reset ones and deleted the gap row. The
    request holds the file's lock of the steps (`steps.lock_file`), so the step writes nothing and leaves its gap row;
    the next pass writes the replacing sample's steps."""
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
    assert _step_during_a_push(keys, _keep_file(device, label, replacing, unread))
    assert _gaps(meter) == 1
    drained(keys.hub)
    assert _gaps(meter) == 0
    assert _file_table(meter, device, label) == _kept(_file_reference(meter, device, label), replacing)


def test_a_push_that_replaces_the_samples_before_and_of_a_record_gap_never_waits_in_a_circle(keys: Keys) -> None:
    """Review 2 of #2792 and of #2981 (merge blockers, harms data and regression): one push replaces the sample before a
    gap's sample at the same time with other figures, then the gap's sample itself, while a step of the job writes the
    steps of that gap. A step that read the sample before without a lock overwrote the push's rows with the old
    figures; a step that locked the samples waited for the push's first item while holding the gap's sample, which the
    push's second item waited for. The push holds the record's lock of the steps (`steps.lock_record`) from its first
    item on, so the step writes nothing, waits for nothing and leaves its gap row; the job's next passes write every
    step from the samples the push committed."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    record = _further(meter, writer)
    rng = random.Random(2981)
    clock = meter.hub.clock()
    first, second = bucket_start(clock) - timedelta(days=90) + timedelta(seconds=40), clock - timedelta(seconds=30)
    assert bucket_start(second + timedelta(seconds=10)) == bucket_start(second)
    one, two = _record_sample(rng, first, meter.low.id), _record_sample(rng, second, meter.low.id)
    assert _store(keys, record, writer.id, first, one)
    assert _store(keys, record, writer.id, second, two, drain=False)
    assert _gaps(meter) == 1
    again, later = _record_sample(rng, first, meter.low.id), _record_sample(rng, second, meter.low.id)
    assert again != one
    replace_before = _keep_record(record, writer.id, first, again)
    replace_gap = _keep_record(record, writer.id, second + timedelta(seconds=10), later)
    assert _step_during_a_push(keys, replace_before, replace_gap)
    drained(keys.hub)
    assert _gaps(meter) == 0
    assert _table(meter, record, writer.id) == _kept(_reference(meter, record, writer.id), second)


def test_a_push_that_replaces_the_samples_before_and_of_a_token_file_gap_never_waits_in_a_circle(keys: Keys) -> None:
    """The same of a device's token file (`steps.lock_file`), with read samples: the push replaces the read sample
    before the gap's at the same time with other figures, then the gap's sample."""
    meter = keys.bill.meter
    rng = random.Random(29812)
    device, label = new_id(), "seat-a"
    clock = meter.hub.clock()
    # whole seconds: the snapshot names its time as text (`fetched_at`), which the hub keeps as the sample's time
    first = bucket_start(clock) - timedelta(days=90) + timedelta(seconds=20)
    second = bucket_start(clock) - timedelta(seconds=290)
    with transaction(keys.hub.pool) as connection:
        history.record_operator(connection, UUID(device), [_entry(rng, label, first)], first)
    drained(keys.hub)
    with transaction(keys.hub.pool) as connection:
        history.record_operator(connection, UUID(device), [_entry(rng, label, second)], second)
    assert _gaps(meter) == 1
    later = second + timedelta(seconds=60)
    assert bucket_start(later) == bucket_start(second)
    replace_before = _keep_file(device, label, first, _entry(rng, label, first))
    replace_gap = _keep_file(device, label, later, _entry(rng, label, later))
    assert _step_during_a_push(keys, replace_before, replace_gap)
    drained(keys.hub)
    assert _gaps(meter) == 0
    assert _file_table(meter, device, label) == _kept(_file_reference(meter, device, label), later)


def _made_gaps(
    keys: Keys, rng: random.Random, records: list[str], devices: list[str]
) -> tuple[datetime, datetime, datetime]:
    """Each record of the writer and each device's token file `seat-a` gets a first sample, which the job completes,
    then a second one 90 days later, which leaves a gap row; the times of the records' two samples and of the files'
    second sample."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    clock = meter.hub.clock()
    first, second = bucket_start(clock) - timedelta(days=90) + timedelta(seconds=40), clock - timedelta(seconds=30)
    # whole seconds: the snapshot names its time as text (`fetched_at`), which the hub keeps as the sample's time
    file_first = bucket_start(clock) - timedelta(days=90) + timedelta(seconds=20)
    file_second = bucket_start(clock) - timedelta(seconds=290)
    for moment, file_moment, drain in ((first, file_first, True), (second, file_second, False)):
        for record in records:
            assert _store(keys, record, writer.id, moment, _record_sample(rng, moment, meter.low.id), drain=False)
        for device in devices:
            with transaction(keys.hub.pool) as connection:
                entries = [_entry(rng, "seat-a", file_moment)]
                history.record_operator(connection, UUID(device), entries, file_moment)
        if drain:
            drained(keys.hub)
    assert _gaps(meter) == len(records) + len(devices)
    return first, second, file_second


def _record_gap(keys: Keys, rng: random.Random) -> tuple[str, datetime, datetime]:
    """A record of the writer whose second sample, 90 days after its first, left a gap row; the record and the times of
    its two samples."""
    meter = keys.bill.meter
    record = _further(meter, meter.scene.writer)
    first, second, _ = _made_gaps(keys, rng, [record], [])
    return record, first, second


def test_a_pass_of_the_job_goes_on_past_the_records_and_token_files_a_request_holds(keys: Keys) -> None:
    """Review 2 of #2981 at 585f5a9f (merge blocker, harm regression): a step that found the first gap's record held
    by a request ended the whole pass, so a record a device pushes again and again held up the gaps of every other
    record and token file. The step passes a held record (token file) over and goes on with the next one, and the
    pass's later steps skip it as well (`steps.Busy`); the next pass takes it once the request committed."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    rng = random.Random(29813)
    held, free = sorted((_further(meter, writer) for _ in range(2)), key=UUID)
    first_file, second_file = sorted((new_id() for _ in range(2)), key=UUID)
    _, at, file_at = _made_gaps(keys, rng, [held, free], [first_file, second_file])
    pauses: list[float] = []
    with transaction(keys.hub.pool) as holding:  # a request of the first record and the first file, not committed
        steps.lock_record(holding, UUID(held))
        steps.lock_file(holding, UUID(first_file), "seat-a")
        assert jobs.fill_gaps(keys.hub, sleep=pauses.append) > 0  # waits for neither lock, or it would never return
        assert pauses == [jobs.FILL_PAUSE_SECONDS] * 2
        assert meter.rows("SELECT credential_id::text FROM hub.subscription_step_gap") == [(held,)]
        assert meter.rows("SELECT device_id::text FROM hub.operator_step_gap") == [(first_file,)]
    assert _table(meter, free, writer.id) == _kept(_reference(meter, free, writer.id), at)
    free_reference = _file_reference(meter, second_file, "seat-a")
    assert _file_table(meter, second_file, "seat-a") == _kept(free_reference, file_at)
    pauses.clear()
    assert jobs.fill_gaps(keys.hub, sleep=pauses.append) > 0
    assert pauses == [jobs.FILL_PAUSE_SECONDS] * 2
    assert _gaps(meter) == 0
    assert _table(meter, held, writer.id) == _kept(_reference(meter, held, writer.id), at)
    held_reference = _file_reference(meter, first_file, "seat-a")
    assert _file_table(meter, first_file, "seat-a") == _kept(held_reference, file_at)


def test_a_pass_of_the_job_goes_on_past_more_held_records_than_one_step_tries(keys: Keys) -> None:
    """Review 2 of #2981 at 3c393783 (merge blocker, harm regression): a step whose `steps.GAP_TRIES` tries all met a
    record a request held returned None, so the pass ended and dropped its `steps.Busy`, and a free gap behind more held
    records than one step tries waited for a pass in which fewer were held. Such a step writes nothing and returns 0,
    and the pass goes on with the same `Busy`: its next step passes the held records over and completes the free record
    and the free token file; once the requests committed, the job completes the held records as well."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    rng = random.Random(29815)
    records = sorted((_further(meter, writer) for _ in range(steps.GAP_TRIES + 2)), key=UUID)
    held, free = records[:-1], records[-1]  # the free record's gap row comes after every held one
    device = new_id()
    _, at, file_at = _made_gaps(keys, rng, records, [device])
    pauses: list[float] = []
    with transaction(keys.hub.pool) as holding:  # requests of the first GAP_TRIES + 1 records, not committed
        for record in held:
            steps.lock_record(holding, UUID(record))
        assert jobs.fill_gaps(keys.hub, sleep=pauses.append) > 0  # waits for no lock, or it would never return
        assert pauses == [jobs.FILL_PAUSE_SECONDS] * 3  # every try held, then the free record, then the free file
        left = meter.rows("SELECT credential_id::text FROM hub.subscription_step_gap ORDER BY credential_id")
        assert left == [(record,) for record in held]
        assert meter.rows("SELECT count(*) FROM hub.operator_step_gap") == [(0,)]
    assert _table(meter, free, writer.id) == _kept(_reference(meter, free, writer.id), at)
    assert _file_table(meter, device, "seat-a") == _kept(_file_reference(meter, device, "seat-a"), file_at)
    assert drained(keys.hub) > 0
    assert _gaps(meter) == 0
    for record in held:
        assert _table(meter, record, writer.id) == _kept(_reference(meter, record, writer.id), at), record


def test_a_push_during_a_step_of_the_job_waits_for_it_and_then_replaces_the_sample_before_its_gap(keys: Keys) -> None:
    """The other order of Review 2 of #2792: the step holds the record's lock first, and a push replaces the sample
    before its gap at the same time with other figures. The push waits for the step's commit (one step, at most
    `steps.GAP_TRIES` probes and the writes of one sample), then stores its sample and writes its steps over the
    step's rows, so the course follows the push's figures."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    rng = random.Random(29814)
    record, first, second = _record_gap(keys, rng)
    stepped, release = threading.Event(), threading.Event()
    errors: list[BaseException] = []
    results: list[int | None] = []

    def step() -> None:
        try:
            with transaction(keys.hub.pool) as connection:
                results.append(steps.fill_gap(connection))
                stepped.set()
                assert release.wait(30)
        except BaseException as error:  # handed to the test's thread
            errors.append(error)
            stepped.set()

    def push() -> None:
        try:
            with transaction(keys.hub.pool) as connection:
                assert _keep_record(record, writer.id, first, _record_sample(rng, first, meter.low.id))(connection)
        except BaseException as error:  # handed to the test's thread
            errors.append(error)

    worker = threading.Thread(target=step)
    worker.start()
    assert stepped.wait(30)
    pusher = threading.Thread(target=push)
    pusher.start()
    waited = False
    for _ in range(2000):  # until the push waits for the step's lock, then the step commits at once
        if not pusher.is_alive():
            break
        if meter.rows(WAITING, steps.STEP_LOCK)[0][0]:
            waited = True
            break
        time.sleep(0.002)
    release.set()
    worker.join(timeout=30)
    pusher.join(timeout=30)
    assert not worker.is_alive()
    assert not pusher.is_alive()
    assert errors == []
    assert waited
    assert results[0] is not None
    assert results[0] > 0
    drained(keys.hub)
    assert _gaps(meter) == 0
    assert _table(meter, record, writer.id) == _kept(_reference(meter, record, writer.id), second)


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
    # the packed steps as well (20261226203500_subscription_course)
    parts = ("subscription_step", "subscription_course", "subscription_sample")
    deletion = [s for s in auth_jobs.USER_ROWS if any(part in s for part in parts)]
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


def _stale(meter: Meter, now: datetime, records: list[str], devices: list[str]) -> tuple[set[str], set[str]]:
    """Those of `records` and `devices` with a step older than its length keeps at `now`: what the sweep removes."""
    found = (
        meter.rows(f"SELECT credential_id::text, step, ts FROM {RECORD_STEPS} s"),
        meter.rows(f"SELECT device_id::text, step, ts FROM {FILE_STEPS} s"),
    )
    old = [{row[0] for row in rows if summary.ms_of(row[2]) < _kept_from(row[1], now)} for rows in found]
    return old[0] & set(records), old[1] & set(devices)


def _old_course(keys: Keys, rng: random.Random, records: list[str], devices: list[str]) -> datetime:
    """A sample of each record of the writer and of each device's token file `seat-a` two days before the clock, and
    none after: their steps of 300 s are older than that length keeps now, so only the sweep removes them; the clock."""
    meter = keys.bill.meter
    clock: datetime = meter.hub.clock()
    gone = bucket_start(clock) - timedelta(days=2)
    for record in records:
        moment = gone + timedelta(seconds=40)
        assert _store(keys, record, meter.scene.writer.id, moment, _record_sample(rng, moment, meter.low.id))
    for device in devices:
        assert _store_file(keys, device, "seat-a", gone, _entry(rng, "seat-a", gone))
    assert _stale(meter, clock, records, devices) == (set(records), set(devices))
    return clock


def test_a_pass_of_the_sweep_waits_for_no_request_and_leaves_what_it_holds_to_the_next_pass(keys: Keys) -> None:
    """Review 2 of #3046 at b1b14b44 (merge blocker, harm regression): the sweep of the job `subscriptions.prune_steps`
    (`steps.prune`) updated and deleted the packed rows of a batch outside the lock of every request, so a pass that
    locked the row of 1800 s of a record before the one of 300 s could wait in a circle with a request that locks them
    the other way. A pass tries the lock of each record and token file (`steps.STEP_LOCK`) and waits for none: while a
    request holds the lock and the packed rows of a record and of a token file, the pass prunes every other record and
    token file and leaves the held ones, and its next pass after the request's commit prunes them."""
    meter = keys.bill.meter
    rng = random.Random(30461)
    held, free = sorted((_further(meter, meter.scene.writer) for _ in range(2)), key=UUID)
    held_device, free_device = sorted((new_id() for _ in range(2)), key=UUID)
    records, devices = [held, free], [held_device, free_device]
    clock = _old_course(keys, rng, records, devices)
    results: list[steps.Pruned] = []
    errors: list[BaseException] = []

    def sweep() -> None:
        try:
            with transaction(keys.hub.pool) as connection:
                results.append(steps.prune(connection, clock, None, None))
        except BaseException as error:  # handed to the test's thread
            errors.append(error)

    waited = False
    with transaction(keys.hub.pool) as holding:  # a request of the first record and the first file, not committed
        steps.lock_record(holding, UUID(held))
        steps.lock_file(holding, UUID(held_device), "seat-a")
        holding.execute("SELECT 1 FROM hub.subscription_course WHERE credential_id = %s FOR UPDATE", (UUID(held),))
        holding.execute("SELECT 1 FROM hub.operator_course WHERE device_id = %s FOR UPDATE", (UUID(held_device),))
        worker = threading.Thread(target=sweep)
        worker.start()
        for _ in range(5000):  # until the pass ends, or waits for a lock the request holds
            if not worker.is_alive():
                break
            if meter.rows("SELECT count(*) FROM pg_catalog.pg_locks WHERE NOT granted")[0][0]:
                waited = True
                break
            time.sleep(0.002)
        ended = not worker.is_alive()
        during = _stale(meter, clock, records, devices)
    worker.join(timeout=30)
    assert not worker.is_alive()
    assert errors == []
    assert not waited
    assert ended
    assert during == ({held}, {held_device})
    assert results[0].removed > 0
    assert (results[0].credential, results[0].file) == (None, None)  # the batch reached the end: from the first again
    with transaction(keys.hub.pool) as connection:
        assert steps.prune(connection, clock, None, None).removed > 0
    assert _stale(meter, clock, records, devices) == (set(), set())


class _HeldStep:
    """A pass of the sweep (`jobs.StepSweep`) whose first step stays open after its work until a request that needs
    one of its records waits for it, and whose pause after a step waits for that request's commit."""

    def __init__(self, keys: Keys, clock: datetime) -> None:
        self.keys, self.clock = keys, clock
        self.stepped, self.release, self.pushed = threading.Event(), threading.Event(), threading.Event()
        self.errors: list[BaseException] = []
        self.commits: list[int] = []
        self.removed: list[int] = []
        self.waited = False

    @contextmanager
    def transaction(self, pool: Any) -> Iterator[Any]:
        """A step's transaction; the first one stays open after its work until the test releases it."""
        with transaction(pool) as connection:
            yield connection
            if not self.stepped.is_set():
                self.stepped.set()
                assert self.release.wait(30)
        self.commits.append(len(self.commits) + 1)

    def pause(self, _seconds: float) -> None:
        """The pause after a step: here it waits for the request's commit."""
        assert self.pushed.wait(10), "the request still waits after the step that held its record committed"

    def sweep(self) -> None:
        try:
            context = SimpleNamespace(pool=self.keys.hub.pool, clock=lambda: self.clock)
            self.removed.append(jobs.StepSweep()(context, sleep=self.pause))
        except BaseException as error:  # handed to the test's thread
            self.errors.append(error)
            self.stepped.set()

    def push(self, keep: Callable[[Any], bool]) -> None:
        try:
            with transaction(self.keys.hub.pool) as connection:
                assert keep(connection)
            self.pushed.set()
        except BaseException as error:  # handed to the test's thread
            self.errors.append(error)

    def during_first_step(self, keep: Callable[[Any], bool]) -> None:
        """Run the pass, and the request `keep` once its first step holds its locks; wait for both."""
        meter = self.keys.bill.meter
        worker = threading.Thread(target=self.sweep)
        worker.start()
        assert self.stepped.wait(30)
        pusher = threading.Thread(target=self.push, args=(keep,))
        pusher.start()
        for _ in range(2000):  # until the push waits for the step's lock, then the step commits at once
            if not pusher.is_alive():
                break
            if meter.rows(WAITING, steps.STEP_LOCK)[0][0]:
                self.waited = True
                break
            time.sleep(0.002)
        self.release.set()
        worker.join(timeout=30)
        pusher.join(timeout=30)
        assert not worker.is_alive()
        assert not pusher.is_alive()


def test_a_request_during_a_pass_of_the_sweep_waits_for_one_step_of_it_and_then_stores_its_sample(
    keys: Keys, monkeypatch: Any
) -> None:
    """The other order (Review 1 of #3046 at 959f4cd2, merge blocker, harm rule): a step of the sweep holds the locks of
    the records and token files it prunes to its commit, and a request of such a record waits for that one step - its
    own transaction of at most `steps.BATCH` records and token files, which waits for no lock - not for the pass: the
    request stores its sample and writes its steps while the pass waits in its pause before the next step, which waits
    here until the request committed (it would wait in vain, and fail, if the request waited for the whole pass). How
    long a step holds its locks at the worst volume, and so how long a request waits at most, measures
    `test_subscription_step_sweep_timing.py`; neither waits in a circle."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    rng = random.Random(30462)
    records = sorted((_further(meter, writer) for _ in range(steps.BATCH + 1)), key=UUID)
    record = records[0]  # in the pass's first step; the last record is left to its second step
    clock = _old_course(keys, rng, records, [])
    recent = bucket_start(clock) - timedelta(seconds=260)
    values = _record_sample(rng, recent, meter.low.id)
    monkeypatch.setattr(jobs, "SWEEP_STEPS", 2)
    run = _HeldStep(keys, clock)
    monkeypatch.setattr(jobs, "transaction", run.transaction)
    run.during_first_step(_keep_record(record, writer.id, recent, values))
    assert run.errors == []
    assert run.waited
    assert run.pushed.is_set()
    assert run.commits == [1, 2]  # the request committed between the pass's two steps
    assert run.removed[0] > 0
    drained(keys.hub)
    assert _stale(meter, recent, records, []) == (set(), set())
    assert max(value[0] for value in _table(meter, record, writer.id).values()) == summary.ms_of(recent)


def test_the_deletion_of_a_registration_waits_for_no_request_of_a_record_it_changes(keys: Keys) -> None:
    """The same of the deletion of an orphaned registration (`auth.jobs.USER_ROWS`), which deletes the packed rows of
    the user's samples of another owner's record: it takes the lock of each record it changes first
    (`steps.lock_owner`). The job tries them: while a request holds one it gets False at once and leaves the
    registration to its next pass (`auth.jobs.release_orphan_registrations`). The user's own request waits for them in
    the order of the records, as a request waits for `steps.lock_record`, and goes on after the other request's
    commit."""
    meter = keys.bill.meter
    writer, reader = meter.scene.writer, meter.scene.reader
    record = _further(meter, writer)  # the writer's now, transferred from the reader
    moment = meter.hub.clock() - timedelta(hours=1, seconds=3)
    values = _record_sample(random.Random(30463), moment, meter.low.id)
    meter.execute(
        "INSERT INTO hub.subscription_sample (credential_id, owner_id, bucket, at, reading, state, fable_state)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)",
        record,
        reader.id,
        bucket_start(moment),
        moment,
        *(Jsonb(value) for value in values),
    )
    errors: list[BaseException] = []
    got: list[bool] = []

    def delete() -> None:
        try:
            with transaction(keys.hub.pool) as connection:
                got.append(steps.lock_owner(connection, UUID(reader.id), wait=True))
        except BaseException as error:  # handed to the test's thread
            errors.append(error)

    thread = threading.Thread(target=delete)
    waited = False
    with transaction(keys.hub.pool) as holding:  # a request of the record, not committed
        steps.lock_record(holding, UUID(record))
        with transaction(keys.hub.pool) as connection:
            assert steps.lock_owner(connection, UUID(reader.id), wait=False) is False  # at once, or it never returns
        thread.start()
        for _ in range(2000):  # until the user's own request waits for the record's lock
            if not thread.is_alive():
                break
            if meter.rows(WAITING, steps.STEP_LOCK)[0][0]:
                waited = True
                break
            time.sleep(0.002)
    thread.join(timeout=30)
    assert not thread.is_alive()
    assert errors == []
    assert waited
    assert got == [True]
    with transaction(keys.hub.pool) as connection:
        assert steps.lock_owner(connection, UUID(reader.id), wait=False) is True
