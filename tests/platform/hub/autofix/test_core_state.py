"""U-HUB-autofix-core (ADR-1088 Part E): auto-fix wired to the hub's central pull request state of ADR-1137 - the
adapter `agent_hub.autofix.core_state.CoreState`, bound by default, over real rows of `hub.core_repo`,
`hub.core_branch`, `hub.core_pull`, `hub.core_pull_task` and `hub.core_pull_change` (migration
`20261214110324_core_pulls`).

End to end: a write of the central state and its change row lead to exactly one order; a push to the base changes
nothing until the central state read the merge state again; that read outdates the order. Then every mapping rule of
the adapter (ADR-1088, "Interface with the hub's central pull request state").
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest

from agent_hub.autofix import core_state, detect, jobs, store
from agent_hub.autofix import pulls as port
from agent_hub.crypto.ids import uuid7
from tests.platform.hub.autofix.test_autofix import fetch, job, later, rows
from tests.platform.hub.contexts.support import Checkpoints
from tests.platform.hub.contexts.test_pr_watch import item, report, scene

HEAD, BASE, BASE2 = "1" * 40, "a" * 40, "b" * 40


@pytest.fixture(autouse=True)
def central() -> Any:
    """ADR-1137's tables bound, as at the hub's start."""
    port.bind_default()
    yield
    port.bind_default()


class Core:
    """Rows of ADR-1137's tables for one repository of the scene's organization."""

    def __init__(
        self, checkpoints: Checkpoints, *, reader: str = "ok", full_name: str | None = "dfxswiss/agent"
    ) -> None:
        self.desk, self.org, self.now = checkpoints.outbox.desk, checkpoints.scene.org, checkpoints.outbox.hub.clock
        self.repo = uuid7()
        self.desk.execute(
            "INSERT INTO hub.core_repo (id, org_id, full_name, alias, github_id, listed_at, read_error, reader,"
            " reconcile_seconds, reader_reset_at) VALUES (%s, %s, %s, %s, 1001, %s, %s, %s, %s, %s)",
            self.repo,
            self.org,
            full_name,
            None if full_name else "core",
            self.now(),
            None if full_name else "alias_unmapped",
            reader,
            60 if reader == "ok" else None,
            self.now() if reader == "throttled" else None,
        )

    def branch(self, name: str, head: str | None) -> None:
        self.desk.execute(
            "INSERT INTO hub.core_branch (id, org_id, repo_id, name, listed_at, head_sha)"
            " VALUES (%s, %s, %s, %s, %s, %s)",
            uuid7(),
            self.org,
            self.repo,
            name,
            self.now(),
            head,
        )

    def pull(self, number: int, *, base: str = "develop", head: str = HEAD, **merge: Any) -> UUID:
        pull_id = uuid7()
        values = {"mergeable": "conflict", "mergeable_head_sha": head, "mergeable_base_sha": BASE, "current": True}
        values.update(merge)
        self.desk.execute(
            "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
            " created_at, updated_at, mergeable, mergeable_head_sha, mergeable_base_sha, mergeable_current, class,"
            " counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, %s, 'A change', 'someone', false,"
            " 'open', %s, 'feature/x', %s, %s, %s, %s, %s, %s, %s, 'conflict', true, false, false, %s, 'reconcile')",
            pull_id,
            self.org,
            self.repo,
            number,
            base,
            head,
            self.now(),
            self.now(),
            values["mergeable"],
            values["mergeable_head_sha"],
            values["mergeable_base_sha"],
            values["current"],
            self.now(),
        )
        return UUID(pull_id)

    def write(self, number: int, kind: str, to: str | None, **columns: Any) -> None:
        """The central state writes the pull request (`columns`) and its change row (`kind`, the new value)."""
        if columns:
            names = ", ".join(f"{name} = %s" for name in columns)
            self.desk.execute(
                f"UPDATE hub.core_pull SET {names}, read_at = %s WHERE repo_id = %s AND number = %s",
                *columns.values(),
                self.now(),
                self.repo,
                number,
            )
        self.desk.execute(
            "INSERT INTO hub.core_pull_change (id, org_id, repo_id, number, at, kind, to_value, cause)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, 'reconcile')",
            uuid7(),
            self.org,
            self.repo,
            number,
            self.now(),
            kind,
            to,
        )

    def task(self, number: int, task: str, role: str | None = "created", at: datetime | None = None) -> str | None:
        """A task link of the pull request (its operation's ID; None for a link by the title)."""
        operation = None if role is None else uuid7()
        self.desk.execute(
            "INSERT INTO hub.core_pull_task (id, org_id, repo_id, number, task_id, operation_id, role, source, at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            uuid7(),
            self.org,
            self.repo,
            number,
            task,
            operation,
            role,
            "title" if role is None else "operation",
            at or self.now(),
        )
        return operation

    def push(self, branch: str, head: str) -> None:
        self.desk.execute(
            "UPDATE hub.core_branch SET head_sha = %s, read_at = %s WHERE repo_id = %s AND name = %s",
            head,
            self.now(),
            self.repo,
            branch,
        )


def read(checkpoints: Checkpoints, pull_id: UUID) -> port.Pull:
    with checkpoints.outbox.hub.pool.connection() as connection:
        return core_state.CoreState().pulls(connection, [pull_id])[pull_id]


def test_a_write_of_the_central_state_orders_once_and_a_base_push_waits_for_the_re_read(
    checkpoints: Checkpoints,
) -> None:
    """Part E: the central state writes a conflict of a pull request a task created and its change row; one pass of
    the sweep makes exactly one order, which the task's device fetches with the central state's facts; another pass
    makes none. A push to the base makes the merge state not current: nothing changes. The central state's re-read
    finds it clean: the order is outdated."""
    task, session = scene(checkpoints)
    core = Core(checkpoints)
    core.branch("develop", BASE)
    pull_id = core.pull(5)
    core.task(5, task)
    core.write(5, "mergeable", "conflict")
    assert jobs.sweep(job(checkpoints)) == 1
    assert rows(checkpoints) == [("ordered", None, HEAD, BASE, task)]
    [order] = fetch(checkpoints)
    assert (order["task_id"], order["session_id"]) == (task, session)
    assert order["chat"] == {
        "repo": "dfxswiss/agent",
        "number": 5,
        "head_sha": HEAD,
        "base_ref": "develop",
        "base_sha": BASE,
    }
    later(checkpoints, 60)
    assert jobs.sweep(job(checkpoints)) == 0
    # a push to the base: the central state marks the merge state not current (ADR-1137 section 3)
    later(checkpoints, 1)
    core.push("develop", BASE2)
    core.write(5, "mergeable", None, mergeable_current=False)
    assert read(checkpoints, pull_id).consistent is False
    later(checkpoints, 60)
    assert jobs.sweep(job(checkpoints)) == 0
    assert [row[0] for row in rows(checkpoints)] == ["ordered"]
    # the re-read: clean on the new base
    later(checkpoints, 1)
    core.write(5, "mergeable", "clean", mergeable="clean", mergeable_base_sha=BASE2, mergeable_current=True)
    assert jobs.sweep(job(checkpoints)) == 1
    assert [row[0] for row in rows(checkpoints)] == ["outdated"]


def told_by_the_watch(checkpoints: Checkpoints, core: Core, number: int, session: str) -> None:
    """The device reports the conflict of its link told to `session`, and the watch row names the pull request."""
    assert report(checkpoints, item(told_session_id=session))[0] == 200
    core.desk.execute("UPDATE hub.pr_link_watch SET repo_id = %s, number = %s", core.repo, number)


@pytest.mark.parametrize("ordered", [False, True], ids=["before the order", "after the order"])
def test_a_conflict_the_watch_told_gets_no_order(checkpoints: Checkpoints, ordered: bool) -> None:
    """A notice and an order never both reach a session for one conflict: what the session was told by its device's
    watch is not ordered, and an order no device got yet ends. A clean read and then a conflict are a new one."""
    task, session = scene(checkpoints)
    core = Core(checkpoints)
    core.branch("develop", BASE)
    core.pull(5)
    core.task(5, task)
    core.write(5, "mergeable", "conflict")
    if ordered:
        assert jobs.sweep(job(checkpoints)) == 1
    told_by_the_watch(checkpoints, core, 5, session)
    assert jobs.sweep(job(checkpoints)) == int(ordered)
    for tip in "bcd":  # a push to the base changes nothing
        later(checkpoints, store.SAME_HEAD_S)
        core.push("develop", tip * 40)
        core.write(5, "mergeable", "conflict", mergeable_base_sha=tip * 40, mergeable_current=True)
        assert jobs.sweep(job(checkpoints)) == 0
    assert [row[0] for row in rows(checkpoints)] == ["outdated"] * ordered
    assert fetch(checkpoints) == []
    later(checkpoints, 1)
    core.write(5, "mergeable", "clean", mergeable="clean")
    assert report(checkpoints, item("clean"))[0] == 200
    jobs.sweep(job(checkpoints))
    later(checkpoints, 1)
    core.write(5, "mergeable", "conflict", mergeable="conflict")
    assert report(checkpoints, item())[0] == 200
    assert jobs.sweep(job(checkpoints)) == 1
    assert len(fetch(checkpoints)) == 1


def test_what_the_watch_told_of_an_earlier_head_holds_no_order_back(checkpoints: Checkpoints) -> None:
    """A push and then a conflict: until the device reports again, the watch row still says that a session was told of
    the conflict - the one of the head before. The new head gets its order at once. Red before: the order waited for
    that report."""
    task, session = scene(checkpoints)
    core = Core(checkpoints)
    core.branch("develop", BASE)
    core.pull(5)
    core.task(5, task)
    core.write(5, "mergeable", "conflict")
    told_by_the_watch(checkpoints, core, 5, session)
    core.desk.execute("UPDATE hub.pr_link_watch SET told_head = %s", HEAD)
    assert jobs.sweep(job(checkpoints)) == 0
    later(checkpoints, 1)
    moved = "2" * 40
    core.write(5, "mergeable", "conflict", head_sha=moved, mergeable_head_sha=moved)
    assert jobs.sweep(job(checkpoints)) == 1
    assert [row[2] for row in rows(checkpoints)] == [moved]


def test_a_conflict_the_guard_named_gets_no_order_beside_it(checkpoints: Checkpoints) -> None:
    """A notice of the guard of open pull requests that names the conflict stands for the order of that head; one that
    was taken back before a device took it told nobody."""
    task, session = scene(checkpoints)
    core = Core(checkpoints)
    core.branch("develop", BASE)
    core.pull(5)
    core.task(5, task)
    core.write(5, "mergeable", "conflict")
    core.desk.execute(
        "INSERT INTO hub.core_pull_order (id, org_id, repo_id, number, head_sha, task_id, kind, session_id, ordered_at,"
        " next_step) VALUES (%s, %s, %s, 5, %s, %s, 'notice', %s, %s, 'conflict')",
        uuid7(),
        core.org,
        core.repo,
        HEAD,
        task,
        session,
        core.now(),
    )
    assert jobs.sweep(job(checkpoints)) == 0
    core.desk.execute("UPDATE hub.core_pull_order SET retired_at = %s", core.now())
    assert jobs.sweep(job(checkpoints)) == 1
    assert [row[0] for row in rows(checkpoints)] == ["ordered"]


def test_a_conflict_is_ordered_at_the_tip_github_s_recorded_base_does_not_follow(checkpoints: Checkpoints) -> None:
    """#4601: GitHub leaves `baseRefOid` of an open pull request at the commit the base had at its last change, so
    after the first push to `develop` it differs from the tip for good. The order names the tip the conflict stands
    against. Before, the recorded base had to equal it, and such a conflict was never ordered."""
    task, _session = scene(checkpoints)
    core = Core(checkpoints)
    core.branch("develop", BASE2)
    core.pull(5)
    core.task(5, task)
    core.write(5, "mergeable", "conflict")
    assert jobs.sweep(job(checkpoints)) == 1
    assert rows(checkpoints) == [("ordered", None, HEAD, BASE2, task)]
    [order] = fetch(checkpoints)
    assert order["chat"]["base_sha"] == BASE2


def test_the_change_feed_signals_a_pull_request_once_per_change(checkpoints: Checkpoints) -> None:
    """I-4: a pull request the feed names after its last decision is decided (its `decided_at` moves), and not again
    until a newer change; one with no task link is decided and ordered nothing."""
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    core = Core(checkpoints)
    core.branch("develop", BASE)
    pull_id = core.pull(6, mergeable="clean")
    core.write(6, "opened", None)
    with hub.pool.connection() as connection:
        assert detect._signalled(connection, core_state.CoreState(), hub.clock()) == [pull_id]
    jobs.sweep(job(checkpoints))
    [(decided,)] = desk.rows("SELECT decided_at FROM hub.pr_fix_state WHERE pull_id = %s", pull_id)
    with hub.pool.connection() as connection:
        assert detect._signalled(connection, core_state.CoreState(), hub.clock()) == []
    later(checkpoints, 1)
    core.write(6, "head", HEAD)
    with hub.pool.connection() as connection:
        assert detect._signalled(connection, core_state.CoreState(), hub.clock()) == [pull_id]
    assert decided is not None
    assert rows(checkpoints) == []


def test_the_adapter_maps_the_central_state(checkpoints: Checkpoints) -> None:
    """I-1, I-2, I-7: the fields of a pull request; `mergeable` is known only while current, for the current head and
    for commits of 40 characters; the base tip is the listed branch's head, else the current base; `live` needs a
    listed, readable repository whose reader is `ok`; the workgroup is that of the newest task link."""
    task, _session = scene(checkpoints)
    core = Core(checkpoints)
    core.branch("develop", BASE)
    listed = core.pull(1)
    pull = read(checkpoints, listed)
    assert (pull.repo, pull.repo_id, pull.number, pull.head_ref, pull.base_ref) == (
        "dfxswiss/agent",
        1001,
        1,
        "feature/x",
        "develop",
    )
    assert (pull.mergeable, pull.base_sha, pull.base_tip, pull.live, pull.consistent) == (
        "conflict",
        BASE,
        BASE,
        True,
        True,
    )
    assert (pull.wg_id, pull.head_is_fork, pull.head_owner_id) == (None, False, None)
    core.task(1, task)
    assert read(checkpoints, listed).wg_id == UUID(str(checkpoints.outbox.desk.wg))
    # not current, another head, a commit of 64 characters, never computed: unknown
    assert read(checkpoints, core.pull(2, current=False)).mergeable == "unknown"
    assert read(checkpoints, core.pull(3, mergeable_head_sha="9" * 40)).mergeable == "unknown"
    assert read(checkpoints, core.pull(4, head="c" * 64, mergeable_head_sha="c" * 64)).mergeable == "unknown"
    never = read(
        checkpoints, core.pull(7, mergeable=None, mergeable_head_sha=None, mergeable_base_sha=None, current=False)
    )
    assert (never.mergeable, never.base_sha, never.base_tip) == ("unknown", "", BASE)
    # a base branch the hub lists not: the current base is its tip; a listed branch not read yet likewise
    assert read(checkpoints, core.pull(8, base="release")).base_tip == BASE
    core.branch("staging", None)
    assert read(checkpoints, core.pull(9, base="staging")).base_tip == BASE
    assert read(checkpoints, core.pull(10, base="release", current=False)).base_tip is None
    # a listed branch that moved on, as a push writes both (`handoff._push`, `store.write_branch`): not consistent
    core.push("develop", BASE2)
    core.write(1, "mergeable", None, mergeable_current=False)
    assert read(checkpoints, listed).consistent is False
    # GitHub answered anew, but its recorded base does not follow the branch (#4579, #4601): the state is current, so it
    # holds for the listed tip. Before, the pull request was never consistent again and auto-fix ordered nothing
    core.write(1, "mergeable", "conflict", mergeable_current=True)
    pull = read(checkpoints, listed)
    assert (pull.mergeable, pull.base_sha, pull.base_tip, pull.consistent) == ("conflict", BASE2, BASE2, True)
    # an order names the listed tip, so one of 64 characters is unknown whatever GitHub recorded
    core.push("develop", "d" * 64)
    assert read(checkpoints, listed).mergeable == "unknown"
    # repositories that are not live
    for options in (
        {"reader": "throttled", "full_name": "dfxswiss/one"},
        {"reader": "not_configured", "full_name": "dfxswiss/two"},
        {"full_name": None},
    ):
        other = Core(checkpoints, **options)
        assert read(checkpoints, other.pull(1)).live is False
    # a repository the hub reads only for the overview of ADR-1516 is not live for automatic conflict resolution
    overview_only = Core(checkpoints, full_name="dfxswiss/overview-only")
    overview_pull = overview_only.pull(1)
    assert read(checkpoints, overview_pull).live is True
    checkpoints.outbox.desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", overview_only.repo)
    assert read(checkpoints, overview_pull).live is False


def test_the_adapter_reads_the_task_links_the_feed_and_the_conflicts(checkpoints: Checkpoints) -> None:
    """I-3, I-4, I-5: `tasks_of` the rows of `core_pull_task`, newest first; `changed` the pull requests of the feed's
    kinds since a time; `conflicting` the open, current conflicts; `find` a pull request of the organization by
    repository and number (of a repository listed twice the listed row); no App installation is known (inert, I-6)."""
    hub = checkpoints.outbox.hub
    task, _session = scene(checkpoints)
    core = Core(checkpoints)
    core.branch("develop", BASE)
    first = core.pull(1)
    clean = core.pull(2, mergeable="clean")
    stale = core.pull(3, current=False)
    core.task(1, task, "pushed", at=hub.clock() - timedelta(minutes=5))
    core.task(1, task, None)
    core.write(1, "ci", "success")  # a kind that does not decide
    core.write(2, "mergeable", "clean")
    state = core_state.CoreState()
    with hub.pool.connection() as connection:
        links = state.tasks_of(connection, [first, clean])
        assert [(link.role, link.source) for link in links[first]] == [(None, "title"), ("pushed", "operation")]
        assert clean not in links
        assert state.changed(connection, since=hub.clock() - timedelta(minutes=1), limit=10) == {clean: hub.clock()}
        assert {pull.id for pull in state.conflicting(connection, limit=10)} == {first}
        assert state.pulls(connection, [stale])[stale].mergeable == "unknown"
        assert state.pulls(connection, []) == {}
        assert state.installed(connection, port.APP_SLUG, [7, 8]) == {7: None, 8: None}
        org = UUID(str(checkpoints.scene.org))
        found = state.find(connection, org, [("dfxswiss/agent", 1), ("dfxswiss/agent", 9), ("other/repo", 1)])
        assert {ref: pull.id for ref, pull in found.items()} == {("dfxswiss/agent", 1): first}
        assert state.find(connection, UUID(uuid7()), [("dfxswiss/agent", 1)]) == {}
        assert state.find(connection, org, []) == {}
    # the repository unlisted and listed again: the listed row answers
    desk = checkpoints.outbox.desk
    desk.execute("UPDATE hub.core_repo SET unlisted_at = %s WHERE id = %s", hub.clock(), core.repo)
    again = Core(checkpoints)
    renewed = again.pull(1)
    with hub.pool.connection() as connection:
        assert state.find(connection, org, [("dfxswiss/agent", 1)])[("dfxswiss/agent", 1)].id == renewed


def test_the_adapter_names_the_operations_of_other_pull_requests(checkpoints: Checkpoints) -> None:
    """Section 8 (defect 1 of Review 1): `elsewhere` answers the operations a `core_pull_task` row names for another
    pull request than the order's - another number of the same repository or another repository - and neither an
    operation of the order's own pull request nor one no row names."""
    task, _session = scene(checkpoints)
    core, other = Core(checkpoints), Core(checkpoints, full_name="dfxswiss/other")
    own = core.pull(1)
    core.pull(2)
    other.pull(1)
    linked = [core.task(1, task, "pushed"), core.task(2, task, "pushed"), other.task(1, task, "pushed")]
    ids = [UUID(str(operation)) for operation in [*linked, uuid7()]]
    with checkpoints.outbox.hub.pool.connection() as connection:
        assert core_state.CoreState().elsewhere(connection, own, ids) == {ids[1], ids[2]}
        assert core_state.CoreState().elsewhere(connection, own, []) == set()


def test_no_conflict_and_no_change_starves(checkpoints: Checkpoints) -> None:
    """Defect 4 of Review 1: with more current conflicts and more signalled pull requests than one pass takes
    (`detect.SWEEP_LIMIT`), the next pass takes the ones decided longest ago (or never) first - in the database's
    order, not after a cut."""
    hub, desk = checkpoints.outbox.hub, checkpoints.outbox.desk
    core = Core(checkpoints)
    core.branch("develop", BASE)
    count = detect.SWEEP_LIMIT + 50
    for number in range(1, count + 1):
        core.pull(number)
    decided = "SELECT count(*) FROM hub.pr_fix_state"
    jobs.sweep(job(checkpoints))
    assert desk.rows(decided) == [(detect.SWEEP_LIMIT,)]
    later(checkpoints, 1)
    jobs.sweep(job(checkpoints))
    assert desk.rows(decided) == [(count,)]
    # the change feed: every pull request changed after its decision; the decided ones leave the answer
    later(checkpoints, 1)
    for number in range(1, count + 1):
        core.write(number, "head", HEAD)
    state = core_state.CoreState()
    with hub.pool.connection() as connection:
        first = state.changed(connection, since=hub.clock() - timedelta(minutes=5), limit=detect.SWEEP_LIMIT)
    assert len(first) == detect.SWEEP_LIMIT
    later(checkpoints, 1)
    jobs.sweep(job(checkpoints))
    with hub.pool.connection() as connection:
        rest = state.changed(connection, since=hub.clock() - timedelta(minutes=5), limit=detect.SWEEP_LIMIT)
    assert len(rest) == 50
    assert not set(rest) & set(first)


def test_unbound_by_default_nothing_but_the_tables_is_read(checkpoints: Checkpoints) -> None:
    """The hub binds ADR-1137's tables at its start (`pulls.bound`); without any row nothing is decided."""
    port.bind_default()
    assert isinstance(port.bound(), core_state.CoreState)
    assert jobs.sweep(job(checkpoints)) == 0
    assert store.enabled(checkpoints.outbox.hub.config.features) is True
