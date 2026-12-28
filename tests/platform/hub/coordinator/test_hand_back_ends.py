"""U-HUB-coordinator: a hand-back is no last word while the hub leads (ADR-3398; `store.hand_backs`,
`store._offered_back`), against a real PostgreSQL. Red on the old state: one job `hand_back`, then never a job again,
also once the hub could lead the pull request."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub import features
from agent_hub.coordinator import machine, store, texts
from agent_hub.db.pool import transaction
from agent_hub.openpulls import store as openpulls
from agent_hub.pulls import tasks
from tests.platform.hub.contexts.test_core_pull_task import CoreOrg, core_org
from tests.platform.hub.coordinator.test_coordinator import (
    _driver,
    _ended,
    _jobs,
    _now,
    _on,
    _post,
    _session,
    _sweep,
    _turn,
)
from tests.platform.hub.coordinator.test_hand_back import (
    CASES,
    ELSEWHERE,
    KEY,
    LATER,
    NUMBER,
    PULL,
    _guard,
    _hand_backs,
    _handed_back,
    _read,
    _repo,
    _take_part,
)
from tests.platform.hub.coordinator.test_leads import _test_run
from tests.platform.hub.operations.support import Ops

__all__ = ["core_org"]
MINUTE = timedelta(minutes=1)


@pytest.fixture
def switches() -> features.Switches | None:
    """Every feature on, `hub_leads_pulls` too (`tests/platform/feature_switches.py`)."""
    return None


def _order(ops: Ops, task: str) -> dict[str, Any]:
    order: dict[str, Any] = _driver(ops, task)[store.OTHERS][KEY]["order"]
    return order


def _taken(ops: Ops, task: str, session: str, at: datetime) -> None:
    """The session took the hand-back and ended its turn at `at`, as the hub keeps both."""
    driver = _driver(ops, task)
    state = machine.State.of(driver[store.OTHERS][KEY])
    assert state.order is not None
    order = replace(state.order, delivered_at=at, session_id=UUID(session))
    driver[store.OTHERS][KEY] = replace(state, order=order).json(at)
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(driver), task)
    _ended(ops, session, "idle", at)


def _handed(ops: Ops, reason: str) -> tuple[str, str, datetime]:
    """A task whose pull request the hub handed back for `reason`, taken at the returned time."""
    task, session = _on(ops)
    CASES[reason].setup(ops, task, session, "pushed" if reason == "not_tied" else "created")
    at = _now(ops) + LATER
    _ended(ops, session, "idle", _now(ops))
    _sweep(ops, at)
    assert _order(ops, task)["reason"] == reason
    _taken(ops, task, session, at)
    return task, session, at


@pytest.mark.parametrize("reason", ["not_named", "not_core", "read_failed", "not_read_yet"])
def test_a_hand_back_nobody_works_on_is_ordered_again_without_an_end(ops: Ops, core_org: CoreOrg, reason: str) -> None:
    core_org(ops.scene.org)
    task, session, at = _handed(ops, reason)
    for number, bound in enumerate((15, 30, 60, 120, 120), start=1):
        before = _order(ops, task)["id"]
        _sweep(ops, at + bound * MINUTE)
        assert _order(ops, task)["id"] == before
        at += (bound + 1) * MINUTE
        _sweep(ops, at)
        order = _order(ops, task)
        assert (order["kind"], order["reason"], order["reoffered"]) == ("hand_back", reason, number)
        assert order["id"] != before
        [job] = _hand_backs(ops)
        assert job["id"] == order["id"]
        assert texts.AGAIN in job["text"]
        assert texts.HAND_BACK_STEP_AGAIN in job["text"]
        _taken(ops, task, session, at)


def test_a_hand_back_of_before_the_hub_led_leads_once_it_comes_again(ops: Ops, core_org: CoreOrg) -> None:
    """Review 2 of #3398. Red before: it kept the text of a hub that does not lead."""
    core_org(ops.scene.org)
    task, _session_id, at = _handed(ops, "not_core")
    driver = _driver(ops, task)
    driver[store.OTHERS][KEY]["order"].pop("leads", None)
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(driver), task)
    _sweep(ops, at + 16 * MINUTE)
    order = _order(ops, task)
    assert (order["reoffered"], order["leads"]) == (1, True)


