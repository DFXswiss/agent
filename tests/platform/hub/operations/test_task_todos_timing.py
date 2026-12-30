"""E-87 / ADR-1191 for the to-do list of a task (docs/platform/pull-request-records.md, "The to-do list of a task";
switch `task_todos`; inventory entry docs/platform/hub-call-inventory/P-PR2291.md): every call the list adds or
changes answers within the maximum, each single request, and so does each of its statements, at a volume beyond
production's (where the list is new and holds nothing yet).

The calls: `GET /v1/tasks/{task}/todos` (first page, a page of 10 and a later page), `GET
/v1/orgs/{org}/pulls/{owner}/{name}/{number}/todos` (first page and the page after it), a person's `POST
/v1/tasks/{task}/todos`, `.../{todo}/done`, `.../{todo}/drop` and `.../{todo}/reopen` (#2411; of a done and of a
dropped to-do) (with the member check and, for done, the pull request and head of the hub's facts, `todos.done_pull`,
of the task's own pull request and of a merged one of no task of its own),
and `POST /v1/device/operations` with `task.todo_list`,
`task.todo_add`, `task.todo_done`, the refusal of `task.complete` while the task has open to-dos, and the repetitions of
a `task.todo_done` and a `task.todo_list` (`operations.replayed`). And the hub's booking the open to-dos hold
(`agent_hub.tasks.completion`): `POST /v1/device/pr-outcomes` with a merged pull request of the measured task, whose
open to-dos keep it open (`complete_all` -> `_TODOS_OPEN`, `waiting` `todos_open`), and `POST /v1/device/outbox` with
the end of a turn of a session that reported the task done (`refresh_task` -> `agent_done` -> `_TODOS_OPEN`), each
round; then the candidates of the job `contexts.pulls_done` (`pulls_ended`, `_ENDED_TODOS`), timed in the test's own
call, since the job is no request. The measured task is linked to its pull request (`_ours`), so with the switch on
each person's write - add, done, drop and reopen - ends its store's transaction with the queue of the release count
(`agent_hub.records.contained.TASK`, #2406), a statement of the route held to the bound like every other.

The volume, seeded as marked fixture setup (`tests/platform/hub/statement_budget.py`): `TASKS` further tasks of the
scene's workgroup with `PER_TASK` to-dos each (20 open, 20 done, 10 dropped: a million rows in
`hub.task_todo_item`), the measured task with `OWN` to-dos of which `OWN_OPEN` are open, and `RECORDS` review records
on the measured pull request, each with 50 to-dos on one of the further tasks (2,000 to-dos the pull request left). The
measured task's last `RECORDS` to-dos are done review to-dos, one of each record, so the measured later page of its list
reads the run of 40 records with its rows (#2413, `review_runs`) and finds the verdict of `VERDICTS` of them among
`OPERATIONS` further operations of the session, while it searches a whole day of them in vain for each of the others
(#4476, `review_texts`), as the measured registration of that page with `texts` does.
The kept counts of the tasks match their rows. Each call is measured from the client's request to its answer through
the hub app, without the client's contract checks, which run right after the timer (`Clock.time`), every single one held
to the bound - no percentile, no second round (ADR-1191 section 2) -, and the hub's
own figures of every statement of those requests (`agent_hub.http.timing`) are held to it as well. The figures go to
the job summary of the GitHub Actions run (`timing_links.job_summary`; CI captures a passing test's output) and are
printed for `pytest -s`, for the pull request and the inventory; a failure names each request over the bound.

Not measured here: the append of the audit chain at a production-sized `hub.audit` (the hub's existing append, the same
for every audited write) and the calls while another writer holds the global audit lock (they wait for it by design:
`test_task_todos.test_a_persons_write_takes_the_audit_lock_before_the_tasks_row`).

Marked `timing`: it runs only in a measuring run (CONTRIBUTING, "Tests marked `timing`")."""

from __future__ import annotations

import time
from collections import defaultdict
from collections.abc import Callable
from functools import partial
from typing import Any
from uuid import UUID

import httpx
import pytest

from agent_hub.crypto import context
from agent_hub.crypto.encoding import format_time
from agent_hub.http import maximum, timing
from agent_hub.tasks import completion
from tests.platform.hub import statement_budget
from tests.platform.hub.conftest import HubDatabase, SignedClient
from tests.platform.hub.contexts.support import WK
from tests.platform.hub.contract_checks import contracts_after, held
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_task_todos import HEAD, NUMBER, REPO, _ours, _repo
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.pulls.timing_links import job_summary
from tests.platform.hub.quiet import quiet

