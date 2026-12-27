"""U-HUB-workflows (ADR-906 section 1, work package WM-02): a task whose move waits for the job ends where a move in one
go had taken it, whatever changes of the configuration come before the job (`agent_hub.workflows.store.final_status`).

- The three cases of the review: a chain of archives, a topic given another workflow twice, and an archive of a
  status of a workflow a topic has just left - the request moves no task (inventory V-PR2190-b) and a step of the job
  one (`BATCH = 1`), so every task waits for the job.
- A seeded property test: random sequences of saves of workflows (archives with successors, archives taken back),
  changes of a topic's workflow with mappings, status changes of tasks and steps of the job, compared after every
  operation with a model that makes every move at once.
- A request that takes back the archive of a status whose tasks still wait is refused (`409 conflict`, `moving`).
- A step of the job never moves by a change of the configuration that runs: it gives the move back while the change
  holds the topic's configuration rows, and the next step moves by the configuration that change left.
- The guards of the review's mutation report: an archived transition between two live statuses allows no move; a
  request moves no task over all the statuses it archives or maps; a status change is timed with the hub's clock.
"""

from __future__ import annotations

import itertools
import threading
from random import Random
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.boards import view
from agent_hub.workflows import moves, store
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import Desk
from tests.platform.hub.workflows.support import (
    UNANNOUNCED,
    Flow,
    assign,
    audited,
    capture,
    fields,
    move,
    refusal,
    status,
    stored,
    topic,
)

Json = dict[str, Any]


def _context(desk: Desk) -> Any:
    return SimpleNamespace(pool=desk.hub.pool, clock=desk.hub.clock)


def _drain(desk: Desk) -> int:
    """Run the job until no move runs; the number of passes."""
    passes = 0
    while desk.rows("SELECT 1 FROM hub.topic_move WHERE state = 'running'"):
        moves.run(_context(desk))
        passes += 1
        assert passes < 1000
    return passes


def _flow(desk: Desk, count: int) -> tuple[Flow, list[str]]:
    """A workflow with `count` own statuses of `inProgress`, each reachable from every status."""
    own = [new_id() for _ in range(count)]
    flow = Flow(desk, statuses=[status(found, "inProgress") for found in own])
    flow.transitions = [move(new_id(), None, found) for found in own]
    return flow.saved(), own


def _reload(flow: Flow) -> None:
    """The body of the next save as the workflow is stored: every status and transition as read (a client sends
    back what it read), archived ones marked."""
    read = flow.read()
    flow.version = read["version"]
    flow.statuses = [
        {
            "status_id": row["status_id"],
            "category": row["category"],
            "category_default": row["category_default"],
            **({"archived": True} if row["archived_at"] is not None else {}),
        }
        for row in read["statuses"]
    ]
    flow.transitions = [
        {
            "transition_id": row["transition_id"],
            "from_status_id": row["from_status_id"],
            "to_status_id": row["to_status_id"],
            "conditions": row["conditions"],
            **({"archived": True} if row["archived_at"] is not None else {}),
        }
        for row in read["transitions"]
    ]


def _archive(flow: Flow, gone: str, successor: str | None) -> Any:
    _reload(flow)
    for row in flow.statuses:
        if row["status_id"] == gone:
            row["archived"] = True
            if successor is not None:
                row["move_to"] = successor
    return flow.put()


def _tasks(desk: Desk, subject: str, status_id: str, count: int) -> list[str]:
    found = [capture(desk) for _ in range(count)]
    for task in found:
        assert fields(desk, task, {"topic_id": subject, "status_id": status_id}).status_code == 200
    return found


def _held(desk: Desk, tasks: list[str]) -> list[str | None]:
    return [stored(desk, task)[1] for task in tasks]


@pytest.fixture
def one(monkeypatch: pytest.MonkeyPatch) -> None:
    """A step of the job moves one task, a pass makes one step (a request moves none)."""
    monkeypatch.setattr(moves, "BATCH", 1)
    monkeypatch.setattr(moves, "PASS_STEPS", 1)


