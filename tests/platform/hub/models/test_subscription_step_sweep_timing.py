"""U-HUB-subscriptions (timing, ADR-1191; ADR-3046 decision 7): every step of the job `subscriptions.prune_steps`
(`jobs.StepSweep`, `steps.prune`) holds the locks of its records and token files (`steps.STEP_LOCK`) for less than
100 ms, from its first statement to its commit, a request of a swept record waits less than 100 ms for its lock, and
every statement stays within 100 ms, at the worst volume of the reviews of #3046 at 959f4cd2: 100 records with packed
rows of all four lengths for three owners each (Review 1) and 100 devices with two token files each (Review 2), every
packed row full (the kept steps and two older ones, which the sweep cuts off), so each step rewrites every packed row
of its batch. While the first round of passes runs, a thread takes the lock of one swept record after the other, as a
push does (`steps.lock_record`), and times how long each waits.

The rows are written directly (the sweep reads only the packed rows, `hub.subscription_course` and
`hub.operator_course`); each figure is a fixed share, as in `test_subscription_step_course_timing.py`. The job runs its
passes as the hub runs them, until both kinds reached the end once; each step is timed around its transaction (the time
it holds the locks), each statement by the hub's own timer (`agent_hub.http.timing.TIMINGS.statement`);
`tests/platform/hub/statement_budget.py` fails the test on any statement of the hub over 100 ms besides.

With `AGENT_HUB_SWEEP_ONE_BATCH` (the figure "before" of the pull request; never set in CI) the test prunes the same
rows in one transaction of every record and token file, as one pass did before the fix, and only prints its figures."""

from __future__ import annotations

import os
import random
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest

from agent_hub.db.pool import transaction
from agent_hub.http import timing
from agent_hub.subscriptions import jobs, steps
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.models.support import Keys
from tests.platform.hub.models.test_subscription_history import _further
from tests.platform.hub.orgs.support import new_id

ONE_BATCH = os.environ.get("AGENT_HUB_SWEEP_ONE_BATCH") is not None
"""The measurement of the figure before the fix (module docstring); never set in CI."""
BOUND = timing.BUDGET_SECONDS
"""ADR-1191 section 1: every statement within 100 ms, each single one; and a step holds its locks no longer."""
RECORDS = 100
OWNERS = 3
"""The worst case of Review 1 of #3046 at 959f4cd2: 100 records with packed rows of all four lengths for three owners
each (520 ms for the cut of one statement through `hub.course_merge`)."""
DEVICES = 100
LABELS = ("seat-a", "seat-b")
"""The volume of Review 2 of #3046 at 959f4cd2 (`tr-49f55c22983c`): 100 devices with two token files each."""
EXTRA = 2
"""The steps before the oldest one each length keeps: the sweep cuts them off every row."""

_ARRAYS = (
    "array_agg(l.since + make_interval(secs => l.length * i + 10) ORDER BY i),{read}"
    " array_agg(42.5::float8 ORDER BY i), array_agg(17.5::float8 ORDER BY i)"
)
_LENGTHS = (
    " CROSS JOIN unnest(%(lengths)s::integer[], %(sinces)s::timestamptz[], %(counts)s::integer[])"
    " AS l(length, since, n) CROSS JOIN LATERAL generate_series(0, l.n - 1) AS i"
)
_RECORD_ROWS = (
    "INSERT INTO hub.subscription_course (credential_id, step, owner_id, since, at, general, fable)"
    f" SELECT c.id, l.length, o.owner_id, l.since, {_ARRAYS.format(read='')}"
    " FROM unnest(%(ids)s::uuid[]) AS c(id) CROSS JOIN unnest(%(owners)s::uuid[]) AS o(owner_id)"
    f"{_LENGTHS} GROUP BY c.id, o.owner_id, l.length, l.since"
)
"""Per record, owner and length one full packed row: every kept step and `EXTRA` older ones, each with a value."""
_FILE_ROWS = (
    "INSERT INTO hub.operator_course (device_id, label, step, since, at, read, general, fable)"
    f" SELECT f.device_id, f.label, l.length, l.since, {_ARRAYS.format(read=' array_agg(true ORDER BY i),')}"
    " FROM unnest(%(devices)s::uuid[], %(labels)s::text[]) AS f(device_id, label)"
    f"{_LENGTHS} GROUP BY f.device_id, f.label, l.length, l.since"
)
"""The same per device and token file."""
_EXPIRED = (
    "SELECT count(*) FROM {table} s JOIN unnest(%(lengths)s::integer[], %(kept)s::timestamptz[]) AS k(length, kept)"
    " ON k.length = s.step WHERE s.since < k.kept"
)
"""The packed rows that still hold a step older than their length keeps."""


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, float]]:
    """Each statement the hub's own timer records (`<owner> <statement shape>`, seconds) from the moment the test clears
    the list on."""
    found: list[tuple[str, float]] = []
    statement = timing.TIMINGS.statement

    def on_statement(owner: str, shape: timing.Shape, seconds: float) -> None:
        found.append((f"{owner} {shape.digest} {shape.text[:90]}", seconds))
        statement(owner, shape, seconds)

    monkeypatch.setattr(timing.TIMINGS, "statement", on_statement)
    return found