BOUND_MS = maximum.DEFAULT_MS
"""ADR-1191 section 1: every call and every statement within the maximum, each single one."""
RUNS = 20
TASKS = 20_000
PER_TASK = 50
OWN = 450
OWN_OPEN = 150
RECORDS = 40
FINDINGS = 50
"""To-dos per review record (a record holds at most 50 findings)."""
OPERATIONS = 2_000
"""Further operations of the session that gave the records (#4476)."""
VERDICTS = 20
"""The records whose verdict the hub finds; for each of the others the search walks a whole day of the session's
operations, its worst case."""
LATER = 400
"""The position after which the measured later page of the task's list starts."""
SEEDED = ("hub.task", "hub.task_todo_item", "hub.pull_record", "hub.operation")
"""The tables the seed fills, quieted before the first timed call (`tests/platform/hub/quiet.py`)."""
V7 = (
    "(substr(md5(random()::text), 1, 12) || '7' || substr(md5(random()::text), 1, 3) || '8'"
    " || substr(md5(random()::text), 1, 15))::uuid"
)
"""A random UUIDv7-shaped ID per row."""
TASK_LIST = "GET /v1/tasks/{task}/todos"
PULL_LIST = "GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}/todos"
ADD = "POST /v1/tasks/{task}/todos"
DONE = "POST /v1/tasks/{task}/todos/{todo}/done"
DROP = "POST /v1/tasks/{task}/todos/{todo}/drop"
REOPEN = "POST /v1/tasks/{task}/todos/{todo}/reopen"
REGISTER = "POST /v1/device/operations"
OUTCOMES = "POST /v1/device/pr-outcomes"
OUTBOX = "POST /v1/device/outbox"
ENDED = "job contexts.pulls_done (pulls_ended)"
OWNERS = frozenset({TASK_LIST, PULL_LIST, ADD, DONE, DROP, REOPEN, REGISTER, OUTCOMES, OUTBOX})
"""The owners of the statements held to the bound: the routes of the measured requests."""
DONE_BODY = {"repo": REPO, "number": NUMBER, "head_sha": HEAD}
"""The pull request and head a measured to-do is done by: the measured task's own, at the head the hub keeps."""
SISTER_BODY = {**DONE_BODY, "number": NUMBER + 1}
"""A merged pull request of no task of the measured to-do (`_SISTER`)."""

