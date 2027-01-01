"""U-HUB-coordinator: a finished pull request never rests (ADR-3371), through the pass of the job `coordinator.sweep` on
the hub's own rows, against a real PostgreSQL. Red on the old state: the step `done` waited `ready_pending` or
`merge_pending` without an end, whatever held the pull request."""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.coordinator import failing, finish, machine, store, texts
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.pool import transaction
from agent_hub.merging import policy
from agent_hub.records import hub_records
from tests.platform.hub.automerge.support import SEALED, by_admin, creation
from tests.platform.hub.automerge.test_decision import PASSING
from tests.platform.hub.coordinator.test_coordinator import (
    HEAD,
    NUMBER,
    REPO,
    _another,
    _checks,
    _driver,
    _jobs,
    _now,
    _on,
    _post,
    _pull,
    _review,
    _second_repo,
    _session,
    _set,
    _state,
    _sweep,
    _turn,
)
from tests.platform.hub.coordinator.test_failing import NEWER, OLDER_KEY, _counts, _unreadable
from tests.platform.hub.operations.support import Ops

MINUTE = timedelta(minutes=1)
TAG = "B" * 42 + "A"
KEPT = {name: value for name, value in PASSING.items() if name not in ("head_key", "facts_key", "criteria")}
"""The facts of a head on which every condition holds, as a build of the hub keeps them."""


pytestmark = pytest.mark.usefixtures("leads")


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


def link(ops: Ops, task: str, session: str, repo: str, tag: str = TAG) -> None:
    """The link of the pull request as a session's push registers it (`contexts.involvement.register`)."""
    ident = str(uuid7())
    ops.desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        " VALUES (%s, 1, %s, %s, %s, now())",
        *(ops.desk.wg, tag, task, session),
    )
    ops.desk.execute(
        "INSERT INTO hub.pr_involvement (id, wg_id, epoch, tag, task_id, session_id, role, sealed, at, created_at)"
        " VALUES (%s, %s, 1, %s, %s, %s, 'pushed', %s, now(), now())",
        *(ident, ops.desk.wg, tag, task, session, SEALED),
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


@pytest.mark.parametrize(("setting", "asked"), [("off", {}), ("on", {"github_approvals": 1})], ids=["off", "approval"])
def test_a_link_known_by_its_watch_row_alone_counts_for_the_hold(ops: Ops, setting: str, asked: dict[str, Any]) -> None:
    """Review 2 of #5264: no involvement row ties the link, only its watch row and the work of its task
    (`merging.requests.settings_of`); its `off` and its conditions are a person's all the same."""
    task, session, repo = finished(ops)
    ops.desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, created_at)"
        " VALUES (%s, 1, %s, %s, %s, now())",
        *(ops.desk.wg, TAG, task, session),
    )
    ops.desk.execute(
        "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
        " VALUES (%s, 1, %s, %s, %s, %s, now())",
        *(ops.desk.wg, TAG, setting, Jsonb(asked), ops.scene.writer.id),
    )
    assert _sweep(ops, _now(ops)) == 0
    assert _state(ops, task).wait_reason == "merge_pending"
    ops.desk.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at, repo_id, number)"
        " VALUES (%s, 1, %s, 'clean', now(), now(), %s, %s)",
        *(ops.desk.wg, TAG, repo, NUMBER),
    )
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


@pytest.mark.parametrize("draft", [True, False], ids=["draft", "ready"])
def test_files_the_hub_does_not_know_are_its_own_wait_and_then_a_job(ops: Ops, draft: bool) -> None:
    """Red on the old state: the wait `person_merge` without an end, though no person ends it: the hub reads the files
    again, and the task splits a list GitHub never gives whole."""
    now = _now(ops)
    task, _session_id, _repo = finished(ops, draft=draft, rules_files=None, protected=True)
    assert _sweep(ops, now) == 0
    assert _state(ops, task).wait_reason == ("ready_pending" if draft else "merge_pending")
    assert _sweep(ops, now + 61 * MINUTE) == 1
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.reason) == ("ask", "not_merged")
    assert "3,000 changed files or more" in texts.text(order, REPO, NUMBER)


def test_a_persons_hold_behind_unknown_files_is_still_the_persons(ops: Ops) -> None:
    task, _session_id, _repo = finished(ops, admin=False, rules_files=None, protected=True)
    _stays(ops, task, "person_merge")


