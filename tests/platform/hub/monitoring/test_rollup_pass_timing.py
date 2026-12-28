"""U-HUB-monitoring-timing (rule E-87, ADR-1191 sections 2 and 6, #2752): every statement of the job `monitoring.rollup`
(`rollup.roll_up`, one whole pass) within 100 ms at production's volume.

The estate (`SEED`) holds production's planner estimates of 2026-12-25 for the tables a pass reads, or a little more:
2,279,936 rollups of 103,047 sessions and work VMs (`metric_total`), 60,455 of them with a measured CPU
(`runner_usage_entity`), 404,161 raw samples of the last 7 h, 42,192 sessions, 475,742 rows of `reservation_counter` and
617,333 of `cost_hour`. `LIFE` and `DAYS` follow from them: the raw samples say how many entities live at a time, the
rollups per entity how long each does. Assumptions: 15 devices, every third VM of the counter a CI VM (39,645;
production's `ci_vm`: 3,536) and about every fifth work VM a test VM.

The scenes follow each other on that database, each a pass as the job runs it, committed:

- `history`: the derived tables are empty; the passes recompute the last 7 h and fold and back-fill the history step by
  step until nothing older is left. They were vacuumed while empty (`WRITTEN`): the plan PostgreSQL then keeps for a
  prepared statement read the whole growing `runner_usage_entity` for each entity, up to 273 ms (`rollup.OWN_PLANS`).
  Assumption: in production the passes are 5 minutes apart, the test stands in for that pause with a `CHECKPOINT`
  between two passes, never inside one. Not measured: the first pass after a hub restart, which can follow the one
  before after about 30 s.
- `steady`: a pass finds what it finds every five minutes. The counter's rows of the CI VMs were counted on since the
  last vacuum (`COUNTED_ON`), so their index sends the pass to the table for each.
- `named late`: the counter names `LATE` CI VMs only now, each of another hour of the last day, so the pass recomputes
  all these hours. Before #2752 one statement joined every entity of the history with its rollups for each touched hour.
- `standstill`: the pass finds the samples of 7 h at once.
- `expired`: 5-minute rollups past their retention are pruned (`rollup.prune_rollups`, rolled back).

Every statement is timed to its last row, printed by name with its slowest run, and held to 100 ms, the `COMMIT` of each
pass included. Beside each scene stands the slowest read of a probe outside the database (`Disk`), and beside each
statement over the bound the slowest one during it, in the failure's message too, so a stall of the machine's disk is
visible beside a slow statement; it excuses none. What the database's processes and the machine did during each
statement over 50 ms is printed as well (`server_watch`), also for one the statement budget names. At the end the
derived tables must hold what the rollups say (`_assert_sums`): nothing is lost or counted twice where a statement's
chunk, slice, hour or day ends.
"""

from __future__ import annotations

import mmap
import os
import random
import threading
import time
from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from psycopg import Connection

from agent_hub.monitoring import rollup
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.monitoring.server_watch import FLUSH, RECORDED_SECONDS, ServerWatch, Used, difference, used
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

