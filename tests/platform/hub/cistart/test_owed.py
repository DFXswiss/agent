"""U-HUB-cistart (ADR-3419): a reviewed head whose light checks the CI controller never started gets its start from the
hub, and gets it again until the checks are there.

The case is DFXswiss/backend#7269 of 2026-12-27: Review 1 clean and carried to the head, no conflict, no status of the
checks, no start; the hub named the head late and ordered nothing until a person did.

Red on the old state: no job orders a start, so `hub.ci_start` stays empty in every case that expects one."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest

from agent_hub.cicontrol import PLAN_JOB
from agent_hub.cistart import jobs, store
from agent_hub.coordinator import light, light_begun
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.dfx_app import display
from agent_hub.features import CI_START_ACTION
from tests.platform.hub.cistart.support import MANY, RECORD_ROW, REVIEW_ROW, device_end, device_open, estate, plan
from tests.platform.hub.cistart.test_owed_timing import MINE, OWING
from tests.platform.hub.contexts.support import Checkpoints, error
from tests.platform.hub.contexts.test_pr_watch_outcomes import context_of
from tests.platform.hub.merging.support import HEAD, pull, repo_id
from tests.platform.hub.tasks.support import audit_rows

BACKEND, AGENT = "dfxswiss/backend", "dfxswiss/agent"
NAMES = ["checks", "format"]
NUMBER = 7269
CARRIED = (
    "INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, run,"
    " passes, models, blockers, todos, hints, carried_from, carried_head, carried_proof) SELECT gen_random_uuid(),"
    " r.org_id, r.wg_id, r.repo_id, r.number, 'carried_review', %s, r.session_id, r.task_id, now(), r.run, r.passes,"
    " r.models, 0, 0, 0, r.id, r.head_sha, 'lists' FROM hub.pull_record r WHERE r.id = %s RETURNING id"
)
"""The copy of a clean review for a later head, as `records.store.INSERT_CARRIED` writes it."""


def _scene(checkpoints: Checkpoints, *, repo: str = BACKEND, carried: bool = False, age: int = 180) -> str:
    """Pull request `NUMBER` of `repo` open at `HEAD`, its clean Review 1 `age` seconds old, recorded for the head or
    carried to it from another one; the repository's row."""
    desk = checkpoints.outbox.desk
    pull(checkpoints, NUMBER, name=repo)
    ident = repo_id(checkpoints, name=repo)
    record = desk.rows(RECORD_ROW, "9" * 40 if carried else HEAD, 0, ident, NUMBER)[0][0]
    if carried:
        record = desk.rows(CARRIED, HEAD, record)[0][0]
    desk.execute(REVIEW_ROW, None, record, HEAD, "no_defect", 0, ident, NUMBER)
    at = checkpoints.outbox.hub.clock() - timedelta(seconds=age)
    desk.execute("UPDATE hub.core_review SET at = %s WHERE repo_id = %s AND number = %s", at, ident, NUMBER)
    _set(checkpoints, ident, review1_result="no_defect", review1_head_sha=HEAD, review1_count=1)
    return ident


def _set(checkpoints: Checkpoints, repo: str, **values: Any) -> None:
    for column, value in values.items():
        checkpoints.outbox.desk.execute(
            f"UPDATE hub.core_pull SET {column} = %s WHERE repo_id = %s AND number = %s", value, repo, NUMBER
        )


def _status(checkpoints: Checkpoints, repo: str, name: str, *, final: str | None = None, ago: int = 0) -> None:
    """The status `name` of the head, as GitHub's delivery brings it: pending or `final`, posted `ago` seconds ago."""
    at = checkpoints.outbox.hub.clock() - timedelta(seconds=ago)
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id,"
        " started_at, read_at) SELECT gen_random_uuid(), org_id, id, %s, 'status', %s, %s, %s, 5, %s, now()"
        " FROM hub.core_repo WHERE id = %s ON CONFLICT (repo_id, head_sha, kind, workflow, name) DO UPDATE"
        " SET status = EXCLUDED.status, conclusion = EXCLUDED.conclusion, started_at = EXCLUDED.started_at",
        HEAD,
        name,
        "completed" if final else "pending",
        final,
        at,
        repo,
    )


