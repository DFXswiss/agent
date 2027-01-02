"""U-HUB-supervision (ADR-4681 section 3): the job `supervision.todos` wakes a task whose pull requests all ended while
to-dos of it are open, once per state, with a prompt that names them (`agent_hub.supervision.todos`).

Red on the old state: an open to-do kept the task open (`completion.TODOS_OPEN`) and nothing woke its session."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from datetime import timedelta
from time import perf_counter
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest

from agent_hub import features, signals
from agent_hub.attention import store as attention
from agent_hub.attention.derive import HUB_NOTHING
from agent_hub.contexts import jobs as context_jobs
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.notices.routes import NOTICE_HINT
from agent_hub.sessions.effects import Effects
from agent_hub.stream.publish import MemoryPublisher
from agent_hub.supervision import jobs, rules, store, texts, todos
from agent_hub.tasks import delivered, looks
from tests.platform.hub import statement_budget
from tests.platform.hub.attention.test_volume import V7
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.contexts.test_pr_links import OTHER
from tests.platform.hub.measuring.support import prompted
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.operations.test_task_delivered import (
    _child,
    _device_back,
    _link_ended,
    _mode,
    _pull_ended,
    ends,
)
from tests.platform.hub.operations.test_task_todos import NUMBER, _added, _done, _ours, _repo
from tests.platform.hub.supervision.test_supervision import _notices, _post, _prompt, _record, _rows
from tests.platform.hub.supervision.test_supervision import _sweep as _pull_sweep
from tests.platform.hub.tasks.support import audit_rows

GRACE = rules.GRACE.total_seconds()


@pytest.fixture(autouse=True)
def first_pass() -> Iterator[None]:
    _restart()
    yield
    _restart()


def _restart() -> None:
    """A hub that just started knows no position of an earlier pass."""
    jobs._after_todos[0] = store.FIRST
    context_jobs._after[0] = delivered.FIRST
    jobs._HOURLY.began = context_jobs._HOURLY.began = None
    looks.CLOSES.clear()
    looks.TODOS.clear()


def _sweep(ops: Ops, switches: features.Switches | None = None) -> int:
    config = SimpleNamespace(features=switches or ops.hub.app.state.hub.config.features)
    return jobs.todos_sweep(SimpleNamespace(pool=ops.hub.pool, clock=ops.hub.clock, config=config))


def _wait(ops: Ops, seconds: float = GRACE) -> None:
    ops.hub.clock.advance(seconds)


def _says(ops: Ops, session: str) -> None:
    [(_seq, status, error)] = ops.outbox.statuses(ops.outbox.output(ops.outbox.position() + 1, session))
    assert status == "ok", error


def _todo(ops: Ops, session: str) -> str:
    todo = str(_added(ops, session)["id"])
    ops.finish(todo)
    return todo


def _settled(ops: Ops, count: int = 1, *, state: str = "merged", repo: str | None = None) -> tuple[str, str, list[str]]:
    """A task whose session answered a person, whose pull request is `state` and that has `count` open to-dos."""
    task, session = ops.session()
    ops.desk.transition(session, "idle")
    _wait(ops, 5)
    _prompt(ops, task)
    ops.desk.transition(session, "working")
    _ours(ops, repo or _repo(ops), task)
    ops.desk.execute("UPDATE hub.core_pull SET state = %s WHERE number = %s", state, NUMBER)
    found = [_todo(ops, session) for _ in range(count)]
    _says(ops, session)
    _wait(ops, 5)
    ops.desk.transition(session, "idle")
    return task, session, found


def _woken_turn(ops: Ops, session: str, *done: str) -> None:
    """The device hands the listed wake; the session works, marks `done` as done and stops."""
    [notice] = [item for item in _notices(ops) if item["session_id"] == session]
    assert _post(ops, notice["id"], session).json() == {"state": "delivered"}
    _turn(ops, session, *done)


def _turn(ops: Ops, session: str, *done: str) -> None:
    """A turn the platform started marks `done` as done and ends; the grace after it is over. An operation that ended
    after the turn would be a step the hub wakes the session for (ADR-4685)."""
    _wait(ops, 1)
    ops.desk.transition(session, "working", "platform_prompt")
    for todo in done:
        _done(ops, session, todo)
        _finish_all(ops, session)
    _says(ops, session)
    _wait(ops, 30)
    ends(ops, session)
    _wait(ops)


def _finish_all(ops: Ops, session: str) -> None:
    rows = ops.desk.rows("SELECT id::text FROM hub.operation WHERE session_id = %s AND state = 'accepted'", session)
    for (operation,) in rows:
        ops.finish(operation)


def _events(ops: Ops, task: str) -> list[tuple[Any, ...]]:
    return [(event, reason) for event, reason, _session, _heads in _rows(ops, task)]


def test_a_task_with_open_todos_is_woken_once_with_a_prompt_that_names_them(
    ops: Ops, published: MemoryPublisher
) -> None:
    task, session, found = _settled(ops, 2)
    assert _sweep(ops) == 0  # within the grace after the turn end
    _wait(ops)
    assert _sweep(ops) == 1
    assert _rows(ops, task) == [("woken", None, session, 2)]
    assert [str(item.audience.id) for item in published.items() if item.frame == NOTICE_HINT] == [str(ops.device.id)]
    [notice] = _notices(ops)
    assert (notice["session_id"], notice["line"]) == (session, texts.TODOS_LINE)
    assert [f"- To-do {position} ({todo})" in notice["text"] for position, todo in enumerate(found, 1)] == [True, True]
    assert "follow-up pull request" in notice["text"]
    [audit] = audit_rows(ops.desk, "task.supervision")  # checked against its detail contract
    assert (audit[0], audit[2]) == ("hub", task)
    assert audit[3] == {"event": "woken", "reason": None, "pulls": 0, "todos": 2}
    # a second pass, and one of a hub that restarted, wake nobody again; neither does the job of the pull requests
    assert _sweep(ops) == 0
    _restart()
    assert (_sweep(ops), _pull_sweep(ops)) == (0, 0)
    assert len(_rows(ops, task)) == 1


def test_a_wake_that_changed_nothing_is_shown_to_people_once(ops: Ops) -> None:
    task, session, _found = _settled(ops)
    _wait(ops)
    assert _sweep(ops) == 1
    _woken_turn(ops, session)
    assert _sweep(ops) == 0
    assert _events(ops, task) == [("woken", None), ("delivered", None), ("escalated", "no_progress")]
    assert _record(ops, task) == ("blocked", "pulls_unfinished")
    assert (_sweep(ops), _pull_sweep(ops)) == (0, 0)
    assert len(_rows(ops, task)) == 3


def test_a_wake_nobody_delivered_is_shown_to_people_after_its_bound(ops: Ops) -> None:
    task, _session, _found = _settled(ops)
    _wait(ops)
    assert _sweep(ops) == 1
    _wait(ops, rules.DELIVERY_BOUND.total_seconds() - 1)
    assert (_sweep(ops), len(_rows(ops, task))) == (0, 1)
    _wait(ops, 1)
    assert _sweep(ops) == 0
    assert _events(ops, task)[-1] == ("escalated", "undelivered")


def test_each_new_state_is_woken_once_up_to_the_limit(ops: Ops) -> None:
    """One to-do done is a new state and a second wake; the third state under the same input goes to people, and a
    person's next input counts anew."""
    task, session, (first, second, _third) = _settled(ops, 3)
    _wait(ops)
    assert _sweep(ops) == 1
    _woken_turn(ops, session, first)
    assert _sweep(ops) == 1
    _woken_turn(ops, session, second)
    assert _sweep(ops) == 0
    assert [event for event in _events(ops, task) if event[0] != "delivered"] == [
        ("woken", None),
        ("woken", None),
        ("escalated", "limit"),
    ]
    _prompt(ops, task)
    ops.desk.transition(session, "working")
    _says(ops, session)
    _wait(ops, 5)
    ops.desk.transition(session, "idle")
    _wait(ops)
    assert _sweep(ops) == 1


