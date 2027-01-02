"""U-HUB-operations: `task.capture` and its read (ADR-2778) - who repairs an ignored entry of a core repository's lists.
The accepted registration assigns the entry to exactly one target: a task it captures, unassigned, for the owner of the
asking task in that task's workgroup, or an open task or pull request of that workgroup it names. While the target is
open - also for a registration of the same moment, or of another task - the answer names it, no task is captured and
nothing is assigned; a closed task or a merged pull request gives way to the next one.
`GET /v1/orgs/{org}/repairs/{owner}/{name}` answers the open assignments to a member of the organization."""

from __future__ import annotations

import threading
import time
from typing import Any

import psycopg
import pytest

from agent_hub.audit.chain import AUDIT_LOCK
from agent_hub.boards import rank
from agent_hub.sessions import compaction
from agent_hub.tasks import repairs, requests
from tests.platform.hub.conftest import switched_off
from tests.platform.hub.events.support import Json
from tests.platform.hub.lock_waits import until_waiting
from tests.platform.hub.operations.support import NOT_CONTRACT, Ops
from tests.platform.hub.operations.test_task_todos import NUMBER, REPO, _ours, _overview_only, _repo
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.test_tickets import _second_wg

TYPE = "task.capture"
RUN = "hub/tasks"
PULL = {"kind": "pull", "repo": REPO, "number": NUMBER}
NOT_FOUND = {"state": "rejected", "error_code": "not_found"}
INVALID = {"state": "rejected", "error_code": "params_invalid"}


@pytest.fixture
def repo(ops: Ops) -> str:
    """The listed core repository `REPO` with the open pull request `NUMBER`."""
    return _repo(ops)


def _task(task: str | None) -> Json:
    return {"kind": "task", "task_id": task}


def _body(ops: Ops, session: str, entry: str = RUN, **target: Any) -> tuple[Json, str]:
    """A registration for the entry with the target it names, else with a new task, and that task's ID."""
    body, task = ops.request(session, TYPE), new_id()
    if not target:
        target = {"new": {"task_id": task, "meta_event": ops.scene.wg_event(ops.device, "task.meta", task=task)}}
    body["task_capture"] = {"repo": REPO, "list": "test-results", "entry": entry} | target
    return body, task


def _capture(ops: Ops, session: str, entry: str = RUN, **target: Any) -> tuple[Json, str, Json]:
    body, task = _body(ops, session, entry, **target)
    response = ops.register(body)
    assert response.status_code == 200, response.text
    return body, task, dict(response.json())


def _accepted(target: Json, **more: Any) -> Json:
    return {"state": "accepted", "capture": {"target": target, **more}}


def _child(ops: Ops, session: str) -> str:
    child = new_id()
    ops.desk.execute(
        "INSERT INTO hub.session (id, task_id, org_id, wg_id, owner_id, device_id, parent_session_id, depth, state,"
        " created_at) SELECT %s::uuid, task_id, org_id, wg_id, owner_id, device_id, id, 1, 'working', now()"
        " FROM hub.session WHERE id = %s",
        child,
        session,
    )
    ops.scene.sessions[child] = ops.scene.sessions[session]
    return child


def _close(ops: Ops, task: str) -> None:
    done = ops.scene.writer.browser.put(f"/v1/tasks/{task}/fields", json={"status": "completed"})
    assert done.status_code == 200, done.text


def _pull_state(ops: Ops, state: str) -> None:
    """What the background read of GitHub writes when the pull request is merged or closed."""
    ops.desk.execute("UPDATE hub.core_pull SET state = %s WHERE number = %s", state, NUMBER)


def _exists(ops: Ops, task: str) -> bool:
    return bool(ops.desk.rows("SELECT 1 FROM hub.task WHERE id = %s", task))