def _ended(checkpoints: Checkpoints, state: str, *, created: int, ended: int) -> None:
    """A start of the head that was created and ended so many seconds ago."""
    now, scene = checkpoints.outbox.hub.clock(), checkpoints.scene
    checkpoints.outbox.desk.execute(
        "INSERT INTO hub.ci_start (id, org_id, wg_id, repo, number, head_sha, checks, state, reason, created_at,"
        " ended_at, device_id) VALUES (gen_random_uuid(), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, gen_random_uuid())",
        str(scene.org),
        str(scene.wg),
        BACKEND,
        NUMBER,
        HEAD,
        NAMES,
        state,
        "unknown_check" if state == "refused" else None,
        now - timedelta(seconds=created),
        now - timedelta(seconds=ended),
    )


def _by_hub(checkpoints: Checkpoints) -> tuple[int, int]:
    """The starts the hub ordered itself and their audit rows."""
    desk = checkpoints.outbox.desk
    starts = desk.rows("SELECT count(*) FROM hub.ci_start WHERE actor_id IS NULL")[0][0]
    rows = desk.rows("SELECT count(*) FROM hub.audit WHERE action = %s AND actor_kind = 'hub'", store.AUDIT)[0][0]
    return int(starts), int(rows)


def _pass(checkpoints: Checkpoints, after: int = 0) -> int:
    """One pass of the job `after` seconds later."""
    checkpoints.outbox.hub.clock.advance(after)
    return jobs.sweep(context_of(checkpoints))


def _starts(checkpoints: Checkpoints) -> int:
    return int(checkpoints.outbox.desk.rows("SELECT count(*) FROM hub.ci_start")[0][0])


@pytest.mark.parametrize("carried", [False, True], ids=["recorded", "carried"])
def test_a_reviewed_head_without_its_light_checks_gets_their_start(checkpoints: Checkpoints, carried: bool) -> None:
    """The start stands in the workgroup of the responsible task and is audited as the hub's own; the device reads it in
    `automatic` without names, from which a controller starts the light checks of the base's definition and no heavy
    one, and in `starts` with the names, the only list a controller from before `automatic` reads; the Agent API shows
    it without an actor. Red on the old state: `starts` was empty, so such a controller never took a start of the hub
    (2026-12-28)."""
    desk, scene = checkpoints.outbox.desk, checkpoints.scene
    _scene(checkpoints, carried=carried)
    assert _pass(checkpoints) == 1
    assert desk.rows(
        "SELECT wg_id::text, repo, number, head_sha, checks, actor_id, state FROM hub.ci_start",
    ) == [(str(scene.wg), BACKEND, NUMBER, HEAD, NAMES, None, "open")]
    assert audit_rows(desk, store.AUDIT)[0][3] == {"event": "requested", "state": "open", "reason": None, "checks": 2}
    assert desk.rows("SELECT actor_kind, actor_id FROM hub.audit WHERE action = %s", store.AUDIT) == [("hub", None)]
    status, page = device_open(checkpoints)
    assert (status, page["cut"]) == (200, False)
    [start] = page["automatic"]
    assert set(start) == {"id", "repo", "number", "head_sha", "created_at"}
    assert page["starts"] == [{**start, "checks": NAMES}]
    assert (start["repo"], start["number"], start["head_sha"]) == (BACKEND, NUMBER, HEAD)
    for _asked in range(2):  # the repeat of a lost answer says again that the hub ordered it
        assert device_end(checkpoints, start["id"], "taken") == (200, {"state": "taken", "automatic": True})
    query = {"repo": BACKEND, "number": str(NUMBER)}
    checkpoints.outbox.hub.clock.advance(1)
    status, page = error(scene.reader.browser.get(f"/v1/workgroups/{scene.wg}/ci-starts", params=query))
    assert (status, page["starts"][0]["actor_id"], page["starts"][0]["state"]) == (200, None, "taken")


