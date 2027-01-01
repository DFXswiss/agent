"""U-HUB-topic-moves-volume (ADR-1191, rule E-87; ADR-906 section 1; inventory V-PR2190-b, M-PR2190): a change of a
topic's workflow and an archive of a status answer within the maximum at every size of the topic, and so do the move's
read, its retry and every step of the job `workflows.moves`, with every statement behind them: the requests record the
move and move no task (`agent_hub.workflows.moves`).

**The scene.** Own workflows at the live bounds (30 statuses, 200 transitions); topic `A` with `TASKS` tasks of the
first workflow spread over 5 of its non-default statuses, topic `B` likewise for the archive. Every tenth task of a
topic (`SESSION_SHARE`) is a copy of one template task built through the hub (`scene.build_template`: one main session
of 3 turns with its prompts, events, transitions, watcher, combination and audit rows), copied with every row of it by
`scene.clone` (`scene` module docstring), which pads the audit to `AUDIT_ROWS` (production's 12 million unless the
environment names fewer), and joins its topic and status with every trigger of `hub.task` (its row history); the other
tasks are work items without a session, grown in SQL. So the tables the requests and the steps read beside the tasks
(`hub.session`, `hub.event`, `hub.task_combination`, the audit) hold rows of the topics' tasks, and the planner's
statistics count them: the whole database is vacuumed and analysed before the first cell (`quiet_whole`). Left empty as
in the template: `hub.pr_link`, `hub.task_mode` and `hub.task_key` (the topics have no key; each is probed per task by
its task index). The report prints the build's figures and the row counts (`moves-scene-json`).

**The served hub** follows `test_fields_subtasks_at_volume.py` (V39): per cell a hub served by uvicorn on a loopback
port, started as production starts it, its jobs not running; every request signed and sent over real HTTP, one at a
time, measured by the hub's own figures (`agent_hub.http.timing`); every request over `SLOW_SECONDS` prints its line
`hub.slow` with the phases of its time (statements, the wait for a connection and for a worker thread). A request, a
step or a statement over the maximum is reported at the end of the output and in `moves-report-json`, and fails nothing
(ADR-3753, `overrun.py`).

**The cells:**

- `change`: `PUT /v1/orgs/{org}/topics/{A}/workflow` to the next workflow each time, the mapping naming every live
  status of the old one; the job does not run in between, so every request finds the tasks of every earlier change
  still waiting (the worst case of the probes and of the move's list);
- `move`: `GET /v1/orgs/{org}/topics/{A}/workflow/move` while the move runs with every task still to move; `work`:
  `GET /v1/orgs/{org}/topics/{A}/work`;
- `steps-change`: every step of the job until the move of `A` is done, each step's time (the read of its pages before
  the locks, `moves.warm`, its transaction and the read of its frames after the commit), the time it held its topic's
  configuration rows and its tasks' rows (its transaction: `moves._hold_configuration` is its first statement, and the
  locks go with the commit) and its statements, the time the move took in all - the steps one after the other, and as
  the job in production takes it with its pause after each step and a pass of `moves.PASS_STEPS` steps per
  `moves.INTERVAL_SECONDS` (`finish`) -, and the blocks the steps read from outside the shared buffers per relation,
  what the client backends, the checkpointer and the background writer read and wrote, and the checkpoints meanwhile
  (`_io_delta`);
- `move-beside`: the read again after one more change, while the job runs beside it on a pool of its own without its
  pause;
- `archive`: `PUT /v1/orgs/{org}/workflows/{workflow}` archiving one held status of `B`'s workflow per request;
  `steps-archive`: every step until the move of `B` is done;
- `retry`: `POST …/workflow/move/retry` of a move that failed after 20 steps of one more change of `A` (written
  `failed` on the test's own connection before each request, its statuses and cursor as the steps left them);
- `move-member` and `work-member`: the two reads of a member who reads one of the organization's `WORKGROUPS`
  workgroups (the move is null for a member: only an admin of the organization reads it);
- `change-beside`: `BESIDE` changes of `A` while the job runs beside them without its pause: a change of `A` waits
  for a running step of `A`'s move, which holds `A`'s row of `hub.topic_workflow` and its workflow's row until its
  commit, and then answers `200` (the cell's spread is that wait included);
- `reconcile-round`: one whole round of the reconciliation (`moves.reconcile`) over every topic of the scene (`TOPICS`
  more topics with `TOPIC_TASKS` tasks each besides `A`, `B` and `C`): per pass its time, its statements and its
  longest statement, and the moves it recorded;
- `change-after-move`: changes of `A` after its move is done, with the dead index entries the move left (the probes
  of the live statuses of its old workflow, `moves.held_of`);
- every `steps-*` cell also gives, for each step, the time from its append to its commit (`append_to_commit`), split
  into the wait to acquire the global audit lock (`audit_wait`) and the time from its acquisition to the commit
  (`audit_held`), and after every `SINGLE_EVERY`-th step the same two figures for one audited write of one row in a
  transaction of its own (`single_audit_wait`, `single_audit_held`): what any audited request holds it for; the
  `config-beside-*` cells give the audit lock waits of their requests (`request_audit_wait`) and of the job's steps
  beside them (`job_audit_wait`);
- `audited-beside-checkpoint` and `steps-beside-checkpoint`: a plain audited request (a spare workflow stored again)
  and `CHECKPOINT_STEPS` steps while checkpoints run one after the other, each with pages to write (`_checkpoints`);
- `config-beside-topic` and `config-beside-workflow`: `BESIDE` configuration requests each of the same organization
  that concern no moving topic - another topic `C` given the other of two spare workflows, and a spare workflow
  stored again - while the job moves `A`'s tasks beside them without its pause: a step holds no lock of the
  organization and no row they take (ADR-1191 section 3); like every audited write they wait for the global audit lock
  while any other audited write, a step's included, holds it from its append to its commit;
- `small-beside`: a move of `SMALL` tasks of a second organization, recorded while every task of `A` waits for its
  move, and the job's passes with its pause until it is done: the passes and the seconds (the job is fair, `moves.run`).

Marked `volume`: it runs alone, by hand (`-m volume`, CONTRIBUTING "Heavy test suites"); `AGENT_HUB_MOVES_TASKS`,
`AGENT_HUB_MOVES_WARM`, `AGENT_HUB_MOVES_CHANGES`, `AGENT_HUB_MOVES_BESIDE` and `AGENT_HUB_MOVES_AUDIT` change the scene
for a shorter local run or a smaller disk, `AGENT_HUB_MOVES_TOPICS` the topics of the reconciliation's round,
`AGENT_HUB_MOVES_BATCH` the tasks of a step (`moves.BATCH` unless named), to compare two sizes of a step in the same
scene, and `AGENT_HUB_MOVES_APPEND` (`batch` or `single`) whether a step appends its audit rows in one statement or one
row at a time, to compare the two.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import statistics
import threading
import time
from collections.abc import Iterator
from typing import Any, cast
from uuid import UUID

import httpx
import psycopg
import pytest

from agent_core.record.connection import parse_connection_string
from agent_hub.audit import chain
from agent_hub.audit.chain import AuditRow, append_audit, append_audits
from agent_hub.db.pool import open_pool, transaction
from agent_hub.http import limits, maximum, timing
from agent_hub.sessions.effects import Effects
from agent_hub.workflows import moves
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.orgs.support import World, new_id
from tests.platform.hub.tasks.conftest import desk, fresh_state, published, world
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.volume import overrun, scene
from tests.platform.hub.volume.test_fields_subtasks_at_volume import SESSION_REQUESTS, Cell, quiet_whole, served
from tests.platform.hub.workflows.support import Flow, assign, capture, fields, move, status, topic
from tests.platform.hub.workitems.support import second_wg

__all__ = ["desk", "fresh_state", "published", "world"]

LIMIT_SECONDS = 6 * 3600
pytestmark = [pytest.mark.volume, pytest.mark.timeout(LIMIT_SECONDS)]

TASKS = int(os.environ.get("AGENT_HUB_MOVES_TASKS", "100000"))
WARM = int(os.environ.get("AGENT_HUB_MOVES_WARM", "300"))
CHANGES = int(os.environ.get("AGENT_HUB_MOVES_CHANGES", "11"))
BESIDE = int(os.environ.get("AGENT_HUB_MOVES_BESIDE", "20"))
AUDIT_ROWS = int(os.environ.get("AGENT_HUB_MOVES_AUDIT", str(scene.PRODUCTION["audit"])))
BATCH = int(os.environ.get("AGENT_HUB_MOVES_BATCH", str(moves.BATCH)))
APPEND = os.environ.get("AGENT_HUB_MOVES_APPEND", "batch")
"""How a measured step appends its audit rows: `batch`, one append of all of them as the job does, or `single`, one
append per row - the comparison of the two in the same scene."""
TOPICS = int(os.environ.get("AGENT_HUB_MOVES_TOPICS", "2000"))
"""The further topics of the organization, each with its workflow and `TOPIC_TASKS` tasks: the round of the job over
every topic (`moves.reconcile`) is measured over them and the topics of the cells."""
TOPIC_TASKS = 3
"""The tasks of a step in this run (`moves.BATCH` unless the environment names another size)."""
SIDE_SESSIONS = 1
SESSION_SHARE = 10
"""Every tenth task of a topic carries a session with its rows (`_seed`); the others are work items without one."""
FIRST_NUMBER = 10_000_000
SIDE_TURNS = int(os.environ.get("AGENT_HUB_MOVES_TURNS", "3"))
SIDES = ("task_key", "task_combination", "task_watcher", "row_history", "pr_link", "task_mode")
"""Tables beside the tasks whose row counts the report names besides `scene.counts`."""
FIRST = 3
SMALL = 5
"""The tasks of the small move of another organization measured beside the large one (`_small_beside`)."""
PAUSE = 0.01
"""The job's pause after a step in production (`moves.PAUSE_SECONDS`), kept for `_small_beside`."""
HELD = 5
CATEGORIES = ("todo", "inProgress", "completed")
BOUND = maximum.DEFAULT_SECONDS
WORKGROUPS = int(os.environ.get("AGENT_HUB_MOVES_WORKGROUPS", "400"))
"""The workgroups of the organization: the member of the cells `move-member` and `work-member` reads one of them."""
SINGLE_EVERY = 10
"""After every tenth step one audited write of one row in a transaction of its own (`_single_audited`): the time a
plain audited request holds the audit lock, beside the step's."""
CHECKPOINT_PAD = 200_000
"""The rows each checkpoint of `_checkpoints` has to write out first (about 46 MB of pages)."""
CHECKPOINT_STEPS = 300
"""The steps measured while checkpoints run (`steps-beside-checkpoint`)."""