def _rows(ops: Ops) -> list[tuple[Any, ...]]:
    found = ops.desk.rows(
        "SELECT list, entry, task_id::text, number, asking_task_id::text FROM hub.entry_repair ORDER BY list, entry"
    )
    return [tuple(row) for row in found]


def _assigned(ops: Ops, repo: str, entry: str, task: str, asking: str | None = None) -> None:
    """A row of `hub.entry_repair` of an earlier operation."""
    ops.desk.execute(
        "INSERT INTO hub.entry_repair (org_id, repo_id, list, entry, task_id, asking_task_id, operation_id,"
        " assigned_at) VALUES (%s, %s, 'test-results', %s, %s, %s, %s, now())",
        ops.desk.org,
        repo,
        entry,
        task,
        asking or task,
        new_id(),
    )


def _read(ops: Ops, repo: str = REPO, *, status: int = 200, **params: str) -> Json:
    response = ops.scene.writer.browser.get(f"/v1/orgs/{ops.desk.org}/repairs/{repo}", params=params)
    assert response.status_code == status, response.text
    return dict(response.json())


def _listed(ops: Ops) -> dict[str, Json]:
    return {row["entry"]: row["target"] for row in _read(ops)["repairs"]}


# --------------------------------------------------------------------------------------------------- the assignment


@pytest.mark.parametrize("subagent", [False, True])
def test_a_session_captures_the_task_of_an_entry(ops: Ops, repo: str, subagent: bool) -> None:
    """The task belongs to the owner of the asking task, in its workgroup, without an assignee; the audit names the
    session on behalf of the owner. A subagent may ask as well: nobody is asked or told."""
    asking, session = ops.session()
    if subagent:
        session = _child(ops, session)
    body, task, answer = _capture(ops, session)
    assert answer == _accepted(_task(task))
    owner = ops.scene.writer.id
    assert ops.desk.rows(
        "SELECT owner_id::text, wg_id::text, assignee_id, status, state, urgency, handling,"
        " request_operation_id::text FROM hub.task WHERE id = %s",
        task,
    ) == [(owner, ops.scene.wg, None, "todo", "idle", "normal", "todo", body["operation_id"])]
    assert ops.desk.rows(
        "SELECT actor_kind, actor_id::text, on_behalf_of::text, detail FROM hub.audit"
        " WHERE action = 'task.create' AND task_id = %s",
        task,
    ) == [
        (
            "subagent" if subagent else "main_agent",
            session,
            owner,
            {"origin": "device", "captured": True, "urgency": "normal", "assignee_id": None, "topic_id": None},
        )
    ]
    assert _rows(ops) == [("test-results", RUN, task, None, asking)]
    assert ops.desk.rows("SELECT repo_id::text, org_id::text FROM hub.entry_repair") == [(repo, ops.desk.org)]