def test_a_hand_back_somebody_works_on_is_not_ordered_again(ops: Ops, core_org: CoreOrg) -> None:
    """A test run of the task counts as work, but one that never ends holds the job no longer than `CHECKS_WAIT`."""
    core_org(ops.scene.org)
    task, session, at = _handed(ops, "not_core")
    first = _order(ops, task)["id"]
    _test_run(ops, session, at)
    for later in (20 * MINUTE, machine.CHECKS_WAIT):
        _sweep(ops, at + later)
        assert _order(ops, task)["id"] == first
    _sweep(ops, at + machine.CHECKS_WAIT + MINUTE)
    assert _order(ops, task)["reoffered"] == 1


def test_a_hand_back_the_guard_covers_is_not_ordered_again(ops: Ops, core_org: CoreOrg) -> None:
    """A read pull request of a coordinated repository the hub cannot tie to the task: ADR-1517's guard orders the
    session every hour, so a second order of the same thing would only double it."""
    core_org(ops.scene.org)
    task, _session_id, at = _handed(ops, "not_tied")
    first = _order(ops, task)["id"]
    later = at + machine.CHECKS_WAIT + MINUTE
    _sweep(ops, later)
    assert _order(ops, task)["id"] == first
    [(repo,)] = ops.desk.rows("SELECT id::text FROM hub.core_repo")
    assert _guard(ops, repo, later).kind == "notice"


def test_a_hand_back_whose_end_the_hub_never_learns_comes_once(ops: Ops, core_org: CoreOrg) -> None:
    """A pushed branch without a link of the pull request: the job would come again after the merge."""
    core_org(ops.scene.org)
    task, session = _on(ops)
    _take_part(ops, task, session, "pushed", ELSEWHERE)
    now = _now(ops)
    _ended(ops, session, "idle", now)
    _sweep(ops, now)
    first = _order(ops, task)["id"]
    _taken(ops, task, session, now)
    _sweep(ops, now + machine.CHECKS_WAIT + MINUTE)
    assert _order(ops, task)["id"] == first


@pytest.mark.parametrize("case", ["read", "title"])
def test_the_hub_leads_a_handed_back_pull_request_once_it_can(ops: Ops, core_org: CoreOrg, case: str) -> None:
    """The reader read it, or a title link ties it to the task: the hand-back ends and the head gets its first job."""
    core_org(ops.scene.org)
    task, session = _on(ops)
    repo = _repo(ops)
    if case == "title":
        _read(ops, repo)
    _take_part(ops, task, session, "created" if case == "read" else "pushed", PULL)
    _session(ops, session, "idle")
    at = _now(ops) + LATER
    _sweep(ops, at)
    [job] = _hand_backs(ops)
    assert _post(ops, job["id"], session).status_code == 200
    _turn(ops, session)
    if case == "read":
        _read(ops, repo)
    else:
        with transaction(ops.hub.pool) as connection:
            pull = (UUID(repo), NUMBER)
            title = f"{task[:8]} - Change"
            tasks.link_title(connection, org_id=UUID(ops.desk.org), pull=pull, title=title, now=at)
    for minute in (1, 2):  # the first pass ends the hand-back, the next one leads the pull request
        _sweep(ops, at + minute * MINUTE)
    state = _driver(ops, task)
    assert (state["number"], state["order"]["kind"], store.OTHERS in state) == (NUMBER, "review_1", False)
    assert not _handed_back(ops, task, repo)
    assert _hand_backs(ops) == []
    assert len(_jobs(ops)) == 1
    assert _guard(ops, repo, at + 2 * MINUTE) == openpulls.Step("left", why="working")