def _flow(desk: Desk) -> Flow:
    """An own workflow at the live bounds: 30 statuses and 200 transitions among them."""
    extra = [status(new_id(), CATEGORIES[index % 3]) for index in range(27)]
    built = Flow(desk, statuses=extra)
    ids = [item["status_id"] for item in built.statuses]
    built.transitions = [move(new_id(), source, target) for source in ids for target in ids if source != target][:200]
    return built.saved()


def _grow(desk: Desk, database: HubDatabase, topic_id: str, count: int, held: list[dict[str, Any]]) -> None:
    """`count` copies of a captured task of `topic_id`, grown in SQL, spread over the statuses `held`: work items
    without a session."""
    template = capture(desk)
    assert fields(desk, template, {"topic_id": topic_id}).status_code == 200
    with psycopg.connect(database.writer_url, autocommit=True) as seed:
        highest = seed.execute("SELECT coalesce(max(number), 0) FROM hub.task").fetchone()
        assert highest is not None
        first = int(highest[0]) + FIRST_NUMBER
        ids, kinds = [item["status_id"] for item in held], [item["category"] for item in held]
        seed.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, state_reason, created_at, state_at,"
            " last_activity_at, closed_at, number, status, status_id, urgency, assignee_id, topic_id, model_consent)"
            # a UUIDv7 per copy (the audit chain takes no other task ID): the time in ms, version 7, variant 8
            " SELECT (lpad(to_hex((extract(epoch FROM clock_timestamp()) * 1000)::bigint), 12, '0') || '7'"
            " || substr(md5(random()::text), 1, 3) || '8' || substr(md5(random()::text || g), 1, 15))::uuid, s.org_id,"
            " s.wg_id, s.owner_id, s.state, s.state_reason,"
            " s.created_at - g * interval '1 minute', s.state_at, s.last_activity_at - g * interval '1 minute', NULL,"
            " %s + g, (%s::text[])[1 + g %% %s], (%s::uuid[])[1 + g %% %s], s.urgency, s.assignee_id, s.topic_id,"
            " s.model_consent FROM hub.task s, generate_series(1, %s) g WHERE s.id = %s",
            (first, kinds, len(held), ids, len(held), count, template),
        )


