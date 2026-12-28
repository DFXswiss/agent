"""U-HUB-coordinator: a finished pull request never rests (ADR-3371), through the pass of the job `coordinator.sweep` on
the hub's own rows, against a real PostgreSQL. Red on the old state: the step `done` waited `ready_pending` or
`merge_pending` without an end, whatever held the pull request."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast

import pytest
from psycopg.types.json import Jsonb

from agent_hub import features
from agent_hub.coordinator import machine
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.merging import policy
from tests.platform.hub.automerge.support import SEALED, by_admin, creation
from tests.platform.hub.automerge.test_decision import PASSING
from tests.platform.hub.coordinator.test_coordinator import (
    HEAD,
    NUMBER,
    REPO,
    _checks,
    _jobs,
    _now,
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

MINUTE = timedelta(minutes=1)
TAG = "B" * 42 + "A"
KEPT = {name: value for name, value in PASSING.items() if name not in ("head_key", "facts_key", "criteria")}
"""The facts of a head on which every condition holds, as a build of the hub keeps them."""


@pytest.fixture
def switches() -> features.Switches | None:
    """Every feature on, `hub_leads_pulls` too (`tests/platform/feature_switches.py`)."""
    return None


@pytest.fixture(autouse=True)
def hands_over() -> Iterator[None]:
    """The hub hands its merges to its executor, as in production."""
    policy.set_hand_over(True)
    yield
    policy.set_hand_over(False)


def account(ops: Ops) -> None:
    """A merge account of the organization the workgroup may use, switched on, and merge constraints the executor can
    pass."""
    now, ident = _now(ops), str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,"
        " is_primary, owner_kind) VALUES (%s, %s, 'github', 1, 1, '{}', %s, %s, %s, %s, false, 'org')",
        *(ident, ops.desk.org, bytes(40), bytes(64), now, now),
    )
    ops.desk.execute(
        "INSERT INTO hub.auto_merge_release (wg_id, org_id, enabled, identity_id, set_by, set_at)"
        " VALUES (%s, %s, true, %s, %s, %s)",
        *(ops.desk.wg, ops.desk.org, ident, ops.scene.writer.id, now),
    )
    ops.desk.execute(
        "INSERT INTO hub.github_enablement (identity_id, wg_id, set_by, set_at) VALUES (%s, %s, %s, %s)",
        *(ident, ops.desk.wg, ops.scene.writer.id, now),
    )
    ops.desk.execute(
        "INSERT INTO hub.wg_merge_constraints (wg_id, org_id, scope_seq, event_id, passed_verdicts, verdict_profile,"
        " checks_green, github_approvals, separate_duties, protected_branches, published_kind, published_by,"
        " published_at) SELECT %s, %s, COALESCE(e.scope_seq, 0), e.id, 0, 'review', false, 0, false, '{}', 'user', %s,"
        " now() FROM (SELECT 1) one LEFT JOIN LATERAL (SELECT scope_seq, id FROM hub.event WHERE scope_id = %s"
        " AND kind = 'settings.workgroup' ORDER BY scope_seq DESC LIMIT 1) e ON true",
        *(ops.desk.wg, ops.desk.org, ops.scene.writer.id, ops.desk.wg),
    )


def build(ops: Ops, repo: str, **changes: Any) -> None:
    """The hub's facts of the head, `KEPT` with `changes`: fresh for the test's clock and for the database's."""
    later = max(_now(ops), datetime.now(UTC)) + timedelta(hours=3)
    _checks(ops, repo, "success", built=later, more={**KEPT, "named_checks": "none", "records_built": True, **changes})