_TASKS = (
    "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, number,"
    f" open_todos) SELECT {V7}, %(org)s, %(wg)s, %(owner)s, 'idle', %(t0)s, %(t0)s, %(t0)s,"
    " (SELECT coalesce(max(number), 0) FROM hub.task WHERE org_id = %(org)s) + i, 20"
    " FROM generate_series(1, %(count)s) i"
)
_STATE = "CASE WHEN p <= 20 THEN 'open' WHEN p <= 40 THEN 'done' ELSE 'dropped' END"
_FURTHER = (
    "INSERT INTO hub.task_todo_item (id, org_id, wg_id, task_id, position, origin, created_by, created_at, state,"
    " state_at, done_repo_id, done_number, done_head_sha, done_by, dropped_by)"
    f" SELECT {V7}, t.org_id, t.wg_id, t.id, p, 'person', %(owner)s, %(t0)s, s.state, %(t0)s,"
    " CASE WHEN s.state = 'done' THEN %(repo)s::uuid END, CASE WHEN s.state = 'done' THEN %(number)s END,"
    " CASE WHEN s.state = 'done' THEN %(head)s END, CASE WHEN s.state = 'done' THEN %(owner)s::uuid END,"
    " CASE WHEN s.state = 'dropped' THEN %(owner)s::uuid END"
    " FROM (SELECT id, org_id, wg_id FROM hub.task WHERE wg_id = %(wg)s AND id <> %(task)s) t"
    f" CROSS JOIN generate_series(1, %(per)s) p CROSS JOIN LATERAL (SELECT {_STATE} AS state) s"
)
_OWN = (
    "INSERT INTO hub.task_todo_item (id, org_id, wg_id, task_id, position, origin, created_by, created_at, state,"
    " state_at, done_repo_id, done_number, done_head_sha, done_by)"
    f" SELECT {V7}, %(org)s, %(wg)s, %(task)s, p, 'person', %(owner)s, %(t0)s,"
    " CASE WHEN p <= %(open)s THEN 'open' ELSE 'done' END, %(t0)s,"
    " CASE WHEN p > %(open)s THEN %(repo)s::uuid END, CASE WHEN p > %(open)s THEN %(number)s END,"
    " CASE WHEN p > %(open)s THEN %(head)s END, CASE WHEN p > %(open)s THEN %(owner)s::uuid END"
    " FROM generate_series(1, %(own)s - %(records)s) p"
)
_OWN_REVIEW = (
    "INSERT INTO hub.task_todo_item (id, org_id, wg_id, task_id, position, origin, record_id, record_position, repo_id,"
    " number, session_id, created_at, state, state_at, done_repo_id, done_number, done_head_sha, done_session_id)"
    f" SELECT {V7}, r.org_id, r.wg_id, %(task)s, %(own)s - %(records)s + r.k, 'review', r.id, 1, r.repo_id, r.number,"
    " r.session_id, r.at, 'done', r.at, r.repo_id, r.number, r.head_sha, r.session_id"
    " FROM (SELECT id, org_id, wg_id, repo_id, number, session_id, head_sha, at, row_number() OVER (ORDER BY id) AS k"
    " FROM hub.pull_record WHERE repo_id = %(repo)s) r"
)
"""The measured task's last `RECORDS` to-dos: one done review to-do of each review record (#2413), so the measured
later page reads the run of 40 records with its rows."""
_RECORDS = (
    "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run,"
    f" passes, models, blockers, todos, hints) SELECT {V7}, %(org)s, %(wg)s, %(repo)s, %(number)s, 'review',"
    " md5('head-' || r) || substr(md5('more-' || r), 1, 8), %(session)s, %(task)s, %(t0)s - make_interval(secs => r),"
    " 1, 1, ARRAY['model-1'], 0, %(findings)s, 0 FROM generate_series(1, %(records)s) r"
)
_VERDICTS = (
    "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, created_at,"
    f" decided_at) SELECT {V7}, r.org_id, r.wg_id, r.task_id, r.session_id, %(device)s, %(device)s, 'review.verdict',"
    " 'succeeded', r.at - interval '50 milliseconds', r.at FROM (SELECT * FROM hub.pull_record WHERE repo_id = %(repo)s"
    " ORDER BY id LIMIT %(verdicts)s) r"
)
"""The `review.verdict` that gave each of `VERDICTS` records, decided at the record's time (#4476, `review_texts`)."""
_OPERATIONS = (
    "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state, created_at,"
    f" decided_at) SELECT {V7}, %(org)s, %(wg)s, %(task)s, %(session)s, %(device)s, %(device)s, 'github.comment',"
    " 'succeeded', o.at, o.at FROM (SELECT %(t0)s - make_interval(secs => 30 * i) AS at"
    " FROM generate_series(1, %(operations)s) i) o"
)
"""Further operations of the measured session, before, among and after its verdicts."""
_SISTER = (
    "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
    " created_at, updated_at, merged_at, closed_at, class, counted, merge_ready, release, read_at, written_by)"
    f" SELECT {V7}, org_id, repo_id, %(number)s + 1, title, author, draft, 'merged', base, head, head_sha, created_at,"
    " updated_at, updated_at, updated_at, class, counted, merge_ready, release, read_at, written_by"
    " FROM hub.core_pull WHERE repo_id = %(repo)s AND number = %(number)s"
)
"""A merged pull request the measured task is not responsible for (`todos.done_pull`)."""
_REVIEW_TODOS = (
    "INSERT INTO hub.task_todo_item (id, org_id, wg_id, task_id, position, origin, record_id, record_position, repo_id,"
    " number, session_id, created_at, state, state_at, done_repo_id, done_number, done_head_sha, done_session_id)"
    f" SELECT {V7}, r.org_id, r.wg_id, t.id, %(per)s + f, 'review', r.id, f, r.repo_id, r.number, r.session_id, r.at,"
    " 'done', r.at, r.repo_id, r.number, r.head_sha, r.session_id"
    " FROM (SELECT id, org_id, wg_id, repo_id, number, session_id, head_sha, at, row_number() OVER (ORDER BY id) AS k"
    " FROM hub.pull_record WHERE repo_id = %(repo)s) r"
    " JOIN (SELECT id, row_number() OVER (ORDER BY id) AS k FROM hub.task WHERE wg_id = %(wg)s AND id <> %(task)s) t"
    " ON t.k = r.k CROSS JOIN generate_series(1, %(findings)s) f"
)