def test_a_merge_order_of_a_person_makes_the_merge_the_hubs_own(ops: Ops) -> None:
    task, session, repo = finished(ops, admin=False)
    link(ops, task, session, repo)
    ordered(ops, task)
    _sweep(ops, _now(ops))
    assert _state(ops, task).wait_reason == "merge_pending"


ATTEMPT = str(uuid7())
"""An attempt of the link `TAG`, whose merge request has the key `auto-<attempt>`."""


def request(ops: Ops, state: str, reason: str | None, at: datetime, origin: str = "auto_merge") -> None:
    """The merge request of the hub for the finished head (`ATTEMPT`) in `state`, created - and ended, where it is - at
    `at`."""
    ops.desk.execute(
        "INSERT INTO hub.merge_request (id, org_id, wg_id, repo, number, base, head_sha, actor_kind, origin,"
        " idempotency_key, state, reason, created_at, updated_at, ended_at) VALUES (%s, %s, %s, %s, %s, 'develop', %s,"
        " 'hub', %s, %s, %s, %s, %s, %s, %s)",
        *(str(uuid7()), ops.desk.org, ops.desk.wg, REPO.lower(), NUMBER, HEAD, origin, f"auto-{ATTEMPT}", state),
        *(reason, at, at, None if state == "queued" else at),
    )


def stopped(ops: Ops, head: str = HEAD) -> None:
    """The hub stopped the merge of the link `TAG` after three refusals of `head`."""
    ops.desk.execute(
        "INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, reason, refusals, updated_at, head_sha)"
        " VALUES (%s, 1, %s, 'stopped', 'stopped', 3, now(), %s)",
        *(ops.desk.wg, TAG, head),
    )


def test_a_stopped_link_is_a_job_at_once_that_names_the_refusal(ops: Ops) -> None:
    """Red on the old state: an hour without a word, then the job `not_merged`, which named no reason."""
    now = _now(ops)
    task, _session_id, _repo = linked(ops)
    request(ops, "refused", "head_checks", now)
    stopped(ops)
    assert _sweep(ops, now) == 1
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.reason, order.code) == ("ask", "merge_stopped", "head_checks")
    [job] = _jobs(ops)
    assert "ended with the reason `head_checks`" in job["text"]


@pytest.mark.parametrize("case", ["another head", "another link"])
def test_a_stop_that_does_not_end_the_merge_of_this_head_is_no_hold(ops: Ops, case: str) -> None:
    task, session, repo = linked(ops)
    stopped(ops, "e" * 40 if case == "another head" else HEAD)
    if case == "another link":
        link(ops, task, session, repo, "C" * 42 + "A")
    assert _sweep(ops, _now(ops)) == 0
    assert _state(ops, task).wait_reason == "merge_pending"


def test_a_stop_after_a_persons_cancel_is_that_persons(ops: Ops) -> None:
    task, _session_id, _repo = linked(ops)
    request(ops, "cancelled", "cancelled", _now(ops))
    stopped(ops)
    _stays(ops, task, "person_merge")


def refused(ops: Ops, facts_key: str | None) -> None:
    """The link `TAG` waits after the end of its newest attempt (`ATTEMPT`): with the key of the facts it was refused on
    (`automerge.store._against_head`), without one after a stop of the hub's own."""
    ops.desk.execute(
        "INSERT INTO hub.auto_merge_state (wg_id, epoch, tag, state, reason, facts_key, refusals, updated_at, head_sha,"
        " ordered) VALUES (%s, 1, %s, 'waiting', %s, %s, 1, now(), %s, %s)",
        *(ops.desk.wg, TAG, "refused" if facts_key else "outdated", facts_key, HEAD, ATTEMPT),
    )


def test_one_cancel_of_a_person_is_that_persons(ops: Ops) -> None:
    """Review 1 of #4711. Red before: the link of one cancel waits and is not stopped, so after an hour the job
    `not_merged` asked for a new head, whose merge the hub would order again."""
    task, _session_id, _repo = linked(ops)
    request(ops, "cancelled", "cancelled", _now(ops))
    refused(ops, "F" * 42 + "A")
    _stays(ops, task, "person_merge")