def finished(ops: Ops, *, admin: bool = True, draft: bool = False, **changes: Any) -> tuple[str, str, str]:
    """A task whose pull request is finished - both reviews clean, every check green, the closing job done -, created by
    an admin's session unless `admin` is false: `(task, session, repo)`."""
    now = _now(ops)
    task, session = _on(ops)
    repo = _pull(ops, task, draft=draft)
    desk = cast(Any, SimpleNamespace(outbox=SimpleNamespace(desk=ops.desk)))
    by_admin(desk, task, admin=admin)
    creation(desk, repo, task, number=NUMBER)
    account(ops)
    for run in (1, 2):
        _review(ops, repo, run, "no_defect", comment=None, at=now, record=(task, session))
        _set(ops, repo, **{f"review{run}_on_head": True, f"review{run}_result": "no_defect"})
    _session(ops, session, "idle")
    build(ops, repo, draft=draft, **changes)
    state = machine.State(step=machine.DONE, repo=REPO, number=NUMBER, head=HEAD, since=now, closed_head=True)
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(state.json(now)), task)
    return task, session, repo


def link(ops: Ops, task: str, session: str, repo: str) -> None:
    """The link of the pull request as a session's push registers it (`contexts.involvement.register`)."""
    ident = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        " VALUES (%s, 1, %s, %s, %s, now())",
        *(ops.desk.wg, TAG, task, session),
    )
    ops.desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " VALUES (%s, %s, 1, %s, %s, %s, 'pushed', %s, now(), now())",
        *(ident, ops.desk.wg, TAG, task, session, SEALED),
    )
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, session_id, operation_id, role, source,"
        " at) VALUES (%s, %s, %s, %s, %s, %s, %s, 'pushed', 'operation', now())",
        *(ident, ops.desk.org, repo, NUMBER, task, session, ident),
    )


def linked(ops: Ops, *held: str, **asked: Any) -> tuple[str, str, str]:
    """A finished pull request whose link has the setting `held` (`on` without one) and the conditions `asked`."""
    task, session, repo = finished(ops)
    link(ops, task, session, repo)
    ops.desk.execute(
        "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
        " VALUES (%s, 1, %s, %s, %s, %s, now())",
        *(ops.desk.wg, TAG, *(held or ("on",)), Jsonb(asked), ops.scene.writer.id),
    )
    return task, session, repo


def freeze(ops: Ops) -> None:
    """The organization's emergency stop of every merge."""
    ops.desk.execute(
        "INSERT INTO hub.merge_freeze (org_id, frozen, set_by, set_at) VALUES (%s, true, %s, now())",
        *(ops.desk.org, ops.scene.writer.id),
    )


def ordered(ops: Ops, task: str) -> None:
    """A person's merge order that covers the pull requests of the repository into `develop`."""
    [(person,)] = ops.desk.rows("SELECT owner_id FROM hub.task WHERE id = %s", task)
    ops.desk.execute(
        "INSERT INTO hub.auto_merge_order (id, org_id, wg_id, person_id, repo, base, set_by, set_at)"
        " VALUES (%s, %s, %s, %s, %s, 'develop', %s, now())",
        *(str(uuid7()), ops.desk.org, ops.desk.wg, person, REPO, person),
    )


@pytest.mark.parametrize(
    ("reason", "draft", "changes", "admin"),
    [
        ("pr_text", True, {"wording": False}, True),
        ("pr_text", False, {"wording": False}, False),  # finished first, also when a person must merge afterwards
        ("summary_missing", True, {"summary_both": False}, True),
        ("migrations", False, {"migrations": "failure", "migration_files": True}, True),
        ("changes_requested", True, {"changes_requested": True}, True),
    ],
    ids=["text", "text of no admin", "summary", "migrations", "changes"],
)
def test_what_a_session_can_remove_is_ordered_at_once(
    ops: Ops, reason: str, draft: bool, changes: dict[str, Any], admin: bool
) -> None:
    task, _session_id, _repo = finished(ops, admin=admin, draft=draft, **changes)
    assert _sweep(ops, _now(ops)) == 1
    state = _state(ops, task)
    assert state.order is not None
    assert (state.step, state.order.kind, state.order.reason) == ("asked", "ask", reason)
    [job] = _jobs(ops)
    assert job["id"] == str(state.order.id)


