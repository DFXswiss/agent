"""Probe: the requests' wait for a worker thread beside the hub's jobs (ADR-1191, #2267) - by hand, not part of any
suite.

Copy it into `tests/platform/hub/tasks/measure_jobs_local.py` of a clone (it needs the fixtures there) and run it with
`python -m pytest --import-mode=importlib -n 0 -p no:cacheprovider --timeout 0 -s` and `AGENT_HUB_TEST_POSTGRES`, once
on the code before a change and once after it; it writes its figures as JSON to MEASURE_OUT.

Scene: one workgroup of MEASURE_TASKS tasks (query_cost_scene.seed: every state, status, urgency, situation, topics and
people), one main session per task, a pull request link for every third task and a key for every task with a topic;
the whole database vacuumed and analyzed. The served hub (`python -m agent_hub serve`, as
scripts/hub_test_server.py launches it) runs every registered job. Every request writes its `hub.slow` line (the bound
patched to 1 microsecond in the process only), with the passes of jobs that ran at that moment.

Cells: `plain`, MEASURE_REQUESTS sequential `GET /v1/me` beside the jobs as they are; `held`, MEASURE_HELD more while
every pass of every job first holds a connection of the pool for HOLD_MS (so every job thread is busy and holds a
connection, the worst the jobs can do to the pool).
"""

from __future__ import annotations

import bisect
import importlib.util
import json
import os
import re
import statistics
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import psycopg

from tests.platform.hub.conftest import HubDatabase, RequestSigner, hub_environ
from tests.platform.hub.tasks import query_cost_scene as large
from tests.platform.hub.tasks.support import Desk

N = int(os.environ.get("MEASURE_TASKS", "100000"))
REQUESTS = int(os.environ.get("MEASURE_REQUESTS", "3000"))
HELD = int(os.environ.get("MEASURE_HELD", "1000"))
HOLD_MS = int(os.environ.get("MEASURE_HOLD_MS", "1500"))
PACE_SECONDS = int(os.environ.get("MEASURE_PACE_MS", "100")) / 1000
"""The pause after each request, so the sequential requests span several minutes of the jobs' cadence."""
OUT = Path(os.environ.get("MEASURE_OUT", "/root/measure_jobs.json"))
HOLD_FLAG = Path("/tmp/measure_jobs_hold")
PORT = 8788
SLOW_RE = re.compile(
    r"diag\.slow at=([0-9.]+) jobs=(\d+) queued=(-?\d+) holding=(\d+) unavailable=(-?\d+)"
    r" hub\.slow method=GET route=(\S+) kind=\S+ status=(\d+) (.*)"
)
PASS_RE = re.compile(
    r"diag\.pass name=(\S+) submitted=([0-9.]+) entered=([0-9.]+) queue_ms=([0-9.]+) hold_ms=([0-9.]+)"
    r" work_ms=([0-9.]+) active=(\d+)"
)
THREADS_RE = re.compile(r"diag\.threads n=(\d+)")
MOMENT = ("jobs", "queued", "holding", "unavailable")
"""The figures of the moment in a `diag.slow` line, groups 2 to 5 of `SLOW_RE`."""


def _launch() -> str:
    spec = importlib.util.spec_from_file_location("hub_test_server", Path("scripts/hub_test_server.py"))
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return str(module.LAUNCH)


def _columns(admin: psycopg.Connection[Any], table: str) -> list[str]:
    rows = admin.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = 'hub' AND table_name = %s"
        " AND is_generated = 'NEVER' ORDER BY ordinal_position",
        (table,),
    ).fetchall()
    return [row[0] for row in rows]