def test_the_start_is_ordered_again_until_the_checks_are_there(checkpoints: Checkpoints) -> None:
    """One order at a time: a start nobody takes is ordered again after it expired, a taken one that brought no status
    after `AGAIN_AFTER_S`, a refused one after an hour; the final status `agent/ci` ends it for good."""
    repo = _scene(checkpoints)
    assert [_pass(checkpoints), _pass(checkpoints, 60), _pass(checkpoints, store.OPEN_FOR_S - 120)] == [1, 0, 0]
    assert _pass(checkpoints, 120) == 1  # expired: nobody took it
    ident = device_open(checkpoints)[1]["automatic"][0]["id"]
    assert device_end(checkpoints, ident, "taken")[0] == 200
    assert [_pass(checkpoints, 60), _pass(checkpoints, jobs.AGAIN_AFTER_S)] == [0, 1]  # taken without a status
    ident = device_open(checkpoints)[1]["automatic"][0]["id"]
    assert device_end(checkpoints, ident, "refused", "unknown_check")[0] == 200
    assert [_pass(checkpoints, jobs.AGAIN_AFTER_S + 60), _pass(checkpoints, store.OPEN_FOR_S)] == [0, 1]
    _status(checkpoints, repo, light.STATUS, final="success")
    assert _pass(checkpoints, 3 * store.OPEN_FOR_S) == 0
    assert _starts(checkpoints) == 4


@pytest.mark.parametrize(
    ("state", "created", "ended", "orders"),
    [
        ("taken", 599 + 3570, 599, 0),  # created at 10:00, taken at 10:59:30: not before 11:09:30
        ("taken", 600 + 3570, 600, 1),
        ("refused", 3599 + 3540, 3599, 0),  # refused at 10:59: not before 11:59
        ("refused", 3600 + 3540, 3600, 1),
        ("refused", 2 * store.OPEN_FOR_S - 1, store.OPEN_FOR_S - 1, 0),  # ended in the last second it was open
    ],
)
def test_the_wait_after_an_ended_start_counts_from_its_end(
    checkpoints: Checkpoints, state: str, created: int, ended: int, orders: int
) -> None:
    """Red on the old state: a start created more than an hour ago was not looked at, however late it ended."""
    _scene(checkpoints, age=4 * store.OPEN_FOR_S)
    _ended(checkpoints, state, created=created, ended=ended)
    assert (_pass(checkpoints), _starts(checkpoints)) == (orders, 1 + orders)


BOUND = light_begun.PENDING_FOR_S


@pytest.mark.parametrize(
    ("age", "ago", "final", "orders"),
    [
        (180, 179, None, 0),  # posted after the Review 1: the controller took it up
        (180, 180, None, 1),  # posted before it: the controller had only seen the head
        (180, 3600, None, 1),
        (2 * BOUND, BOUND - 1, None, 0),  # a running check may still be silent
        (2 * BOUND, BOUND, None, 1),  # no check runs that long: the controller stopped
        (180, 179, "failure", 0),  # a final one after the Review 1: the checks ran
        (180, 180, "success", 1),  # one from before it says nothing about the checks the review releases
        (180, 3600, "failure", 1),
        (2 * BOUND, BOUND, "success", 0),  # a final one stays, however old
    ],
)
def test_a_status_counts_as_begun_only_after_the_review_and_a_pending_one_for_a_time(
    checkpoints: Checkpoints, age: int, ago: int, final: str | None, orders: int
) -> None:
    """Red on the old state: any `agent/ci` on the head ended the orders, so a head rested whose controller had posted
    it and stopped."""
    repo = _scene(checkpoints, age=age)
    _status(checkpoints, repo, light.STATUS, final=final, ago=ago)
    assert (_pass(checkpoints), _starts(checkpoints)) == (orders, orders)


def _begun(checkpoints: Checkpoints, repo: str) -> bool:
    """What the alarm `light_late` reads (`light_begun.has_begun`)."""
    hub = checkpoints.outbox.hub
    with transaction(hub.pool) as connection:
        return light_begun.has_begun(connection, UUID(str(repo)), NUMBER, hub.clock(), records=True)


