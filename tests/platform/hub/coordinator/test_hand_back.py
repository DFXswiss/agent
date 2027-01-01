"""ADR-1417 addendum "The hand-back": a task in the working mode `coordinator` that has ended its turn and takes part in
an open pull request the machine gives no job for gets exactly one job `hand_back` naming why, and ADR-1517's guard and
the supervision count it as a normal task for that pull request from then on.

One table drives every case: every start reason of the machine (`agent_hub.automerge.reads.READ_REASONS`) by every
working role (`agent_hub.contexts.watch.WORKING_ROLES`), each through the real paths - the operation registered and
finished through the device API, the involvement through `POST /v1/device/pr-involvement` (a person's row through
`POST /v1/workgroups/{wg}/pr-involvement`), the sweep (`coordinator.jobs.sweep`) and the job through
`GET /v1/device/notices`. A new reason or role without its entry fails the table's own test."""

from __future__ import annotations

import itertools
import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest

from agent_hub.automerge import reads
from agent_hub.contexts.watch import WORKING_ROLES
from agent_hub.coordinator import machine, store, texts, turns
from agent_hub.db.pool import transaction
from agent_hub.openpulls import store as openpulls
from agent_hub.pulls import tasks
from agent_hub.sessions.effects import Effects
from agent_hub.supervision import facts as supervision
from agent_hub.supervision import rules
from agent_hub.supervision.facts import HEAD_ROLES
from tests.platform.hub.contexts.test_core_pull_task import CoreOrg, core_org
from tests.platform.hub.contexts.test_pr_involvement import OTHER, REPO, TAG, ask, done, involve
from tests.platform.hub.coordinator.test_coordinator import (
    _another,
    _driver,
    _ended,
    _jobs,
    _main_sessions,
    _now,
    _on,
    _post,
    _pull,
    _review,
    _rows_facts,
    _session,
    _sweep,
    _turn,
)
from tests.platform.hub.openpulls.test_openpulls import _notices as _pull_notices
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows

__all__ = ["core_org"]

ROOT = Path(__file__).resolve().parents[4]
CORE = REPO.lower()
NUMBER = 544
PULL = {"repo": REPO, "number": NUMBER}
ELSEWHERE = {"repo": "example-org/unlisted", "number": 7}
"""A pull request of a repository the hub does not list: the device's row writes no task link (`link_operation`)."""
HEAD = "d" * 40
LATER = store.HAND_BACK_AFTER + timedelta(seconds=1)
KEY = store.hand_key(1, TAG)


def _repo(ops: Ops, **columns: Any) -> str:
    """A listed, coordinated core repository of the hub's state (the hub's list, ADR-1137), its reader as `columns`."""
    repo = new_id()
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, private)"
        " VALUES (%s, %s, %s, now(), 'ok', 60, false)",
        repo,
        ops.desk.org,
        CORE,
    )
    if columns:  # in one statement: the reader's columns are checked together
        named = ", ".join(f"{name} = %s" for name in columns)
        ops.desk.execute(f"UPDATE hub.core_repo SET {named} WHERE id = %s", *columns.values(), repo)
    return repo


def _read(ops: Ops, repo: str) -> None:
    """The reader's row of the pull request (`hub.core_pull`): the hub keeps it open at `HEAD`."""
    ops.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, %s,"
        " 'Invented change', 'dev-one', true, 'open', 'develop', 'feature', %s, now(), now(), 'draft', true, false,"
        " false, now(), 'reconcile')",
        new_id(),
        ops.desk.org,
        repo,
        NUMBER,
        HEAD,
    )
    # the reader counted the head's changed files (ADR-1417 addendum of #2149): a head with a change
    ops.desk.execute(
        "UPDATE hub.core_pull SET changed_files = 1, changed_files_head = %s WHERE repo_id = %s", HEAD, repo
    )
    # and GitHub's merge state is current and clean for the head (ADR-1417 point 4a, as `test_coordinator._pull`)
    ops.desk.execute(
        "UPDATE hub.core_pull SET mergeable = 'clean', mergeable_head_sha = %s, mergeable_current = true"
        " WHERE repo_id = %s",
        HEAD,
        repo,
    )


OPERATIONS = {
    "created": "github.create_pull_request",
    "adopted": "github.create_pull_request",
    "pushed": "github.push",
    "rebased": "github.rebase",
    "resolved_conflicts": "github.merge_base",
    "asked": None,
}
"""How a task takes part in each working role: the operation of a device's row, or a person's row (`asked`)."""


def _take_part(ops: Ops, task: str, session: str, role: str, pull: dict[str, Any], *, tag: str = TAG) -> str:
    """The task's row in `role` (`OPERATIONS`) at the place `tag`, naming `pull` in the clear where a device's row does
    (a person's row names none); its ID."""
    op_type = OPERATIONS[role]
    if op_type is None:
        row = new_id()
        assert ask(ops, task, id=row, tag=tag)[0] == 201
        return row
    operation = done(ops, session, op_type)
    assert involve(ops, session, operation, role, tag=tag, pull=pull) == (200, {"replayed": False})
    return operation


@dataclass(frozen=True)
class Case:
    """How a reason comes about for a pull request the task takes part in with `role`: `setup` makes the repository and
    the task's rows and answers the hub's row of the repository (None: none); `read` is whether the hub keeps the pull
    request (its guard and the supervision only decide such ones)."""

    setup: Callable[[Ops, str, str, str], str | None]
    read: bool = False
    named: bool = True
    """A row names the pull request in the clear: the hand-back names its repository and number."""


def _not_named(ops: Ops, task: str, session: str, role: str) -> str | None:
    # a repository the hub does not list: the device's row writes no task link, so no row names the pull request, and
    # the task has no pull request the machine drives that the place could be
    _take_part(ops, task, session, role, ELSEWHERE)
    return None


def _not_core(ops: Ops, task: str, session: str, role: str) -> str | None:
    # the task opened the pull request while its repository was coordinated; the hub no longer coordinates it
    repo = _repo(ops)
    _take_part(ops, task, session, "created", PULL)
    if role != "created":
        _take_part(ops, task, session, role, PULL)
    ops.desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", repo)
    return repo


def _not_tied(ops: Ops, task: str, session: str, role: str) -> str | None:
    # the pull request is read, and the task's row names it, but the task neither opened it nor names it in its title
    repo = _repo(ops)
    _read(ops, repo)
    if role == "asked":  # a person's row names no pull request: the task's read of it does
        operation = done(ops, session, "github.get_pull_request")
        assert involve(ops, session, operation, "read", pull=PULL)[0] == 200
    _take_part(ops, task, session, role, PULL)
    return repo


def _reader(**columns: Any) -> Callable[[Ops, str, str, str], str | None]:
    """The task opened the pull request in a coordinated repository whose reader has not read it (`columns`): only a
    reason of the reader, which counts `HAND_BACK_AFTER` after the task's newest row of it."""

    def setup(ops: Ops, task: str, session: str, role: str) -> str | None:
        repo = _repo(ops, **columns)
        _take_part(ops, task, session, "created", PULL)
        if role != "created":
            _take_part(ops, task, session, role, PULL)
        return repo

    return setup