def test_the_head_goes_on_once_the_session_removed_what_held_it(ops: Ops) -> None:
    now = _now(ops)
    task, session, repo = finished(ops, draft=True, wording=False)
    _sweep(ops, now)
    [job] = _jobs(ops)
    assert _post(ops, job["id"], session).status_code == 200
    _turn(ops, session)
    build(ops, repo, draft=True)
    _sweep(ops, now + 5 * MINUTE)
    state = _state(ops, task)
    assert (state.step, state.wait_reason, state.waiting) == ("done", "ready_pending", False)


@pytest.mark.parametrize("draft", [True, False], ids=["draft", "ready"])
def test_a_hub_that_does_not_go_on_brings_a_job_after_an_hour(ops: Ops, draft: bool) -> None:
    now = _now(ops)
    task, _session_id, _repo = finished(ops, draft=draft)
    _sweep(ops, now)
    assert _state(ops, task).wait_reason == ("ready_pending" if draft else "merge_pending")
    assert _sweep(ops, now + 60 * MINUTE) == 0
    assert _sweep(ops, now + 61 * MINUTE) == 1
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.reason) == ("ask", "not_merged")


def _stays(ops: Ops, task: str, reason: str) -> None:
    """The pull request waits with `reason`, without an end and without a job, since no session can do anything."""
    now = _now(ops)
    for later in (timedelta(), 61 * MINUTE, 180 * MINUTE):
        assert _sweep(ops, now + later) == 0
        state = _state(ops, task)
        assert (state.step, state.wait_reason, state.waiting) == ("done", reason, False)


@pytest.mark.parametrize("case", ["no_admin", "off", "no_account", "no_executor", "protected"])
def test_a_merge_of_a_person_is_named_as_such(ops: Ops, case: str) -> None:
    if case == "off":
        task, _session_id, _repo = linked(ops, "off")
    else:
        task, _session_id, _repo = finished(ops, admin=case != "no_admin", protected=case == "protected")
    if case == "no_account":
        ops.desk.execute("UPDATE hub.auto_merge_release SET enabled = false")
    elif case == "no_executor":
        policy.set_hand_over(False)
    _stays(ops, task, "person_merge")


@pytest.mark.parametrize("asked", [{"github_approvals": 1}, {"checks": ["Invented check"]}], ids=["approval", "check"])
def test_a_condition_a_person_set_on_the_link_is_the_persons(ops: Ops, asked: dict[str, Any]) -> None:
    """Red on the old state: the job `not_merged` after an hour, whose new head lost the approval again."""
    task, _session_id, repo = linked(ops, **asked)
    _stays(ops, task, "person_merge")
    # GitHub reports the head as not mergeable as well while only an approval is missing
    build(ops, repo, mergeable="github_approvals" not in asked)
    _stays(ops, task, "person_merge")


def test_the_quiet_time_of_a_link_brings_no_job(ops: Ops) -> None:
    """Red on the old state: after an hour the job `not_merged` asked for a new head, which starts the time again."""
    task, _session_id, repo = linked(ops, quiet_minutes=180)
    build(ops, repo, head_at=format_time(datetime.now(UTC)))
    _stays(ops, task, "merge_pending")
    assert _state(ops, task).hub_since is None
    build(ops, repo, head_at=format_time(datetime.now(UTC) - timedelta(minutes=181)))
    now = _now(ops) + 200 * MINUTE
    assert _sweep(ops, now) == 0  # its hour starts now
    assert _sweep(ops, now + 61 * MINUTE) == 1


@pytest.mark.parametrize("case", ["frozen", "unjudged", "unwritable"])
def test_what_keeps_every_merge_from_the_executor_brings_no_job(ops: Ops, case: str) -> None:
    """Red on the old state: the job `not_merged` after an hour for every finished pull request. A draft still gets its
    Ready from the hub, which waits for none of these."""
    task, _session_id, repo = finished(ops)
    if case == "frozen":
        freeze(ops)
    elif case == "unjudged":
        ops.desk.execute("UPDATE hub.wg_merge_constraints SET separate_duties = true")
    else:
        policy.set_hand_over(True, writable=frozenset)
    _stays(ops, task, "person_merge")
    build(ops, repo, draft=True)
    _set(ops, repo, draft=True)
    _sweep(ops, _now(ops) + 200 * MINUTE)
    assert _state(ops, task).wait_reason == "ready_pending"