@pytest.mark.parametrize("carried", [False, True], ids=["recorded", "carried"])
def test_checks_that_ended_before_the_review_bring_one_taken_order_and_no_more(
    checkpoints: Checkpoints, carried: bool
) -> None:
    """The controller starts no check again that passed on the head, so the order brings no new status: the order it
    took after the review ends the wait and the alarm for good, whether the review was recorded or carried."""
    repo = _scene(checkpoints, carried=carried)
    _status(checkpoints, repo, light.STATUS, final="success", ago=3600)
    assert (_pass(checkpoints), _begun(checkpoints, repo)) == (1, False)
    ident = device_open(checkpoints)[1]["automatic"][0]["id"]
    assert device_end(checkpoints, ident, "taken")[0] == 200
    assert _begun(checkpoints, repo) is True
    assert [_pass(checkpoints, jobs.AGAIN_AFTER_S + 60), _pass(checkpoints, 3 * store.OPEN_FOR_S)] == [0, 0]
    assert _starts(checkpoints) == 1


OWN_APP = display.app()[0]


def _run(
    checkpoints: Checkpoints, repo: str, ident: int, status: str, *, ago: int = 0, app: int | None = OWN_APP
) -> None:
    """The check run `ident` of the aggregate's name as the mirror keeps GitHub's delivery: `status` since `ago`
    seconds, of the App `app`."""
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.core_repo SET github_id = 7 WHERE id = %s", repo)
    desk.execute(
        "INSERT INTO hub.gh_check_run (id, repository_id, head_sha, name, suite_id, app_id, status, conclusion,"
        " fact_digest, seq, as_of, written_at, source, owner) VALUES (%s, 7, %s, %s, 3, %s, %s, %s, sha256('f'), 1, %s,"
        " now(), 'delivery', %s) ON CONFLICT (id, owner) DO UPDATE SET status = EXCLUDED.status,"
        " conclusion = EXCLUDED.conclusion, as_of = EXCLUDED.as_of",
        ident,
        HEAD,
        light.STATUS,
        app,
        status,
        "success" if status == "completed" else None,
        checkpoints.outbox.hub.clock() - timedelta(seconds=ago),
        BACKEND.split("/", maxsplit=1)[0],
    )


@pytest.mark.parametrize(
    ("age", "ago", "status", "orders"),
    [
        (180, 100, "queued", 1),  # it waits, for room or for the review: nothing has begun
        (180, 179, "in_progress", 0),
        (180, 3600, "in_progress", 0),  # it began before the Review 1, by an admin's start, and still runs
        (2 * BOUND, BOUND, "in_progress", 0),  # it runs for more than two hours: its start stays while its words change
        (3 * BOUND, 5 * BOUND, "in_progress", 0),  # both
        (180, 179, "completed", 0),
        (180, 180, "completed", 1),  # says nothing about the checks the review releases
        (2 * BOUND, BOUND, "completed", 0),
    ],
)
def test_a_running_check_run_has_begun_a_queued_one_never_and_an_ended_one_like_a_final_status(
    checkpoints: Checkpoints, age: int, ago: int, status: str, orders: int
) -> None:
    """ADR-871 section 10: the controller reports `agent/ci` as a check run alone. Red on the old state: the hub read
    the status only, so it ordered the start of running and finished checks again and again; then it held the start of
    a running check run against the times of a `pending` status, and ordered the start of what ran already."""
    repo = _scene(checkpoints, age=age)
    _run(checkpoints, repo, 5, status, ago=ago)
    assert _begun(checkpoints, repo) is (orders == 0)
    assert (_pass(checkpoints), _starts(checkpoints)) == (orders, orders)


def test_an_early_start_holds_the_order_back_only_while_it_runs(checkpoints: Checkpoints) -> None:
    """An admin's start past the review rule may name one light check only. While it runs nothing is ordered; once it is
    over, the aggregate waits for the others, a new `queued` check run, and the hub orders what the review released."""
    repo = _scene(checkpoints)
    _run(checkpoints, repo, 5, "in_progress", ago=3600)
    assert (_begun(checkpoints, repo), _pass(checkpoints)) == (True, 0)
    _run(checkpoints, repo, 5, "completed")
    _run(checkpoints, repo, 6, "queued")
    assert (_begun(checkpoints, repo), _pass(checkpoints)) == (False, 1)