def test_a_stale_todo_is_settled_by_the_merged_pull_request_and_the_task_closes(ops: Ops) -> None:
    """A to-do that is no longer valid holds no task for ever: the woken session names the merged pull request that
    settled it, the wake ends, and the hub closes the task."""
    task, session, found = _settled(ops)
    _wait(ops)
    assert _sweep(ops) == 1
    _woken_turn(ops, session, *found)
    assert _notices(ops) == []
    assert _sweep(ops) == 0
    assert _events(ops, task) == [("woken", None), ("delivered", None), ("resolved", None)]
    with ops.hub.pool.connection() as connection:
        assert todos.candidates(connection, 10, ops.hub.clock()) == {}
    _wait(ops, delivered.QUIET.total_seconds())
    assert context_jobs.pulls_done(ops.hub.app.state.hub) == 1
    [(state, by)] = ops.desk.rows("SELECT state, completed_by FROM hub.task WHERE id = %s", task)
    assert (state, by) == ("closed", "system")


def test_an_escalation_is_cleared_once_the_todos_are_done(ops: Ops) -> None:
    task, session, (todo,) = _settled(ops)
    _wait(ops)
    assert _sweep(ops) == 1
    _woken_turn(ops, session)
    assert _sweep(ops) == 0
    _turn(ops, session, todo)
    assert _sweep(ops) == 0
    assert _events(ops, task)[-1] == ("cleared", None)
    assert _record(ops, task) == ("done", "idle")
    audited = [row[3] for row in audit_rows(ops.desk, "task.supervision")]
    assert audited[-1] == {"event": "cleared", "reason": None, "pulls": 0, "todos": 1}