# --------------------------------------------------------------------------------------------- the review's cases


def test_a_chain_of_archives_ends_at_the_last_successor(desk: Desk, one: None) -> None:
    flow, (a, b, c) = _flow(desk, 3)
    subject = topic(desk)
    assert assign(desk, subject, flow.id).status_code == 200
    tasks = _tasks(desk, subject, a, 3)
    assert _archive(flow, a, b).status_code == 200
    assert _held(desk, tasks) == [a, a, a]
    moves.run(_context(desk))
    assert sorted(_held(desk, tasks), key=str) == sorted([a, a, b], key=str)
    assert _archive(flow, b, c).status_code == 200
    # the archive of B takes over what pointed to B: the successor of A is C now
    assert desk.rows("SELECT move_to FROM hub.workflow_status WHERE id = %s", a) == [(UUID(c),)]
    _drain(desk)
    assert _held(desk, tasks) == [c, c, c]


def test_a_topic_given_another_workflow_twice_ends_where_both_mappings_lead(desk: Desk, one: None) -> None:
    first, (s1,) = _flow(desk, 1)
    second, (s2,) = _flow(desk, 1)
    third, (s3,) = _flow(desk, 1)
    subject = topic(desk)
    assert assign(desk, subject, first.id).status_code == 200
    tasks = _tasks(desk, subject, s1, 3)
    assert assign(desk, subject, second.id, {s1: s2}).status_code == 200
    # the second change cannot name the statuses of the first workflow; the stored mapping carries them forward
    assert assign(desk, subject, third.id, {s2: s3}).status_code == 200
    (mapping,) = desk.rows("SELECT mapping FROM hub.topic_workflow WHERE topic_id = %s", subject)[0]
    assert mapping[s1] == s3
    _drain(desk)
    assert _held(desk, tasks) == [s3, s3, s3]


def test_the_answer_for_many_statuses_carries_the_topics_mapping_once(desk: Desk, one: None) -> None:
    """The stored mapping names every status of the topic's changes so far: with each status of the answer, a change
    of the topic's workflow took over 100 ms after 15 to 20 changes (`store.final_statuses`, V-PR2190-b)."""
    flows = [_flow(desk, 2) for _ in range(4)]
    subject = topic(desk)
    assert assign(desk, subject, flows[0][0].id).status_code == 200
    _tasks(desk, subject, flows[0][1][0], 1)
    for (_old, sources), (new, targets) in itertools.pairwise(flows):
        assert assign(desk, subject, new.id, dict(zip(sources, targets, strict=True))).status_code == 200
    known = [UUID(found) for _flow_, own in flows for found in own]
    answers: list[list[Any]] = []

    def execute(*args: Any) -> Any:
        rows = connection.execute(*args).fetchall()
        answers.append(rows)
        return SimpleNamespace(fetchall=lambda: rows)

    with desk.hub.pool.connection() as connection:
        found = store.final_statuses(cast(Any, SimpleNamespace(execute=execute)), UUID(desk.org), UUID(subject), known)
    last = [UUID(status_id) for status_id in flows[-1][1]]
    assert found == dict(zip(known, last * len(flows), strict=True))
    (rows,) = answers
    assert len(rows) == len(known)
    assert sum(isinstance(value, dict) for row in rows for value in row) == 1


def test_an_archive_of_a_workflow_a_topic_has_left_leaves_its_waiting_tasks_to_the_topic(desk: Desk, one: None) -> None:
    first, (s1,) = _flow(desk, 1)
    second, (s2,) = _flow(desk, 1)
    subject, other = topic(desk), topic(desk)
    for found in (subject, other):
        assert assign(desk, found, first.id).status_code == 200
    tasks = _tasks(desk, subject, s1, 3)
    assert assign(desk, subject, second.id, {s1: s2}).status_code == 200
    # S1 goes in the first workflow, which the other topic still uses: the tasks of the topic that left it stay
    # with the topic's mapping
    assert _archive(first, s1, None).status_code == 200
    before = len(audited(desk, "task.fields"))
    _drain(desk)
    assert _held(desk, tasks) == [s2, s2, s2]
    # the job moved them as tasks of a topic given another workflow, not as tasks of the archived status
    causes = {row[3]["cause"] for row in audited(desk, "task.fields")[before:] if row[2] in tasks}
    assert causes == {"workflow_change"}