def _seed(ops: Ops, task: str, session: str, repo: str) -> None:
    """The volume of the module docstring, as the test's own SQL, then `ANALYZE`."""
    values = {
        "org": ops.desk.org,
        "wg": ops.scene.wg,
        "owner": ops.scene.writer.id,
        "task": task,
        "session": session,
        "repo": repo,
        "number": NUMBER,
        "head": HEAD,
        "t0": ops.hub.clock(),
        "count": TASKS,
        "per": PER_TASK,
        "own": OWN,
        "open": OWN_OPEN,
        "records": RECORDS,
        "findings": FINDINGS,
        "device": ops.device.id,
        "operations": OPERATIONS,
        "verdicts": VERDICTS,
    }
    with ops.hub.pool.connection() as connection, connection.transaction():
        connection.execute(_TASKS, values)
        connection.execute(_FURTHER, values)
        connection.execute(_OWN, values)
        connection.execute("UPDATE hub.task SET open_todos = %(open)s WHERE id = %(task)s", values)
        connection.execute(_RECORDS, values)
        connection.execute(_VERDICTS, values)
        connection.execute(_OPERATIONS, values)
        connection.execute(_REVIEW_TODOS, values)
        connection.execute(_OWN_REVIEW, values)
        connection.execute(_SISTER, values)
    with ops.hub.pool.connection() as connection:
        connection.execute("ANALYZE hub.task, hub.task_todo_item, hub.pull_record, hub.operation")
        counted = connection.execute("SELECT count(*) FROM hub.task_todo_item").fetchone()
    assert counted is not None
    assert counted[0] >= TASKS * PER_TASK + OWN + RECORDS * FINDINGS


Seeded = tuple[str, str]
"""The measured task and its session."""


@pytest.fixture
def seeded(ops: Ops) -> Seeded:
    """The measured task with its session, its listed repository and pull request (`_repo`, `_ours`) and the volume
    of the module docstring, before the test's call: the bulk statements run as marked fixture setup
    (`tests/platform/hub/statement_budget.py`), the test's own SQL, not hub work; the session's start is a request
    of the hub and counts as always."""
    task, session = ops.session()
    with statement_budget.fixture_setup("seeded"):
        repo = _ours(ops, _repo(ops), task)
        _seed(ops, task, session, repo)
    return task, session


class Clock:
    """The time of each request of a call, in ms, by the call's name."""

    def __init__(self) -> None:
        self.ms: dict[str, list[float]] = defaultdict(list)

    def __call__(self, name: str, call: Callable[[], httpx.Response]) -> dict[str, Any]:
        response = self.time(name, call)
        assert response.status_code == 200, f"{name}: {response.text}"
        return dict(response.json())

    def time(self, name: str, call: Callable[[], Any]) -> Any:
        """The answer of `call`, its time kept under `name`. The test client's contract checks run in full right after
        the timer (`contracts_after`), since they are no part of the hub's call (ADR-1191 section 2): the first check of
        a process loads every schema, about 500 ms that the first timed call carried (#3332)."""
        with contracts_after():
            started = time.perf_counter()
            found = call()
            self.ms[name].append((time.perf_counter() - started) * 1000)
        return found


def test_the_clock_keeps_a_time_before_the_clients_contract_checks_run() -> None:
    clock = Clock()
    kept_before: list[int] = []

    def check() -> None:
        kept_before.append(len(clock.ms["call"]))

    def call() -> str:
        if not held(check):  # as the client's hooks do (`check_contract_request`)
            check()
        return "answer"

    assert clock.time("call", call) == "answer"
    assert kept_before == [1]  # the check ran, once, when the call's time was already kept


def _registration(ops: Ops, session: str, op_type: str, field: dict[str, Any]) -> dict[str, Any]:
    """A new registration body of `op_type` with its clear field `task_todo`."""
    body = ops.request(session, op_type)
    body["task_todo"] = field
    return body


def _warm_up(writer: SignedClient, todos: str, pull: str) -> str:
    """The warm-up, not measured: the pages hold what the seed wrote; the cursor of the pull request's second page."""
    first = writer.get(pull)
    assert first.status_code == 200, first.text
    before = first.json()["next_before"]
    assert before is not None
    assert len(first.json()["todos"]) == 50
    listed = writer.get(todos)
    assert listed.status_code == 200, listed.text
    assert (listed.json()["open_todos"], len(listed.json()["todos"])) == (OWN_OPEN, 50)
    return str(before)