@pytest.mark.parametrize(
    "unread",
    [{"migrations": "missing"}, {"migrations": "pending"}, {"migrations": "failure", "migrations_unread": True}],
    ids=["missing", "pending", "unread"],
)
def test_migrations_nobody_judged_are_no_defect_of_the_branch(ops: Ops, unread: dict[str, Any]) -> None:
    """Red on the old state: the job `migrations` at once, though nobody had found anything wrong with them."""
    task, _session_id, _repo = finished(ops, migration_files=True, **unread)
    assert _sweep(ops, _now(ops)) == 0
    assert _state(ops, task).wait_reason == "merge_pending"


def test_reviews_the_hub_could_not_read_are_no_request_for_changes(ops: Ops) -> None:
    """Review 2 of #3371. Red before: the job `changes_requested` at once, though nobody had requested any."""
    task, _session_id, repo = finished(ops, changes_requested=True, changes_unread=True)
    assert _sweep(ops, _now(ops)) == 0
    assert _state(ops, task).wait_reason == "merge_pending"
    build(ops, repo, changes_requested=True, changes_by=[11])
    assert _sweep(ops, _now(ops) + MINUTE) == 1
    order = _state(ops, task).order
    assert order is not None
    assert (order.reason, order.requests) == ("changes_requested", (11,))


def test_a_merge_order_of_a_person_makes_the_merge_the_hubs_own(ops: Ops) -> None:
    task, session, repo = finished(ops, admin=False)
    link(ops, task, session, repo)
    ordered(ops, task)
    _sweep(ops, _now(ops))
    assert _state(ops, task).wait_reason == "merge_pending"


def test_an_earlier_pull_request_is_waited_for_and_then_the_hub_goes_on(ops: Ops) -> None:
    now = _now(ops)
    task, _session_id, repo = finished(ops, after_pulls=[NUMBER - 1])
    ops.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, %s,"
        " 'Earlier change', 'dev-one', false, 'open', 'develop', 'earlier', %s, now(), now(), 'draft', true, false,"
        " false, now(), 'reconcile')",
        *(str(uuid7()), ops.desk.org, repo, NUMBER - 1, "e" * 40),
    )
    _sweep(ops, now)
    assert _state(ops, task).wait_reason == "earlier_open"
    ops.desk.execute("UPDATE hub.core_pull SET state = 'merged' WHERE number = %s", NUMBER - 1)
    _sweep(ops, now + 120 * MINUTE)
    assert _state(ops, task).wait_reason == "merge_pending"  # its hour starts now
    _sweep(ops, now + 181 * MINUTE)
    order = _state(ops, task).order
    assert order is not None
    assert order.reason == "not_merged"


def test_facts_that_name_no_hold_change_nothing(ops: Ops) -> None:
    """A build without a field the decision needs, and a timeline the reader has not read: no hold is made up."""
    now = _now(ops)
    task, _session_id, repo = finished(ops, draft=True, draft_hold="unavailable")
    _sweep(ops, now)
    assert _state(ops, task).wait_reason == "ready_pending"
    build(ops, repo, draft=True, draft_hold="held")
    _sweep(ops, now + MINUTE)
    assert _state(ops, task).wait_reason == "person_merge"
    for minute, name in enumerate(("wording", "head_release", "merge_methods"), start=2):
        build(ops, repo, draft=True)
        ops.desk.execute("UPDATE hub.core_pull_facts SET facts = facts - %s::text", name)
        _sweep(ops, now + minute * MINUTE)
        assert _state(ops, task).wait_reason == "ready_pending"