CASES: dict[str, Case] = {
    "not_named": Case(_not_named, named=False),
    "not_core": Case(_not_core),
    "not_tied": Case(_not_tied, read=True),
    "read_failed": Case(_reader(reader="not_configured", reconcile_seconds=None)),
    "read_throttled": Case(
        _reader(reader="throttled", reconcile_seconds=None, reader_reset_at=datetime(2026, 12, 22, 23, 0, tzinfo=UTC))
    ),
    "not_read_yet": Case(_reader()),
}
"""Every reason of a hand-back (`store.HAND_BACK_REASONS`: the machine's start reasons and `not_named`) with how it
comes about."""
IMPOSSIBLE = {("not_tied", "created")}
"""A `created` row of the task ties the pull request to it (`store._PULLS`): it is never `not_tied`."""


NEVER: dict[str, str] = {
    "checks_pending": "a wait of a pull request the machine drives",
    "checks_held": "a wait of a pull request the machine drives",
    "light_missing": "a wait of a pull request the machine drives",
    "fork_head": "a wait of a pull request the machine drives, whose branch is in a fork (addendum of 2026-12-27)",
    "auto_fix": "a wait of a pull request the machine drives",
    "conflict_list": "a wait of a pull request the machine drives",
    "rerun_pending": "a wait of a pull request the machine drives",
    "turn_open": "a wait while the session's turn runs",
    "no_change_yet": "a head without change waits for the session's own push (ADR-1417 addendum of #2149)",
    "merge_unknown": "a wait of a pull request the machine drives for GitHub's merge state (addendum of 2026-12-23)",
    "review_running": "a wait of a pull request the machine drives for a review that runs already (test (a))",
    **dict.fromkeys(machine.NAMED, "a wait of a pull request the hub leads (addendum of 2026-12-24)"),
    "review_late": "the row of a late start of a pull request the hub leads (addendum of 2026-12-26)",
    "light_late": "the row of a late start of a pull request the hub leads (addendum of 2026-12-26)",
    **dict.fromkeys(machine.REPEATS, "the row of what repeats on a pull request the hub leads (ADR-4718)"),
    "step_failed": "the row of a decision that fails (addendum of 2026-12-31)",
    "undelivered": "the reason of a job's own audit row",
    "session_ended": "the reason of a job's own audit row",
    "parked": "the reason of a job's own audit row (ADR-4700)",
    "turn_hung": "the reason of a job's own audit row (ADR-4700)",
    "session_busy": "the reason of a job's own audit row (ADR-4700)",
    "session_paused": "the reason of a job's own audit row (ADR-4700)",
    "session_updating": "the reason of a job's own audit row (ADR-4700)",
    "session_offline": "the reason of a job's own audit row (ADR-4700)",
    "no_device": "the reason of a job's own audit row (ADR-4700)",
}
"""Every reason of the machine that never hands back, each named explicitly with why: a pull request the machine drives
is never a candidate of `store.hand_backs` (`_DRIVEN`), so its waits never hand back; the others are job rows."""


def test_the_table_names_every_reason_and_every_role() -> None:
    """A new reason or working role fails here until the table has its entry: every reason of the audit
    `task.mode_driver` is a case of the hand-back (`CASES`) or a reason that never hands back (`NEVER`)."""
    contract = json.loads((ROOT / "contracts/audit/task.mode_driver.json").read_text(encoding="utf-8"))
    assert set(CASES) | set(NEVER) == set(contract["properties"]["reason"]["enum"])
    assert not set(CASES) & set(NEVER)
    assert set(machine.WAITS) <= set(NEVER)
    assert set(store.HAND_BACK_REASONS) == {*reads.READ_REASONS, store.NOT_NAMED}
    assert set(CASES) == set(store.HAND_BACK_REASONS)
    assert set(OPERATIONS) == set(WORKING_ROLES)
    assert set(texts.HAND_BACK_REASON) == set(store.HAND_BACK_REASONS)
    assert set(store.LASTING) <= set(store.HAND_BACK_REASONS)


def _hand_backs(ops: Ops) -> list[dict[str, Any]]:
    return [item for item in _jobs(ops) if item["text"].startswith("Platform job hand_back ")]


def _guard(ops: Ops, repo: str, now: datetime) -> openpulls.Step:
    with transaction(ops.hub.pool) as connection:
        return openpulls.step(
            connection,
            UUID(repo),
            NUMBER,
            now,
            online_seconds=ops.hub.app.state.hub.config.device_online_seconds,
            effects=Effects(),
        )


def _supervised(ops: Ops, task: str, now: datetime) -> list[tuple[int, bool]]:
    with transaction(ops.hub.pool) as connection:
        found = supervision.read(connection, UUID(task), now)
    assert found is not None
    return [(pull.number, pull.handed) for pull in found.pulls]


@pytest.mark.parametrize(
    ("reason", "role"),
    [pair for pair in itertools.product(store.HAND_BACK_REASONS, WORKING_ROLES) if pair not in IMPOSSIBLE],
)
def test_one_hand_back_per_pull_request_the_machine_gives_no_job_for(
    ops: Ops, core_org: CoreOrg, reason: str, role: str
) -> None:
    core_org(ops.scene.org)
    case = CASES[reason]
    task, session = _on(ops)
    assert ops.desk.prompt(ops.scene.writer, task).status_code == 200  # a person's input: the supervision decides
    repo = case.setup(ops, task, session, role)
    now = _now(ops)
    # the session's turn runs: no hand-back
    _sweep(ops, now)
    assert store.HANDED not in str(_driver(ops, task))
    _session(ops, session, "idle")
    if case.read and role != "asked":  # the mode leaves the pull request to the hub: so does the guard (its rule 2)
        assert _guard(ops, str(repo), now + LATER) == openpulls.Step("left", why="working")
    if reason not in store.LASTING:
        # a reason of the reader counts only after the bound: the machine may still drive the pull request
        _sweep(ops, now + timedelta(minutes=1))
        assert _hand_backs(ops) == []
    _sweep(ops, now + LATER)
    [job] = _hand_backs(ops)
    assert f"({reason}: {texts.HAND_BACK_REASON[reason]})" in job["text"]
    # every switch on, so the hub keeps pull requests outside the core and acts there itself
    # (`pull_records_outside_hub`): steps 2 and 2a of that state (#2434)
    assert texts.HAND_BACK_STEP_OUTSIDE_HUB in job["text"]
    assert texts.HAND_BACK_OUTSIDE_HUB in job["text"]
    kept = _driver(ops, task)[store.OTHERS][KEY]
    assert (kept["step"], kept["order"]["kind"], kept["order"]["reason"]) == ("handed_back", "hand_back", reason)
    assert role in [entry[1] for entry in kept["order"]["involved"]]
    if case.named:
        assert job["text"].startswith(
            f"Platform job hand_back of the working mode coordinator for pull request {CORE}#{NUMBER}"
        )
    else:
        assert "the pull request this task took part in through " in job["text"]
    # a repeat gives no second job, also once the first one was delivered
    _sweep(ops, now + LATER + timedelta(minutes=1))
    assert [item["id"] for item in _hand_backs(ops)] == [job["id"]]
    assert _post(ops, job["id"], session).status_code == 200
    _sweep(ops, now + LATER + timedelta(minutes=2))
    assert _hand_backs(ops) == []
    # audited once: the job's row, then its reason's row (with the failed read of a reason of the reader)
    handed = [
        row[3]
        for row in audit_rows(ops.desk, "task.mode_driver")
        if row[0] == "hub" and row[3]["step"] == "handed_back"
    ]
    number = {"number": NUMBER} if case.named else {}
    first = {"mode": "coordinator", "step": "handed_back"}
    assert handed[0] == {**first, "job": "hand_back", **({"head": HEAD} if case.read else {}), **number}
    assert len(handed) == 2
    assert {key: handed[1][key] for key in ("mode", "step", "reason")} == {**first, "reason": reason}
    assert handed[1].get("number") == number.get("number")
    if case.read and role != "asked":
        # from now on a normal task for this pull request: the guard tells its session, the supervision decides it
        assert _guard(ops, str(repo), now + LATER + timedelta(minutes=3)).kind == "notice"
        # and its notice listing hands the guard's notice to the session (`notices.pull._OPEN`)
        assert [item["session_id"] for item in _pull_notices(ops)] == [session]
        if role in HEAD_ROLES:
            assert _supervised(ops, task, now + LATER + timedelta(minutes=3)) == [(NUMBER, True)]