def test_a_captured_task_keeps_what_applies_of_the_earlier_compaction(
    ops: Ops, repo: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stored with the task (ADR-5798, `compaction_kept`), here for a model whose window is below the threshold."""
    _asking, session = ops.session()
    monkeypatch.setattr(compaction, "window_of", lambda _catalog, _model: 200_000)
    _body_sent, task, _answer = _capture(ops, session)
    kept = {"chosen": True, "early": False, "tokens": None, "reason": "window"}
    assert ops.desk.rows("SELECT compaction FROM hub.task WHERE id = %s", task) == [(kept,)]


def test_an_existing_task_or_pull_request_is_assigned(ops: Ops, repo: str) -> None:
    """Nothing is captured: the row names the target the request names, a pull request by its number."""
    asking, session = ops.session()
    _ours(ops, repo, asking)
    named = ops.scene.new_task()
    tasks = ops.desk.rows("SELECT count(*) FROM hub.task")
    assert _capture(ops, session, "a", task_id=named)[2] == _accepted(_task(named))
    assert _capture(ops, session, "b", number=NUMBER)[2] == _accepted(PULL)
    assert _rows(ops) == [("test-results", "a", named, None, asking), ("test-results", "b", None, NUMBER, asking)]
    assert ops.desk.rows("SELECT count(*) FROM hub.task") == tasks


def test_while_its_target_is_open_every_request_answers_it(ops: Ops, repo: str) -> None:
    """Also of another task, and whatever target it names, an unknown one too; a repetition answers the same. The other
    list and another entry are entries of their own, the repository's case is not."""
    first_task, first = ops.session()
    _other_task, second = ops.session()
    body, task, _answer = _capture(ops, first)
    again, other, answer = _capture(ops, second)
    assert answer == _accepted(_task(task), existing=True)
    assert _capture(ops, second, task_id=new_id())[2] == answer
    assert _capture(ops, second, number=NUMBER)[2] == answer
    assert not _exists(ops, other)
    assert _rows(ops) == [("test-results", RUN, task, None, first_task)]
    assert ops.register(body).json() == _accepted(_task(task)) | {"replayed": True}
    assert ops.register(again).json() == answer | {"replayed": True}
    upper, _new = _body(ops, second)
    upper["task_capture"]["repo"] = "Example-Org/Example-Repo"
    assert ops.register(upper).json() == answer
    listed, theirs = _body(ops, first)
    listed["task_capture"]["list"] = "response-times"
    assert ops.register(listed).json() == _accepted(_task(theirs))
    _sent, third, answer = _capture(ops, first, "hub/agents")
    assert answer == _accepted(_task(third))


def test_two_requests_at_the_same_moment_make_one_assignment(ops: Ops, repo: str) -> None:
    """Both registrations wait for the audit lock, under which the entry is read and assigned."""
    sent = [_body(ops, ops.session()[1]) for _ in range(2)]
    answers: list[Json] = []
    threads = [
        threading.Thread(target=lambda body=body: answers.append(dict(ops.register(body).json()))) for body, _ in sent
    ]
    with ops.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        for thread in threads:
            thread.start()
        until_waiting(ops.hub.pool, 2, what="both registrations")
    for thread in threads:
        thread.join(30)
    captured = [task for _, task in sent if _exists(ops, task)]
    assert len(captured) == 1
    assert sorted(answers, key=lambda answer: len(answer["capture"])) == [
        _accepted(_task(captured[0])),
        _accepted(_task(captured[0]), existing=True),
    ]
    assert len(_rows(ops)) == 1


def test_a_closed_task_gives_way_to_the_next_target(ops: Ops, repo: str) -> None:
    """The row is taken over and keeps the target before it in the history (E-66). The repetition of a request answered
    with the closed task names the entry's target of now; the one that captured it still names its own."""
    _asking, session = ops.session()
    captured, first, _answer = _capture(ops, session)
    repeated = _capture(ops, session)[0]
    _close(ops, first)
    assert _listed(ops) == {}
    _sent, second, answer = _capture(ops, session)
    assert answer == _accepted(_task(second))
    assert _listed(ops) == {RUN: _task(second)}
    assert ops.register(repeated).json()["capture"] == {"target": _task(second), "existing": True}
    assert ops.register(captured).json()["capture"] == {"target": _task(first)}
    kept = ops.desk.rows("SELECT old_values->>'task_id' FROM hub.row_history WHERE table_name = 'entry_repair'")
    assert kept == [(first,)]


@pytest.mark.parametrize("state", ["merged", "closed"])
def test_a_merged_or_closed_pull_request_gives_way(ops: Ops, repo: str, state: str) -> None:
    asking, session = ops.session()
    _ours(ops, repo, asking)
    assigned = _capture(ops, session, number=NUMBER)[0]
    assert _listed(ops) == {RUN: PULL}
    _pull_state(ops, state)
    assert _listed(ops) == {}
    assert ops.register(assigned).json()["capture"] == {"target": PULL}
    assert _capture(ops, session, number=NUMBER)[2] == NOT_FOUND  # and it cannot be named again
    _sent, task, answer = _capture(ops, session)
    assert answer == _accepted(_task(task))


def test_a_target_the_owner_may_not_read_is_answered_without_its_id(ops: Ops, repo: str) -> None:
    """The entry's assignment holds for the whole organization: a task of a workgroup the task's owner does not read
    is answered as one, without its ID, and so it is listed; nothing is captured."""
    _asking, session = ops.session()
    _assigned(ops, repo, RUN, ops.scene.new_task(wg=new_id()))
    _sent, task, answer = _capture(ops, session)
    assert answer == _accepted(_task(None), existing=True)
    assert not _exists(ops, task)
    assert _listed(ops) == {RUN: _task(None)}


def test_a_target_of_another_workgroup_the_owner_reads_is_named(ops: Ops, repo: str) -> None:
    """The answer and its repetition name the task; a member who does not read its workgroup gets no ID."""
    _asking, session = ops.session()
    theirs = ops.scene.new_task(wg=_second_wg(ops.desk, ops.scene.writer))
    _assigned(ops, repo, RUN, theirs)
    body, _new, answer = _capture(ops, session)
    assert answer == _accepted(_task(theirs), existing=True)
    assert ops.register(body).json() == answer | {"replayed": True}
    assert _listed(ops) == {RUN: _task(theirs)}
    seen = ops.scene.reader.browser.get(f"/v1/orgs/{ops.desk.org}/repairs/{REPO}")
    assert [row["target"] for row in seen.json()["repairs"]] == [_task(None)]


@pytest.mark.parametrize("target", [{"task_id": new_id()}, {"number": NUMBER + 1}])
def test_a_target_that_closes_during_the_registration_gives_way_only_to_the_next(
    ops: Ops, repo: str, monkeypatch: pytest.MonkeyPatch, target: Json
) -> None:
    """The background read of GitHub takes no audit lock, so the entry's pull request may close between the checks and
    the assignment. The checks passed because it was open and never looked at the target this request names: the answer
    is the pull request they found, and only the next request is judged as one for an entry without a target."""
    asking, session = ops.session()
    _ours(ops, repo, asking)
    _capture(ops, session, number=NUMBER)
    checked = repairs.refusal

    def then_merged(*args: Any) -> tuple[str, str] | None:
        found = checked(*args)
        _pull_state(ops, "merged")
        return found

    monkeypatch.setattr(repairs, "refusal", then_merged)
    assert _capture(ops, session, **target)[2] == _accepted(PULL, existing=True)
    assert _rows(ops) == [("test-results", RUN, None, NUMBER, asking)]
    assert _capture(ops, session, **target)[2] == NOT_FOUND


# ------------------------------------------------------------------------------------------------- the repetition


def test_a_repetition_is_answered_after_the_repository_left_the_list(ops: Ops, repo: str) -> None:
    """Nothing is decided again, so the answers stay: of the operation that captured the task, of the one that assigned
    a pull request and of the one that found it. Listed under another alias the repository is a new row without entries:
    the repetitions still find theirs, a new request assigns anew."""
    asking, session = ops.session()
    _ours(ops, repo, asking)
    sent = [
        _capture(ops, session, "a"),
        _capture(ops, session, "b", number=NUMBER),
        _capture(ops, session, "b"),
    ]
    ops.desk.execute("UPDATE hub.core_repo SET unlisted_at = %s WHERE id = %s", ops.hub.clock(), repo)
    assert _capture(ops, session, "b")[2] == NOT_FOUND
    for body, _task_id, answer in sent:
        assert ops.register(body).json() == answer | {"replayed": True}
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%s, %s, %s, %s)",
        new_id(),
        ops.desk.org,
        REPO,
        ops.hub.clock(),
    )
    _sent, task, answer = _capture(ops, session, "b")
    assert answer == _accepted(_task(task))
    assert ops.register(sent[1][0]).json() == _accepted(PULL) | {"replayed": True}