def test_a_cancel_of_the_handed_over_merge_is_a_persons(ops: Ops) -> None:
    """Review 1 of #4711. Red before: no state of the open link names the request the orchestration handed over
    (`requests.COORDINATOR`), so its cancel counted as the hub's own and the job `not_merged` came after an hour."""
    task, _session_id, _repo = linked(ops)
    request(ops, "cancelled", "cancelled", _now(ops), "coordinator")
    _stays(ops, task, "person_merge")


def test_a_cancel_of_the_hubs_own_is_no_hold(ops: Ops) -> None:
    now = store.in_ms(_now(ops))
    task, _session_id, _repo = linked(ops)
    request(ops, "cancelled", "cancelled", now)
    refused(ops, None)
    assert _sweep(ops, now) == 0
    state = _state(ops, task)
    assert (state.wait_reason, state.wait_until) == ("merge_pending", now + 60 * MINUTE)


def test_a_cancelled_merge_of_a_pull_request_without_a_link_is_the_persons(ops: Ops) -> None:
    """The hub asks nothing more for such a head (`automerge.unlinked.head_asked`)."""
    task, _session_id, _repo = finished(ops)
    request(ops, "cancelled", "cancelled", _now(ops))
    _stays(ops, task, "person_merge")


def test_a_merge_request_that_goes_on_brings_no_job(ops: Ops) -> None:
    """Red on the old state: the job `not_merged` after an hour asked for a new head while the executor waited to write
    the merge again."""
    now = store.in_ms(_now(ops))
    task, _session_id, _repo = linked(ops)
    request(ops, "queued", "unclear", now)
    _stays(ops, task, "merge_pending")
    assert _state(ops, task).wait_until == now + machine.CHECKS_WAIT


def test_the_hour_begins_again_with_the_end_of_a_merge_request(ops: Ops) -> None:
    now = store.in_ms(_now(ops))
    task, _session_id, _repo = linked(ops)
    _sweep(ops, now)
    request(ops, "failed", "unclear", now + 40 * MINUTE)
    assert _sweep(ops, now + 61 * MINUTE) == 0
    assert _state(ops, task).wait_until == now + 100 * MINUTE
    assert _sweep(ops, now + 101 * MINUTE) == 1
    order = _state(ops, task).order
    assert order is not None
    assert (order.reason, order.code) == ("not_merged", "unclear")


def test_a_merge_request_that_ended_before_the_next_pass_takes_back_the_job_as_well(ops: Ops) -> None:
    """Review 2 of #4844. Red before: no pass saw the request run, so the job was still listed."""
    now = store.in_ms(_now(ops))
    task, _session_id, _repo = linked(ops)
    _sweep(ops, now)
    assert _sweep(ops, now + 61 * MINUTE) == 1
    request(ops, "failed", "unclear", now + 62 * MINUTE)
    _sweep(ops, now + 63 * MINUTE)
    state = _state(ops, task)
    assert (state.step, state.order, state.wait_reason) == ("done", None, "merge_pending")
    assert state.wait_until == now + 122 * MINUTE
    assert _jobs(ops) == []


def test_a_merge_request_that_starts_late_takes_back_the_job_no_session_got(ops: Ops) -> None:
    """Review 2 of #4711. Red before: the job was still listed, and its session pushed a new head under the merge."""
    now = store.in_ms(_now(ops))
    task, _session_id, _repo = linked(ops)
    _sweep(ops, now)
    assert _sweep(ops, now + 61 * MINUTE) == 1
    assert len(_jobs(ops)) == 1
    request(ops, "queued", None, now + 62 * MINUTE)
    _sweep(ops, now + 62 * MINUTE)
    state = _state(ops, task)
    assert (state.step, state.order, state.wait_reason) == ("done", None, "merge_pending")
    assert state.wait_until == now + machine.CHECKS_WAIT
    assert _jobs(ops) == []


def test_stale_facts_move_the_time_a_merge_request_takes_back_the_job(ops: Ops) -> None:
    """Review of #4844. Red before: the six hours ran on while the facts were stale and the job waited."""
    now = store.in_ms(_now(ops))
    task, _session_id, repo = linked(ops)
    _sweep(ops, now)
    assert _sweep(ops, now + 61 * MINUTE) == 1
    ops.desk.execute("UPDATE hub.core_pull_facts SET built_at = %s", now - 60 * MINUTE)  # by the clock of the passes
    _sweep(ops, now + 70 * MINUTE)
    state = _state(ops, task)
    assert (state.step, state.waiting, state.stale_since) == ("asked", True, now + 70 * MINUTE)
    build(ops, repo)
    _sweep(ops, now + 100 * MINUTE)
    state = _state(ops, task)
    assert state.order is not None
    assert (state.order.hub_since, state.stale_since) == (now + 30 * MINUTE, None)
    request(ops, "queued", None, now + 101 * MINUTE)
    _sweep(ops, now + 101 * MINUTE)
    state = _state(ops, task)
    assert (state.step, state.order, state.wait_reason) == ("done", None, "merge_pending")
    assert state.wait_until == now + 30 * MINUTE + machine.CHECKS_WAIT