def test_the_moves_of_a_waiting_task_are_answered_from_its_final_status(desk: Desk, one: None) -> None:
    first, (s1,) = _flow(desk, 1)
    second, (s2, s3) = _flow(desk, 2)
    subject = topic(desk)
    assert assign(desk, subject, first.id).status_code == 200
    tasks = _tasks(desk, subject, s1, 2)
    assert assign(desk, subject, second.id, {s1: s2}).status_code == 200
    # the request moved no task: both wait for the job
    assert [stored(desk, task)[1] for task in tasks] == [s1, s1]
    waiting = tasks[0]
    read = desk.scene.reader.browser.get(f"/v1/tasks/{waiting}/transitions").json()
    assert (read["workflow_id"], read["status_id"]) == (second.id, s2)
    assert [row["to_status_id"] for row in read["transitions"]] == [s3]
    # a status change of the waiting task starts from there
    assert fields(desk, waiting, {"status_id": s3}).status_code == 200
    assert stored(desk, waiting)[1] == s3


def test_taking_back_an_archive_waits_for_the_tasks_of_the_status(desk: Desk, one: None) -> None:
    """A status whose tasks still wait for their move is not taken back: back, they would stay where a move in one go
    had taken them away from. `409 conflict` with `moving` until the job has moved them."""
    flow, (a, b) = _flow(desk, 2)
    subject = topic(desk)
    assert assign(desk, subject, flow.id).status_code == 200
    tasks = _tasks(desk, subject, a, 3)
    assert _archive(flow, a, b).status_code == 200
    _reload(flow)
    for row in flow.statuses:
        if row["status_id"] == a:
            row.pop("archived")
    assert refusal(flow.put()) == (409, "conflict", {"reason": "moving"})
    _drain(desk)
    assert flow.put().status_code == 200
    assert _held(desk, tasks) == [b, b, b]


def test_a_status_that_stays_archived_is_sent_back_with_its_successor(desk: Desk) -> None:
    flow, (a, b, c) = _flow(desk, 3)
    assert _archive(flow, a, b).status_code == 200
    _reload(flow)
    for row in flow.statuses:
        if row["status_id"] == a:
            row["move_to"] = b
    assert flow.put().status_code == 200
    # another successor of a status that is archived already is refused
    _reload(flow)
    index = next(index for index, row in enumerate(flow.statuses) if row["status_id"] == a)
    flow.statuses[index]["move_to"] = c
    assert refusal(flow.put())[:3] == (400, "request_invalid", {"pointers": [f"/statuses/{index}/move_to"]})


# --------------------------------------------------------------------------------------------- the property test


class _Model:
    """Every move at once: per task the status it stands in, per topic its workflow."""

    def __init__(self) -> None:
        self.task: dict[str, str | None] = {}
        self.topic_of: dict[str, str] = {}
        self.workflow_of_topic: dict[str, str | None] = {}

    def archive(self, workflow: str, gone: str, successor: str | None) -> None:
        for task, held in self.task.items():
            if held == gone and self.workflow_of_topic[self.topic_of[task]] == workflow:
                self.task[task] = successor

    def switch(self, subject: str, workflow: str | None, mapping: dict[str, str | None]) -> None:
        self.workflow_of_topic[subject] = workflow
        for task, held in self.task.items():
            if self.topic_of[task] == subject:
                self.task[task] = None if held is None else mapping.get(held)