pytestmark = [pytest.mark.timing, pytest.mark.timeout(600)]
BOUND_SECONDS = 0.100
"""ADR-1191 section 1, for every single statement."""
ENTITIES, LIFE, DAYS, DEVICES = 106_170, 21, 33, 15
"""The sessions (two of five) and work VMs, one born after the other over `DAYS` days and the day after them, each alive
for `LIFE` buckets of five minutes (about 230 at a time)."""
MEASURED = 35_200
"""The newest entities, whose work VMs have a measured CPU; the older work VMs have none, so `runner_usage_entity` gets
production's number of rows."""
SESSIONS, COUNTERS, COST_HOURS = 42_500, 475_742, 617_333
LATE, LATE_HOURS = 24, 2
STANDSTILL = timedelta(hours=7)
FIVE_MINUTES = timedelta(minutes=5)
SESSION = "md5('session-' || {0})::uuid"
SEED = f"""
CREATE TABLE public.entity AS
SELECT CASE WHEN i % 5 < 2 THEN 'session' ELSE 'workvm' END AS kind,
  CASE WHEN i % 5 < 2 THEN {SESSION.format("(i / 5 * 2 + i % 5)")}::text
    ELSE 'wvm-' || lpad(to_hex(i), 8, '0') END AS id,
  {SESSION.format("(i / 5 * 2 + i % 5 % 2)")} AS session_id, md5('device-' || i % {DEVICES})::uuid AS device_id,
  i % 5 < 2 OR i < {MEASURED} AS measured,
  date_bin('5 minutes', %(now)s::timestamptz + interval '1 day'
    - i * interval '{(DAYS + 1) * 86400 / ENTITIES} seconds', timestamptz 'epoch') AS born
FROM generate_series(0, {ENTITIES} - 1) i
UNION ALL
SELECT 'device', md5('device-' || d)::uuid::text, NULL, md5('device-' || d)::uuid, true,
  %(now)s::timestamptz - interval '{DAYS} days'
FROM generate_series(0, {DEVICES} - 1) d;
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, depth, state, created_at, ended_at)
SELECT {SESSION.format("i")}, md5('task-' || i % 3004)::uuid, md5('org-' || i % 20)::uuid, md5('wg-' || i % 60)::uuid,
  md5('user-' || i % 300)::uuid, md5('device-' || i % {DEVICES})::uuid, 0, 'stopped',
  %(now)s::timestamptz - i * interval '60 seconds', %(now)s::timestamptz - i * interval '60 seconds'
FROM generate_series(0, {SESSIONS} - 1) i;
INSERT INTO hub.metric_rollup (entity_kind, entity_id, ts, device_id, samples, cpu_ratio_avg, cpu_ratio_max,
  mem_used_bytes_avg, mem_used_bytes_max, mem_limit_bytes_avg, mem_limit_bytes_max, net_rx_bytes, net_tx_bytes,
  uptime_seconds, reachable, state, received_through)
SELECT e.kind, e.id, b, e.device_id, 20, CASE WHEN e.measured THEN 0.5 END, CASE WHEN e.measured THEN 0.9 END,
  1024, 2048, 4096, 4096, 7, n * 1000 + 1, 60, true, 'running', b + interval '5 minutes'
FROM public.entity e
CROSS JOIN LATERAL generate_series(0, CASE WHEN e.kind = 'device' THEN {DAYS} * 288 ELSE {LIFE} - 1 END) n
CROSS JOIN LATERAL (SELECT e.born + n * interval '5 minutes' AS b) x
WHERE b < %(raw)s ORDER BY b;
INSERT INTO hub.metric_total (entity_kind, entity_id, session_id, task_id, samples, measured_seconds, cpu_seconds,
  mem_seconds, first_at, last_at)
SELECT e.kind, e.id, e.session_id, s.task_id, 1, 0, 0, 0, e.born, e.born
FROM public.entity e JOIN hub.session s ON s.id = e.session_id WHERE e.kind = 'workvm' AND e.born < %(raw)s;
INSERT INTO hub.reservation_counter (session_id, vm_id, vm_kind, resource, price_id, quantity)
SELECT {SESSION.format(f"((i / 4) % {SESSIONS})")},
  CASE WHEN (i / 4) % 3 = 0 THEN 'wvm-f' || lpad(to_hex(i / 4), 7, '0') ELSE 'vm-' || lpad(to_hex(i / 4), 8, '0') END,
  CASE WHEN (i / 4) % 3 = 0 THEN 'ci' ELSE 'session' END, (ARRAY['held', 'vcpu', 'memory', 'disk'])[1 + i % 4], i % 4, i
FROM generate_series(0, {COUNTERS} - 1) i;
INSERT INTO hub.cost_hour (hour, session_id, task_id, org_id, wg_id, source, price_id, quantity)
SELECT date_trunc('hour', %(now)s::timestamptz - n * interval '60 seconds') + (j / 4 / {SESSIONS}) * interval '1 hour',
  {SESSION.format("n")}, md5('task-' || n % 3004)::uuid, md5('org-' || n % 20)::uuid, md5('wg-' || n % 60)::uuid,
  (ARRAY['held', 'vcpu', 'memory', 'disk'])[1 + j % 4], j % 4, 1000 + n
FROM generate_series(0, {COST_HOURS} - 1) j CROSS JOIN LATERAL (SELECT (j / 4) % {SESSIONS} AS n) x;
INSERT INTO hub.test_vm (vm_id, session_id, purpose, device_id, first_seen_at, recorded_at)
SELECT e.id, e.session_id, 'test_run', e.device_id, e.born, e.born + interval '1 minute' FROM public.entity e
WHERE e.kind = 'workvm' AND right(e.id, 1) IN ('2', '7', 'c') AND e.born < %(now)s;
INSERT INTO hub.metric_rollup_cursor (id, received_through) VALUES (1, %(raw)s)
  ON CONFLICT (id) DO UPDATE SET received_through = EXCLUDED.received_through
"""
"""Written as the superuser without triggers. The rollups lie in the order of time, as the passes write them, so those
of one entity are spread over the table. `entity` also holds the entities born within the day after `now`, so the
later scenes meet new ones. A work VM without raw samples has the session its total names (`rollup.owned`), so each of
the history has a total without any time."""
SAMPLES = f"""
INSERT INTO hub.metric_sample (entity_kind, entity_id, ts, device_id, session_id, cpu_ratio, mem_used_bytes,
  mem_limit_bytes, net_rx_bytes, net_tx_bytes, uptime_seconds, reachable, state, cpus, received_at)
SELECT e.kind, e.id, t, e.device_id, CASE WHEN e.kind = 'workvm' THEN e.session_id END, 0.5, 1024, 4096, 7,
  extract(epoch FROM t - e.born)::bigint, 60, true, 'running', 1, t + interval '1 second'
FROM generate_series(%(since)s::timestamptz, %(until)s::timestamptz - interval '15 seconds', interval '15 seconds') t
JOIN public.entity e ON e.kind = 'device' OR (e.born <= t AND e.born > t - interval '{LIFE * 5} minutes')
"""
NAMED_LATE = f"""
INSERT INTO hub.reservation_counter (session_id, vm_id, vm_kind, resource, price_id, quantity)
SELECT DISTINCT ON (date_trunc('hour', born)) session_id, id, 'ci', 'vcpu', 1, 1 FROM public.entity
WHERE kind = 'workvm' AND born <= %(now)s::timestamptz - interval '{LATE_HOURS} hours'
ORDER BY date_trunc('hour', born) DESC LIMIT {LATE}
"""
COUNTED_ON = "UPDATE hub.reservation_counter SET quantity = quantity + 1 WHERE vm_kind = 'ci' AND resource = 'held'"
"""A runtime item of each CI VM since the last vacuum."""
READ = (
    "hub.session",
    "hub.metric_rollup",
    "hub.metric_sample",
    "hub.reservation_counter",
    "hub.cost_hour",
    "hub.test_vm",
    "hub.metric_rollup_cursor",
)
WRITTEN = (
    "hub.metric_rollup_2h",
    "hub.device_capacity_step",
    "hub.runner_usage_entity",
    "hub.runner_usage_last",
    "hub.runner_usage_2h",
    "hub.runner_usage_day",
    "hub.runner_usage_hour",
    "hub.runner_usage_hour_kind",
    "hub.runner_usage_person_hour",
    "hub.runner_usage_person_day",
    "hub.metric_total",
    "hub.ci_vm",
)
NAMES = {
    value: name
    for name, value in vars(rollup).items()
    if name.isupper() and isinstance(value, str) and value.startswith(("SELECT ", "WITH ", "INSERT ", "DELETE "))
}


