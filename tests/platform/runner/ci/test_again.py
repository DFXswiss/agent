"""A check that ended in a fault of the platform runs again (contracts/changes/CI-RETRY.md): by the hub's retry
schedule that the runner hands to the controller (`Controller._ask_retry`, `Controller._again`), and by a person's new
manual command for a check whose run ended `error` or a heavy one whose run ended `failure`
(`Controller._order_again`). The runner's socket and GitHub are the in-memory doubles of `test_controller.py`."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agent_hub.capacity import ci_retry
from agent_runner.ci.area import BACKOFF_MAX_S, NOT_READY, schedule_of
from agent_runner.ci.controller import (
    LEDGER,
    LEFTOVER_KEEP_S,
    LEFTOVER_MAX,
    NEW_DEFINITION,
    NOT_CHECKED,
    PAUSED,
    UNJUDGED_KEEP_S,
    Controller,
    Orphan,
    orphan_of,
)
from agent_runner.ci.github import Commands, Order, Pull
from agent_runner.ci.link import LinkRefused
from agent_runner.ci.repos import Repository

from .kit import PR_OWNER, REPO, SHA
from .test_controller import (
    DEFINITION,
    NEW,
    ROOM_4,
    SINCE,
    VERSION,
    FakeGitHub,
    FakeLink,
    _controller,
    _statuses,
    _statuses_entry,
    _tick,
)

ONE_HEAVY = DEFINITION.replace(b'"light"', b'"heavy"', 1)
"""`unit` heavy, `lint` light: they run side by side (of two heavy checks of a pull request one runs at a time)."""
HEAVY_VERSION = hashlib.sha256(ONE_HEAVY).hexdigest()[:12]
"""The digest of `ONE_HEAVY` in the keys of its checks (`definition.version_of`)."""
SCHEDULE = {
    "attempts": 3,
    "backoff_s": [60, 300],
    "reasons": ["workvm_unavailable", "vm_lost", "upstream_error", "runner_restarted"],
}
"""A schedule as the runner hands it on (`area.schedule_of`)."""


class ScheduleLink(FakeLink):
    """The runner's CI area with the hub's schedule (`retry`); `schedule` None: an area without one."""

    def __init__(self, schedule: dict[str, Any] | None) -> None:
        super().__init__()
        self.schedule = schedule

    async def call(self, op: str, **body: Any) -> dict[str, Any]:
        if op == "retry":
            self.calls.append((op, body))
            return {"retry": self.schedule}
        return await super().call(op, **body)


def _scene(
    tmp_path: Path, schedule: dict[str, Any] | None = SCHEDULE
) -> tuple[Controller, ScheduleLink, FakeGitHub, list[float], list[str]]:
    control, _link, github, clock, logs = _controller(tmp_path)
    link = ScheduleLink(schedule)
    control.link = link
    return control, link, github, clock, logs


def _keys(link: FakeLink) -> list[str]:
    return [body["key"] for body in link.ops("check")]


def _started(control: Controller, link: FakeLink, github: FakeGitHub, clock: list[float]) -> None:
    """Poll and tick until both light checks of the head run (`unit` is `ck-...1`, `lint` `ck-...2`)."""
    _tick(control)
    clock[0] += 10.0
    _tick(control, poll=False)
    assert _keys(link) == [f"{REPO}#7@{SHA}/{VERSION}/unit", f"{REPO}#7@{SHA}/{VERSION}/lint"]


def test_an_infrastructure_error_runs_again_after_the_hubs_wait(tmp_path: Path) -> None:
    control, link, github, clock, logs = _scene(tmp_path)
    _started(control, link, github, clock)
    link.finish("ck-000000000001", "error", reason="vm_lost", duration_ms=0, summary=None)
    link.finish("ck-000000000002")
    clock[0] += 10.0
    _tick(control, poll=False)
    assert _statuses(github, "agent/unit")[-1] == ("pending", "retry 2/3 after vm_lost")
    assert _statuses(github, "agent/ci")[-1][0] == "pending"  # the aggregate waits for the run again
    assert len(link.ops("check")) == 2  # not before the wait of 60 s
    audited = [(audit["detail"]["result"], audit["detail"]["reason"]) for audit in link.audits[1:]]
    assert audited == [("error", "vm_lost"), ("passed", None)]  # the ended run is audited as it ended
    assert any(line.startswith("ci.check_again number=7 check=unit run=2 reason=vm_lost wait_s=60") for line in logs)
    clock[0] += 50.0
    _tick(control, poll=False)
    assert len(link.ops("check")) == 2  # 60 s after its end, not yet
    clock[0] += 15.0
    _tick(control, poll=False)
    assert _keys(link)[-1] == f"{REPO}#7@{SHA}/{VERSION}/unit#1"  # a new key: the runner never joins the lost run
    assert _statuses(github, "agent/unit")[-1] == ("pending", "running")
    link.finish("ck-000000000003")
    clock[0] += 10.0
    _tick(control, poll=False)
    assert _statuses(github, "agent/unit")[-1][0] == "success"
    assert _statuses(github, "agent/ci")[-1][0] == "success"


@pytest.mark.parametrize("state", ["failed", "timed_out", "passed", "cancelled"])
def test_a_check_that_did_not_end_in_an_error_never_runs_again(tmp_path: Path, state: str) -> None:
    control, link, github, clock, _logs = _scene(tmp_path)
    _started(control, link, github, clock)
    link.finish("ck-000000000001", state, reason="vm_lost" if state == "cancelled" else None)
    link.finish("ck-000000000002")
    for _ in range(3):
        clock[0] += 400.0
        _tick(control)
    assert len(link.ops("check")) == 2
    assert _statuses(github, "agent/unit")[-1][0] != "pending"


def test_an_error_the_schedule_does_not_list_never_runs_again(tmp_path: Path) -> None:
    control, link, github, clock, _logs = _scene(tmp_path)
    _started(control, link, github, clock)
    link.finish("ck-000000000001", "error", reason="archive_missing", summary=None)
    link.finish("ck-000000000002")
    clock[0] += 400.0
    _tick(control)
    clock[0] += 400.0
    _tick(control)
    assert len(link.ops("check")) == 2
    assert _statuses(github, "agent/unit")[-1] == ("error", "error (archive_missing)")


def test_the_schedules_bound_ends_the_check_with_its_attempts(tmp_path: Path) -> None:
    schedule = {**SCHEDULE, "attempts": 2, "backoff_s": [0]}
    control, link, github, clock, _logs = _scene(tmp_path, schedule)
    _started(control, link, github, clock)
    link.finish("ck-000000000001", "error", reason="workvm_unavailable", duration_ms=0, summary=None)
    link.finish("ck-000000000002")
    clock[0] += 10.0
    _tick(control, poll=False)
    assert _statuses(github, "agent/unit")[-1] == ("pending", "retry 2/2 after workvm_unavailable")
    clock[0] += 10.0
    _tick(control, poll=False)
    assert _keys(link)[-1].endswith("/unit#1")
    link.finish("ck-000000000003", "error", reason="upstream_error", duration_ms=0, summary=None)
    for _ in range(3):
        clock[0] += 400.0
        _tick(control)
    assert len(link.ops("check")) == 3  # two runs, as the hub's bound says
    assert _statuses(github, "agent/unit")[-1] == ("error", "error (upstream_error) after 2 attempts")
    assert _statuses(github, "agent/ci")[-1][0] == "error"


def test_without_the_hubs_schedule_nothing_runs_again(tmp_path: Path) -> None:
    control, link, github, clock, _logs = _scene(tmp_path, None)
    _started(control, link, github, clock)
    link.finish("ck-000000000001", "error", reason="vm_lost", duration_ms=0, summary=None)
    link.finish("ck-000000000002")
    for _ in range(3):
        clock[0] += 400.0
        _tick(control)
    assert len(link.ops("check")) == 2
    assert _statuses(github, "agent/unit")[-1] == ("error", "error (vm_lost)")
    assert link.ops("retry")  # asked on every tick: an area without a schedule hands none


def test_the_retries_of_a_check_survive_a_restart_of_the_controller(tmp_path: Path) -> None:
    schedule = {**SCHEDULE, "attempts": 2, "backoff_s": [0]}
    control, link, github, clock, _logs = _scene(tmp_path, schedule)
    _started(control, link, github, clock)
    link.finish("ck-000000000001", "error", reason="vm_lost", duration_ms=0, summary=None)
    clock[0] += 10.0
    _tick(control, poll=False)  # queued again, run 2 of 2: the ledger keeps its count
    restarted, link2, github2, clock2, _logs2 = _scene(tmp_path, schedule)
    link2.next_check = 10
    link2.finish("ck-000000000002")  # lint, started before the restart, is taken back and has ended
    github2.open = github.open
    clock2[0] = clock[0]
    _tick(restarted)
    clock2[0] += 10.0
    _tick(restarted, poll=False)
    unit = [body for body in link2.ops("check") if body["check"]["name"] == "unit"]
    assert [body["key"] for body in unit] == [f"{REPO}#7@{SHA}/{VERSION}/unit#1"]
    link2.finish("ck-00000000000b", "error", reason="vm_lost", duration_ms=0, summary=None)
    clock2[0] += 400.0
    _tick(restarted)
    assert len([body for body in link2.ops("check") if body["check"]["name"] == "unit"]) == 1
    assert _statuses(github2, "agent/unit")[-1] == ("error", "error (vm_lost) after 2 attempts")


def test_a_check_the_restarted_runner_no_longer_knows_runs_again_by_the_hubs_own_schedule(tmp_path: Path) -> None:
    """The runner restarted under a running check (`result` answers `not_found`): the controller ends it `error`
    `runner_restarted`, and the schedule the hub really sends (`agent_hub.capacity.ci_retry`, through the area's
    `schedule_of`) runs it again - as the release head fa98772b of 2026-12-14 needed (agent/checks
    `runner_restarted`)."""
    schedule = schedule_of(ci_retry.policy())
    assert schedule is not None
    control, link, github, clock, _logs = _scene(tmp_path, schedule)
    _started(control, link, github, clock)
    del link.results["ck-000000000001"]
    link.fail["result"] = [LinkRefused("not_found")]
    link.finish("ck-000000000002")
    clock[0] += 10.0
    _tick(control, poll=False)
    # the run that was cut gave no result: it is run 1 again
    assert _statuses(github, "agent/unit")[-1] == ("pending", "retry 1/3 after runner_restarted")
    clock[0] += 61.0
    _tick(control, poll=False)
    assert _keys(link)[-1] == f"{REPO}#7@{SHA}/{VERSION}/unit#1"


def test_restarts_use_up_none_of_the_runs_a_real_fault_has(tmp_path: Path) -> None:
    """More restarts than the schedule has runs leave the check open; the faults it counts still have all of them, and
    after the last one the check ends `error`."""
    control, link, github, clock, _logs = _scene(tmp_path, {**_hub_schedule(), "attempts": 2})
    _started(control, link, github, clock)
    link.finish("ck-000000000002")
    ends = ["runner_restarted"] * 4 + ["vm_lost", "runner_restarted"]
    shown = ["retry 1/2 after runner_restarted"] * 4 + ["retry 2/2 after vm_lost", "retry 2/2 after runner_restarted"]
    check = 1
    for number, (reason, status) in enumerate(zip(ends, shown, strict=True), start=1):
        link.finish(f"ck-{check:012x}", "error", reason=reason, duration_ms=0, summary=None)
        clock[0] += 10.0
        _tick(control, poll=False)
        assert _statuses(github, "agent/unit")[-1] == ("pending", status)
        clock[0] += 301.0
        _tick(control, poll=False)
        assert _keys(link)[-1] == f"{REPO}#7@{SHA}/{VERSION}/unit#{number}"
        check = number + 2
    link.finish(f"ck-{check:012x}", "error", reason="vm_lost", duration_ms=0, summary=None)
    clock[0] += 10.0
    _tick(control, poll=False)
    assert _statuses(github, "agent/unit")[-1] == ("error", "error (vm_lost) after 2 attempts")


class LateLink(ScheduleLink):
    """A runner that started a moment ago: `retry` answers `not_ready` (no device state yet) `late` times, then the
    schedule; the check it ran before its restart is gone (`result` answers `not_found`)."""

    def __init__(self, schedule: dict[str, Any] | None, late: int) -> None:
        super().__init__(schedule)
        self.late = late

    async def call(self, op: str, **body: Any) -> dict[str, Any]:
        if op == "retry" and self.late > 0:
            self.late -= 1
            self.calls.append((op, body))
            raise LinkRefused(NOT_READY)
        return await super().call(op, **body)


@pytest.mark.parametrize(
    ("schedule", "last"),
    [(SCHEDULE, ("pending", "retry 2/3 after runner_restarted")), (None, ("error", "error (runner_restarted)"))],
)
def test_an_error_end_waits_until_the_runner_knows_the_hubs_schedule(
    tmp_path: Path, schedule: dict[str, Any] | None, last: tuple[str, str]
) -> None:
    """Review 1 of #1061: right after a restart of the runner its CI area serves at once, but the session environment
    has no device state yet, so `retry` answers `not_ready`. A check the restart lost (`runner_restarted`) must not be
    judged in that window - with no schedule it would stay `error` for good. Its run stays open until the schedule, or
    its definite absence, is known."""
    control, link, github, clock, logs = _scene(tmp_path, schedule)
    _started(control, link, github, clock)
    late = LateLink(schedule, late=2)
    late.results, late.next_check = link.results, link.next_check
    control.link = late
    late.fail["result"] = [LinkRefused("not_found")]
    link.finish("ck-000000000002")
    clock[0] += 10.0
    _tick(control, poll=False)  # not ready: the end is kept, its status says so (never a false "running")
    kept = ("pending", "ended (runner_restarted), waiting for the retry schedule")
    assert _statuses(github, "agent/unit")[-1] == kept
    assert any(line == "ci.check_unjudged number=7 check=unit" for line in logs)
    clock[0] += 10.0
    _tick(control, poll=False)  # still not ready
    assert _statuses(github, "agent/unit")[-1] == kept
    clock[0] += 10.0
    _tick(control, poll=False)  # the runner has its device state: the end is judged by what the hub sent
    assert _statuses(github, "agent/unit")[-1] == last
    assert len([body for body in late.ops("result") if body["check_id"] == "ck-000000000001"]) == 1


def test_a_kept_error_end_is_judged_without_a_schedule_after_its_limit(tmp_path: Path) -> None:
    """Review 1 round 2 of #1061: a runner that never gets its device state does not keep a check open for good;
    after `UNJUDGED_KEEP_S` the kept end is judged as without a schedule and ends `error`."""
    control, link, github, clock, logs = _scene(tmp_path)
    _started(control, link, github, clock)
    late = LateLink(SCHEDULE, late=1_000)
    late.results, late.next_check = link.results, link.next_check
    control.link = late
    link.finish("ck-000000000001", "error", reason="vm_lost", duration_ms=0, summary=None)
    link.finish("ck-000000000002")
    clock[0] += 10.0
    _tick(control, poll=False)
    assert _statuses(github, "agent/unit")[-1][0] == "pending"
    clock[0] += UNJUDGED_KEEP_S - 20.0
    _tick(control, poll=False)
    assert _statuses(github, "agent/unit")[-1][0] == "pending"  # not yet
    clock[0] += 20.0
    _tick(control, poll=False)
    assert _statuses(github, "agent/unit")[-1] == ("error", "error (vm_lost)")
    assert any(line == "ci.check_unjudged_ended number=7 check=unit" for line in logs)
    assert late.ops("check") == []  # never run again without the hub's schedule


def test_a_check_a_restart_cut_waits_for_the_schedule_however_late_the_runner_is(tmp_path: Path) -> None:
    """The restart is what keeps the schedule away: an end it caused never becomes final because the runner needs
    longer than `UNJUDGED_KEEP_S` to come back."""
    control, link, github, clock, logs = _scene(tmp_path)
    _started(control, link, github, clock)
    late = LateLink(_hub_schedule(), late=5)
    late.results, late.next_check = link.results, link.next_check
    control.link = late
    late.fail["result"] = [LinkRefused("not_found")]
    link.finish("ck-000000000002")
    for _ in range(5):
        clock[0] += UNJUDGED_KEEP_S
        _tick(control, poll=False)
        waiting = ("pending", "ended (runner_restarted), waiting for the retry schedule")
        assert _statuses(github, "agent/unit")[-1] == waiting
    clock[0] += 10.0
    _tick(control, poll=False)
    assert _statuses(github, "agent/unit")[-1] == ("pending", "retry 1/3 after runner_restarted")
    assert not any(line.startswith("ci.check_unjudged_ended") for line in logs)


def test_a_restart_of_the_controller_keeps_the_hubs_wait(tmp_path: Path) -> None:
    """Review 1 of #1061: the backoff is kept in the ledger on the wall clock, so a controller that restarts during the
    wait does not start the check at once; it starts once the rest of the wait has passed. Round 2: the restarted
    controller shows the same "retry N/M after REASON"."""
    control, link, github, clock, _logs = _scene(tmp_path)
    wall = [1_000_000.0]
    control.wall = lambda: wall[0]
    _started(control, link, github, clock)
    link.finish("ck-000000000001", "error", reason="vm_lost", duration_ms=0, summary=None)
    link.finish("ck-000000000002")
    clock[0] += 10.0
    _tick(control, poll=False)  # queued again, 60 s to wait
    assert _statuses(github, "agent/unit")[-1] == ("pending", "retry 2/3 after vm_lost")
    restarted, link2, github2, clock2, _logs2 = _scene(tmp_path)
    restarted.wall = lambda: wall[0]
    link2.next_check = 10
    clock2[0] = 5.0  # a new process: its monotonic clock starts anew
    wall[0] += 20.0
    _tick(restarted)
    assert [body for body in link2.ops("check") if body["check"]["name"] == "unit"] == []  # 40 s are left
    assert _statuses(github2, "agent/unit")[-1] == ("pending", "retry 2/3 after vm_lost")
    wall[0] += 30.0
    clock2[0] += 30.0
    _tick(restarted, poll=False)
    assert [body for body in link2.ops("check") if body["check"]["name"] == "unit"] == []  # 10 s are left
    wall[0] += 15.0
    clock2[0] += 15.0
    _tick(restarted, poll=False)
    assert [body["key"] for body in link2.ops("check") if body["check"]["name"] == "unit"] == [
        f"{REPO}#7@{SHA}/{VERSION}/unit#1"
    ]


def test_a_wall_clock_set_back_never_makes_the_kept_wait_longer_than_the_contract(tmp_path: Path) -> None:
    """Review 1 round 2 of #1061: the wall clock was set back a day while the controller restarted: the kept wait would
    be a day; it is capped at the contract's largest backoff (`BACKOFF_MAX_S`)."""
    control, link, github, clock, _logs = _scene(tmp_path)
    wall = [1_000_000.0]
    control.wall = lambda: wall[0]
    _started(control, link, github, clock)
    link.finish("ck-000000000001", "error", reason="vm_lost", duration_ms=0, summary=None)
    link.finish("ck-000000000002")
    clock[0] += 10.0
    _tick(control, poll=False)
    restarted, link2, _github2, clock2, _logs2 = _scene(tmp_path)
    restarted.wall = lambda: wall[0]
    link2.next_check = 10
    clock2[0] = 5.0
    wall[0] -= 86_400.0
    _tick(restarted)
    clock2[0] += BACKOFF_MAX_S - 10.0
    _tick(restarted, poll=False)
    assert [body for body in link2.ops("check") if body["check"]["name"] == "unit"] == []
    clock2[0] += 20.0
    _tick(restarted, poll=False)
    assert len([body for body in link2.ops("check") if body["check"]["name"] == "unit"]) == 1