@pytest.mark.parametrize("seed", range(8))
def test_every_sequence_ends_where_a_move_in_one_go_ends(desk: Desk, one: None, seed: int) -> None:  # noqa: PLR0912, PLR0915
    """Random sequences of saves (archives with successors, archives taken back), changes of a topic's workflow with
    mappings, status changes of tasks and single steps of the job. After every operation each task's final status
    (`store.final_status`) is the model's; at the end the job has moved every task there."""
    random = Random(906_0200 + seed)
    flows = [_flow(desk, 3) for _ in range(3)]
    live: dict[str, set[str]] = {flow.id: set(own) for flow, own in flows}
    by_id = {flow.id: flow for flow, _own in flows}
    model = _Model()
    subjects = [topic(desk) for _ in range(2)]
    for index, subject in enumerate(subjects):
        flow, own = flows[index]
        assert assign(desk, subject, flow.id).status_code == 200
        model.workflow_of_topic[subject] = flow.id
        for held in own[:2]:
            for task in _tasks(desk, subject, held, 2):
                model.task[task] = held
                model.topic_of[task] = subject
    for _step in range(30):
        action = random.choice(("archive", "archive", "back", "switch", "switch", "move", "job", "job"))
        if action == "archive":
            workflow = random.choice(list(by_id))
            if len(live[workflow]) < 1:
                continue
            gone = random.choice(sorted(live[workflow]))
            rest = sorted(live[workflow] - {gone})
            successor = random.choice([None, *rest])
            assert _archive(by_id[workflow], gone, successor).status_code == 200
            live[workflow].discard(gone)
            model.archive(workflow, gone, successor)
        elif action == "back":
            workflow = random.choice(list(by_id))
            flow = by_id[workflow]
            _reload(flow)
            archived = [row for row in flow.statuses if row.get("archived") and not row["category_default"]]
            if not archived:
                continue
            row = random.choice(archived)
            row.pop("archived")
            flow.transitions.append(move(new_id(), None, row["status_id"]))
            answer = flow.put()
            if answer.status_code == 200:
                live[workflow].add(row["status_id"])
            else:
                assert refusal(answer) == (409, "conflict", {"reason": "moving"})
        elif action == "switch":
            subject = random.choice(subjects)
            before = model.workflow_of_topic[subject]
            chosen = random.choice([None, *(found for found in by_id if found != before)])
            mapping: dict[str, str | None] = {}
            if before is not None and chosen is not None:
                for source in sorted(live[before]):
                    if random.random() < 0.7:
                        mapping[source] = random.choice([None, *sorted(live[chosen])])
            sent = {source: target for source, target in mapping.items() if target is not None}
            answer = assign(desk, subject, chosen, sent)
            if answer.status_code == 200:
                model.switch(subject, chosen, mapping)
            else:
                # back to a workflow some of the topic's tasks still wait to leave
                assert refusal(answer) == (409, "conflict", {"reason": "moving"})
        elif action == "move":
            task = random.choice(sorted(model.task))
            used = model.workflow_of_topic[model.topic_of[task]]
            if used is None or not live[used]:
                continue
            target = random.choice(sorted(live[used]))
            answer = fields(desk, task, {"status_id": target})
            assert answer.status_code == 200, answer.text
            model.task[task] = target
        else:
            moves.run(_context(desk))
        with desk.hub.pool.connection() as connection:
            for task, wanted in model.task.items():
                subject_id, held = desk.rows("SELECT topic_id, status_id FROM hub.task WHERE id = %s", task)[0]
                found = store.final_status(connection, UUID(desk.org), subject_id, held)
                assert (None if found is None else str(found)) == wanted, (seed, _step, action, task)
            # the board's status of every task (the map `m` of `agent_hub.boards.view`) is the function's
            for subject in subjects:
                # and the answer for many statuses in one statement is the one per status
                place, known = (UUID(desk.org), UUID(subject)), [UUID(found) for _flow_, own in flows for found in own]
                each = {found: store.final_status(connection, *place, found) for found in known}
                assert store.final_statuses(connection, *place, known) == each, (seed, _step, action)
                keyed = connection.execute(
                    f"WITH {view.MAP_CTE} SELECT t.id, hub.board_status_key(t.topic_id, t.status_id, t.status),"
                    f" {view.STATUS_KEY} FROM hub.task t LEFT JOIN m ON m.status_id = t.status_id"
                    " WHERE t.topic_id = %s",
                    (subject, desk.org, subject),
                ).fetchall()
                assert keyed, (seed, _step, action)
                assert all(old == new for _task, old, new in keyed), (seed, _step, action, keyed)
            # a task holds a gone status only while a move of its topic that names it runs (inventory V-PR2190-b)
            assert connection.execute(UNANNOUNCED, (desk.org,)).fetchall() == [], (seed, _step, action)
    _drain(desk)
    for task, wanted in model.task.items():
        assert stored(desk, task)[1] == wanted
        assert stored(desk, task)[0] == "inProgress"