def test_stale_facts_use_up_nothing_of_the_hubs_hour(ops: Ops) -> None:
    """Red on the old state: the head went to `checks`, and the first fresh pass ordered `not_merged`."""
    now = _now(ops)
    task, _session_id, repo = finished(ops)
    _sweep(ops, now)
    ops.desk.execute("UPDATE hub.core_pull_facts SET built_at = %s", now - 60 * MINUTE)  # by the clock of the passes
    for later in (MINUTE, 90 * MINUTE):
        assert _sweep(ops, now + later) == 0
        state = _state(ops, task)
        assert (state.step, state.order, state.stale_since) == ("done", None, store.in_ms(now) + MINUTE)
        assert state.wait_reason not in (None, "merge_pending")
    build(ops, repo)
    assert _sweep(ops, now + 91 * MINUTE) == 0
    state = _state(ops, task)
    assert (state.step, state.wait_reason, state.hub_since) == ("done", "merge_pending", store.in_ms(now) + 90 * MINUTE)


def test_a_finished_head_gets_its_closing_record_without_a_job(ops: Ops) -> None:
    """Red on the old state: the job `closing`, a turn of the session with nothing to do."""
    now = _now(ops)
    task, _session_id, _repo = finished(ops)
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = '{}' WHERE task_id = %s", task)
    for later in (timedelta(), MINUTE):  # the second pass adds no second record
        assert _sweep(ops, now + later) == 0
        state = _state(ops, task)
        assert (state.step, state.order, state.closed_head, state.wait_reason) == ("done", None, True, "merge_pending")
        found = ops.desk.rows("SELECT head_sha, codes, task_id::text FROM hub.pull_record WHERE kind = 'closing'")
        assert found == [(HEAD, ["finished"], task)]


def _closing_records(ops: Ops) -> list[tuple[Any, ...]]:
    return list(ops.desk.rows("SELECT head_sha, codes, task_id::text FROM hub.pull_record WHERE kind = 'closing'"))