@pytest.mark.parametrize("until", [-1.0, float("inf"), float("nan"), True, "soon"])
def test_a_kept_wait_that_is_no_time_is_refused(until: object) -> None:
    entry = Orphan(REPO, 7, SHA, VERSION, (("unit", None),)).entry()
    assert orphan_of({**entry, "waits": {"unit": 60.0}}) is not None
    assert orphan_of({**entry, "waits": {"unit": until}}) is None
    assert orphan_of({**entry, "again": {"unit": ["vm_lost", 3]}}) is not None
    for again in (["vm_lost", 0], ["Vm Lost", 3], ["vm_lost"], "vm_lost", ["vm_lost", True]):
        assert orphan_of({**entry, "again": {"unit": again}}) is None
    # `waits` and `again` that are no mapping at all
    assert orphan_of({**entry, "waits": [["unit", 60.0]]}) is None
    assert orphan_of({**entry, "again": [["unit", "vm_lost", 3]]}) is None


def test_the_ledger_leaves_out_an_ended_entry_that_does_not_fit_and_forgets_one_of_an_older_head(
    tmp_path: Path,
) -> None:
    """The `ended` entries of the ledger (`_load_ended`): one that is no object, or does not fit (a state outside the
    ends, a `pending` time of a run that did not end `error`), is left out; one whose pull request has another head now
    is forgotten (`_prune_ended`)."""
    control, _link, _github, _clock, _logs = _scene(tmp_path)
    good = {"repo": REPO, "number": 7, "sha": SHA, "version": VERSION, "name": "unit", "attempt": 1, "state": "error"}
    control._load_ended(
        [
            "unit",
            {**good, "state": "running"},
            {**good, "state": "passed", "pending": 1_000_000.0},
            {**good, "pending": float("nan")},
            {**good, "ordered": 1},
            {**good, "own": "yes"},
            {**good, "name": "lint", "pending": 1_000_000.0},
        ]
    )
    assert list(control.ended_runs) == [(REPO.lower(), 7, SHA, VERSION, "lint")]
    assert control.ended_runs[(REPO.lower(), 7, SHA, VERSION, "lint")][6] == 1_000_000.0
    repository = control.config.repositories[0]
    control._prune_ended(repository, [Pull(7, SHA, "develop")])
    assert list(control.ended_runs) == [(REPO.lower(), 7, SHA, VERSION, "lint")]  # still the head
    control._prune_ended(repository, [Pull(7, NEW, "develop")])
    assert control.ended_runs == {}
    # the pending `lint` entry of the old head got its last word for the newer head
    assert [(item.context, item.description) for item in control.leftovers] == [
        ("agent/lint", f"[{VERSION}] superseded by a newer head"),
        ("agent/ci", f"[{VERSION}] superseded by a newer head"),
    ]
    # `_end_waiting` forgets every ended run of the head, and gives a last word only to one whose decision waits
    control.leftovers.clear()
    control._load_ended([{**good, "pending": 1_000_000.0}, {**good, "name": "lint", "state": "passed"}])
    control._end_waiting(repository, 7, SHA, NOT_CHECKED)
    assert control.ended_runs == {}
    assert [item.context for item in control.leftovers] == ["agent/unit", "agent/ci"]


def _hub_schedule() -> dict[str, Any]:
    """The schedule the hub really sends (`agent_hub.capacity.ci_retry`), as the runner's area hands it on."""
    schedule = schedule_of(ci_retry.policy())
    assert schedule is not None
    return schedule


def _older_hub_schedule() -> dict[str, Any]:
    """The schedule of a hub from before the owner's rule of 2026-12-30: it lets a cut heavy check run again."""
    return {**_hub_schedule(), "heavy": {"attempts": 2, "reasons": ["runner_restarted"]}}


def _heavy_cut(control: Controller, link: FakeLink, late: int) -> LateLink:
    """The runner restarted under the heavy check `unit` and the light check `lint` of `_ordered`, while `lint` had
    passed: `result` of `unit` answers `not_found`, and the runner knows an older hub's schedule after `late` ticks."""
    restarted = LateLink(_older_hub_schedule(), late=late)
    link.finish("ck-000000000002")
    del link.results["ck-000000000001"]
    restarted.results, restarted.next_check = link.results, link.next_check
    restarted.fail["result"] = [LinkRefused("not_found")]
    control.link = restarted
    return restarted


@pytest.mark.parametrize("late", [0, 2])
def test_a_heavy_check_restarts_of_the_runner_cut_runs_again_each_time(tmp_path: Path, late: int) -> None:
    """An older hub that still sends `heavy`: the controller carries its schedule out, on the same head, under a new key
    and with a status that says so - also when the restarted runner has no device state yet (`late`), and also when the
    check is cut again and again."""
    control, link, github, clock, _orders = _ordered(tmp_path)
    restarted = _heavy_cut(control, link, late)
    for _ in range(late):
        clock[0] += 10.0
        _tick(control, poll=False)
        waiting = ("pending", "ended (runner_restarted), waiting for the retry schedule")
        assert _statuses(github, "agent/unit")[-1] == waiting
    clock[0] += 10.0
    _tick(control, poll=False)
    assert restarted.ops("check") == []  # not before the hub's wait
    for number in (1, 2, 3):
        assert _statuses(github, "agent/unit")[-1] == ("pending", "retry 1/2 after runner_restarted")
        clock[0] += 61.0
        _tick(control, poll=False)
        assert _keys(restarted)[-1] == f"{REPO}#7@{SHA}/{HEAVY_VERSION}/unit#{number}"
        assert _statuses(github, "agent/unit")[-1] == ("pending", "running")
        restarted.finish(f"ck-{number + 2:012x}", "error", reason="runner_restarted", duration_ms=0, summary=None)
        clock[0] += 10.0
        _tick(control, poll=False)
    assert len(restarted.ops("check")) == 3
    assert _statuses(github, "agent/unit")[-1] == ("pending", "retry 1/2 after runner_restarted")


def test_a_hub_that_counts_every_run_bounds_a_cut_heavy_check(tmp_path: Path) -> None:
    """A hub from before `uncounted`: the controller keeps to the bound it was sent and has no rule of its own."""
    control, link, github, clock, _orders = _ordered(tmp_path)
    restarted = _heavy_cut(control, link, 0)
    assert restarted.schedule is not None
    del restarted.schedule["uncounted"]
    clock[0] += 10.0
    _tick(control, poll=False)
    assert _statuses(github, "agent/unit")[-1] == ("pending", "retry 2/2 after runner_restarted")
    clock[0] += 61.0
    _tick(control, poll=False)
    restarted.finish("ck-000000000003", "error", reason="runner_restarted", duration_ms=0, summary=None)
    for _ in range(3):
        clock[0] += 400.0
        _tick(control)
    assert len(restarted.ops("check")) == 1
    assert _statuses(github, "agent/unit")[-1] == ("error", "error (runner_restarted) after 2 attempts")


def test_a_restart_of_the_controller_keeps_the_wait_of_a_cut_heavy_check(tmp_path: Path) -> None:
    """A release of the platform restarts the controller as well: the heavy check waiting for its run again comes back
    from the ledger with its wait and its status, and a further cut leaves it open too."""
    control, link, _github, clock, orders = _ordered(tmp_path)
    wall = [1_000_000.0]
    control.wall = lambda: wall[0]
    _heavy_cut(control, link, 0)
    clock[0] += 10.0
    _tick(control, poll=False)
    again, link2, github2, clock2, _logs2 = _scene(tmp_path, _older_hub_schedule())
    github2.files["develop"] = ONE_HEAVY
    link2.next_check = 10
    again.wall = lambda: wall[0]

    async def commands(repository: Repository) -> Commands:
        return Commands(tuple(orders))

    again.commands = commands
    clock2[0] = 5.0  # a new process: its monotonic clock starts anew
    wall[0] += 20.0
    _tick(again)
    assert [body for body in link2.ops("check") if body["check"]["name"] == "unit"] == []  # 40 s are left
    assert _statuses(github2, "agent/unit")[-1] == ("pending", "retry 1/2 after runner_restarted")
    wall[0] += 41.0
    clock2[0] += 41.0
    _tick(again, poll=False)
    unit = [body["key"] for body in link2.ops("check") if body["check"]["name"] == "unit"]
    assert unit == [f"{REPO}#7@{SHA}/{HEAVY_VERSION}/unit#1"]
    for check_id in list(link2.results):
        link2.finish(check_id, "error", reason="runner_restarted", duration_ms=0, summary=None)
    clock2[0] += 10.0
    wall[0] += 10.0
    _tick(again, poll=False)
    assert _statuses(github2, "agent/unit")[-1] == ("pending", "retry 1/2 after runner_restarted")


def _heavy_waits(tmp_path: Path, **changes: Any) -> list[float]:
    """The runner restarted under the ordered heavy check `unit` and has no device state yet, so its retry decision
    waits in the ledger, when the controller stops as well. Returns the clock."""
    control, link, github, clock, _orders = _ordered(tmp_path, **changes)
    _heavy_cut(control, link, 1_000)
    clock[0] += 10.0
    _tick(control)
    waiting = ("pending", "ended (runner_restarted), waiting for the retry schedule")
    assert _statuses(github, "agent/unit")[-1] == waiting
    return clock


def test_an_ordered_heavy_check_runs_again_on_a_draft_when_runner_and_controller_restart(tmp_path: Path) -> None:
    """Review 1 of #3866: the ledger did not keep that a command had ordered a check whose retry decision waited, so
    its run again stayed paused on a draft without the label `ci`. It runs there as without a restart."""
    clock = _heavy_waits(tmp_path)
    again, link2, github2, clock2, _logs2 = _scene(tmp_path, _older_hub_schedule())
    github2.files["develop"] = ONE_HEAVY
    github2.open = [Pull(7, SHA, "develop", draft=True)]
    link2.next_check = 10
    clock2[0] = clock[0]
    _tick(again)
    assert _statuses(github2, "agent/unit")[-1] == ("pending", "retry 1/2 after runner_restarted")
    clock2[0] += 61.0
    _tick(again)
    unit = [body["key"] for body in link2.ops("check") if body["check"]["name"] == "unit"]
    assert unit == [f"{REPO}#7@{SHA}/{HEAVY_VERSION}/unit#1"]


@pytest.mark.parametrize("ending", ["newer_head", "definition", "refused"])
def test_a_waiting_heavy_decision_gets_its_last_word_with_aggregate_statuses(tmp_path: Path, ending: str) -> None:
    """Review 1 of #3866: a heavy check posts its own status also with `statuses` = `aggregate` (`posts_check`), so a
    waiting decision a restarted controller cannot restore ends that status as well, not `agent/ci` alone."""
    repositories = [_statuses_entry("aggregate")]
    clock = _heavy_waits(tmp_path, repositories=repositories)
    again, _link, github2, clock2, _logs2 = _controller(tmp_path, repositories=repositories)
    link2 = ScheduleLink(_older_hub_schedule())
    link2.next_check = 10
    again.link = link2
    github2.files["develop"] = ONE_HEAVY + (b"\n" if ending == "definition" else b"")
    if ending == "newer_head":
        github2.open = [Pull(7, NEW, "develop")]
    if ending == "refused":
        link2.pulls = {}  # no owner
    note = {"newer_head": "superseded by a newer head", "definition": NEW_DEFINITION, "refused": NOT_CHECKED}[ending]
    clock2[0] = clock[0]
    for _ in range(2):
        _tick(again)
        clock2[0] += 10.0
    assert again.ended_runs == {}
    assert ("error", note) in _of(github2, SHA, "agent/unit")
    # under a changed definition the followed head reports the aggregate itself (its light check), so it stays its own
    assert (("error", note) in _of(github2, SHA, "agent/ci")) == (ending != "definition")
    assert _of(github2, SHA, "agent/lint") == []  # a light check posts no status of its own here


def test_a_waiting_light_decision_gets_its_last_word_on_the_aggregate_alone(tmp_path: Path) -> None:
    """Review 1 of #3866: with `statuses` = `aggregate` a light check posts no status of its own, so the last word of
    its waiting decision goes to `agent/ci` alone (`_end_waiting`)."""
    repositories = [_statuses_entry("aggregate")]
    control, link, github, clock, _logs = _controller(tmp_path, repositories=repositories)
    _started(control, link, github, clock)
    late = LateLink(SCHEDULE, late=1_000)
    late.results, late.next_check = link.results, link.next_check
    control.link = late
    link.finish("ck-000000000001", "error", reason="vm_lost", duration_ms=0, summary=None)
    link.finish("ck-000000000002")
    clock[0] += 10.0
    _tick(control)
    again, _link, github2, clock2, _logs2 = _controller(tmp_path, repositories=repositories)
    link2 = ScheduleLink(SCHEDULE)
    link2.next_check = 10
    again.link = link2
    github2.open = [Pull(7, NEW, "develop")]
    clock2[0] = clock[0]
    _tick(again)
    clock2[0] += 10.0
    _tick(again)
    assert ("error", "superseded by a newer head") in _of(github2, SHA, "agent/ci")
    assert _of(github2, SHA, "agent/unit") == []


def test_a_heavy_check_a_restart_cut_stays_as_it_ended(tmp_path: Path) -> None:
    """The owner's rule of 2026-12-30 (ADR-1929, last amendment): the hub sends no `heavy`, and the device has no
    default of its own (KONZEPT E-76), so no heavy check runs again by itself."""
    control, link, github, clock, _orders = _ordered(tmp_path)
    restarted = _heavy_cut(control, link, 0)
    restarted.schedule = _hub_schedule()  # lists `runner_restarted` for light checks only
    assert "runner_restarted" in restarted.schedule["reasons"]
    for _ in range(3):
        clock[0] += 400.0
        _tick(control)
    assert restarted.ops("check") == []
    assert _statuses(github, "agent/unit")[-1] == ("error", "error (runner_restarted)")


def test_a_heavy_check_runs_again_after_another_error_only_by_a_persons_command(tmp_path: Path) -> None:
    """Review 1 round 2 of #1061 (ADR-902: heavy suites only by hand): with the hub's schedule a heavy check that ended
    `vm_lost` does not run again by itself - not even after its wait - only a new command runs it again."""
    control, link, github, clock, orders = _ordered(tmp_path)
    schedule_link = ScheduleLink(_hub_schedule())
    schedule_link.results, schedule_link.next_check = link.results, link.next_check
    control.link = schedule_link
    link.finish("ck-000000000001", "error", reason="vm_lost", duration_ms=0, summary=None)
    link.finish("ck-000000000002")
    for _ in range(3):
        clock[0] += 400.0
        _tick(control)
    assert schedule_link.ops("check") == []
    assert _statuses(github, "agent/unit")[-1] == ("error", "error (vm_lost)")
    orders.append(Order(2, 7, SHA, ("unit",), 2_000_100.0))
    _tick(control)
    assert [body["key"] for body in schedule_link.ops("check")] == [f"{REPO}#7@{SHA}/{HEAVY_VERSION}/unit#1"]


class JoinLink(ScheduleLink):
    """A runner that joins a `check` of a key it ran within the hour (`area.Area.check`, `KEEP_S`): the same check ID,
    and so its result - also across a restart of the controller (`keys` and `results` shared)."""

    def __init__(self, schedule: dict[str, Any] | None, keys: dict[str, str], results: dict[str, Any]) -> None:
        super().__init__(schedule)
        self.keys = keys
        self.results = results

    async def call(self, op: str, **body: Any) -> dict[str, Any]:
        if op == "check" and body["key"] in self.keys:
            self.calls.append((op, body))
            return {"check_id": self.keys[body["key"]]}  # joined: the earlier check, with its result
        answer = await super().call(op, **body)
        if op == "check":
            self.keys[body["key"]] = answer["check_id"]
        return answer