def _side_tables(database: HubDatabase, source_task: str) -> dict[str, int]:
    with database.admin() as admin:
        (source_session,) = admin.execute(
            "SELECT id FROM hub.session WHERE task_id = %s ORDER BY created_at LIMIT 1", (source_task,)
        ).fetchone() or (None,)
        assert source_session is not None
        values = []
        for column in (columns := _columns(admin, "session")):
            if column == "id":
                values.append("('0193b004-0000-7000-8000-' || lpad(to_hex(t.number), 12, '0'))::uuid")
            elif column == "task_id":
                values.append("t.id")
            elif column in ("created_at", "active_at"):
                values.append("t.created_at")
            elif column == "ended_at":
                values.append("CASE WHEN t.state = 'closed' THEN t.closed_at END")
            elif column == "state":
                values.append("CASE WHEN t.state = 'closed' THEN 'stopped' ELSE s.state END")
            else:
                values.append(f"s.{column}")
        admin.execute(
            f"INSERT INTO hub.session ({', '.join(columns)}) SELECT {', '.join(values)} FROM hub.session s, hub.task t"
            " WHERE s.id = %s AND t.number > %s",
            (source_session, large.FIRST_NUMBER),
        )
        admin.execute(
            "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at, sealed, linked_by, outcome,"
            " outcome_at, outcome_seen_at) SELECT t.wg_id, 1, md5(t.id::text), t.id, NULL, t.created_at,"
            " rpad(md5(t.id::text), 378, 'x') || 'A', t.owner_id, CASE WHEN t.state = 'closed' THEN 'merged' END,"
            " CASE WHEN t.state = 'closed' THEN t.closed_at END, CASE WHEN t.state = 'closed' THEN t.closed_at END"
            " FROM hub.task t WHERE t.number > %s AND t.number %% 3 = 0",
            (large.FIRST_NUMBER,),
        )
        admin.execute(
            "INSERT INTO hub.task_key (topic_id, number, task_id, org_id, assigned_at, ended_at)"
            " SELECT t.topic_id, row_number() OVER (PARTITION BY t.topic_id ORDER BY t.number), t.id, t.org_id,"
            " t.created_at, NULL FROM hub.task t WHERE t.number > %s AND t.topic_id IS NOT NULL",
            (large.FIRST_NUMBER,),
        )
        counts = {
            table: int(admin.execute(f"SELECT count(*) FROM hub.{table}").fetchone()[0])  # type: ignore[index]
            for table in ("task", "task_attention", "session", "pr_link", "task_key")
        }
        admin.execute("VACUUM (ANALYZE, PARALLEL 0)")
        admin.execute("CHECKPOINT")
        analyzed = admin.execute(
            "SELECT count(*) FILTER (WHERE last_analyze IS NOT NULL), count(*) FROM pg_stat_user_tables"
            " WHERE schemaname = 'hub' AND n_live_tup > 0"
        ).fetchone()
        counts["analyzed_tables_with_rows"] = int(analyzed[0])  # type: ignore[index]
        counts["tables_with_rows"] = int(analyzed[1])  # type: ignore[index]
    return counts


