"""The check runs with which the hub's CI controller reports a head (ADR-4550): their phases, who ends each of them, and
that none is made twice; real PostgreSQL, GitHub is a double that refuses what the App's operation refuses
(`support.GitHub`)."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.cicontrol import LINKS_JOB, PLAN_JOB, STATUSES_JOB, checkruns, jobs, lead, statuses, store, texts
from agent_hub.ciplace import jobs as places
from agent_hub.ghmirror import cireports
from agent_hub.measuring.writer import NotWritten
from agent_hub.prflow import checkrun, live
from tests.platform.hub.cicontrol.support import BACKEND, NUMBER, Scene, document, github, scene
from tests.platform.hub.merging.support import HEAD

__all__ = ["github", "scene"]

NEXT = "d" * 40
OVER = "c" * 40
"""A commit that is the head of no open pull request."""
AGAIN_S = int(statuses.AGAIN.total_seconds()) + 1
SETTLED_S = int(cireports.SETTLED.total_seconds())
SILENT_S = int(lead.SILENT.total_seconds())
REPLACED = ("error", texts.REPLACED)
UNFINISHED = {("agent/checks", HEAD), ("agent/format", HEAD), ("agent/ci", HEAD)}
LEFT_THERE = ((1, "agent/checks"), (2, "agent/ci"))


def running(scene: Scene) -> dict[str, dict[str, Any]]:
    """Both checks run on the device, and GitHub was told; the orders by the name of their check."""
    scene.review()
    scene.turn()
    orders = {str(order["check"]["name"]): order for order in scene.orders()}
    for order in orders.values():
        scene.report(order, "running")
    scene.turn()
    return orders


def device_leads(scene: Scene) -> None:
    scene.asks()
    assert not jobs.leads(scene.context)


# -- the phases --------------------------------------------------------------------------------------------------------


def test_a_check_waits_runs_and_ends_as_a_check_run_of_each_phase(scene: Scene) -> None:
    """The one that says "running" is created `in_progress`, since GitHub sends no delivery for a start, and the one
    that waited ends right after it, so the newest one of a name always says what holds."""
    orders = running(scene)
    waited, runs = scene.github.named("agent/checks")
    assert (waited.status, waited.conclusion, waited.shown) == ("completed", "cancelled", REPLACED)
    assert (runs.status, runs.conclusion, runs.title) == ("in_progress", None, "agent/checks: running")
    assert ("POST", "agent/checks", "in_progress", None) in scene.github.sent
    assert not [sent for sent in scene.github.sent if sent[0] == "PATCH" and sent[2] == "in_progress"]
    assert scene.github.named()[-1].title == "agent/ci: running"
    digest = scene.desk.rows("SELECT digest FROM hub.ci_head")[0][0]
    assert {run.digest for run in scene.github.runs.values()} == {digest}
    scene.report(orders["checks"], "ended")
    scene.report(orders["format"], "ended", state="failed", exit_code=1)
    scene.turn()
    assert scene.github.last("agent/checks") == ("success", "passed in 1m01s: 3 passed")
    assert scene.github.last("agent/format") == ("failure", "failed in 1m01s: 3 passed")
    assert scene.github.last() == ("failure", "1 of 2 not passed: format (failed)")
    assert [run.id for run in scene.github.named("agent/checks")] == [waited.id, runs.id]  # ended, not made anew
    assert (scene.github.unfinished(), scene.github.posted) == ([], [])


def test_the_aggregate_stays_running_between_two_checks(scene: Scene) -> None:
    scene.review()
    scene.turn()
    first, second = scene.orders()
    scene.report(first, "running")
    scene.turn()
    aggregate = scene.github.named()[-1]
    scene.report(first, "ended")
    scene.turn()
    assert scene.github.last() == ("pending", "0 of 2 running, 1 queued, 1 passed")
    assert (scene.github.named()[-1].id, aggregate.status) == (aggregate.id, "in_progress")
    scene.report(second, "running")
    scene.report(second, "ended")
    scene.turn()
    assert (scene.github.named()[-1].id, aggregate.shown) == (aggregate.id, ("success", "2 of 2 passed"))


def test_the_writes_of_a_head(scene: Scene) -> None:
    """Four of each name: it waits, it runs, the one that waited ends, it ends. A commit status had three."""
    orders = running(scene)
    for order in orders.values():
        scene.report(order, "ended")
    scene.turn()
    names = [name for _method, name, _status, _conclusion in scene.github.sent]
    assert {name: names.count(name) for name in set(names)} == {"agent/checks": 4, "agent/format": 4, "agent/ci": 4}


def test_what_the_real_writer_sends_for_a_creation_a_change_and_an_end(scene: Scene) -> None:
    """Every write of these tests goes through the hub's own `ReportWriter` and `CheckWriter` to a provider that keeps
    the request (`support.Wire`). Red on the old state: a change names no `head_sha`, so taking it out raised a
    `KeyError` before anything was sent, and no check run ever changed or ended."""
    scene.review()
    scene.turn()
    first, second = scene.orders()
    scene.report(first, "running")
    scene.turn()
    aggregate = scene.github.named()[-1]
    scene.report(first, "ended")
    scene.turn()
    scene.report(second, "running")
    scene.report(second, "ended")
    scene.turn()
    sent = [
        (method, path, set(body), body["status"], body.get("conclusion"))
        for method, path, body in statuses.WRITER[0].app.requests
        if body["name"] == "agent/ci"
    ]
    runs = f"/repos/{BACKEND}/check-runs"
    waited = scene.github.named()[0]
    said = {"name", "status", "output", "details_url", "external_id"}
    ended = said | {"conclusion", "completed_at"}
    assert sent == [
        ("POST", runs, said | {"head_sha"}, "queued", None),
        ("POST", runs, said | {"head_sha", "started_at"}, "in_progress", None),
        ("PATCH", f"{runs}/{waited.id}", ended, "completed", "cancelled"),
        ("PATCH", f"{runs}/{aggregate.id}", said, "in_progress", None),
        ("PATCH", f"{runs}/{aggregate.id}", ended, "completed", "success"),
    ]


# -- every check that ran was shown running ----------------------------------------------------------------------------


def written(name: str, since: int = 0) -> list[tuple[str, str, str | None, str | None]]:
    """The writes about the name as they left the hub: the method, the phase, the conclusion and the start."""
    return [
        (method, body["status"], body.get("conclusion"), body.get("started_at"))
        for method, _path, body in statuses.WRITER[0].app.requests[since:]
        if body["name"] == name
    ]


def reviewed(scene: Scene) -> dict[str, dict[str, Any]]:
    """Both checks wait on the device, and GitHub shows them `queued`; the orders by the name of their check."""
    scene.review()
    scene.turn()
    return {str(order["check"]["name"]): order for order in scene.orders()}


def short(scene: Scene, order: dict[str, Any], **result: Any) -> str:
    """The check begins and ends with no pass between the two; its start as GitHub writes a time."""
    scene.report(order, "running")
    start = checkrun.stamp(scene.hub.clock())
    scene.hub.clock.advance(3)
    scene.report(order, "ended", **result)
    return start


def test_a_check_shorter_than_a_pass_is_shown_running_and_then_ended(scene: Scene) -> None:
    """Red on the old state: the pass found it ended and wrote the end alone, so nobody ever saw it run."""
    orders = reviewed(scene)
    before = len(statuses.WRITER[0].app.requests)
    start = short(scene, orders["checks"])
    scene.write()
    assert written("agent/checks", before) == [
        ("POST", "in_progress", None, start),
        ("PATCH", "completed", "success", None),
        ("PATCH", "completed", "cancelled", None),  # the one that waited
    ]
    assert scene.github.last("agent/checks") == ("success", "passed in 1m01s: 3 passed")
    assert written("agent/ci", before)[0] == ("POST", "in_progress", None, start)
    assert scene.github.last() == ("pending", "0 of 2 running, 1 queued, 1 passed")
    assert scene.write(AGAIN_S) == 0  # and nothing is written twice


def test_a_head_whose_checks_all_ran_between_two_passes_is_shown_running(scene: Scene) -> None:
    orders = reviewed(scene)
    before = len(statuses.WRITER[0].app.requests)
    start = short(scene, orders["checks"])
    short(scene, orders["format"], state="failed", exit_code=1)
    scene.write()
    assert written("agent/ci", before) == [
        ("POST", "in_progress", None, start),
        ("PATCH", "completed", "failure", None),
        ("PATCH", "completed", "cancelled", None),
    ]
    assert scene.github.unfinished() == []
    assert scene.write(AGAIN_S) == 0


def test_checks_that_began_while_a_pass_wrote_that_they_wait_are_shown_running(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The checks begin after the read of the pass that says `queued` and before its creations, and end before the next
    pass. Red on the old state: the aggregate took the start as shown, as it lay before its own creation."""
    scene.review()
    real = statuses._every_due
    starts: list[str] = []
    orders: list[dict[str, Any]] = []

    def read(*args: Any) -> Any:
        found = real(*args)
        orders.extend(scene.orders())
        for order in orders:
            scene.report(order, "running")
            starts.append(checkrun.stamp(scene.hub.clock()))
        scene.hub.clock.advance(1)
        return found

    jobs.plan(scene.context)
    places.run(scene.context)
    scene.bases()
    jobs.links(scene.context)
    with monkeypatch.context() as patch:
        patch.setattr(statuses, "_every_due", read)
        scene.write()
    assert len(starts) == 2
    assert [run.status for run in scene.github.named()] == ["queued"]
    before = len(statuses.WRITER[0].app.requests)
    for order in orders:
        scene.report(order, "ended")
    scene.write()
    assert written("agent/ci", before) == [
        ("POST", "in_progress", None, starts[0]),
        ("PATCH", "completed", "success", None),
        ("PATCH", "completed", "cancelled", None),
    ]