def test_a_pull_request_the_machine_drives_is_not_handed_back(ops: Ops, core_org: CoreOrg) -> None:
    """The task opened the pull request and the hub reads it: the machine drives it (`store._PULLS`), so it gets the
    machine's jobs and no hand-back; the guard and the supervision leave it to the mode."""
    core_org(ops.scene.org)
    task, session = _on(ops)
    assert ops.desk.prompt(ops.scene.writer, task).status_code == 200  # a person's input: the supervision reads it
    repo = _repo(ops)
    _take_part(ops, task, session, "created", PULL)
    _take_part(ops, task, session, "pushed", PULL)
    _read(ops, repo)
    _session(ops, session, "idle")
    now = _now(ops)
    _sweep(ops, now + LATER)
    [job] = _jobs(ops)
    assert job["text"].startswith(f"Platform job review_1 of the working mode coordinator for pull request {CORE}#")
    assert store.OTHERS not in _driver(ops, task)
    assert _guard(ops, repo, now + LATER) == openpulls.Step("left", why="working")
    assert _supervised(ops, task, now + LATER) == []


def test_a_head_without_change_waits_and_is_never_handed_back(ops: Ops, core_org: CoreOrg) -> None:
    """Round 4 of #2144 (the orchestrator's order on #2149): the task opened a read pull request whose head adds nothing
    to its base, so the machine waits in `observe` with `no_change_yet`; that wait is no outcome without a job: no
    hand-back. No job continues the session, so its turn rules, the guard and the supervision are those of a task
    without the mode (Review 1 of #2620: a session that stopped before its first push stood still for good), until the
    first push with a change."""
    core_org(ops.scene.org)
    task, session = _on(ops)
    assert ops.desk.prompt(ops.scene.writer, task).status_code == 200
    repo = _repo(ops)
    _take_part(ops, task, session, "created", PULL)
    _read(ops, repo)
    ops.desk.execute(
        "UPDATE hub.core_pull SET changed_files = 0, changed_files_head = %s WHERE repo_id = %s", HEAD, repo
    )
    _session(ops, session, "idle")
    now = _now(ops)
    _sweep(ops, now + LATER)
    _sweep(ops, now + LATER + timedelta(minutes=1))
    assert _jobs(ops) == []
    state = _driver(ops, task)
    assert (state["step"], state["wait_reason"], store.OTHERS in state) == ("observe", "no_change_yet", False)
    assert not _handed_back(ops, task, repo)
    assert _turns(ops, task) is None
    assert _supervised(ops, task, now + LATER) == [(NUMBER, True)]
    assert _guard(ops, repo, now + LATER).kind == "notice"
    assert [item["session_id"] for item in _pull_notices(ops)] == [session]
    ops.desk.execute("UPDATE hub.core_pull SET changed_files = 1 WHERE repo_id = %s", repo)  # a head with a change
    assert _turns(ops, task) == turns.of("coordinator")
    assert _supervised(ops, task, now + LATER) == []
    assert _pull_notices(ops) == []
    assert _guard(ops, repo, now + LATER + timedelta(hours=2)) == openpulls.Step("left", why="working")


def test_a_pull_request_with_a_change_keeps_the_mode_s_turn_rules_beside_an_empty_one(
    ops: Ops, core_org: CoreOrg
) -> None:
    """The machine's next job for the pull request with a change continues the task, whatever another one holds."""
    core_org(ops.scene.org)
    task, session = _on(ops)
    repo = _repo(ops)
    _take_part(ops, task, session, "created", PULL)
    _read(ops, repo)
    ops.desk.execute("UPDATE hub.core_pull SET changed_files = 0 WHERE repo_id = %s", repo)
    assert _turns(ops, task) is None
    _another(ops, task, repo, NUMBER + 1, "e" * 40)
    assert _turns(ops, task) == turns.of("coordinator")


def test_a_job_stale_facts_hide_holds_no_hand_back(ops: Ops, core_org: CoreOrg) -> None:
    """Review 1 of #4577: a job for the rows no device was shown held the hand-back of a pull request the machine cannot
    drive for as long as nobody could read the facts, up to `CHECKS_WAIT`. One that is listed still holds it."""
    core_org(ops.scene.org)
    task, session = _on(ops)
    repo, now = _pull(ops, task), _now(ops)
    _review(ops, repo, 1, "no_defect", comment=None, at=now, record=(task, session))
    _session(ops, session, "idle")
    _rows_facts(ops, repo, now)
    _sweep(ops, now)
    [rows] = _jobs(ops)
    _not_core(ops, task, session, "created")
    _session(ops, session, "idle")
    _sweep(ops, now)
    assert [item["id"] for item in _jobs(ops)] == [rows["id"]]  # fresh facts: the job is handed over first
    _rows_facts(ops, repo, now, stale=(_driver(ops, task)["number"],))
    _sweep(ops, now)
    [back] = _jobs(ops)
    driver = _driver(ops, task)
    [handed] = [value for key, value in driver[store.OTHERS].items() if key.startswith(store.HANDED)]
    assert (handed["order"]["kind"], handed["order"]["reason"]) == (machine.HAND_BACK, "not_core")
    assert back["covers"] == [handed["order"]["id"]]
    assert driver["order"]["id"] == rows["id"]  # the hidden job stays the same one
    _post(ops, back["id"], session)
    _turn(ops, session)
    _rows_facts(ops, repo, now)
    _sweep(ops, now)
    assert [item["id"] for item in _jobs(ops)] == [rows["id"]]