def _pull_row(ops: Ops, task: str, session: str, event: str) -> None:
    """A newer row of the supervision about the task's pull requests."""
    _wait(ops, 1)
    ops.desk.execute(
        "INSERT INTO hub.task_supervision (id, org_id, task_id, session_id, event, key, heads, at)"
        " VALUES (%s, %s, %s, %s, %s, %s, '[]', %s)",
        *(str(uuid7()), ops.desk.org, task, session, event, "a" * 64, ops.hub.clock()),
    )


@pytest.mark.parametrize("event", ["cleared", "resolved"])
def test_a_row_about_pull_requests_hides_no_wake_for_todos(ops: Ops, event: str) -> None:
    """Red before: the newest row of either kind counted, so the wake was listed to no device and later escalated."""
    task, session, _found = _settled(ops)
    _wait(ops)
    assert _sweep(ops) == 1
    _pull_row(ops, task, session, event)
    [notice] = _notices(ops)
    assert (notice["session_id"], notice["line"]) == (session, texts.TODOS_LINE)


def test_a_cleared_escalation_of_pull_requests_hides_none_of_the_todos(ops: Ops) -> None:
    """Red before: the task read `done/idle` again although its to-dos still waited for a person, and the end of that
    escalation was never written."""
    task, session, (todo,) = _settled(ops)
    _wait(ops)
    assert _sweep(ops) == 1
    _woken_turn(ops, session)
    assert _sweep(ops) == 0
    assert _record(ops, task) == ("blocked", "pulls_unfinished")
    _pull_row(ops, task, session, "cleared")
    with ops.hub.pool.connection() as connection, connection.transaction():
        attention.refresh(connection, UUID(task), ops.hub.clock(), Effects())
    assert _record(ops, task) == ("blocked", "pulls_unfinished")
    _turn(ops, session, todo)
    assert _sweep(ops) == 0
    assert _events(ops, task)[-1] == ("cleared", None)
    assert _record(ops, task) == ("done", "idle")


