"""U-HUB-coordinator while the hub leads every pull request of the workgroup (its setting `hub.wg_hub_leads`, owner
order of 2026-12-28; ADR-1417, addendum "The hub leads every pull request"; `agent_hub.coordinator.enrol`,
`agent_hub.coordinator.store`), against a real PostgreSQL."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.autofix import store as autofix
from agent_hub.coordinator import enrol, jobs, light, light_begun, machine, noted, store, texts
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.dfx_app import display
from agent_hub.pulls import handoff
from agent_hub.sessions.taskstate import lock_task
from agent_hub.supervision.rules import DELIVERY_BOUND
from tests.platform.hub import person_waits
from tests.platform.hub.coordinator.test_coordinator import (
    HEAD,
    NUMBER,
    REPO,
    _another,
    _checks,
    _driver,
    _ended,
    _helper,
    _jobs,
    _now,
    _off,
    _on,
    _post,
    _pull,
    _review,
    _session,
    _set,
    _state,
    _sweep,
    _turn,
)
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.tasks.support import audit_rows

pytestmark = pytest.mark.usefixtures("leads")


def _modes(ops: Ops, task: str) -> list[tuple[Any, ...]]:
    rows: list[tuple[Any, ...]] = ops.desk.rows(
        "SELECT mode, state, way FROM hub.task_mode WHERE task_id = %s ORDER BY mode", task
    )
    return rows


def _enrol(ops: Ops) -> int:
    hub = ops.hub.app.state.hub
    return enrol.enrol(SimpleNamespace(pool=ops.hub.pool, clock=hub.clock, config=hub.config))


def test_the_hub_leads_the_open_pull_request_of_a_task_without_the_mode(ops: Ops) -> None:
    task, session = ops.session()
    _pull(ops, task)
    _session(ops, session, "idle")
    assert _modes(ops, task) == []
    _sweep(ops, _now(ops))
    assert _modes(ops, task) == [("coordinator", "on", "hub")]
    state = _state(ops, task)
    assert state.order is not None
    assert (state.step, state.order.kind, state.order.leads) == ("review_1", "review_1", True)
    [job] = _jobs(ops)
    assert job["text"].startswith("Platform job review_1 ")
    assert texts.PARALLEL not in job["text"]  # one open pull request: the session does its jobs itself
    switched = [row for row in audit_rows(ops.desk, "task.mode_on") if row[0] == "hub"]
    assert len(switched) == 1
    assert _enrol(ops) == 0  # once per task
    assert _post(ops, str(state.order.id), session).status_code == 200


def test_a_member_reads_that_the_hub_switched_the_mode_on(ops: Ops) -> None:
    task, _session_id = ops.session()
    _pull(ops, task)
    assert _enrol(ops) == 1
    found = ops.scene.writer.browser.get(f"/v1/tasks/{task}")
    assert found.status_code == 200, found.text
    assert '"way":"hub"' in found.text.replace(" ", "")


def test_a_person_s_own_choice_stays(ops: Ops) -> None:
    task, _session_id = _on(ops)
    _pull(ops, task)
    _off(ops, task)  # a person took the task out of the hub's hands
    assert _enrol(ops) == 0
    ops.desk.execute("UPDATE hub.task_mode SET reason = 'chooser_left' WHERE task_id = %s", task)
    assert _enrol(ops) == 1  # an end nobody chose is no choice


def test_a_pull_request_that_waits_for_a_person_is_led_up_to_its_merge(ops: Ops) -> None:
    """ADR-3398: the wait holds Ready and the merge alone. Red on the old state: its task was never enrolled, and one
    in the mode got no job."""
    task, session = ops.session()
    person_waits.wait(ops.desk, repo_id=_pull(ops, task))
    _session(ops, session, "idle")
    _sweep(ops, _now(ops))
    assert _modes(ops, task) == [("coordinator", "on", "hub")]
    order = _state(ops, task).order
    assert order is not None
    assert order.kind == "review_1"


@pytest.mark.parametrize("case", ["closed_task", "closed_pull", "not_core", "unlisted"])
def test_only_an_open_pull_request_of_an_open_task_in_a_core_repository_is_led(ops: Ops, case: str) -> None:
    task, _session_id = ops.session()
    repo = _pull(ops, task)
    if case == "closed_task":
        ops.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", task)
    elif case == "closed_pull":
        _set(ops, repo, state="merged")
    elif case == "not_core":
        ops.desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", repo)
    else:
        ops.desk.execute("UPDATE hub.core_repo SET unlisted_at = now() WHERE id = %s", repo)
    assert _enrol(ops) == 0
    assert _modes(ops, task) == []


def test_a_running_review_of_a_release_is_never_led(ops: Ops) -> None:
    """The driver of the mode writes prompts, and nobody puts words into a running review; once it has ended its task is
    one like every other."""
    task, _session_id = ops.session()
    repo = _pull(ops, task)
    ops.desk.execute(
        "INSERT INTO hub.release_review_run (task_id, org_id, wg_id, repo_id, number, type, base, base_sha, head_sha,"
        " from_sha, person_id, state, created_at, updated_at)"
        " VALUES (%s, %s, %s, %s, 7, 'release_review', 'main', %s, %s, %s, %s, 'running', now(), now())",
        *(task, ops.desk.org, ops.desk.wg, repo, "e" * 40, "f" * 40, "e" * 40, ops.scene.writer.id),
    )
    assert _enrol(ops) == 0
    assert _modes(ops, task) == []
    ops.desk.execute("UPDATE hub.release_review_run SET state = 'ended', reason = 'session_idle'")
    assert _enrol(ops) == 1


def test_a_task_another_transaction_holds_is_left_for_the_next_pass(ops: Ops) -> None:
    task, _session_id = ops.session()
    _pull(ops, task)
    with transaction(ops.hub.pool) as connection:
        assert lock_task(connection, task) is not None
        assert _enrol(ops) == 0
    assert _enrol(ops) == 1


def test_a_conflict_holds_no_job_of_another_pull_request(ops: Ops) -> None:
    """Two pull requests of one task: the older one conflicts, the newest one has its first job due; both come at once
    (ADR-3486; before it the newest one waited `other_job`)."""
    task, session = ops.session()
    repo = _pull(ops, task)
    _another(ops, task, repo, NUMBER + 1, "d" * 40)
    ops.desk.execute("UPDATE hub.core_pull SET mergeable = 'conflict' WHERE repo_id = %s AND number = %s", repo, NUMBER)
    _session(ops, session, "idle")
    _sweep(ops, _now(ops))
    newest = _driver(ops, task)
    assert (newest["order"]["kind"], newest["wait_reason"]) == ("review_1", None)
    [older] = newest["others"].values()
    assert older["order"]["kind"] == "conflict"


def test_a_session_that_goes_idle_with_a_conflict_gets_the_job_again(ops: Ops) -> None:
    """ADR-3364: the session took the conflict job and ended its turn without a new head; the hub orders the job again
    and the device gets it as a new one. Red on the old state: nothing came for two hours."""
    task, session = ops.session()
    repo = _pull(ops, task)
    ops.desk.execute("UPDATE hub.core_pull SET mergeable = 'conflict' WHERE repo_id = %s", repo)
    _session(ops, session, "idle")
    now = _now(ops)
    _sweep(ops, now)
    [first] = _jobs(ops)
    assert _post(ops, first["id"], session).status_code == 200
    _turn(ops, session)
    _sweep(ops, now + timedelta(minutes=10))
    assert _jobs(ops) == []
    _sweep(ops, now + timedelta(minutes=20))
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.rested, order.delivered_at) == ("conflict", 1, None)
    [again] = _jobs(ops)
    assert again["id"] == str(order.id) != first["id"]
    ordered = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[3].get("job") == "conflict"]
    assert len(ordered) == 2


def _wrote(ops: Ops, task: str, session: str, repo: str, *, number: int, at: datetime, role: str = "pushed") -> None:
    """The session pushed to the pull request at `at`: the row a device's `github.push` writes; or another `role`."""
    operation = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source,"
        " at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'operation', %s)",
        *(operation, ops.desk.org, repo, number, task, session, operation, role, at),
    )