def test_an_undelivered_hand_back_becomes_overdue_once_and_is_told_again(ops: Ops, core_org: CoreOrg) -> None:
    """Round 4 of #2144 (Review 1 at cfea41f): a hand-back not confirmed within `DELIVERY_BOUND` becomes `overdue`
    once (ADR-1417 addendum "No silent stall"): one `undelivered` row, the device told again, the job still listed. It
    holds no job of the machine (ADR-3486): the first one of another pull request stands beside it in one prompt."""
    core_org(ops.scene.org)
    task, session = _on(ops)
    _take_part(ops, task, session, "pushed", ELSEWHERE)
    _session(ops, session, "idle")
    now = _now(ops)
    assert _sweep(ops, now) == 1
    [job] = _hand_backs(ops)
    assert _sweep(ops, now + rules.DELIVERY_BOUND) == 0  # within the bound: nothing
    later = now + rules.DELIVERY_BOUND + timedelta(minutes=1)
    assert _sweep(ops, later) == 1  # overdue: the device is told again

    def undelivered() -> list[dict[str, Any]]:
        rows = audit_rows(ops.desk, "task.mode_driver")
        return [row[3] for row in rows if row[0] == "hub" and row[3].get("reason") == "undelivered"]

    assert undelivered() == [
        {"mode": "coordinator", "step": "handed_back", "job": "hand_back", "reason": "undelivered"}
    ]
    assert _driver(ops, task)[store.OTHERS][KEY]["order"]["overdue"] is True
    assert _sweep(ops, later + timedelta(minutes=1)) == 0  # once
    assert len(undelivered()) == 1
    assert [item["id"] for item in _hand_backs(ops)] == [job["id"]]  # still listed
    # a pull request the machine drives: its first job joins the undelivered hand-back
    repo = _repo(ops)
    _take_part(ops, task, session, "created", PULL, tag=OTHER)
    _read(ops, repo)
    _sweep(ops, later + timedelta(minutes=2))
    [both] = _jobs(ops)
    assert (both["id"], len(both["covers"])) == (job["id"], 2)
    assert _post(ops, job["id"], session).status_code == 200  # the hand-back alone
    _turn(ops, session)
    _sweep(ops, later + timedelta(minutes=3))
    [review] = _jobs(ops)
    assert review["text"].startswith(f"Platform job review_1 of the working mode coordinator for pull request {CORE}#")


@pytest.mark.parametrize("case", ["ended", "none"])
def test_a_hand_back_of_a_task_whose_session_is_gone_starts_one_main_session(
    ops: Ops, core_org: CoreOrg, case: str
) -> None:
    """Round 7 of #2144 (Review 2 at aeb6396): a task whose newest main session ended at least `GUARD_AFTER` ago, or
    that has none, counts as one whose turn ended (`store.gone`): its unnamed place gets exactly one hand-back, and the
    pass's wake starts one main session for that job (ADR-1517's start, `platform_open_pull`, `Order.woken`), also
    without a pull request the machine drives; an ended session holds nothing inside `GUARD_AFTER`, and a later pass
    starts no second session."""
    core_org(ops.scene.org)
    task, session = _on(ops)
    _take_part(ops, task, session, "pushed", ELSEWHERE)
    now = _now(ops)
    if case == "ended":
        _ended(ops, session, "stopped", now)
        _sweep(ops, now + timedelta(minutes=1))  # ended less than `GUARD_AFTER` ago: nothing yet
        assert store.HANDED not in str(_driver(ops, task))
        later = now + openpulls.GUARD_AFTER + timedelta(minutes=1)
    else:
        other, _other_session = ops.session()
        ops.desk.execute("UPDATE hub.session SET task_id = %s WHERE id = %s", other, session)  # no main session
        later = now
    before = len(_main_sessions(ops, task))
    _sweep(ops, later)
    kept = _driver(ops, task)[store.OTHERS][KEY]
    assert (kept["step"], kept["order"]["kind"], kept["order"]["reason"]) == ("handed_back", "hand_back", "not_named")
    sessions = _main_sessions(ops, task)
    assert len(sessions) == before + 1
    started = sessions[-1]
    assert (started[2], kept["order"]["woken"]) == ("platform_open_pull", started[0])
    first = {"mode": "coordinator", "step": "handed_back"}
    handed = [
        row[3]
        for row in audit_rows(ops.desk, "task.mode_driver")
        if row[0] == "hub" and row[3]["step"] == "handed_back"
    ]
    assert handed == [
        {**first, "job": "hand_back"},
        {**first, "reason": "not_named"},
        {**first, "job": "hand_back", "reason": "session_ended"},
    ]
    _sweep(ops, later + timedelta(minutes=1))
    assert len(_main_sessions(ops, task)) == before + 1  # one start per job


def _turns(ops: Ops, task: str) -> Any:
    """The turn rules of the task's mode `coordinator` as the runner reads them: the section `task_modes` of
    `GET /v1/device/state`."""
    response = ops.fleet.client(ops.device).get("/v1/device/state")
    assert response.status_code == 200, response.text
    [entry] = [item for item in response.json()["task_modes"]["tasks"][task] if item["mode"] == "coordinator"]
    return entry["turns"]


def test_a_task_whose_hand_back_no_job_continues_gets_the_turn_rules_of_a_task_without_the_mode(
    ops: Ops, core_org: CoreOrg
) -> None:
    """Round 5 of #2144 (Review 2 at 3de646e, the decision E-76): while the machine drives no open pull request of the
    task - it handed its pull request back, or has none yet (ADR-1417 addendum "An early stop no job continues") -, no
    job of the hub continues it, so the hub sends no turn rules (null, as for a task without the mode) and answers an
    early turn end; while the machine drives one, the mode's rules stay."""
    core_org(ops.scene.org)
    task, session = _on(ops)
    mode_rules = turns.of("coordinator")
    assert _turns(ops, task) is None  # no pull request yet: no job of the hub continues the task
    _take_part(ops, task, session, "pushed", ELSEWHERE)
    _session(ops, session, "idle")
    now = _now(ops)
    _sweep(ops, now)
    assert len(_hand_backs(ops)) == 1
    assert _turns(ops, task) is None  # handed back, nothing the machine drives
    repo = _repo(ops)
    _take_part(ops, task, session, "created", PULL, tag=OTHER)
    _read(ops, repo)
    assert _turns(ops, task) == mode_rules  # the machine drives an open pull request: its next job continues the task
    ops.desk.execute("UPDATE hub.core_pull SET state = 'closed' WHERE repo_id = %s", repo)
    assert _turns(ops, task) is None  # closed: no job of the hub continues the task


def test_a_hand_back_drops_out_once_its_pull_request_has_an_outcome(ops: Ops, core_org: CoreOrg) -> None:
    """The link of the pull request (written by the row of `github.create_pull_request`) got an outcome: the hand-back
    is no longer kept, and no new one comes."""
    core_org(ops.scene.org)
    task, session = _on(ops)
    _take_part(ops, task, session, "created", ELSEWHERE)
    _session(ops, session, "idle")
    now = _now(ops)
    _sweep(ops, now)
    assert _driver(ops, task)[store.OTHERS][KEY]["order"]["reason"] == "not_named"
    ops.desk.execute(
        "UPDATE hub.pr_link SET outcome = 'merged', outcome_at = now(), outcome_seen_at = now() WHERE tag = %s", TAG
    )
    _sweep(ops, now + timedelta(minutes=1))
    assert store.OTHERS not in _driver(ops, task)
    _sweep(ops, now + timedelta(minutes=2))
    assert _hand_backs(ops) == []