@pytest.mark.parametrize("app", [OWN_APP + 1, None], ids=["another App", "no App named"])
def test_a_check_run_the_platform_s_app_did_not_write_says_nothing(checkpoints: Checkpoints, app: int | None) -> None:
    repo = _scene(checkpoints)
    _run(checkpoints, repo, 5, "completed", app=app)
    assert (_begun(checkpoints, repo), _pass(checkpoints)) == (False, 1)


def test_the_newest_check_run_decides_over_one_left_unfinished(checkpoints: Checkpoints) -> None:
    """A run a stopped controller left as running says nothing beside a newer one, whichever of them changed last; a
    foreign one above it is passed over."""
    repo = _scene(checkpoints)
    _run(checkpoints, repo, 5, "in_progress", ago=10)
    _run(checkpoints, repo, 6, "queued", ago=20)
    _run(checkpoints, repo, 7, "completed", app=OWN_APP + 1)
    assert _begun(checkpoints, repo) is False
    _run(checkpoints, repo, 6, "completed", ago=20)
    _run(checkpoints, repo, 5, "in_progress", ago=3 * BOUND)
    assert _begun(checkpoints, repo) is True


@pytest.mark.parametrize(
    ("status", "run", "begun"),
    [
        (None, "in_progress", True),
        (3600, "in_progress", True),  # the status stood before the repository's form of report changed
        (100, "queued", True),
        (3600, "queued", False),
    ],
)
def test_either_form_of_the_report_says_that_the_checks_began(
    checkpoints: Checkpoints, status: int | None, run: str, begun: bool
) -> None:
    """The setting `both`, or a head on which `reports` changed: a status posted `status` seconds ago and a run."""
    repo = _scene(checkpoints)
    if status is not None:
        _status(checkpoints, repo, light.STATUS, ago=status)
    _run(checkpoints, repo, 5, run, ago=100)
    assert (_begun(checkpoints, repo), _pass(checkpoints)) == (begun, 0 if begun else 1)


def test_a_check_run_that_ended_before_the_review_brings_one_taken_order_and_no_more(checkpoints: Checkpoints) -> None:
    repo = _scene(checkpoints)
    _run(checkpoints, repo, 5, "completed", ago=3600)
    assert (_pass(checkpoints), _begun(checkpoints, repo)) == (1, False)
    ident = device_open(checkpoints)[1]["automatic"][0]["id"]
    assert device_end(checkpoints, ident, "taken")[0] == 200
    assert _begun(checkpoints, repo) is True
    assert [_pass(checkpoints, jobs.AGAIN_AFTER_S + 60), _pass(checkpoints, 3 * store.OPEN_FOR_S)] == [0, 0]


def test_only_an_order_of_the_hub_taken_since_the_review_ends_that_wait(checkpoints: Checkpoints) -> None:
    """Neither an order taken before the review, nor a refused one, nor a member's start says that the controller judged
    the light checks the review released."""
    repo = _scene(checkpoints, age=2 * store.OPEN_FOR_S)
    _status(checkpoints, repo, light.STATUS, final="success", ago=4 * store.OPEN_FOR_S)
    _ended(checkpoints, "taken", created=3 * store.OPEN_FOR_S, ended=3 * store.OPEN_FOR_S - 60)
    _ended(checkpoints, "refused", created=store.OPEN_FOR_S + 60, ended=store.OPEN_FOR_S)
    _member_taken(checkpoints, repo)
    assert _begun(checkpoints, repo) is False
    assert [_pass(checkpoints), _pass(checkpoints, jobs.AGAIN_AFTER_S)] == [0, 1]


def test_a_second_clean_review_of_the_head_does_not_order_what_the_first_started(checkpoints: Checkpoints) -> None:
    """The first one was carried to the head, the second one given for it: a head has one record of its own per run."""
    repo = _scene(checkpoints, carried=True, age=900)
    _status(checkpoints, repo, light.STATUS, ago=800)
    desk = checkpoints.outbox.desk
    record = desk.rows(RECORD_ROW, HEAD, 0, repo, NUMBER)[0][0]
    desk.execute(REVIEW_ROW, None, record, HEAD, "no_defect", 0, repo, NUMBER)
    at = checkpoints.outbox.hub.clock() - timedelta(seconds=180)
    desk.execute("UPDATE hub.core_review SET at = %s WHERE record_id = %s", at, record)
    assert _pass(checkpoints) == 0