def _test_run(ops: Ops, session: str, at: datetime, kind: str = "test.run") -> None:
    """A test run (or an operation `kind`) of the session, started at `at`, that has not ended."""
    ops.desk.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " created_at) SELECT %s, org_id, wg_id, task_id, id, device_id, owner_id, %s, 'executing', %s"
        " FROM hub.session WHERE id = %s",
        *(str(uuid7()), kind, at, session),
    )


def _unchanged(ops: Ops, number: int) -> None:
    """The pull request adds nothing to its base yet, so it gets no job."""
    ops.desk.execute("UPDATE hub.core_pull SET changed_files = 0 WHERE number = %s", number)


def _two_pulls(ops: Ops, now: datetime) -> tuple[str, str]:
    """A task whose session pushed the older pull request `NUMBER`, then the newest one: `(task, session)`."""
    task, session = ops.session()
    repo = _pull(ops, task)
    _another(ops, task, repo, NUMBER + 1, "d" * 40)
    _wrote(ops, task, session, repo, number=NUMBER, at=now - timedelta(minutes=20))
    _wrote(ops, task, session, repo, number=NUMBER + 1, at=now - timedelta(minutes=10))
    _session(ops, session, "idle")
    return task, session


def test_a_test_run_of_a_job_belongs_to_its_pull_request(ops: Ops) -> None:
    """The run started after the job of the older pull request was delivered, so it belongs to that one, although the
    session pushed the other one last; it holds no job, but keeps the delivered one from counting as left."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    _unchanged(ops, NUMBER + 1)
    _sweep(ops, now)
    [job] = _jobs(ops)
    _post(ops, job["id"], session)
    _test_run(ops, session, now + timedelta(minutes=1))
    _turn(ops, session)
    _sweep(ops, now + timedelta(minutes=2))
    [older] = _driver(ops, task)["others"].values()
    assert (older["order"]["id"], older["wait_reason"]) == (job["id"], "review_running")
    with transaction(ops.hub.pool) as connection:
        found = store.working_of(connection, UUID(task), now + timedelta(minutes=2))
    working = [store.work_on(found, store.key_of(REPO, number)).operating for number in (NUMBER, NUMBER + 1)]
    assert working == [True, False]


@pytest.mark.parametrize("profile", ["development", "review"])
def test_only_a_review_or_a_subagent_of_this_pull_request_holds_its_review(ops: Ops, profile: str) -> None:
    """DFXswiss/agent#2666 and #2757 on 2026-12-26: a development subagent for a change of its own held every pull
    request of the task (`work_running`, then `review_running`), and so did its test run. It holds none before its first
    push and then only the pull request it wrote; nor does a review whose pull request the hub cannot tell
    (ADR-3486), once the `DELIVERY_BOUND` in which it may be of any head is over (point 10, `test_own_way.py`)."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    helper = _helper(ops, session, now - DELIVERY_BOUND - timedelta(minutes=1), profile=profile)
    ops.desk.execute(
        "UPDATE hub.session h SET device_id = m.device_id FROM hub.session m WHERE m.id = %s AND h.id = %s",
        *(session, helper),
    )
    _test_run(ops, helper, now)
    _sweep(ops, now)
    newest = _driver(ops, task)
    assert (newest["number"], newest["order"]["kind"]) == (NUMBER + 1, "review_1")
    assert [older["order"]["kind"] for older in newest["others"].values()] == ["review_1"]
    if profile == "review":
        return
    [job] = _jobs(ops)
    _post(ops, job["id"], session, covers=job["covers"])
    _turn(ops, session)
    _sweep(ops, now + timedelta(minutes=1))
    assert _driver(ops, task)["order"]["id"] == job["id"]  # its work goes on
    with transaction(ops.hub.pool) as connection:
        found = store.working_of(connection, UUID(task), now + timedelta(minutes=1))
        # it holds no step, and not the repeat of a delivered job either: it was not started for that one (ADR-4700);
        # it may build a head, which only keeps the hour of the author's own turn (ADR-3486 point 2)
        assert store.work_on(found, store.key_of(REPO, NUMBER)) == store.Work(building=True)
    [(repo,)] = ops.desk.rows("SELECT repo_id::text FROM hub.core_pull WHERE number = %s", NUMBER)
    _wrote(ops, task, helper, repo, number=NUMBER, at=now + timedelta(minutes=2))
    with transaction(ops.hub.pool) as connection:
        found = store.working_of(connection, UUID(task), now + timedelta(minutes=3))
    wrote = store.work_on(found, store.key_of(REPO, NUMBER))
    # it writes the head and reviews nothing
    assert (wrote.helping, wrote.writing, wrote.busy_since) == (True, True, None)
    assert not store.work_on(found, store.key_of(REPO, NUMBER + 1)).helping


def test_a_review_without_a_job_holds_every_pull_request_it_read(ops: Ops) -> None:
    """ADR-3364: a review started on the session's own order wrote no head, so the hub could tie it to no pull request
    and it held every one of the task. It holds those it read, and so does its test run: the device registers only the
    first read of each, so the newest one tells nothing."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    reviewer = _helper(ops, session, now - timedelta(minutes=5))
    ops.desk.execute(
        "UPDATE hub.session h SET device_id = m.device_id FROM hub.session m WHERE m.id = %s AND h.id = %s",
        *(session, reviewer),
    )
    _test_run(ops, reviewer, now)
    [(repo,)] = ops.desk.rows("SELECT repo_id::text FROM hub.core_pull WHERE number = %s", NUMBER)
    _wrote(ops, task, reviewer, repo, number=NUMBER, at=now - timedelta(minutes=4), role="read")

    def held() -> list[tuple[bool, bool]]:
        with transaction(ops.hub.pool) as connection:
            found = store.working_of(connection, UUID(task), now)
        works = [store.work_on(found, store.key_of(REPO, number)) for number in (NUMBER, NUMBER + 1)]
        return [(work.helping, work.operating) for work in works]

    assert held() == [(True, True), (False, False)]
    _wrote(ops, task, reviewer, repo, number=NUMBER + 1, at=now - timedelta(minutes=3), role="reviewed")
    assert held() == [(True, True), (True, True)]


def test_a_review_of_a_job_stays_on_its_pull_request_whatever_it_reads(ops: Ops) -> None:
    """The hub ordered a review and its subagent read its own pull request, then a companion. Tied to the newest read,
    the reviewed one counted as having no work, and the same review was ordered beside the running one."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    _unchanged(ops, NUMBER + 1)
    _sweep(ops, now)
    [job] = _jobs(ops)
    _post(ops, job["id"], session)
    _turn(ops, session)
    [older] = _driver(ops, task)["others"].values()
    given = older["order"]
    assert (older["number"], given["kind"]) == (NUMBER, "review_1")
    began = datetime.fromisoformat(given["delivered_at"])
    reviewer = _helper(ops, session, began + timedelta(seconds=1))
    [(repo,)] = ops.desk.rows("SELECT repo_id::text FROM hub.core_pull WHERE number = %s", NUMBER)
    for second, number in ((2, NUMBER), (3, NUMBER + 1)):
        _wrote(ops, task, reviewer, repo, number=number, at=began + timedelta(seconds=second), role="read")
    later = max(now, began) + timedelta(minutes=30)
    with transaction(ops.hub.pool) as connection:
        found = store.working_of(connection, UUID(task), later)
    works = [store.work_on(found, store.key_of(REPO, number)) for number in (NUMBER, NUMBER + 1)]
    assert [work.helping for work in works] == [True, False]
    _sweep(ops, later)
    [older] = _driver(ops, task)["others"].values()
    assert (older["order"]["id"], older["wait_reason"]) == (given["id"], "review_running")