def test_a_repetition_names_the_target_of_the_listed_repository(ops: Ops, repo: str) -> None:
    """A repository listed again under an earlier alias gets its earlier row back (`agent_hub.pulls.sync`), whose
    assignment is older than the one made in between: a request and its repetition both name the older one."""
    _asking, session = ops.session()
    task = _capture(ops, session)[1]
    between = new_id()
    ops.desk.execute("UPDATE hub.core_repo SET unlisted_at = %s WHERE id = %s", ops.hub.clock(), repo)
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, unlisted_at) VALUES (%s, %s, %s, %s, %s)",
        between,
        ops.desk.org,
        REPO,
        ops.hub.clock(),
        ops.hub.clock(),
    )
    _assigned(ops, between, RUN, ops.scene.new_task())
    ops.desk.execute(
        "UPDATE hub.entry_repair SET assigned_at = (SELECT max(assigned_at) FROM hub.entry_repair)"
        " + interval '1 day' WHERE repo_id = %s",
        between,
    )
    ops.desk.execute("UPDATE hub.core_repo SET unlisted_at = NULL WHERE id = %s", repo)
    body, _new, answer = _capture(ops, session)
    assert answer == _accepted(_task(task), existing=True)
    assert ops.register(body).json() == answer | {"replayed": True}