def test_a_head_is_closed_without_a_job_only_with_its_record(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """The statement of the closing record fails for the older pull request of two: it keeps its old state and counts
    the failure, the newest one gets its job in the same pass, and the next pass closes the head with one record."""
    now = _now(ops)
    task, _session_id, _repo = finished(ops)
    _another(ops, task, _second_repo(ops), NEWER, "e" * 40)
    older = machine.State(step=machine.CHECKS, repo=REPO, number=NUMBER, head=HEAD, since=now).json(now)
    ops.desk.execute(
        "UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb({store.OTHERS: {OLDER_KEY: older}}), task
    )

    def broken(connection: Any, **_values: Any) -> None:
        connection.execute("SELECT 1 / 0")

    with monkeypatch.context() as patched:
        patched.setattr(hub_records, "closing", broken)
        _sweep(ops, now)
    assert _driver(ops, task)[store.OTHERS] == {OLDER_KEY: older}  # as it was: the head is not closed
    assert _counts(ops, task) == {OLDER_KEY: (1, "DivisionByZero")}
    assert _closing_records(ops) == []
    newest = _state(ops, task)
    assert newest.order is not None
    assert (newest.number, newest.order.kind) == (NEWER, "review_1")
    for later in (MINUTE, 2 * MINUTE):  # the second of these passes adds no second record
        _sweep(ops, now + later)
        state = machine.State.of(_driver(ops, task)[store.OTHERS][OLDER_KEY])
        assert (state.step, state.order, state.closed_head) == ("done", None, True)
        assert _counts(ops, task) == {}
        assert _closing_records(ops) == [(HEAD, ["finished"], task)]


NOBODY = {"ready_hold": {"state": "none", "holder": None, "else": "none"}}
"""No account holds the draft, as a build of the hub keeps it (`hubfacts.READY_HOLD`)."""


@pytest.mark.parametrize("draft", [True, False], ids=["draft", "ready"])
def test_a_closed_head_whose_state_was_given_up_is_not_closed_again(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, draft: bool
) -> None:
    """The hub closed the head without a job, then its kept state cannot be read and is given up. A draft whose Ready is
    left to its session by then still gets its job `closing`, since the rebuilt state keeps `ready_open`; a head without
    that job asks for no second record."""
    now = _now(ops)
    held: dict[str, Any] = {**NOBODY}
    task, _session_id, repo = finished(ops, draft=draft, **held)
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = '{}' WHERE task_id = %s", task)
    _sweep(ops, now)
    state = _state(ops, task)
    assert (state.step, state.order, state.closed_head, state.ready_open) == ("done", None, True, True)
    assert _closing_records(ops) == [(HEAD, ["finished"], task)]
    broken = _unreadable(_driver(ops, task))
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(broken), task)
    build(ops, repo, draft=draft, protected=True, **held)  # only a person merges it from now on
    asked: list[int] = []
    real = hub_records.closing

    def closing(connection: Any, **values: Any) -> UUID | None:
        asked.append(values["number"])
        return real(connection, **values)

    monkeypatch.setattr(hub_records, "closing", closing)
    _sweep(ops, now + MINUTE)
    assert _counts(ops, task) == {OLDER_KEY: (1, "KeyError")}
    _sweep(ops, now + 2 * MINUTE + failing.UNREAD_WAIT)
    assert _counts(ops, task) == {}
    state = _state(ops, task)
    assert (state.closed_head, state.ready_open) == (True, not draft)
    if draft:
        assert state.order is not None
        assert (state.order.kind, state.order.recorded) == ("closing", True)
    else:
        assert (state.step, state.order, state.wait_reason) == ("done", None, "person_merge")
    assert asked == ([NUMBER] if draft else [])  # the job names the record, which the hub keeps already
    assert _closing_records(ops) == [(HEAD, ["finished"], task)]


@pytest.mark.parametrize("case", ["not_admin", "protected_path", "fork", "off", "no_account", "own draft"])
def test_a_draft_the_hub_does_not_make_ready_gets_the_closing_job(ops: Ops, case: str) -> None:
    """Review 1 of #4711. Red before: the hub's own Ready asks for what the merge needs (`conditions.ready_wanted`), the
    session's does not (`readying.refusal_of`), and without the job nobody asked for it: the draft stayed one."""
    now = _now(ops)
    changes: dict[str, Any] = {"protected": case == "protected_path", "fork": case == "fork", **NOBODY}
    if case == "own draft":
        changes |= {"draft_hold": "held", "ready_hold": {"state": "held", "holder": 5, "else": "none"}}
    task, session, repo = finished(ops, admin=case != "not_admin", draft=True, **changes)
    if case == "off":
        link(ops, task, session, repo)
        ops.desk.execute(
            "INSERT INTO hub.pr_link_auto_merge (wg_id, epoch, tag, setting, conditions, set_by, set_at)"
            " VALUES (%s, 1, %s, 'off', '{}', %s, now())",
            *(ops.desk.wg, TAG, ops.scene.writer.id),
        )
    elif case == "no_account":
        ops.desk.execute("UPDATE hub.auto_merge_release SET enabled = false")
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = '{}' WHERE task_id = %s", task)
    assert _sweep(ops, now) == 1
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.recorded) == ("closing", True)
    found = ops.desk.rows("SELECT head_sha, codes, task_id::text FROM hub.pull_record WHERE kind = 'closing'")
    assert found == [(HEAD, ["finished"], task)]
    # once per head: the merge that is left is the person's
    assert _post(ops, str(order.id), session).status_code == 200
    _turn(ops, session)
    for later in (5 * MINUTE, 180 * MINUTE):
        assert _sweep(ops, now + later) == 0
        state = _state(ops, task)
        assert (state.step, state.waiting, state.wait_reason) == ("done", False, "person_merge")