def _handed_back(ops: Ops, task: str, repo: str) -> bool:
    """`store.handed_back` of the pull request, as the guard and the supervision ask it."""
    named = store.handed_back(task="%(task)s", repo="%(repo)s", repo_id="%(repo_id)s", number="%(number)s")
    with transaction(ops.hub.pool) as connection:
        row = connection.execute(
            "SELECT " + named, {"task": task, "repo": CORE, "repo_id": repo, "number": NUMBER}
        ).fetchone()
    assert row is not None
    return bool(row[0])


def _stays_handed_back(ops: Ops, task: str, repo: str, at: datetime) -> None:
    """After the hand-back's delivered turn (`rules.DELIVERY_BOUND`): the machine gives the pull request no job, the
    hand-back is the only one kept, and the guard and the supervision decide the task as a normal one for it."""
    _sweep(ops, at)
    assert _jobs(ops) == []
    state = _driver(ops, task)
    assert (state["step"], state["order"], list(state[store.OTHERS])) == ("start", None, [KEY])
    assert _handed_back(ops, task, repo)
    assert _guard(ops, repo, at).kind == "notice"
    assert _supervised(ops, task, at) == [(NUMBER, True)]


def test_a_pull_request_handed_back_for_the_reader_stays_handed_back_once_it_is_read(
    ops: Ops, core_org: CoreOrg
) -> None:
    """Defect A of #2144: the task opened the pull request, the reader had not read it within `HAND_BACK_AFTER`, so the
    hub handed it back; once the reader reads it, the machine still gives it no job (no `review_1`)."""
    core_org(ops.scene.org)
    task, session = _on(ops)
    assert ops.desk.prompt(ops.scene.writer, task).status_code == 200
    repo = _repo(ops)
    _take_part(ops, task, session, "created", PULL)
    _session(ops, session, "idle")
    now = _now(ops)
    _sweep(ops, now + LATER)
    [job] = _hand_backs(ops)
    assert "(not_read_yet: " in job["text"]
    assert _post(ops, job["id"], session).status_code == 200
    _read(ops, repo)
    _stays_handed_back(ops, task, repo, now + LATER + rules.DELIVERY_BOUND + timedelta(minutes=1))


def _open_pull(ops: Ops, task: str) -> bool:
    with transaction(ops.hub.pool) as connection:
        return store.has_open_pull(connection, UUID(task))


def test_a_pull_request_handed_back_or_driven_by_another_task_still_counts_as_open(ops: Ops, core_org: CoreOrg) -> None:
    """`store.has_open_pull` names every open pull request of the task, also one `store.drives_open` leaves out
    (ADR-1417 addendum "A session leaves the mode on")."""
    core_org(ops.scene.org)
    task, session = _on(ops)
    repo = _repo(ops)
    _take_part(ops, task, session, "created", PULL)
    _session(ops, session, "idle")
    now = _now(ops)
    _sweep(ops, now + LATER)
    _read(ops, repo)
    assert _handed_back(ops, task, repo)
    assert _open_pull(ops, task)
    # two more tasks in the mode that its title names: the machine drives the pull request for one of them alone
    other, third = (_on(ops)[0] for _ in range(2))
    for item in (other, third):
        ops.desk.execute(
            "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
            " VALUES (%s, %s, %s, %s, %s, 'title', now())",
            new_id(),
            ops.desk.org,
            repo,
            NUMBER,
            item,
        )
    assert sorted(_turns(ops, item) is not None for item in (other, third)) == [False, True]
    assert all(_open_pull(ops, item) for item in (other, third))
    ops.desk.execute("UPDATE hub.core_pull SET state = 'merged' WHERE repo_id = %s", repo)
    assert not any(_open_pull(ops, item) for item in (task, other, third))


def test_a_pull_request_handed_back_as_not_tied_stays_handed_back_once_a_title_names_the_task(
    ops: Ops, core_org: CoreOrg
) -> None:
    """Defect A of #2144: the task pushed to a read pull request it did not open (`not_tied`); a title link of the task
    that comes later (the reader's writer, `pulls.tasks.link_title`) gives the machine no job for it."""
    core_org(ops.scene.org)
    task, session = _on(ops)
    assert ops.desk.prompt(ops.scene.writer, task).status_code == 200
    repo = _repo(ops)
    _read(ops, repo)
    _take_part(ops, task, session, "pushed", PULL)
    _session(ops, session, "idle")
    now = _now(ops)
    _sweep(ops, now)
    [job] = _hand_backs(ops)
    assert "(not_tied: " in job["text"]
    assert _post(ops, job["id"], session).status_code == 200
    with transaction(ops.hub.pool) as connection:
        linked = tasks.link_title(
            connection, org_id=UUID(ops.desk.org), pull=(UUID(repo), NUMBER), title=f"{task[:8]} - Change", now=now
        )
    assert linked == UUID(task)
    _stays_handed_back(ops, task, repo, now + rules.DELIVERY_BOUND + timedelta(minutes=1))


def test_a_row_that_names_a_handed_back_pull_request_later_names_it_on_the_kept_state(
    ops: Ops, core_org: CoreOrg
) -> None:
    """Defect B of #2144: a person's row names no pull request, so the hand-back is `not_named`; a later row
    of the task names the read core pull request in the clear: the kept state takes its repository and number, without
    a second job or an audit row, and the guard and the supervision decide it as a normal task's."""
    core_org(ops.scene.org)
    task, session = _on(ops)
    assert ops.desk.prompt(ops.scene.writer, task).status_code == 200
    repo = _repo(ops)
    _read(ops, repo)
    _take_part(ops, task, session, "asked", PULL)
    _session(ops, session, "idle")
    now = _now(ops)
    _sweep(ops, now)
    [job] = _hand_backs(ops)
    unnamed = _driver(ops, task)[store.OTHERS][KEY]
    assert (unnamed["repo"], unnamed["number"], unnamed["order"]["reason"]) == (None, None, "not_named")
    audited = len(audit_rows(ops.desk, "task.mode_driver"))
    _take_part(ops, task, session, "pushed", PULL)
    _sweep(ops, now + timedelta(minutes=1))
    named = _driver(ops, task)[store.OTHERS][KEY]
    assert (named["repo"], named["number"], named["order"]) == (CORE, NUMBER, unnamed["order"])
    assert [item["id"] for item in _hand_backs(ops)] == [job["id"]]
    assert len(audit_rows(ops.desk, "task.mode_driver")) == audited
    assert _handed_back(ops, task, repo)
    assert _guard(ops, repo, now + LATER).kind == "notice"
    assert _supervised(ops, task, now + LATER) == [(NUMBER, True)]


SECOND = store.hand_key(2, TAG)
"""The key of the pull request's second place: the task's rows of it under the workgroup's second key epoch."""
RENAMED = "invented-org/renamed"