def test_a_rerun_that_began_while_a_pass_wrote_that_it_waits_is_shown_running(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The aggregate of a rerun is a later one of its name. Red on the old state: its row was asked for after the read,
    so a start between the two counted as shown, and `agent/ci` went from `queued` to its end."""
    orders = running(scene)
    scene.report(orders["checks"], "ended", state="failed", exit_code=1)
    scene.report(orders["format"], "ended")
    scene.turn()
    scene.start("checks", rerun=True)
    jobs.plan(scene.context)
    places.run(scene.context)
    jobs.links(scene.context)
    real = statuses._every_due
    [order] = scene.orders()
    starts: list[str] = []

    def read(*args: Any) -> Any:
        found = real(*args)
        scene.hub.clock.advance(1)
        scene.report(order, "running")
        starts.append(checkrun.stamp(scene.hub.clock()))
        scene.hub.clock.advance(1)
        return found

    with monkeypatch.context() as patch:
        patch.setattr(statuses, "_every_due", read)
        scene.write()
    assert scene.github.named()[-1].status == "queued"
    before = len(statuses.WRITER[0].app.requests)
    scene.report(order, "ended")
    scene.write()
    assert written("agent/ci", before) == [
        ("POST", "in_progress", None, starts[0]),
        ("PATCH", "completed", "success", None),
        ("PATCH", "completed", "cancelled", None),
    ]


def test_without_room_the_start_goes_first_and_the_end_follows(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """The budget has room for one write: GitHub shows the check running until the next one, never the end alone."""
    orders = reviewed(scene)
    before = len(statuses.WRITER[0].app.requests)
    start = short(scene, orders["checks"])
    paced(monkeypatch, 1)
    assert scene.write() == 1
    [first] = [body["name"] for _method, _path, body in statuses.WRITER[0].app.requests[before:]]
    for _ in range(12):
        scene.write(int(live.PACE_SECONDS))
    assert first in ("agent/checks", "agent/ci")
    assert [step[:3] for step in written("agent/checks", before)] == [
        ("POST", "in_progress", None),
        ("PATCH", "completed", "success"),
        ("PATCH", "completed", "cancelled"),
    ]
    assert written("agent/checks", before)[0][3] == start
    assert set(scene.github.unfinished()) == {("agent/format", HEAD), ("agent/ci", HEAD)}


def test_with_the_budget_used_up_github_keeps_what_it_showed(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    orders = reviewed(scene)
    short(scene, orders["checks"])
    paced(monkeypatch, 0)
    assert scene.write() == 0
    assert scene.github.last("agent/checks") == ("pending", "queued")


def test_a_quick_rerun_of_an_ended_check_is_shown_running_as_well(scene: Scene) -> None:
    scene.review()
    scene.turn()
    scene.carry(state="failed", exit_code=1)
    scene.turn()
    scene.start("checks", rerun=True)
    jobs.plan(scene.context)
    places.run(scene.context)
    jobs.links(scene.context)
    before = len(statuses.WRITER[0].app.requests)
    [order] = scene.orders()
    start = short(scene, order)
    scene.write()
    assert written("agent/checks", before) == [
        ("POST", "in_progress", None, start),
        ("PATCH", "completed", "success", None),
    ]


def test_the_report_of_a_device_begins_the_pass_and_needs_no_plan(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """KONZEPT E-105: the start is written when it happens; the pass every five seconds is only the net."""
    orders = reviewed(scene)
    woken: list[str] = []
    monkeypatch.setattr("agent_hub.ciplace.routes.wake", woken.append)
    scene.report(orders["checks"], "running")
    assert woken == [STATUSES_JOB]
    scene.write()
    assert scene.github.named("agent/checks")[-1].status == "in_progress"
    scene.report(orders["checks"], "ended")
    assert woken == [STATUSES_JOB] * 2
    scene.write()
    assert scene.github.last("agent/checks") == ("success", "passed in 1m01s: 3 passed")


def test_a_pass_beside_a_plan_looks_again_right_after(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """The other pass holds the heads: the reports go on, and the state of the device is taken a moment later."""
    orders = reviewed(scene)
    scene.report(orders["checks"], "running")
    woken: list[tuple[str, float]] = []
    monkeypatch.setattr(jobs, "wake", lambda name, after=0.0: woken.append((name, after)))
    with monkeypatch.context() as patch:
        patch.setattr(store, "locked", lambda _connection: False)
        scene.write()
        assert woken == [(STATUSES_JOB, jobs.TAKEN_S)]
        assert scene.github.named("agent/checks")[-1].status == "queued"
    scene.write()
    assert scene.github.named("agent/checks")[-1].status == "in_progress"
    assert len(woken) == 1


def test_a_plan_that_changed_something_wakes_the_reports(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    woken: list[str] = []
    monkeypatch.setattr(jobs, "wake", woken.append)
    jobs.plan(scene.context)
    assert woken == [STATUSES_JOB]
    jobs.plan(scene.context)
    assert woken == [STATUSES_JOB]
    assert {job.name for job in jobs.JOBS if job.wakeable} == {LINKS_JOB, PLAN_JOB, STATUSES_JOB}


# -- one head's failure ------------------------------------------------------------------------------------------------


def failing(scene: Scene, monkeypatch: pytest.MonkeyPatch, *idents: int) -> None:
    """An unexpected error, none the writer knows, at every write of these check runs."""
    real = scene.github.send

    def send(org: str, repo: str, ident: int | None, body: dict[str, Any]) -> tuple[str, int | None]:
        if ident in idents:
            raise RuntimeError("invented")
        return real(org, repo, ident, body)

    monkeypatch.setattr(scene.github, "send", send)


def test_an_unexpected_error_of_one_head_ends_no_write_of_another(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The head before is pushed over, so its ends go first, and each of them fails. Red on the old state: the error
    ended the pass, and no head got a check run any more."""
    running(scene)
    old = [run.id for run in scene.github.named(sha=HEAD)] + [
        run.id for name in ("agent/checks", "agent/format") for run in scene.github.named(name, HEAD)
    ]
    scene.set(head_sha=NEXT)
    jobs.plan(scene.context)
    with monkeypatch.context() as patch:
        failing(scene, patch, *old)
        assert scene.write() == 3
        assert {run.name for run in scene.github.runs.values() if run.sha == NEXT} == {
            "agent/checks", "agent/format", "agent/ci",
        }  # fmt: skip
        assert set(scene.github.unfinished()) >= UNFINISHED
    assert scene.write() == 0  # its claim still stands
    assert scene.write(AGAIN_S) == 3
    assert {sha for _name, sha in scene.github.unfinished()} == {NEXT}


def test_a_head_that_cannot_be_judged_ends_no_write_of_another(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    running(scene)
    scene.set(head_sha=NEXT)
    jobs.plan(scene.context)
    real = statuses.entries

    def judged(head: statuses.Head, *args: Any, **named: Any) -> list[statuses.Entry]:
        if head.sha == HEAD:
            raise RuntimeError("invented")
        return real(head, *args, **named)

    with monkeypatch.context() as patch:
        patch.setattr(statuses, "entries", judged)
        assert scene.write() == 3
    assert scene.write() == 0  # it is left alone for as long as a head whose write failed
    assert scene.write(AGAIN_S) == 3
    assert {sha for _name, sha in scene.github.unfinished()} == {NEXT}


def test_a_left_check_run_that_cannot_be_ended_holds_up_no_other(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    first, second = (scene.left(name, ident=index, sha=OVER, ago=SILENT_S) for index, name in LEFT_THERE)
    with monkeypatch.context() as patch:
        failing(scene, patch, first.id)
        assert scene.write() == 1
        assert (first.status, second.shown) == ("in_progress", ("error", texts.LEFT))
    assert scene.write(5) == 0
    scene.mirror(second)
    assert scene.write(int(checkruns.TRIED_FOR.total_seconds())) == 1
    assert first.shown == ("error", texts.LEFT)


# -- who ends a check run ----------------------------------------------------------------------------------------------


def test_a_retry_waits_and_runs_under_check_runs_of_its_own(scene: Scene) -> None:
    orders = running(scene)
    scene.report(orders["checks"], "ended", state="error", reason="vm_lost", exit_code=None)
    scene.report(orders["format"], "ended")
    scene.turn()
    assert scene.github.last("agent/checks") == ("pending", "retry 2/3 after vm_lost")
    assert [run.status for run in scene.github.named("agent/checks")] == ["completed", "completed", "queued"]
    scene.turn(3600)
    scene.desk.online(scene.checkpoints.outbox.device)
    scene.silent()
    scene.turn()
    assert scene.carry() == ["checks"]
    scene.turn()
    assert scene.github.last("agent/checks") == ("success", "passed in 1m01s: 3 passed")
    assert scene.github.unfinished() == []


def test_a_new_start_of_a_failed_check_is_a_new_check_run(scene: Scene) -> None:
    """An ended check run never goes back: the red one stays, and the newest one of the name counts."""
    scene.review()
    scene.turn()
    scene.carry(state="failed", exit_code=1)
    scene.turn()
    failed = scene.github.named("agent/checks")[-1]
    assert failed.conclusion == "failure"
    scene.start("checks", rerun=True)
    scene.turn()
    assert scene.github.named("agent/checks")[-1].id > failed.id
    assert scene.github.named("agent/checks")[-1].status == "queued"
    assert scene.github.last() == ("failure", "1 of 2 not passed: format (failed)")  # never green meanwhile
    assert scene.carry() == ["checks"]
    scene.turn()
    assert scene.github.last("agent/checks") == ("success", "passed in 1m01s: 3 passed")
    assert (failed.conclusion, scene.github.unfinished()) == ("failure", [])


def test_a_push_ends_the_check_runs_of_the_head_before(scene: Scene) -> None:
    running(scene)
    assert set(scene.github.unfinished()) == UNFINISHED
    scene.set(head_sha=NEXT)
    scene.turn()
    for name in ("agent/checks", "agent/format", "agent/ci"):
        assert scene.github.last(name, HEAD) == ("error", texts.SUPERSEDED)
    assert {sha for _name, sha in scene.github.unfinished()} == {NEXT}


@pytest.mark.parametrize("state", ["closed", "merged"])
def test_a_pull_request_that_ends_ends_its_check_runs(scene: Scene, state: str) -> None:
    running(scene)
    scene.set(state=state)
    scene.turn()
    assert scene.github.last("agent/checks") == ("error", "cancelled (closed)")
    assert scene.github.last()[0] == "error"  # type: ignore[index]
    assert scene.github.unfinished() == []
    before = len(scene.github.sent)
    scene.turn()
    assert len(scene.github.sent) == before
    assert scene.desk.rows("SELECT count(*) FROM hub.ci_head WHERE settled_at IS NULL")[0][0] == 0


def test_a_head_that_ended_before_it_showed_anything_gets_nothing(scene: Scene) -> None:
    jobs.plan(scene.context)
    scene.set(state="closed")
    scene.turn()
    assert (scene.github.sent, scene.github.posted) == ([], [])


def test_a_new_definition_starts_new_check_runs_and_ends_those_of_the_one_before(scene: Scene) -> None:
    """The new ones are made first, so the newest one of a name is never the end of an older definition."""
    running(scene)
    old = max(scene.github.runs)
    scene.github.raw = document([{"name": "checks", "kind": "light", "command": "make other", "cpus": 1}])
    scene.turn()
    assert scene.github.named("agent/format")[-1].shown == ("neutral", texts.REMOVED)
    for name in ("agent/checks", "agent/ci"):
        *before, newest = scene.github.named(name)
        assert (newest.id > old, newest.status) == (True, "queued")
        assert {run.status for run in before} == {"completed"}


ONE = [{"name": "checks", "kind": "light", "command": "make checks", "cpus": 1}]


@pytest.mark.parametrize("result", [{"state": "failed", "exit_code": 1}, {"state": "error", "reason": "vm_lost"}])
def test_a_check_the_definition_no_longer_names_holds_no_head(scene: Scene, result: dict[str, Any]) -> None:
    """Its newest check run said `failure` or `cancelled`, and no newer one would ever come. One that passed stays."""
    orders = running(scene)
    scene.report(orders["checks"], "ended")
    scene.report(orders["format"], "ended", **{"exit_code": None, **result})
    scene.turn()
    assert scene.github.last("agent/format")[0] != "neutral"  # type: ignore[index]
    scene.github.raw = document(ONE)
    scene.turn()
    scene.turn()
    assert scene.github.last("agent/format") == ("neutral", texts.REMOVED)
    assert "neutral" not in {run.conclusion for run in scene.github.named("agent/checks")}
    assert "neutral" not in {run.conclusion for run in scene.github.named()}
    sent = len(scene.github.sent)
    for _ in range(3):
        scene.turn()
    assert len(scene.github.sent) == sent  # said once
    scene.github.raw = document()  # it comes back: a newer check run of the name counts
    scene.turn()
    assert scene.github.named("agent/format")[-1].status == "queued"


def test_a_removed_check_is_told_once_the_new_definition_has_begun(scene: Scene) -> None:
    """A pass between the end of the head and its new beginning settles nothing."""
    running(scene)
    scene.desk.execute(
        "UPDATE hub.ci_head SET state = 'ended', reason = 'definition', ended_at = %s", scene.hub.clock()
    )
    scene.write()
    assert scene.github.named("agent/format")[-1].shown == REPLACED  # nobody knows yet
    assert scene.desk.rows("SELECT settled_at FROM hub.ci_head") == [(None,)]
    scene.github.raw = document(ONE)
    scene.turn()
    assert scene.github.named("agent/format")[-1].shown == ("neutral", texts.REMOVED)


# -- nothing is made twice ---------------------------------------------------------------------------------------------


def test_a_creation_a_stopped_hub_had_sent_is_found_and_not_made_again(scene: Scene) -> None:
    """The row is stored before the request, so the next hub knows of it and finds the check run in the deliveries."""
    jobs.plan(scene.context)
    real, github = scene.github.send, scene.github

    def dies(*args: Any) -> Any:
        real(*args)
        raise SystemExit

    github.send = dies  # type: ignore[assignment,method-assign]
    with pytest.raises(SystemExit):
        scene.write()
    github.send = real  # type: ignore[method-assign]
    [made] = github.runs
    [row] = scene.desk.rows("SELECT failure, check_run_id FROM hub.ci_report")
    assert tuple(row) == (checkrun.SENDING, None)
    assert scene.write(AGAIN_S) == 1  # no delivery yet: only the other check goes on, no aggregate before both
    assert [run.name for run in github.runs.values()] == ["agent/checks", "agent/format"]
    scene.mirror(github.runs[made], ago=AGAIN_S)
    assert scene.write(AGAIN_S) == 1  # the aggregate
    assert [run.id for run in github.named("agent/checks")] == [made]
    assert scene.desk.rows("SELECT count(*) FROM hub.ci_report WHERE check_run_id IS NULL")[0][0] == 0


def unanswered(scene: Scene, *, arrives: bool = False) -> None:
    """The first creation of the head gets no answer: it reached GitHub, or it did not; GitHub answers again after."""
    jobs.plan(scene.context)
    scene.github.answer, scene.github.arrives = "unclear:timeout", arrives
    assert scene.write() == 0
    scene.github.answer = checkrun.DONE


@pytest.mark.parametrize(
    ("after", "made"),
    [(SETTLED_S - 1, ["agent/format"]), (SETTLED_S, ["agent/checks", "agent/format", "agent/ci"])],
)
def test_a_creation_proven_missing_is_sent_again(scene: Scene, after: int, made: list[str]) -> None:
    """Until then the other check goes on, and the aggregate waits. Red on the old state: the whole head waited."""
    unanswered(scene)
    scene.whole(after)
    assert scene.write() == len(made)
    assert [run.name for run in scene.github.runs.values()] == made
    assert scene.desk.rows("SELECT max(n) FROM hub.ci_report")[0][0] == 1


def test_the_two_minutes_count_from_the_sending_and_not_from_the_start_of_the_pass(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The creation goes out 90 s after the pass began. Red on the old state: it was sent again 30 s after it."""
    real = scene.github.send

    def slow(*args: Any) -> tuple[str, int | None]:
        scene.hub.clock.advance(90)
        return real(*args)

    with monkeypatch.context() as patch:
        patch.setattr(scene.github, "send", slow)
        unanswered(scene)
    scene.whole(SETTLED_S - 1)
    assert scene.write() == 1
    assert scene.github.named("agent/checks") == []
    scene.whole(AGAIN_S)
    assert scene.write() == 2


def test_a_creation_delivered_right_before_the_bound_is_not_made_again(scene: Scene) -> None:
    """Its delivery comes at 119 s and still waits for the projector at 120 s. Red on the old state: the hub asked for
    the check run alone, so it made a second one."""
    unanswered(scene, arrives=True)
    [made] = scene.github.runs
    scene.whole(SETTLED_S - 1)
    scene.waits()
    assert scene.write(1) == 1  # the other check
    assert [run.id for run in scene.github.named("agent/checks")] == [made]
    scene.mirror(scene.github.runs[made])
    scene.whole(AGAIN_S)
    assert scene.write() == 1  # the aggregate
    assert [run.id for run in scene.github.named("agent/checks")] == [made]


def test_a_delivery_lost_since_the_creation_is_no_proof_however_old(scene: Scene) -> None:
    """It may be the one that named the check run. It counts until the hub has it; one from before never does."""
    scene.kept()
    skew = int(cireports.SKEW.total_seconds())
    scene.lost(skew + 1)
    unanswered(scene)
    scene.lost(skew)
    for later, count in ((SETTLED_S, 1), (2 * int(cireports.LOST_WITHIN.total_seconds()), 0)):
        scene.whole(later)
        assert scene.write() == count  # the other check, once
    assert [run.name for run in scene.github.runs.values()] == ["agent/format"]
    scene.desk.execute(
        "UPDATE hub.gh_delivery_gap SET closed_at = now(), closed_by = 'stored' WHERE delivery_id = %s", f"lost-{skew}"
    )
    scene.whole(AGAIN_S)
    assert scene.write() == 2


@pytest.mark.parametrize(
    "spoiled",
    [
        "DELETE FROM hub.gh_repo",
        "UPDATE hub.gh_repo SET deleted = true",
        "UPDATE hub.gh_hook_health SET compared_at = compared_at - interval '91 seconds'",
        "UPDATE hub.gh_position SET rebuild_requested_at = now() WHERE name = 'projector'",
        "UPDATE hub.core_repo SET coordinated = false",
    ],
)
def test_without_a_proof_nothing_is_ever_sent_again(scene: Scene, spoiled: str) -> None:
    unanswered(scene)
    for later, count in ((SETTLED_S, 1), (600, 0), (3600, 0), (86_400, 0)):
        scene.whole(later)
        scene.desk.execute(spoiled)
        assert scene.write() == count  # the other check, once
    assert [run.name for run in scene.github.runs.values()] == ["agent/format"]


LOSE = (
    "UPDATE hub.ci_report r SET check_run_id = NULL, failure = 'unclear:timeout', ended_at = NULL WHERE name = %s"
    " AND n = (SELECT max(l.n) FROM hub.ci_report l WHERE l.head_id = r.head_id AND l.name = r.name)"
)
"""The creation of the newest check run of a name got no answer, and nothing proves what became of it."""
OTHER = [{"name": "other", "kind": "light", "command": "make other", "cpus": 1}]


def lost_failure(scene: Scene) -> Any:
    """The failure of a check was a creation without an answer; its check run at GitHub, which no delivery named."""
    orders = running(scene)
    scene.report(orders["checks"], "ended", state="failed", exit_code=1)
    scene.turn()
    scene.desk.execute(LOSE, "agent/checks")
    return scene.github.named("agent/checks")[-1]


@pytest.mark.parametrize("theirs", ["success", "cancelled", None])
def test_another_result_never_stands_for_the_one_that_was_lost(scene: Scene, theirs: str | None) -> None:
    """The mirror names a younger check run of the App that no row knows, as one of a device's controller. Red on the
    old state: it was taken for the lost failure by its name alone, and the green one stayed the newest for good."""
    del scene.github.runs[lost_failure(scene).id]  # that one never reached GitHub
    other = scene.left("agent/checks", ident=9000, conclusion=theirs)
    scene.write(AGAIN_S)
    assert scene.desk.rows("SELECT count(*) FROM hub.ci_report WHERE check_run_id = 9000")[0][0] == 0
    scene.whole(SETTLED_S)
    scene.write()
    assert scene.github.named("agent/checks")[-1].id > other.id
    assert scene.github.last("agent/checks") == ("failure", "failed in 1m01s: 3 passed")


@pytest.mark.parametrize("ago", [0, 600])
@pytest.mark.parametrize("newer", ["success", None])
def test_an_older_result_that_fits_is_not_taken_under_a_newer_one(scene: Scene, newer: str | None, ago: int) -> None:
    """A device's controller left a failure and a newer check run, which GitHub told of `ago` seconds before. Red on the
    old states: the older one was taken for the lost failure, at last only where the newer one had ended long before the
    request, so the newer one stayed the newest of the name for good."""
    del scene.github.runs[lost_failure(scene).id]  # that one never reached GitHub
    scene.left("agent/checks", ident=9000, conclusion="failure")
    scene.left("agent/checks", ident=9001, conclusion=newer, ago=ago)
    scene.write(AGAIN_S)
    assert scene.desk.rows("SELECT count(*) FROM hub.ci_report WHERE check_run_id >= 9000")[0][0] == 0
    scene.whole(SETTLED_S)
    scene.write()
    assert scene.github.named("agent/checks")[-1].id > 9001
    assert scene.github.last("agent/checks") == ("failure", "failed in 1m01s: 3 passed")


def test_the_lost_result_itself_is_found_and_not_made_again(scene: Scene) -> None:
    made = lost_failure(scene)
    scene.mirror(made)
    before = set(scene.github.runs)
    scene.write(AGAIN_S)
    scene.whole(SETTLED_S)
    scene.write()
    assert set(scene.github.runs) == before
    assert scene.desk.rows("SELECT count(*) FROM hub.ci_report WHERE check_run_id = %s", made.id)[0][0] == 1


def test_a_lost_creation_holds_up_no_other_end_of_a_head_that_is_over(scene: Scene) -> None:
    """The new definition names neither check, and the creation of the first one is lost. Red on the old state: the
    second one stayed `queued` for as long as nothing was proven about the first."""
    unanswered(scene)
    assert scene.write(AGAIN_S) == 1
    assert scene.github.unfinished() == [("agent/format", HEAD)]
    scene.github.raw = document(OTHER)
    scene.turn()
    scene.write(AGAIN_S)
    scene.write(AGAIN_S)
    assert scene.github.last("agent/format") == ("neutral", texts.REMOVED)
    assert scene.github.named("agent/checks") == []  # nothing is sent for that one
    assert {name for name, _sha in scene.github.unfinished()} == {"agent/other", "agent/ci"}


def test_a_lost_creation_leaves_no_removed_check_red(scene: Scene) -> None:
    orders = running(scene)
    scene.report(orders["format"], "ended", state="failed", exit_code=1)
    scene.turn()
    assert scene.github.last("agent/format")[0] == "failure"  # type: ignore[index]
    scene.desk.execute(LOSE, "agent/checks")
    scene.github.raw = document(OTHER)
    scene.turn()
    scene.write(AGAIN_S)
    scene.write(AGAIN_S)
    assert scene.github.last("agent/format") == ("neutral", texts.REMOVED)


def test_on_a_head_that_is_over_for_long_the_older_check_run_ends_beside_the_lost_one(scene: Scene) -> None:
    running(scene)
    waited, runs = scene.github.named("agent/checks")
    waited.status, waited.conclusion = "queued", None  # GitHub had not taken its end
    scene.desk.execute("UPDATE hub.ci_report SET ended_at = NULL, phase = 'queued' WHERE check_run_id = %s", waited.id)
    scene.desk.execute(LOSE, "agent/checks")
    scene.set(state="closed")
    jobs.plan(scene.context)
    scene.github.answer = "held:unreachable"
    scene.write(int(statuses.GIVE_UP.total_seconds()))
    scene.github.answer = checkrun.DONE
    scene.write(int(statuses.SELDOM.total_seconds()))
    assert waited.shown == REPLACED
    assert ("agent/format", HEAD) not in scene.github.unfinished()
    assert runs.status == "in_progress"  # the hub does not know it yet


def test_a_change_without_an_answer_is_sent_again(scene: Scene) -> None:
    orders = running(scene)
    scene.report(orders["checks"], "ended")
    jobs.plan(scene.context)
    scene.github.answer = "unclear:http_502"
    scene.github.arrives = False
    assert scene.write() == 0
    scene.github.answer = checkrun.DONE
    assert scene.write(AGAIN_S) == 2
    assert scene.github.last("agent/checks") == ("success", "passed in 1m01s: 3 passed")


def test_a_check_run_github_ended_itself_is_followed_by_a_new_one(scene: Scene) -> None:
    """As after 14 days: GitHub refuses its change, and the result still has to show."""
    orders = running(scene)
    ended = scene.github.named("agent/checks")[-1]
    ended.status, ended.conclusion = "completed", "stale"
    for order in orders.values():
        scene.report(order, "ended")
    scene.turn()
    assert scene.github.named("agent/checks")[-1].id > ended.id
    assert scene.github.last("agent/checks") == ("success", "passed in 1m01s: 3 passed")
    assert scene.github.last() == ("success", "2 of 2 passed")


def test_a_check_run_made_after_its_answer_was_given_up_is_ended(scene: Scene) -> None:
    """GitHub delivers it only after the hub made another one, and nothing told the hub of a delivery before: no row
    names it, so `checkruns.close` ends it."""
    unanswered(scene, arrives=True)
    [late] = scene.github.runs.values()
    scene.whole(SETTLED_S)
    assert scene.write() == 3
    scene.mirror(ago=SILENT_S)
    assert scene.write() == 1
    assert late.shown == ("error", texts.LEFT)
    assert set(scene.github.unfinished()) == UNFINISHED


# -- the takeover ------------------------------------------------------------------------------------------------------


def test_the_check_runs_a_devices_controller_left_end_once_the_hub_leads(scene: Scene) -> None:
    """While the device leads they are its own. The hub ends them after its own aggregate stands on the head."""
    left = [scene.left(name, ident=index) for index, name in enumerate(("agent/checks", "agent/ci"), 1)]
    device_leads(scene)
    scene.turn()
    scene.wait(SILENT_S - 60)
    scene.write()
    assert scene.github.sent == []
    scene.wait(120)
    scene.desk.online(scene.checkpoints.outbox.device)
    assert jobs.leads(scene.context)
    scene.write()
    assert [run.shown for run in left] == [("error", texts.LEFT)] * 2
    assert [name for _method, name, _status, _conclusion in scene.github.sent] == [
        "agent/checks", "agent/format", "agent/ci", "agent/checks", "agent/ci",
    ]  # fmt: skip
    assert set(scene.github.unfinished()) == UNFINISHED
    assert scene.write(5) == 0  # and none is ended twice before its delivery comes


def test_a_result_the_device_left_never_stands_for_a_lost_creation_of_the_hub(scene: Scene) -> None:
    """The device's controller reports a success and is gone; the hub takes over, and the answer to its first check run
    of that name is lost. Red on the old state: the success stood for the check run that says the check waits."""
    device_leads(scene)
    scene.wait(SILENT_S + 60)
    scene.desk.online(scene.checkpoints.outbox.device)
    assert jobs.leads(scene.context)
    theirs = scene.left("agent/checks", ident=9000, conclusion="success", ago=30)
    unanswered(scene)
    assert scene.write(AGAIN_S) == 1  # the other check; nothing is known of this one
    scene.whole(SETTLED_S)
    assert scene.write() == 2
    assert scene.github.named("agent/checks")[-1].id > theirs.id
    assert scene.github.last("agent/checks") == ("pending", "waiting for a clean Review 1 record of this head")
    assert theirs.conclusion == "success"


def test_left_check_runs_of_a_head_that_is_over_end_as_well(scene: Scene) -> None:
    old = scene.left("agent/checks", ident=1, sha=OVER, ago=SILENT_S)
    fresh = scene.left("agent/format", ident=2, sha=OVER, ago=SILENT_S - 60)
    scene.turn(0)
    assert (old.shown, fresh.status) == (("error", texts.LEFT), "in_progress")


def test_on_an_open_head_the_hub_does_not_check_they_end_after_its_patience(scene: Scene) -> None:
    scene.set(responsible_task=None)
    patience = int(checkruns.PATIENCE.total_seconds())
    left = scene.left("agent/checks", ident=1, ago=patience - 60)
    assert scene.write() == 0
    assert scene.write(60) == 1
    assert left.shown == ("error", texts.LEFT)


def test_a_left_check_run_of_the_migrations_ends_without_a_verdict(scene: Scene) -> None:
    """The hub reports them as a commit status, so no newer check run would ever replace a `cancelled` one."""
    left = scene.left("agent/migrations", ident=1, sha=OVER, ago=SILENT_S)
    assert scene.write() == 1
    assert left.shown == ("neutral", texts.LEFT)


@pytest.mark.parametrize("name", ["agent/light-checks", "agent/hub", "agent/approval", "test"])
def test_the_hub_ends_no_check_run_it_does_not_report(scene: Scene, name: str) -> None:
    left = scene.left(name, ident=1, sha=OVER, ago=10 * SILENT_S)
    assert scene.write() == 0
    assert left.status == "in_progress"


def test_a_controller_that_comes_back_finds_no_check_run_of_the_hub_unfinished(scene: Scene) -> None:
    orders = running(scene)
    theirs = scene.left("agent/checks", ident=1, sha=NEXT, ago=10 * SILENT_S)
    device_leads(scene)
    for order in orders.values():
        scene.report(order, "ended")
    scene.turn()
    assert scene.github.last() == ("success", "2 of 2 passed")
    assert (scene.github.unfinished(), theirs.status) == ([("agent/checks", NEXT)], "in_progress")


# -- the commit statuses that stand already ----------------------------------------------------------------------------


def stands(scene: Scene, context: str, status: str = "pending", conclusion: str | None = None) -> None:
    scene.desk.execute(
        "INSERT INTO hub.core_check (id, org_id, repo_id, head_sha, kind, name, status, conclusion, github_id, read_at)"
        " VALUES (gen_random_uuid(), %s, %s, %s, 'status', %s, %s, %s, 5, now())",
        str(scene.desk.org),
        scene.repo,
        HEAD,
        context,
        status,
        conclusion,
    )


def test_a_status_from_before_the_check_runs_follows_to_the_end(scene: Scene) -> None:
    """A status is never deleted: left alone it would stay `pending` for ever, or red beside a green check run."""
    stands(scene, "agent/checks")
    stands(scene, "agent/ci")
    orders = running(scene)
    assert {name for name, _state, _text in scene.github.posted} == {"agent/checks", "agent/ci"}
    for order in orders.values():
        scene.report(order, "ended")
    scene.turn()
    said = {name: (state, text) for name, state, text in scene.github.posted}
    assert said == {
        "agent/checks": ("success", "passed in 1m01s: 3 passed"),
        "agent/ci": ("success", "2 of 2 passed"),
    }
    assert scene.github.last() == ("success", "2 of 2 passed")


def test_a_head_the_hub_reported_with_statuses_alone_goes_on_with_both(scene: Scene) -> None:
    """The head was open when the release came: its rows say what was posted, and it has no check run."""
    scene.review()
    jobs.plan(scene.context)
    scene.desk.execute("UPDATE hub.ci_head SET posted = 'pending [0123456789ab] 0 of 2 running, 2 queued'")
    scene.desk.execute("UPDATE hub.ci_check SET posted = 'pending [0123456789ab] queued'")
    scene.set(state="closed")
    scene.turn()
    ended = ("error", "cancelled (closed)")
    assert {name: said for name, *said in scene.github.posted}["agent/checks"] == list(ended)
    assert {name for name, _state, _text in scene.github.posted} == {"agent/checks", "agent/format", "agent/ci"}
    assert {state for _name, state, _text in scene.github.posted} == {"error"}
    assert scene.github.runs == {}  # a head that is over gets no new check run


def test_a_status_github_refuses_holds_up_no_check_run(scene: Scene) -> None:
    stands(scene, "agent/checks")
    jobs.plan(scene.context)
    scene.github.fault = NotWritten("status_http_422")
    assert scene.write() == 3
    assert {run.name for run in scene.github.runs.values()} == {"agent/checks", "agent/format", "agent/ci"}
    scene.github.fault = None
    assert scene.write(1) == 0  # the claim still stands
    assert scene.write(AGAIN_S) == 1
    assert [name for name, _state, _text in scene.github.posted] == ["agent/checks"]


# -- the budget --------------------------------------------------------------------------------------------------------


def paced(monkeypatch: pytest.MonkeyPatch, room: int) -> live.Pace:
    """The real budget with `room` writes left for the check runs."""
    pace = live.Pace()
    pace.spend(live.PACE_BURST - live.ENTRY_KEEP - room)
    monkeypatch.setattr(live, "PACE", [pace])
    return pace


def test_without_room_the_pass_ends_and_the_next_one_goes_on(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    jobs.plan(scene.context)
    paced(monkeypatch, 2)
    assert (scene.write(), scene.write()) == (2, 0)
    assert scene.github.last() is None
    assert scene.write(int(live.PACE_SECONDS)) == 1  # the head was given free, not held for its claim
    assert scene.github.last() == ("pending", "waiting for a clean Review 1 record of this head")


def test_with_little_room_the_ends_go_first(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    """The head before was pushed over: its three ends go out before the three check runs of the new head."""
    running(scene)
    scene.set(head_sha=NEXT)
    jobs.plan(scene.context)
    paced(monkeypatch, 3)
    before = len(scene.github.sent)
    assert scene.write() == 3
    assert {status for _method, _name, status, _conclusion in scene.github.sent[before:]} == {"completed"}
    assert scene.github.unfinished() == []


def test_an_end_on_a_later_page_goes_before_the_new_phases_on_the_first(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every page of the due heads is read before the first write. One head a page: the new head is on the first, the
    one it pushed over, with three ends, on the second, and there is room for three writes only."""
    running(scene)
    scene.set(head_sha=NEXT)
    jobs.plan(scene.context)
    scene.desk.execute(
        "UPDATE hub.ci_head SET post_after = %s::timestamptz"
        " - CASE WHEN head_sha = %s THEN interval '1 hour' ELSE interval '0' END",
        scene.hub.clock(),
        NEXT,
    )
    paced(monkeypatch, 3)
    monkeypatch.setattr(statuses, "HEADS", 1)
    steps: list[tuple[str, Any]] = []
    due, send = statuses._due, scene.github.send

    def read(*args: Any) -> Any:
        found = due(*args)
        steps.append(("read", [head.sha for head, _turn, _rank in found]))
        return found

    def wrote(org: str, repo: str, ident: int | None, body: dict[str, Any]) -> tuple[str, int | None]:
        steps.append(("write", body["status"]))
        return send(org, repo, ident, body)

    monkeypatch.setattr(statuses, "_due", read)
    monkeypatch.setattr(scene.github, "send", wrote)
    assert scene.write() == 3
    assert steps == [("read", [NEXT]), ("read", [HEAD]), ("read", []), *[("write", "completed")] * 3]
    assert scene.github.unfinished() == []


def test_a_rate_limit_stops_every_write_for_a_minute(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    jobs.plan(scene.context)
    paced(monkeypatch, 10)
    scene.github.answer = "rate_limited"
    assert scene.write() == 0
    assert len(scene.github.sent) == 1
    scene.github.answer = checkrun.DONE
    assert scene.write(int(live.HOLD.total_seconds()) - 1) == 0
    assert len(scene.github.sent) == 1
    assert scene.write(2) == 3


# -- a head that is over for long --------------------------------------------------------------------------------------


def test_an_end_github_does_not_take_is_tried_until_github_forgot_the_check_run(scene: Scene) -> None:
    running(scene)
    scene.set(state="closed")
    jobs.plan(scene.context)
    scene.github.answer = "held:unreachable"
    scene.write()
    scene.write(int(statuses.GIVE_UP.total_seconds()))
    tried = len(scene.github.sent)
    scene.write(AGAIN_S)
    assert len(scene.github.sent) == tried  # once an hour from now on
    scene.github.answer = checkrun.DONE
    assert scene.write(int(statuses.SELDOM.total_seconds())) == 3
    assert scene.github.unfinished() == []


def test_a_head_nothing_can_end_is_settled_when_github_has_ended_it(scene: Scene) -> None:
    running(scene)
    scene.set(state="closed")
    jobs.plan(scene.context)
    scene.github.answer = "held:unreachable"
    scene.write()
    scene.write(int(statuses.FORGOTTEN.total_seconds()))
    assert scene.desk.rows("SELECT count(*) FROM hub.ci_head WHERE settled_at IS NULL")[0][0] == 0


def test_every_check_run_the_hub_writes_leads_to_the_page_of_the_head(scene: Scene) -> None:
    given: list[dict[str, Any]] = []
    real = scene.github.send

    def seen(org: str, repo: str, ident: int | None, body: dict[str, Any]) -> tuple[str, int | None]:
        given.append(body)
        return real(org, repo, ident, body)

    scene.github.send = seen  # type: ignore[assignment,method-assign]
    scene.turn()
    [(head, task)] = scene.desk.rows("SELECT id, task_id FROM hub.ci_head WHERE number = %s", NUMBER)
    origin = scene.context.config.public.origin
    assert {body["details_url"] for body in given} == {f"{origin}/o/{scene.desk.org}/t/{task}?tab=ci&run={head}"}
    assert {body["head_sha"] for body in given} == {HEAD}