def test_a_repetition_for_another_entry_is_a_conflict(ops: Ops, repo: str) -> None:
    """An operation that assigned an existing target is found by its entry; one that captured a task by its ID alone."""
    _asking, session = ops.session()
    named, _new, _answer = _capture(ops, session, "a", task_id=ops.scene.new_task())
    named["task_capture"]["entry"] = "b"
    response = ops.register(named)
    assert (response.status_code, response.json()["error"]) == (409, "id_conflict")
    captured, _task_id, answer = _capture(ops, session, "c")
    captured["task_capture"]["entry"] = "d"
    assert ops.register(captured).json() == answer | {"replayed": True}


# ----------------------------------------------------------------------------------------------------- the refusals


def test_only_an_open_target_of_the_own_workgroup_may_be_named(ops: Ops, repo: str) -> None:
    """A task or a pull request that is closed, unknown or of another workgroup, or a pull request no task is
    responsible for: one answer for all of them, and no row."""
    _asking, session = ops.session()
    closed, elsewhere = ops.scene.new_task(), ops.scene.new_task(wg=new_id())
    _close(ops, closed)
    for task in (closed, elsewhere, new_id()):
        assert _capture(ops, session, task_id=task)[2] == NOT_FOUND
    assert _capture(ops, session, number=NUMBER)[2] == NOT_FOUND  # nobody is responsible for it
    assert _capture(ops, session, number=NUMBER + 1)[2] == NOT_FOUND
    _ours(ops, repo, elsewhere)
    assert _capture(ops, session, number=NUMBER)[2] == NOT_FOUND
    assert _rows(ops) == []


def test_only_a_listed_and_coordinated_core_repository_has_entries(ops: Ops) -> None:
    _asking, session = ops.session()
    body, task, answer = _capture(ops, session)
    assert answer == NOT_FOUND
    assert ops.state(str(body["operation_id"])) == "rejected"
    assert _read(ops, status=404)["detail"] == {"reason": "repo"}
    _overview_only(ops, _repo(ops))
    assert _capture(ops, session)[2] == NOT_FOUND
    assert not _exists(ops, task)
    _read(ops, status=404)