@dataclass
class Places:
    """One run of the ordering table (`ORDERINGS`): the task, its session and the passes so far."""

    ops: Ops
    task: str
    session: str
    now: datetime
    passes: int = 0

    def sweep(self) -> None:
        """One pass of the sweep, the session's turn ended."""
        _session(self.ops, self.session, "idle")
        self.passes += 1
        _sweep(self.ops, self.now + timedelta(minutes=self.passes))

    def delivered(self) -> None:
        """Every listed hand-back delivered, and the turn of its prompt ended."""
        for job in _hand_backs(self.ops):
            assert _post(self.ops, job["id"], self.session).status_code == 200
        _turn(self.ops, self.session)

    def rotated(self) -> None:
        """The workgroup's key rotates to the epoch 2 (once)."""
        self.ops.desk.execute(
            "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) SELECT 'wg', %s, 2, %s WHERE NOT EXISTS"
            " (SELECT 1 FROM hub.scope_epoch WHERE scope = 'wg' AND scope_id = %s AND epoch = 2)",
            self.ops.scene.wg,
            self.now,
            self.ops.scene.wg,
        )

    def pushed(self, epoch: int, repo: str = REPO) -> None:
        """The task's row that names the pull request in the clear, at the place `TAG` of `epoch`."""
        operation = done(self.ops, self.session, "github.push")
        found = involve(self.ops, self.session, operation, "pushed", pull={**PULL, "repo": repo}, epoch=epoch)
        assert found == (200, {"replayed": False})

    def kept(self, reason: str) -> None:
        """The first place keeps the pull request's job with `reason`, named; the second is kept with that reason
        and without a job."""
        others = _driver(self.ops, self.task)[store.OTHERS]
        first, second = others[KEY], others[SECOND]
        assert (first["number"], first["start_reason"], first["order"]["kind"]) == (NUMBER, reason, "hand_back")
        assert (second["step"], second["number"], second["start_reason"]) == ("handed_back", NUMBER, reason)
        assert second["order"] is None


def _after_kept_by_name(run: Places) -> tuple[list[str], str]:
    """(a) The second place comes after the first was handed back by name."""
    repo = cast(str, _not_core(run.ops, run.task, run.session, "created"))
    run.sweep()
    run.delivered()
    run.ops.desk.execute("UPDATE hub.core_repo SET coordinated = true WHERE id = %s", repo)
    _read(run.ops, repo)
    run.rotated()
    run.pushed(2)
    run.sweep()
    run.kept("not_core")
    run.sweep()
    return ["not_core"], "not_core"


def _named_with_a_second_place(run: Places, *, between: bool = False) -> tuple[list[str], str]:
    """(b) The first place is handed back unnamed (a person's row); then a row naming it and a row of a second place
    come in one pass - (d) with a pass between the two (`between`)."""
    repo = _repo(run.ops)
    _read(run.ops, repo)
    _take_part(run.ops, run.task, run.session, "asked", PULL)
    run.sweep()
    run.delivered()
    run.rotated()
    run.pushed(1)
    if between:
        run.sweep()
    run.pushed(2)
    run.sweep()
    run.kept("not_named")
    run.sweep()
    return ["not_named"], "not_named"


def _two_new_places(run: Places) -> tuple[list[str], str]:
    """(c) Two new places of one pull request in one pass: the oldest gets the job, the other is kept with its
    reason in the same pass."""
    repo = _repo(run.ops)
    _read(run.ops, repo)
    run.rotated()
    run.pushed(1)
    run.pushed(2)
    run.sweep()
    run.kept("not_tied")
    run.delivered()
    run.sweep()
    return ["not_tied"], "not_tied"


def _renamed(run: Places) -> tuple[list[str], str]:
    """(e) As (a), but the repository is renamed before the second place's row: the first place takes the new name
    in the same pass as the second place comes."""
    repo = cast(str, _not_core(run.ops, run.task, run.session, "created"))
    run.sweep()
    run.delivered()
    run.ops.desk.execute("UPDATE hub.core_repo SET coordinated = true, full_name = %s WHERE id = %s", RENAMED, repo)
    _read(run.ops, repo)
    run.rotated()
    run.pushed(2, RENAMED)
    run.sweep()
    run.kept("not_core")
    others = _driver(run.ops, run.task)[store.OTHERS]
    assert (others[KEY]["repo"], others[SECOND]["repo"]) == (RENAMED, RENAMED)
    run.sweep()
    return ["not_core"], "not_core"


def _behind_another_job(run: Places) -> tuple[list[str], str]:
    """(f) As (c), while another hand-back's job of the task is not delivered: the new job waits (`_one_job`), and
    the second place is not kept without it (`_followed`); once that job is delivered, (c)."""
    repo = _repo(run.ops)
    _read(run.ops, repo)
    run.rotated()
    _take_part(run.ops, run.task, run.session, "pushed", ELSEWHERE, tag=OTHER)
    run.sweep()
    run.pushed(1)
    run.pushed(2)
    run.sweep()
    others = _driver(run.ops, run.task)[store.OTHERS]
    assert {KEY, SECOND}.isdisjoint(others)  # neither place is kept without the job
    run.delivered()
    run.sweep()
    run.kept("not_tied")
    run.delivered()
    run.sweep()
    return ["not_named", "not_tied"], "not_tied"


ORDERINGS: dict[str, Callable[[Places], tuple[list[str], str]]] = {
    "a_after_kept_by_name": _after_kept_by_name,
    "b_named_with_a_second_place": _named_with_a_second_place,
    "c_two_new_places": _two_new_places,
    "d_named_then_a_second_place": partial(_named_with_a_second_place, between=True),
    "e_renamed": _renamed,
    "f_behind_another_job": _behind_another_job,
}
"""Every order in which the places of one pull request come (two key epochs of the workgroup, so two places): each
returns the reasons of the task's hand-backs in their order and the pull request's."""


@pytest.mark.parametrize("ordering", ORDERINGS)
def test_one_pull_request_gets_one_hand_back_in_every_order_of_its_places(
    ops: Ops, core_org: CoreOrg, ordering: str
) -> None:
    """Rounds 8 and 9 of #2144 (Reviews at 80c79ca and d6c05e3): over all passes the pull request gets exactly one
    `hand_back` job, its other place is kept with that job's reason and without a job, and no reason row of
    `handed_back` is a false one (`_WHY` leaves a handed-back pull request out, which read `not_tied`)."""
    core_org(ops.scene.org)
    task, session = _on(ops)
    assert ops.desk.prompt(ops.scene.writer, task).status_code == 200
    run = Places(ops, task, session, _now(ops))
    reasons, reason = ORDERINGS[ordering](run)
    run.kept(reason)
    rows = [row[3] for row in audit_rows(ops.desk, "task.mode_driver") if row[3]["step"] == "handed_back"]
    # one job row per hand-back (the pull request's one among them), and its reason row after it; a delivery report's
    # row (`store.delivered`) names neither
    assert [row["job"] for row in rows if "job" in row and "reason" not in row] == ["hand_back"] * len(reasons)
    assert [row["reason"] for row in rows if "job" not in row and "reason" in row] == reasons


def _title(ops: Ops, task: str, repo: str) -> None:
    """The task's title link to the pull request, written as the reader's writer writes it
    (`pulls.tasks.link_title`)."""
    with transaction(ops.hub.pool) as connection:
        linked = tasks.link_title(
            connection,
            org_id=UUID(ops.desk.org),
            pull=(UUID(repo), NUMBER),
            title=f"{task[:8]} - Change",
            now=_now(ops),
        )
    assert linked == UUID(task)