DIAG = (
    "import dataclasses, logging, os, sys, threading, time\n"
    "if os.environ.get('MEASURE_CPUS'):\n"
    "    _cpus = int(os.environ['MEASURE_CPUS'])\n"
    "    os.cpu_count = lambda: _cpus\n"
    "import agent_hub.http.timing as _timing\n"
    "_configure = _timing.configure\n"
    "_timing.configure = lambda *, slow_seconds: _configure(slow_seconds=1e-6)\n"
    "_active = [0]\n"
    "_waiting = [0]\n"
    "_holding = [0]\n"
    "_pool = [None]\n"
    "_count = threading.Lock()\n"
    "def _unavailable():\n"
    "    pool = _pool[0]\n"
    "    if pool is None:\n"
    "        return -1\n"
    "    stats = (getattr(pool, 'general', None) or pool).get_stats()\n"
    "    return stats.get('pool_size', 0) - stats.get('pool_available', 0)\n"
    "_factory = logging.getLogRecordFactory()\n"
    "def _record(*args, **kwargs):\n"
    "    record = _factory(*args, **kwargs)\n"
    "    try:\n"
    "        text = str(record.msg)\n"
    "        if text.startswith('hub.slow'):\n"
    "            with _count:\n"
    "                active, queued, holding = _active[0], _waiting[0], _holding[0]\n"
    "            print(f'diag.slow at={record.created:.3f} jobs={active} queued={queued} holding={holding}'\n"
    "                  f' unavailable={_unavailable()} ' + (text % record.args), file=sys.stderr, flush=True)\n"
    "    except Exception:\n"
    "        pass\n"
    "    return record\n"
    "logging.setLogRecordFactory(_record)\n"
    f"_HOLD = {str(HOLD_FLAG)!r}\n"
    f"_HOLD_SECONDS = {HOLD_MS / 1000!r}\n"
    "def _held(run, name, submitted, state):\n"
    "    def held(context):\n"
    "        entered, clock = time.time(), time.perf_counter()\n"
    "        _pool[0] = context.pool\n"
    "        with _count:\n"
    "            if state[0] == 'waiting':\n"
    "                _waiting[0] -= 1\n"
    "            state[0] = 'active'\n"
    "            _active[0] += 1\n"
    "            active = _active[0]\n"
    "        hold_ms = 0.0\n"
    "        try:\n"
    "            if os.path.exists(_HOLD):\n"
    "                with context.pool.connection():\n"
    "                    with _count:\n"
    "                        _holding[0] += 1\n"
    "                    try:\n"
    "                        time.sleep(_HOLD_SECONDS)\n"
    "                    finally:\n"
    "                        with _count:\n"
    "                            _holding[0] -= 1\n"
    "                hold_ms = (time.perf_counter() - clock) * 1000\n"
    "            return run(context)\n"
    "        finally:\n"
    "            with _count:\n"
    "                _active[0] -= 1\n"
    "            work_ms = (time.perf_counter() - clock) * 1000 - hold_ms\n"
    "            print(f'diag.pass name={name} submitted={submitted:.3f} entered={entered:.3f}'\n"
    "                  f' queue_ms={(entered - submitted) * 1000:.1f} hold_ms={hold_ms:.1f} work_ms={work_ms:.1f}'\n"
    "                  f' active={active}', file=sys.stderr, flush=True)\n"
    "    return held\n"
    "import agent_hub.jobs.runner as _runner\n"
    "_threads = getattr(_runner, 'job_workers', _timing.default_workers)()\n"
    "print(f'diag.threads n={_threads}', file=sys.stderr, flush=True)\n"
    "_entry = '_pass' if hasattr(_runner.JobRunner, '_pass') else 'run_once'\n"
    "_run_once = getattr(_runner.JobRunner, _entry)\n"
    "async def _timed_run_once(self, job, **options):\n"
    "    submitted, state = time.time(), ['waiting']\n"
    "    with _count:\n"
    "        _waiting[0] += 1\n"
    "    try:\n"
    "        run = _held(job.run, job.name, submitted, state)\n"
    "        return await _run_once(self, dataclasses.replace(job, run=run), **options)\n"
    "    finally:\n"
    "        with _count:\n"
    "            if state[0] == 'waiting':\n"
    "                _waiting[0] -= 1\n"
    "            state[0] = 'gone'\n"
    "setattr(_runner.JobRunner, _entry, _timed_run_once)\n"
)
"""Probes of the measuring process only. Every request's `hub.slow` line with, at that moment, the passes on a thread
(`jobs`, counted on the worker thread when the pass enters it), the passes handed over and still waiting for a thread
(`queued`: a count of its own, moved to `jobs` in one step under the lock when the pass enters its thread, and dropped
for a pass cancelled before it entered; with the runner's admission (`JobRunner._pass`) also a pass not yet admitted),
the connections the passes hold for the hold (`holding`) and the connections of the general pool that are not
available for lending (`unavailable`: `pool_size - pool_available` of its statistics, the connections lent to a
borrower and those returned and still being reset by the pool's maintenance threads, `agent_hub.db.pool`; not the
connections borrowers hold at once). Every pass with the time it was handed over (`submitted`) and entered its
thread (`entered`), its wait for a thread (`queue_ms`), its hold (`hold_ms`) and its own work (`work_ms`) apart, and the
passes on a thread when it entered (`active`). The hold of a connection by every pass while `HOLD_FLAG` exists. The
threads the passes run on (`diag.threads`): `job_workers()` of the runner where it exists, else the general threads
(`default_workers()`)."""