@pytest.mark.parametrize("pushed", [False, True], ids=["alone", "beside-a-push"])
@pytest.mark.parametrize("records", [False, True], ids=["no-profile", "records"])
def test_a_stored_review_2_job_without_a_profile_makes_its_subagent_a_review(
    ops: Ops, pushed: bool, records: bool
) -> None:
    """The stored job of a Review 2 whose text names no profile (`texts.answers`: the policy names no model for the
    base) is read from the driver state, so the subagent it was started with is its review, whatever its profile. Red on
    the old state with a push of another subagent in between. A job with a record names the profile `review`, so a
    subagent without it is no review."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    _sweep(ops, now)
    [job] = _jobs(ops)
    _post(ops, job["id"], session)
    given = _driver(ops, task)
    assert (given["number"], given["order"]["id"]) == (NUMBER + 1, job["id"])
    order = {key: value for key, value in given["order"].items() if key not in ("base", "records")}
    order |= {"kind": machine.REVIEW_2, "run": 2, **({"records": True} if records else {})}
    ops.desk.execute(
        "UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s AND mode = 'coordinator'",
        *(Jsonb({**given, "order": order}), task),
    )
    began = datetime.fromisoformat(order["delivered_at"])
    if pushed:
        writer = _helper(ops, session, began - timedelta(minutes=1), profile="development")
        [(repo,)] = ops.desk.rows("SELECT repo_id::text FROM hub.core_pull WHERE number = %s", NUMBER)
        _wrote(ops, task, writer, repo, number=NUMBER, at=began + timedelta(seconds=1))
    reviewer = began + timedelta(seconds=2)
    _helper(ops, session, reviewer, profile="development")
    with transaction(ops.hub.pool) as connection:
        found = store.working_of(connection, UUID(task), reviewer + timedelta(minutes=1))
    works = [store.work_on(found, store.key_of(REPO, number)) for number in (NUMBER + 1, NUMBER)]
    assert [work.busy_since for work in works] == [None if records else reviewer, None]
    assert [work.helping for work in works] == [not records, pushed]


@pytest.mark.parametrize(("newer", "other"), [(997, False), (999, True)])
def test_a_read_of_links_that_reached_its_bound_is_not_taken_for_complete(ops: Ops, newer: int, other: bool) -> None:
    """A review without a job read its pull request, then another one that is not the task's. With 997 newer links of
    another session the hub reads fewer than `store.LINKS_MAX` and ties it to what it read. With 999 its first read is
    cut off: it holds every pull request, so the hub orders no second review beside it. Red on the old state: only the
    second read counted, and the pull request it reviews had no work."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    _unchanged(ops, NUMBER + 1)
    _sweep(ops, now)
    [job] = _jobs(ops)
    _post(ops, job["id"], session)
    _turn(ops, session)
    [older] = _driver(ops, task)["others"].values()
    given = older["order"]
    assert (older["number"], given["kind"]) == (NUMBER, "review_1")
    began = datetime.fromisoformat(given["delivered_at"])

    def at(second: int) -> datetime:
        return began + timedelta(seconds=second)

    [(repo,)] = ops.desk.rows("SELECT repo_id::text FROM hub.core_pull WHERE number = %s", NUMBER)
    _wrote(ops, task, session, repo, number=NUMBER + 1, at=at(1))  # so no job is the newest turn: the review has none
    reviewer = _helper(ops, session, at(2))
    for second, number in ((3, NUMBER), (4, NUMBER + 2)):
        _wrote(ops, task, reviewer, repo, number=number, at=at(second), role="read")
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source,"
        " at) SELECT v.id, %s, %s, 1000 + v.n, %s, %s, v.id, 'read', 'operation', %s"
        " FROM (SELECT gen_random_uuid() AS id, n FROM generate_series(1, %s) n) v",
        *(ops.desk.org, repo, task, session, at(5), newer),
    )
    later = max(now, began) + timedelta(minutes=30)
    with transaction(ops.hub.pool) as connection:
        found = store.working_of(connection, UUID(task), later)
    works = [store.work_on(found, store.key_of(REPO, number)) for number in (NUMBER, NUMBER + 1)]
    assert [work.helping for work in works] == [True, other]
    _sweep(ops, later)
    [older] = _driver(ops, task)["others"].values()
    assert (older["order"]["id"], older["wait_reason"]) == (given["id"], "review_running")


@pytest.mark.parametrize("case", ["no_push", "pushed_another", "its_test_run", "own_test_run", "own_earlier_run"])
def test_only_the_fix_a_conflict_job_began_holds_its_repeat(ops: Ops, case: str) -> None:
    """The subagent started for the job is its fix before its first push and holds the repeat up to `CHECKS_WAIT`. Work
    tied to another pull request of the task holds nothing (ADR-4700): the job of a session that ended its turn without
    a push comes again after `DELIVERY_BOUND`. Red on the old state: it waited 6 hours while a test run or a subagent of
    the other pull request went on."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    [(repo,)] = ops.desk.rows("SELECT repo_id::text FROM hub.core_pull WHERE number = %s", NUMBER)
    _unchanged(ops, NUMBER + 1)
    ops.desk.execute("UPDATE hub.core_pull SET mergeable = 'conflict' WHERE number = %s", NUMBER)
    if case == "own_earlier_run":
        _test_run(ops, session, now - timedelta(minutes=1))  # after its push of the other one
    _sweep(ops, now)
    [job] = _jobs(ops)
    assert _post(ops, job["id"], session).status_code == 200
    _turn(ops, session)
    later = _now(ops) + timedelta(minutes=2)
    if case == "own_test_run":
        _wrote(ops, task, session, repo, number=NUMBER + 1, at=later)
        _test_run(ops, session, later + timedelta(seconds=1))
    elif case != "own_earlier_run":
        began = later if case == "no_push" else now - timedelta(minutes=30)
        state = "idle" if case == "its_test_run" else "working"
        fixer = _helper(ops, session, began, state=state, profile="development")
        if case != "no_push":
            _wrote(ops, task, fixer, repo, number=NUMBER + 1, at=now - timedelta(minutes=5))
        if case == "its_test_run":
            ops.desk.execute(
                "UPDATE hub.session h SET device_id = m.device_id FROM hub.session m WHERE m.id = %s AND h.id = %s",
                *(session, fixer),
            )
            _test_run(ops, fixer, later)

    def order() -> dict[str, Any]:
        [older] = _driver(ops, task)["others"].values()
        found: dict[str, Any] = older["order"]
        return found

    for minutes in (20, 90, 300) if case == "no_push" else (10,):
        _sweep(ops, now + timedelta(minutes=minutes))
        assert (order()["kind"], order()["id"]) == ("conflict", job["id"])
    _sweep(ops, now + (machine.CHECKS_WAIT + timedelta(minutes=5) if case == "no_push" else timedelta(minutes=20)))
    assert (order()["kind"], order()["rested"]) == ("conflict", 1)


def test_work_the_hub_can_tie_to_nothing_holds_a_delivered_job_only_briefly(ops: Ops) -> None:
    """ADR-4700. The jobs of two pull requests went out in one prompt, so the hub cannot tell which one the test run of
    that turn belongs to. Red on the old state: the conflict of the one waited 6 hours for it."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    ops.desk.execute("UPDATE hub.core_pull SET mergeable = 'conflict' WHERE number = %s", NUMBER)
    _sweep(ops, now)
    [job] = _jobs(ops)
    assert len(job["covers"]) == 2
    assert _post(ops, job["id"], session, covers=job["covers"]).status_code == 200
    _turn(ops, session)
    _test_run(ops, session, _now(ops) + timedelta(minutes=1))
    [given] = _driver(ops, task)["others"].values()
    for minutes, rested in ((10, 0), (20, 1)):
        _sweep(ops, now + timedelta(minutes=minutes))
        [older] = _driver(ops, task)["others"].values()
        assert (older["order"]["kind"], older["order"].get("rested", 0)) == ("conflict", rested)
        assert (older["order"]["id"] == given["order"]["id"]) is (rested == 0)