def test_after_a_restart_a_light_check_whose_retry_passed_stays_a_success(tmp_path: Path) -> None:
    """Review 1 rounds 3 and 6 of #1061: attempt 0 ended `vm_lost`, retry #1 passed; the controller restarts while
    the runner still keeps both keys and queues the light checks again. The success is restored as ended from the
    ledger with its status and starts nothing - never under the first key, which would join the `error` and post
    "retry 2/3" over the success."""
    keys: dict[str, str] = {}
    control, _link, github, clock, _logs = _scene(tmp_path, {**SCHEDULE, "backoff_s": [0]})
    link = JoinLink({**SCHEDULE, "backoff_s": [0]}, keys, {})
    control.link = link
    _started(control, link, github, clock)
    link.finish("ck-000000000001", "error", reason="vm_lost", duration_ms=0, summary=None)
    link.finish("ck-000000000002")
    clock[0] += 10.0
    _tick(control, poll=False)  # queued again
    clock[0] += 10.0
    _tick(control, poll=False)  # retry #1 starts
    link.finish("ck-000000000003")
    clock[0] += 10.0
    _tick(control, poll=False)
    success = _statuses(github, "agent/unit")[-1]
    assert success[0] == "success"
    restarted, _link2, github2, clock2, _logs2 = _scene(tmp_path)
    link2 = JoinLink(SCHEDULE, keys, link.results)
    link2.next_check = 10
    restarted.link = link2
    clock2[0] = clock[0]
    _tick(restarted)
    clock2[0] += 10.0
    _tick(restarted, poll=False)
    unit = [body["key"] for body in link2.ops("check") if body["check"]["name"] == "unit"]
    assert unit == []  # the success after the retry is restored as ended (round 6): never the error of the first key
    assert _statuses(github2, "agent/unit")[-1] == success  # the very description GitHub took (`status`)
    assert not any(description.startswith("retry") for _state, description in _statuses(github2, "agent/unit"))


def _without_status(tmp_path: Path) -> None:
    """The ledger as a controller before round 6 wrote it: no `status` of an ended run, so a restart rebuilds the
    status from the kept reason and count."""
    ledger = tmp_path / "spool" / LEDGER
    data = json.loads(ledger.read_text(encoding="utf-8"))
    for entry in data.get("ended", []):
        entry.pop("status", None)
    ledger.write_text(json.dumps(data), encoding="utf-8")


def _restarted(
    tmp_path: Path, schedule: dict[str, Any] | None, keys: dict[str, str], link: JoinLink, clock: list[float]
) -> tuple[Controller, JoinLink, FakeGitHub, list[float]]:
    """The controller restarted on the same spool, its runner the same (`keys`, `results`)."""
    restarted, _link2, github2, clock2, _logs2 = _scene(tmp_path, schedule)
    link2 = JoinLink(schedule, keys, link.results)
    link2.next_check = 10
    restarted.link = link2
    clock2[0] = clock[0]
    return restarted, link2, github2, clock2


def test_after_a_restart_a_check_that_used_its_runs_gets_no_fresh_budget(tmp_path: Path) -> None:
    """Review 1 round 4 of #1061: the bound was used up (2 of 2 runs, both `upstream_error`); after a restart the
    light check is restored as ended with its final error - and the schedule must not run it a third time."""
    schedule = {**SCHEDULE, "attempts": 2, "backoff_s": [0]}
    keys: dict[str, str] = {}
    control, _link, github, clock, _logs = _scene(tmp_path, schedule)
    link = JoinLink(schedule, keys, {})
    control.link = link
    _started(control, link, github, clock)
    link.finish("ck-000000000001", "error", reason="upstream_error", duration_ms=0, summary=None)
    link.finish("ck-000000000002")
    clock[0] += 10.0
    _tick(control, poll=False)
    clock[0] += 10.0
    _tick(control, poll=False)  # run 2 of 2
    link.finish("ck-000000000003", "error", reason="upstream_error", duration_ms=0, summary=None)
    clock[0] += 10.0
    _tick(control, poll=False)
    final = ("error", "error (upstream_error) after 2 attempts")
    assert _statuses(github, "agent/unit")[-1] == final
    _without_status(tmp_path)  # the status comes back from the kept reason and count alone
    restarted, link2, github2, clock2 = _restarted(tmp_path, schedule, keys, link, clock)
    _tick(restarted)
    for _ in range(3):
        clock2[0] += 400.0
        _tick(restarted)
    unit = [body["key"] for body in link2.ops("check") if body["check"]["name"] == "unit"]
    assert unit == []  # a final error stays ended (round 5): not even its old key is asked for
    assert _statuses(github2, "agent/unit")[-1] == final
    assert not any(description.startswith("retry") for _state, description in _statuses(github2, "agent/unit"))


def test_after_a_restart_an_error_judged_without_a_schedule_does_not_run_again(tmp_path: Path) -> None:
    """Review 1 round 4 of #1061: an `error` judged without a schedule (an older hub; or the late unjudged path) is
    final; a restart that brings the hub's schedule must not run it again by itself."""
    keys: dict[str, str] = {}
    control, _link, github, clock, _logs = _scene(tmp_path, None)
    link = JoinLink(None, keys, {})
    control.link = link
    _started(control, link, github, clock)
    link.finish("ck-000000000001", "error", reason="vm_lost", duration_ms=0, summary=None)
    link.finish("ck-000000000002")
    clock[0] += 10.0
    _tick(control, poll=False)
    assert _statuses(github, "agent/unit")[-1] == ("error", "error (vm_lost)")
    restarted, link2, github2, clock2 = _restarted(tmp_path, SCHEDULE, keys, link, clock)
    _tick(restarted)
    for _ in range(3):
        clock2[0] += 400.0
        _tick(restarted)
    unit = [body["key"] for body in link2.ops("check") if body["check"]["name"] == "unit"]
    assert unit == []  # a final error stays ended (round 5): no run at all, no run #1
    assert _statuses(github2, "agent/unit")[-1] == ("error", "error (vm_lost)")


@pytest.mark.parametrize("bound", [True, False])
def test_after_a_restart_a_final_error_stays_ended_when_the_runner_forgot_its_key(tmp_path: Path, bound: bool) -> None:
    """Review 1 round 5 of #1061: more than an hour after the end, or after a reboot, the runner no longer keeps the
    check's key; a final `error` (the bound used up, or judged without a schedule) must not start afresh under its old
    key. The restarted controller restores it as ended - no check is sent, its status stays."""
    schedule = {**SCHEDULE, "attempts": 2, "backoff_s": [0]} if bound else None
    control, link, github, clock, _logs = _scene(tmp_path, schedule)
    _started(control, link, github, clock)
    link.finish("ck-000000000001", "error", reason="upstream_error", duration_ms=0, summary=None)
    link.finish("ck-000000000002")
    clock[0] += 10.0
    _tick(control, poll=False)
    if bound:
        clock[0] += 10.0
        _tick(control, poll=False)  # run 2 of 2
        link.finish("ck-000000000003", "error", reason="upstream_error", duration_ms=0, summary=None)
        clock[0] += 10.0
        _tick(control, poll=False)
    final = ("error", "error (upstream_error) after 2 attempts" if bound else "error (upstream_error)")
    assert _statuses(github, "agent/unit")[-1] == final
    _without_status(tmp_path)  # the status comes back from the kept reason and count alone
    ended: dict[str, Any] = {}
    for restart in range(2):  # the second restart reads what the first wrote: it stays final
        restarted, link2, github2, clock2, _logs2 = _scene(tmp_path, SCHEDULE)  # a runner that knows no key
        link2.next_check = 10 * (restart + 1)
        link2.results.update(ended)  # the light check `lint` the first restart ran again has passed
        clock2[0] = clock[0] + 7200.0 * (restart + 1)
        _tick(restarted)
        for _ in range(3):
            clock2[0] += 400.0
            _tick(restarted)
        assert [body for body in link2.ops("check") if body["check"]["name"] == "unit"] == []
        assert _statuses(github2, "agent/unit")[-1] == final
        for check_id in list(link2.results):
            link2.finish(check_id)
        ended.update(link2.results)


def test_after_a_restart_a_new_command_runs_a_heavy_error_check_anew(tmp_path: Path) -> None:
    """Review 1 round 3 of #1061: a heavy check ended `vm_lost`; the controller restarts within the hour; a person's
    new command must run it anew under the next key - joining the first key would hand back the old `error` at once
    and consume the comment."""
    keys: dict[str, str] = {}
    control, link0, github, clock, orders = _ordered(tmp_path)
    for body in link0.ops("check"):
        keys[body["key"]] = f"ck-{len(keys) + 1:012x}"
    link0.finish("ck-000000000001", "error", reason="vm_lost", duration_ms=0, summary=None)
    link0.finish("ck-000000000002")
    clock[0] += 10.0
    _tick(control)
    assert _statuses(github, "agent/unit")[-1] == ("error", "error (vm_lost)")
    restarted, _link2, github2, clock2, _logs2 = _scene(tmp_path, None)
    github2.files["develop"] = ONE_HEAVY
    link2 = JoinLink(None, keys, link0.results)
    link2.next_check = 10
    restarted.link = link2

    async def commands(repository: Repository) -> Commands:
        return Commands(tuple(orders))

    restarted.commands = commands
    clock2[0] = clock[0]
    _tick(restarted)  # the handled command 1 starts nothing
    assert link2.ops("check") == []
    orders.append(Order(2, 7, SHA, ("unit",), 2_000_100.0))
    clock2[0] += 10.0
    _tick(restarted)
    assert [body["key"] for body in link2.ops("check")] == [f"{REPO}#7@{SHA}/{HEAVY_VERSION}/unit#1"]
    assert _statuses(github2, "agent/unit")[-1] == ("pending", "running")


@pytest.mark.parametrize("state", ["failed", "passed", "timed_out"])
def test_after_a_restart_a_new_command_runs_a_heavy_check_again_whatever_its_end(tmp_path: Path, state: str) -> None:
    """Decision on Review 1 round 6 of #1061 (the escape hatch of #889, `test_start_rule.py`): after a restart of the
    controller a person's new command runs a heavy check again whatever its end - under its next key, so a runner that
    still keeps the old key within the hour never joins the old end and the command is not lost. Within one run of the
    controller a new command never runs a success again (`test_a_new_command_never_runs_a_success_again`)."""
    keys: dict[str, str] = {}
    control, link0, github, clock, orders = _ordered(tmp_path)
    for body in link0.ops("check"):
        keys[body["key"]] = f"ck-{len(keys) + 1:012x}"
    link0.finish("ck-000000000001", state)
    link0.finish("ck-000000000002")
    clock[0] += 10.0
    _tick(control)
    assert _statuses(github, "agent/unit")[-1][0] in {"success", "failure"}
    restarted, _link2, github2, clock2, _logs2 = _scene(tmp_path, SCHEDULE)
    github2.files["develop"] = ONE_HEAVY
    link2 = JoinLink(SCHEDULE, keys, link0.results)  # the runner still keeps the old key
    link2.next_check = 10
    restarted.link = link2

    async def commands(repository: Repository) -> Commands:
        return Commands(tuple(orders))

    restarted.commands = commands
    clock2[0] = clock[0]
    _tick(restarted)
    assert link2.ops("check") == []  # the handled command 1 starts nothing
    orders.append(Order(2, 7, SHA, ("unit",), 2_000_100.0))
    clock2[0] += 10.0
    _tick(restarted)
    assert [body["key"] for body in link2.ops("check")] == [f"{REPO}#7@{SHA}/{HEAVY_VERSION}/unit#1"]
    assert _statuses(github2, "agent/unit")[-1] == ("pending", "running")


# -- a person's new command for a check that ended `error` -------------------------------------------------------


def _ordered(tmp_path: Path, **changes: Any) -> tuple[Controller, FakeLink, FakeGitHub, list[float], list[Order]]:
    """`unit` heavy and `lint` light, both started by a person's command (comment 1); no schedule, so only a command
    runs one again."""
    control, link, github, clock, _logs = _controller(tmp_path, **changes)
    github.files["develop"] = ONE_HEAVY
    orders = [Order(1, 7, SHA, ("unit", "lint"), 2_000_000.0)]

    async def commands(repository: Repository) -> Commands:
        return Commands(tuple(orders))

    control.commands = commands
    _tick(control)
    clock[0] += 10.0
    _tick(control, poll=False)
    assert len(link.ops("check")) == 2
    return control, link, github, clock, orders


@pytest.mark.parametrize("statuses", ["both", "aggregate"])
@pytest.mark.parametrize("way", ["definition", "back", "ordered"])
def test_the_last_status_of_a_heavy_check_survives_a_turn_that_does_not_post_it(
    tmp_path: Path, way: str, statuses: str
) -> None:
    """Review 1 of #4075: the heavy check `unit` failed and GitHub refused its `failure`. The base changes the
    definition, or the pull request goes to another head and back, and the handled command is not applied again, so the
    new turn posts nothing for `unit`: its `failure` is posted later, never lost. Only a new command (`ordered`), whose
    run posts a status of its own, drops it."""
    control, link, github, clock, _logs = _controller(tmp_path, repositories=[_statuses_entry(statuses)])
    github.files["develop"] = ONE_HEAVY
    orders = [Order(1, 7, SHA, ("unit", "lint"), 2_000_000.0)]

    async def commands(repository: Repository) -> Commands:
        return Commands(tuple(orders))

    control.commands = commands
    _tick(control)
    clock[0] += 10.0
    _tick(control, poll=False)
    link.finish("ck-000000000001", "failed")
    link.finish("ck-000000000002")
    github.fail["status"] = ["server_error"]
    _tick(control, poll=False)
    assert _of(github, SHA, "agent/unit")[-1] == ("pending", "running")  # the failure was refused
    github.fail["status"] = ["server_error"]
    if way == "definition":
        github.files["develop"] = ONE_HEAVY + b"\n"
        asyncio.run(control.poll())
    else:
        github.open = [Pull(7, NEW, "develop")]
        asyncio.run(control.poll())
        github.open = [Pull(7, SHA, "develop")]
        asyncio.run(control.poll())
    assert [(item.sha, item.context, item.state) for item in control.leftovers] == [(SHA, "agent/unit", "failure")]
    if way == "ordered":
        orders.append(Order(2, 7, SHA, ("unit",), 2_000_100.0))
        asyncio.run(control.poll())
        assert control.leftovers == []
        assert "failure" not in [state for state, _text in _of(github, SHA, "agent/unit")]
        return
    _tick(control, poll=False)
    assert control.leftovers == []
    assert _of(github, SHA, "agent/unit")[-1][0] == "failure"


def _failure_waits(
    tmp_path: Path, refusal: str = "server_error"
) -> tuple[Controller, FakeLink, FakeGitHub, list[float], list[Order]]:
    """The heavy check `unit` failed, the light `lint` still runs, GitHub refuses every status (`refusal`), and a poll
    saw a changed definition, which names `lint-new` for `lint`."""
    control, link, github, clock, orders = _ordered(tmp_path)
    link.finish("ck-000000000001", "failed")
    github.fail["status"] = [refusal] * 100
    _tick(control, poll=False)
    github.files["develop"] = ONE_HEAVY.replace(b'"lint"', b'"lint-new"')
    asyncio.run(control.poll())
    clock[0] += 10.0
    return control, link, github, clock, orders


def _waiting(control: Controller, context: str = "agent/unit") -> list[tuple[str, int | None]]:
    return [(item.state, item.stays) for item in control.leftovers if item.context == context]


@pytest.mark.parametrize("back", [False, True])
def test_a_changed_definition_ends_the_old_turn_at_once_and_keeps_its_failure(tmp_path: Path, back: bool) -> None:
    """Reviews of #4148: GitHub refuses the `failure` of the heavy check while the base changes the definition. Only
    that status waits: the open check is cancelled, so it can add no result, and the checks of the new definition start,
    also when it is changed `back` meanwhile. The `failure` is posted once GitHub answers."""
    control, link, github, clock, _orders = _failure_waits(tmp_path)
    assert "ck-000000000002" in [body["check_id"] for body in link.ops("cancel")]
    assert control.heads[(REPO, 7)].definition == github.files["develop"]
    assert _waiting(control) == [("failure", 7)]
    if back:
        github.files["develop"] = ONE_HEAVY
    for _ in range(2):
        _tick(control)
        clock[0] += 10.0
    assert control.heads[(REPO, 7)].definition == github.files["develop"]
    assert [body["check"]["name"] for body in link.ops("check")][2:] == ["lint" if back else "lint-new"]
    assert _waiting(control) == [("failure", 7)]
    github.fail["status"] = []
    _tick(control, poll=False)
    assert control.leftovers == []
    assert _of(github, SHA, "agent/unit")[-1][0] == "failure"


def test_a_failure_github_refuses_for_good_does_not_wait(tmp_path: Path) -> None:
    control, _link, _github, _clock, _orders = _failure_waits(tmp_path, "unprocessable")
    assert control.leftovers == []


def test_a_close_while_a_failure_waits_leaves_the_last_words(tmp_path: Path) -> None:
    """Reviews 1 and 2 of #4148: the pull request closes while the last words wait and is reopened on the same commit.
    The `failure` of `unit`, by which the merge gate refuses it, and the `error` for `lint` are still posted."""
    control, _link, github, _clock, _orders = _failure_waits(tmp_path)
    github.open = []
    asyncio.run(control.poll())
    assert control.heads == {}
    github.open = [Pull(7, SHA, "develop")]
    github.fail["status"] = []
    for _ in range(2):
        _tick(control)
    assert control.leftovers == []
    assert _of(github, SHA, "agent/unit")[-1][0] == "failure"
    assert _of(github, SHA, "agent/lint")[-1] == ("error", NEW_DEFINITION)


