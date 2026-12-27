"""U-HUB-subscriptions (steps of the course, migration 20261224091001_subscription_step): every sample the hub keeps
writes, in the transaction that keeps it, the figure of its subscription at the end of every step of 300, 1800, 7200
and 21600 s it is the newest sample before (`agent_hub.subscriptions.steps`): per record and owner
(`hub.subscription_step`), per device and token file (`hub.operator_step`). A row is the one function "the newest
sample that counts before T" (`summary.Series.before`, `summary.FileSeries.before`) at the step's end, with the
figure the course computes from it (`summary.sample_free`), so every test compares the table with that computation
from every stored sample. The figures of each newest sample from
its time on (`hub.subscription_newest`, `hub.operator_newest`, ADR-2721) are compared the same way
(`_newest_expected`)."""

from __future__ import annotations

import random
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.monitoring.rollup import bucket_start
from agent_hub.subscriptions import history, jobs, steps, summary
from tests.platform.hub.models.steps_support import FILE_STEPS, RECORD_STEPS, drained
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_quotas import _subscription
from tests.platform.hub.models.test_subscription_history import _further, _reading
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.usage.support import Meter, window

Steps = dict[tuple[int, int], tuple[int, float | None, float | None]]


def _record_sample(rng: random.Random, at: datetime, device: str) -> tuple[dict[str, Any], ...]:
    """A reading with the 5 hours, the week and the week of Fable, resets spread over the next hours (so the figure
    changes between the steps a sample covers), and its states."""
    resets = [format_time(at + timedelta(minutes=rng.randint(5, 400))) for _ in range(3)]
    reading = {
        "fetched_at": format_time(at),
        "device_id": device,
        "unreadable": rng.random() < 0.05,
        "windows": [
            window("five_hour", rng.randint(0, 100), resets[0]),
            window("seven_day", rng.randint(0, 100), resets[1]),
            window("weekly:Fable", rng.randint(0, 100), resets[2]),
        ],
    }
    usable = rng.random() < 0.7
    state = {"usable": usable, "binding": "five_hour", "release": None if usable else resets[0]}
    fable = {"usable": usable and rng.random() < 0.8, "binding": "weekly:Fable", "release": resets[2]}
    if fable["usable"]:
        fable["release"] = None
    return reading, state, fable