def _many_topics(desk: Desk, database: HubDatabase, flow: Flow) -> None:
    """`TOPICS` further topics of the organization that use `flow`, each with `TOPIC_TASKS` tasks in a status of it,
    written in SQL (copies of a captured task): the topics the round of the job goes over besides those of the
    cells."""
    held = next(s for s in flow.statuses if not s.get("category_default"))
    template = capture(desk)
    with psycopg.connect(database.writer_url, autocommit=True) as seed:
        topics = [new_id() for _ in range(TOPICS)]
        seed.execute(
            "INSERT INTO hub.topic_workflow (topic_id, org_id, workflow_id, mapping, updated_by, updated_at)"
            " SELECT topic, %s, %s, '{}'::jsonb, %s, %s FROM unnest(%s::uuid[]) AS topic",
            (desk.org, flow.id, desk.scene.admin.id, desk.hub.clock(), topics),
        )
        highest = seed.execute("SELECT coalesce(max(number), 0) FROM hub.task").fetchone()
        assert highest is not None
        seed.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, state_reason, created_at, state_at,"
            " last_activity_at, closed_at, number, status, status_id, urgency, assignee_id, topic_id, model_consent)"
            " SELECT (lpad(to_hex((extract(epoch FROM clock_timestamp()) * 1000)::bigint), 12, '0') || '7'"
            " || substr(md5(random()::text), 1, 3) || '8' || substr(md5(random()::text || e.n || g), 1, 15))::uuid,"
            " s.org_id, s.wg_id, s.owner_id, s.state, s.state_reason, s.created_at, s.state_at, s.last_activity_at,"
            " NULL, %s + e.n * %s + g, %s, %s, s.urgency, s.assignee_id, e.topic, s.model_consent"
            " FROM hub.task s, unnest(%s::uuid[]) WITH ORDINALITY AS e(topic, n), generate_series(1, %s) g"
            " WHERE s.id = %s",
            (
                int(highest[0]) + FIRST_NUMBER,
                TOPIC_TASKS,
                held["category"],
                held["status_id"],
                topics,
                TOPIC_TASKS,
                template,
            ),
        )


def _round(database: HubDatabase, clock: Any, monkeypatch: Any) -> dict[str, Any]:
    """One round of the job's reconciliation over every topic (`moves.reconcile`), pass after pass as the job runs
    them, on a connection of its own: per pass its time and its statements, the longest of them, and the moves it
    recorded."""
    pool = open_pool(parse_connection_string(database.writer_url), max_size=1)
    context = type("Context", (), {"pool": pool, "clock": staticmethod(clock)})()
    passes: list[float] = []
    statements: list[int] = []
    longest, shape, over, recorded = 0.0, "", 0, 0
    try:
        with pool.connection() as connection:
            (topics,) = cast(tuple[int], connection.execute("SELECT count(*) FROM hub.topic_workflow").fetchone())
        while True:
            figures = timing.Timings()
            monkeypatch.setattr(timing, "TIMINGS", figures)
            started = time.perf_counter()
            with timing.attributed("workflows.moves"):
                recorded += moves.reconcile(context)
            passes.append(time.perf_counter() - started)
            owned = [s for s in figures.snapshot().statements if s.owner.endswith("workflows.moves")]
            statements.append(sum(s.count for s in owned))
            for statement in owned:
                over += statement.over
                if statement.largest > longest:
                    longest, shape = statement.largest, str(statement.shape)
            with pool.connection() as connection:
                place = connection.execute("SELECT topic_id FROM hub.topic_move_scan").fetchone()
            if place is None or place[0] is None:
                break
    finally:
        pool.close()
    return {
        "cell": "reconcile-round",
        "topics": topics,
        "scan_topics": moves.SCAN_TOPICS,
        "passes": len(passes),
        **_spread("pass", passes),
        "statements_median": statistics.median(statements),
        "longest_statement_ms": round(longest * 1000, 1),
        "longest_statement": shape[:90],
        "statements_over": over,
        "recorded": recorded,
    }


def _seed(desk: Desk, database: HubDatabase, groups: list[tuple[str, list[dict[str, Any]]]]) -> dict[str, Any]:
    """`TASKS` tasks for each topic of `groups`, spread over its statuses, with the rows of the tables beside them
    (module docstring, "The scene"): every `SESSION_SHARE`-th task a copy of one template task built through the hub
    (`scene.build_template`: its session, turns, events, transitions, watcher, combination and audit rows) by
    `scene.clone`, which also pads the audit to `AUDIT_ROWS`, each copy joining its topic and status in one statement
    per topic with every trigger of `hub.task` (its key, its row history); the others work items without a session
    (`_grow`). The figures of the build and the row counts of the scene."""
    template = scene.build_template(desk, sessions=SIDE_SESSIONS, turns=SIDE_TURNS)
    agents = TASKS // SESSION_SHARE
    total = agents * len(groups) + 1  # the template stays outside the topics
    with database.admin() as admin:
        (audit,) = admin.execute("SELECT count(*) FROM hub.audit").fetchone()  # type: ignore[misc]
        (own,) = admin.execute(  # type: ignore[misc]
            "SELECT count(*) FROM hub.audit WHERE task_id = %s OR session_id IN"
            " (SELECT id FROM hub.session WHERE task_id = %s)",
            (template.task, template.task),
        ).fetchone()
        pad = max(0, AUDIT_ROWS - int(audit) - int(own) * (total - 1))
        built = scene.clone(admin, template, total, pad, desk.hub.clock(), devices=(template.device,))
        (number,) = admin.execute("SELECT number FROM hub.task WHERE id = %s", (template.task,)).fetchone()  # type: ignore[misc]
    first = int(number) + 100_000  # a copy `k` has the template's number + 100,000 + k (`scene.SPECIAL`)
    started = time.monotonic()
    with psycopg.connect(database.writer_url, autocommit=True) as seed:
        for index, (topic_id, held) in enumerate(groups):
            ids, kinds = [item["status_id"] for item in held], [item["category"] for item in held]
            low, high = first + index * agents + 1, first + (index + 1) * agents
            seed.execute(
                "UPDATE hub.task t SET topic_id = %s, status_id = (%s::uuid[])[1 + t.number %% %s],"
                " status = (%s::text[])[1 + t.number %% %s] WHERE t.org_id = %s AND t.number BETWEEN %s AND %s",
                (topic_id, ids, len(held), kinds, len(held), desk.org, low, high),
            )
    built["topics"] = time.monotonic() - started
    started = time.monotonic()
    for topic_id, held in groups:
        _grow(desk, database, topic_id, TASKS - agents - 1, held)  # and its captured template
    built["work items"] = time.monotonic() - started
    with database.admin() as admin:
        found: dict[str, Any] = scene.counts(admin, template.device)
        for table in SIDES:
            found[table] = int(admin.execute(f"SELECT count(*) FROM hub.{table}").fetchone()[0])  # type: ignore[index]
        found["in topics"] = int(
            admin.execute(  # type: ignore[index]
                "SELECT count(*) FROM hub.task WHERE topic_id = ANY(%s::uuid[])", ([topic for topic, _ in groups],)
            ).fetchone()[0]
        )
    assert found["in topics"] == TASKS * len(groups), found
    return {"built_seconds": {key: round(value) for key, value in built.items()}, "rows": found}