def test_the_success_of_another_pull_request_never_hides_a_failure_on_the_same_commit(tmp_path: Path) -> None:
    """Review 2 of #4134: pull requests 7 and 8 share a commit on two bases, and `unit` passed for 8. For 7 it is heavy
    and failed, GitHub refused that `failure`, and the base of 7 changes its definition, so nothing runs `unit` for 7
    again. The `failure` is still posted and stays the newest result, by which the merge gate refuses 7
    (`merge.failed_earlier`); 8 does not post its older `success` again."""
    control, link, github, clock, _logs = _controller(tmp_path, repositories=[_statuses_entry("checks")])
    github.files |= {"develop": ONE_HEAVY, "main": DEFINITION}
    github.open = [Pull(7, SHA, "develop"), Pull(8, SHA, "main")]

    async def commands(repository: Repository) -> Commands:
        return Commands((Order(1, 7, SHA, ("unit",), 2_000_000.0),))

    control.commands = commands
    _tick(control)
    clock[0] += 10.0
    _tick(control, poll=False)
    for run in control.heads[(REPO, 8)].runs:
        link.finish(str(run.check_id))
    _tick(control, poll=False)
    assert _of(github, SHA, "agent/unit")[-1][0] == "success"
    [failed] = [run for run in control.heads[(REPO, 7)].runs if run.check.name == "unit"]
    link.finish(str(failed.check_id), "failed")
    github.fail["status"] = ["server_error"]
    _tick(control, poll=False)
    github.files["develop"] = ONE_HEAVY + b"\n"
    github.fail["status"] = ["server_error"]
    asyncio.run(control.poll())
    for _ in range(3):
        _tick(control)
    assert control.leftovers == []
    assert control.heads[(REPO, 7)].definition == github.files["develop"]
    results = [state for state, _text in _of(github, SHA, "agent/unit") if state in ("success", "failure")]
    assert results == ["success", "failure"]


def _beside_a_passed_one(tmp_path: Path, statuses: str) -> tuple[Controller, FakeLink, FakeGitHub, list[float], str]:
    """Pull requests 7 and 8 share a commit on two bases. 7 is a draft without the label `ci` whose heavy `unit` a
    command started (its check ID is the last item) and still runs, so nothing follows 7 once its base changes the
    definition; the checks of 8 passed."""
    control, link, github, clock, _logs = _controller(tmp_path, repositories=[_statuses_entry(statuses)])
    github.files |= {"develop": ONE_HEAVY, "main": DEFINITION}
    github.open = [Pull(7, SHA, "develop", draft=True), Pull(8, SHA, "main")]

    async def commands(repository: Repository) -> Commands:
        return Commands((Order(1, 7, SHA, ("unit",), 2_000_000.0),))

    control.commands = commands
    _tick(control)
    clock[0] += 10.0
    _tick(control, poll=False)
    for run in control.heads[(REPO, 8)].runs:
        link.finish(str(run.check_id))
    _tick(control, poll=False)
    assert control.heads[(REPO, 8)].done
    [heavy] = control.heads[(REPO, 7)].runs
    return control, link, github, clock, str(heavy.check_id)


def _failure_beside_a_passed_one(tmp_path: Path) -> tuple[Controller, FakeGitHub, list[float]]:
    """`_beside_a_passed_one`, then the heavy check of 7 failed and GitHub refused the `failure`, also in the poll that
    saw the changed definition of its base: the `failure` waits."""
    control, link, github, clock, check_id = _beside_a_passed_one(tmp_path, "checks")
    link.finish(check_id, "failed")
    github.fail["status"] = ["server_error"]
    _tick(control, poll=False)
    github.files["develop"] = ONE_HEAVY + b"\n"
    github.fail["status"] = ["server_error"]
    asyncio.run(control.poll())
    assert _waiting(control) == [("failure", 7)]
    return control, github, clock


@pytest.mark.parametrize("ending", ["newer_head", "draft", "closed", "expired"])
def test_a_failure_that_waits_gives_way_once_its_pull_request_leaves_the_commit(tmp_path: Path, ending: str) -> None:
    """Review 1 of #4148: while the `failure` waits, 7 gets a newer head - followed, or a `draft` that is not - or
    closes, or the `failure` expires. The `success` of 8 is the newest status then, else 8 could never be merged."""
    control, github, clock = _failure_beside_a_passed_one(tmp_path)
    if ending == "expired":
        clock[0] += LEFTOVER_KEEP_S
    else:
        moved = {"newer_head": [Pull(7, NEW, "develop")], "draft": [Pull(7, NEW, "develop", draft=True)], "closed": []}
        github.open = [*moved[ending], Pull(8, SHA, "main")]
        asyncio.run(control.poll())
        assert ((REPO, 7) in control.heads) == (ending == "newer_head")
    for _ in range(2):
        _tick(control, poll=False)
    assert control.leftovers == []
    states = [state for state, _text in _of(github, SHA, "agent/unit")]
    assert "failure" not in states
    assert states[-1] == "success"


def _beside_a_ninth(
    tmp_path: Path, base: str, *others: Pull, first: bool = False
) -> tuple[Controller, FakeLink, FakeGitHub, list[float], dict[int, str]]:
    """The drafts 7 on `develop` and 9 on `base` (listed `first`) share a commit with `others`; a command started the
    heavy `unit` of 7 and of 9. The last item: the check of `unit` by pull request."""
    control, link, github, clock, _logs = _controller(tmp_path, repositories=[_statuses_entry("checks")])
    link.pulls[9] = PR_OWNER
    github.files |= {"develop": ONE_HEAVY, "main": DEFINITION, "other": ONE_HEAVY + b" "}
    pulls = [Pull(7, SHA, "develop", draft=True), *others, Pull(9, SHA, base, draft=True)]
    github.open = pulls[::-1] if first else pulls

    async def commands(repository: Repository) -> Commands:
        return Commands((Order(1, 7, SHA, ("unit",), 2_000_000.0), Order(2, 9, SHA, ("unit",), 2_000_000.0)))

    control.commands = commands
    for _ in range(3):
        _tick(control)
        clock[0] += 10.0
    checks = {
        head.number: str(run.check_id)
        for head in control.heads.values()
        for run in head.runs
        if run.check.name == "unit" and run.state == "running"
    }
    assert set(checks) == {pull.number for pull in pulls}
    return control, link, github, clock, checks


def _results(github: FakeGitHub) -> list[str]:
    return [state for state, _text in _of(github, SHA, "agent/unit") if state != "pending"]


def _refused_failures(control: Controller, link: FakeLink, github: FakeGitHub, checks: list[str]) -> None:
    """The checks fail while GitHub refuses every status, then the base `develop` changes the definition."""
    for check in checks:
        link.finish(check, "failed")
    github.fail["status"] = ["server_error"] * 100
    _tick(control, poll=False)
    github.files["develop"] = ONE_HEAVY + b"\n"


@pytest.mark.parametrize("scene", ["passed", "failed"])
def test_a_failure_that_waits_beside_an_ended_turn_of_the_same_base(tmp_path: Path, scene: str) -> None:
    """Reviews of #4148: the check of 9 `passed` or `failed` as well and its turn ended with that of 7. When 7 closes,
    its `failure` is not posted on the commit of 9, and the result of 9 is the newest status there."""
    control, link, github, _clock, checks = _beside_a_ninth(tmp_path, "develop")
    if scene == "passed":
        link.finish(checks[9])
        _tick(control, poll=False)
    _refused_failures(control, link, github, [checks[7]] if scene == "passed" else [checks[7], checks[9]])
    asyncio.run(control.poll())
    ninth = ("success", None) if scene == "passed" else ("failure", 9)
    assert _waiting(control) == [("failure", 7), ninth]
    github.open = [Pull(9, SHA, "develop", draft=True)]
    asyncio.run(control.poll())
    assert _waiting(control) == [ninth]
    github.fail["status"] = []
    _tick(control, poll=False)
    assert control.leftovers == []
    assert _of(github, SHA, "agent/unit")[-1][0] == ninth[0]
    assert ("failure" in _results(github)) == (scene == "failed")


@pytest.mark.parametrize("ending", ["closed", "expired", "taken"])
@pytest.mark.parametrize("first", [False, True])
def test_a_check_that_was_open_never_stays_pending_once_the_failure_is_gone(
    tmp_path: Path, first: bool, ending: str
) -> None:
    """Review 2 of #4148: the check of 9, on the same base, still runs when the definition changes, so its turn ends
    with an `error`, before or after that of 7 (`first`). An `error` is posted when 7 closes or its `failure` expires,
    and not once GitHub took the `failure`. When 9 ended first and 7 closes, nothing of 9 waits, so the `failure`
    does."""
    control, link, github, clock, checks = _beside_a_ninth(tmp_path, "develop", first=first)
    _refused_failures(control, link, github, [checks[7]])
    asyncio.run(control.poll())
    assert _waiting(control)[0] == ("failure", 7)
    if ending == "closed":
        github.open = [Pull(9, SHA, "develop", draft=True)]
        asyncio.run(control.poll())
    elif ending == "expired":
        clock[0] += LEFTOVER_KEEP_S
        _tick(control, poll=False)
    stays = ending == "taken" or (first and ending == "closed")
    if not stays:
        assert _waiting(control) == [("error", None)]
    github.fail["status"] = []
    for _ in range(2):
        _tick(control, poll=False)
    assert control.leftovers == []
    assert _results(github) == (["failure"] if stays else ["error"])
    if not stays:
        assert _of(github, SHA, "agent/unit")[-1] == ("error", NEW_DEFINITION)


@pytest.mark.parametrize("taken", [False, True])
def test_a_newer_success_of_another_pull_request_counts(tmp_path: Path, taken: bool) -> None:
    """Reviews of #4148: `unit` passed for 8 after it failed for 7 and GitHub refused that `failure`. Whether GitHub
    took the `success` or not, the older `failure` is not posted over it when the base of 7 changes the definition."""
    control, link, github, _clock, checks = _beside_a_ninth(tmp_path, "other", Pull(8, SHA, "main"))
    link.finish(checks[7], "failed")
    github.fail["status"] = ["server_error"]
    _tick(control, poll=False)
    link.finish(checks[8])
    github.fail["status"] = ["server_error"] * (1 if taken else 100)
    _tick(control, poll=False)
    assert _results(github) == (["success"] if taken else [])
    github.files["develop"] = ONE_HEAVY + b"\n"
    asyncio.run(control.poll())
    github.fail["status"] = []
    for _ in range(2):
        _tick(control, poll=False)
    assert control.leftovers == []
    assert set(_results(github)) == {"success"}  # 9 still runs, so its `pending` is on the commit as well


@pytest.mark.parametrize("way", ["closed", "newer_head", "orphan"])
@pytest.mark.parametrize("followed", [False, True])
def test_a_failure_waits_for_its_pull_request_beside_one_that_does_not_report_the_check(
    tmp_path: Path, followed: bool, way: str
) -> None:
    """Review 1 of #4148 (security): 7 leaves the commit while its `failure` waits, and comes back. 8 is open there too,
    but nothing ran `unit` for it: as a draft it is not `followed`. The `failure` is not lost, so the merge gate still
    refuses 7, also when a turn of 8 of before a restart ends as an `orphan` meanwhile and leaves an `error`."""
    control, link, github, clock, _logs = _controller(tmp_path, repositories=[_statuses_entry("checks")])
    github.files |= {"develop": ONE_HEAVY, "other": ONE_HEAVY + b" "}
    seventh, eighth = Pull(7, SHA, "develop", draft=True), Pull(8, SHA, "other", draft=not followed)
    github.open = [seventh, eighth]

    async def commands(repository: Repository) -> Commands:
        return Commands((Order(1, 7, SHA, ("unit",), 2_000_000.0),))

    control.commands = commands
    _tick(control)
    clock[0] += 10.0
    _tick(control, poll=False)
    assert ((REPO, 8) in control.heads) == followed
    [run] = control.heads[(REPO, 7)].runs
    _refused_failures(control, link, github, [str(run.check_id)])
    asyncio.run(control.poll())
    if way == "orphan":
        orphan = Orphan(REPO, 8, SHA, "0" * 12, (("unit", None),), own=("unit",))
        asyncio.run(control._end_orphan(control.config.repositories[0], orphan, "superseded", NEW_DEFINITION))
        assert _waiting(control) == [("failure", 7), ("error", None)]
    github.open = [Pull(7, NEW, "develop", draft=True), eighth] if way == "newer_head" else [eighth]
    asyncio.run(control.poll())
    github.open = [seventh, eighth]
    asyncio.run(control.poll())
    assert _waiting(control)[0] == ("failure", 7)
    github.fail["status"] = []
    _tick(control, poll=False)
    assert control.leftovers == []
    assert _results(github) == ["failure"]


def test_only_a_success_of_another_pull_request_replaces_a_failure_that_waits(tmp_path: Path) -> None:
    """Review 1 of #4148: a command starts `unit` for 8 while the `failure` of 7 waits. Its `pending` is no result, so
    the `failure` is still posted; the later `success` of 8 counts."""
    control, link, github, clock, _logs = _controller(tmp_path, repositories=[_statuses_entry("checks")])
    github.files |= {"develop": ONE_HEAVY, "other": ONE_HEAVY + b" "}
    github.open = [Pull(7, SHA, "develop", draft=True), Pull(8, SHA, "other", draft=True)]
    orders = [Order(1, 7, SHA, ("unit",), 2_000_000.0)]

    async def commands(repository: Repository) -> Commands:
        return Commands(tuple(orders))

    control.commands = commands
    _tick(control)
    clock[0] += 10.0
    _tick(control, poll=False)
    [failed] = control.heads[(REPO, 7)].runs
    _refused_failures(control, link, github, [str(failed.check_id)])
    asyncio.run(control.poll())
    orders.append(Order(2, 8, SHA, ("unit",), 2_000_100.0))
    for _ in range(2):
        _tick(control)
        clock[0] += 10.0
    [run] = control.heads[(REPO, 8)].runs
    assert run.state == "running"
    assert _waiting(control) == [("failure", 7)]
    github.fail["status"] = []
    for _ in range(2):
        _tick(control, poll=False)
    assert control.leftovers == []
    assert _results(github) == ["failure"]
    link.finish(str(run.check_id))
    _tick(control, poll=False)
    assert _of(github, SHA, "agent/unit")[-1][0] == "success"


@pytest.mark.parametrize("first", [False, True])
def test_a_failure_github_takes_in_the_poll_is_not_hidden_by_a_later_turn(tmp_path: Path, first: bool) -> None:
    """Review 2 of #4148: 8 passed, the `failure` of 7 waits and 9, on the same base, still runs. GitHub takes the
    `failure` in the poll that sees the changed definition. The end of 9, after or before that (`first`), does not make
    8 post its older `success` again."""
    control, link, github, _clock, checks = _beside_a_ninth(tmp_path, "develop", Pull(8, SHA, "main"), first=first)
    link.finish(checks[8])
    _tick(control, poll=False)
    _refused_failures(control, link, github, [checks[7]])
    github.fail["status"] = []
    for _ in range(3):
        _tick(control)
    assert control.leftovers == []
    assert _results(github) == ["success", "failure"]


def test_a_full_list_drops_only_the_oldest_failure(tmp_path: Path) -> None:
    """Review 2 of #4148 (security): every waiting last word is a `failure` that stays, each on a commit of its own. One
    more drops the oldest alone, and GitHub gets all the others once it answers."""
    control, _link, github, _clock, _orders = _failure_waits(tmp_path)
    oldest = control.leftovers[0]
    assert oldest.stays == 7
    waiting = [replace(oldest, sha=f"{n:040x}") for n in range(LEFTOVER_MAX + 1)]
    control.leftovers = waiting[:-1]
    control._leave(waiting[-1])
    assert control.leftovers == waiting[1:]
    github.fail["status"] = []
    asyncio.run(control._flush())
    assert control.leftovers == []
    assert all(_of(github, item.sha, "agent/unit") for item in waiting[1:])


@pytest.mark.parametrize("first", [False, True])
def test_a_newer_success_counts_also_once_its_turn_ended(tmp_path: Path, first: bool) -> None:
    """Review 2 of #4148: 8 passed, then `unit` failed for 7 and GitHub refused that, then it passed for 9 on the same
    base. The definition changes, and the turn of 9 ends before (`first`) or after that of 7: the newer `success` counts
    either way, so the older `failure` is not posted."""
    control, link, github, _clock, checks = _beside_a_ninth(tmp_path, "develop", Pull(8, SHA, "main"), first=first)
    link.finish(checks[8])
    _tick(control, poll=False)
    github.fail["status"] = ["server_error"] * 100
    link.finish(checks[7], "failed")
    _tick(control, poll=False)
    link.finish(checks[9])
    _tick(control, poll=False)
    github.files["develop"] = ONE_HEAVY + b"\n"
    asyncio.run(control.poll())
    github.fail["status"] = []
    for _ in range(2):
        _tick(control)
    assert control.leftovers == []
    assert set(_results(github)) == {"success"}
    assert _of(github, SHA, "agent/unit")[-1][0] == "success"