def _person_calls(clock: Clock, writer: SignedClient, todos: str, pull: str, before: str) -> None:
    """One run of a person's calls: both measured pages of the task's list and of the pull request's, an add with its
    done, reopen (of a done to-do) and drop, and an add with its drop, reopen (of a dropped to-do) and done - so the
    task's count of open to-dos is the same after each run."""
    first = clock(TASK_LIST, lambda: writer.get(todos))
    assert (first["open_todos"], first["review_runs"]) == (OWN_OPEN, {})
    few = clock(f"{TASK_LIST}?limit", lambda: writer.get(todos, params={"limit": 10}))
    assert (len(few["todos"]), few["next_after"], few["total"] >= OWN) == (10, 10, True)
    later = clock(f"{TASK_LIST}?after", lambda: writer.get(todos, params={"after": LATER}))
    # the page's last 40 to-dos came from 40 review records: the run of each, read with the page (#2413)
    assert len(later["todos"]) == 50
    assert sorted(later["review_runs"].values()) == [1] * RECORDS
    assert len({named["operation_id"] for named in later["review_texts"].values()}) == VERDICTS
    assert clock(PULL_LIST, lambda: writer.get(pull))["todos"]
    assert clock(f"{PULL_LIST}?before", lambda: writer.get(pull, params={"before": before}))["todos"]
    added = clock(ADD, lambda: writer.post(todos, json={"todo_id": new_id()}))["todo"]["id"]
    path = f"{todos}/{added}"
    assert clock(DONE, lambda: writer.post(f"{path}/done", json=DONE_BODY))["todo"]["state"] == "done"
    assert clock(f"{REOPEN} done", lambda: writer.post(f"{path}/reopen", json={}))["todo"]["state"] == "open"
    assert clock(DROP, lambda: writer.post(f"{path}/drop", json={}))["todo"]["state"] == "dropped"
    dropped = clock(ADD, lambda: writer.post(todos, json={"todo_id": new_id()}))["todo"]["id"]
    other = f"{todos}/{dropped}"
    assert clock(DROP, lambda: writer.post(f"{other}/drop", json={}))["todo"]["state"] == "dropped"
    assert clock(f"{REOPEN} dropped", lambda: writer.post(f"{other}/reopen", json={}))["todo"]["state"] == "open"
    sister = clock(f"{DONE} merged by another task", lambda: writer.post(f"{other}/done", json=SISTER_BODY))
    assert (sister["todo"]["state"], sister["todo"]["done"]["number"]) == ("done", NUMBER + 1)


def _session_calls(ops: Ops, clock: Clock, session: str) -> None:
    """One run of a session's operations through the registration, each a new operation, then two repetitions."""
    listing = _registration(ops, session, "task.todo_list", {})
    assert clock(f"{REGISTER} task.todo_list", lambda: ops.register(listing))["todo"]
    reviews = _registration(ops, session, "task.todo_list", {"after": LATER, "texts": True})
    worded = clock(f"{REGISTER} task.todo_list texts", lambda: ops.register(reviews))["todo"]
    assert len(worded["review_texts"]) == VERDICTS
    adding = _registration(ops, session, "task.todo_add", {})
    todo = clock(f"{REGISTER} task.todo_add", lambda: ops.register(adding))["todo"]["todo"]["id"]
    doing = _registration(ops, session, "task.todo_done", {"todo_id": todo, **DONE_BODY})
    answer = clock(f"{REGISTER} task.todo_done", lambda: ops.register(doing))
    assert answer["todo"]["todo"]["state"] == "done", answer
    more = ops.register(_registration(ops, session, "task.todo_add", {})).json()["todo"]["todo"]["id"]
    merged = _registration(ops, session, "task.todo_done", {"todo_id": more, **SISTER_BODY})
    sister = clock(f"{REGISTER} task.todo_done merged by another task", lambda: ops.register(merged))
    assert sister["todo"]["todo"]["state"] == "done", sister
    completing = _registration(ops, session, "task.complete", {})
    refused = clock(f"{REGISTER} task.complete refused", lambda: ops.register(completing))
    assert refused["todo"]["reason"] == "open_todos", refused
    again = clock(f"{REGISTER} task.todo_done repeated", lambda: ops.register(doing))
    assert (again["replayed"], again["todo"]["todo"]["id"]) == (True, todo), again
    assert clock(f"{REGISTER} task.todo_list repeated", lambda: ops.register(listing))["replayed"]