SLOW_SECONDS = 0.05
"""Every request of a cell over it writes its line `hub.slow` with the phases of its time (`timing.SLOW_SECONDS`): its
statements, the wait for a connection of the pool, the wait for a worker thread and its outbound calls."""


class SlowLines(logging.Handler):
    """The lines `hub.slow` of the served hub (`agent_hub.http.timing`), kept for the report."""

    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        message = record.getMessage()
        if message.startswith("hub.slow"):
            self.lines.append(message)


IO_RELATIONS = (
    "SELECT c.relname, s.heap_blks_read + coalesce(s.idx_blks_read, 0), s.heap_blks_hit + coalesce(s.idx_blks_hit, 0)"
    " FROM pg_statio_all_tables s JOIN pg_class c ON c.oid = s.relid WHERE s.schemaname = 'hub'"
    " UNION ALL SELECT s.indexrelname, s.idx_blks_read, s.idx_blks_hit FROM pg_statio_all_indexes s"
    " WHERE s.schemaname = 'hub'"
)
"""The blocks every table (with its indexes) and every index of the hub read from outside the shared buffers and found
in them."""
IO_BACKENDS = (
    "SELECT backend_type, sum(reads), sum(read_time), sum(writes), sum(write_time), sum(evictions), sum(fsyncs)"
    " FROM pg_stat_io WHERE backend_type IN ('client backend', 'checkpointer', 'background writer')"
    " GROUP BY backend_type"
)
"""What each kind of process read, wrote (with their times, `track_io_timing`) and evicted: a client backend that
writes a dirty buffer before it can read a page waits for that write."""
IO_CHECKPOINTS = "SELECT checkpoints_timed, checkpoints_req, buffers_checkpoint, buffers_backend FROM pg_stat_bgwriter"


def _io(database: HubDatabase) -> dict[str, Any]:
    """The cumulative figures of `IO_RELATIONS`, `IO_BACKENDS` and `IO_CHECKPOINTS` now (the statistics flushed)."""
    with database.admin() as admin:
        admin.execute("SELECT pg_stat_force_next_flush()")
        time.sleep(1.1)
        return {
            "relations": {row[0]: (int(row[1] or 0), int(row[2] or 0)) for row in admin.execute(IO_RELATIONS)},
            "backends": {row[0]: [float(value or 0) for value in row[1:]] for row in admin.execute(IO_BACKENDS)},
            "checkpoints": [int(value) for value in admin.execute(IO_CHECKPOINTS).fetchone() or ()],
        }


def _io_delta(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    """What the steps between `before` and `after` read: the ten relations with the most blocks read from outside the
    shared buffers (read, hit), what each kind of process read and wrote, and the checkpoints."""
    relations = {
        name: (read - before["relations"].get(name, (0, 0))[0], hit - before["relations"].get(name, (0, 0))[1])
        for name, (read, hit) in after["relations"].items()
    }
    top = sorted(relations.items(), key=lambda item: -item[1][0])[:10]
    zero = [0.0] * 6
    backends = {
        kind: dict(
            zip(
                ("reads", "read_ms", "writes", "write_ms", "evictions", "fsyncs"),
                (round(value - before["backends"].get(kind, zero)[index], 1) for index, value in enumerate(values)),
                strict=True,
            )
        )
        for kind, values in after["backends"].items()
    }
    checkpoints = dict(
        zip(
            ("timed", "requested", "buffers_checkpoint", "buffers_backend"),
            (value - before["checkpoints"][index] for index, value in enumerate(after["checkpoints"])),
            strict=True,
        )
    )
    return {"blocks_read_hit": dict(top), "processes": backends, "checkpoints": checkpoints}


def finish(seconds: list[float]) -> dict[str, float]:
    """The time a move of the steps `seconds` took: the steps one after the other (`steps_seconds`), and as the job in
    production takes it (`job_seconds`) - after each step its pause (`moves.PAUSE_SECONDS`), and a pass of at most
    `moves.PASS_STEPS` steps every `moves.INTERVAL_SECONDS` (the job's next pass starts that long after the last one
    ended, a move alone in the hub)."""
    steps = len(seconds)
    passes = -(-steps // moves.PASS_STEPS)
    job = sum(seconds) + steps * PAUSE + max(0, passes - 1) * moves.INTERVAL_SECONDS
    return {"steps_seconds": round(sum(seconds), 1), "job_seconds": round(job, 1)}


def _spread(name: str, seconds: list[float]) -> dict[str, Any]:
    """Median, p99, slowest and the count over `BOUND` of `seconds`, in ms, under `name`."""
    if not seconds:
        return {f"{name}_count": 0}
    ordered = sorted(seconds)
    return {
        f"{name}_count": len(ordered),
        f"{name}_median_ms": round(statistics.median(ordered) * 1000, 1),
        f"{name}_p99_ms": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.99))] * 1000, 1),
        f"{name}_slowest_ms": round(ordered[-1] * 1000, 1),
        f"{name}_over": sum(1 for found in ordered if found > BOUND),
    }