def test_a_fix_that_may_be_for_either_of_two_jobs_holds_both(ops: Ops) -> None:
    """ADR-4700 point 11. The conflicts of two pull requests went out in one prompt and a subagent works, so the hub
    cannot tell for which one. Red on the old state: both came again after 15 minutes, beside the running fix."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    ops.desk.execute("UPDATE hub.core_pull SET mergeable = 'conflict' WHERE number IN (%s, %s)", NUMBER, NUMBER + 1)
    _sweep(ops, now)
    [job] = _jobs(ops)
    assert len(job["covers"]) == 2
    assert _post(ops, job["id"], session, covers=job["covers"]).status_code == 200
    _turn(ops, session)
    _helper(ops, session, _now(ops) + timedelta(minutes=1), profile="development")

    def orders() -> list[dict[str, Any]]:
        driver = _driver(ops, task)
        return [driver["order"], *(state["order"] for state in driver["others"].values())]

    for minutes in (20, 50, 110):
        _sweep(ops, now + timedelta(minutes=minutes))
        assert {order["id"] for order in orders()} == set(job["covers"]), minutes
    _sweep(ops, now + machine.FIX_WAIT + timedelta(minutes=5))  # but no job is held without an end
    assert [(order["kind"], order["rested"]) for order in orders()] == [("conflict", 1), ("conflict", 1)]


def test_what_may_be_the_work_on_a_delivered_job() -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    main = UUID(int=1)

    def at(minute: int) -> datetime:
        return now + timedelta(minutes=minute)

    job = store.Touch(main, "o/r#1", at(-60), job=True)
    pushed = store.Touch(main, "o/r#2", at(-50))
    after = store.Touch(main, "o/r#2", at(-40), job=True)

    helper = UUID(int=2)

    def may(
        found: store.Subagent | None,
        *touches: store.Touch,
        ran: tuple[int, int | None] | None = None,
        moved: datetime | None = None,
        state: str = "idle",
    ) -> bool:
        """`found` the task's subagent, `ran` the start and the end of an operation of it."""
        items = [] if found is None else [store.Item(store.ELSEWHERE, subagent=found, session=helper)]
        if ran is not None:
            began, ended = ran
            end = None if ended is None else at(ended)
            items.append(store.Item(store.ELSEWHERE, ended=end, subagent=found, began=at(began), session=helper))
        touched = store.Touches(list(touches), {} if found is None else {helper: found})
        return store.work_on(store.Working(items, touched, now), "o/r#1", (main, state, None, moved)).may_work

    def subagent(created: int, runs: bool = True, moved: int | None = None, reviews: bool = False) -> store.Subagent:
        return store.Subagent(at(created), runs, reviews, None if moved is None else at(moved))

    for found, expected in (
        (subagent(-55), True),
        (subagent(-55, False, -15), True),
        (subagent(-55, False, -16), False),
        (subagent(-55, False), False),
        (subagent(-55, reviews=True), False),
        (subagent(-61), False),  # from before the job
        (subagent(-45), False),  # the session had turned to the other pull request
    ):
        assert may(found, job, pushed) is expected, found
        assert not may(found, pushed), found  # no delivered job
    rests = subagent(-55, False)
    assert may(rests, job, pushed, ran=(-30, None))
    assert may(rests, job, pushed, ran=(-30, -15))
    assert not may(rests, job, pushed, ran=(-30, -16))
    # its own push ties it: to the job's pull request as its work, to another one as none of it
    assert not may(subagent(-55), job, store.Touch(helper, "o/r#2", at(-50)))
    # a turn on another pull request holds nothing, whether it runs or ended
    for state in ("idle", "working"):
        assert not may(None, job, pushed, moved=at(-15), state=state)
        assert not may(None, job, after, moved=at(-15), state=state)
    # of two jobs of one prompt the turn may be on either while it runs (ADR-3486)
    beside = store.Touch(main, "o/r#2", at(-59), job=True)
    assert may(None, job, beside, moved=at(-50), state="working")
    assert not may(None, job, beside, moved=at(-15))
    assert not may(subagent(-55), job, beside)  # a review answers this job
    # a subagent started then may be the fix of either, also when the other job came later. Red on the old state: it
    # held neither, or only the newest one
    fix = store.Touch(main, "o/r#1", at(-60), job=True, asks=False)
    assert may(subagent(-55), fix, beside)
    assert may(subagent(-35), fix, after)
    assert may(subagent(-55, False, -15), fix, beside)
    assert not may(subagent(-55, False, -16), fix, beside)
    assert not may(subagent(-61), fix, beside)  # from before both
    assert not may(subagent(-55, reviews=True), fix, beside)
    assert not may(subagent(-35), fix, after, store.Touch(main, "o/r#2", at(-38)))  # the session had turned to it
    for delivered, expected in ((-120, True), (-121, False)):  # no longer than `FIX_WAIT` after the delivery
        old = store.Touch(main, "o/r#1", at(delivered), job=True, asks=False)
        assert may(subagent(-35), old, after) is expected, delivered
    # the job began a subagent of its own, so the one started after the next job is not for it
    later = UUID(int=3)
    both = store.Touches([fix, after], {helper: subagent(-55), later: subagent(-35)})
    assert both.fixes(helper, "o/r#1")
    assert (both.may_fix(later, "o/r#1"), both.fixes(later, "o/r#2")) == (None, True)
    # a job handed into a turn on other work waits for the end of that turn, not of a later one
    handed = store.Touch(main, "o/r#1", at(-40), job=True, mid=True)
    assert may(None, pushed, handed, moved=at(-55), state="working")
    assert not may(None, pushed, handed, moved=at(-30), state="working")


def test_only_untied_work_that_runs_is_named_as_such() -> None:
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)

    def untied(*pulls: str | None, ended: datetime | None = None) -> bool:
        items = [store.Item(pull, ended=ended, began=now) for pull in pulls]
        return store.work_on(store.Working(items, store.Touches([], {}), now), "o/r#1").untied

    assert untied(None)
    assert untied(None, "o/r#2")
    assert not untied(None, "o/r#1")
    assert not untied("o/r#1")
    assert not untied()
    assert not untied(None, ended=now)


def test_only_what_the_hub_ties_to_the_pull_request_begins_the_growing_time_again() -> None:
    """ADR-4700 point 8. Red on the old state: each state change of a subagent the hub ties to nothing began the time of
    a delivered job again, so in a task where something always runs it came only after `CHECKS_WAIT`."""
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    main = UUID(int=1)

    def work(pull: str | None, on: str) -> store.Work:
        helper = store.Subagent(now, runs=False, reviews=True, moved=now + timedelta(minutes=9))
        touches = store.Touches([store.Touch(main, on, now)], {})
        found = store.Working([store.Item(pull, subagent=helper, reviews=True)], touches, now)
        return store.work_on(found, "o/r#1", (main, "idle", None, now + timedelta(minutes=5)))

    minutes: dict[tuple[str | None, str], tuple[int, int | None]] = {
        (None, "o/r#1"): (9, 5),
        ("o/r#1", "o/r#1"): (9, 9),
        ("o/r#1", "o/r#2"): (9, 9),
        ("o/r#2", "o/r#1"): (5, 5),
        (None, "o/r#2"): (9, None),
    }
    for (pull, on), (quiet, rested) in minutes.items():
        found = work(pull, on)
        assert found.quiet_since == now + timedelta(minutes=quiet)
        assert found.rested_since == (None if rested is None else now + timedelta(minutes=rested))


