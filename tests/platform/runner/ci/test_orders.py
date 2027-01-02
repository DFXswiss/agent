"""A result from before a restart never covers what another controller reported since (ADR-4550 amendment 7, point 7):
the orders of `orders.py` through a whole controller, and the cases of the review by name."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_runner.ci.check_runs import Book
from agent_runner.ci.github import REPLACED

from .kit import REPO, SHA
from .orders import CORE, MODES, OTHER, RED, SAYS, Order, Play, core, drawn, play
from .test_again import SCHEDULE
from .test_check_run_life import ALL, GIVEN_UP_S, RESULTS, SETTLED_S, UNIT, Scene, _reports, _stands, _tidied
from .test_starts_controller import OTHER as START
from .test_starts_controller import Hub, StartsLink, rerun

BEFORE = Path(__file__).with_name("orders_before.json")
"""What is green at the end of each order on `develop` before #5566 (`orders.Play.green`, its commit in `commit`)."""
ORDERS = [*core(), *drawn(160, 5566)]
PASSED = "passed in 2m05s: 3 passed, 0 failed"


@pytest.mark.parametrize("mode", MODES)
def test_no_saved_result_covers_what_another_controller_said_since(tmp_path: Path, mode: str) -> None:
    """In every order, at every step: no report of this controller from before its restart is a success while another
    one's failure, error or newer start of the name exists, and no saved failure stands over its success. No order ends
    greener than before #5566, and without another controller each ends as it did."""
    before = json.loads(BEFORE.read_text(encoding="utf-8"))["green"]
    wrong: dict[str, object] = {}
    for at, order in enumerate(one for one in ORDERS if one.mode == mode):
        (found, now), then = play(tmp_path / str(at), order), before[str(order)]
        greener = ("1", "0") in zip(now, then, strict=True)
        if found or greener or (now != then and not set(order.steps) & set(SAYS)):
            wrong[str(order)] = (found, now, then)
    assert wrong == {}


def test_the_orders_are_the_same_every_time_and_all_are_compared() -> None:
    assert drawn(50, 1) == drawn(50, 1)
    assert set(json.loads(BEFORE.read_text(encoding="utf-8"))["green"]) == {str(order) for order in ORDERS}
    assert {order.stop for order in ORDERS} == {"whole", "unread", "lost", "unposted"}
    assert len(core()) == len(MODES) * 4 * (len(CORE) + len(RED))


@pytest.mark.parametrize("before", ["unread", "both"])
@pytest.mark.parametrize(
    ("steps", "after"),
    [
        ("f", [("failure", OTHER)]),
        ("fp", [("failure", OTHER), ("cancelled", REPLACED)]),
        ("p", [("cancelled", REPLACED)]),
    ],
)
def test_a_success_of_the_ledger_stays_under_the_other_controllers_report(
    tmp_path: Path, before: str, steps: str, after: list[tuple[str, str]]
) -> None:
    """The check passed on its second attempt, and the controller stops before the commit's record was read, or while it
    still reported statuses as well. Another one reports a failure, begins anew, or both. Red on the old state: the
    ledger's success counted as a new one and got a run over the failure, or went into the run that waited."""
    order = Order("both-check_runs" if before == "both" else "check_runs", "success", "unread", f"{steps}RTRT")
    played = Play(tmp_path, order)
    played.scene.link = played.scene.control.link = link = StartsLink(Hub())
    link.schedule = SCHEDULE
    played.go()
    scene, own = played.scene, ("success", PASSED)
    assert scene.runs(UNIT)[-len(after) - 1 :] == [own, *after]
    assert scene.runs(ALL)[-1][0] != "success"
    assert "unit (outdated)" in scene.control.heads[(REPO, 7)].summary()[1]
    assert (played.wrong, scene.unfinished()) == ([], [])
    # a new result is one of this start: it goes over the other controller's, and the aggregate passes again
    link.hub.starts[START] = rerun(START, checks=("unit",))
    for _ in range(4):
        scene.tick()
        scene.finish()
    scene.tick()
    assert [scene.runs(name)[-1] for name in (UNIT, ALL)] == [own, ("success", "2 of 2 passed")]
    assert scene.unfinished() == []


def test_a_newer_status_counts_before_an_older_check_run(tmp_path: Path) -> None:
    """The repository went from check runs to statuses: the other controller's success is a check run, its failure after
    that a status. Red on the old state: the saved success went over the failure."""
    played = Play(tmp_path, Order("check_runs-statuses", "success", "unread", "sRTfR"))
    played.go()
    assert played.wrong == []
    assert [played.scene.statuses(name)[-1] for name in (UNIT, ALL)] == ["failure", "failure"]