class AuditLocks:
    """When each audited write of this process asked for the global audit lock and when it got it: the statement of
    `agent_hub.audit.chain._append` that takes it (`_LOCK_WAITING`) is timed on every connection, with the thread it
    ran on. So a write's wait for the lock (`acquired - asked`) and the time it held it (`commit - acquired`) are told
    apart; the time from the call of the append to the commit, which the report gave before, holds both."""

    def __init__(self) -> None:
        self.found: list[tuple[int, float, float]] = []
        self.job_threads: set[int] = set()
        self._execute = psycopg.Connection.execute

    def install(self, monkeypatch: Any) -> None:
        execute = self._execute
        found = self.found

        def timed(connection: Any, query: Any, *args: Any, **kwargs: Any) -> Any:
            if query is not chain._LOCK_WAITING:
                return execute(connection, query, *args, **kwargs)
            asked = time.perf_counter()
            answer = execute(connection, query, *args, **kwargs)
            found.append((threading.get_ident(), asked, time.perf_counter()))
            return answer

        monkeypatch.setattr(psycopg.Connection, "execute", timed)

    def first(self, since: int) -> tuple[float, float]:
        """The first lock this thread asked for and got from the `since`-th record on: (asked, acquired). A write that
        appends again in the same transaction gets the lock it holds at once."""
        ident = threading.get_ident()
        return next((asked, acquired) for thread, asked, acquired in self.found[since:] if thread == ident)

    def waits(self, since: int, *, job: bool) -> list[float]:
        """The waits for the lock from the `since`-th record on, of the job's threads or of every other thread."""
        return [
            acquired - asked for thread, asked, acquired in self.found[since:] if (thread in self.job_threads) == job
        ]


LOCKS = AuditLocks()


def _single_audited(pool: Any, clock: Any, org: str) -> tuple[float, float]:
    """One audited write of one row - the row a write request leaves (`request.write`) - in a transaction of its own:
    its wait for the global audit lock, and the time from getting it to its commit, which releases it (`LOCKS`)."""
    mark = len(LOCKS.found)
    with transaction(pool) as connection:
        append_audit(
            connection,
            AuditRow(
                at=clock(),
                actor_kind="user",
                actor_id=UUID(new_id()),
                action="request.write",
                result="ok",
                org_id=UUID(org),
                detail={"method": "PUT", "route": "/v1/orgs/{org}/workflows/{workflow}", "status": 200, "code": "ok"},
            ),
        )
    committed = time.perf_counter()
    asked, acquired = LOCKS.first(mark)
    return acquired - asked, committed - acquired


class Steps:
    """The figures of the job's steps of one move: per step its time (the read of its pages before the locks, its
    transaction and the read of its frames after the commit, as the job runs it), the time of the read before the locks
    (`moves.warm`), the time it held its topic's configuration rows and its tasks' rows (its transaction: the rows are
    its first statement and go with the commit), its statements and the longest of them, the time the move took in all
    (`finish`), and what the steps read from the disk (`_io_delta`)."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.seconds: list[float] = []
        self.warmed: list[float] = []
        self.io: dict[str, Any] = {}
        self.held: list[float] = []
        self.statements: list[int] = []
        self.moved: list[int] = []
        self.longest = 0.0
        self.longest_shape = ""
        self.statements_over = 0
        self.append_to_commit: list[float] = []
        self.audit_wait: list[float] = []
        self.audit_held: list[float] = []
        self.single_wait: list[float] = []
        self.single_held: list[float] = []

    def counted(self, figures: timing.Timings) -> None:
        """The statements of a step that `figures` recorded for the job."""
        owned = [s for s in figures.snapshot().statements if s.owner.endswith("workflows.moves")]
        self.statements.append(sum(s.count for s in owned))
        for statement in owned:
            self.statements_over += statement.over
            if statement.largest > self.longest:
                self.longest, self.longest_shape = statement.largest, str(statement.shape)

    def single(self, figures: tuple[float, float]) -> None:
        """One audited write of one row: its wait for the audit lock and the time it held it."""
        self.single_wait.append(figures[0])
        self.single_held.append(figures[1])

    def audited(self, appended: float, lock: tuple[float, float], committed: float) -> None:
        """A step's append at `appended`, its audit lock asked for and got (`lock`), its commit at `committed`."""
        asked, acquired = lock
        self.append_to_commit.append(committed - appended)
        self.audit_wait.append(acquired - asked)
        self.audit_held.append(committed - acquired)

    def document(self) -> dict[str, Any]:
        ordered = sorted(self.seconds)
        return {
            **_spread("append_to_commit", self.append_to_commit),
            **_spread("audit_wait", self.audit_wait),
            **_spread("audit_held", self.audit_held),
            **_spread("single_audit_wait", self.single_wait),
            **_spread("single_audit_held", self.single_held),
            "cell": self.name,
            "batch": moves.BATCH,
            "steps": len(ordered),
            "moved": sum(self.moved),
            **finish(self.seconds),
            "median_ms": round(statistics.median(ordered) * 1000, 1),
            "p99_ms": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.99))] * 1000, 1),
            "slowest_ms": round(max(ordered) * 1000, 1),
            "steps_over": sum(1 for seconds in ordered if seconds > BOUND),
            "warm_median_ms": round(statistics.median(self.warmed) * 1000, 1),
            "warm_slowest_ms": round(max(self.warmed) * 1000, 1),
            "lock_held_over": sum(1 for seconds in self.held if seconds > BOUND),
            "lock_held_median_ms": round(statistics.median(self.held) * 1000, 1),
            "lock_held_p99_ms": round(sorted(self.held)[min(len(self.held) - 1, int(len(self.held) * 0.99))] * 1000, 1),
            "lock_held_longest_ms": round(max(self.held) * 1000, 1),
            "statements_median": statistics.median(self.statements),
            "statements_max": max(self.statements),
            "longest_statement_ms": round(self.longest * 1000, 1),
            "longest_statement": self.longest_shape[:90],
            "statements_over": self.statements_over,
            "io": self.io,
        }


def _warm_plans(database: HubDatabase, clock: Any) -> list[str]:
    """The index each read of `moves.warm` takes for the next tasks of the due move, with its buffers: each must take
    the index whose page it is to read (`moves.WARM_SQL`)."""
    with database.admin() as admin:
        due = moves.due(admin, clock())
        tasks = [] if due is None else moves.warm(admin, due)
        if due is None or not tasks:
            return []
        plans = []
        for query in moves.WARM_SQL:
            lines = [
                str(row[0]).strip()
                for row in admin.execute(
                    "EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, SUMMARY OFF) " + query, {"tasks": tasks, "org": due.org_id}
                )
            ]
            scans = [line for line in lines if " on " in line and "Scan" in line]
            buffers = [line for line in lines if line.startswith("Buffers")][:1]
            plans.append("; ".join(scans + buffers))
        return plans