# ------------------------------------------------------------------------------------------------------ concurrency


def _job_beside_a_change(desk: Desk, flow: Flow, write: Any) -> list[int]:
    """One pass of the job while a change of `flow` runs - the organization's lock of the configuration and the
    workflow's row `FOR UPDATE`, as `store.put_workflow` takes them first, and what `write` writes under them -: the
    pass must end while the change still holds them. The counts of the pass."""
    moved: list[int] = []
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (store.CONFIG_LOCK, desk.org))
        connection.execute("SELECT 1 FROM hub.workflow WHERE id = %s FOR UPDATE", (flow.id,))
        write(connection)
        worker = threading.Thread(target=lambda: moved.append(moves.run(_context(desk))))
        worker.start()
        worker.join(timeout=10.0)
        finished = not worker.is_alive()
    worker.join(timeout=10.0)
    assert finished, "the step waited for the change of the configuration"
    return moved


def test_a_step_of_the_job_never_moves_by_a_change_of_the_configuration_that_runs(desk: Desk, one: None) -> None:
    """A step holds the configuration it reads - the topic's row of `hub.topic_workflow` and its workflow's row, `FOR
    SHARE NOWAIT`, the rows every change of where its tasks go holds `FOR UPDATE` -, so it never moves by a
    configuration a request is still changing: while the change holds the workflow's row the step gives the move back
    for later (`busy`, no failure, without waiting - and never the organization's lock, which every configuration
    request of the organization takes), and the next step moves by the committed change."""
    flow, (a, b, c) = _flow(desk, 3)
    subject = topic(desk)
    assert assign(desk, subject, flow.id).status_code == 200
    tasks = _tasks(desk, subject, a, 2)
    assert _archive(flow, a, b).status_code == 200

    def write(connection: Any) -> None:
        # what a change of the configuration writes while it holds the row: B goes to C
        connection.execute("UPDATE hub.workflow_status SET move_to = %s WHERE id = %s", (c, a))

    assert _job_beside_a_change(desk, flow, write) == [0]
    assert _held(desk, tasks) == [a, a]
    assert desk.rows("SELECT state, attempts FROM hub.topic_move WHERE topic_id = %s", subject) == [("running", 0)]
    desk.hub.clock.advance(moves.BUSY_SECONDS)
    assert moves.run(_context(desk)) == 1
    assert sorted(_held(desk, tasks), key=str) == sorted([a, c], key=str)