def _grid(now: datetime, length: int) -> datetime:
    """The start of the step of `length` that holds `now`."""
    seconds = int(now.timestamp()) // length * length
    return datetime.fromtimestamp(seconds, tz=UTC)


def _lengths(now: datetime) -> dict[str, list[Any]]:
    """Per length the start of its full row (`EXTRA` steps before the oldest one it keeps), its number of steps and the
    oldest step it keeps at `now`."""
    lengths = list(steps.STEPS)
    kept = [_grid(now, length) - timedelta(seconds=length * (steps.KEPT[length] - 1)) for length in lengths]
    sinces = [first - timedelta(seconds=length * EXTRA) for first, length in zip(kept, lengths, strict=True)]
    counts = [steps.KEPT[length] + EXTRA for length in lengths]
    return {"lengths": lengths, "sinces": sinces, "counts": counts, "kept": kept}


def _seed(keys: Keys, migrated_db: HubDatabase, now: datetime) -> dict[str, list[Any]]:
    """The records and token files with their full packed rows (module docstring); the lengths of `_lengths`."""
    meter = keys.bill.meter
    ids = [_further(meter, meter.scene.writer) for _ in range(RECORDS)]
    owners = [UUID(meter.scene.writer.id), *(UUID(new_id()) for _ in range(OWNERS - 1))]
    devices = [new_id() for _ in range(DEVICES)]
    pairs = {
        "devices": [UUID(device) for device in devices for _ in LABELS],
        "labels": [label for _ in devices for label in LABELS],
    }
    lengths = _lengths(now)
    shape = {key: lengths[key] for key in ("lengths", "sinces", "counts")}
    with transaction(keys.hub.pool) as connection:
        connection.execute(_RECORD_ROWS, {"ids": [UUID(record) for record in ids], "owners": owners, **shape})
        connection.execute(_FILE_ROWS, {**pairs, **shape})
    with migrated_db.admin() as admin:
        admin.execute("ANALYZE hub.subscription_course")
        admin.execute("ANALYZE hub.operator_course")
    expected = (RECORDS * OWNERS * len(steps.STEPS), DEVICES * len(LABELS) * len(steps.STEPS))
    assert _expired(keys, lengths) == expected
    return {**lengths, "records": ids}


@pytest.fixture
def sweep_volume(keys: Keys, migrated_db: HubDatabase) -> dict[str, list[Any]]:
    """The seed of `_seed` at the hub's clock, as a fixture: its bulk statements are setup, not the timed sweep
    (`tests/platform/hub/statement_budget.py`, `fixture_setup`, reports them without failing)."""
    with statement_budget.fixture_setup("sweep_volume"):
        return _seed(keys, migrated_db, keys.hub.clock())


def _expired(keys: Keys, lengths: dict[str, list[Any]]) -> tuple[int, int]:
    """The packed rows of records and of token files that still hold a step older than their length keeps."""
    params = {"lengths": lengths["lengths"], "kept": lengths["kept"]}
    counts: list[int] = []
    with keys.hub.pool.connection() as connection:
        for table in ("hub.subscription_course", "hub.operator_course"):
            [(count,)] = connection.execute(_EXPIRED.format(table=table), params).fetchall()
            counts.append(int(count))
    return counts[0], counts[1]


def _slowest(items: list[tuple[str, float]], count: int = 2) -> str:
    ranked = sorted(items, key=lambda item: -item[1])
    return "".join(f" | {item[1] * 1000:.1f} ms {item[0][:80]}" for item in ranked[:count])