def test_the_bound_of_open_assignments_of_one_task(ops: Ops, repo: str) -> None:
    """At the bound an entry whose target is open is still answered, a new one is denied; a closed task makes room."""
    asking, session = ops.session()
    task = _capture(ops, session)[1]
    for index in range(1, repairs.MAX_OPEN):
        _assigned(ops, repo, f"run {index}", ops.scene.new_task(), asking)
    assert _capture(ops, session)[2] == _accepted(_task(task), existing=True)
    body, refused, answer = _capture(ops, session, "one more")
    assert answer == {"state": "denied", "error_code": "limit_exceeded"}
    assert ops.state(str(body["operation_id"])) == "denied"
    assert not _exists(ops, refused)
    assert _capture(ops, ops.session()[1], "one more")[2]["state"] == "accepted"  # another task has its own bound
    _close(ops, task)
    assert _capture(ops, session, "two more")[2]["state"] == "accepted"


def test_the_bound_counts_among_the_newest_assignments(ops: Ops, repo: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """No row is deleted, so the count reads the newest `COUNTED` rows of the task alone: an open target before them no
    longer counts, one among them does."""
    asking, session = ops.session()
    monkeypatch.setattr(repairs, "MAX_OPEN", 1)
    monkeypatch.setattr(repairs, "COUNTED", 2)
    for age, entry in enumerate(("closed", "closed too", "open")):
        task = ops.scene.new_task()
        _assigned(ops, repo, entry, task, asking)
        ops.desk.execute(
            "UPDATE hub.entry_repair SET assigned_at = %s::timestamptz - make_interval(days => %s) WHERE entry = %s",
            ops.hub.clock(),
            age + 1,
            entry,
        )
        if entry != "open":
            _close(ops, task)
    assert _capture(ops, session, "new")[2]["state"] == "accepted"
    assert _capture(ops, session, "newer")[2] == {"state": "denied", "error_code": "limit_exceeded"}


def test_a_registration_names_its_entry_and_one_target(ops: Ops, repo: str) -> None:
    _asking, session = ops.session()
    assert ops.decide(session, TYPE)[1] == INVALID
    for target in ({"task_id": ops.scene.new_task(), "number": NUMBER}, {"number": None}):
        body, _task_id = _body(ops, session, **target)
        response = ops.register(body, extensions=NOT_CONTRACT)
        assert (response.status_code, response.json()) == (200, INVALID)
    assert _rows(ops) == []


@pytest.mark.parametrize("change", [{"type": "task.set_title"}, {"local_check": "rejected", "error_code": "timeout"}])
def test_the_field_belongs_to_a_checked_request_alone(ops: Ops, repo: str, change: Json) -> None:
    _asking, session = ops.session()
    body, task = _body(ops, session)
    response = ops.register(body | change, extensions=NOT_CONTRACT)
    assert (response.status_code, response.json()["detail"]) == (400, {"pointers": ["/task_capture"]})
    assert not _exists(ops, task)


def test_a_meta_event_of_another_task_is_refused(ops: Ops, repo: str) -> None:
    _asking, session = ops.session()
    meta = ops.scene.wg_event(ops.device, "task.meta", task=new_id())
    body, _task_id = _body(ops, session, new={"task_id": new_id(), "meta_event": meta})
    response = ops.register(body, extensions=NOT_CONTRACT)
    assert response.status_code == 400, response.text
    assert response.json()["detail"]["pointers"] == ["/task_capture/new/meta_event/header/task"]


def test_the_asking_task_is_booked_while_the_captured_one_is_open(ops: Ops, repo: str) -> None:
    """Nobody's answer comes back from such a task: the agent's `task.complete` books the asking task at the end of
    its turn, as if it had captured none. The device reports the end of the capture at once, since the hub did its work
    at the registration (`agent_runner.operations.executors.capture_answer`): only an operation that still runs holds
    the booking of its task (ADR-4581), and the captured task is none."""
    asking, session = ops.session()
    body, task, _captured = _capture(ops, session)
    ops.finish(body["operation_id"])
    done, _answer = ops.decide(session, "task.complete")
    ops.finish(done)
    ended = ops.outbox.transition(ops.outbox.position() + 1, session, "idle")
    assert all(status == "ok" for _seq, status, _error in ops.outbox.statuses(ended))
    states = dict(ops.desk.rows("SELECT id::text, state FROM hub.task WHERE id IN (%s, %s)", asking, task))
    assert states == {asking: "closed", task: "idle"}


# --------------------------------------------------------------------------------------------------------- the read


def test_a_member_reads_the_open_assignments_page_by_page(ops: Ops, repo: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """By list and entry; a page reads `PAGE` rows and answers the open ones, so it may hold fewer or none."""
    monkeypatch.setattr(repairs, "PAGE", 2)
    asking, session = ops.session()
    _ours(ops, repo, asking)
    for entry in ("a", "b", "c d", "e"):
        _assigned(ops, repo, entry, ops.scene.new_task(), asking)
    for entry in ("a", "b"):
        ops.desk.execute(
            "UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id ="
            " (SELECT task_id FROM hub.entry_repair WHERE entry = %s)",
            entry,
        )
    slow, _task_id = _body(ops, session, "GET /v1/tasks/{task}", number=NUMBER)
    slow["task_capture"]["list"] = "response-times"
    assert ops.register(slow).json() == _accepted(PULL)
    first = _read(ops)
    assert [(row["list"], row["entry"], row["target"]) for row in first["repairs"]] == [
        ("response-times", "GET /v1/tasks/{task}", PULL)
    ]
    assert first["next"] == "test-results,a"
    second = _read(ops, after=first["next"])
    assert [row["entry"] for row in second["repairs"]] == ["c d"]
    assert second["next"] == "test-results,c d"
    last = _read(ops, "Example-Org/Example-Repo", after=second["next"])
    assert ([row["entry"] for row in last["repairs"]], last["next"]) == (["e"], None)


def test_the_read_is_for_members_and_its_cursor_is_checked(ops: Ops, repo: str) -> None:
    owner, name = REPO.split("/")
    path = f"/v1/orgs/{ops.desk.org}/repairs/{owner}/{name}"  # the address `measure_response_time.py` looks for
    _asking, session = ops.session()
    task = _capture(ops, session)[1]
    assert ops.scene.stranger.browser.get(path).status_code in {403, 404}
    seen = ops.scene.reader.browser.get(path)
    assert (seen.status_code, seen.json()["repairs"][0]["target"]) == (200, _task(task))
    for unknown in (f"-{owner}/{name}", f"{owner}/{name}%20x", f"{owner}/other"):
        response = ops.scene.writer.browser.get(f"/v1/orgs/{ops.desk.org}/repairs/{unknown}", extensions=NOT_CONTRACT)
        assert (response.status_code, response.json()["error"]) == (404, "not_found"), unknown
    for after in ("a", "coverage,a", "test-results,", "test-results, a"):
        refused = ops.scene.writer.browser.get(path, params={"after": after}, extensions=NOT_CONTRACT)
        assert refused.status_code == 400, after
        assert refused.json()["detail"]["pointers"] == ["/after"]


# ------------------------------------------------------------------------------------------- the registration of a task


def _registration_takes_no_lock_of_the_ranks(ops: Ops) -> None:
    """ADR-906 section 3 (WM-05): the registration that captures a task takes no lock of the ranks (the trigger
    `task_rank_assign` ranks the task on its organization's counter row): it goes through while a move holds
    `RANK_LOCK`; and an insert of the previous hub code after its audit row beside a waiting registration deadlocks
    nothing."""
    _asking, session = ops.session()
    with ops.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (906005, ops.desk.org))
        assert _capture(ops, session)[2]["state"] == "accepted"
    body, _new = _body(ops, session, "hub/other")
    out: dict[str, Any] = {}
    with ops.hub.pool.connection() as connection, connection.transaction():
        connection.execute("SET LOCAL statement_timeout = '5s'")
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (AUDIT_LOCK,))
        thread = threading.Thread(target=lambda: out.setdefault("answer", ops.register(body)))
        thread.start()
        deadline = time.monotonic() + 10
        while not ops.desk.rows("SELECT 1 FROM pg_stat_activity WHERE wait_event_type = 'Lock'"):
            assert time.monotonic() < deadline, "the registration never waited for the audit lock"
            time.sleep(0.02)
        connection.execute(
            "INSERT INTO hub.task (id, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at)"
            " SELECT %s, org_id, wg_id, owner_id, state, created_at, state_at, last_activity_at FROM hub.task"
            " WHERE id = %s",
            (new_id(), _asking),
        )
    thread.join(30)
    assert out["answer"].status_code == 200, out["answer"].text