def test_a_step_moves_nothing_where_the_change_it_gave_way_to_left_nothing_to_do(desk: Desk, one: None) -> None:
    """The step found its move before the change; the change took the archive back (written here as such a change
    writes it while it holds the workflow's row): the step gave way, and the next one finds the tasks in their final
    status and moves none of them."""
    flow, (a, b) = _flow(desk, 2)
    subject = topic(desk)
    assert assign(desk, subject, flow.id).status_code == 200
    tasks = _tasks(desk, subject, a, 2)
    assert _archive(flow, a, b).status_code == 200

    def write(connection: Any) -> None:
        connection.execute(
            "UPDATE hub.workflow_status SET archived_at = NULL, archived_by = NULL, move_to = NULL WHERE id = %s", (a,)
        )

    assert _job_beside_a_change(desk, flow, write) == [0]
    desk.hub.clock.advance(moves.BUSY_SECONDS)
    assert moves.run(_context(desk)) == 0
    assert _held(desk, tasks) == [a, a]
    # the status is a live one again: the move found nothing to do and ended
    assert desk.rows("SELECT state, statuses FROM hub.topic_move WHERE topic_id = %s", subject) == [("done", [])]


# --------------------------------------------------------------------------------------- the guards of the review


def test_an_archived_transition_between_two_live_statuses_allows_no_move(desk: Desk) -> None:
    flow, (a, b) = _flow(desk, 2)
    subject = topic(desk)
    edge = new_id()
    flow.transitions.append(move(edge, a, b))
    flow.saved()
    assert assign(desk, subject, flow.id).status_code == 200
    (task,) = _tasks(desk, subject, a, 1)
    _reload(flow)
    for row in flow.transitions:
        if row["to_status_id"] == b:
            row["archived"] = True
    assert flow.put().status_code == 200
    assert refusal(fields(desk, task, {"status_id": b})) == (409, "conflict", {"reason": "transition"})
    _reload(flow)
    flow.transitions.append(move(new_id(), a, b))
    assert flow.put().status_code == 200
    assert fields(desk, task, {"status_id": b}).status_code == 200


def test_a_request_moves_no_task_over_every_status(desk: Desk) -> None:
    flow, (a, b, c) = _flow(desk, 3)
    subject = topic(desk)
    assert assign(desk, subject, flow.id).status_code == 200
    tasks = _tasks(desk, subject, a, 2) + _tasks(desk, subject, b, 2)
    _reload(flow)
    for row in flow.statuses:
        if row["status_id"] in (a, b):
            row["archived"], row["move_to"] = True, c
    assert flow.put().status_code == 200
    assert _held(desk, tasks) == [a, a, b, b]
    _drain(desk)
    assert _held(desk, tasks) == [c] * 4
    # the same for a change of the topic's workflow with two statuses held
    old, (x, y) = _flow(desk, 2)
    new, (p, q) = _flow(desk, 2)
    second = topic(desk)
    assert assign(desk, second, old.id).status_code == 200
    held = _tasks(desk, second, x, 2) + _tasks(desk, second, y, 2)
    assert assign(desk, second, new.id, {x: p, y: q}).status_code == 200
    assert _held(desk, held) == [x, x, y, y]
    _drain(desk)
    assert _held(desk, held) == [p, p, q, q]


def test_a_topic_goes_back_to_a_workflow_only_when_no_task_waits_to_leave_it(desk: Desk, one: None) -> None:
    first, (s1,) = _flow(desk, 1)
    second, (s2,) = _flow(desk, 1)
    subject = topic(desk)
    assert assign(desk, subject, first.id).status_code == 200
    tasks = _tasks(desk, subject, s1, 2)
    assert assign(desk, subject, second.id, {s1: s2}).status_code == 200
    assert refusal(assign(desk, subject, first.id)) == (409, "conflict", {"reason": "moving"})
    _drain(desk)
    assert assign(desk, subject, first.id).status_code == 200
    _drain(desk)
    assert _held(desk, tasks) == [None, None]


def test_a_status_change_is_timed_with_the_hubs_clock(desk: Desk) -> None:
    task = capture(desk)
    desk.hub.clock.advance(3600)
    assert fields(desk, task, {"status": "inProgress"}).status_code == 200
    ((changed,),) = desk.rows("SELECT status_at FROM hub.task WHERE id = %s", task)
    assert changed == desk.hub.clock()