def _open_pull(ops: Ops, _task: str, _session: str) -> None:
    ops.desk.execute("UPDATE hub.core_pull SET state = 'open' WHERE number = %s", NUMBER)


def _monitor(ops: Ops, task: str, _session: str) -> None:
    assert ops.scene.writer.browser.put(f"/v1/tasks/{task}/modes/monitor", json={}).status_code == 200


def _running(ops: Ops, _task: str, session: str) -> None:
    ops.desk.transition(session, "working")
    ops.decide(session, "github.get_checks")
    ops.desk.transition(session, "idle")


def _person_wrote(ops: Ops, task: str, _session: str) -> None:
    _prompt(ops, task)


def _works(ops: Ops, _task: str, session: str) -> None:
    ops.desk.transition(session, "working")


def _coordinator(ops: Ops, task: str, _session: str) -> None:
    _mode(ops, task, "coordinator")


def _quota(ops: Ops, _task: str, session: str) -> None:
    later = ops.hub.clock() + timedelta(hours=2)
    ops.desk.execute("UPDATE hub.session SET wait_until = %s WHERE id = %s", later, session)


def _offline(ops: Ops, _task: str, _session: str) -> None:
    ops.desk.execute("UPDATE hub.device SET offline_since = %s WHERE id = %s", ops.hub.clock(), ops.device.id)


KEPT: dict[str, Callable[[Ops, str, str], None]] = {
    "quota": _quota,
    "device_offline": _offline,
    "own_open_pull": _open_pull,
    "monitor": _monitor,
    "coordinator": _coordinator,
    "subagent_works": _child,
    "operation_runs": _running,
    "prompt_waits": _person_wrote,
    "works": _works,
}


@pytest.mark.parametrize("case", sorted(KEPT))
def test_no_wake_while_the_task_goes_on_by_itself(ops: Ops, case: str) -> None:
    task, session, _found = _settled(ops)
    KEPT[case](ops, task, session)
    _wait(ops)
    assert _sweep(ops) == 0
    assert _rows(ops, task) == []


def test_a_silent_device_delays_a_wake_and_ends_no_bound(ops: Ops) -> None:
    """No turn is ordered while nobody knows what runs on the device; one ordered before is still shown to people."""
    task, session, _found = _settled(ops)
    _offline(ops, task, session)
    _wait(ops)
    assert (_sweep(ops), _rows(ops, task)) == (0, [])
    ops.desk.execute("UPDATE hub.device SET offline_since = NULL WHERE id = %s", ops.device.id)
    assert _sweep(ops) == 1
    _offline(ops, task, session)
    _wait(ops, rules.DELIVERY_BOUND.total_seconds())
    assert _sweep(ops) == 0
    assert _events(ops, task) == [("woken", None), ("escalated", "undelivered")]


def test_a_task_that_rested_while_the_hub_was_down_is_woken_once_within_the_hour(ops: Ops) -> None:
    task, _session, _found = _settled(ops)
    _wait(ops, 86400)
    told = 0
    for _ in range(60):
        _wait(ops, 60)
        told += _sweep(ops)
    assert told == 1
    assert [event for event, _reason in _events(ops, task)].count("woken") == 1


# ------------------------------------------------------------------------------------------ the load of the passes