def _round_of_passes(sweep: jobs.StepSweep, context: Any) -> tuple[int, int]:
    """Passes of the job until both kinds reached the end once: the rows changed and the passes."""
    removed, passes = 0, 0
    while True:
        removed += sweep(context, sleep=lambda _seconds: None)
        passes += 1
        if (sweep.credential, sweep.file) == (None, None) or passes >= 20:
            return removed, passes


class _Requests:
    """Requests of the swept records in a thread of their own, one after the other, as pushes take their lock
    (`steps.lock_record`): each timed from its start to the moment it holds the lock - the time it waits for a step
    of the sweep."""

    def __init__(self, keys: Keys, records: list[UUID]) -> None:
        self.keys, self.records = keys, records
        self.waits: list[float] = []
        self.errors: list[BaseException] = []
        self.done = threading.Event()
        self.thread = threading.Thread(target=self.run)

    def run(self) -> None:
        rng = random.Random(30465)
        try:
            while not self.done.is_set():
                record = rng.choice(self.records)
                started = time.perf_counter()
                with transaction(self.keys.hub.pool) as connection:
                    steps.lock_record(connection, record)
                    self.waits.append(time.perf_counter() - started)
                time.sleep(0.001)
        except BaseException as error:  # handed to the test's thread
            self.errors.append(error)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.done.set()
        self.thread.join(timeout=30)
        assert not self.thread.is_alive()


@pytest.mark.timing
@pytest.mark.timeout(1800)
def test_every_step_of_the_sweep_holds_its_locks_and_each_statement_within_100_ms(
    keys: Keys,
    sweep_volume: dict[str, list[Any]],
    captured: list[tuple[str, float]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = keys.hub.clock()
    lengths = sweep_volume
    if ONE_BATCH:
        captured.clear()
        started = time.perf_counter()
        with transaction(keys.hub.pool) as connection:
            removed = steps.prune(connection, clock, None, None, batch=DEVICES * len(LABELS)).removed
        took = time.perf_counter() - started
        print(
            f"\nSTEP-SWEEP one batch: {removed} rows, transaction {took * 1000:.1f} ms,"
            f" statements {len(captured)}, slowest{_slowest(captured)}"
        )
        return
    held: list[float] = []
    transaction_of = transaction

    @contextmanager
    def timed(pool: Any) -> Iterator[Any]:
        """The step's transaction, timed from its start to its commit: the time the step holds its locks."""
        started = time.perf_counter()
        with transaction_of(pool) as connection:
            yield connection
        held.append(time.perf_counter() - started)

    monkeypatch.setattr(jobs, "transaction", timed)
    context = SimpleNamespace(pool=keys.hub.pool, clock=lambda: clock)
    sweep = jobs.StepSweep()
    requests = _Requests(keys, [UUID(record) for record in sweep_volume["records"]])
    captured.clear()
    requests.start()
    try:
        removed, passes = _round_of_passes(sweep, context)
    finally:
        requests.stop()
    # a record a request held at a step's try is left to the next round, which runs without requests
    more, again = _round_of_passes(sweep, context)
    removed, passes = removed + more, passes + again
    assert requests.errors == []
    waits = requests.waits
    # every packed row of every record and token file lost its older steps, in bounded steps
    assert _expired(keys, lengths) == (0, 0)
    assert removed == (RECORDS * OWNERS + DEVICES * len(LABELS)) * len(steps.STEPS)
    assert len(held) >= (DEVICES * len(LABELS)) // steps.BATCH
    assert waits
    statements = sorted(captured, key=lambda item: -item[1])
    text = (
        f"STEP-SWEEP records={RECORDS} owners={OWNERS} devices={DEVICES} files={DEVICES * len(LABELS)}"
        f" batch={steps.BATCH} steps_per_pass={jobs.SWEEP_STEPS}: {removed} rows in {passes} passes and"
        f" {len(held)} steps; step (locks held) median {sorted(held)[len(held) // 2] * 1000:.1f} ms,"
        f" slowest {max(held) * 1000:.1f} ms; requests {len(waits)}, {sum(wait > 0.001 for wait in waits)} of them"
        f" waited over 1 ms, the longest wait {max(waits) * 1000:.1f} ms;"
        f" statements {len(statements)}, slowest{_slowest(statements, 3)}"
    )
    print(f"\n{text}")
    assert max(held) < BOUND, text
    assert max(waits) < BOUND, text
    assert statements, text
    assert statements[0][1] < BOUND, text