def test_a_registration_takes_no_lock_of_the_ranks(ops: Ops, repo: str) -> None:
    _registration_takes_no_lock_of_the_ranks(ops)


@switched_off
def test_switched_off_a_registration_takes_no_lock_of_the_ranks(ops: Ops, repo: str) -> None:
    _registration_takes_no_lock_of_the_ranks(ops)


def test_a_registration_with_no_rank_left_is_a_conflict(ops: Ops, repo: str, owner: psycopg.Connection[Any]) -> None:
    """The organization has no head left: the registration is `409 conflict` (`rank`) and captures no task."""
    _asking, session = ops.session()
    owner.execute("UPDATE hub.task_counter SET rank_last = %s WHERE org_id = %s", (rank.HEADS - 1, ops.desk.org))
    body, task = _body(ops, session)
    answer = ops.register(body)
    assert (answer.status_code, answer.json()) == (409, {"error": "conflict", "detail": {"reason": "rank"}})
    assert ops.desk.rows("SELECT count(*) FROM hub.task WHERE id = %s", task) == [(0,)]


def _registration_beside_a_deadlock(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, entry: str, errors: list[type[Exception]]
) -> tuple[Any, str]:
    """The registration that captures a task, whose insert the database ends with each of `errors` in turn (a stand-in
    raises them where the insert runs) and then lets through: the answer."""
    original = requests.create
    left = list(errors)

    def create(*args: Any, **kwargs: Any) -> Any:
        if left:
            raise left.pop(0)("detected")
        return original(*args, **kwargs)

    monkeypatch.setattr(requests, "create", create)
    _asking, session = ops.session()
    body, task = _body(ops, session, entry)
    return ops.register(body), task