def test_a_helper_of_another_pull_request_delays_no_second_start_of_a_review(ops: Ops) -> None:
    """Review 2 of #2867: the quiet time of a review run counts the changes on its own pull request alone. Red on the
    old state: the newest change of the task held the run."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    reviewer = _helper(ops, session, now - timedelta(minutes=1))
    writer = _helper(ops, session, now - timedelta(minutes=1), profile="development")
    [(repo,)] = ops.desk.rows("SELECT repo_id::text FROM hub.core_pull WHERE number = %s", NUMBER)
    _wrote(ops, task, reviewer, repo, number=NUMBER + 1, at=now)
    _wrote(ops, task, writer, repo, number=NUMBER, at=now)
    _ended(ops, reviewer, "idle", now + timedelta(minutes=1))
    _ended(ops, writer, "idle", now + timedelta(minutes=9))
    with transaction(ops.hub.pool) as connection:
        main = store.newest_main(connection, UUID(task))
        found = store.working_of(connection, UUID(task), now + timedelta(minutes=10))
    assert main is not None
    moved = (*main[:3], now + timedelta(minutes=5))
    newest, older = (store.work_on(found, store.key_of(REPO, number), moved) for number in (NUMBER + 1, NUMBER))
    assert newest.quiet_since == now + timedelta(minutes=5)  # the main session pushed this one last
    assert older.quiet_since == now + timedelta(minutes=9)
    late = (*main[:3], now + timedelta(minutes=12))
    assert store.work_on(found, store.key_of(REPO, NUMBER), late).quiet_since == now + timedelta(minutes=9)


def test_work_belongs_to_the_pull_request_its_session_turned_to_last() -> None:
    now = datetime(2026, 12, 26, 12, tzinfo=UTC)
    main, writer, reviewer, fresh = UUID(int=1), UUID(int=2), UUID(int=3), UUID(int=4)

    def at(minute: int) -> datetime:
        return now + timedelta(minutes=minute)

    subagents = {
        writer: store.Subagent(at(1), runs=True, reviews=False),
        reviewer: store.Subagent(at(8), runs=True, reviews=True),
        fresh: store.Subagent(at(8), runs=True, reviews=False),
    }
    touches = [
        store.Touch(main, "o/r#1", at(1)),
        store.Touch(writer, "o/r#2", at(2)),
        store.Touch(main, "o/r#3", at(5)),
    ]
    written = store.Touches(touches, subagents)
    assert written.on(main, at(4)) == "o/r#1"
    assert written.on(main, at(6)) == "o/r#3"
    assert written.on(writer, None) == "o/r#2"
    assert written.on(main, at(0)) is None
    assert written.on(reviewer, None) is None  # it wrote nothing: the hub cannot tell
    assert written.on(fresh, None) == store.ELSEWHERE  # no review and no push: no head of the task
    jobs = [store.Touch(main, "o/r#1", at(7), job=True), store.Touch(main, "o/r#3", at(9), job=True)]
    given = store.Touches([*touches, *jobs], subagents)
    assert given.on(main, at(8)) == "o/r#1"
    assert given.on(reviewer, None) == "o/r#1"  # the job it was started for, not a later one
    assert given.on(fresh, None) == store.ELSEWHERE
    # a review job that names no profile: the subagent started for it is its review, a writer of a head never is
    plain = store.Touch(main, "o/r#1", at(7), job=True, plain=True)
    asked = store.Touches([*touches, plain], subagents)
    assert (asked.on(fresh, None), asked.reviews(fresh)) == ("o/r#1", True)
    assert not asked.reviews(writer)
    # another subagent's push between the job and the review's start hides the job no longer; the main session's does
    pushed = store.Touches([*touches, plain, store.Touch(writer, "o/r#2", at(8))], subagents)
    assert (pushed.on(fresh, None), pushed.reviews(fresh)) == ("o/r#1", True)
    turned = store.Touches([*touches, plain, store.Touch(main, "o/r#3", at(8))], subagents)
    assert (turned.on(fresh, None), turned.reviews(fresh)) == (store.ELSEWHERE, False)
    # what a review read counts only without a job, and then all of it; a main session's reads count for nothing
    read = {reviewer: {"o/r#5", "o/r#4"}, main: {"o/r#4"}}
    assert store.Touches([*touches, *jobs], subagents, read).every(reviewer, None) == ["o/r#1"]
    without = store.Touches(touches, subagents, read)
    assert without.every(reviewer, None) == ["o/r#4", "o/r#5"]
    assert without.every(main, at(0)) == written.every(reviewer, None) == [None]


def test_writes_that_may_be_missing_leave_the_hub_unable_to_tell() -> None:
    """The read of the task's writes reached its bound, its oldest one at step 5: an earlier one may be missing. The
    steps lie further apart than `DELIVERY_BOUND`, so each job is of one turn."""
    now = datetime(2026, 12, 27, 12, tzinfo=UTC)
    main, early, late, writer = UUID(int=1), UUID(int=2), UUID(int=3), UUID(int=4)

    def at(step: int) -> datetime:
        return now + timedelta(minutes=20 * step)

    subagents = {
        early: store.Subagent(at(4), runs=True, reviews=True),
        late: store.Subagent(at(8), runs=True, reviews=True),
        writer: store.Subagent(at(4), runs=True, reviews=False),
    }
    touches = [
        store.Touch(main, "o/r#1", at(3), job=True),
        store.Touch(main, "o/r#3", at(5)),
        store.Touch(main, "o/r#2", at(7), job=True),
    ]
    whole, cut = store.Touches(touches, subagents), store.Touches(touches, subagents, cut=at(5))
    assert (whole.every(early, None), cut.every(early, None)) == (["o/r#1"], [None])
    assert (whole.on(main, at(4)), cut.on(main, at(4))) == ("o/r#1", None)
    for found in (whole, cut):  # what happened since then is all known
        assert found.every(late, None) == ["o/r#2"]
        assert (found.on(main, at(6)), found.on(main, None)) == ("o/r#3", "o/r#2")
        assert found.on(writer, None) == store.ELSEWHERE  # `Touches.fixes` ties it by its job


def test_a_push_that_runs_names_no_pull_request(ops: Ops) -> None:
    """A hint of Review 2 of #2867: it is not the work of the pull request the session turned to before."""
    now = _now(ops)
    task, session = _two_pulls(ops, now)
    _test_run(ops, session, now)

    def operating() -> list[bool]:
        with transaction(ops.hub.pool) as connection:
            found = store.working_of(connection, UUID(task), now)
        return [store.work_on(found, store.key_of(REPO, number)).operating for number in (NUMBER, NUMBER + 1)]

    assert operating() == [False, True]
    ops.desk.execute("UPDATE hub.operation SET type = 'github.push' WHERE state = 'executing'")
    assert operating() == [True, True]


def test_the_hub_leads_a_pull_request_once_its_machine_drives_it(ops: Ops) -> None:
    """`store.leading`, by which auto-fix leaves a conflict to the machine."""
    task, _session_id = ops.session()
    repo = _pull(ops, task)
    [(pull_id,)] = ops.desk.rows("SELECT id FROM hub.core_pull WHERE repo_id = %s", repo)

    def leading() -> bool:
        with transaction(ops.hub.pool) as connection:
            return store.leading(connection, pull_id)

    assert not leading()
    _sweep(ops, _now(ops))
    assert leading()
    _off(ops, task)
    assert not leading()


def _leading(ops: Ops, repo: str) -> bool:
    [(pull_id,)] = ops.desk.rows("SELECT id FROM hub.core_pull WHERE repo_id = %s", repo)
    with transaction(ops.hub.pool) as connection:
        return store.leading(connection, pull_id)


def test_a_draft_without_a_change_is_led_from_its_first_push_on(ops: Ops) -> None:
    """Review 1 of #2620: the machine has no job for an empty first commit, so its task keeps the rules of a task
    without the mode; a count of another head says nothing about this one."""
    task, _session_id = ops.session()
    repo = _pull(ops, task, changed_files=0)
    assert _enrol(ops) == 0
    assert _modes(ops, task) == []
    _set(ops, repo, head_sha="d" * 40)  # the first push, read with a change
    assert _enrol(ops) == 1


def test_auto_fix_keeps_the_conflicts_the_machine_gives_no_job_for(ops: Ops) -> None:
    """Both reviews of #2620: a head on which the machine asked the person for a reason a conflict does not end
    (`no_push`, `rounds`), as the task's pull request and as one of its others. A pull request that waits for a person
    gets its conflict job from the machine (ADR-3398)."""
    task, _session_id = ops.session()
    repo = _pull(ops, task)
    _sweep(ops, _now(ops))
    assert _leading(ops, repo)
    person_waits.wait(ops.desk, repo_id=repo)
    assert _leading(ops, repo)
    person_waits.end(ops.desk, repo_id=repo)
    kept = {"repo": REPO, "number": NUMBER, "head": HEAD, "step": "asked"}
    for reason, led in (("no_push", False), ("rounds", False), ("no_verdict", True), ("checks", True)):
        own = {**kept, "order": {"reason": reason}}
        for state in (own, {store.OTHERS: {store.key_of(REPO, NUMBER): own}}):
            ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(state), task)
            assert _leading(ops, repo) is led, (reason, state)
    # a question on an earlier head holds nothing
    earlier = {**kept, "head": "d" * 40, "order": {"reason": "no_push"}}
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(earlier), task)
    assert _leading(ops, repo)