def _booking_calls(ops: Ops, clock: Clock, device: SignedClient, seeded: Seeded, run: int) -> None:
    """One run of the hub's booking, held by the open to-dos: a merged pull request of the task (`complete_all`), then
    the end of a turn that reported the task done (`refresh_task` -> `completion.agent_done`)."""
    task, session = seeded
    tag = context.pr_link_tag(context.pr_link_key(WK), REPO, 100 + run)
    linked = device.post("/v1/device/pr-links", json={"session_id": session, "epoch": 1, "tag": tag})
    assert linked.status_code == 200, linked.text
    ops.hub.clock.advance(1)
    item = {"session_id": session, "epoch": 1, "tag": tag, "outcome": "merged", "at": format_time(ops.hub.clock())}
    reported = clock(OUTCOMES, lambda: device.post("/v1/device/pr-outcomes", json={"items": [item]}))
    assert reported["items"][0]["task"] == {"task_id": task, "state": "open", "waiting": "todos_open"}, reported
    complete, _answer = ops.decide(session, "task.complete")
    ops.finish(complete)
    seq = ops.outbox.position() + 1
    turn_end = ops.outbox.transition(seq, session, "idle")
    ended = clock.time(OUTBOX, partial(ops.outbox.statuses, turn_end))
    assert all(status == "ok" for _seq, status, _error in ended), ended
    assert ops.desk.rows("SELECT state FROM hub.task WHERE id = %s", task) == [("idle",)]
    seq = ops.outbox.position() + 1
    assert ops.outbox.statuses(ops.outbox.transition(seq, session, "working"))[0][1] == "ok"


def _ended_passes(ops: Ops, clock: Clock, task: str) -> None:
    """The candidates of the job `contexts.pulls_done` (`completion._ENDED_TODOS`), `RUNS` passes on the same volume."""
    assert completion.todos_held()
    for _ in range(RUNS):
        with ops.hub.pool.connection() as connection:
            ended_tasks = clock.time(ENDED, partial(completion.pulls_ended, connection))
        assert UUID(task) not in ended_tasks


@pytest.mark.timing
def test_the_todo_list_answers_within_the_maximum_at_volume(
    ops: Ops, seeded: Seeded, migrated_db: HubDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, session = seeded
    quiet(migrated_db, *SEEDED)  # the seed's checkpoints and autovacuum before the first timed call
    writer = ops.scene.writer.browser
    todos = f"/v1/tasks/{task}/todos"
    owner, name = REPO.split("/")
    pull = f"/v1/orgs/{ops.desk.org}/pulls/{owner}/{name}/{NUMBER}/todos"
    before = _warm_up(writer, todos, pull)
    figures = timing.Timings()
    monkeypatch.setattr(timing, "TIMINGS", figures)
    clock = Clock()
    device = ops.fleet.client(ops.device)
    for run in range(RUNS):
        _person_calls(clock, writer, todos, pull, before)
        _session_calls(ops, clock, session)
        _booking_calls(ops, clock, device, seeded, run)
    _ended_passes(ops, clock, task)
    _report(clock, figures)


def _report(clock: Clock, figures: timing.Timings) -> None:
    """The figures to the job summary of the run and to the log, then every request and every statement of the
    measured routes held to the bound."""
    statements = [kept for kept in figures.snapshot().statements if kept.owner in OWNERS]
    assert {kept.owner for kept in statements} == OWNERS
    longest = max(statements, key=lambda kept: kept.largest)
    lines = [
        f"E-87 {call}: {len(ms)} requests, slowest {max(ms):.1f} ms, median {sorted(ms)[len(ms) // 2]:.1f} ms"
        for call, ms in sorted(clock.ms.items())
    ]
    lines.append(
        f"E-87 to-do list: {sum(kept.count for kept in statements)} statements, the longest"
        f" {longest.largest * 1000:.1f} ms ({longest.owner}: {longest.shape.text!r})"
    )
    for line in lines:
        print(line)  # `pytest -s` locally
        job_summary(line)  # the job summary of the GitHub Actions run, where a passing test's output is never shown
    over = [
        f"{call}: request {index + 1} of {len(ms)} took {took:.1f} ms"
        for call, ms in sorted(clock.ms.items())
        for index, took in enumerate(ms)
        if took > BOUND_MS
    ]
    assert not over, ", ".join(over)
    assert longest.largest * 1000 <= BOUND_MS, f"a statement over {BOUND_MS} ms: {longest}"