def test_a_draft_whose_requested_changes_were_made_gets_the_closing_job(ops: Ops) -> None:
    """Review 1 of #4711. Red before: the request stands until its reviewer takes it back, so the finished new head
    waited for a person and stayed a draft."""
    now = _now(ops)
    asked: dict[str, Any] = {"changes_requested": True, "changes_by": [11], **NOBODY}
    task, session, repo = finished(ops, draft=True, **asked)
    state = machine.State(step=machine.CHECKS, repo=REPO, number=NUMBER, head=HEAD, since=now, changes=(11,))
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = %s WHERE task_id = %s", Jsonb(state.json(now)), task)
    assert _sweep(ops, now) == 1
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.recorded) == ("closing", True)
    assert _post(ops, str(order.id), session).status_code == 200
    _turn(ops, session)
    assert _sweep(ops, now + 5 * MINUTE) == 0
    state = _state(ops, task)
    assert (state.step, state.waiting, state.wait_reason, state.changes) == ("done", False, "person_merge", (11,))
    # another reviewer's request is a job of its own
    build(ops, repo, draft=True, **{**asked, "changes_by": [11, 12]})
    assert _sweep(ops, now + 6 * MINUTE) == 1
    order = _state(ops, task).order
    assert order is not None
    assert (order.reason, order.requests) == ("changes_requested", (12,))


@pytest.mark.parametrize("case", ["two holds", "earlier"])
def test_a_ready_the_platform_would_refuse_is_not_asked_for(ops: Ops, case: str) -> None:
    now = _now(ops)
    if case == "two holds":
        changes: dict[str, Any] = {
            "draft_hold": "held",
            "ready_hold": {"state": "held", "holder": 5, "else": "held"},
        }
    else:
        changes = {**NOBODY, "after_pulls": [NUMBER - 1]}
    task, _session_id, repo = finished(ops, admin=False, draft=True, **changes)
    beside(ops, repo, NUMBER - 1)
    ops.desk.execute("UPDATE hub.task_mode SET driver_state = '{}' WHERE task_id = %s", task)
    assert _sweep(ops, now) == 0
    assert _state(ops, task).order is None
    if case == "earlier":  # the job comes once the earlier one is merged
        ops.desk.execute("UPDATE hub.core_pull SET state = 'merged' WHERE number = %s", NUMBER - 1)
        assert _sweep(ops, now + MINUTE) == 1
        order = _state(ops, task).order
        assert order is not None
        assert order.kind == "closing"


def beside(ops: Ops, repo: str, number: int, after: list[int] | None = None) -> None:
    """Another open pull request of the repository whose text names the numbers `after` as earlier ones."""
    ops.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, %s,"
        " 'Earlier change', 'dev-one', false, 'open', 'develop', 'earlier', %s, now(), now(), 'draft', true, false,"
        " false, now(), 'reconcile')",
        *(str(uuid7()), ops.desk.org, repo, number, "e" * 40),
    )
    ops.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, %s, %s, %s, 'develop', %s, true, now(), now())",
        *(repo, number, ops.desk.org, "e" * 40, Jsonb({"after_pulls": after or []})),
    )


@pytest.mark.parametrize(
    "others",
    [
        {NUMBER - 1: [NUMBER]},
        {NUMBER - 1: [NUMBER - 2], NUMBER - 2: [NUMBER]},
        {NUMBER - 1: [NUMBER + 1], NUMBER + 1: [NUMBER]},  # a newer one nobody leads gets no job
    ],
    ids=["two", "three", "not led"],
)
def test_a_ring_of_merge_orders_is_a_job_for_its_newest_led_one(ops: Ops, others: dict[int, list[int]]) -> None:
    """Red on the old state: every pull request of the ring waited with `earlier_open` for ever."""
    now = _now(ops)
    task, session, repo = finished(ops, after_pulls=[NUMBER - 1])
    for number, after in others.items():
        beside(ops, repo, number, after)
    assert _sweep(ops, now) == 1
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.reason) == ("ask", "merge_order_ring")
    # the session corrected its text: the hub goes on without a new head
    assert _post(ops, str(order.id), session).status_code == 200
    _turn(ops, session)
    build(ops, repo)
    _sweep(ops, now + 5 * MINUTE)
    assert _state(ops, task).wait_reason == "merge_pending"