def test_a_failed_read_of_the_tasks_to_lead_never_ends_the_pass(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The pass still decides every task that has the mode."""
    task, session = _on(ops)
    _pull(ops, task)
    _session(ops, session, "idle")

    def failing(_connection: Any) -> list[UUID]:
        raise RuntimeError("invented failure")

    monkeypatch.setattr(enrol, "wanted", failing)
    _sweep(ops, _now(ops))
    assert _state(ops, task).order is not None
    assert "coordinator.enrol reading the tasks failed" in caplog.text


@pytest.mark.parametrize("ended", ["time_limit", "runner"])
def test_a_light_run_only_its_time_limit_or_a_runner_ended_is_no_fix_job_yet(ops: Ops, ended: str) -> None:
    """Red before for `runner`: the fix job at once, for a check no change of the head broke."""
    task, session = ops.session()
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    now = _now(ops)
    ops.desk.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id, read_at)"
        " SELECT %s, org_id, repo_id, head_sha, 'check_run', 'unit', 'completed', 'cancelled', 91, now()"
        " FROM hub.core_pull WHERE repo_id = %s",
        str(uuid7()),
        repo,
    )
    _review(ops, repo, 1, "no_defect", comment=None, at=now, record=(task, session))
    details = {"check_details": {"not_started": [], "helpers": [], "time_limit": [], ended: [91]}}
    _checks(ops, repo, "failure", built=now, red=True, more=details)
    _sweep(ops, now)
    state = _state(ops, task)
    assert (state.order, state.wait_reason, state.limited) == (None, "rerun_pending", (91,))
    later = now + machine.RERUN_WAIT + timedelta(minutes=1)
    _checks(ops, repo, "failure", built=later, red=True, more=details)
    _sweep(ops, later)
    ordered = _state(ops, task).order
    assert ordered is not None
    assert ordered.kind == "fix_checks"


def test_a_second_start_the_hub_carried_out_late_has_its_own_time(ops: Ops) -> None:
    """From the recorded starts (`prflow.live.restarted`). Red before: the fix job 15 minutes after the first loss, six
    minutes after the start."""
    task, session = ops.session()
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    now, minute = _now(ops), timedelta(minutes=1)
    ops.desk.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id, read_at)"
        " SELECT %s, org_id, repo_id, head_sha, 'check_run', 'unit', 'completed', 'cancelled', 91, now()"
        " FROM hub.core_pull WHERE repo_id = %s",
        str(uuid7()),
        repo,
    )
    _review(ops, repo, 1, "no_defect", comment=None, at=now, record=(task, session))
    details = {"check_details": {"not_started": [], "helpers": [], "time_limit": [91]}}

    def swept(later: timedelta) -> machine.State:
        _checks(ops, repo, "failure", built=now + later, red=True, more=details)
        _sweep(ops, now + later)
        found: machine.State = _state(ops, task)
        return found

    assert swept(timedelta()).limited == (91,)
    _start(ops, repo, "ci_recover", now + 10 * minute, records="true", reason="time_limit")
    waiting = swept(16 * minute)
    assert (waiting.order, waiting.wait_reason) == (None, "rerun_pending")
    assert waiting.wait_until is not None
    assert format_time(waiting.wait_until) == format_time(now + 10 * minute + machine.RERUN_WAIT)
    ordered = swept(26 * minute).order
    assert ordered is not None
    assert ordered.kind == "fix_checks"


def test_light_checks_nobody_starts_get_a_job_after_the_light_wait(ops: Ops) -> None:
    """Red before: after 6 hours."""
    task, session = ops.session()
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    now = _now(ops)
    _review(ops, repo, 1, "no_defect", comment=None, at=now, record=(task, session))
    orders = []
    for later in (timedelta(), machine.LIGHT_WAIT - timedelta(minutes=1), machine.LIGHT_WAIT + timedelta(minutes=1)):
        _checks(ops, repo, "none", built=now + later, light_missing=True)
        _sweep(ops, now + later)
        orders.append(_state(ops, task).order)
    assert orders[:2] == [None, None]
    assert orders[2] is not None
    assert (orders[2].kind, orders[2].reason) == ("ask", "checks")


def _start(
    ops: Ops, repo: str, kind: str, at: datetime, *, claimed: bool = True, head: str = HEAD, **detail: str
) -> None:
    """A start of the light checks, or the question about a lost one, as the flow records it."""
    key = UUID(str(uuid7())).hex * 2
    ops.desk.execute(
        "INSERT INTO hub.core_pull_intent (id, org_id, repo_id, number, head_sha, kind, key, mode, detail, recorded_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, 'live', %s, %s)",
        *(str(uuid7()), ops.desk.org, repo, NUMBER, head, kind, key, Jsonb({"cycle": "0", **detail}), at),
    )
    if claimed:
        ops.desk.execute(
            "INSERT INTO hub.core_pull_intent_run (id, org_id, key, outcome, ran_at)"
            " VALUES (%s, %s, %s, 'claimed', %s)",
            *(str(uuid7()), ops.desk.org, key, at),
        )


def test_light_checks_whose_start_and_recovery_were_lost_get_a_job_at_once(ops: Ops) -> None:
    """The flow asked `ci_lost`, which nobody carried out. Red on the old state: the job came after 6 hours."""
    task, session = ops.session()
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    now, minute = _now(ops), timedelta(minutes=1)
    _review(ops, repo, 1, "no_defect", comment=None, at=now, record=(task, session))

    def swept(later: timedelta) -> machine.State:
        _checks(ops, repo, "none", built=now + later, light_missing=True)
        _sweep(ops, now + later)
        found: machine.State = _state(ops, task)
        return found

    _start(ops, repo, "ci_dispatch", now, records="true")
    waiting = swept(minute)
    assert (waiting.step, waiting.order, waiting.wait_reason) == ("checks", None, "light_missing")
    assert waiting.wait_until == waiting.stuck_since + machine.LIGHT_WAIT  # type: ignore[operator]
    _start(ops, repo, "ci_recover", now + 11 * minute, records="true", no_run="true")
    # what another head, an earlier open cycle or another question recorded counts nothing
    _start(ops, repo, "ask", now, claimed=False, reason="ci_lost", head="d" * 40)
    _start(ops, repo, "ask", now, claimed=False, reason="ci_lost", cycle="1")
    _start(ops, repo, "ask", now, claimed=False, reason="light_not_started")
    recovered = swept(20 * minute)
    assert recovered.order is None
    assert recovered.wait_until is not None
    assert abs(recovered.wait_until - (now + 26 * minute)) < timedelta(milliseconds=2)
    _start(ops, repo, "ask", now + 21 * minute, claimed=False, reason="ci_lost")
    asked = swept(22 * minute).order
    assert asked is not None
    assert (asked.kind, asked.reason) == ("ask", "checks")
    # a run came after all: the job no session got is withdrawn, and the head waits for its checks
    _checks(ops, repo, "pending", built=now + 23 * minute)
    _sweep(ops, now + 23 * minute)
    runs = _state(ops, task)
    assert (runs.step, runs.order, runs.wait_reason) == ("checks", None, "checks_pending")


def test_the_step_alone_orders_the_job_of_a_noted_lost_start(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """What the flow does after it recorded `ci_lost` (`prflow.jobs.sweep`): it notes the pull request, and the job
    `coordinator.step` alone orders the job. No build and no pass of `coordinator.sweep` comes after the question."""
    task, session = ops.session()
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    now, minute = _now(ops), timedelta(minutes=1)
    _review(ops, repo, 1, "no_defect", comment=None, at=now, record=(task, session))
    _start(ops, repo, "ci_dispatch", now, records="true")
    _start(ops, repo, "ci_recover", now + 11 * minute, records="true", no_run="true")
    _checks(ops, repo, "none", built=now + 20 * minute, light_missing=True)
    _sweep(ops, now + 20 * minute)
    assert _state(ops, task).order is None
    monkeypatch.setattr(noted, "NOTED", noted.Noted())
    monkeypatch.setattr(jobs, "_stepped", {})
    monkeypatch.setattr(jobs, "_waiting", {})
    at = now + 21 * minute
    context = SimpleNamespace(pool=ops.hub.pool, clock=lambda: at, config=ops.hub.app.state.hub.config)
    _start(ops, repo, "ask", at, claimed=False, reason="ci_lost")
    jobs.step_noted(context)
    assert _state(ops, task).order is None  # the question alone wakes nothing
    noted.note_pull((UUID(repo), NUMBER))
    jobs.step_noted(context)
    asked = _state(ops, task).order
    assert asked is not None
    assert (asked.kind, asked.reason) == ("ask", "checks")


def test_auto_fix_never_orders_a_conflict_the_machine_ordered(ops: Ops) -> None:
    """Review 1 of #2659: the machine asked, or the head lost its change, after the conflict was ordered on it."""
    task, _session_id = ops.session()
    repo = _pull(ops, task, mergeable="conflict")
    _sweep(ops, _now(ops))
    assert _driver(ops, task)["order"]["kind"] == "conflict"
    _set(ops, repo, changed_files=0)
    assert _leading(ops, repo)
    asked = {"repo": REPO, "number": NUMBER, "head": HEAD, "step": "asked", "conflict_given": True}
    kept = {**asked, "order": {"reason": "no_push"}}
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(kept), task)
    assert _leading(ops, repo)
    # another head without a change: the machine gives it no job, so auto-fix orders its conflict
    _set(ops, repo, head_sha="d" * 40, changed_files_head="d" * 40)
    assert not _leading(ops, repo)