@pytest.mark.parametrize("first", [False, True])
def test_a_newer_success_is_the_last_word_without_a_third_pull_request(tmp_path: Path, first: bool) -> None:
    """Reviews of #4148: as above without 8, so nobody reports `unit` any more once 7 and 9 ended. GitHub refused both
    results: the newer `success` is still posted, whichever turn ends `first`, and the older `failure` is not."""
    control, link, github, _clock, checks = _beside_a_ninth(tmp_path, "develop", first=first)
    github.fail["status"] = ["server_error"] * 100
    link.finish(checks[7], "failed")
    _tick(control, poll=False)
    link.finish(checks[9])
    _tick(control, poll=False)
    github.files["develop"] = ONE_HEAVY + b"\n"
    asyncio.run(control.poll())
    github.fail["status"] = []
    for _ in range(2):
        _tick(control)
    assert control.leftovers == []
    assert _results(github) == ["success"]
    assert _of(github, SHA, "agent/unit")[-1][0] == "success"


@pytest.mark.parametrize("other", [8, 9])
def test_a_status_the_failure_stopped_is_owed_again_when_its_check_runs_again(tmp_path: Path, other: int) -> None:
    """Review 2 of #4148 (security): in one outage GitHub refused the `failure` of 7 and before it the `success` of 8 or
    the `failure` of 9, each on a base of its own. The base of 7 changes the definition, a command runs its check again,
    so the `failure` of 7 goes, and 7 closes. The status of the other one is not lost with it."""
    control, link, github, clock, checks = _beside_a_ninth(tmp_path, "other", Pull(8, SHA, "main"))
    github.fail["status"] = ["server_error"] * 100
    link.finish(checks[other], "passed" if other == 8 else "failed")
    _tick(control, poll=False)
    _refused_failures(control, link, github, [checks[7]])
    asyncio.run(control.poll())
    assert _waiting(control) == [("failure", 7)]

    async def commands(repository: Repository) -> Commands:
        return Commands((Order(3, 7, SHA, ("unit",), 2_000_100.0),))

    control.commands = commands
    for _ in range(2):
        _tick(control)
        clock[0] += 10.0
    assert _waiting(control) == []
    github.open = [pull for pull in github.open if pull.number == other]
    asyncio.run(control.poll())
    github.fail["status"] = []
    for _ in range(2):
        _tick(control, poll=False)
    assert _results(github)[-1] == ("success" if other == 8 else "failure")


def test_a_new_run_drops_only_the_waiting_failure_of_its_own_pull_request(tmp_path: Path) -> None:
    """Review 1 of #4148: the failures of 7 and 9 wait. A command runs the check of 7 again: its own old `failure` never
    follows the newer `pending`, that of 9 waits on."""
    control, link, github, clock, checks = _beside_a_ninth(tmp_path, "develop")
    _refused_failures(control, link, github, [checks[7], checks[9]])
    asyncio.run(control.poll())
    assert _waiting(control) == [("failure", 7), ("failure", 9)]

    async def commands(repository: Repository) -> Commands:
        return Commands((Order(3, 7, SHA, ("unit",), 2_000_100.0),))

    control.commands = commands
    for _ in range(2):
        _tick(control)
        clock[0] += 10.0
    assert _waiting(control) == [("failure", 9)]


@pytest.mark.parametrize("result", ["success", "failure"])
def test_a_status_the_failure_stopped_never_follows_a_newer_result(tmp_path: Path, result: str) -> None:
    """Review 2 of #4148: GitHub refused a status of 8 and the `failure` of 7, which waits. Then it takes a newer result
    of 9: a `success`, which replaces the `failure` of 7, or a `failure`, after which a command runs the check of 7
    again. The older status of 8, its `pending` or its `success`, is not posted over that result."""
    control, link, github, clock, checks = _beside_a_ninth(tmp_path, "other", Pull(8, SHA, "main"))
    if result == "success":
        [eighth] = [run for run in control.heads[(REPO, 8)].runs if run.check.name == "unit"]
        eighth.posted = None  # as if GitHub had refused its `pending`
    else:
        link.finish(checks[8])
        github.fail["status"] = ["server_error"] * 100
        _tick(control, poll=False)
    _refused_failures(control, link, github, [checks[7]])
    asyncio.run(control.poll())
    assert _waiting(control) == [("failure", 7)]
    link.finish(checks[9], "passed" if result == "success" else "failed")
    github.fail["status"] = ["server_error"]  # the `failure` of 7 once more
    _tick(control, poll=False)
    assert _results(github) == [result]
    if result == "failure":
        assert _waiting(control) == [("failure", 7)]

        async def commands(repository: Repository) -> Commands:
            return Commands((Order(3, 7, SHA, ("unit",), 2_000_100.0),))

        control.commands = commands
        github.fail["status"] = ["server_error"]
    for _ in range(3):
        _tick(control)
        clock[0] += 10.0
    github.open = [pull for pull in github.open if pull.number == 9]
    for _ in range(2):
        _tick(control)
    assert set(_results(github)) == {result}
    if result == "success":
        assert _of(github, SHA, "agent/unit")[-1][0] == "success"


def test_a_held_success_does_not_follow_a_newer_failure_of_a_closed_pull_request(tmp_path: Path) -> None:
    """Review 1 of #4148 (security): the old `success` of 9 is held behind the `failure` of 7. GitHub takes a newer
    `failure` of 8 and 8 closes, so nobody followed reports `unit` any more. When 7 closes as well, the `success` is not
    posted."""
    control, link, github, _clock, checks = _beside_a_ninth(tmp_path, "develop", Pull(8, SHA, "main"))
    link.finish(checks[9])
    _tick(control, poll=False)
    _refused_failures(control, link, github, [checks[7]])
    asyncio.run(control.poll())
    assert _waiting(control) == [("failure", 7), ("success", None)]
    link.finish(checks[8], "failed")
    github.fail["status"] = ["server_error"]  # the `failure` of 7 once more
    _tick(control, poll=False)
    for number in (8, 7):
        github.open = [pull for pull in github.open if pull.number != number]
        asyncio.run(control.poll())
    for _ in range(2):
        _tick(control, poll=False)
    assert control.leftovers == []
    assert _results(github) == ["success", "failure"]


@pytest.mark.parametrize("first", [False, True])
def test_a_newer_failure_stays_beside_an_older_success_when_the_waiting_one_goes(tmp_path: Path, first: bool) -> None:
    """Review 1 of #4148 (security): as below, but 9 stays open and only 7 closes. Whichever of 8 and 9 was accepted
    `first`, the older `success` of 8 does not follow the `failure` of 9."""
    control, link, github, _clock, checks = _beside_a_ninth(tmp_path, "other", Pull(8, SHA, "main"), first=first)
    link.finish(checks[8])
    _tick(control, poll=False)
    _refused_failures(control, link, github, [checks[7]])
    asyncio.run(control.poll())
    link.finish(checks[9], "failed")
    github.fail["status"] = ["server_error"]
    _tick(control, poll=False)
    github.open = [pull for pull in github.open if pull.number != 7]
    asyncio.run(control.poll())
    for _ in range(2):
        _tick(control, poll=False)
    assert control.leftovers == []
    assert _results(github) == ["success", "failure", "failure"]  # 9 posts its own once more


def test_a_held_success_does_not_follow_a_failure_taken_before_the_wait(tmp_path: Path) -> None:
    """Review 2 of #4148 (security): 9 passed, then GitHub took the `failure` of 8, and that of 7 waits with the old
    `success` of 9 held behind it. 8 and 7 close: the `success` is older than the `failure` of 8 and is not posted."""
    control, link, github, _clock, checks = _beside_a_ninth(tmp_path, "develop", Pull(8, SHA, "main"))
    for number, state in ((9, "passed"), (8, "failed")):
        link.finish(checks[number], state)
        _tick(control, poll=False)
    _refused_failures(control, link, github, [checks[7]])
    asyncio.run(control.poll())
    assert _waiting(control) == [("failure", 7), ("success", None)]
    for number in (8, 7):
        github.open = [pull for pull in github.open if pull.number != number]
        asyncio.run(control.poll())
    github.fail["status"] = []
    for _ in range(2):
        _tick(control, poll=False)
    assert control.leftovers == []
    assert _results(github) == ["success", "failure"]


def test_a_released_success_is_not_posted_after_a_newer_failure_went(tmp_path: Path) -> None:
    """Review 2 of #4148 (security): behind the `failure` of 7 wait the old `success` of 9 and a newer `failure` of 8,
    which got a newer head. 7 closes and releases both; GitHub refuses the `success` once and takes the `failure`. The
    `success` is not posted after that."""
    control, link, github, _clock, checks = _beside_a_ninth(tmp_path, "develop", Pull(8, SHA, "main"))
    link.finish(checks[9])
    _tick(control, poll=False)
    _refused_failures(control, link, github, [checks[7], checks[8]])
    asyncio.run(control.poll())
    github.open = [Pull(8, NEW, "main"), Pull(9, SHA, "develop", draft=True)]
    asyncio.run(control.poll())
    assert _waiting(control) == [("success", None), ("failure", None)]
    refused = [item.state for item in control.leftovers].index("success") + 1  # up to the `success`, not the `failure`
    for count in (refused, 0):
        github.fail["status"] = ["server_error"] * count
        asyncio.run(control._flush())
    assert _waiting(control) == []
    assert _results(github) == ["success", "failure"]


def test_a_held_success_newer_than_the_failure_github_took_is_posted(tmp_path: Path) -> None:
    """GitHub took the `failure` of 8 and refused the later `success` of 9, held behind the `failure` of 7. 8 and 7
    close: the `success` of 9 is the newest result of an open pull request and is posted."""
    control, link, github, _clock, checks = _beside_a_ninth(tmp_path, "develop", Pull(8, SHA, "main"))
    link.finish(checks[8], "failed")
    _tick(control, poll=False)
    github.fail["status"] = ["server_error"] * 100
    link.finish(checks[9])
    _tick(control, poll=False)
    _refused_failures(control, link, github, [checks[7]])
    asyncio.run(control.poll())
    assert _waiting(control) == [("failure", 7), ("success", None)]
    for number in (8, 7):
        github.open = [pull for pull in github.open if pull.number != number]
        asyncio.run(control.poll())
    github.fail["status"] = []
    for _ in range(2):
        _tick(control, poll=False)
    assert control.leftovers == []
    assert _results(github) == ["failure", "success"]


@pytest.mark.parametrize("moved", [False, True])
def test_an_older_success_as_the_last_word_never_leaves_the_check_pending(tmp_path: Path, moved: bool) -> None:
    """Review 2 of #4148: GitHub refused the `success` of 7, took a newer `failure` of 9 and then the `pending` of 10.
    9 and 10 close in the poll that ends the turn of 7, by a changed definition or a newer head (`moved`): an `error`
    with that reason ends the `pending`, not the older `success`."""
    control, link, github, _clock, checks = _beside_a_ninth(tmp_path, "other")
    for number, state in ((7, "passed"), (9, "failed")):
        link.finish(checks[number], state)
        github.fail["status"] = ["server_error"]  # the `success` of 7, which posts first
        _tick(control, poll=False)
    link.pulls[10] = PR_OWNER
    github.open = [*github.open, Pull(10, SHA, "main")]
    asyncio.run(control.poll())
    assert _of(github, SHA, "agent/unit")[-1][0] == "pending"
    if moved:
        github.open = [Pull(7, NEW, "develop", draft=True)]
    else:
        github.open = github.open[:1]
        github.files["develop"] = ONE_HEAVY + b"\n"
    asyncio.run(control.poll())
    assert control.leftovers == []
    assert _results(github) == ["failure", "error"]
    reason = "superseded by a newer head" if moved else NEW_DEFINITION
    assert _of(github, SHA, "agent/unit")[-1] == ("error", reason)


def test_an_error_the_waiting_failure_stopped_ends_a_later_pending(tmp_path: Path) -> None:
    """Reviews 2 of #4148: GitHub refused the `error` of 9, then took the `failure` of 7 that waited. The `error` is
    still owed, as on `develop`: refused until 10 posted its `pending` and closed, it ends that `pending`."""
    control, link, github, _clock, checks = _beside_a_ninth(tmp_path, "other")
    link.finish(checks[9], "error", reason="vm_lost", duration_ms=0, summary=None)
    github.fail["status"] = ["server_error"] * 100
    _tick(control, poll=False)
    _refused_failures(control, link, github, [checks[7]])
    github.fail["status"] = []
    asyncio.run(control.poll())
    assert _results(github) == ["failure"]
    link.pulls[10] = PR_OWNER
    github.open = [*github.open, Pull(10, SHA, "main")]
    asyncio.run(control.poll())
    assert _of(github, SHA, "agent/unit")[-1][0] == "pending"
    github.open = github.open[:-1]
    for _ in range(2):
        _tick(control)
    assert control.leftovers == []
    assert _results(github) == ["failure", "error"]
    assert _of(github, SHA, "agent/unit")[-1] == ("error", "error (vm_lost)")


@pytest.mark.parametrize("waits", [True, False])
def test_an_error_the_waiting_failure_stopped_never_follows_a_newer_success(tmp_path: Path, waits: bool) -> None:
    """Review 1 of #4148: GitHub refused the `error` of 8 and the `failure` of 7. Then it takes the `success` of 9,
    while that `failure` still `waits` or once it took it and refused the `error` again: the older `error` of 8 is not
    posted over the `success`."""
    control, link, github, clock, checks = _beside_a_ninth(tmp_path, "other", Pull(8, SHA, "main"))
    link.finish(checks[8], "error", reason="vm_lost", duration_ms=0, summary=None)
    github.fail["status"] = ["server_error"] * 100
    _tick(control, poll=False)
    _refused_failures(control, link, github, [checks[7]])
    asyncio.run(control.poll())
    assert _waiting(control) == [("failure", 7)]
    if not waits:
        github.fail["status"] = []
        asyncio.run(control._flush())
        assert _results(github) == ["failure"]
    link.finish(checks[9])
    github.fail["status"] = ["server_error"]  # the `failure` of 7 once more, or the `error` of 8
    for _ in range(3):
        _tick(control, poll=False)
        clock[0] += 10.0
    assert control.leftovers == []
    assert _results(github) == (["success"] if waits else ["failure", "success"])
    assert _of(github, SHA, "agent/unit")[-1][0] == "success"


def test_a_newer_success_that_waits_is_not_lost_to_an_older_error(tmp_path: Path) -> None:
    """Review 1 of #4148: GitHub took the `failure` of 9 and the later `pending` of 10, then refuses every status. 10
    ends in an `error`, 8 passes and gets a newer head. The `success` of 8 waits on, also while 10 posts its older
    `error`: once 10 closed, it ends the `pending`."""
    control, link, github, _clock, checks = _beside_a_ninth(tmp_path, "other", Pull(8, SHA, "main"))
    link.finish(checks[9], "failed")
    _tick(control, poll=False)
    link.pulls[10] = PR_OWNER
    github.open = [*github.open, Pull(10, SHA, "main")]
    for _ in range(2):
        _tick(control)
    assert _of(github, SHA, "agent/unit")[-1][0] == "pending"
    [tenth] = [run for run in control.heads[(REPO, 10)].runs if run.check.name == "unit"]
    github.fail["status"] = ["server_error"] * 100
    link.finish(str(tenth.check_id), "error", reason="vm_lost", duration_ms=0, summary=None)
    _tick(control, poll=False)
    link.finish(checks[8])
    _tick(control, poll=False)
    github.open = [Pull(8, NEW, "main") if pull.number == 8 else pull for pull in github.open]
    _tick(control)
    assert _waiting(control) == [("success", None)]
    github.open = github.open[:-1]
    asyncio.run(control.poll())
    github.fail["status"] = []
    for _ in range(2):
        _tick(control, poll=False)
    assert control.leftovers == []
    assert _results(github) == ["failure", "success"]
    assert _of(github, SHA, "agent/unit")[-1][0] == "success"


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("state", ["failed", "error"])
def test_a_success_never_hides_a_newer_result_that_gave_way(tmp_path: Path, state: str, late: bool) -> None:
    """Review 1 of #4237 (security): GitHub took the `failure` of 9, then refuses every status. 8 passes and the check
    of 7 fails after it. 7 gets a newer head, so its result gives way to 9, and then 8 does. The older `success` of 8 is
    not posted over the `failure` of 9, whether GitHub accepts at once or a tick `late`r."""
    control, link, github, _clock, checks = _beside_a_ninth(tmp_path, "other", Pull(8, SHA, "main"))
    link.finish(checks[9], "failed")
    _tick(control, poll=False)
    assert _results(github) == ["failure"]
    github.fail["status"] = ["server_error"] * 100
    link.finish(checks[8])
    _tick(control, poll=False)
    if state == "failed":
        link.finish(checks[7], "failed")
    else:
        link.finish(checks[7], "error", reason="vm_lost", duration_ms=0, summary=None)
    _tick(control, poll=False)
    ninth = github.open[-1]
    github.open = [Pull(7, NEW, "develop", draft=True), Pull(8, SHA, "main"), ninth]
    asyncio.run(control.poll())
    github.open = [Pull(7, NEW, "develop", draft=True), Pull(8, NEW, "main"), ninth]
    asyncio.run(control.poll())
    assert _waiting(control) == []
    if late:
        _tick(control, poll=False)
    github.fail["status"] = []
    for _ in range(2):
        _tick(control, poll=False)
    assert control.leftovers == []
    assert _results(github) == ["failure", "failure"]


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("state", ["failed", "error"])
def test_an_older_success_is_no_last_word_after_a_result_github_never_took(
    tmp_path: Path, state: str, late: bool
) -> None:
    """Review 1 of #4237: GitHub refuses every result. 7 passes, then the check of 9 fails or ends in an `error`. 8, 9
    and then 7 get a newer head: the older `success` of 7 is not posted, an `error` ends the `pending` instead, whether
    GitHub accepts at once or a tick `late`r."""
    control, link, github, _clock, checks = _beside_a_ninth(tmp_path, "other", Pull(8, SHA, "main"))
    github.fail["status"] = ["server_error"] * 100
    link.finish(checks[7])
    _tick(control, poll=False)
    if state == "failed":
        link.finish(checks[9], "failed")
    else:
        link.finish(checks[9], "error", reason="vm_lost", duration_ms=0, summary=None)
    _tick(control, poll=False)
    moved = [Pull(8, NEW, "main"), Pull(9, NEW, "other", draft=True)]
    github.open = [github.open[0], *moved]
    asyncio.run(control.poll())
    github.open = [Pull(7, NEW, "develop", draft=True), *moved]
    asyncio.run(control.poll())
    if late:
        _tick(control, poll=False)
    github.fail["status"] = []
    for _ in range(2):
        _tick(control, poll=False)
    assert control.leftovers == []
    assert _results(github) == ["error"]
    assert _of(github, SHA, "agent/unit")[-1] == ("error", "superseded by a newer head")