def _registration_deadlocks(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-906 section 3 (WM-05): one deadlock is run again, as for every registration; a second one, or a
    serialization failure, is `409 conflict` (`hierarchy`) and captures nothing - never a failure."""
    answer, task = _registration_beside_a_deadlock(ops, monkeypatch, RUN, [psycopg.errors.DeadlockDetected])
    assert answer.status_code == 200, answer.text
    assert ops.desk.rows("SELECT count(*) FROM hub.task WHERE id = %s", task) == [(1,)]
    cases: list[list[type[Exception]]] = [
        [psycopg.errors.DeadlockDetected, psycopg.errors.DeadlockDetected],
        [psycopg.errors.SerializationFailure],
        [psycopg.errors.DeadlockDetected, psycopg.errors.SerializationFailure],
    ]
    for errors in cases:
        answer, task = _registration_beside_a_deadlock(ops, monkeypatch, "hub/other", errors)
        assert (answer.status_code, answer.json()) == (409, {"error": "conflict", "detail": {"reason": "hierarchy"}})
        assert ops.desk.rows("SELECT count(*) FROM hub.task WHERE id = %s", task) == [(0,)]


def test_a_deadlock_of_a_registration_that_captures_a_task_is_a_conflict(
    ops: Ops, repo: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _registration_deadlocks(ops, monkeypatch)


@switched_off
def test_switched_off_a_deadlock_of_a_registration_that_captures_a_task_is_a_conflict(
    ops: Ops, repo: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _registration_deadlocks(ops, monkeypatch)