def _timed_append(appended: list[float]) -> Any:
    """The step's append of its audit rows, its time kept in `appended`: as the job appends them (`APPEND` `batch`),
    or one append per row (`single`), each with its own read of the chain's head and insert."""

    def timed_append(connection: Any, rows: Any) -> Any:
        appended.append(time.perf_counter())
        if APPEND == "single":
            return [append_audit(connection, row) for row in rows]
        return append_audits(connection, rows)

    return timed_append


def _steps(
    name: str, database: HubDatabase, clock: Any, monkeypatch: Any, *, org: str, limit: int | None = None
) -> Steps:
    """Every step of the job until no move is due (at most `limit`), each on its own connection, owned by the job; per
    step also its wait for the global audit lock and the time it held it (from getting it to its commit), and after
    every `SINGLE_EVERY`-th step the same of one audited write of one row (`_single_audited`)."""
    found = Steps(name)
    for plan in _warm_plans(database, clock):
        print(f"moves-warm-plan {name}: {plan}", flush=True)
    pool = open_pool(parse_connection_string(database.writer_url), max_size=1)
    before = _io(database)
    appended: list[float] = []
    patching = monkeypatch.context()
    patched = patching.__enter__()
    patched.setattr(moves, "append_audits", _timed_append(appended))
    try:
        while limit is None or len(found.seconds) < limit:
            figures = timing.Timings()
            monkeypatch.setattr(timing, "TIMINGS", figures)
            with pool.connection() as connection:
                due = moves.due(connection, clock())
            if due is None:
                break
            moved_tasks: moves.Moved = []
            started = time.perf_counter()
            now = clock()
            # the pages of the step, read before its locks, as the job reads them (`moves.warm`, the same time)
            with timing.attributed("workflows.moves"), pool.connection() as connection:
                moves.warm(connection, due)
            locked = time.perf_counter()
            found.warmed.append(locked - started)
            appended.clear()
            mark = len(LOCKS.found)
            with timing.attributed("workflows.moves"), transaction(pool) as connection:
                count = moves.step(connection, due, now, moved_tasks)
            committed = time.perf_counter()
            found.held.append(committed - locked)
            if appended:
                found.audited(appended[0], LOCKS.first(mark), committed)
            # the frames after the commit, outside every lock, as the job reads them (`moves.announce`)
            with timing.attributed("workflows.moves"), pool.connection() as connection:
                moves.announce(connection, moved_tasks, Effects())
            found.seconds.append(time.perf_counter() - started)
            found.moved.append(count or 0)
            found.counted(figures)
            if len(found.seconds) % SINGLE_EVERY == 0:
                found.single(_single_audited(pool, clock, org))
    finally:
        patching.__exit__(None, None, None)
        pool.close()
    found.io = _io_delta(before, _io(database))
    return found


def _some_steps(database: HubDatabase, clock: Any, count: int) -> None:
    """`count` steps of the job, not measured."""
    pool = open_pool(parse_connection_string(database.writer_url), max_size=1)
    try:
        for _ in range(count):
            with pool.connection() as connection:
                due = moves.due(connection, clock())
            if due is None:
                return
            with transaction(pool) as connection:
                moves.step(connection, due, clock(), [])
    finally:
        pool.close()


def _small_beside(world: World, clock: Any) -> dict[str, Any]:
    """A move of `SMALL` tasks of a second organization, recorded while the large move of `A` waits, and the job's
    passes (`moves.run`, with its pause) until it is done: how many passes and how long, beside the large one."""
    other = Desk.build(world)
    old, new = _flow(other), _flow(other)
    held = next(s for s in old.statuses if not s.get("category_default"))
    target = next(s for s in new.statuses if s["category"] == held["category"] and not s.get("category_default"))
    subject = topic(other)
    assert assign(other, subject, old.id).status_code == 200
    tasks = [capture(other) for _ in range(SMALL)]
    for task in tasks:
        assert fields(other, task, {"topic_id": subject, "status_id": held["status_id"]}).status_code == 200
    assert assign(other, subject, new.id, {held["status_id"]: target["status_id"]}).status_code == 200
    context = type("Context", (), {"pool": other.hub.pool, "clock": staticmethod(clock)})()
    started, passes = time.perf_counter(), 0
    while other.rows("SELECT state FROM hub.topic_move WHERE topic_id = %s", subject)[0][0] == "running":
        moves.run(context)
        passes += 1
        assert passes <= 10, "the small move waited behind the large one"
    seconds = time.perf_counter() - started
    moved = other.rows(
        "SELECT count(*) FROM hub.task WHERE topic_id = %s AND status_id = %s", subject, target["status_id"]
    )
    assert moved[0][0] == SMALL
    return {"cell": "small-beside", "tasks": SMALL, "passes": passes, "seconds_to_done": round(seconds, 3)}


@contextlib.contextmanager
def _job_beside(database: HubDatabase, clock: Any) -> Iterator[list[int]]:
    """The job without a pause on a pool of its own while the block runs; the counts it moved."""
    pool = open_pool(parse_connection_string(database.writer_url), max_size=2)
    context = type("Context", (), {"pool": pool, "clock": staticmethod(clock)})()
    moved: list[int] = []
    stop = threading.Event()

    def run() -> None:
        LOCKS.job_threads.add(threading.get_ident())
        with timing.attributed("workflows.moves"):
            while not stop.is_set():
                moved.append(moves.run(context))

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        yield moved
    finally:
        stop.set()
        thread.join(120)
        pool.close()


@contextlib.contextmanager
def _checkpoints(database: HubDatabase) -> Iterator[list[float]]:
    """Checkpoints one after the other while the block runs, each after `CHECKPOINT_PAD` new rows of a table of its own
    (so it has pages to write out); the seconds of each `CHECKPOINT`."""
    seconds: list[float] = []
    stop = threading.Event()

    def run() -> None:
        with database.admin() as admin:
            admin.execute("CREATE TABLE public.checkpoint_pad (id bigint, pad text)")
            try:
                while not stop.is_set():
                    admin.execute("TRUNCATE public.checkpoint_pad")
                    admin.execute(
                        "INSERT INTO public.checkpoint_pad SELECT g, repeat('x', 200) FROM generate_series(1, %s) g",
                        (CHECKPOINT_PAD,),
                    )
                    started = time.perf_counter()
                    admin.execute("CHECKPOINT")
                    seconds.append(time.perf_counter() - started)
            finally:
                admin.execute("DROP TABLE public.checkpoint_pad")

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        yield seconds
    finally:
        stop.set()
        thread.join(600)