def test_a_push_brings_the_new_head_its_own_start_and_the_old_one_none(checkpoints: Checkpoints) -> None:
    repo = _scene(checkpoints)
    assert _pass(checkpoints) == 1
    _set(checkpoints, repo, head_sha="c" * 40)
    assert _pass(checkpoints, 2 * store.OPEN_FOR_S) == 0  # no Review 1 of the new head yet
    assert device_open(checkpoints)[1]["automatic"] == []


def _conflict(checkpoints: Checkpoints, repo: str) -> None:
    _set(checkpoints, repo, mergeable_head_sha=HEAD, mergeable_current=True, mergeable="conflict")


def _member_asked(checkpoints: Checkpoints, _repo: str) -> None:
    body = {"repo": BACKEND, "number": NUMBER, "head_sha": HEAD, "checks": NAMES}
    checkpoints.outbox.hub.clock.advance(1)
    status, _body = error(
        checkpoints.scene.writer.browser.post(f"/v1/workgroups/{checkpoints.scene.wg}/ci-starts", json=body)
    )
    assert status == 200


def test_a_start_somebody_gives_begins_the_controllers_pass(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KONZEPT E-105: the start is taken when it is given, not at the next interval of the pass."""
    woken: list[str] = []
    monkeypatch.setattr("agent_hub.cistart.routes.wake", woken.append)
    _member_asked(checkpoints, _scene(checkpoints))
    assert woken == [PLAN_JOB]


def _uncoordinated(checkpoints: Checkpoints, repo: str) -> None:
    checkpoints.outbox.desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", repo)


def _unlisted(checkpoints: Checkpoints, repo: str) -> None:
    checkpoints.outbox.desk.execute("UPDATE hub.core_repo SET unlisted_at = now() WHERE id = %s", repo)


NONE: dict[str, Callable[[Checkpoints, str], None]] = {
    "the checks run": lambda checkpoints, repo: _status(checkpoints, repo, light.STATUS),
    "conflict": _conflict,
    "closed": lambda checkpoints, repo: _set(checkpoints, repo, state="closed"),
    "defects": lambda checkpoints, repo: _set(checkpoints, repo, review1_result="defects"),
    "review of another head": lambda checkpoints, repo: _set(checkpoints, repo, review1_head_sha="d" * 40),
    "a member asked": _member_asked,
    "not coordinated": _uncoordinated,
    "not listed": _unlisted,
}


@pytest.mark.parametrize("name", list(NONE))
def test_no_start_where_none_is_owed(checkpoints: Checkpoints, name: str) -> None:
    repo = _scene(checkpoints)
    NONE[name](checkpoints, repo)
    before = _starts(checkpoints)
    assert (_pass(checkpoints), _starts(checkpoints)) == (0, before)


def test_another_status_and_a_conflict_of_an_earlier_head_hold_nothing(checkpoints: Checkpoints) -> None:
    repo = _scene(checkpoints)
    _status(checkpoints, repo, "agent/hub")
    _set(checkpoints, repo, mergeable_head_sha="d" * 40, mergeable_current=True, mergeable="conflict")
    assert _pass(checkpoints) == 1


def test_the_controller_has_two_minutes_and_github_starts_its_own_checks(checkpoints: Checkpoints) -> None:
    _scene(checkpoints, age=60)
    _scene(checkpoints, repo=AGENT)  # its light checks are GitHub workflows (`prflow.dispatch`)
    assert [_pass(checkpoints), _pass(checkpoints, 61)] == [0, 1]
    assert checkpoints.outbox.desk.rows("SELECT repo FROM hub.ci_start") == [(BACKEND,)]


def test_a_start_opened_meanwhile_is_not_doubled(checkpoints: Checkpoints) -> None:
    """The order looks again under the pull request's lock (`jobs.order`), so two hub processes order one start."""
    _scene(checkpoints)
    hub, scene = checkpoints.outbox.hub, checkpoints.scene
    head = (UUID(str(scene.org)), UUID(str(scene.wg)), BACKEND, NUMBER, HEAD)
    made = []
    for _process in range(2):
        with transaction(hub.pool) as connection:
            made.append(jobs.order(connection, head, hub.clock(), records=True))
    assert (made, _starts(checkpoints)) == ([True, False], 1)


def _member_taken(checkpoints: Checkpoints, repo: str) -> None:
    _member_asked(checkpoints, repo)
    [start] = device_open(checkpoints)[1]["starts"]
    assert device_end(checkpoints, start["id"], "taken")[0] == 200


MEANWHILE: dict[str, Callable[[Checkpoints, str], None]] = {
    "a member asked": _member_asked,
    "a member's start was taken": _member_taken,
    "a push": lambda checkpoints, repo: _set(checkpoints, repo, head_sha="c" * 40),
    "the review was withdrawn": lambda checkpoints, repo: _set(checkpoints, repo, review1_result="defects"),
    "the checks began": lambda checkpoints, repo: _status(checkpoints, repo, light.STATUS),
}


@pytest.mark.parametrize("name", list(MEANWHILE))
def test_what_happened_since_the_pass_began_leaves_no_second_and_no_stale_start(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """The head was selected; the change comes right before the order holds the lock. Red on the old state in every case
    but the first: only an open start of the head was looked for again."""
    repo = _scene(checkpoints)
    lock = store._lock
    happened = []

    def between(*key: Any) -> None:
        monkeypatch.setattr(store, "_lock", lock)  # a member's start takes the same lock
        MEANWHILE[name](checkpoints, repo)
        happened.append(name)
        lock(*key)

    monkeypatch.setattr(store, "_lock", between)
    assert _pass(checkpoints) == 0
    assert (happened, _by_hub(checkpoints)) == ([name], (0, 0))


@pytest.mark.parametrize("name", ["a push", "the review was withdrawn", "the checks began"])
def test_what_is_committed_right_before_the_insert_leaves_no_stale_start(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """The order holds the lock of the starts, which these changes do not take, and has made the start's ID: the insert
    itself asks whether the head is still owed one. Red on the old state: the statement that asked had already run, so
    the start was stored and audited."""
    repo = _scene(checkpoints)
    make, happened = uuid7, []

    def between(at: int) -> str:
        MEANWHILE[name](checkpoints, repo)
        happened.append(name)
        return make(at)

    monkeypatch.setattr(store, "uuid7", between)
    assert _pass(checkpoints) == 0
    assert (happened, _by_hub(checkpoints)) == ([name], (0, 0))


def test_without_the_start_action_nothing_is_ordered(checkpoints: Checkpoints) -> None:
    """While `ci_start_action` is off no controller reads a start (`agent_hub.cistart.routes`)."""
    _scene(checkpoints)
    context = context_of(checkpoints)
    switches = context.config.features
    context.config.features = replace(switches, on=switches.on - {CI_START_ACTION})
    assert (jobs.sweep(context), _by_hub(checkpoints)) == (0, (0, 0))
    context.config.features = switches
    assert (jobs.sweep(context), _by_hub(checkpoints)) == (1, (1, 1))


def test_a_member_may_ask_beside_the_hub_s_own_start(checkpoints: Checkpoints) -> None:
    """The hub's start orders the light checks only, so it is no duplicate of what a member asks for. Red on the old
    state: the member got `duplicate` for as long as the hub's start was open."""
    repo = _scene(checkpoints)
    assert _pass(checkpoints) == 1
    _member_asked(checkpoints, repo)
    page = device_open(checkpoints)[1]
    [own] = page["automatic"]
    assert [start["id"] == own["id"] for start in page["starts"]] == [False, True]  # the member's comes first


@pytest.mark.parametrize("mark", ["past_review", "by_admin"])
@pytest.mark.parametrize("state", ["open", "taken", "refused"])
def test_a_start_the_hub_refused_before_holds_no_order_up(checkpoints: Checkpoints, mark: str, state: str) -> None:
    """It may wait for an hour, or end for what it alone passed over, while the light checks of the reviewed head are
    owed (ADR-4463). Red at `c7e3b180`: no order beside it."""
    repo = _scene(checkpoints)
    _member_asked(checkpoints, repo)
    desk, now = checkpoints.outbox.desk, checkpoints.outbox.hub.clock()
    desk.execute(f"UPDATE hub.ci_start SET {mark} = true")
    if state != "open":
        desk.execute(
            "UPDATE hub.ci_start SET state = %s, reason = %s, ended_at = %s, device_id = gen_random_uuid()",
            *(state, "unknown_check" if state == "refused" else None, now),
        )
    assert (_pass(checkpoints), _pass(checkpoints)) == (1, 0)


def test_the_failure_of_one_head_does_not_stop_the_next(
    checkpoints: Checkpoints, monkeypatch: pytest.MonkeyPatch
) -> None:
    _scene(checkpoints)
    desk, order = checkpoints.outbox.desk, store.order
    other = NUMBER + 1
    pull(checkpoints, other, name=BACKEND, head="c" * 40)
    ident = repo_id(checkpoints, name=BACKEND)
    record = desk.rows(RECORD_ROW, "c" * 40, 0, ident, other)[0][0]
    desk.execute(REVIEW_ROW, None, record, "c" * 40, "no_defect", 0, ident, other)
    desk.execute(
        "UPDATE hub.core_pull SET review1_result = 'no_defect', review1_head_sha = head_sha, review1_count = 1"
        " WHERE repo_id = %s AND number = %s",
        ident,
        other,
    )
    at = checkpoints.outbox.hub.clock() - timedelta(minutes=3)
    desk.execute("UPDATE hub.core_review SET at = %s", at)

    def failing(connection: Any, *args: Any, **values: Any) -> bool:
        if values["number"] == NUMBER:
            raise RuntimeError("invented")
        return order(connection, *args, **values)

    monkeypatch.setattr(store, "order", failing)
    assert _pass(checkpoints) == 1
    assert desk.rows("SELECT number FROM hub.ci_start") == [(other,)]


def test_many_owed_heads_get_their_starts_pass_by_pass(
    checkpoints: Checkpoints, owner: psycopg.Connection[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Of 300 reviewed heads the light checks of every second one have begun (their status is pending) and those of
    every fourth one ended before the review, so 150 are owed a start. A pass orders `PASS_LIMIT` of them, the next one
    the rest, and one at rest none. The statements read the starts and the checks by their indexes, never whole."""
    values = estate(checkpoints, owner) | {"checks": 5, "status": light.STATUS, "app": display.app()[0]}
    for statement in OWING:
        owner.execute(statement, values)
    monkeypatch.setattr(light, "PLATFORM", {MANY: ("checks", "format")})
    now = checkpoints.outbox.hub.clock()
    asked = jobs.params(now)
    found = owner.execute(jobs.OWED[True], asked).fetchall()
    assert len(found) == jobs.PASS_LIMIT
    org, wg, repo, number, head = found[0]
    one = {"org": org, "wg": wg, "repo": repo, "number": number, "head": head}
    order = asked | one | {"ident": uuid4(), "checks": ["checks"], "at": now}
    for query, parameters in ((jobs.OWED[True], asked), (jobs.ORDER[True], order)):
        read = plan(owner, query, parameters)
        assert "seq scan on ci_start" not in read, read
        assert "seq scan on core_check" not in read, read
    [(kept,)] = owner.execute(f"SELECT {MINE}", values).fetchall()
    with transaction(checkpoints.outbox.hub.pool) as connection:
        assert light_begun.has_begun(connection, kept, 2, now, records=True)
    assert [_pass(checkpoints) for _index in range(3)] == [jobs.PASS_LIMIT, 150 - jobs.PASS_LIMIT, 0]
    ordered = owner.execute("SELECT number FROM hub.ci_start WHERE actor_id IS NULL ORDER BY number").fetchall()
    assert [number for (number,) in ordered] == list(range(1, 300, 2))