class Served:
    """The served hub and its log."""

    def __init__(self, database: HubDatabase) -> None:
        environ = {key: value for key, value in os.environ.items() if not key.startswith("AGENT_HUB_")}
        environ.update(hub_environ(database, AGENT_HUB_PORT=str(PORT)))
        environ["PYTHONPATH"] = "src"
        self.lines: list[str] = []
        self.process = subprocess.Popen(
            [sys.executable, "-c", DIAG + _launch(), "100000", "1000", "10000000"],
            env=environ,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self.lines.append(line)

    def threads(self) -> int:
        """The threads the passes run on, as the served process names them (`diag.threads`)."""
        for line in self.lines:
            if match := THREADS_RE.search(line):
                return int(match.group(1))
        raise AssertionError("the served hub named no threads of its passes")

    def stop(self) -> None:
        self.process.terminate()
        self.process.wait(timeout=30)


def _client(desk: Desk, database: HubDatabase) -> httpx.Client:
    auth = desk.scene.reader.browser.auth
    assert auth is not None
    now = datetime.now(UTC)
    with database.admin() as admin:
        admin.execute(
            "UPDATE hub.browser_session SET created_at = %s, expires_at = %s WHERE key_id = %s",
            (now - timedelta(seconds=5), now + timedelta(hours=12), auth.key.key_id),
        )
    signer = RequestSigner(auth.key, lambda: datetime.now(UTC), auth.hub_key, auth.hub_key_id)  # type: ignore[arg-type]
    return httpx.Client(base_url=f"http://localhost:{PORT}", auth=signer, timeout=20)


def _quantile(ordered: list[float], q: float) -> float:
    return ordered[min(len(ordered) - 1, max(0, int(len(ordered) * q + 0.5) - 1))]


def _figures(values: list[float]) -> dict[str, Any]:
    ordered = sorted(values)
    if not ordered:
        return {"n": 0}
    return {
        "n": len(ordered),
        "median": round(statistics.median(ordered), 2),
        "p90": round(_quantile(ordered, 0.90), 2),
        "p99": round(_quantile(ordered, 0.99), 2),
        "p999": round(_quantile(ordered, 0.999), 2),
        "max": round(ordered[-1], 2),
        "over_1": sum(1 for value in ordered if value > 1),
        "over_10": sum(1 for value in ordered if value > 10),
        "over_50": sum(1 for value in ordered if value > 50),
        "over_100": sum(1 for value in ordered if value > 100),
    }


LATE_WAIT_SECONDS = 150.0
"""How long `_cell` waits after its last request for the server-side records of requests the client gave up on."""
MATCH_SLACK_SECONDS = 0.01
"""The rounding of a record's time (1 ms) and its `ms` that `_owner` allows around a request's window at the client."""


def _owner(attempts: list[tuple[float, float, bool]], begun: float) -> tuple[float, float, bool] | None:
    """The request a server-side record belongs to: the last one the client sent before the record began on the server
    (the requests are sequential, so their windows never overlap), when the record began before that request ended at
    the client; else None."""
    index = bisect.bisect_right([sent for sent, _, _ in attempts], begun + MATCH_SLACK_SECONDS) - 1
    if index < 0 or begun > attempts[index][1] + MATCH_SLACK_SECONDS:
        return None
    return attempts[index]


def _cell(served: Served, client: httpx.Client, path: str, count: int, seconds: float = 3600.0) -> dict[str, Any]:
    """`count` sequential requests, or as many as `seconds` allow. The client side is counted in the request loop:
    every attempted request, every answer (`answered`, with its time at the client) and every request without an
    answer within the client's timeout (`unanswered_after_s`, not retried). The server-side `hub.slow` records are
    matched to the client's requests by the time the request began on the server (its record's time minus its `ms`;
    `_owner`, the last request sent before it):
    the figures of the server side are those of the answered requests; the record of a request the client gave up on
    is reported apart (`late_server_completions`), and a record within no request's window (`unmatched`)."""
    start = len(served.lines)
    began = time.perf_counter()
    attempts: list[tuple[float, float, bool]] = []  # (sent, ended) wall-clock seconds and whether it was answered
    client_ms: list[float] = []
    unanswered: list[float] = []
    for _ in range(count):
        sent, clock = time.time(), time.perf_counter()
        try:
            response = client.get(path)
            assert response.status_code == 200, (path, response.status_code, response.text[:300])
            client_ms.append((time.perf_counter() - clock) * 1000)
            attempts.append((sent, time.time(), True))
        except httpx.TimeoutException:
            unanswered.append(round(time.perf_counter() - clock, 1))
            attempts.append((sent, time.time(), False))
        if time.perf_counter() - began > seconds:
            break
        time.sleep(PACE_SECONDS)
    deadline = time.perf_counter() + (LATE_WAIT_SECONDS if unanswered else 0.5)
    while time.perf_counter() < deadline:
        records = sum(1 for line in served.lines[start:] if SLOW_RE.search(line))
        if records >= len(attempts):
            break
        time.sleep(0.5)
    time.sleep(0.5)
    rows = []
    late: list[float] = []
    unmatched = 0
    for line in served.lines[start:]:
        if (match := SLOW_RE.search(line)) and match.group(6) == path_template(path):
            fields = dict(part.split("=", 1) for part in match.group(8).split(" "))
            moment = {name: int(match.group(index)) for index, name in enumerate(MOMENT, start=2)}
            begun = float(match.group(1)) - float(fields["ms"]) / 1000
            owner = _owner(attempts, begun)
            if owner is None:
                unmatched += 1
            elif owner[2]:
                rows.append((moment, fields))
            else:
                late.append(round(float(fields["ms"]) / 1000, 1))
    threads = served.threads()
    busy = [fields for moment, fields in rows if moment["jobs"] >= threads]
    return {
        "attempted": len(attempts),
        "answered": len(client_ms),
        "client_ms": _figures(client_ms),
        "unanswered_after_s": unanswered,
        "late_server_completions": {"n": len(late), "answered_on_the_server_after_s": late},
        "unmatched_server_records": unmatched,
        "requests": len(rows),
        "ms": _figures([float(fields["ms"]) for _, fields in rows]),
        "thread_wait_ms": _figures([float(fields["thread_wait_ms"]) for _, fields in rows]),
        "pool_wait_ms": _figures([float(fields["pool_wait_ms"]) for _, fields in rows]),
        "db_ms": _figures([float(fields["db_ms"]) for _, fields in rows]),
        "passes_on_a_thread": _figures([float(moment["jobs"]) for moment, _ in rows]),
        "passes_waiting_for_a_thread": _figures([float(moment["queued"]) for moment, _ in rows]),
        "connections_held_by_the_hold": _figures([float(moment["holding"]) for moment, _ in rows]),
        "general_connections_unavailable": _figures([float(moment["unavailable"]) for moment, _ in rows]),
        "while_every_job_thread_busy": {
            "requests": len(busy),
            "pool_wait_ms": _figures([float(fields["pool_wait_ms"]) for fields in busy]),
            "thread_wait_ms": _figures([float(fields["thread_wait_ms"]) for fields in busy]),
            "ms": _figures([float(fields["ms"]) for fields in busy]),
        },
    }


CPUS = int(os.environ.get("MEASURE_CPUS") or os.cpu_count() or 1)
"""The cores the served hub sees: MEASURE_CPUS patches `os.cpu_count` in its process (a simulated host)."""


def path_template(path: str) -> str:
    return "/v1/me" if path == "/v1/me" else path


def _most_within(times: list[float], seconds: float) -> int:
    ordered, most, left = sorted(times), 0, 0
    for right, value in enumerate(ordered):
        while value - ordered[left] > seconds:
            left += 1
        most = max(most, right - left + 1)
    return most


def _bursts(served: Served, since: float, until: float) -> dict[str, Any]:
    """The passes of jobs that entered a thread between `since` and `until`: the most handed over and the most that
    entered a thread within 150 ms of each other, the most on a thread at once, and per pass its wait for a thread, its
    hold and its own work apart."""
    passes = [
        match for line in served.lines if (match := PASS_RE.search(line)) and since <= float(match.group(3)) <= until
    ]
    return {
        "passes": len(passes),
        "most_handed_over_within_150_ms": _most_within([float(match.group(2)) for match in passes], 0.150),
        "most_entered_within_150_ms": _most_within([float(match.group(3)) for match in passes], 0.150),
        "most_on_a_thread_at_once": max((int(match.group(7)) for match in passes), default=0),
        "queue_ms": _figures([float(match.group(4)) for match in passes]),
        "hold_ms": _figures([float(match.group(5)) for match in passes]),
        "work_ms": _figures([float(match.group(6)) for match in passes]),
    }


def _wait_healthy(served: Served) -> None:
    """Wait until the served hub answers its health check, for 120 s at the most."""
    deadline = time.perf_counter() + 120
    with httpx.Client(base_url=f"http://localhost:{PORT}", timeout=10) as plain:
        while True:
            try:
                if plain.get("/v1/health").status_code < 500:
                    return
            except httpx.HTTPError:
                pass
            assert time.perf_counter() < deadline, "".join(served.lines[-40:])
            time.sleep(0.5)


def test_measure(desk: Desk, migrated_db: HubDatabase) -> None:
    response = desk.create(desk.scene.writer)
    assert response.status_code == 200, response.text
    source = response.json()["task"]["task_id"]
    seeded = time.perf_counter()
    large.seed(desk, source, N)
    scene: dict[str, Any] = dict(_side_tables(migrated_db, source))
    scene["seed_s"] = round(time.perf_counter() - seeded, 1)
    result: dict[str, Any] = {"tasks": N, "scene": scene, "cpus": CPUS}
    HOLD_FLAG.unlink(missing_ok=True)
    served = Served(migrated_db)
    try:
        _wait_healthy(served)
        result["job_threads"] = served.threads()
        client = _client(desk, migrated_db)
        probe = client.get("/v1/me")
        assert probe.status_code == 200, (probe.status_code, probe.text[:500])
        time.sleep(float(os.environ.get("MEASURE_SETTLE_S", "70")))  # every job has begun its loop
        began = time.time()
        result["plain"] = _cell(served, client, "/v1/me", REQUESTS)
        result["plain"]["jobs"] = _bursts(served, began, time.time())
        result["plain"]["seconds"] = round(time.time() - began, 1)
        OUT.write_text(json.dumps(result, indent=2))
        HOLD_FLAG.touch()
        time.sleep(2)
        began = time.time()
        result["held"] = _cell(served, client, "/v1/me", HELD, seconds=180.0)
        result["held"]["jobs"] = _bursts(served, began, time.time())
        result["held"]["seconds"] = round(time.time() - began, 1)
        HOLD_FLAG.unlink(missing_ok=True)
        statements = [line.strip() for line in served.lines if "hub.statement " in line]
        owners: dict[str, int] = {}
        for line in statements:
            found = re.search(r'owner="([^"]*)"', line)
            owners[found.group(1) if found else "?"] = owners.get(found.group(1) if found else "?", 0) + 1
        result["statements_over_100_by_owner"] = owners
        result["request_statements_over_100"] = [line for line in statements if 'owner="job ' not in line][:20]
        result["slow_requests"] = [
            line.strip()
            for line in served.lines
            if (match := SLOW_RE.search(line))
            and float(dict(part.split("=", 1) for part in match.group(8).split(" "))["ms"]) > 50
        ][:20]
    finally:
        HOLD_FLAG.unlink(missing_ok=True)
        served.stop()
    OUT.write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))