def test_a_saved_success_changes_no_status_of_another_controller(tmp_path: Path) -> None:
    """A commit status stands there from before the repository reported check runs only, and the other controller's
    failure is the newest of both. Red on the old state, and before #5566: the check run stayed red and the status went
    green."""
    scene = Scene(tmp_path, "both")
    _reports(scene, "success", "passed")
    scene.time += 30
    _stands(scene, "failure")
    body = {"state": "failure", "context": UNIT, "description": OTHER}
    scene.double.statuses.append((REPO, SHA, body))
    scene.record.told.append((scene.record.wall(), {"sha": SHA, "context": UNIT, "state": "failure"}))
    scene.start("check_runs")
    for _ in range(3):
        scene.time += SETTLED_S
        _tidied(scene)
    assert (scene.statuses(UNIT), scene.runs(UNIT)[-1]) == (
        ["success", "failure"],
        ("failure", "of another start"),
    )
    _reports(scene, "success", "passed")  # a new one goes to both
    assert (scene.statuses(UNIT)[-1], scene.runs(UNIT)[-1]) == ("success", ("success", "passed"))


@pytest.mark.parametrize("reports", ["statuses", "both", "check_runs"])
def test_a_saved_report_waits_for_the_record_and_is_no_failure_of_github(tmp_path: Path, reports: str) -> None:
    """Nobody else reported: the saved success goes out once the hub's record is whole, and the wait counts no failed
    call."""
    played = Play(tmp_path, Order(reports, "success", "unposted", ""))
    played.first()
    played.begin()
    scene = played.scene
    assert "success" not in [state for state, _text in scene.runs(UNIT)] + scene.statuses(UNIT)
    assert not scene.control.metrics.github
    played.settle()
    shown = {state for (_form, name), (state, *_own) in played.shown().items() if name in (UNIT, ALL)}
    assert shown == {"success"}


@pytest.mark.parametrize(("saved", "sent"), [("failure", True), ("success", False)])
def test_the_clocks_may_be_a_minute_apart_and_no_saved_success_gains_by_it(
    tmp_path: Path, saved: str, sent: bool
) -> None:
    """The creation of a result made nothing, and GitHub's time of another controller's run is half a minute off: in
    doubt the saved failure is sent, and the saved success gives way. Red on the old state for both: the times were
    compared to the second."""
    scene = Scene(tmp_path)
    other = "success" if saved == "failure" else "failure"
    at = scene.time
    scene.time = at + (30 if saved == "failure" else -30)  # GitHub's clock ahead, or behind
    _stands(scene, other)
    scene.time = at
    scene.double.faults["check_runs"] = [(502, {})]
    _reports(scene, saved, RESULTS[saved], "server_error")
    scene.start()
    for _ in range(8):
        scene.time += GIVEN_UP_S / 4
        _tidied(scene)
    assert (scene.runs(UNIT)[-1][0] == saved) is sent


def test_what_the_others_said_is_kept_over_restarts_until_a_new_success(tmp_path: Path) -> None:
    path = tmp_path / "check-runs.json"
    book = Book(path)
    key = ("example-org/example", SHA, UNIT)
    book.others[key], book.posted[key] = "failure", "success"
    assert book.save()
    again = Book.at(path, lambda _line: None)
    assert (again.others, again.posted) == ({key: "failure"}, {key: "success"})
    again.forget(key[0], {SHA})
    assert again.others == {key: "failure"}
    again.forget(key[0], set())
    assert (again.others, again.posted) == ({}, {})
    data = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps({**data, "others": [[1, 2], "x"], "posted": None}), encoding="utf-8")
    assert Book.at(path, lambda _line: None).others == {}


def test_only_a_new_success_lifts_what_another_controller_said(tmp_path: Path) -> None:
    """Of the aggregate: a new failure of one check says nothing of the saved one beside it."""
    app = Scene(tmp_path).app
    key = (REPO.lower(), SHA, ALL)
    for said, state, kept in (
        ("failure", "failure", True),
        ("failure", "pending", True),
        ("failure", "success", False),
        ("success", "pending", True),
        ("success", "failure", False),
    ):
        app.runs.others = {key: said}
        app._renewed(key, state)
        assert (key in app.runs.others) is kept, (said, state)