@pytest.mark.parametrize("state", ["failed", "error"])
def test_an_older_success_does_not_end_the_pending_after_a_failure_github_took(tmp_path: Path, state: str) -> None:
    """Review 2 of #4237: GitHub took the `failure` of 9 and the `pending` of 10, then refuses every status. 8 passes,
    then the check of 7 fails or ends in an `error`. 7 gets a newer head, 9 and 10 close, and 8 gets a newer head: an
    `error` ends the `pending`, not the older `success` of 8."""
    control, link, github, _clock, checks = _beside_a_ninth(tmp_path, "other", Pull(8, SHA, "main"))
    link.finish(checks[9], "failed")
    _tick(control, poll=False)
    link.pulls[10] = PR_OWNER
    github.open = [*github.open, Pull(10, SHA, "main")]
    asyncio.run(control.poll())
    assert _of(github, SHA, "agent/unit")[-1][0] == "pending"
    github.fail["status"] = ["server_error"] * 100
    link.finish(checks[8])
    _tick(control, poll=False)
    if state == "failed":
        link.finish(checks[7], "failed")
    else:
        link.finish(checks[7], "error", reason="vm_lost", duration_ms=0, summary=None)
    _tick(control, poll=False)
    seventh = Pull(7, NEW, "develop", draft=True)
    github.open = [seventh, *github.open[1:]]
    asyncio.run(control.poll())
    github.open = [seventh, Pull(8, SHA, "main")]
    asyncio.run(control.poll())
    github.open = [seventh, Pull(8, NEW, "main")]
    asyncio.run(control.poll())
    github.fail["status"] = []
    for _ in range(2):
        _tick(control, poll=False)
    assert control.leftovers == []
    assert _results(github) == ["failure", "error"]


def test_a_failure_that_stayed_and_goes_takes_no_other_result_with_it(tmp_path: Path) -> None:
    """Review 2 of #4237 (security): GitHub took the `failure` of 9, then refuses every status. 8 passes, then 10 fails
    and its `failure` gives way. The `failure` of 7 waits for a changed definition and goes with 7, and 8 gets a newer
    head. The `failure` of 10 still counts: 9 posts its own again, also after one more refusal, and no `success`
    follows."""
    control, link, github, _clock, checks = _beside_a_ninth(tmp_path, "other", Pull(8, SHA, "main"))
    link.pulls[10] = PR_OWNER
    github.open = [*github.open, Pull(10, SHA, "main")]
    for _ in range(2):
        _tick(control)
    [tenth] = [run for run in control.heads[(REPO, 10)].runs if run.check.name == "unit"]
    link.finish(checks[9], "failed")
    _tick(control, poll=False)
    assert _results(github) == ["failure"]
    github.fail["status"] = ["server_error"] * 100
    link.finish(checks[8])
    _tick(control, poll=False)
    link.finish(str(tenth.check_id), "failed")
    _tick(control, poll=False)
    github.open = [*github.open[:-1], Pull(10, NEW, "main")]
    asyncio.run(control.poll())
    _refused_failures(control, link, github, [checks[7]])
    asyncio.run(control.poll())
    assert _waiting(control) == [("failure", 7)]
    for moved in (github.open[1:], [Pull(8, NEW, "main"), *github.open[2:]]):
        github.open = moved
        asyncio.run(control.poll())
    _tick(control, poll=False)
    github.fail["status"] = []
    for _ in range(2):
        _tick(control, poll=False)
    assert control.leftovers == []
    assert _results(github) == ["failure", "failure"]


def test_an_older_failure_is_not_repeated_after_a_newer_success_as_the_last_word(tmp_path: Path) -> None:
    """Review 1 of #4148: GitHub took the `failure` of 7 and refused the later `success` of 9. In one poll 8, whose
    check runs, and then 9 get a newer head: 7 is to post its `failure` again, but the `success` goes first and is the
    newer result."""
    control, link, github, _clock, checks = _beside_a_ninth(tmp_path, "other", Pull(8, SHA, "main"))
    link.finish(checks[7], "failed")
    _tick(control, poll=False)
    link.finish(checks[9])
    github.fail["status"] = ["server_error"]
    _tick(control, poll=False)
    seventh = github.open[0]
    github.open = [seventh, Pull(8, NEW, "main"), Pull(9, NEW, "other", draft=True)]
    for _ in range(2):
        _tick(control)
    assert control.leftovers == []
    assert _results(github) == ["failure", "success"]


def test_a_newer_success_gives_way_to_a_still_newer_error(tmp_path: Path) -> None:
    """Review 1 of #4148: GitHub took the `failure` of 7, refused the `success` of 9 and took the later `error` of 8. 9
    gets a newer head: its `success` is not posted over the `error`; 8 and 7 post theirs once more."""
    control, link, github, _clock, checks = _beside_a_ninth(tmp_path, "other", Pull(8, SHA, "main"), first=True)
    link.finish(checks[7], "failed")
    _tick(control, poll=False)
    link.finish(checks[9])
    github.fail["status"] = ["server_error"]
    _tick(control, poll=False)
    link.finish(checks[8], "error", reason="vm_lost", duration_ms=0, summary=None)
    github.fail["status"] = ["server_error"]  # the `success` of 9, which posts first
    _tick(control, poll=False)
    assert _results(github) == ["failure", "error"]
    github.open = [Pull(9, NEW, "other", draft=True), *github.open[1:]]
    for _ in range(2):
        _tick(control)
    assert control.leftovers == []
    assert _results(github) == ["failure", "error", "error", "failure"]


def test_a_repeat_is_not_posted_over_a_newer_failure(tmp_path: Path) -> None:
    """Review 2 of #4148 (security): 8 passed, the `failure` of 7 waits and 7 closes, so 8 and 9 are to post once more.
    In that tick the check of 9, accepted before 8, fails: 8 does not post its older `success` after that."""
    control, link, github, _clock, checks = _beside_a_ninth(tmp_path, "other", Pull(8, SHA, "main"), first=True)
    link.finish(checks[8])
    _tick(control, poll=False)
    _refused_failures(control, link, github, [checks[7]])
    asyncio.run(control.poll())
    github.open = [pull for pull in github.open if pull.number != 7]
    asyncio.run(control.poll())
    github.fail["status"] = []
    link.finish(checks[9], "failed")
    for _ in range(2):
        _tick(control, poll=False)
    assert control.leftovers == []
    assert _results(github) == ["success", "failure"]


def test_a_newer_success_is_the_last_word_after_a_failure_github_took(tmp_path: Path) -> None:
    """Review 2 of #4148: GitHub took the `failure` of 7 that waited and refuses the later `success` of 9, which then
    gets a newer head. The `success` is the newest result, so it is posted and does not give way to 8."""
    control, link, github, _clock, checks = _beside_a_ninth(tmp_path, "other", Pull(8, SHA, "main"))
    link.finish(checks[8])
    _tick(control, poll=False)
    _refused_failures(control, link, github, [checks[7]])
    asyncio.run(control.poll())
    github.fail["status"] = []
    _tick(control, poll=False)
    assert _results(github) == ["success", "failure"]
    github.fail["status"] = ["server_error"] * 100
    link.finish(checks[9])
    _tick(control, poll=False)
    github.open = [*github.open[:2], Pull(9, NEW, "other", draft=True)]
    asyncio.run(control.poll())
    assert _waiting(control) == [("success", None)]
    github.fail["status"] = []
    for _ in range(2):
        _tick(control, poll=False)
    assert control.leftovers == []
    assert _results(github) == ["success", "failure", "success"]


@pytest.mark.parametrize("scene", ["taken", "refused", "late"])
def test_a_pending_after_a_newer_failure_lets_no_older_success_follow(tmp_path: Path, scene: str) -> None:
    """Reviews 1 and 2 of #4148 (security): 8 passed, the `failure` of 7 waits and GitHub takes a newer one of 9. A new
    pull request 10 then reports a `pending`, which GitHub has `taken` or `refused`, or which it took before it took the
    `failure` of 9 (`late`). A `pending` is no result: when 7, 9 and 10 close, 8 does not post its older `success`."""
    control, link, github, _clock, checks = _beside_a_ninth(tmp_path, "other", Pull(8, SHA, "main"))
    link.finish(checks[8])
    _tick(control, poll=False)
    _refused_failures(control, link, github, [checks[7]])
    asyncio.run(control.poll())
    link.finish(checks[9], "failed")
    github.fail["status"] = ["server_error"] * (2 if scene == "late" else 1)  # the `failure` of 7, and first that of 9
    _tick(control, poll=False)
    link.pulls[10] = PR_OWNER
    github.open = [*github.open, Pull(10, SHA, "main")]
    github.fail["status"] = ["server_error"] * (100 if scene == "refused" else 0)
    asyncio.run(control.poll())
    assert (_of(github, SHA, "agent/unit")[-1][0] == "pending") == (scene != "refused")
    if scene == "late":
        github.fail["status"] = ["server_error"]
        _tick(control, poll=False)
    assert _waiting(control) == [("failure", 7)]
    assert _results(github) == ["success", "failure"]
    github.open = [pull for pull in github.open if pull.number == 8]
    asyncio.run(control.poll())
    github.fail["status"] = []
    for _ in range(2):
        _tick(control, poll=False)
    assert control.leftovers == []
    assert _results(github)[:2] == ["success", "failure"]
    assert "success" not in _results(github)[1:]
    assert _of(github, SHA, "agent/unit")[-1][0] in {"failure", "error"}


@pytest.mark.parametrize("ending", ["expired", "closed"])
def test_a_newer_failure_of_a_closed_pull_request_stays_when_the_waiting_one_goes(tmp_path: Path, ending: str) -> None:
    """Review 2 of #4148 (security): 8 passed and the `failure` of 7 waits. GitHub takes a newer `failure` of 9, and 9
    closes. When the `failure` of 7 `expired` or 7 closes too, 8 does not post its older `success` over that of 9."""
    control, link, github, clock, checks = _beside_a_ninth(tmp_path, "other", Pull(8, SHA, "main"))
    link.finish(checks[8])
    _tick(control, poll=False)
    _refused_failures(control, link, github, [checks[7]])
    asyncio.run(control.poll())
    link.finish(checks[9], "failed")
    github.fail["status"] = ["server_error"]  # the `failure` of 7 once more
    _tick(control, poll=False)
    assert _waiting(control) == [("failure", 7)]
    assert _results(github) == ["success", "failure"]
    github.open = [pull for pull in github.open if pull.number == 8 or (pull.number == 7 and ending == "expired")]
    asyncio.run(control.poll())
    clock[0] += LEFTOVER_KEEP_S
    for _ in range(2):
        _tick(control, poll=False)
    assert control.leftovers == []
    assert _results(github) == ["success", "failure"]


def test_a_new_run_drops_the_held_success_of_its_own_pull_request(tmp_path: Path) -> None:
    """Review 1 of #4148: the old `success` of 9 is held behind the `failure` of 7. A command runs the check of 9 again:
    the old `success` never follows the newer `pending`, the `failure` of 7 waits on."""
    control, link, github, clock, checks = _beside_a_ninth(tmp_path, "develop")
    link.finish(checks[9])
    _tick(control, poll=False)
    _refused_failures(control, link, github, [checks[7]])
    asyncio.run(control.poll())
    assert _waiting(control) == [("failure", 7), ("success", None)]

    async def commands(repository: Repository) -> Commands:
        return Commands((Order(3, 9, SHA, ("unit",), 2_000_100.0),))

    control.commands = commands
    for _ in range(2):
        _tick(control)
        clock[0] += 10.0
    assert _waiting(control) == [("failure", 7)]


@pytest.mark.parametrize("base", ["develop", "other"])
def test_a_success_between_two_failures_counts_for_neither(tmp_path: Path, base: str) -> None:
    """Review 2 of #4148 (security): in one outage `unit` failed for 9, passed for 8, then failed for 7, and 8 closes.
    GitHub takes the `failure` of 7 in the poll that ends the turn of 9 (`develop`) or in an earlier one (`other`).
    The `success` is newer than the `failure` of 9 but not the newest result, so it is not posted."""
    control, link, github, _clock, checks = _beside_a_ninth(tmp_path, base, Pull(8, SHA, "main"))
    github.fail["status"] = ["server_error"] * 100
    for number, state in ((9, "failed"), (8, "passed"), (7, "failed")):
        link.finish(checks[number], state)
        _tick(control, poll=False)
    github.open = [pull for pull in github.open if pull.number != 8]
    github.files["develop"] = ONE_HEAVY + b"\n"
    github.fail["status"] = []
    asyncio.run(control.poll())
    if base == "other":
        github.files["other"] = ONE_HEAVY + b"\n"
        asyncio.run(control.poll())
    for _ in range(2):
        _tick(control)
    assert control.leftovers == []
    assert set(_results(github)) == {"failure"}


@pytest.mark.parametrize("way", ["newer_head", "again"])
def test_nothing_older_follows_a_failure_github_took(tmp_path: Path, way: str) -> None:
    """Review 1 of #4148: GitHub took the `failure` of 7 and still refuses that of 9. 9 leaves the commit with a
    `newer_head`, or a command runs its check `again` and GitHub had refused the `success` of 8 before. 8 does not post
    its older `success` over the `failure` of 7."""
    control, link, github, clock, checks = _beside_a_ninth(tmp_path, "develop", Pull(8, SHA, "main"))
    link.finish(checks[8])
    github.fail["status"] = ["server_error"] * (100 if way == "again" else 0)
    _tick(control, poll=False)
    _refused_failures(control, link, github, [checks[7], checks[9]])
    asyncio.run(control.poll())
    seventh, ninth = [item for item in control.leftovers if item.context == "agent/unit"]
    assert (seventh.stays, ninth.stays) == (7, 9)
    github.fail["status"] = []
    asyncio.run(control._flush(seventh))
    assert _waiting(control) == [("failure", 9)]
    if way == "newer_head":
        github.open = [*github.open[:2], Pull(9, NEW, "develop", draft=True)]
    else:

        async def commands(repository: Repository) -> Commands:
            return Commands((Order(3, 9, SHA, ("unit",), 2_000_100.0),))

        control.commands = commands
    for _ in range(3):
        _tick(control)
        clock[0] += 10.0
    assert control.leftovers == []
    assert _results(github) == (["failure"] if way == "again" else ["success", "failure"])


def test_a_check_that_starts_after_the_failure_was_taken_does_not_stay_pending(tmp_path: Path) -> None:
    """GitHub took the `failure` of 7 before it took the `pending` of the check of 8, which is still open when 8 gets a
    newer head: its `error` is posted, since the `failure` is not the newest status any more."""
    control, link, github, clock, checks = _beside_a_ninth(tmp_path, "other")
    _refused_failures(control, link, github, [checks[7]])
    asyncio.run(control.poll())

    async def commands(repository: Repository) -> Commands:
        return Commands((Order(3, 9, SHA, ("unit",), 2_000_100.0),))

    control.commands = commands
    github.files["other"] = ONE_HEAVY + b"  "
    for _ in range(2):
        _tick(control)
        clock[0] += 10.0
    github.fail["status"] = []
    for _ in range(2):
        _tick(control, poll=False)
    assert _of(github, SHA, "agent/unit")[-1][0] == "pending"
    github.open = [github.open[0], Pull(9, NEW, "other", draft=True)]
    for _ in range(2):
        _tick(control)
    assert _results(github) == ["failure", "error"]


def test_a_success_is_kept_only_while_an_older_failure_may_give_way_to_it(tmp_path: Path) -> None:
    """Review 2 of #4148: a `success` nothing can give way to is not kept, so no history of checks builds up."""
    control, link, github, _clock, checks = _beside_a_ninth(tmp_path, "other", Pull(8, SHA, "main"))
    link.finish(checks[9])
    _tick(control, poll=False)
    assert control.passed == {}
    link.finish(checks[7], "failed")
    _tick(control, poll=False)
    assert control.passed == {}
    link.finish(checks[8])
    _tick(control, poll=False)
    assert [place[2] for place in control.passed] == ["agent/unit"]
    github.files["develop"] = ONE_HEAVY + b"\n"
    for _ in range(2):
        _tick(control)
    assert control.passed == {}
    assert control.settled == {}
    assert [place[2] for place in control.fallen] == ["agent/unit"]
    github.open = []
    for _ in range(2):
        _tick(control)
    assert control.fallen == {}