def _workgroups(desk: Desk) -> None:
    """The organization's workgroups up to `WORKGROUPS`: each new one read by the admin alone, so the reader of the
    cells `move-member` and `work-member` reads one of them."""
    for _ in range(WORKGROUPS - 1):
        second_wg(desk)


def test_the_moves_answer_within_the_maximum(  # noqa: PLR0915 - one scene, its cells in order
    desk: Desk, world: World, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(limits.PER_MINUTE, "session", SESSION_REQUESTS)
    monkeypatch.setattr(moves, "PAUSE_SECONDS", 0.0)
    monkeypatch.setattr(moves, "BATCH", BATCH)
    began = time.perf_counter()
    flows = [_flow(desk) for _ in range(CHANGES + 5 + BESIDE)]
    _workgroups(desk)
    spare = [_flow(desk) for _ in range(3)]
    c = topic(desk)
    assert assign(desk, c, spare[0].id).status_code == 200
    a = topic(desk)
    assert assign(desk, a, flows[0].id).status_code == 200
    held_a = [s for s in flows[0].statuses if not s.get("category_default")][:HELD]
    w_b = _flow(desk)
    b = topic(desk)
    assert assign(desk, b, w_b.id).status_code == 200
    held_b = [s for s in w_b.statuses if not s.get("category_default")][:HELD]
    seeded = _seed(desk, migrated_db, [(a, held_a), (b, held_b)])
    _many_topics(desk, migrated_db, _flow(desk))
    LOCKS.install(monkeypatch)
    print(f"\nscene: {TASKS} tasks in A and in B, {len(flows) + 1} workflows, {time.perf_counter() - began:.0f} s")
    print("moves-scene-json: " + json.dumps(seeded), flush=True)
    quiet_whole(migrated_db)
    org, admin = desk.org, desk.scene.admin.browser.auth
    found: list[dict[str, Any]] = []

    # every request over SLOW_SECONDS says where its time went (the served hub's `configure` keeps this bound)
    slow = SlowLines()
    logger = logging.getLogger(timing.LOGGER)
    monkeypatch.setattr(logger, "handlers", [*logger.handlers, slow])
    monkeypatch.setattr(timing, "SLOW_SECONDS", SLOW_SECONDS)
    monkeypatch.setattr(timing, "configure", lambda **_: None)

    member = desk.scene.reader.browser.auth

    def cell(
        name: str,
        method: str,
        route: str,
        send: Any,
        count: int,
        *,
        first: int = FIRST,
        auth: Any = None,
    ) -> None:
        """`count` requests of `send` through the served hub; each must answer 200. Also the waits of the requests'
        audited writes for the global audit lock, and of the job's beside them (`LOCKS`)."""
        measured = Cell(name, TASKS, 200, method, route)
        slow.lines.clear()
        mark = len(LOCKS.found)
        with (
            served(desk.hub, migrated_db) as origin,
            httpx.Client(base_url=origin, auth=auth or admin, timeout=300) as client,
        ):
            for index in range(count):
                figures = timing.Timings()
                monkeypatch.setattr(timing, "TIMINGS", figures)
                response = send(client, index)
                assert response.status_code == 200, f"{name}: {response.status_code} {response.text[:300]}"
                measured.add(figures.snapshot(), index < first)
        print(measured.line(), flush=True)
        for line in slow.lines:
            print(f"moves-slow {name}: {line}", flush=True)
        found.append(
            {
                **measured.document(),
                "slow_lines": len(slow.lines),
                **_spread("request_audit_wait", LOCKS.waits(mark, job=False)),
                **_spread("job_audit_wait", LOCKS.waits(mark, job=True)),
            }
        )

    def change(client: httpx.Client, index: int) -> httpx.Response:
        old, new = flows[index], flows[index + 1]
        targets = {
            kind: next(s["status_id"] for s in new.statuses if s["category"] == kind and not s.get("category_default"))
            for kind in CATEGORIES
        }
        mapping = {s["status_id"]: targets[s["category"]] for s in old.statuses}
        return client.put(f"/v1/orgs/{org}/topics/{a}/workflow", json={"workflow_id": new.id, "mapping": mapping})

    def read(client: httpx.Client, _index: int) -> httpx.Response:
        return client.get(f"/v1/orgs/{org}/topics/{a}/workflow/move")

    def work(client: httpx.Client, _index: int) -> httpx.Response:
        return client.get(f"/v1/orgs/{org}/topics/{a}/work")

    cell("change", "PUT", "/v1/orgs/{org}/topics/{topic}/workflow", change, CHANGES)
    # a small move of another organization beside the large one of A, with the job's own pause between its steps
    monkeypatch.setattr(moves, "PAUSE_SECONDS", PAUSE)
    small = _small_beside(world, desk.hub.clock)
    monkeypatch.setattr(moves, "PAUSE_SECONDS", 0.0)
    print("moves-small-json: " + json.dumps(small), flush=True)
    found.append(small)
    cell("move", "GET", "/v1/orgs/{org}/topics/{topic}/workflow/move", read, FIRST + WARM)
    cell("work", "GET", "/v1/orgs/{org}/topics/{topic}/work", work, FIRST + WARM)
    # a member who is no admin of the organization and reads one of its WORKGROUPS workgroups: the move is null for
    # the member, after one check of the admin right (`moves.reads_moves`)
    cell("move-member", "GET", "/v1/orgs/{org}/topics/{topic}/workflow/move", read, FIRST + WARM, auth=member)
    cell("work-member", "GET", "/v1/orgs/{org}/topics/{topic}/work", work, FIRST + WARM, auth=member)
    stepped = _steps("steps-change", migrated_db, desk.hub.clock, monkeypatch, org=org)
    print(json.dumps(stepped.document()), flush=True)
    found.append(stepped.document())
    # the round of the job over every topic right after A's move: A's tasks left the index entries of every status
    # they held, which the steps' reads ahead marked dead (`moves.warm`)
    round_found = _round(migrated_db, desk.hub.clock, monkeypatch)
    print("moves-round-json: " + json.dumps(round_found), flush=True)
    found.append(round_found)
    # one more change makes every task of A wait again, its probes of the old live statuses (`moves.held_of`) right
    # after the move; then the reads beside the running job
    cell(
        "change-after-move",
        "PUT",
        "/v1/orgs/{org}/topics/{topic}/workflow",
        lambda c, _i: change(c, CHANGES),
        1,
        first=0,
    )
    with _job_beside(migrated_db, desk.hub.clock) as beside:
        cell("move-beside", "GET", "/v1/orgs/{org}/topics/{topic}/workflow/move", read, FIRST + WARM)
    print(f"the job moved {sum(beside)} tasks beside the reads", flush=True)

    def archive(client: httpx.Client, index: int) -> httpx.Response:
        going = held_b[index]
        going["archived"] = True
        for transition in w_b.transitions:
            if going["status_id"] in (transition["from_status_id"], transition["to_status_id"]):
                transition["archived"] = True
        response = client.put(f"/v1/orgs/{org}/workflows/{w_b.id}", json=w_b.body())
        if response.status_code == 200:
            w_b.version = response.json()["workflow"]["version"]
        return response

    cell("archive", "PUT", "/v1/orgs/{org}/workflows/{workflow}", archive, HELD, first=1)
    stepped = _steps("steps-archive", migrated_db, desk.hub.clock, monkeypatch, org=org)
    print(json.dumps(stepped.document()), flush=True)
    found.append(stepped.document())

    # a move that failed after some steps, as the job leaves it: one more change of A, 20 steps, then `failed` with its
    # statuses and its cursor as they are
    with served(desk.hub, migrated_db) as origin, httpx.Client(base_url=origin, auth=admin, timeout=300) as client:
        assert change(client, CHANGES + 1).status_code == 200
    _some_steps(migrated_db, desk.hub.clock, 20)

    def retry(client: httpx.Client, _index: int) -> httpx.Response:
        with psycopg.connect(migrated_db.writer_url, autocommit=True) as seed:
            seed.execute(
                "UPDATE hub.topic_move SET state = 'failed', attempts = 5, finished_at = now(),"
                " reason = 'attempts_exhausted' WHERE topic_id = %s",
                (a,),
            )
        return client.post(f"/v1/orgs/{org}/topics/{a}/workflow/move/retry", json={})

    cell("retry", "POST", "/v1/orgs/{org}/topics/{topic}/workflow/move/retry", retry, FIRST + 50)

    # changes of A while the job moves its tasks beside them: a running step of A holds A's configuration rows, which a
    # change waits for until the step's commit (the retried move runs, and every change adds its statuses); the
    # cell's request times are the distribution of that wait with the change's own work
    taken: list[int] = []

    def change_beside(client: httpx.Client, index: int) -> httpx.Response:
        response = change(client, CHANGES + 2 + len(taken))
        taken.append(index)
        return response

    with _job_beside(migrated_db, desk.hub.clock) as beside:
        cell("change-beside", "PUT", "/v1/orgs/{org}/topics/{topic}/workflow", change_beside, BESIDE)
    print(f"the job moved {sum(beside)} tasks beside the changes", flush=True)

    # configuration requests of the organization that concern no moving topic, while the job moves A's tasks beside
    # them: another topic given the other spare workflow, and a spare workflow stored again; a step holds no lock of
    # the organization and no row they take (ADR-1191 section 3), only the audit lock every audited write takes
    def other_workflow(client: httpx.Client, _index: int) -> httpx.Response:
        stored = spare[2]
        response = client.put(f"/v1/orgs/{org}/workflows/{stored.id}", json=stored.body())
        if response.status_code == 200:
            stored.version = response.json()["workflow"]["version"]
        return response

    def other_topic(client: httpx.Client, index: int) -> httpx.Response:
        old, new = (spare[0], spare[1]) if index % 2 == 0 else (spare[1], spare[0])
        targets = {
            kind: next(s["status_id"] for s in new.statuses if s["category"] == kind and not s.get("category_default"))
            for kind in CATEGORIES
        }
        mapping = {s["status_id"]: targets[s["category"]] for s in old.statuses}
        return client.put(f"/v1/orgs/{org}/topics/{c}/workflow", json={"workflow_id": new.id, "mapping": mapping})

    # one more change of A, so every task of A waits again while the requests run
    with served(desk.hub, migrated_db) as origin, httpx.Client(base_url=origin, auth=admin, timeout=300) as client:
        assert change(client, CHANGES + 2 + len(taken)).status_code == 200
    with _job_beside(migrated_db, desk.hub.clock) as beside:
        cell("config-beside-topic", "PUT", "/v1/orgs/{org}/topics/{topic}/workflow", other_topic, BESIDE)
        cell("config-beside-workflow", "PUT", "/v1/orgs/{org}/workflows/{workflow}", other_workflow, BESIDE)
    print(f"the job moved {sum(beside)} tasks beside the other configuration requests", flush=True)

    # checkpoints one after the other: a plain audited request (a spare workflow stored again) and steps of the job,
    # each holding the global audit lock from its append to its commit, whose flush of the write-ahead log waits for
    # the disk the checkpoint writes to (ADR-063 section 3)
    with served(desk.hub, migrated_db) as origin, httpx.Client(base_url=origin, auth=admin, timeout=300) as client:
        assert change(client, CHANGES + 3 + len(taken)).status_code == 200
    with _checkpoints(migrated_db) as checkpoints:
        cell("audited-beside-checkpoint", "PUT", "/v1/orgs/{org}/workflows/{workflow}", other_workflow, BESIDE)
        stepped = _steps(
            "steps-beside-checkpoint", migrated_db, desk.hub.clock, monkeypatch, org=org, limit=CHECKPOINT_STEPS
        )
    print(json.dumps(stepped.document()), flush=True)
    found.append(stepped.document())
    found.append({"cell": "checkpoints", **_spread("checkpoint", checkpoints)})
    print("moves-report-json: " + json.dumps(found))
    # a time over the bound is reported, never a failure (ADR-3753, `overrun.py`)
    overrun.report(
        "requests, steps or statements over the maximum",
        (
            json.dumps(document)
            for document in found
            if document["cell"] != "checkpoints"
            and any(document.get(key, 0) for key in ("requests_over", "steps_over", "statements_over"))
        ),
    )