@pytest.mark.parametrize("state", ["ordered", "handed", "taken"])
def test_the_machine_waits_for_an_order_auto_fix_gave_before(ops: Ops, state: str) -> None:
    task, session = ops.session()
    repo = _pull(ops, task, mergeable="conflict")
    _session(ops, session, "idle")
    ops.desk.execute(
        "INSERT INTO hub.pr_fix (id, pull_id, org_id, task_id, head_sha, base_sha, base_ref, state, ordered_at)"
        " SELECT %s, id, org_id, %s, head_sha, %s, 'develop', %s, now() FROM hub.core_pull WHERE repo_id = %s",
        str(uuid7()),
        task,
        "b" * 40,
        state,
        repo,
    )
    _sweep(ops, _now(ops))
    waiting = _state(ops, task)
    assert (waiting.order, waiting.wait_reason) == (None, "auto_fix")
    ops.desk.execute("UPDATE hub.pr_fix SET state = 'lost', ended_at = now()")
    _sweep(ops, _now(ops))
    ordered = _state(ops, task).order
    assert ordered is not None
    assert ordered.kind == "conflict"


def test_the_machine_leaves_a_conflict_auto_fix_decides_right_now(ops: Ops) -> None:
    """Auto-fix holds the pull request's lock while it decides, so the machine orders nothing beside it."""
    task, session = ops.session()
    repo = _pull(ops, task, mergeable="conflict")
    _session(ops, session, "idle")
    [(pull_id,)] = ops.desk.rows("SELECT id FROM hub.core_pull WHERE repo_id = %s", repo)
    with transaction(ops.hub.pool) as connection:
        connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (autofix.PULL_LOCK, str(pull_id)))
        _sweep(ops, _now(ops))
        assert _state(ops, task).order is None
    _sweep(ops, _now(ops))
    assert _state(ops, task).order is not None


def _shared(ops: Ops) -> tuple[str, str, str]:
    """Two tasks in the mode that both name the same pull request in its title; neither is responsible yet."""
    first, session = _on(ops)
    second, other = _on(ops)
    repo = _pull(ops, first)
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at) VALUES (%s, %s, %s, %s, %s,"
        " 'title', now())",
        str(uuid7()),
        ops.desk.org,
        repo,
        NUMBER,
        second,
    )
    for one in (session, other):
        _session(ops, one, "idle")
    return first, second, repo


@pytest.mark.parametrize("responsible", [0, 1, None], ids=["first", "second", "none"])
def test_two_tasks_never_drive_the_same_pull_request(ops: Ops, responsible: int | None) -> None:
    """Both reviews of #2580: each task in the mode got the pull request's jobs."""
    first, second, repo = _shared(ops)
    tasks = (first, second)
    driving = max(tasks) if responsible is None else tasks[responsible]
    if responsible is not None:
        _set(ops, repo, responsible_task=driving)
    [idle] = [task for task in tasks if task != driving]
    _sweep(ops, _now(ops))
    assert _state(ops, driving).order is not None
    left = _state(ops, idle)
    assert (left.step, left.order, left.start_reason) == ("start", None, "not_tied")
    assert len(_jobs(ops)) == 1  # and no hand-back: the pull request is driven
    assert _leading(ops, repo)  # whichever of the two drives it
    # no job of the hub continues the other task, so its early turn end is answered as without the mode
    condition = f"SELECT {store.normal_turns('tm.task_id')} FROM hub.task_mode tm WHERE task_id = %s"
    assert ops.desk.rows(condition, idle) == [(True,)]
    assert ops.desk.rows(condition, driving) == [(False,)]
    # the driving task leaves the mode: the other one takes over
    _off(ops, driving)
    _sweep(ops, _now(ops))
    assert _state(ops, idle).order is not None


def test_a_start_that_is_late_is_logged_audited_and_named_once(ops: Ops, caplog: pytest.LogCaptureFixture) -> None:
    """The addendum "A review needs no fresh read" of ADR-1417: no run of the light checks after a clean Review 1."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    _review(ops, repo, 1, "no_defect", comment=None, at=now, record=(task, session))
    _checks(ops, repo, "none", built=now, light_missing=True)
    _sweep(ops, now)
    assert _state(ops, task).late is None
    after = now + machine.LATE_AFTER + timedelta(minutes=1)
    _checks(ops, repo, "none", built=after, light_missing=True)
    caplog.clear()
    _sweep(ops, after)
    _sweep(ops, after + timedelta(minutes=1))
    assert _state(ops, task).late == "light_missing"
    rows = [row[3]["reason"] for row in audit_rows(ops.desk, "task.mode_driver") if "reason" in row[3]]
    assert rows.count("light_late") == 1
    assert [record.message for record in caplog.records if "light_late" in record.message] == [
        f"coordinator task={task} pull={REPO}#{NUMBER} light_late cause=light_missing"
    ]


def test_a_pending_status_of_a_stopped_controller_ends_no_late_start(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-3419: where the platform runs the light checks, `agent/ci` posted before the Review 1 only says that the
    controller had seen the head, and one pending for `PENDING_FOR_S` without a change that it stopped: the start stays
    late until the checks have begun."""
    monkeypatch.setattr(light, "PLATFORM", {REPO.lower(): ("checks",)})
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    _review(ops, repo, 1, "no_defect", comment=None, at=now, record=(task, session))

    def posted(at: datetime) -> None:
        ops.desk.execute(
            "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, github_id, started_at,"
            " read_at) SELECT gen_random_uuid(), org_id, id, %s, 'status', %s, 'pending', 5, %s, %s FROM hub.core_repo"
            " WHERE id = %s ON CONFLICT (repo_id, head_sha, kind, workflow, name) DO UPDATE"
            " SET started_at = EXCLUDED.started_at",
            HEAD,
            light.STATUS,
            at,
            at,
            repo,
        )

    def late(at: datetime) -> str | None:
        _checks(ops, repo, "none", built=at, light_missing=True)
        _sweep(ops, at)
        found: str | None = _state(ops, task).late
        return found

    posted(now - timedelta(minutes=1))
    assert late(now) is None
    after = now + machine.LATE_AFTER + timedelta(minutes=1)
    assert late(after) == "light_missing"
    posted(after)
    assert late(after + timedelta(minutes=1)) is None
    assert late(after + timedelta(seconds=light_begun.PENDING_FOR_S)) == "light_missing"