def test_a_success_that_is_not_posted_replaces_no_failure(tmp_path: Path) -> None:
    """Review 2 of #4148: with the aggregate alone a light check has no status of its own. Its newer `success` is not on
    the commit, so the `failure` of the heavy `unit` of 7 waits, also beside the older heavy `success` of 9."""
    control, link, github, clock, _logs = _controller(tmp_path, repositories=[_statuses_entry("aggregate")])
    link.pulls[9] = PR_OWNER
    github.files |= {"develop": ONE_HEAVY, "main": DEFINITION, "other": ONE_HEAVY + b" "}
    github.open = [Pull(7, SHA, "develop", draft=True), Pull(8, SHA, "main"), Pull(9, SHA, "other", draft=True)]

    async def commands(repository: Repository) -> Commands:
        return Commands((Order(1, 7, SHA, ("unit",), 2_000_000.0), Order(2, 9, SHA, ("unit",), 2_000_000.0)))

    control.commands = commands
    for _ in range(3):
        _tick(control)
        clock[0] += 10.0
    checks = {
        number: next(str(run.check_id) for run in head.runs if run.check.name == "unit")
        for (_repo, number), head in control.heads.items()
    }
    link.finish(checks[9])
    _tick(control, poll=False)
    github.fail["status"] = ["server_error"] * 100
    link.finish(checks[7], "failed")
    _tick(control, poll=False)
    link.finish(checks[8])
    _tick(control, poll=False)
    github.files["develop"] = ONE_HEAVY + b"\n"
    asyncio.run(control.poll())
    assert _waiting(control) == [("failure", 7)]
    github.fail["status"] = []
    for _ in range(2):
        _tick(control, poll=False)
    assert _results(github) == ["success", "failure"]


@pytest.mark.parametrize("scene", ["later_poll", "same_poll", "refused_success"])
def test_nothing_older_of_another_pull_request_hides_a_failure_that_waits(tmp_path: Path, scene: str) -> None:
    """Reviews of #4148: 8 passed. 9, on a base of its own, gets a newer head while its check runs, after the `failure`
    of 7 waits or in the `same_poll`, which asks 8 for its `success` again before that. Or GitHub refused the `success`
    of 8 in the same outage. The `failure` stays the newest status."""
    control, link, github, _clock, checks = _beside_a_ninth(tmp_path, "other", Pull(8, SHA, "main"))
    link.finish(checks[8])
    if scene == "refused_success":
        github.fail["status"] = ["server_error"] * 100
    _tick(control, poll=False)
    _refused_failures(control, link, github, [checks[7]])
    if scene == "later_poll":
        asyncio.run(control.poll())
    seventh, eighth, _ninth = github.open
    if scene != "refused_success":
        github.open = [seventh, eighth, Pull(9, NEW, "other", draft=True)]
    asyncio.run(control.poll())
    _tick(control, poll=False)
    assert ("failure", 7) in _waiting(control)
    github.fail["status"] = []
    for _ in range(2):
        _tick(control, poll=False)
    assert control.leftovers == []
    assert _results(github) == (["failure"] if scene == "refused_success" else ["success", "failure"])


def test_a_changed_definition_leaves_the_other_pull_request_its_statuses(tmp_path: Path) -> None:
    """Review 1 of #4148: the base of 7 changes the definition and 7 reports nothing any more. Its `error` for the open
    check and its aggregate give way to the `success` of 8, which nothing else would post again."""
    control, _link, github, _clock, _check_id = _beside_a_passed_one(tmp_path, "both")
    github.files["develop"] = ONE_HEAVY + b"\n"
    for _ in range(2):
        _tick(control)
    assert (REPO, 7) not in control.heads
    assert control.leftovers == []
    newest = {context: _of(github, SHA, context)[-1][0] for context in ("agent/unit", "agent/lint", "agent/ci")}
    assert newest == dict.fromkeys(("agent/unit", "agent/lint", "agent/ci"), "success")


def test_a_new_command_runs_a_check_that_ended_in_an_error_again(tmp_path: Path) -> None:
    control, link, github, clock, orders = _ordered(tmp_path)
    link.finish("ck-000000000001", "error", reason="vm_lost", duration_ms=0, summary=None)
    link.finish("ck-000000000002")
    clock[0] += 10.0
    _tick(control)  # the first command is handled: a replay of it starts nothing
    clock[0] += 10.0
    _tick(control)
    assert len(link.ops("check")) == 2
    assert _statuses(github, "agent/unit")[-1] == ("error", "error (vm_lost)")
    orders.append(Order(2, 7, SHA, ("unit",), 2_000_100.0))
    _tick(control)  # the new command replaces the ended run; the tick starts it under a new key
    assert _keys(link)[-1] == f"{REPO}#7@{SHA}/{HEAVY_VERSION}/unit#1"
    assert len(link.ops("check")) == 3
    assert _statuses(github, "agent/unit")[-1] == ("pending", "running")
    assert [state for state, _description in _statuses(github, "agent/lint")][-1] == "success"  # lint stays
    clock[0] += 10.0
    _tick(control)  # the second command is handled now: nothing more
    assert len(link.ops("check")) == 3


@pytest.mark.parametrize(
    ("schedule", "late", "later"),
    [(None, 1, 10.0), (SCHEDULE, 1_000, UNJUDGED_KEEP_S + 10.0)],
    ids=["schedule-none", "limit-passed"],
)
def test_a_new_command_runs_a_light_check_whose_error_end_is_held_again(
    tmp_path: Path, schedule: dict[str, Any] | None, late: int, later: float
) -> None:
    """Review 1 at 0daf1b72 of #1061: a light check ended `error` while the runner had no device state yet, so its end
    is held (`Run.unjudged`); a person's new command that names it decides: the held end is audited once as it ended,
    and the check runs again under its next key - also when the hub's schedule then comes as none, or the limit of the
    held end passes, either of which would judge it final and leave the command unapplied."""
    control, link, github, clock, logs = _scene(tmp_path, schedule)
    orders: list[Order] = []

    async def commands(repository: Repository) -> Commands:
        return Commands(tuple(orders))

    control.commands = commands
    _started(control, link, github, clock)
    held = LateLink(schedule, late=late)
    held.results, held.next_check = link.results, link.next_check
    held.audits = link.audits
    control.link = held
    link.finish("ck-000000000001", "error", reason="vm_lost", duration_ms=0, summary=None)
    link.finish("ck-000000000002")
    clock[0] += 10.0
    _tick(control, poll=False)
    assert _statuses(github, "agent/unit")[-1] == ("pending", "ended (vm_lost), waiting for the retry schedule")
    orders.append(Order(2, 7, SHA, ("unit",), 2_000_100.0))
    clock[0] += 10.0
    _tick(control)  # the command is read: the held end is audited, the check queued under its next key
    clock[0] += later
    _tick(control, poll=False)
    keys = [body["key"] for body in held.ops("check")]
    assert keys == [f"{REPO}#7@{SHA}/{VERSION}/unit#1"]
    assert _statuses(github, "agent/unit")[-1] == ("pending", "running")
    ended = [
        audit["detail"]
        for audit in held.audits
        if audit["detail"]["stage"] == "ended" and audit["detail"]["reason"] == "vm_lost"
    ]
    assert len(ended) == 1  # the held end of `unit`, audited once
    assert ended[0]["result"] == "error"  # as it ended
    assert any(line == "ci.check_ordered_again number=7 check=unit" for line in logs)
    held.finish("ck-000000000003")
    clock[0] += 10.0
    _tick(control, poll=False)
    assert _statuses(github, "agent/unit")[-1][0] == "success"


@pytest.mark.parametrize("reason", ["vm_lost", "archive_missing"])
def test_a_draft_leaves_a_waiting_retry_decision_to_the_hubs_schedule(tmp_path: Path, reason: str) -> None:
    """Review 1 round 9 and Review 2 of #1061: a light check ended `error` while the runner had no device state yet
    (its retry decision waits, `Run.awaiting`), then its pull request became a draft without the label `ci` (`_pause`).
    The check had ended and was audited: the pause cancels nothing, audits nothing again and leaves the decision to the
    hub's schedule - the label alone starts nothing. A reason the schedule lists is retried, paused while the draft
    lacks the label, and counted against the schedule's runs; one it does not list stays `error`."""
    control, link, github, clock, logs = _scene(tmp_path)
    _started(control, link, github, clock)
    held = LateLink(SCHEDULE, late=1_000)
    held.results, held.next_check, held.audits = link.results, link.next_check, link.audits
    control.link = held
    link.finish("ck-000000000001", "error", reason=reason, duration_ms=0, summary=None)
    link.finish("ck-000000000002")
    clock[0] += 10.0
    _tick(control, poll=False)
    waiting = ("pending", f"ended ({reason}), waiting for the retry schedule")
    assert _statuses(github, "agent/unit")[-1] == waiting
    github.open = [Pull(7, SHA, "develop", draft=True)]
    clock[0] += 10.0
    _tick(control)
    assert held.ops("cancel") == []  # the check had ended in the runner: nothing to stop
    assert not any(line.startswith("ci.check_paused number=7 check=unit") for line in logs)
    assert _statuses(github, "agent/unit")[-1] == waiting  # the decision still waits for the schedule
    github.open = [Pull(7, SHA, "develop", draft=True, labels=("ci",))]  # the label back: no start without it
    clock[0] += 10.0
    _tick(control)
    assert held.ops("check") == []
    github.open = [Pull(7, SHA, "develop", draft=True)]
    held.late = 0  # the runner has its device state: the schedule is known
    clock[0] += 10.0
    _tick(control)
    clock[0] += 10.0
    _tick(control)
    ended = [audit["detail"] for audit in held.audits if audit["detail"]["stage"] == "ended"]
    unit = [detail for detail in ended if detail["reason"] in {reason, "stopped"}]
    assert [(detail["result"], detail["reason"]) for detail in unit] == [("error", reason)]  # audited once
    if reason == "archive_missing":
        assert _statuses(github, "agent/unit")[-1] == ("error", "error (archive_missing)")
    else:
        assert ("pending", "retry 2/3 after vm_lost") in _statuses(github, "agent/unit")
        assert _statuses(github, "agent/unit")[-1] == ("pending", PAUSED)  # a draft without the label holds it
    github.open = [Pull(7, SHA, "develop", draft=True, labels=("ci",))]
    clock[0] += 61.0
    _tick(control)
    unit_keys = [body["key"] for body in held.ops("check") if body["check"]["name"] == "unit"]
    if reason == "archive_missing":
        assert unit_keys == []
        return
    assert unit_keys == [f"{REPO}#7@{SHA}/{VERSION}/unit#1"]
    held.finish(f"ck-{held.next_check:012x}", "error", reason="vm_lost", duration_ms=0, summary=None)  # the retry
    clock[0] += 10.0
    _tick(control, poll=False)
    assert _statuses(github, "agent/unit")[-1] == ("pending", "retry 3/3 after vm_lost")  # counted: the second retry


def _room_wait(control: Controller, now: float) -> float:
    text = control.metrics.render(list(control.heads.values()), now)
    line = next(line for line in text.splitlines() if line.startswith("agent_ci_oldest_room_wait_seconds "))
    return float(line.split()[1])


def test_a_check_waiting_out_the_hubs_backoff_does_not_wait_for_room(tmp_path: Path) -> None:
    """Review 2 of #1061: a check the hub's schedule queued again waits out its backoff (`Run.not_before`), not for
    room: `agent_ci_oldest_room_wait_seconds` (the 900 s alert of `deploy/monitoring/alerting/ci-queue.yaml`) leaves it
    out until the backoff ended and counts from then."""
    control, link, github, clock, _logs = _scene(tmp_path)
    _started(control, link, github, clock)
    link.finish("ck-000000000001", "error", reason="vm_lost", duration_ms=0, summary=None)
    link.finish("ck-000000000002")
    clock[0] += 10.0
    _tick(control, poll=False)
    assert _statuses(github, "agent/unit")[-1] == ("pending", "retry 2/3 after vm_lost")
    assert _room_wait(control, clock[0] + 59.0) == 0.0
    assert _room_wait(control, clock[0] + 90.0) == pytest.approx(30.0)


def test_a_check_refused_after_it_waited_for_room_drops_the_stale_reason_during_its_backoff(tmp_path: Path) -> None:
    """Review 1 of #2009: `unit` waited for room (since 13:46 UTC), then got room, but the runner refused its start
    (`workvm_unavailable`), and the hub's schedule queued it again. While it waits out its backoff it names no stale
    reason - neither its own status nor the aggregate says "no room ... since 13:46 UTC", and
    `agent_ci_checks_waiting_by_reason{reason="room"}` does not count it - and when it waits for room again after the
    backoff, its "since" is the time of that new wait (`Controller._ended` forgets the wait, `_unwait`)."""
    control, link, github, clock, _logs = _scene(tmp_path)
    wall = [1_000_000.0]
    control.wall = lambda: wall[0]
    link.fits[4] = False  # `unit` finds no room; `lint` (8 cores) starts
    _tick(control)
    clock[0] += 10.0
    _tick(control, poll=False)
    assert _statuses(github, "agent/unit")[-1] == ("pending", f"queued: {ROOM_4} since {SINCE}")
    unit = next(run for run in control.heads[(REPO, 7)].runs if run.check.name == "unit")
    link.finish("ck-000000000001")  # `lint` passed
    link.fits[4] = True  # room is free, but the runner refuses the start
    link.fail["check"] = [LinkRefused("workvm_unavailable")]
    wall[0] += 1_800.0
    clock[0] += 10.0
    _tick(control, poll=False)
    assert _statuses(github, "agent/unit")[-1] == ("pending", "retry 2/3 after workvm_unavailable")
    assert unit.state == "queued"
    assert unit.not_before is not None  # it waits out the hub's backoff
    assert unit.waiting is None
    assert unit.wait_since is None
    assert _statuses(github, "agent/ci")[-1] == ("pending", "0 of 2 running, 1 queued, 1 passed")  # no stale reason
    text = control.metrics.render(list(control.heads.values()), clock[0])
    assert 'agent_ci_checks_waiting_by_reason{reason="room"} 0' in text
    link.fits[4] = False  # after the backoff it finds no room again
    wall[0] += 1_800.0  # 14:46:40 UTC
    clock[0] += 61.0
    _tick(control, poll=False)
    assert _statuses(github, "agent/unit")[-1] == ("pending", f"queued: {ROOM_4} since 14:46 UTC")
    assert _statuses(github, "agent/ci")[-1] == (
        "pending",
        f"0 of 2 running, 1 queued, 1 passed: {ROOM_4} since 14:46 UTC",
    )
    text = control.metrics.render(list(control.heads.values()), clock[0])
    assert 'agent_ci_checks_waiting_by_reason{reason="room"} 1' in text


def test_a_restart_restores_the_final_status_github_refused(tmp_path: Path) -> None:
    """Review 2 of #1061: `unit` ended `vm_lost`, its retry passed, but GitHub refused the final status, so the last
    one it took is still "running". The ledger keeps the status the end owes (`Run.want`), not the one GitHub took
    (`Run.posted`): the restarted controller restores the success with its own description, never "running"."""
    schedule = {**SCHEDULE, "backoff_s": [0]}
    control, link, github, clock, _logs = _scene(tmp_path, schedule)
    _started(control, link, github, clock)
    link.finish("ck-000000000001", "error", reason="vm_lost", duration_ms=0, summary=None)
    link.finish("ck-000000000002")
    clock[0] += 10.0
    _tick(control, poll=False)
    clock[0] += 10.0
    _tick(control, poll=False)  # the retry #1 starts
    assert _statuses(github, "agent/unit")[-1] == ("pending", "running")
    link.finish("ck-000000000003")
    github.fail["status"] = ["unavailable"] * 50  # GitHub takes no status any more
    clock[0] += 10.0
    _tick(control)
    assert _statuses(github, "agent/unit")[-1] == ("pending", "running")  # the success was refused
    owed = next(run.want for head in control.heads.values() for run in head.runs if run.check.name == "unit")
    assert owed is not None
    assert owed[0] == "success"
    restarted, _link2, github2, clock2, _logs2 = _scene(tmp_path, schedule)
    link2 = ScheduleLink(schedule)
    link2.results, link2.next_check = link.results, 10
    restarted.link = link2
    github2.open = github.open
    clock2[0] = clock[0]
    _tick(restarted)
    assert _statuses(github2, "agent/unit")[-1] == owed
    assert [body for body in link2.ops("check") if body["check"]["name"] == "unit"] == []


def _held(tmp_path: Path) -> tuple[Controller, LateLink, FakeGitHub, list[float], list[str]]:
    """`unit` ended `error` `vm_lost` while the runner has no device state (its end held, `Run.unjudged`); `lint`
    passed."""
    control, link, github, clock, logs = _scene(tmp_path)
    _started(control, link, github, clock)
    held = LateLink(SCHEDULE, late=1_000)
    held.results, held.next_check, held.audits = link.results, link.next_check, link.audits
    control.link = held
    link.finish("ck-000000000001", "error", reason="vm_lost", duration_ms=0, summary=None, workvm_id="wvm-0000000a")
    link.finish("ck-000000000002")
    clock[0] += 10.0
    _tick(control)
    assert _statuses(github, "agent/unit")[-1] == ("pending", "ended (vm_lost), waiting for the retry schedule")
    assert _statuses(github, "agent/ci")[-1][0] == "pending"  # an end whose retry decision waits is not final yet
    return control, held, github, clock, logs


