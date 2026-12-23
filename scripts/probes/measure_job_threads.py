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
SLOW_RE = re.compile(r"diag\.slow at=([0-9.]+) jobs=(\d+) hub\.slow method=GET route=(\S+) kind=\S+ status=(\d+) (.*)")
PASS_RE = re.compile(r"diag\.pass name=(\S+) start=([0-9.]+) ms=([0-9.]+)")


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
    "_jobs = [0]\n"
    "_count = threading.Lock()\n"
    "_factory = logging.getLogRecordFactory()\n"
    "def _record(*args, **kwargs):\n"
    "    record = _factory(*args, **kwargs)\n"
    "    try:\n"
    "        text = str(record.msg)\n"
    "        if text.startswith('hub.slow'):\n"
    "            print(f'diag.slow at={record.created:.3f} jobs={_jobs[0]} ' + (text % record.args), file=sys.stderr,"
    " flush=True)\n"
    "    except Exception:\n"
    "        pass\n"
    "    return record\n"
    "logging.setLogRecordFactory(_record)\n"
    f"_HOLD = {str(HOLD_FLAG)!r}\n"
    f"_HOLD_SECONDS = {HOLD_MS / 1000!r}\n"
    "def _held(run):\n"
    "    def held(context):\n"
    "        if os.path.exists(_HOLD):\n"
    "            with context.pool.connection():\n"
    "                time.sleep(_HOLD_SECONDS)\n"
    "        return run(context)\n"
    "    return held\n"
    "import agent_hub.jobs.runner as _runner\n"
    "_run_once = _runner.JobRunner.run_once\n"
    "async def _timed_run_once(self, job):\n"
    "    started, clock = time.time(), time.perf_counter()\n"
    "    with _count:\n"
    "        _jobs[0] += 1\n"
    "    try:\n"
    "        return await _run_once(self, dataclasses.replace(job, run=_held(job.run)))\n"
    "    finally:\n"
    "        with _count:\n"
    "            _jobs[0] -= 1\n"
    "        ms = (time.perf_counter() - clock) * 1000\n"
    "        print(f'diag.pass name={job.name} start={started:.3f} ms={ms:.1f}', file=sys.stderr, flush=True)\n"
    "_runner.JobRunner.run_once = _timed_run_once\n"
)
"""Probes of the measuring process only: every request's `hub.slow` line with the passes of jobs running then, every
pass of a job with its start and duration, and the hold of a connection by every pass while `HOLD_FLAG` exists."""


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


def _cell(served: Served, client: httpx.Client, path: str, count: int, seconds: float = 3600.0) -> dict[str, Any]:
    """`count` sequential requests, or as many as `seconds` allow; a request without an answer within the client's
    timeout is counted (`unanswered`), not retried."""
    start = len(served.lines)
    began = time.perf_counter()
    unanswered: list[float] = []
    for _ in range(count):
        sent = time.perf_counter()
        try:
            response = client.get(path)
            assert response.status_code == 200, (path, response.status_code, response.text[:300])
        except httpx.TimeoutException:
            unanswered.append(round(time.perf_counter() - sent, 1))
        if time.perf_counter() - began > seconds:
            break
        time.sleep(PACE_SECONDS)
    time.sleep(0.5)
    rows = []
    for line in served.lines[start:]:
        if (match := SLOW_RE.search(line)) and match.group(3) == path_template(path):
            fields = dict(part.split("=", 1) for part in match.group(5).split(" "))
            rows.append((int(match.group(2)), fields))
    rows = rows[:count]
    busy = [fields for jobs, fields in rows if jobs >= JOB_THREADS]
    return {
        "unanswered_after_s": unanswered,
        "requests": len(rows),
        "ms": _figures([float(fields["ms"]) for _, fields in rows]),
        "thread_wait_ms": _figures([float(fields["thread_wait_ms"]) for _, fields in rows]),
        "pool_wait_ms": _figures([float(fields["pool_wait_ms"]) for _, fields in rows]),
        "db_ms": _figures([float(fields["db_ms"]) for _, fields in rows]),
        "passes_running": _figures([float(jobs) for jobs, _ in rows]),
        "while_every_job_thread_busy": {
            "requests": len(busy),
            "pool_wait_ms": _figures([float(fields["pool_wait_ms"]) for fields in busy]),
            "thread_wait_ms": _figures([float(fields["thread_wait_ms"]) for fields in busy]),
            "ms": _figures([float(fields["ms"]) for fields in busy]),
        },
    }


CPUS = int(os.environ.get("MEASURE_CPUS") or os.cpu_count() or 1)
"""The cores the served hub sees: MEASURE_CPUS patches `os.cpu_count` in its process (a simulated host)."""
JOB_THREADS = int(os.environ.get("MEASURE_JOB_THREADS") or min(32, CPUS + 4))
"""The threads the passes run on: the general threads of the code before #2267 (`timing.default_workers`), the job
runner's (`job_workers`) after it; MEASURE_JOB_THREADS names them."""


def path_template(path: str) -> str:
    return "/v1/me" if path == "/v1/me" else path


def _bursts(served: Served, since: float, until: float) -> dict[str, Any]:
    """The passes of jobs that began between `since` and `until`: the most that began within 150 ms of each other."""
    starts = sorted(
        float(match.group(2))
        for line in served.lines
        if (match := PASS_RE.search(line)) and since <= float(match.group(2)) <= until
    )
    most, left = 0, 0
    for right, value in enumerate(starts):
        while value - starts[left] > 0.150:
            left += 1
        most = max(most, right - left + 1)
    durations = [
        float(match.group(3))
        for line in served.lines
        if (match := PASS_RE.search(line)) and since <= float(match.group(2)) <= until
    ]
    return {"passes": len(starts), "most_within_150_ms": most, "pass_ms": _figures(durations)}


def test_measure(desk: Desk, migrated_db: HubDatabase) -> None:
    response = desk.create(desk.scene.writer)
    assert response.status_code == 200, response.text
    source = response.json()["task"]["task_id"]
    seeded = time.perf_counter()
    large.seed(desk, source, N)
    scene: dict[str, Any] = dict(_side_tables(migrated_db, source))
    scene["seed_s"] = round(time.perf_counter() - seeded, 1)
    result: dict[str, Any] = {"tasks": N, "scene": scene, "cpus": CPUS, "job_threads": JOB_THREADS}
    HOLD_FLAG.unlink(missing_ok=True)
    served = Served(migrated_db)
    try:
        deadline = time.perf_counter() + 120
        with httpx.Client(base_url=f"http://localhost:{PORT}", timeout=10) as plain:
            while True:
                try:
                    if plain.get("/v1/health").status_code < 500:
                        break
                except httpx.HTTPError:
                    pass
                assert time.perf_counter() < deadline, "".join(served.lines[-40:])
                time.sleep(0.5)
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
            and float(dict(part.split("=", 1) for part in match.group(5).split(" "))["ms"]) > 50
        ][:20]
    finally:
        HOLD_FLAG.unlink(missing_ok=True)
        served.stop()
    OUT.write_text(json.dumps(result, indent=2))
    print(json.dumps(result, indent=2))