def test_an_unnamed_place_waits_while_the_machine_drives_a_pull_request_no_place_names(
    ops: Ops, core_org: CoreOrg
) -> None:
    """Round 3 of #2144 (R1-2): the task names a read pull request of a coordinated repository in its title, which has
    no involvement row, and takes part in a place only through a person's row (no row names it in the clear): the place
    may be that pull request, so it gets no hand-back while the machine drives it; once no such pull request is left,
    it gets one with the reason `not_named`."""
    core_org(ops.scene.org)
    task, session = _on(ops)
    repo = _repo(ops)
    _read(ops, repo)
    _title(ops, task, repo)
    _take_part(ops, task, session, "asked", PULL)
    _session(ops, session, "idle")
    now = _now(ops)
    _sweep(ops, now)
    [job] = _jobs(ops)
    assert job["text"].startswith(f"Platform job review_1 of the working mode coordinator for pull request {CORE}#")
    assert _post(ops, job["id"], session).status_code == 200
    _turn(ops, session)
    _sweep(ops, now + timedelta(minutes=1))
    assert _hand_backs(ops) == []
    assert store.HANDED not in str(_driver(ops, task))
    ops.desk.execute("UPDATE hub.core_pull SET state = 'closed' WHERE repo_id = %s", repo)
    _sweep(ops, now + timedelta(minutes=2))
    [back] = _hand_backs(ops)
    assert f"(not_named: {texts.HAND_BACK_REASON['not_named']})" in back["text"]


def test_a_row_that_names_an_unnamed_hand_back_keeps_its_pull_request_from_the_machine_at_once(
    ops: Ops, core_org: CoreOrg
) -> None:
    """Round 3 of #2144 (R2-3): after a `not_named` hand-back, a device's row names a read pull request of a coordinated
    repository; before the next pass names it on the kept state, its place alone makes it handed back
    (`store.handed_back`), so the pass that reads `_PULL` first gives it no job, also once a title link of the task
    names it."""
    core_org(ops.scene.org)
    task, session = _on(ops)
    repo = _repo(ops)
    _read(ops, repo)
    _take_part(ops, task, session, "asked", PULL)
    _session(ops, session, "idle")
    now = _now(ops)
    _sweep(ops, now)
    [job] = _hand_backs(ops)
    assert "(not_named: " in job["text"]
    assert _post(ops, job["id"], session).status_code == 200
    _turn(ops, session)
    _take_part(ops, task, session, "pushed", PULL)
    assert _driver(ops, task)[store.OTHERS][KEY]["repo"] is None
    assert _handed_back(ops, task, repo)  # by its place alone
    _title(ops, task, repo)
    _sweep(ops, now + timedelta(minutes=1))
    assert _jobs(ops) == []
    state = _driver(ops, task)
    assert state["order"] is None
    kept = state[store.OTHERS][KEY]
    assert (kept["repo"], kept["number"]) == (CORE, NUMBER)


def test_a_hand_back_whose_delivered_turn_may_still_run_holds_after_its_pull_request_drops_out(
    ops: Ops, core_org: CoreOrg
) -> None:
    """Defect E of #2144: the link of a handed-back pull request gets an outcome while its delivered job's turn may
    still run; the hand-back is kept and holds the task's next job (another place's hand-back) until that turn can no
    longer run (`rules.DELIVERY_BOUND` without a `working`), then it drops out and the next one comes."""
    core_org(ops.scene.org)
    task, session = _on(ops)
    _take_part(ops, task, session, "created", ELSEWHERE)
    _take_part(ops, task, session, "pushed", {**ELSEWHERE, "number": 8}, tag=OTHER)
    _session(ops, session, "idle")
    now = _now(ops)
    _sweep(ops, now)
    [job] = _hand_backs(ops)
    assert list(_driver(ops, task)[store.OTHERS]) == [KEY]  # a hand-back waits for the task's other jobs
    assert _post(ops, job["id"], session).status_code == 200
    ops.desk.execute(
        "UPDATE hub.pr_link SET outcome = 'merged', outcome_at = now(), outcome_seen_at = now() WHERE tag = %s", TAG
    )
    _sweep(ops, now + timedelta(minutes=1))
    assert list(_driver(ops, task)[store.OTHERS]) == [KEY]
    assert _hand_backs(ops) == []
    _sweep(ops, now + rules.DELIVERY_BOUND + timedelta(minutes=2))
    assert list(_driver(ops, task)[store.OTHERS]) == [store.hand_key(1, OTHER)]
    assert len(_hand_backs(ops)) == 1


def test_the_supervision_decides_only_the_handed_back_pull_requests_of_a_task_in_the_mode() -> None:
    """`rules.case`: the mode runs every pull request of the task but those it handed back, which the supervision
    decides as a normal task's; without one the task stays resolved, as before the hand-back."""
    at = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
    handed = rules.Pull(UUID(int=1), CORE, NUMBER, HEAD, None, None, handed=True)
    driven = rules.Pull(UUID(int=2), CORE, NUMBER + 1, HEAD, None, None)
    found = rules.Facts(
        task_open=True,
        coordinator=True,
        session_id=UUID(int=3),
        session_state="idle",
        person_at=at,
        turn_ended_at=at + timedelta(minutes=1),
        stopped=False,
        interrupted=False,
        attention=next(iter(rules.QUIET)),
        running=False,
        pulls=(handed, driven),
        unread=False,
    )
    later = at + timedelta(hours=1)
    assert rules.case(found, later) == rules.Case(rules.key_of([handed]), (handed,))
    assert rules.case(replace(found, pulls=(driven,)), later) == rules.RESOLVED
    assert rules.case(replace(found, coordinator=False), later) == rules.Case(
        rules.key_of([handed, driven]), (handed, driven)
    )


def test_the_hand_back_text_names_the_pull_request_as_far_as_the_hub_can() -> None:
    order = machine.Order(
        id=UUID(int=7),
        kind=machine.HAND_BACK,
        head="",
        at=datetime(2026, 12, 22, 12, 0, tzinfo=UTC),
        reason="not_core",
        involved=(("0193002d-0000-7000-8000-000000000042", "pushed"),),
    )
    unnamed = texts.text(order, None, None)
    assert unnamed.splitlines()[0] == (
        "Platform job hand_back of the working mode coordinator for the pull request this task took part in through"
        " 0193002d-0000-7000-8000-000000000042 (pushed) (the ID of an operation, or of a person's request for the role"
        f" asked) (job {order.id}):"
    )
    assert machine.Order.of(order.json()) == order
    named = texts.text(order, CORE, NUMBER).splitlines()
    assert (
        named[0]
        == f"Platform job hand_back of the working mode coordinator for pull request {CORE}#{NUMBER} (job {order.id}):"
    )
    assert named[1:] == [
        texts.HAND_BACK_STEPS[0].format(reason="not_core", why=texts.HAND_BACK_REASON["not_core"]),
        *texts.HAND_BACK_STEPS[1:],
        texts.HAND_BACK_END,
    ]