@pytest.mark.parametrize("case", ["no_admin", "off", "no_account", "protected", "changes"])
def test_a_ring_is_corrected_whatever_else_holds_its_newest_one(ops: Ops, case: str) -> None:
    """Review 1 of #4711. Red before: the wait of the newest one was a person's, and the others waited for its text."""
    if case == "off":
        task, _session_id, repo = linked(ops, "off")
    else:
        task, _session_id, repo = finished(ops, admin=case != "no_admin")
    if case == "no_account":
        ops.desk.execute("UPDATE hub.auto_merge_release SET enabled = false")
    more: dict[str, Any] = {"protected": True} if case == "protected" else {}
    more |= {"changes_requested": True, "changes_by": [11]} if case == "changes" else {}
    build(ops, repo, after_pulls=[NUMBER - 1], **more)
    beside(ops, repo, NUMBER - 1, [NUMBER])
    assert _sweep(ops, _now(ops)) == 1
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.reason) == ("ask", "merge_order_ring")


def test_a_ring_whose_newest_one_is_led_leaves_the_others_waiting(ops: Ops) -> None:
    """Only one of them corrects its text: two at once could drop an order the changes need."""
    task, _session_id, repo = finished(ops, after_pulls=[NUMBER + 1])
    beside(ops, repo, NUMBER + 1, [NUMBER])
    leads_newer(ops, repo)
    _sweep(ops, _now(ops))
    state = _state(ops, task)
    assert (state.order, state.wait_reason) == (None, "earlier_open")


@pytest.mark.parametrize("size", [finish.RING_MAX, finish.RING_MAX + 1])
def test_a_ring_of_more_than_one_page_has_its_one_as_well(ops: Ops, size: int) -> None:
    """Review 2 of #4711. Red before with 201: the read of each of them left out the one that names it, so none saw the
    ring and none ever got the job."""
    newest = NUMBER + size - 1
    task, _session_id, repo = finished(ops, after_pulls=[NUMBER + 1])
    for number in range(NUMBER + 1, newest + 1):
        beside(ops, repo, number, [NUMBER if number == newest else number + 1])
    leads_newer(ops, repo, newest)
    with transaction(ops.hub.pool) as connection:
        found = [one for one in (NUMBER, NUMBER + 1, newest) if finish.in_ring(connection, UUID(repo), one)]
    assert found == [newest]
    # the newest one may never finish: the next one the hub leads is the one
    ops.desk.execute(NO_CHANGE, [newest])
    _sweep(ops, _now(ops))
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.reason) == ("ask", "merge_order_ring")


WIDTH = 20
"""The most numbers a text names as earlier ones (`agent_hub.automerge.holds.NUMBERS_MAX`)."""
WIDE = list(range(NUMBER + 1, NUMBER + WIDTH + 1))
"""The earlier ones the text of the finished pull request names in a wide ring (`wide_ring`)."""