def test_a_running_check_run_of_the_controller_ends_a_late_start(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """ADR-871 section 10: where the controller reports check runs alone, `agent/ci` has no status. A queued run and one
    of another App leave the start late, the App's own running one ends it. Red on the old state: only a status did."""
    monkeypatch.setattr(light, "PLATFORM", {REPO.lower(): ("checks",)})
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    _review(ops, repo, 1, "no_defect", comment=None, at=now, record=(task, session))
    ops.desk.execute("UPDATE hub.core_repo SET github_id = 7 WHERE id = %s", repo)
    target = handoff.Repo(UUID(str(repo)), UUID(str(ops.desk.org)), None, frozenset())
    own = display.app()[0]

    def deliver(run: int, status: str, at: datetime, app: int) -> None:
        check = handoff.Check("check_run", HEAD, light.STATUS, status, None, run, at, None, at, None)
        with transaction(ops.hub.pool) as connection:
            assert handoff.write_check(connection, target, check, at)
        ops.desk.execute(
            "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, app_id, status, fact_digest, seq, as_of,"
            " written_at, source, owner) VALUES (%s, 7, %s, %s, %s, %s, sha256('f'), 1, %s, now(), 'delivery', %s)",
            run,
            HEAD,
            light.STATUS,
            app,
            status,
            at,
            REPO.split("/")[0].lower(),
        )

    def late(at: datetime) -> str | None:
        _checks(ops, repo, "none", built=at, light_missing=True)
        _sweep(ops, at)
        found: str | None = _state(ops, task).late
        return found

    after = now + machine.LATE_AFTER + timedelta(minutes=1)
    deliver(5, "queued", after, own)
    assert late(after + timedelta(minutes=1)) == "light_missing"
    deliver(6, "in_progress", after, own + 1)
    assert late(after + timedelta(minutes=2)) == "light_missing"
    deliver(7, "in_progress", after, own)
    assert late(after + timedelta(minutes=3)) is None


BOTH = ["platform-pr-check", "platform-static"]
FILES = [f".github/workflows/{name}.yml" for name in BOTH]


@pytest.mark.parametrize(
    ("repo", "delivered", "kept", "built", "absent"),
    [
        # the platform runs the checks: the aggregate status of its controller, whatever other status lies on the head
        ("DFXswiss/backend", {}, None, None, True),
        ("DFXswiss/backend", {"statuses": ["agent/migrations", "agent/hub"]}, None, None, True),
        ("DFXswiss/backend", {"workflows": ["agent/ci"]}, None, None, True),
        ("DFXswiss/backend", {"statuses": ["agent/hub", "agent/ci"]}, None, None, False),
        # GitHub runs them: the usable facts of the head
        (REPO, {}, {"light_missing": True}, None, True),
        ("DFXswiss/agent", {"workflows": BOTH}, {"light_missing": True}, None, True),
        (REPO, {}, {"light_missing": False}, None, False),
        # without usable facts, as while the reader is throttled: every light workflow by its name or its file
        ("DFXswiss/agent", {"workflows": ["another workflow"]}, None, {"fork": False}, True),
        ("DFXswiss/agent", {"workflows": BOTH}, None, {"fork": False}, False),
        ("DFXswiss/agent", {"workflows": BOTH[:1]}, None, {"fork": False}, True),
        ("DFXswiss/agent", {"statuses": BOTH}, None, {"fork": False}, True),
        ("DFXswiss/agent", {"files": FILES}, None, {"fork": False}, False),
        ("DFXswiss/agent", {"workflows": BOTH[:1], "files": FILES[1:]}, None, {"fork": False}, False),
        ("DFXswiss/agent", {"files": [".github/workflows/other.yml"]}, None, {"fork": False}, True),
        # a run whose workflow nobody named yet: not known, whatever other run the mirror names
        ("DFXswiss/agent", {"workflows": [""]}, None, {"fork": False}, False),
        ("DFXswiss/agent", {"workflows": [""], "files": [".github/workflows/other.yml"]}, None, {"fork": False}, False),
        ("DFXswiss/agent", {}, {"light_missing": False, "light_unread": True}, None, True),
        ("DFXswiss/agent", {"workflows": BOTH}, {"light_missing": True, "light_unread": True}, None, False),
        (REPO, {}, None, {"fork": False}, False),
        # the hub starts none for a fork, a draft a person holds, or while it does not know
        ("DFXswiss/agent", {}, None, None, False),
        ("DFXswiss/agent", {}, None, {"fork": True}, False),
        (REPO, {}, {"light_missing": True, "fork": True}, None, False),
        (REPO, {}, {"light_missing": True, "draft_hold": "held"}, None, False),
    ],
)
def test_the_light_checks_are_absent_only_where_the_hub_knows_it(
    repo: str,
    delivered: dict[str, list[str]],
    kept: dict[str, Any] | None,
    built: dict[str, Any] | None,
    absent: bool,
) -> None:
    assert store.light_absent(repo, store.Delivered(**delivered), kept, built or kept) is absent


def test_a_late_light_check_is_found_while_the_reader_is_throttled(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """The facts grow old while the reader is throttled. A delivered status does not hide the late start; a delivered
    run ends it while its workflow has no name, and the mirror's workflow run of its check suite tells which one it is,
    also when the two arrive out of order."""
    monkeypatch.setattr(light, "LIGHT", {REPO: ("platform-static.yml",)})
    monkeypatch.setattr(light, "RUNS", {REPO: ("platform-static",)})
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task)
    _session(ops, session, "idle")
    _review(ops, repo, 1, "no_defect", comment=None, at=now, record=(task, session))
    _checks(ops, repo, "none", built=now, light_missing=True)
    _sweep(ops, now)
    ops.desk.execute(
        "UPDATE hub.core_repo SET reader = 'throttled', reconcile_seconds = NULL, reader_reset_at = %s,"
        " github_id = 7 WHERE id = %s",
        now + timedelta(hours=1),
        repo,
    )
    target = handoff.Repo(UUID(str(repo)), UUID(str(ops.desk.org)), None, frozenset())

    owner = REPO.split("/")[0]

    def deliver(name: str, run: int | None = None, app: str = "github-actions") -> None:
        """A status, or the check run `run` of the check suite of the same number, which the mirror takes as well."""
        kind = "status" if run is None else "check_run"
        check = handoff.Check(kind, HEAD, name, "queued", None, run or 1, None, None, now, run)
        with transaction(ops.hub.pool) as connection:
            assert handoff.write_check(connection, target, check, now)
        if run is not None:
            ops.desk.execute(
                "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, suite_id, app_slug, status,"
                " fact_digest, seq, as_of, written_at, source, owner) VALUES (%s, 7, %s, %s, %s, %s, 'queued',"
                " sha256('f'), 1, now(), now(), 'delivery', %s)",
                run,
                HEAD,
                name,
                run,
                app,
                owner,
            )

    def mirrored(suite: int, file: str) -> None:
        ops.desk.execute(
            "INSERT INTO hub.gh_workflow_run (id, repository_id, head_sha, attempt, workflow_file, check_suite_id,"
            " status, linked_numbers, fact_digest, seq, as_of, written_at, source, owner) VALUES (%s, 7, %s, 1, %s, %s,"
            " 'queued', '{}', sha256('f'), 1, now(), now(), 'delivery', %s)",
            suite,
            HEAD,
            f".github/workflows/{file}",
            suite,
            owner,
        )

    after = now + machine.LATE_AFTER + timedelta(minutes=1)

    def late(minutes: int) -> str | None:
        _sweep(ops, after + timedelta(minutes=minutes))
        found: str | None = _state(ops, task).late
        return found

    deliver("agent/hub")
    assert late(0) == "light_missing"
    deliver("cancel", 5)
    assert ops.desk.rows("SELECT workflow FROM hub.core_check WHERE kind = 'check_run'") == [("",)]
    assert late(1) is None
    mirrored(5, "other.yml")  # the run was another workflow's
    assert late(2) == "light_missing"
    deliver("scan", 6, app="another-app")  # has no workflow, so it hides nothing
    assert late(3) == "light_missing"
    deliver("static", 7)  # its workflow run comes later: not known, although the mirror names the other run
    assert late(4) is None
    mirrored(7, "platform-static.yml")
    assert late(5) is None


def test_a_review_1_newer_than_a_person_s_hold_ends_it_for_a_late_start() -> None:
    kept = {"light_missing": True, "draft_hold": "held", "draft_held_at": "2026-12-26T20:00:00Z"}
    held_at = datetime(2026, 12, 26, 20, tzinfo=UTC)
    none = store.Delivered()
    assert store.light_absent(REPO, none, kept, kept, held_at + timedelta(minutes=1)) is True
    assert store.light_absent(REPO, none, kept, kept, held_at - timedelta(minutes=1)) is False
    unavailable = {**kept, "draft_hold": "unavailable"}
    assert store.light_absent(REPO, none, unavailable, unavailable, held_at) is False