@pytest.mark.parametrize("outside", [False, True])
def test_the_hand_back_asks_for_the_records_only_while_the_hub_keeps_pull_requests_outside(outside: bool) -> None:
    """While `agent_hub.records.outside.on` holds, the process step asks for no review comment, Ready or merge outside
    the core repositories (`texts.HAND_BACK_STEP_OUTSIDE`, #2434) and the step of the records follows it
    (`texts.HAND_BACK_OUTSIDE`: `not_core` stays a comment, after `head_not_seen` the same verdict again once the pull
    request was read again, ADR-4405, the merge a person's); with the switch off its text is that of before, word for
    word."""
    order = machine.Order(
        id=UUID(int=8),
        kind=machine.HAND_BACK,
        head="",
        at=datetime(2026, 12, 24, 12, 0, tzinfo=UTC),
        reason="not_tied",
        involved=(("0193002d-0000-7000-8000-000000000043", "created"),),
    )
    lines = texts.text(order, None, None, outside=outside).splitlines()
    before = texts.text(order, None, None).splitlines()
    if not outside:
        assert lines == before
        return
    assert lines[:2] == before[:2]
    assert lines[2:4] == [texts.HAND_BACK_STEP_OUTSIDE, texts.HAND_BACK_OUTSIDE]
    assert lines[4:] == before[3:]
    assert "step 2a holds instead, without a review comment, Ready or merge of yours" in lines[2]
    for said in (
        "review_record not_core",
        "give the same verdict again",
        "Ready and the merge are refused to you there",
    ):
        assert said in lines[3], said


HAND_BACK_STEP_OUTSIDE_BEFORE = (
    "2. Run its process yourself, as without the working mode coordinator: the repository's rules (CONTRIBUTING.md,"
    " the documents it names and the files in rules/ that apply to the change), Review 1 until it finds no defect, the"
    " light checks, the heavy runs the change touches with their rows and Review 2; where its repository is a listed"
    " one, also the comment of Review 1, Ready and the merge only where your task's instructions ask for it; where the"
    " organization does not list its repository at all, step 2a holds instead, without a review comment, Ready or merge"
    " of yours."
)
HAND_BACK_OUTSIDE_BEFORE = (
    "2a. Where its repository is one the organization does not list at all, its reviews are records only: give Review 1"
    " and Review 2 as review.verdict with record at exactly the head and post no review comment; the repository's"
    " workflows run on their own triggers, Ready and the merge are refused to you there, so request neither: once"
    " both records of the head exist without a merge blocker, say in your answer that you did neither."
    " Where the platform answers review_record not_core - it keeps no row of the pull request -, the review stays a"
    " comment. After other_task only a record of the task it names or of an admin's task counts, and no comment takes"
    " its place."
    " Where it refuses review_record=head_not_seen, it does not know the head you reviewed and stored nothing: read the"
    " pull request again with github.get_pull_request, at least five minutes after its last push through the platform,"
    " and give the same verdict again when GitHub still shows that head; it is decided anew. Where it refuses"
    " review_record=stale_head, read the pull request as well and review the head it names, or give the verdict again"
    " when that is the head you reviewed. No comment takes the place of the record after either."
)
"""Steps 2 and 2a of a hand-back outside the core repositories before the switch `pull_records_outside_hub`, which
hand nothing to a person (ADR-2911): with that switch off the hand-back stays exactly these; who gives a counting record
after `other_task` is ADR-4405's."""


@pytest.mark.parametrize(
    ("outside", "acting"),
    [(False, False), (False, True), (True, False), (True, True)],
    ids=["off", "hub-alone", "outside", "outside-and-hub"],
)
def test_the_hand_back_names_the_hub_s_own_ready_and_merge_only_while_it_acts_outside(
    outside: bool, acting: bool
) -> None:
    """Switch `pull_records_outside_hub` (`agent_hub.records.outside_read.acting`): while the hub also acts outside the
    core repositories, steps 2 and 2a name its own light checks, Ready and merge there and ask no person for them,
    except after `not_coordinated` or `no_checks` (`texts.HAND_BACK_OUTSIDE_HUB`); with it off the text is that of
    before, byte for byte, and without the records outside the core it changes nothing."""
    order = machine.Order(
        id=UUID(int=9),
        kind=machine.HAND_BACK,
        head="",
        at=datetime(2026, 12, 24, 12, 0, tzinfo=UTC),
        reason="not_core",
        involved=(("0193002d-0000-7000-8000-000000000043", "created"),),
    )
    # `acting`, not `hub`: a parameter of that name would replace the module's fixture `hub`
    lines = texts.text(order, None, None, outside=outside, hub=acting).splitlines()
    before = texts.text(order, None, None, outside=outside).splitlines()
    if not (outside and acting):
        assert lines == before
        if outside:
            assert before[2:4] == [HAND_BACK_STEP_OUTSIDE_BEFORE, HAND_BACK_OUTSIDE_BEFORE]
        return
    assert lines[:2] == before[:2]
    assert lines[2:4] == [texts.HAND_BACK_STEP_OUTSIDE_HUB, texts.HAND_BACK_OUTSIDE_HUB]
    assert lines[4:] == before[4:]
    assert "step 2a holds instead, without a review comment or merge of yours." in lines[2]
    for said in (
        "the light workflows the repository's trusted .github/pr-guard.json names",
        "it dispatches nothing for a head branch in a fork, without such workflows or where the platform runs the light"
        " checks itself",
        "request github.update_pull_request with draft false and the hub marks it ready itself",
        "after guard_sets_ready ask no more, the repository's A38 guard sets Ready itself",
        "after hub_writer_unavailable say in your answer that the hub could not mark it ready",
        "Request no github.merge there: the hub may ask its merge executor for the merge itself, but only while that"
        " executor runs",
        "develop where it lists none or the repository has no such file",
        "never into a release base - a base main, master or staging always stays with a person -",
        "only for a head the auto-merge rules let it merge without a person",
        "a repository with a trusted .github/pr-guard.json waits for its guard's status",
        "In a repository without that file the review records stand in for the guard, so the hub merges there into"
        " develop",
        "a file that exists but cannot be read or judged holds the head for a person",
        "Unless the hub merges by itself (hub_self_merge) it holds every head in no class for a person",
        "a head is in a class without a person only where a tests or markdown class of the default branch's"
        " .github/auto-merge.json takes every changed path",
        "a declared class (bugfix, feature_off) is never confirmed outside the core repositories",
        "Ready does not wait for any of this, also not in a release base.",
        "No answer tells a session that the hub holds a merge, so say in your answer that you did not merge it when"
        " the base is not such a base",
        "still reads the pull request open an hour after it is ready with green checks",
        "the hub builds the facts of at most 30 such pull requests an hour",
        "Only where Ready is refused with ready_rule=not_coordinated, ready_rule=no_checks or ready_rule=draft_hold",
        "it stays a draft: say so in your answer with the refusal, and ask nobody",
        "review_record not_core",
        "give the same verdict again",
    ):
        assert said in lines[3], said
    assert "Ready and the merge are refused to you there" not in lines[3]
    assert "a person marks it ready (ask" not in lines[3]