def wide_ring(ops: Ops, owner: psycopg.Connection[Any], repo: str, size: int) -> None:
    """The other `size - 1` open pull requests of a ring as wide as the texts allow: each names the next
    `WIDTH` no text named yet, as the finished one does (`WIDE`), and the last ones name the finished one.
    So a page leaves many more unread numbers than it read. The `owner` connection writes them, since so many rows
    take longer than a statement of the hub may."""
    owner.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by)"
        " SELECT gen_random_uuid(), %s, %s, %s + n, 'Earlier change', 'dev-one', false, 'open', 'develop', 'earlier',"
        " %s, now(), now(), 'draft', true, false, false, now(), 'reconcile' FROM generate_series(1, %s) n",
        (ops.desk.org, repo, NUMBER, "e" * 40, size - 1),
    )
    owner.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) SELECT %s, %s + n, %s, %s, 'develop', jsonb_build_object('after_pulls', COALESCE((SELECT"
        " jsonb_agg(%s + m) FROM generate_series(%s * n + 1, least(%s * (n + 1), %s)) m),"
        " jsonb_build_array(%s::integer))), true, now(), now() FROM generate_series(1, %s) n",
        (repo, NUMBER, ops.desk.org, "e" * 40, NUMBER, WIDTH, WIDTH, size - 1, NUMBER, size - 1),
    )


class Pages:
    """The connection of a read of the ring, which keeps of every statement the length of the longest list it sent and
    how long it took."""

    def __init__(self, connection: psycopg.Connection[Any]) -> None:
        self.connection = connection
        self.sent: list[int] = []
        self.took: list[float] = []

    def execute(self, statement: str, params: dict[str, Any]) -> psycopg.Cursor[Any]:
        started = time.perf_counter()
        answer = self.connection.execute(statement, params)
        self.took.append(time.perf_counter() - started)
        self.sent.append(max(len(value) for value in params.values() if isinstance(value, list)))
        return answer


def test_the_pages_of_a_wide_ring_send_lists_as_short_as_a_page(ops: Ops, owner: psycopg.Connection[Any]) -> None:
    """Review 2 of #4844. Red before: only the rows were bounded, and each page sent every number read or left so far.
    Every open one is still found, and one that is not open ends no read."""
    size = 5 * finish.RING_MAX
    _task, _session_id, repo = finished(ops, after_pulls=WIDE)
    wide_ring(ops, owner, repo, size + 1)
    ops.desk.execute("UPDATE hub.core_pull SET state = 'merged' WHERE number = %s", NUMBER + size)
    with transaction(ops.hub.pool) as connection:
        pages = Pages(connection)
        found = finish._named_by(cast(Any, pages), UUID(repo), NUMBER)
        assert finish.in_ring(connection, UUID(repo), NUMBER)
    assert sorted(found) == list(range(NUMBER, NUMBER + size))
    assert len(pages.sent) >= 5
    assert max(pages.sent) <= finish.RING_MAX


def leads_newer(ops: Ops, repo: str, number: int = NUMBER + 1) -> None:
    """The hub leads the pull request `number` as well, by a task of its own."""
    newer, _session_id = _on(ops)
    ops.desk.execute(
        "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, source, at)"
        " VALUES (%s, %s, %s, %s, %s, 'title', now())",
        *(str(uuid7()), ops.desk.org, repo, number, newer),
    )


NO_CHANGE = "UPDATE hub.core_pull SET changed_files = 0, changed_files_head = head_sha WHERE number = ANY(%s)"
"""The reader counted no changed file of the present heads of these pull requests."""


@pytest.mark.parametrize("case", ["no change", "no change in the facts", "fork"])
def test_a_ring_whose_newest_one_may_never_finish_is_corrected_by_the_next(ops: Ops, case: str) -> None:
    """Review 1 of #4711. Red before: every other one waited for the text of a pull request that gets no job."""
    now = _now(ops)
    task, _session_id, repo = finished(ops, after_pulls=[NUMBER + 1])
    beside(ops, repo, NUMBER + 1, [NUMBER])
    leads_newer(ops, repo)
    if case == "no change":
        ops.desk.execute(NO_CHANGE, [NUMBER + 1])
    else:
        fact = Jsonb({"fork" if case == "fork" else "no_change_yet": True})
        ops.desk.execute("UPDATE hub.core_pull_facts SET facts = facts || %s WHERE number = %s", fact, NUMBER + 1)
    _sweep(ops, now)
    order = _state(ops, task).order
    assert order is not None
    assert (order.kind, order.reason) == ("ask", "merge_order_ring")


def test_of_a_ring_none_of_which_may_finish_the_newest_is_the_one(ops: Ops) -> None:
    """Every one of them names the same one, whatever the others miss: never two, and never none."""
    _task, _session_id, repo = finished(ops, after_pulls=[NUMBER + 1])
    beside(ops, repo, NUMBER + 1, [NUMBER])
    leads_newer(ops, repo)

    def corrects() -> list[int]:
        with transaction(ops.hub.pool) as connection:
            return [one for one in (NUMBER, NUMBER + 1) if finish.in_ring(connection, UUID(repo), one)]

    assert corrects() == [NUMBER + 1]
    ops.desk.execute(NO_CHANGE, [NUMBER + 1])
    assert corrects() == [NUMBER]
    ops.desk.execute(NO_CHANGE, [NUMBER, NUMBER + 1])
    assert corrects() == [NUMBER + 1]


def test_waiting_for_a_ring_is_no_part_of_it(ops: Ops) -> None:
    task, _session_id, repo = finished(ops, after_pulls=[NUMBER - 1])
    beside(ops, repo, NUMBER - 1, [NUMBER - 2])
    beside(ops, repo, NUMBER - 2, [NUMBER - 1])
    _stays(ops, task, "earlier_open")


def test_an_earlier_pull_request_is_waited_for_and_then_the_hub_goes_on(ops: Ops) -> None:
    now = _now(ops)
    task, _session_id, repo = finished(ops, after_pulls=[NUMBER - 1])
    beside(ops, repo, NUMBER - 1)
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
