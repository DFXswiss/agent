"""A check that ended in a fault of the platform runs again (contracts/changes/CI-RETRY.md): by the hub's retry
schedule that the runner hands to the controller (`Controller._ask_retry`, `Controller._again`), and by a person's new
manual command for a check whose run ended `error` (`Controller._order_again`). The runner's socket and GitHub are the
in-memory doubles of `test_controller.py`."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest

from agent_hub.handover import ci_retry
from agent_runner.ci.area import schedule_of
from agent_runner.ci.controller import Controller
from agent_runner.ci.github import Commands, Order
from agent_runner.ci.link import LinkRefused
from agent_runner.ci.repos import Repository

from .kit import REPO, SHA
from .test_controller import HEAVY_DEFINITION, VERSION, FakeGitHub, FakeLink, _controller, _statuses, _tick

HEAVY_VERSION = hashlib.sha256(HEAVY_DEFINITION).hexdigest()[:12]
"""The digest of the heavy definition in the keys of its checks (`definition.version_of`)."""
SCHEDULE = {"attempts": 3, "backoff_s": [60, 300], "reasons": ["workvm_unavailable", "vm_lost", "upstream_error"]}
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
    `runner_restarted`, and the schedule the hub really sends (`agent_hub.handover.ci_retry`, through the area's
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
    assert _statuses(github, "agent/unit")[-1] == ("pending", "retry 2/3 after runner_restarted")
    clock[0] += 61.0
    _tick(control, poll=False)
    assert _keys(link)[-1] == f"{REPO}#7@{SHA}/{VERSION}/unit#1"


@pytest.mark.parametrize("reason", ["runner_restarted", "vm_lost", "workvm_unavailable", "hub_unreachable", "timeout"])
def test_every_end_a_restart_of_the_runner_or_hub_leaves_is_on_the_hubs_list(reason: str) -> None:
    """What the controller and the area write when the runner restarts under a check (`runner_restarted`: `result`
    answers `not_found`), when its VM went with it (`vm_lost`), when no VM came (`workvm_unavailable`, the queue's
    `timeout`) or the hub did not answer (`hub_unreachable`) is an infrastructure fault the hub's schedule names."""
    assert reason in ci_retry.REASONS


# -- a person's new command for a check that ended `error` -------------------------------------------------------


def _ordered(tmp_path: Path) -> tuple[Controller, FakeLink, FakeGitHub, list[float], list[Order]]:
    """Both checks heavy, started by a person's command (comment 1); no schedule, so only a command runs one again."""
    control, link, github, clock, _logs = _controller(tmp_path)
    github.files["develop"] = HEAVY_DEFINITION
    orders = [Order(1, 7, SHA, ("unit", "lint"), 2_000_000.0)]

    async def commands(repository: Repository) -> Commands:
        return Commands(tuple(orders))

    control.commands = commands
    _tick(control)
    clock[0] += 10.0
    _tick(control, poll=False)
    assert len(link.ops("check")) == 2
    return control, link, github, clock, orders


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


@pytest.mark.parametrize("state", ["failed", "passed", "timed_out"])
def test_a_new_command_never_runs_a_failure_or_a_success_again(tmp_path: Path, state: str) -> None:
    control, link, github, clock, orders = _ordered(tmp_path)
    link.finish("ck-000000000001", state)
    link.finish("ck-000000000002")
    clock[0] += 10.0
    _tick(control)
    orders.append(Order(2, 7, SHA, ("unit",), 2_000_100.0))
    for _ in range(2):
        clock[0] += 10.0
        _tick(control)
    assert len(link.ops("check")) == 2
    assert _statuses(github, "agent/unit")[-1][0] in {"success", "failure"}