RESTING, CLOSED, DUE = 1000, 20_000, 20
"""Tasks that rest unchanged for two days, every second with an open to-do; closed tasks; and resting tasks whose minute
of the hour is the one of the pass."""
_SEED = f"""
CREATE TEMP TABLE seed ON COMMIT DROP AS SELECT i, overlay({V7}::text placing lpad(to_hex(
  (CASE WHEN i > %(resting)s + %(closed)s THEN %(slot)s ELSE (%(slot)s + 30) %% 60 END)::int), 2, '0')
  from 35 for 2)::uuid AS id,
  CASE WHEN i > %(resting)s AND i <= %(resting)s + %(closed)s THEN 'closed' ELSE 'idle' END AS state
  FROM generate_series(1, %(resting)s + %(closed)s + %(due)s) i;
INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at, closed_at, open_todos,
  number, status, status_at, rank)
SELECT id, %(org)s, %(wg)s, %(owner)s, state, %(at)s, %(at)s, %(at)s,
  CASE state WHEN 'closed' THEN %(at)s::timestamptz END, CASE state WHEN 'idle' THEN i %% 2 ELSE 0 END,
  1000000 + i, CASE state WHEN 'closed' THEN 'completed' ELSE 'inProgress' END, %(at)s, 'a' FROM seed;
INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, depth, state, created_at)
SELECT {V7}, id, %(org)s, %(wg)s, %(owner)s, 0, CASE state WHEN 'idle' THEN 'idle' ELSE 'stopped' END, %(at)s FROM seed;
INSERT INTO hub.task_attention (task_id, org_id, wg_id, owner_id, category, reason, since, seq, subagents_total,
  subagents_active, updated_at, hub_next, stands_since, cause_since)
SELECT id, %(org)s, %(wg)s, %(owner)s, 'done', state, %(at)s, 1, 0, 0, %(at)s,
  CASE state WHEN 'idle' THEN '{HUB_NOTHING}' END, CASE state WHEN 'idle' THEN %(at)s::timestamptz END,
  CASE state WHEN 'idle' THEN %(at)s::timestamptz END FROM seed
"""
"""The records are complete (ADR-4783): one without `hub_next` and `stands_since` is of a hub of before, and the first
look at its task writes them, so that task would not be unchanged."""


@pytest.fixture
def estate(ops: Ops, migrated_db: HubDatabase, owner: psycopg.Connection[Any]) -> psycopg.Connection[Any]:
    """The tasks of `RESTING`, `CLOSED` and `DUE`, written without triggers, with the statistics autovacuum keeps; a
    connection of the database's owner."""
    now = ops.hub.clock()
    values = {
        "resting": RESTING,
        "closed": CLOSED,
        "due": DUE,
        "slot": delivered.due(now)["slot"],
        "org": ops.desk.org,
        "wg": ops.desk.wg,
        "owner": ops.scene.writer.id,
        "at": now - timedelta(days=2),
    }
    with statement_budget.fixture_setup("estate"):
        with migrated_db.admin(autocommit=False) as admin, admin.transaction():
            admin.execute("SET LOCAL session_replication_role = replica")
            psycopg.ClientCursor(admin).execute(_SEED, values)  # several statements: bound by the client
        owner.execute("ANALYZE hub.task, hub.session, hub.task_attention")
    return owner


@pytest.fixture
def asked(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any]]:
    """Every statement on the hub's tables or its audit lock a connection runs, with its parameters."""
    found: list[tuple[str, Any]] = []
    execute = psycopg.Cursor.execute

    def kept(self: Any, query: Any, params: Any = None, **options: Any) -> Any:
        if "hub." in str(query) or "advisory" in str(query):
            found.append((str(query), params))
        return execute(self, query, params, **options)

    monkeypatch.setattr(psycopg.Cursor, "execute", kept)
    return found


def _only_reads(asked: list[tuple[str, Any]]) -> bool:
    """No statement writes a row, locks one or takes the audit lock."""
    words = ("INSERT INTO", "UPDATE hub", "DELETE FROM", "FOR UPDATE", "FOR NO KEY UPDATE", "advisory")
    return not [query for query, _params in asked if any(word in query for word in words)]