def _store(
    keys: Keys, record: str, owner: str, at: datetime, values: tuple[dict[str, Any], ...], *, drain: bool = True
) -> bool:
    """Keep a sample through the write path and, with `drain`, let the job `subscriptions.fill_gaps` write the steps the
    request left (`drained`), so the table is what the hub holds once its next pass is done."""
    reading, state, fable = values
    with transaction(keys.hub.pool) as connection:
        kept = history.store_sample(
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
    if drain:
        drained(keys.hub)
    return kept


def _store_file(
    keys: Keys, device: str, label: str, at: datetime, entry: dict[str, Any], *, drain: bool = True
) -> bool:
    """The same of a device's token file."""
    with transaction(keys.hub.pool) as connection:
        kept = history.store_file_sample(connection, UUID(device), label, at, entry)
    if drain:
        drained(keys.hub)
    return kept


def _table(meter: Meter, record: str, owner: str) -> Steps:
    rows = meter.rows(
        f"SELECT step, ts, at, general, fable FROM {RECORD_STEPS} s WHERE credential_id = %s AND owner_id = %s",
        record,
        owner,
    )
    return {(step, summary.ms_of(ts)): (summary.ms_of(at), general, fable) for step, ts, at, general, fable in rows}


def _expected(samples: list[summary.Sample], series: Any) -> Steps:
    """Every step from the one after the first sample to the one that holds the newest: the newest sample before its
    end (`series.before`) and the figures it gives then (`summary.sample_free`)."""
    found: Steps = {}
    if not samples:
        return found
    first, last = min(sample.at for sample in samples), max(sample.at for sample in samples)
    for length in steps.STEPS:
        size = length * 1000
        start = first // size * size
        while start <= last // size * size:
            end = start + size
            sample = series.before(end)
            general, fable = summary.sample_free(sample, end, False), summary.sample_free(sample, end, True)
            found[(length, start)] = (sample.at, general, fable)
            start += size
    return found


def _reference(meter: Meter, record: str, owner: str) -> Steps:
    """The steps computed from every stored sample of the record and owner, as the course computes them."""
    rows = meter.rows(
        "SELECT at, reading, state, fable_state FROM hub.subscription_sample WHERE credential_id = %s AND owner_id = %s"
        " ORDER BY at",
        record,
        owner,
    )
    samples: list[summary.Sample] = [summary.record_sample(summary.ms_of(row[0]), *row[1:]) for row in rows]
    return _expected(samples, summary.Series(samples))


Newest = list[tuple[Any, ...]]


def _counting(rows: Newest) -> Newest:
    """The rows but those of a token file's sample never read with a newer one that read it: such a row gives no figure
    (`stepcourse._put`), and whether it is there depends on the order the samples arrived in."""
    read = {row[:2]: row[3] for row in rows if row[2]}
    return [row for row in sorted(rows, key=lambda row: row[:3]) if row[2] or read.get(row[:2], row[3]) <= row[3]]


def _newest_table(meter: Meter) -> Newest:
    """The rows of the newest samples that give a figure (`_counting`): `(record or device, owner or label, read, at,
    starts, general, fable)`."""
    records = meter.rows(
        "SELECT credential_id::text, owner_id::text, true, at, starts, general, fable FROM hub.subscription_newest"
    )
    files = meter.rows("SELECT device_id::text, label, read, at, starts, general, fable FROM hub.operator_newest")
    return _counting([*records, *files])


def _newest_expected(meter: Meter) -> Newest:
    """The same computed from every stored sample: per record and owner, and per device, token file and whether the
    sample read it, the newest one's figures (`steps.stretches`)."""
    found: dict[tuple[str, str, bool], summary.Sample] = {}
    for record, owner, at, *values in meter.rows(
        "SELECT credential_id::text, owner_id::text, at, reading, state, fable_state FROM hub.subscription_sample"
        " ORDER BY at"
    ):
        found[(record, owner, True)] = summary.record_sample(summary.ms_of(at), *values)
    for device, label, at, entry in meter.rows(
        "SELECT device_id::text, label, at, entry FROM hub.operator_sample ORDER BY at"
    ):
        sample = summary.file_sample_of(summary.ms_of(at), history.file_sample(at, entry, steps.FOREVER))
        found[(device, label, entry["fetched_at"] is not None)] = sample
    rows: Newest = []
    for key in sorted(found):
        made = steps.stretches(found[key])
        rows.append((*key, made["at"], made["starts"], made["general"], made["fable"]))
    return _counting(rows)


def test_samples_in_any_order_leave_the_figure_of_the_newest_sample_before_every_step_end(keys: Keys) -> None:
    meter = keys.bill.meter
    writer = meter.scene.writer
    record = _further(meter, writer)
    rng = random.Random(20261224)
    clock = meter.hub.clock()
    # 30 samples over the last ten hours, at most one per 5-minute bucket, stored in a random order
    now = bucket_start(clock)
    buckets = rng.sample(range(1, 120), 30)
    times = [now - timedelta(minutes=5 * index, seconds=-rng.randint(0, 299)) for index in buckets]
    for moment in times:
        assert _store(keys, record, writer.id, moment, _record_sample(rng, moment, meter.low.id))
        assert _table(meter, record, writer.id) == _reference(meter, record, writer.id)
        assert _newest_table(meter) == _newest_expected(meter)
    assert len(_table(meter, record, writer.id)) > len(times)


def test_a_reading_writes_its_steps_in_the_transaction_that_keeps_it(keys: Keys) -> None:
    meter = keys.bill.meter
    writer = meter.scene.writer
    record = _further(meter, writer)
    clock = meter.hub.clock()
    resets = format_time(clock + timedelta(minutes=20))
    _reading(meter, writer, record, meter.time(-3000), window("five_hour", 40, resets), window("seven_day", 10))
    _reading(meter, writer, record, meter.time(-60), window("five_hour", 90, resets), window("seven_day", 20))
    found = _table(meter, record, writer.id)
    assert found == _reference(meter, record, writer.id)
    assert {length for length, _start in found} == set(steps.STEPS)
    # the steps go with their record
    assert len(_newest_table(meter)) == 1
    assert _newest_table(meter) == _newest_expected(meter)
    meter.execute("DELETE FROM hub.credential WHERE id = %s", record)
    assert _table(meter, record, writer.id) == {}
    assert _newest_table(meter) == []


def test_a_late_sample_rewrites_exactly_the_steps_it_is_the_newest_before(keys: Keys) -> None:
    meter = keys.bill.meter
    writer = meter.scene.writer
    record = _further(meter, writer)
    rng = random.Random(7)
    start = bucket_start(meter.hub.clock()) - timedelta(hours=8)
    first, late, last = (start + timedelta(seconds=seconds) for seconds in (17, 95 * 60 + 3, 5 * 3600))
    for moment in (first, last):
        assert _store(keys, record, writer.id, moment, _record_sample(rng, moment, meter.low.id))
    before = _table(meter, record, writer.id)
    assert _store(keys, record, writer.id, late, _record_sample(rng, late, meter.low.id))
    after = _table(meter, record, writer.id)
    assert after == _reference(meter, record, writer.id)
    assert set(after) == set(before)
    changed = {key for key in after if after[key] != before[key]}
    late_ms, last_ms = summary.ms_of(late), summary.ms_of(last)
    assert changed == {(length, ts) for length, ts in after if late_ms < ts + length * 1000 <= last_ms}
    assert all(after[key][0] == late_ms for key in changed)


def test_an_older_sample_never_overwrites_a_newer_one(keys: Keys) -> None:
    meter = keys.bill.meter
    writer = meter.scene.writer
    record = _further(meter, writer)
    rng = random.Random(11)
    newer = bucket_start(meter.hub.clock()) - timedelta(minutes=30) + timedelta(seconds=200)
    assert _store(keys, record, writer.id, newer, _record_sample(rng, newer, meter.low.id))
    kept = _table(meter, record, writer.id)
    # an older measurement of the same bucket is no sample, so it writes no step
    older = newer - timedelta(seconds=90)
    assert not _store(keys, record, writer.id, older, _record_sample(rng, older, meter.low.id))
    assert _table(meter, record, writer.id) == kept
    # the rows themselves take only a sample that is not older: an older one changes none, the same one with the same
    # figures rewrites none (no dead row), the same one with other figures and a newer one replace them
    (length, ts), (at, general, fable) = min(kept.items())
    moment = summary.EPOCH + timedelta(milliseconds=ts)
    measured = summary.EPOCH + timedelta(milliseconds=at)

    def put(when: datetime, value: float | None) -> None:
        with transaction(keys.hub.pool) as connection:
            steps.put_record(connection, UUID(record), UUID(writer.id), [(length, moment, when, value, value)])

    def xmin() -> str:
        rows = meter.rows(
            f"SELECT version FROM {RECORD_STEPS} s WHERE credential_id = %s AND step = %s AND ts = %s",
            record,
            length,
            moment,
        )
        return str(rows[0][0])

    put(measured - timedelta(seconds=1), 1.0)
    assert _table(meter, record, writer.id) == kept
    unchanged = xmin()
    with transaction(keys.hub.pool) as connection:
        steps.put_record(connection, UUID(record), UUID(writer.id), [(length, moment, measured, general, fable)])
    assert xmin() == unchanged
    put(measured, 2.0)
    assert _table(meter, record, writer.id)[(length, ts)] == (at, 2.0, 2.0)
    put(measured + timedelta(seconds=1), 3.0)
    assert _table(meter, record, writer.id)[(length, ts)] == (at + 1000, 3.0, 3.0)


def test_a_former_owner_keeps_its_steps_apart(keys: Keys) -> None:
    """A record that changes its owner: the steps of each owner come from that owner's samples only, so an own record
    reads its owner's course in the span; the samples of the former owner fill no step of the new one."""
    meter = keys.bill.meter
    writer, reader = meter.scene.writer, meter.scene.reader
    record = _further(meter, writer)
    rng = random.Random(5)
    start = bucket_start(meter.hub.clock()) - timedelta(hours=6)
    for minutes in (3, 21):
        moment = start + timedelta(minutes=minutes)
        assert _store(keys, record, writer.id, moment, _record_sample(rng, moment, meter.low.id))
    former = _table(meter, record, writer.id)
    meter.execute("UPDATE hub.credential SET owner_id = %s WHERE id = %s", reader.id, record)
    for minutes in (122, 140):
        moment = start + timedelta(minutes=minutes)
        assert _store(keys, record, reader.id, moment, _record_sample(rng, moment, meter.low.id))
    assert _table(meter, record, writer.id) == former == _reference(meter, record, writer.id)
    current = _table(meter, record, reader.id)
    assert current == _reference(meter, record, reader.id)
    first = summary.ms_of(start + timedelta(minutes=122))
    assert min(ts + length * 1000 for length, ts in current) > first
    # each owner's newest sample keeps its own row, the former owner's with its last sample
    assert [row[1] for row in _newest_table(meter)] == sorted([writer.id, reader.id])
    assert _newest_table(meter) == _newest_expected(meter)


def _kept_from(length: int, now: datetime) -> int:
    size = length * 1000
    return (summary.ms_of(now) // size - steps.KEPT[length] + 1) * size


def test_expired_steps_go_with_the_next_sample_and_the_sweep(keys: Keys) -> None:
    meter = keys.bill.meter
    writer = meter.scene.writer
    record, stopped = _further(meter, writer), _further(meter, writer)
    rng = random.Random(3)
    clock = meter.hub.clock()
    old, recent = clock - timedelta(hours=30), clock - timedelta(minutes=1)
    for moment in (old, recent):
        assert _store(keys, record, writer.id, moment, _record_sample(rng, moment, meter.low.id))
    found = _table(meter, record, writer.id)
    # the sample writes no step older than its lengths keep, and removes the record's steps that expired by its time
    for length in steps.STEPS:
        oldest = min(ts for step, ts in found if step == length)
        assert oldest == max(_kept_from(length, recent), summary.ms_of(old) // (length * 1000) * length * 1000)
    assert {key: value for key, value in _reference(meter, record, writer.id).items() if key in found} == found
    # a record without a new sample: the sweep of the job removes its expired steps, a bounded batch per pass
    gone = clock - timedelta(days=2)
    assert _store(keys, stopped, writer.id, gone, _record_sample(rng, gone, meter.low.id))
    entry = _subscription("seat-a", "usable", fetched_at=format_time(gone))
    with transaction(keys.hub.pool) as connection:
        assert history.store_file_sample(connection, UUID(keys.issuer.id), "seat-a", gone, entry)
    assert "subscriptions.prune_steps" in [job.name for job in jobs.JOBS]
    removed = 0
    after_record: UUID | None = None
    after_file: tuple[UUID, str] | None = None
    for _ in range(4):
        with transaction(keys.hub.pool) as connection:
            pruned = steps.prune(connection, clock, after_record, after_file, batch=1)
        removed += pruned.removed
        after_record, after_file = pruned.credential, pruned.file
    assert removed > 0
    for subscription in (record, stopped):
        for length, ts in _table(meter, subscription, writer.id):
            assert ts >= _kept_from(length, clock)
    rows = meter.rows(f"SELECT step, ts FROM {FILE_STEPS} s WHERE device_id = %s", keys.issuer.id)
    assert rows
    assert all(summary.ms_of(ts) >= _kept_from(step, clock) for step, ts in rows)
    with transaction(keys.hub.pool) as connection:
        assert steps.prune(connection, clock, None, None, batch=100).removed == 0


_MERGED = (
    "SELECT m.since, m.at, m.read, m.general, m.fable FROM {table} s"
    " JOIN unnest(%s::integer[], %s::timestamptz[]) AS k(step, kept) ON k.step = s.step"
    " CROSS JOIN LATERAL hub.course_merge(s.since, s.at, {read}, s.general, s.fable,"
    " NULL, NULL, NULL, NULL, NULL, s.step, k.kept, false) m WHERE {key} = %s ORDER BY s.step"
)
"""What `hub.course_merge` without new elements leaves of each packed row of a record or token file: the cut the sweep
made before Review 1 of #3046 at 959f4cd2 (null `since`: the row goes)."""
_PACKED = "SELECT s.since, s.at, {read}, s.general, s.fable FROM {table} s WHERE {key} = %s ORDER BY s.step"


def _random_row(rng: random.Random, length: int, kept: datetime) -> tuple[datetime, list[Any], list[Any], list[Any]]:
    """A packed row of `length` that starts up to five steps before `kept` and ends up to three after it (or, now and
    then, before it), with gaps anywhere, also right at `kept`; the first and the last element hold a value."""
    size = timedelta(seconds=length)
    since = kept - size * rng.randint(1, 5)
    count = rng.choice([rng.randint(1, 4), rng.randint(5, 9)])
    held = [index in (0, count - 1) or rng.random() < 0.5 for index in range(count)]
    at = [since + size * index + timedelta(seconds=7) if has else None for index, has in enumerate(held)]
    general = [rng.uniform(0, 100) if has else None for has in held]
    fabled = [has and (index == 0 or rng.random() < 0.8) for index, has in enumerate(held)]
    fable = [rng.uniform(0, 100) if has else None for has in fabled]
    return since, at, general, fable


def test_the_cut_of_the_sweep_leaves_what_the_merge_without_new_steps_leaves(keys: Keys) -> None:
    """Review 1 of #3046 at 959f4cd2 (merge blocker, harm rule): the sweep cut the older steps off a packed row through
    the loop of `hub.course_merge`, about 1.4 ms a row of 363 elements. It cuts with array slices now
    (`steps.CUT_FROM`): for rows of every length with gaps anywhere, also at the oldest kept step and after it, it
    leaves exactly what that function leaves - the same start, the same elements, a row without a kept value gone."""
    meter = keys.bill.meter
    rng = random.Random(30463)
    clock = meter.hub.clock()
    lengths = list(steps.STEPS)
    kept = [datetime.fromtimestamp(_kept_from(length, clock) / 1000, tz=clock.tzinfo) for length in lengths]
    records = [_further(meter, meter.scene.writer) for _ in range(12)]
    devices = [new_id() for _ in range(12)]
    for record in records:
        for length, oldest in zip(lengths, kept, strict=True):
            since, at, general, fable = _random_row(rng, length, oldest)
            meter.execute(
                "INSERT INTO hub.subscription_course (credential_id, step, owner_id, since, at, general, fable)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s)",
                record,
                length,
                meter.scene.writer.id,
                since,
                at,
                general,
                fable,
            )
    for device in devices:
        for length, oldest in zip(lengths, kept, strict=True):
            since, at, general, fable = _random_row(rng, length, oldest)
            reads = [None if value is None else rng.random() < 0.7 for value in at]
            meter.execute(
                "INSERT INTO hub.operator_course (device_id, label, step, since, at, read, general, fable)"
                " VALUES (%s, 'seat-a', %s, %s, %s, %s, %s, %s)",
                device,
                length,
                since,
                at,
                reads,
                general,
                fable,
            )
    tables = (
        ("hub.subscription_course", "NULL::boolean[]", "s.credential_id", records),
        ("hub.operator_course", "s.read", "s.device_id", devices),
    )
    expected: dict[str, list[tuple[Any, ...]]] = {}
    for table, read, column, keys_of in tables:
        merged = _MERGED.format(table=table, read=read, key=column)
        for key in keys_of:
            expected[key] = [row for row in meter.rows(merged, lengths, kept, key) if row[0] is not None]
    assert any(len(rows) < len(lengths) for rows in expected.values())  # some rows go
    after_record: UUID | None = None
    after_file: tuple[UUID, str] | None = None
    records_left = files_left = True
    while records_left or files_left:
        with transaction(keys.hub.pool) as connection:
            pruned = steps.prune(
                connection, clock, after_record, after_file, batch=5, records=records_left, files=files_left
            )
        if records_left:
            after_record = pruned.credential
            records_left = after_record is not None
        if files_left:
            after_file = pruned.file
            files_left = after_file is not None
    for table, read, column, keys_of in tables:
        for key in keys_of:
            found = meter.rows(_PACKED.format(table=table, read=read, key=column), key)
            assert found == expected[key], (table, key)


def _file_reference(meter: Meter, device: str, label: str) -> Steps:
    rows = meter.rows(
        "SELECT at, entry FROM hub.operator_sample WHERE device_id = %s AND label = %s ORDER BY at", device, label
    )
    until = max(row[0] for row in rows) + timedelta(days=1)
    samples: list[summary.Sample] = [
        summary.file_sample_of(summary.ms_of(at), history.file_sample(at, entry, until)) for at, entry in rows
    ]
    return _expected(samples, summary.FileSeries(samples))  # type: ignore[arg-type]


def _file_table(meter: Meter, device: str, label: str) -> Steps:
    rows = meter.rows(
        f"SELECT step, ts, at, general, fable FROM {FILE_STEPS} s WHERE device_id = %s AND label = %s", device, label
    )
    return {(step, summary.ms_of(ts)): (summary.ms_of(at), general, fable) for step, ts, at, general, fable in rows}


def test_a_token_file_keeps_its_steps_per_device_and_a_read_sample_beats_one_never_read(keys: Keys) -> None:
    meter = keys.bill.meter
    rng = random.Random(13)
    device, other = new_id(), new_id()
    start = bucket_start(meter.hub.clock()) - timedelta(hours=9)
    moments = [start + timedelta(minutes=5 * index, seconds=rng.randint(0, 299)) for index in range(0, 100, 7)]
    order = list(enumerate(moments))
    rng.shuffle(order)
    for index, moment in order:
        read = index > 2  # the first three samples are of a device that never read the file
        resets = format_time(moment + timedelta(minutes=rng.randint(5, 300)))
        windows = [window("five_hour", rng.randint(0, 100), resets), window("seven_day", rng.randint(0, 100))]
        entry = _subscription("seat-a", "usable", windows=windows, fetched_at=format_time(moment) if read else None)
        assert _store_file(keys, device, "seat-a", moment, entry)
        assert _file_table(meter, device, "seat-a") == _file_reference(meter, device, "seat-a")
        assert _newest_table(meter) == _newest_expected(meter)
    # another device's file of the same label keeps its own steps
    moment = moments[-1]
    entry = _subscription("seat-a", "usable", fetched_at=format_time(moment))
    _store_file(keys, other, "seat-a", moment, entry)
    assert _file_table(meter, device, "seat-a") == _file_reference(meter, device, "seat-a")
    assert _file_table(meter, other, "seat-a") == _file_reference(meter, other, "seat-a")


def _file_entry(rng: random.Random, moment: datetime, read: bool) -> dict[str, Any]:
    resets = format_time(moment + timedelta(minutes=rng.randint(5, 300)))
    windows = [window("five_hour", rng.randint(0, 100), resets), window("seven_day", rng.randint(0, 100))]
    return _subscription("seat-a", "usable", windows=windows, fetched_at=format_time(moment) if read else None)


def _store_files(keys: Keys, rng: random.Random, start: datetime, order: tuple[tuple[int, bool], ...]) -> None:
    """Store the samples of a new device's token file `seat-a` at `start` plus the seconds of `order`, read or not, in
    that order; after each one the steps equal the computation from every stored sample."""
    meter = keys.bill.meter
    device = new_id()
    for seconds, read in order:
        moment = start + timedelta(seconds=seconds)
        assert _store_file(keys, device, "seat-a", moment, _file_entry(rng, moment, read))
        assert _file_table(meter, device, "seat-a") == _file_reference(meter, device, "seat-a"), (order, seconds)
        assert _newest_table(meter) == _newest_expected(meter), (order, seconds)


def test_a_read_sample_after_newer_ones_never_read_takes_every_step_up_to_the_newest_sample(keys: Keys) -> None:
    """Review 2 of #2448 at 812a5bfe, finding 1: a read sample that comes after newer samples of a device that never
    read the file, with no later read sample, is the sample `FileSeries.before` gives at every step end after it, so it
    writes every step up to the one that holds the newest sample, not only its own; a further sample never read
    afterwards keeps it."""
    start = bucket_start(keys.bill.meter.hub.clock()) - timedelta(hours=8) + timedelta(seconds=40)
    _store_files(keys, random.Random(17), start, ((7200, False), (14400, False), (0, True), (21600, False)))


def test_a_sample_never_read_that_replaces_a_read_one_of_its_bucket_leaves_no_step_of_it(keys: Keys) -> None:
    """Review 2 of #2448 at 812a5bfe, finding 2: `UPSERT_OPERATOR` keeps the newer measurement of a bucket, also one of
    a device that no longer read the file (a runner after its restart); the steps that held the replaced read sample
    then take what `FileSeries.before` gives from the stored samples - an older read sample, else the newest sample."""
    rng = random.Random(19)
    start = bucket_start(keys.bill.meter.hub.clock()) - timedelta(hours=5) + timedelta(seconds=10)
    for order in (
        ((0, True), (120, False)),
        ((-3600, True), (3600, True), (0, True), (120, False)),
        ((0, True), (3600, False), (7200, False), (120, False)),
    ):
        _store_files(keys, rng, start, order)


def _kept(found: Steps, newest: datetime) -> Steps:
    return {key: value for key, value in found.items() if key[1] >= _kept_from(key[0], newest)}


def _within_kept(found: Steps, newest: datetime) -> None:
    """At most `KEPT` steps per length, none older than the length keeps from the newest sample."""
    for length in steps.STEPS:
        starts = [ts for step, ts in found if step == length]
        assert len(starts) <= steps.KEPT[length], length
        assert all(ts >= _kept_from(length, newest) for ts in starts), length


def test_a_late_sample_writes_only_the_steps_kept_from_the_newest_sample(keys: Keys) -> None:
    """Review 2 of #2448 at d4500a8b, set aside (1), the 100 ms rule: a sample 90 days older than the newest one of its
    subscription wrote every step from its own up to the newest (31,680 rows of a token file in one statement, 164.7 ms
    cold) and its replacement reset as many. The steps a length keeps count from the newest sample, so a late sample
    writes at most `KEPT` per length, and its replacement resets no more."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    rng = random.Random(31)
    clock = meter.hub.clock()
    newest, late = clock - timedelta(minutes=10), bucket_start(clock) - timedelta(days=90) + timedelta(seconds=40)
    device = new_id()
    for moment, read in ((newest, False), (late, True), (late + timedelta(seconds=90), False)):
        assert _store_file(keys, device, "seat-a", moment, _file_entry(rng, moment, read))
        found = _file_table(meter, device, "seat-a")
        _within_kept(found, newest)
        assert found == _kept(_file_reference(meter, device, "seat-a"), newest), (moment, read)
    record = _further(meter, writer)
    for moment in (newest, late):
        assert _store(keys, record, writer.id, moment, _record_sample(rng, moment, meter.low.id))
        found = _table(meter, record, writer.id)
        _within_kept(found, newest)
        assert found == _kept(_reference(meter, record, writer.id), newest), moment


def test_a_replaced_read_sample_without_steps_and_an_older_measurement_write_none(keys: Keys) -> None:
    """Review 2 of #2448 at d4500a8b, finding 1: a read sample without steps (stored before the steps were written,
    the backfill of part 2 fills them) replaced by one never read leaves no step to reset; an older measurement of a
    bucket is no sample, so it writes no step."""
    meter = keys.bill.meter
    rng = random.Random(37)
    device = new_id()
    moment = bucket_start(meter.hub.clock()) - timedelta(hours=2) + timedelta(seconds=30)
    meter.execute(
        "INSERT INTO hub.operator_sample (device_id, label, bucket, at, entry) VALUES (%s, 'seat-a', %s, %s, %s)",
        device,
        bucket_start(moment),
        moment,
        Jsonb(_file_entry(rng, moment, True)),
    )
    assert _file_table(meter, device, "seat-a") == {}
    replacing = moment + timedelta(seconds=60)
    with transaction(keys.hub.pool) as connection:
        entry = _file_entry(rng, replacing, False)
        assert history.store_file_sample(connection, UUID(device), "seat-a", replacing, entry)
    kept = _file_table(meter, device, "seat-a")
    assert kept == _file_reference(meter, device, "seat-a")
    assert {at for at, _general, _fable in kept.values()} == {summary.ms_of(replacing)}
    older = moment + timedelta(seconds=10)
    with transaction(keys.hub.pool) as connection:
        assert not history.store_file_sample(connection, UUID(device), "seat-a", older, _file_entry(rng, older, True))
    assert _file_table(meter, device, "seat-a") == kept


def test_a_new_owners_sample_in_a_bucket_of_the_former_owner_writes_the_steps_of_the_stored_sample(keys: Keys) -> None:
    """Review 2 of #2448 at 812a5bfe, finding 5: `UPSERT_SAMPLE` replaces the measurement of a bucket and keeps the
    stored row's owner (as develop does), and a step belongs to the owner stored with its sample
    (`steps`), so the steps follow the stored row: the former owner's steps take the new measurement, the
    new owner gets no step of a sample it has not."""
    meter = keys.bill.meter
    writer, reader = meter.scene.writer, meter.scene.reader
    record = _further(meter, writer)
    rng = random.Random(29)
    start = bucket_start(meter.hub.clock()) - timedelta(hours=3)
    for seconds in (20, 3600 + 20):
        moment = start + timedelta(seconds=seconds)
        assert _store(keys, record, writer.id, moment, _record_sample(rng, moment, meter.low.id))
    meter.execute("UPDATE hub.credential SET owner_id = %s WHERE id = %s", reader.id, record)
    moment = start + timedelta(seconds=3600 + 200)
    assert _store(keys, record, reader.id, moment, _record_sample(rng, moment, meter.low.id))
    [(owner,)] = meter.rows(
        "SELECT owner_id FROM hub.subscription_sample WHERE credential_id = %s AND at = %s", record, moment
    )
    assert str(owner) == writer.id
    assert _table(meter, record, writer.id) == _reference(meter, record, writer.id)
    assert _table(meter, record, reader.id) == _reference(meter, record, reader.id) == {}
    assert _newest_table(meter) == _newest_expected(meter)


def test_the_job_prune_steps_runs_a_pass_from_where_the_last_one_ended(keys: Keys) -> None:
    """Review 2 of #2448 at 812a5bfe, finding 4: the job `subscriptions.prune_steps` itself (`jobs.StepSweep`) removes
    the expired steps of a record no longer measured on the hub clock, keeps its place, and its next pass from the
    first record removes nothing more."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    clock = meter.hub.clock()
    stopped = _further(meter, writer)
    gone = clock - timedelta(days=2)
    assert _store(keys, stopped, writer.id, gone, _record_sample(random.Random(23), gone, meter.low.id))
    expired = [key for key in _table(meter, stopped, writer.id) if key[1] < _kept_from(key[0], clock)]
    assert expired
    [job] = [job for job in jobs.JOBS if job.name == "subscriptions.prune_steps"]
    assert isinstance(job.run, jobs.StepSweep)
    sweep = jobs.StepSweep()
    context = SimpleNamespace(pool=keys.hub.pool, clock=lambda: clock)
    assert sweep(context) >= len(expired)
    assert (sweep.credential, sweep.file) == (None, None)  # one pass reached the end of both tables
    assert all(ts >= _kept_from(length, clock) for length, ts in _table(meter, stopped, writer.id))
    assert sweep(context) == 0


def test_a_pass_of_the_sweep_runs_its_steps_each_in_its_own_transaction(keys: Keys, monkeypatch: Any) -> None:
    """Review 2 of #3046 at 959f4cd2 (merge blocker, harm rule): one pass of the sweep pruned 100 records and 100
    devices in one transaction, and its statement for 100 devices with two token files each took 245.6 ms while it held
    the locks of the whole batch. A pass is now at most `jobs.SWEEP_STEPS` steps of at most `steps.BATCH` records and
    token files, each its own transaction with a pause after it; it goes on where the step before ended, takes no kind
    again once its batch reached the end, ends when both did, and the next pass goes on from where it stopped."""
    meter = keys.bill.meter
    writer = meter.scene.writer
    clock = meter.hub.clock()
    rng = random.Random(30463)
    gone = clock - timedelta(days=2)
    records = [_further(meter, writer) for _ in range(steps.BATCH * 3 - 1)]
    for record in records:
        assert _store(keys, record, writer.id, gone, _record_sample(rng, gone, meter.low.id), drain=False)
    device = new_id()
    labels = [f"seat-{index:02}" for index in range(steps.BATCH * 3 - 2)]
    for label in labels:
        entry = _subscription(label, "usable", fetched_at=format_time(gone))
        assert _store_file(keys, device, label, gone, entry, drain=False)
    drained(keys.hub)
    # only these records and token files have packed rows, and each of them a step the sweep removes
    assert meter.rows("SELECT count(DISTINCT credential_id) FROM hub.subscription_course") == [(len(records),)]
    assert meter.rows("SELECT count(DISTINCT (device_id, label)) FROM hub.operator_course") == [(len(labels),)]
    for record in records:
        assert any(ts < _kept_from(length, clock) for length, ts in _table(meter, record, writer.id))
    commits: list[int] = []
    pauses: list[float] = []
    transaction_of = transaction

    def counted(pool: Any) -> Any:
        commits.append(1)
        return transaction_of(pool)

    monkeypatch.setattr(jobs, "SWEEP_STEPS", 2)
    monkeypatch.setattr(jobs, "transaction", counted)
    context = SimpleNamespace(pool=keys.hub.pool, clock=lambda: clock)
    sweep = jobs.StepSweep()
    assert sweep(context, sleep=pauses.append) > 0
    # two steps of `steps.BATCH` records and token files, each its own transaction with its pause; both go on after them
    assert (len(commits), pauses) == (2, [jobs.FILL_PAUSE_SECONDS] * 2)
    assert None not in (sweep.credential, sweep.file)
    commits.clear()
    pauses.clear()
    assert sweep(context, sleep=pauses.append) > 0
    # the last records and token files (fewer than a batch) in the first step of this pass, which ends there
    assert (len(commits), pauses) == (1, [])
    assert (sweep.credential, sweep.file) == (None, None)
    for record in records:
        assert all(ts >= _kept_from(length, clock) for length, ts in _table(meter, record, writer.id))
    rows = meter.rows(f"SELECT step, ts FROM {FILE_STEPS} s WHERE device_id = %s", device)
    assert rows
    assert all(summary.ms_of(ts) >= _kept_from(step, clock) for step, ts in rows)
    assert sweep(context, sleep=pauses.append) == 0


def _sample_reads(keys: Keys, statement: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    """Every node of the executed plan of `statement` that reads a table of samples (`EXPLAIN (ANALYZE, FORMAT JSON)`),
    with its result."""
    with keys.hub.pool.connection() as connection:
        found = connection.execute(statement, params).fetchone()
        [(plan,)] = connection.execute(f"EXPLAIN (ANALYZE, FORMAT JSON) {statement}", params).fetchall()
    nodes: list[dict[str, Any]] = []

    def walk(node: dict[str, Any]) -> None:
        if node.get("Relation Name") in ("subscription_sample", "operator_sample"):
            nodes.append({**node, "found": found})
        for child in node.get("Plans", []):
            walk(child)

    walk(plan[0]["Plan"])
    return nodes


def _bounded(nodes: list[dict[str, Any]], index: str) -> None:
    """One read of at most two index rows, whatever the samples around it: no filter drops rows the scan read."""
    assert [node["Index Name"] for node in nodes] == [index], nodes
    [node] = nodes
    assert node["Node Type"] in ("Index Scan", "Index Only Scan"), node
    assert node["Actual Rows"] <= 2, node
    assert node.get("Rows Removed by Filter", 0) == 0, node


def test_the_lookups_of_a_sample_read_at_most_two_rows_when_none_matches(keys: Keys) -> None:
    """Review 2 of #2448 at 812a5bfe, finding 3 (100 ms per statement, ADR-1191): the read sample before and after a
    token file's sample probe the read samples in the order (`label`, `device_id`, `bucket`) (`operator_sample_read`)
    and the owner's sample before and after a record's sample probe (`credential_id`, `owner_id`, `bucket`)
    (`subscription_sample_owner_bucket`), so a device that never read the file between two devices that did, and the
    first sample of a record's new owner, read two rows, not the kept history."""
    meter = keys.bill.meter
    writer, reader = meter.scene.writer, meter.scene.reader
    clock = bucket_start(meter.hub.clock())
    first = clock - timedelta(hours=40)
    low, middle, high = sorted(UUID(new_id()) for _ in range(3))
    unread = Jsonb(_subscription("seat-a", "usable"))
    read = Jsonb(_subscription("seat-a", "usable", fetched_at=format_time(first)))
    for device, entry in ((low, read), (middle, unread), (high, read)):
        meter.execute(
            "INSERT INTO hub.operator_sample (device_id, label, bucket, at, entry) SELECT %s, 'seat-a', b, b, %s"
            " FROM generate_series(%s::timestamptz, %s::timestamptz, interval '5 minutes') b",
            device,
            entry,
            first,
            clock,
        )
    record = _further(meter, writer)
    payload = Jsonb({"unreadable": True, "windows": []})
    meter.execute(
        "INSERT INTO hub.subscription_sample (credential_id, owner_id, bucket, at, reading, state, fable_state)"
        " SELECT %s, %s, b, b, %s, %s, %s"
        " FROM generate_series(%s::timestamptz, %s::timestamptz, interval '5 minutes') b",
        record,
        writer.id,
        payload,
        payload,
        payload,
        first,
        clock,
    )
    meter.execute("ANALYZE hub.operator_sample")
    meter.execute("ANALYZE hub.subscription_sample")
    later = clock + timedelta(minutes=5)
    for statement, moment in ((steps.FILE_BEFORE_READ, later), (steps.FILE_AFTER_READ, first)):
        nodes = _sample_reads(keys, statement, {"device": middle, "label": "seat-a", "at": moment, "bucket": moment})
        assert nodes[0]["found"] is None
        _bounded(nodes, "operator_sample_read")
    for statement, moment in ((steps.RECORD_BEFORE, later), (steps.RECORD_AFTER, first)):
        params = {"id": UUID(record), "owner": UUID(reader.id), "at": moment, "bucket": moment}
        nodes = _sample_reads(keys, statement, params)
        assert nodes[0]["found"] is None
        _bounded(nodes, "subscription_sample_owner_bucket")


def test_the_packed_step_tables_have_one_key_and_vacuum_by_fixed_thresholds(keys: Keys) -> None:
    for table, key in (
        ("subscription_course", "(credential_id, step, owner_id)"),
        ("operator_course", "(device_id, label, step)"),
    ):
        indexes = keys.rows(
            "SELECT pg_get_indexdef(indexrelid) FROM pg_index WHERE indrelid = %s::regclass", f"hub.{table}"
        )
        assert [row[0].split(" USING btree ")[1] for row in indexes] == [key]
        [(options,)] = keys.rows("SELECT reloptions FROM pg_class WHERE oid = %s::regclass", f"hub.{table}")
        assert {option.split("=")[0] for option in options} >= {
            "autovacuum_vacuum_scale_factor",
            "autovacuum_vacuum_threshold",
            "autovacuum_vacuum_insert_scale_factor",
            "autovacuum_vacuum_insert_threshold",
            "autovacuum_analyze_scale_factor",
            "autovacuum_analyze_threshold",
        }