class Disk:
    """The disk seen from outside the database: about every 20 ms one read of 4 KiB of a file of its own, past the
    cache (`O_DIRECT`), on a thread of its own. It sees the database's disk where the test's directory lies on it."""

    SIZE, PAGE, PAUSE_SECONDS = 64 * 1024 * 1024, 4096, 0.02

    def __init__(self, path: Path) -> None:
        self.reads: list[tuple[float, float]] = []
        """Start and end of every read."""
        with path.open("wb") as file:
            file.write(os.urandom(self.SIZE))
            file.flush()
            os.fsync(file.fileno())
        self._file = os.open(path, os.O_RDONLY | os.O_DIRECT)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()

    def _read(self) -> None:
        with mmap.mmap(-1, self.PAGE) as page:  # `O_DIRECT` needs an aligned buffer
            while not self._stop.wait(self.PAUSE_SECONDS):
                begun = time.perf_counter()
                os.preadv(self._file, [page], random.randrange(self.SIZE // self.PAGE) * self.PAGE)
                self.reads.append((begun, time.perf_counter()))
        os.close(self._file)

    def close(self) -> None:
        """Ends the reads; the last one is in `reads` then."""
        self._stop.set()
        self._thread.join()

    def slowest_ms(self, since: float, until: float) -> float:
        """The slowest read that overlaps the span, 0 when none does."""
        first = bisect_right(self.reads, since, key=lambda read: read[1])
        after = bisect_left(self.reads, until, key=lambda read: read[0])
        return max((ended - begun for begun, ended in self.reads[first:after]), default=0.0) * 1000


@pytest.fixture
def disk(tmp_path: Path) -> Iterator[Disk]:
    probe = Disk(tmp_path / "probe.bin")
    yield probe
    probe.close()


@pytest.fixture
def server(migrated_db: HubDatabase, seeded: datetime, disk: Disk) -> Iterator[ServerWatch]:
    """The watch of the server (`server_watch`) once the estate is there; prints its lines whatever the test said."""
    watch = ServerWatch({**migrated_db.admin_params, "dbname": migrated_db.name}, disk.slowest_ms)
    yield watch
    watch.close()
    for line in watch.lines:
        print(line)
        job_summary(f"recorded: {line}")


class Timed:
    """The pass's connection, each statement timed to its last row (`execute` reads the whole answer). One longer than
    `RECORDED_SECONDS` is recorded by `server`, with what its process used read just outside the timed span."""

    def __init__(self, connection: Connection[Any], server: ServerWatch, scene: str) -> None:
        self.connection = connection
        self.server, self.scene, self.pid = server, scene, connection.info.backend_pid
        self.recorded = 0
        self.took: dict[str, list[tuple[float, float]]] = defaultdict(list)
        """Start and end of each run of a statement, by its name."""

    def _done(self, name: str, started: float, ended: float, before: Used | None) -> None:
        self.took[name].append((started, ended))
        if ended - started > RECORDED_SECONDS:
            after = used(self.pid)
            self.recorded += 1
            line = self.server.line(f"{self.scene}: {name}", started, ended, (self.pid, before, after))
            self.server.lines.append(line)

    def execute(self, query: str, params: Any = None) -> Any:
        before = used(self.pid)
        started = time.perf_counter()
        found = self.connection.execute(query, params)
        self._done(NAMES.get(query) or " ".join(query.split())[:60], started, time.perf_counter(), before)
        return found

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """The pass's transaction; its end, which writes the pass to the disk, is timed as `COMMIT`."""
        with self.connection.transaction():
            yield
            before = used(self.pid)
            begun = time.perf_counter()
        self._done("COMMIT", begun, time.perf_counter(), before)


@pytest.fixture
def seeded(watch: Watch, migrated_db: HubDatabase) -> datetime:
    """The estate of the module docstring with the raw samples of the last 7 h; the start of its newest bucket."""
    now = rollup.bucket_start(watch.now())
    raw = now - STANDSTILL
    with statement_budget.fixture_setup("seeded"), migrated_db.admin() as admin:
        admin.execute("SET session_replication_role = replica")
        for statement in SEED.split(";\n"):
            admin.execute(cast(Any, statement.replace("%", "%%").replace("%%(", "%(")), {"now": now, "raw": raw})
        admin.execute(cast(Any, SAMPLES), {"since": raw, "until": now})
        admin.execute("GRANT SELECT ON public.entity TO PUBLIC")
    quiet(migrated_db, *READ, *WRITTEN)
    return now


def _pass(
    watch: Watch,
    server: ServerWatch,
    now: datetime,
    name: str,
    took: dict[str, dict[str, list[tuple[float, float]]]],
) -> rollup.RollupPass:
    """One pass at `now`, its statements into `took[name]`. The cursor then stands at `now`, the scene's clock, and not
    at the database's, so the next pass finds the samples received after `now`. A pass with a recorded statement also
    gets the server's counters over the whole pass."""
    with watch.hub.pool.connection() as connection:
        timed = Timed(connection, server, name)
        before = server.totals()
        done = rollup.roll_up(cast(Any, timed), now)
        connection.execute(FLUSH)
        connection.commit()  # the server adds the pass's counters when the transaction of `FLUSH` ends
        if timed.recorded:
            server.lines.append(f"{name}: the server in that whole pass: {difference(before, server.totals())}")
        connection.execute("UPDATE hub.metric_rollup_cursor SET received_through = %s WHERE id = 1", (now,))
    for statement, runs in timed.took.items():
        took[name].setdefault(statement, []).extend(runs)
    return done


def _assert_sums(database: HubDatabase, now: datetime) -> None:
    """The derived tables against the 5-minute rollups they come from, over the whole history."""
    folded = rollup.bucket_start(now - rollup.RAW_RETENTION)
    ours = "r.entity_kind IN ('session', 'workvm')"
    deltas = rollup.egress_deltas(f"{ours} AND r.ts < %(folded)s").replace(EARLIER, "")
    core = "round(sum((r.cpu_ratio_avg::float8 * least(r.samples * 15, 300))::numeric), 3)"
    checks = {
        "two-hour rollups": (
            "SELECT sum(samples), round(sum(cpu_core_seconds), 3) FROM hub.metric_rollup_2h",
            f"SELECT sum(r.samples), {core} FROM hub.metric_rollup r",
        ),
        "device steps": (
            "SELECT count(*) FROM hub.device_capacity_step WHERE step = 300",
            "SELECT count(*) FROM hub.metric_rollup WHERE entity_kind = 'device'",
        ),
        "entities": (
            "SELECT count(*), min(first_at), max(last_at) FROM hub.runner_usage_entity",
            "SELECT count(DISTINCT r.entity_id), min(r.ts), max(r.ts) FROM hub.metric_rollup r"
            f" WHERE {ours} AND r.cpu_ratio_avg IS NOT NULL",
        ),
        "entities per last day": (
            "SELECT sum(entities) FROM hub.runner_usage_last",
            "SELECT count(*) FROM hub.runner_usage_entity",
        ),
        **{
            table: (
                f"SELECT round(sum(core_seconds), 3) FROM hub.{table}",
                f"SELECT {core} FROM hub.metric_rollup r WHERE {ours}",
            )
            for table in (
                "runner_usage_2h",
                "runner_usage_day",
                "runner_usage_hour",
                "runner_usage_hour_kind",
                "runner_usage_person_hour",
                "runner_usage_person_day",
            )
        },
        "totals": (
            "SELECT count(*), sum(measured_seconds), sum(net_tx_last) FROM hub.metric_total",
            "SELECT count(*), sum(seconds), sum(last) FROM (SELECT sum(least(r.samples * 15, 300)) AS seconds,"
            " (array_agg(r.net_tx_bytes ORDER BY r.ts DESC))[1] AS last FROM hub.metric_rollup r"
            f" WHERE {ours} AND r.ts < %(folded)s GROUP BY r.entity_id) t",
        ),
        "egress of the counter and of the hours": (
            "SELECT sum(quantity), sum(quantity) FROM hub.reservation_counter WHERE resource = 'egress'",
            "SELECT (SELECT sum(quantity) FROM hub.cost_hour WHERE source = 'egress'),"
            f" (SELECT sum(bytes) FROM ({deltas}) d)",
        ),
        "late CI VMs": (
            "SELECT count(*) FROM hub.ci_vm c JOIN public.entity e ON e.id = c.vm_id",
            f"SELECT {LATE}",
        ),
    }
    with database.admin() as admin:
        admin.execute("SET TIME ZONE 'UTC'")
        for name, (kept, expected) in checks.items():
            found = admin.execute(cast(Any, kept)).fetchone()
            assert found == admin.execute(cast(Any, expected), {"folded": folded}).fetchone(), name


EARLIER = ", k.net_tx_last"
"""`egress_deltas` continues from the counter of the fold before; over the whole history there is none."""


def _report(took: dict[str, dict[str, list[tuple[float, float]]]], disk: Disk) -> list[str]:
    """Prints each scene with its slowest statements, its slowest `COMMIT` and the slowest disk probe; every single run
    over the bound with the slowest probe during it, printed as well and returned for the failure's message."""
    lines: list[str] = []
    over: list[str] = []
    for scene, statements in took.items():
        slowest = sorted(
            ((max(ended - begun for begun, ended in runs), name, len(runs)) for name, runs in statements.items()),
            reverse=True,
        )
        shown = ", ".join(f"{name} {top * 1000:.1f} ms of {count}" for top, name, count in slowest[:6])
        spans = [run for runs in statements.values() for run in runs]
        seconds = sum(ended - begun for begun, ended in spans)
        probe = max(disk.slowest_ms(begun, ended) for begun, ended in spans)
        commits = [f"; slowest COMMIT {top * 1000:.1f} ms" for top, name, _ in slowest if name == "COMMIT"]
        lines.append(
            f"{scene}: {len(spans)} statements in {seconds:.2f} s; slowest disk probe meanwhile {probe:.1f} ms;"
            f" slowest {shown}{''.join(commits)}"
        )
        over += [
            f"{scene}: {name} {(ended - begun) * 1000:.1f} ms is over the bound; slowest disk probe meanwhile"
            f" {disk.slowest_ms(begun, ended):.1f} ms"
            for name, runs in statements.items()
            for begun, ended in runs
            if ended - begun >= BOUND_SECONDS
        ]
    lines += over
    print("\nmonitoring.rollup:\n" + "\n".join(lines))
    job_summary("`monitoring/test_rollup_pass_timing.py`: " + "; ".join(lines))
    return over


def test_every_statement_of_a_pass_stays_within_the_bound_at_production_volume(
    watch: Watch, migrated_db: HubDatabase, seeded: datetime, disk: Disk, server: ServerWatch
) -> None:
    now = seeded
    took: dict[str, dict[str, list[tuple[float, float]]]] = defaultdict(dict)
    passes = 0
    while True:
        done = _pass(watch, server, now, "history", took)
        passes += 1
        left = done.backfilled, done.steps_backfilled, done.usage_backfilled, done.hours_backfilled, done.folded
        if not any(left):
            break
        assert passes < 120, "the back-fills and the fold must end"  # only against an endless loop: 77 by hand
        with migrated_db.admin() as admin:  # stands in for the 5 minutes to the next pass (module docstring)
            admin.execute("CHECKPOINT")
    assert passes > DAYS // 2  # two days of the history each
    with migrated_db.admin() as admin:  # `recorded_at` is the database's clock, ahead of the scene's: long ago instead
        admin.execute("UPDATE hub.ci_vm SET recorded_at = '1970-01-01T00:00:00Z'")
    quiet(migrated_db, *READ, *WRITTEN)
    with migrated_db.admin() as admin:
        admin.execute(COUNTED_ON)

    def step(name: str, gap: timedelta) -> rollup.RollupPass:
        """The samples of the next `gap`, then a pass."""
        nonlocal now
        with migrated_db.admin() as admin:
            admin.execute(cast(Any, SAMPLES), {"since": now, "until": now + gap})
        now += gap
        return _pass(watch, server, now, name, took)

    for _ in range(3):
        steady = step("steady", FIVE_MINUTES)
        assert steady.rolled_up > 400
        assert steady.folded > 200
        assert steady.samples_pruned > 4_000
    with migrated_db.admin() as admin:
        admin.execute(cast(Any, NAMED_LATE), {"now": now})
    late = step("named late", FIVE_MINUTES)
    assert late.hours > 10 * steady.hours  # the hours of the late CI VMs beside the pass's own
    standstill = step("standstill", STANDSTILL)
    assert standstill.rolled_up > 15_000
    assert standstill.samples_pruned == rollup.PRUNE_BATCH
    _assert_sums(migrated_db, now)
    with watch.hub.pool.connection() as connection, connection.transaction(force_rollback=True):
        timed = Timed(connection, server, "expired")
        assert rollup.prune_rollups(cast(Any, timed), seeded - timedelta(days=DAYS, hours=-6)) > 10_000
        took["expired"] = timed.took

    disk.close()
    over = _report(took, disk)
    assert over == [], "\n".join(over)