def _plan(owner: psycopg.Connection[Any], query: str, params: Any) -> tuple[float, dict[str, int]]:
    """The milliseconds of the statement and the rows it read of each table, also those a filter removed."""
    [(plan,)] = owner.execute("EXPLAIN (ANALYZE, FORMAT JSON) " + query, params).fetchall()
    rows: dict[str, int] = {}
    nodes = [plan[0]["Plan"]]
    while nodes:
        node = nodes.pop()
        nodes += node.get("Plans", [])
        if "Relation Name" in node:
            each = node["Actual Rows"] + node.get("Rows Removed by Filter", 0)
            table = str(node["Relation Name"])
            rows[table] = rows.get(table, 0) + round(each * node["Actual Loops"])
    return float(plan[0]["Execution Time"]), rows


@pytest.mark.parametrize("job", ["todos", "delivered"])
def test_unchanged_tasks_cost_a_pass_one_statement(
    ops: Ops,
    estate: psycopg.Connection[Any],
    asked: list[tuple[str, Any]],
    record_property: Callable[[str, object], None],
    job: str,
) -> None:
    """A pass over 1 020 resting tasks beside 20 000 closed ones: the closed ones are not read, the unchanged ones cost
    no statement of their own, and the look at a task whose minute it is only reads. The figures are kept with the
    test's result."""

    def sweep() -> int:
        return _sweep(ops) if job == "todos" else context_jobs._delivered(ops.hub.app.state.hub, ops.hub.clock())

    began = perf_counter()
    assert sweep() == 0
    elapsed = (perf_counter() - began) * 1000
    (query, params), *each = list(asked)
    assert query.startswith("SELECT f.id, f.moved FROM (")
    assert each
    assert _only_reads(each)
    took, rows = _plan(estate, query, params)
    assert rows["task"] <= RESTING + DUE + 10  # by a partial index of the tasks that are not closed
    # what is asked of a task is looked up by the task: no table is read for the closed ones
    assert max(rows.values()) <= 3 * (RESTING + DUE), rows
    figures = {"pass_ms": round(elapsed, 1), "statement_ms": took, "rows": rows, "looks": DUE // 2}
    record_property(f"load_{job}", json.dumps({**figures, "look_statements": len(each)}))
    ops.hub.clock.advance(60)  # the next minute: nobody's
    asked.clear()
    assert sweep() == 0
    assert len(asked) == 1


def test_the_search_runs_without_compilation(ops: Ops) -> None:
    """Compiling took most of its time at a few thousand open tasks (`delivered.NO_JIT`)."""
    with transaction(ops.hub.pool) as connection:
        connection.execute("SET LOCAL jit = on")
        todos.candidates(connection, 10, ops.hub.clock())
        assert connection.execute("SHOW jit").fetchone() == ("off",)


def test_a_wake_costs_a_few_statements_and_an_unchanged_state_only_reads(
    ops: Ops, asked: list[tuple[str, Any]], record_property: Callable[[str, object], None]
) -> None:
    """Both off: no workgroup setting `hub_leads`, no working mode; the wake needs and sets neither."""
    off = "SELECT (SELECT count(*) FROM hub.wg_hub_leads), (SELECT count(*) FROM hub.task_mode)"
    _settled(ops)
    _wait(ops)
    assert ops.desk.rows(off) == [(0, 0)]
    asked.clear()
    assert _sweep(ops) == 1
    wake = len(asked)
    asked.clear()
    assert _sweep(ops) == 0
    assert len(asked) > 1  # looked at again, since its state is recent
    assert _only_reads(asked)
    record_property("load_wake", json.dumps({"wake_statements": wake, "look_statements": len(asked) - 1}))
    assert ops.desk.rows(off) == [(0, 0)]


def test_the_wake_needs_the_switch_of_the_todos_alone(ops: Ops) -> None:
    task, _session, _found = _settled(ops)
    _wait(ops)
    every = ops.hub.app.state.hub.config.features
    assert _sweep(ops, features.Switches(every.environment, every.on - {features.TASK_TODOS})) == 0
    assert _rows(ops, task) == []
    assert _sweep(ops, features.Switches(every.environment, every.on - {features.PULL_SUPERVISION})) == 1


def test_a_pass_wakes_its_share_and_the_next_one_the_rest(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(jobs, "WAKES_PER_PASS", 1)
    repo = _repo(ops)
    tasks = [_settled(ops, repo=repo)[0] for _ in range(2)]
    _wait(ops)
    assert (_sweep(ops), sum(len(_rows(ops, task)) for task in tasks)) == (1, 1)
    assert (_sweep(ops), sum(len(_rows(ops, task)) for task in tasks)) == (1, 2)
    assert _sweep(ops) == 0


def test_a_task_an_event_names_is_woken_in_the_next_pass_also_when_another_transaction_holds_it(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The return of the device names it (`agent_hub.tasks.signals`), on the notification worker, which only a hub that
    runs its jobs binds. Red before: only the hourly look found it. A pass that finds the task held keeps its name for
    the next one (`looks.Looks.keep`), so the wake is not lost."""
    task, session, _found = _settled(ops)
    _offline(ops, task, session)
    _wait(ops)
    assert _sweep(ops) == 0
    _wait(ops, delivered.RECENT.total_seconds() + 60)
    while delivered.due(ops.hub.clock())["slot"] == UUID(task).bytes[15] % 60:
        _wait(ops, 60)
    ops.desk.execute("UPDATE hub.device SET offline_since = NULL WHERE id = %s", ops.device.id)
    assert _sweep(ops) == 0
    with prompted(ops.hub.app.state.hub):
        signals.emit("device.presence", device_id=UUID(ops.device.id), online=1)
    assert looks.TODOS._tasks == {UUID(task)}
    with monkeypatch.context() as held:
        held.setattr(store, "hold", lambda _connection, _task: None)
        assert _sweep(ops) == 0
    assert looks.TODOS._tasks == {UUID(task)}
    assert _sweep(ops) == 1
    assert looks.TODOS._tasks == set()
    assert _events(ops, task) == [("woken", None)]


@pytest.mark.parametrize("event", [_device_back, _link_ended, _pull_ended])
def test_an_event_names_a_task_with_open_todos_before_a_close_would_be_due(
    ops: Ops, event: Callable[[Ops, str, str], None]
) -> None:
    """The pass looks at a task by itself until seven minutes after its turn end, a close is due after 15. Red before:
    an event in between named no task, so only the hourly look woke the one with open to-dos. The one without waits for
    its close, which looks at it by itself."""
    repo = _repo(ops)
    settled = [_settled(ops, count, repo=repo)[:2] for count in (0, 1)]
    now = ops.hub.clock()
    for task, session in settled:
        ops.desk.execute(
            "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
            " VALUES (%s, %s, 1, %s, %s, %s, 'pushed', %s, %s, %s)",
            *(str(uuid7()), ops.desk.wg, OTHER, task, session, "A" * 379, now, now),
        )
    _wait(ops, GRACE + delivered.RECENT.total_seconds() + 60)
    _restart()
    with prompted(ops.hub.app.state.hub):
        event(ops, *settled[1])
    assert looks.TODOS._tasks == {UUID(settled[1][0])}
    assert looks.CLOSES._tasks == set()


def test_a_failing_task_does_not_stop_the_pass(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    repo = _repo(ops)
    failing, other = sorted(_settled(ops, repo=repo)[0] for _ in range(2))
    _wait(ops)
    step = todos.step

    def broken(connection: Any, task_id: UUID, *args: Any, **options: Any) -> Any:
        if str(task_id) == failing:
            raise RuntimeError("a defect of one task")
        return step(connection, task_id, *args, **options)

    monkeypatch.setattr(todos, "step", broken)
    assert _sweep(ops) == 1
    assert (_rows(ops, failing), len(_rows(ops, other))) == ([], 1)
    assert f"supervision.todos task={failing} failed" in caplog.messages