@pytest.mark.parametrize("ending", ["newer_head", "closed"])
def test_a_held_error_end_of_a_head_that_ends_is_audited_as_it_ended(tmp_path: Path, ending: str) -> None:
    """Review 1 round 10 of #1061: a head whose `unit` has its `error` end held is superseded by a newer head, or its
    pull request closes (`_end_head`). The check had already ended in the runner: its end is audited and counted once
    as `error` `vm_lost` with its VM - never cancelled, never audited or counted `cancelled`. The metrics count no
    held check as running in a CI VM."""
    control, held, github, clock, _logs = _held(tmp_path)
    assert "agent_ci_checks_running 0" in control.metrics.render(list(control.heads.values()), clock[0])
    github.open = [Pull(7, NEW, "develop")] if ending == "newer_head" else []
    clock[0] += 10.0
    _tick(control)
    ended = [audit["detail"] for audit in held.audits if audit["detail"]["stage"] == "ended"]
    assert [(detail["result"], detail["reason"]) for detail in ended if detail["reason"] is not None] == [
        ("error", "vm_lost")
    ]
    assert next(detail for detail in ended if detail["reason"] == "vm_lost")["workvm_id"] == "wvm-0000000a"
    assert [body for body in held.ops("cancel") if body["check_id"] == "ck-000000000001"] == []
    assert control.metrics.ended["cancelled"] == 0
    assert control.metrics.ended["error"] == 1
    if ending == "newer_head":
        # the old head's `agent/unit` still gets the superseded error (the new head's checks post theirs after it)
        assert ("error", "superseded by a newer head") in _statuses(github, "agent/unit")


def test_a_held_error_end_survives_a_restart_of_the_controller(tmp_path: Path) -> None:
    """Review 1 rounds 10 and 11 of #1061: the end was audited when it came; the ledger keeps its waiting retry
    decision (`ended` with `pending`), and the restarted controller judges it by the hub's schedule once it is known -
    the end is not audited again, and the check runs again under its next key, never afresh under its first."""
    _control, held, github, clock, _logs = _held(tmp_path)
    before = [audit["detail"] for audit in held.audits if audit["detail"]["stage"] == "ended"]
    assert [(detail["result"], detail["reason"]) for detail in before if detail["reason"]] == [("error", "vm_lost")]
    restarted, link2, github2, clock2, logs2 = _scene(tmp_path, SCHEDULE)
    link2.results, link2.next_check = held.results, 10
    github2.open = github.open
    clock2[0] = clock[0]
    _tick(restarted)
    # Review 1 round 12: the head's only unfinished run is the waiting decision (`ended`): no head entry without checks
    # that the restart would drop
    assert [line for line in logs2 if line.startswith("ci.ledger_loaded")] == [
        "ci.ledger_loaded heads=0 cancels=0 dropped=0"
    ]
    assert _statuses(github2, "agent/unit")[-1] == ("pending", "retry 2/3 after vm_lost")
    ended = [audit["detail"] for audit in link2.audits if audit["detail"]["stage"] == "ended"]
    assert [detail for detail in ended if detail["reason"] == "vm_lost"] == []  # audited once, before the restart
    clock2[0] += 61.0
    _tick(restarted, poll=False)
    unit = [body["key"] for body in link2.ops("check") if body["check"]["name"] == "unit"]
    assert unit == [f"{REPO}#7@{SHA}/{VERSION}/unit#1"]


@pytest.mark.parametrize(
    ("schedule", "last"),
    [(SCHEDULE, ("pending", PAUSED)), (None, ("error", "error (vm_lost)"))],
    ids=["listed", "none"],
)
def test_after_a_restart_a_draft_with_a_waiting_decision_is_followed_and_judged(
    tmp_path: Path, schedule: dict[str, Any] | None, last: tuple[str, str]
) -> None:
    """Review 1 of #1181: the controller restarts while `unit`'s retry decision waits, and the pull request is a draft
    without the label `ci` now - no pending command, no live orphan. The restarted controller follows it for the
    waiting decision (`_orphaned`, `_waits`), restores it (`_new_run`) and judges it (`_judge`): a listed reason is
    retried, paused on the draft; without a schedule it stays `error`. Neither `agent/unit` nor `agent/ci` keeps the
    waiting status."""
    _control, held, _github, clock, _logs = _held(tmp_path)
    restarted, _link2, github2, clock2, _logs2 = _scene(tmp_path, schedule)
    link2 = ScheduleLink(schedule)
    link2.results, link2.next_check = held.results, 10
    restarted.link = link2
    github2.open = [Pull(7, SHA, "develop", draft=True)]
    clock2[0] = clock[0]
    for _ in range(2):
        _tick(restarted)
        clock2[0] += 10.0
    assert _statuses(github2, "agent/unit")[-1] == last
    assert _statuses(github2, "agent/ci")[-1][1] != "ended (vm_lost), waiting for the retry schedule"
    assert link2.ops("check") == []  # a draft without the label starts nothing
    ended = [audit for audit in link2.audits if audit["detail"]["stage"] == "ended"]
    assert ended == []  # audited once, before the restart


def _of(github: FakeGitHub, sha: str, context: str) -> list[tuple[str, str]]:
    """`(state, description)` of one head's context, the description without the digest of the definition."""
    return [
        (state, re.sub(r"^\[[0-9a-f]{12}\] ", "", text))
        for at, ctx, state, text, _url in github.statuses
        if (at, ctx) == (sha, context)
    ]


@pytest.mark.parametrize("ending", ["newer_head", "closed"])
def test_after_a_restart_a_waiting_decision_of_an_older_head_gets_the_last_word(tmp_path: Path, ending: str) -> None:
    """Review 1 of #1181: the controller restarts while `unit`'s retry decision waits, and the pull request has a newer
    head now, or it closed. The restarted controller forgets the pending entry (`_prune_ended`) with the last word
    `_end_head` gives such a check without a restart: for a newer head `error` "superseded by a newer head" on
    `agent/unit` and `agent/ci` of the old head; for a closed pull request none."""
    _control, held, _github, clock, _logs = _held(tmp_path)
    restarted, link2, github2, clock2, _logs2 = _scene(tmp_path, SCHEDULE)
    link2.results, link2.next_check = held.results, 10
    github2.open = [Pull(7, NEW, "develop")] if ending == "newer_head" else []
    clock2[0] = clock[0]
    for _ in range(2):
        _tick(restarted)
        clock2[0] += 10.0
    assert restarted.ended_runs == {}
    expected = [("error", "superseded by a newer head")] if ending == "newer_head" else []
    assert _of(github2, SHA, "agent/unit") == expected
    assert _of(github2, SHA, "agent/ci") == expected


@pytest.mark.parametrize("draft", [True, False], ids=["draft", "ready"])
def test_after_a_restart_a_waiting_decision_of_an_earlier_definition_ends_superseded(
    tmp_path: Path, draft: bool
) -> None:
    """Review 1 round 2 of #1181: the controller restarts while `unit`'s retry decision waits, and the base changed
    `.agent/ci.json` meanwhile - `_new_run` restores only a decision of the base's current definition, so this one can
    never be judged, and the ledger forgets it. On a draft without the label `ci`, which is not attributed for it
    (ADR-889 rule 1), also not while the definition cannot be read, it ends as `_settle` ends such an orphan: `error`
    "superseded by a changed ... on the base", stamped with its own definition's digest, on `agent/unit` and `agent/ci`.
    A head that is followed again reports both itself, so no old `error` replaces its status (Review 2 of #4120)."""
    _control, held, _github, clock, _logs = _held(tmp_path)
    restarted, link2, github2, clock2, _logs2 = _scene(tmp_path, SCHEDULE)
    link2.results, link2.next_check = held.results, 10
    github2.files["develop"] = DEFINITION + b"\n"  # another digest
    github2.open = [Pull(7, SHA, "develop", draft=draft)]
    clock2[0] = clock[0]
    if draft:
        github2.fail["definition"] = ["unavailable"]
        _tick(restarted)
        assert link2.ops("pull") == []  # not known which definition: not attributed, nothing forgotten yet
        assert restarted.ended_runs != {}
        clock2[0] += 10.0
    for _ in range(2):
        _tick(restarted)
        clock2[0] += 10.0
    assert restarted.ended_runs == {}
    if not draft:
        for context in ("agent/unit", "agent/ci"):
            assert {state for state, _text in _of(github2, SHA, context)} == {"pending"}
        return
    assert ("error", NEW_DEFINITION) in _of(github2, SHA, "agent/unit")
    assert ("error", NEW_DEFINITION) in _of(github2, SHA, "agent/ci")
    stamps = [text for at, ctx, _state, text, _url in github2.statuses if (at, ctx) == (SHA, "agent/unit")]
    assert any(text == f"[{VERSION}] {NEW_DEFINITION}" for text in stamps)  # the old definition's digest
    assert link2.ops("pull") == []  # never attributed for a decision it cannot restore
    assert _of(github2, SHA, "agent/unit")[-1] == ("error", NEW_DEFINITION)


def test_a_refused_head_leaves_the_commit_the_statuses_of_another_pull_request(tmp_path: Path) -> None:
    """As below, but pull request 8 has the same commit and is followed: the last words of the refused 7 never replace
    its statuses."""
    _control, held, _github, clock, _logs = _held(tmp_path)
    restarted, link2, github2, clock2, _logs2 = _scene(tmp_path, SCHEDULE)
    link2.results, link2.next_check = held.results, 10
    del link2.pulls[7]  # no owner: refused
    github2.open = [Pull(7, SHA, "develop"), Pull(8, SHA, "develop")]
    clock2[0] = clock[0]
    for _ in range(3):
        _tick(restarted)
        clock2[0] += 10.0
    assert restarted.ended_runs == {}
    assert restarted.leftovers == []
    for context in ("agent/unit", "agent/ci"):
        assert _of(github2, SHA, context)[-1][0] == "pending"


def test_after_a_restart_a_waiting_decision_of_a_refused_head_ends_not_checked(tmp_path: Path) -> None:
    """Review 1 round 2 of #1181: the controller restarts while `unit`'s retry decision waits, and the head is refused
    now (its pull request has no owner any more). The decision can never be judged: `agent/unit` and `agent/ci` get
    `error` "stopped: the head is no longer checked" (`NOT_CHECKED`), as `_settle` gives a refused orphan, and the
    ledger forgets it."""
    _control, held, github, clock, _logs = _held(tmp_path)
    restarted, link2, github2, clock2, _logs2 = _scene(tmp_path, SCHEDULE)
    link2.results, link2.next_check = held.results, 10
    link2.pulls = {}  # no owner: refused
    github2.open = github.open
    clock2[0] = clock[0]
    for _ in range(2):
        _tick(restarted)
        clock2[0] += 10.0
    assert restarted.ended_runs == {}
    assert _of(github2, SHA, "agent/unit") == [("error", NOT_CHECKED)]
    assert _of(github2, SHA, "agent/ci") == [("error", NOT_CHECKED)]


@pytest.mark.parametrize(
    ("reason", "unit", "last"),
    [
        ("archive_missing", [], ("error", "error (archive_missing)")),
        ("workvm_unavailable", [f"{REPO}#7@{SHA}/{VERSION}/unit#1"], ("pending", "running")),
    ],
)
def test_a_refused_start_whose_decision_waits_is_judged_after_a_restart(
    tmp_path: Path, reason: str, unit: list[str], last: tuple[str, str]
) -> None:
    """Review 1 round 11 of #1061: the runner refuses the start of `unit` (`_start`) while it has no device state, so
    the retry decision of that `error` waits; the controller restarts within 300 s. The end is audited once, when it
    came; the restarted controller judges the waiting decision once the schedule arrives - a reason the schedule does
    not list stays `error`, a listed one runs again under the next key - and never starts `unit` afresh under its first
    key."""
    control, _link, github, clock, _logs = _scene(tmp_path)
    late = LateLink(SCHEDULE, late=1_000)
    late.fail["check"] = [LinkRefused(reason)]
    control.link = late
    _tick(control)
    clock[0] += 10.0
    _tick(control, poll=False)
    assert _statuses(github, "agent/unit")[-1] == ("pending", f"ended ({reason}), waiting for the retry schedule")
    _tick(control)  # the poll writes the ledger
    audited = [audit["detail"] for audit in late.audits if audit["detail"]["stage"] == "ended"]
    assert [(detail["result"], detail["reason"]) for detail in audited] == [("error", reason)]
    restarted, _link2, github2, clock2, _logs2 = _scene(tmp_path, SCHEDULE)
    link2 = LateLink(SCHEDULE, late=1)  # the restarted runner gets its device state a tick later
    link2.results, link2.next_check = late.results, 10  # `lint` still runs there
    restarted.link = link2
    github2.open = github.open
    clock2[0] = clock[0] + 60.0
    _tick(restarted)
    assert [body for body in link2.ops("check") if body["check"]["name"] == "unit"] == []  # never afresh
    assert _statuses(github2, "agent/unit")[-1] == ("pending", f"ended ({reason}), waiting for the retry schedule")
    clock2[0] += 10.0
    _tick(restarted, poll=False)  # the schedule is known now: the decision is judged
    clock2[0] += 61.0
    _tick(restarted, poll=False)
    assert [body["key"] for body in link2.ops("check") if body["check"]["name"] == "unit"] == unit
    assert _statuses(github2, "agent/unit")[-1] == last
    assert [audit for audit in link2.audits if audit["detail"]["stage"] == "ended"] == []  # audited once, before


def test_a_waiting_decision_keeps_its_limit_across_a_restart(tmp_path: Path) -> None:
    """Review 1 round 11 of #1061: the ledger keeps when the end came on the wall clock (`pending`), so a restart does
    not give a waiting retry decision a fresh 300 s: 290 s of it passed before the restart, and 20 s after it the
    decision is judged as without a schedule."""
    _control, held, github, clock, _logs = _held(tmp_path)
    restarted, _link2, github2, clock2, logs2 = _scene(tmp_path, SCHEDULE)
    link2 = LateLink(SCHEDULE, late=1_000)  # the restarted runner never gets its device state
    link2.results, link2.next_check = held.results, 10
    restarted.link = link2
    restarted.wall = lambda: 1_000_000.0 + 290.0
    github2.open = github.open
    clock2[0] = clock[0]
    _tick(restarted)
    assert _statuses(github2, "agent/unit")[-1][0] == "pending"
    clock2[0] += 20.0
    _tick(restarted, poll=False)
    assert _statuses(github2, "agent/unit")[-1] == ("error", "error (vm_lost)")
    assert any(line == "ci.check_unjudged_ended number=7 check=unit" for line in logs2)


@pytest.mark.parametrize("timing", ["before", "after"])
def test_after_a_restart_a_new_command_never_runs_a_light_failure_again(tmp_path: Path, timing: str) -> None:
    """Review 1 round 11 of #1061: `unit` ended `vm_lost`, its retry failed; the controller restarts and a person's new
    command names `unit` - read before the head is accepted again, or after. A light check runs again by a command
    only after an `error`, as within one run of the controller: it stays a failure either way (a heavy check would run
    again whatever its end, the escape hatch of #889)."""
    schedule = {**SCHEDULE, "backoff_s": [0]}
    control, link, github, clock, _logs = _scene(tmp_path, schedule)
    _started(control, link, github, clock)
    link.finish("ck-000000000001", "error", reason="vm_lost", duration_ms=0, summary=None)
    link.finish("ck-000000000002")
    clock[0] += 10.0
    _tick(control, poll=False)
    clock[0] += 10.0
    _tick(control, poll=False)  # the retry #1 starts
    link.finish("ck-000000000003", "failed")
    clock[0] += 10.0
    _tick(control)
    assert _statuses(github, "agent/unit")[-1][0] == "failure"
    restarted, link2, github2, clock2, _logs2 = _scene(tmp_path, schedule)
    link2.results, link2.next_check = link.results, 10
    github2.open = github.open
    orders: list[Order] = []

    async def commands(repository: Repository) -> Commands:
        return Commands(tuple(orders))

    restarted.commands = commands
    clock2[0] = clock[0]
    if timing == "before":
        orders.append(Order(2, 7, SHA, ("unit",), 2_000_100.0))
    _tick(restarted)
    if timing == "after":
        orders.append(Order(2, 7, SHA, ("unit",), 2_000_100.0))
    for _ in range(3):
        clock2[0] += 10.0
        _tick(restarted)
    assert [body for body in link2.ops("check") if body["check"]["name"] == "unit"] == []
    assert _statuses(github2, "agent/unit")[-1][0] == "failure"


def test_a_new_command_never_runs_a_success_again(tmp_path: Path) -> None:
    control, link, github, clock, orders = _ordered(tmp_path)
    link.finish("ck-000000000001")
    link.finish("ck-000000000002")
    clock[0] += 10.0
    _tick(control)
    orders.append(Order(2, 7, SHA, ("unit",), 2_000_100.0))
    for _ in range(2):
        clock[0] += 10.0
        _tick(control)
    assert len(link.ops("check")) == 2
    assert _statuses(github, "agent/unit")[-1][0] == "success"


@pytest.mark.parametrize("names", [("unit",), ()], ids=["named", "every heavy check"])
@pytest.mark.parametrize("state", ["failed", "timed_out"])
def test_a_new_command_runs_a_heavy_check_that_failed_again_once(
    tmp_path: Path, state: str, names: tuple[str, ...]
) -> None:
    """Without a restart of the controller, under the next key; the light check that failed too is not ordered."""
    control, link, github, clock, orders = _ordered(tmp_path)
    link.finish("ck-000000000001", state)
    link.finish("ck-000000000002", state)
    clock[0] += 10.0
    _tick(control)
    assert _statuses(github, "agent/unit")[-1][0] == "failure"
    clock[0] += 10.0
    _tick(control)
    assert len(link.ops("check")) == 2  # nothing runs again without a new command
    orders.append(Order(2, 7, SHA, names, 2_000_100.0))
    for _ in range(3):
        clock[0] += 10.0
        _tick(control)
    assert [body["check"]["name"] for body in link.ops("check")][2:] == ["unit"]
    assert link.ops("check")[-1]["key"] == f"{REPO}#7@{SHA}/{HEAVY_VERSION}/unit#1"
    assert _statuses(github, "agent/unit")[-1] == ("pending", "running")
