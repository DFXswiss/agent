"""U-HUB-contexts (ADR-1316 D-2, contracts/changes/PR-LINK-PULLS.md): a linked pull request of a repository outside the
core list leaves the open list and every figure once it ended, also when its task was closed before - the hub keeps the
pull request a device's involvement row or a member names (`hub.pr_link_pull`), reads its state with its own
installation (`agent_hub.pulls.linked`) and settles the closed task's link on its watch row.

Red on develop: no `agent_hub.pulls.linked`, no `hub.pr_link_pull`; such a link stayed open for ever.
"""

from __future__ import annotations

import itertools
import json
import random
import re
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from agent_doubles.github import webhooks as gh
from agent_doubles.github.repos import Pull, Repo
from agent_hub import github_access
from agent_hub.contexts import jobs, linkstates, watch
from agent_hub.contexts import store as context_store
from agent_hub.crypto import context
from agent_hub.crypto.encoding import format_time
from agent_hub.db.pool import transaction
from agent_hub.dfx_app.provider import RepositoryFacts
from agent_hub.errors import HubError
from agent_hub.operations import limits
from agent_hub.pulls import handoff, linked, tasks
from agent_hub.pulls.github_app import GitHubApp, GitHubAppError, GraphQLAnswer, GraphQLIssue, RateGuard
from agent_hub.pulls.metrics import FAILURE_CODES
from agent_hub.pulls.queue import DirtyQueue
from agent_hub.sessions.effects import Effects
from agent_hub.stream import publish
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.conftest import HubDatabase, contracts_registry
from tests.platform.hub.contexts import test_pr_link_same as one_pull
from tests.platform.hub.contexts import test_pr_watch_pull as reader_side
from tests.platform.hub.contexts.support import WK, Checkpoints, error, link_pass
from tests.platform.hub.contexts.test_pr_involvement import OTHER, REPO, TAG, done, involve
from tests.platform.hub.contexts.test_pr_links import TAG as LINK_TAG
from tests.platform.hub.contexts.test_pr_watch import scene as watch_scene
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.outbox.support import Outbox
from tests.platform.hub.tasks.support import audit_rows

pytestmark = without_auto_fix

CoreOrg = Callable[[str | None], None]
NAME = REPO.lower()
"""The repository of the scene's two pull requests (544 behind `TAG`, 614 behind `OTHER`): no core repository."""
FIGURES = ("open", "conflict", "untold", "waiting", "stale")


@pytest.fixture(autouse=True)
def fresh_budget() -> Iterator[None]:
    limits.configure()
    yield
    limits.configure()


@pytest.fixture(autouse=True)
def fresh_state() -> Iterator[None]:
    linked.STATE.app, linked.STATE.scope, linked.STATE.made, linked.STATE.kept = None, None, False, (0, 0)
    linked.STATE.known, linked.STATE.untold, linked.STATE.owed = None, frozenset(), ()
    linked.STATE.doubt = frozenset()
    linked.TOLD.take()
    yield
    linked.STATE.app, linked.STATE.scope, linked.STATE.made, linked.STATE.kept = None, None, False, (0, 0)
    linked.STATE.known, linked.STATE.untold, linked.STATE.owed = None, frozenset(), ()
    linked.STATE.doubt = frozenset()
    linked.TOLD.take()


@pytest.fixture
def ops(checkpoints: Checkpoints, fleet: Fleet) -> Ops:
    return Ops(checkpoints.outbox, fleet)


@pytest.fixture
def core_org(outbox: Outbox) -> Iterator[CoreOrg]:
    state = outbox.hub.app.state
    original = state.hub

    def change(org: str | None) -> None:
        state.hub = replace(original, config=replace(original.config, core_repos_org=org))

    yield change
    state.hub = original


class GitHub:
    """The installation's read as the job sees it: `answers` per number (`(state, updated)` or None for GitHub's
    `NOT_FOUND`), or `refusal` for every query; `asked` the numbers of each query."""

    def __init__(self) -> None:
        self.guard = RateGuard()
        self.answers: dict[int, tuple[str, datetime] | None] = {}
        self.refusal: GitHubAppError | None = None
        self.raw: GraphQLAnswer | None = None
        """An answer given as it is, for an answer of another form."""
        self.asked: list[tuple[str, list[int]]] = []

    async def graphql(self, query: str, variables: dict[str, Any]) -> GraphQLAnswer:
        numbers = [int(found) for found in re.findall(r"p([0-9]+): pullRequest", query)]
        self.asked.append((f"{variables['owner']}/{variables['name']}", numbers))
        if self.refusal is not None:
            raise self.refusal
        if self.raw is not None:
            return self.raw
        found: dict[str, Any] = {}
        issues = []
        for number in numbers:
            answer = self.answers.get(number)
            if answer is None:
                found[f"p{number}"] = None
                issues.append(GraphQLIssue("NOT_FOUND", ("repository", f"p{number}")))
            else:
                found[f"p{number}"] = {"state": answer[0], "updatedAt": answer[1].isoformat()}
        return GraphQLAnswer({"rateLimit": {}, "repository": found}, tuple(issues))


def wall_of(ops: Ops) -> Callable[[], float]:
    """The wall clock of a scope that follows the test hub's clock (`Scope.answered_on`, `Scope.failed_on`)."""
    return lambda: float(ops.hub.clock().timestamp())


def scope_of(org: str, *installed: str) -> github_access.Scope:
    scope = github_access.Scope(org)
    scope.set_installed(frozenset(installed))
    return scope


def job(ops: Ops, github: GitHub | None, scope: github_access.Scope | None) -> int:
    """One pass of `pulls.linked` with the installation `github` bound to `scope`."""
    linked.STATE.app, linked.STATE.scope, linked.STATE.made = github, scope, True  # type: ignore[assignment]
    context = SimpleNamespace(pool=ops.hub.pool, clock=ops.hub.clock, config=SimpleNamespace(dfx_app=None))
    return linked.run_job(context)


def page(ops: Ops, state: str = "open") -> dict[str, Any]:
    """The first page of the workgroup's list, after a pass of the job that stores the states."""
    link_pass(ops)
    status, body = error(ops.scene.writer.browser.get(f"/v1/workgroups/{ops.scene.wg}/pr-links?state={state}"))
    assert status == 200, body
    return body


def numbers(ops: Ops, state: str) -> list[int]:
    """The numbers of the pull requests in the list of `state`."""
    return sorted({TAG: 544, OTHER: 614}[item["tag"]] for item in page(ops, state)["items"])


def going(ops: Ops) -> tuple[list[int], dict[str, int]]:
    """The numbers of the pull requests no end is known of - those of the open list and those of the unknown one, which
    the hub did not read or could not read (contracts/changes/PULLS-LINK-STATES.md) - and the open list's figures."""
    counts = page(ops)["counts"]
    return sorted(numbers(ops, "open") + numbers(ops, "unknown")), {key: counts[key] for key in FIGURES}


def shown_ended_and_not_settled(ops: Ops) -> None:
    """The close of #614 read before counts on in the lists after a failed read (PULLS-LINK-STATES.md), but no pass
    stores it on the watch row: the pull request may have been opened again."""
    for _look in range(2):
        assert going(ops)[0] == [544]
    assert ops.desk.rows("SELECT tag FROM hub.pr_link_watch WHERE state IN ('merged', 'closed')") == []


def causes(ops: Ops) -> dict[int, tuple[str | None, str | None]]:
    """Per pull request no end is known of: why its state is unknown, and the cause its row names past the bound."""
    items = page(ops)["items"] + page(ops, "unknown")["items"]
    return {
        {TAG: 544, OTHER: 614}[item["tag"]]: (
            item["state_reason"],
            None if item["untold"] is None else item["untold"]["read"]["code"],
        )
        for item in items
    }


def named(ops: Ops) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in ops.desk.rows(
            "SELECT number, source, state, read_error FROM hub.pr_link_pull ORDER BY number, source"
        )
    ]


def scene(ops: Ops, core_org: CoreOrg, *, unnamed: tuple[int, ...] = ()) -> str:
    """A task of the core organization whose session opened both pull requests (`created`, which makes the task's two
    links), each row naming its pull request in the clear but those of `unnamed` (as a row stored before this change);
    the task."""
    core_org(ops.scene.org)
    task, session = ops.session()
    for tag, number in ((TAG, 544), (OTHER, 614)):
        operation = done(ops, session, "github.create_pull_request")
        pull = {} if number in unnamed else {"pull": {"repo": REPO, "number": number}}
        assert involve(ops, session, operation, "created", tag=tag, **pull) == (200, {"replayed": False})
    return task


def close(ops: Ops, task: str) -> None:
    ops.desk.execute("UPDATE hub.task SET state = 'closed', closed_at = now() WHERE id = %s", task)


def at(ops: Ops, seconds: float = 0) -> datetime:
    now: datetime = ops.hub.clock()
    return now + timedelta(seconds=seconds)


NONE = dict.fromkeys(FIGURES, 0)


def test_a_merged_and_a_closed_pull_request_of_a_closed_task_leave_the_open_list_and_every_figure(
    ops: Ops, core_org: CoreOrg
) -> None:
    task = scene(ops, core_org)
    # the device named both pull requests of a repository outside the core list with its involvement rows
    assert named(ops) == [(544, "device", None, None), (614, "device", None, None)]
    assert going(ops)[0] == [544, 614]
    close(ops, task)
    github, scope = GitHub(), scope_of(ops.scene.org, NAME)
    github.answers = {544: ("MERGED", at(ops)), 614: ("CLOSED", at(ops))}
    assert job(ops, github, scope) == 2
    assert github.asked == [(NAME, [544, 614])]
    assert named(ops) == [(544, "device", "merged", None), (614, "device", "closed", None)]
    assert going(ops) == ([], NONE)
    # the task stays closed and no outcome is booked (ADR-1153): only the watch row holds the end
    assert ops.desk.rows("SELECT state FROM hub.task WHERE id = %s", task) == [("closed",)]
    assert ops.desk.rows("SELECT count(*) FROM hub.pr_link WHERE outcome IS NOT NULL") == [(0,)]
    # nothing is read again before it is due, a merged one never
    assert job(ops, github, scope) == 0
    assert len(github.asked) == 1


def test_a_reopened_pull_request_counts_again_and_a_merge_stays(ops: Ops, core_org: CoreOrg) -> None:
    close(ops, scene(ops, core_org))
    github, scope = GitHub(), scope_of(ops.scene.org, NAME)
    github.answers = {544: ("MERGED", at(ops)), 614: ("CLOSED", at(ops))}
    job(ops, github, scope)
    ops.hub.clock.advance(linked.RECHECK_CLOSED_S + 1)
    github.answers = {544: ("OPEN", at(ops)), 614: ("OPEN", at(ops))}
    assert job(ops, github, scope) == 1
    # only the closed one is read again; it is open again, the merged one stays merged
    assert github.asked[-1] == (NAME, [614])
    assert going(ops)[0] == [614]
    assert ops.desk.rows("SELECT state FROM hub.pr_link_watch ORDER BY state") == [("checking",), ("merged",)]
    # an older answer never sets a newer state back
    ops.hub.clock.advance(linked.RECHECK_OPEN_S + 1)
    github.answers = {614: ("CLOSED", at(ops, -3600))}
    job(ops, github, scope)
    assert going(ops)[0] == [614]


def test_a_read_error_ends_no_link(ops: Ops, core_org: CoreOrg) -> None:
    close(ops, scene(ops, core_org))
    github, scope = GitHub(), scope_of(ops.scene.org, NAME)
    github.refusal = GitHubAppError("unavailable", 502)
    assert job(ops, github, scope) == 0
    assert named(ops) == [(544, "device", None, "unavailable"), (614, "device", None, "unavailable")]
    # GitHub finds one of them and not the other: the missing one is no end either
    ops.hub.clock.advance(linked.RECHECK_OPEN_S + 1)
    github.refusal, github.answers = None, {614: ("CLOSED", at(ops))}
    assert job(ops, github, scope) == 1
    assert named(ops) == [(544, "device", None, "not_found"), (614, "device", "closed", None)]
    assert going(ops)[0] == [544]
    # a hold of the budget reads nothing and records the hold on what is due
    ops.hub.clock.advance(linked.RECHECK_OPEN_S + 1)
    github.guard.hold(at(ops, 600).timestamp())
    assert job(ops, github, scope) == 0
    assert named(ops)[0] == (544, "device", None, "rate_limited")
    assert going(ops)[0] == [544]
    assert (numbers(ops, "open"), causes(ops)[544][0]) == ([], "read_failed")  # not read, so not open either


@pytest.mark.parametrize(
    ("raised", "recorded"),
    [
        *((code, code) for code in FAILURE_CODES if code not in linked.HOLDING),
        ("something_new", "invalid_answer"),
    ],
)
def test_a_failed_read_keeps_githubs_code(ops: Ops, core_org: CoreOrg, raised: str, recorded: str) -> None:
    """Review 2 (preview) of 41613870, finding 3 (E-88: every read failure with GitHub's error): a failed query
    records the App client's code as the reader records it (`FAILURE_CODES`; another code as `invalid_answer`), never
    one code for all; the link is unknown, never ended, and its row shows that code past the bound."""
    close(ops, scene(ops, core_org))
    github = GitHub()
    github.refusal = GitHubAppError(raised, 502)
    assert job(ops, github, scope_of(ops.scene.org, NAME)) == 0
    assert named(ops) == [(544, "device", None, recorded), (614, "device", None, recorded)]
    ops.hub.clock.advance(watch.BOUND_S + 1)
    assert causes(ops) == {544: ("read_failed", recorded), 614: ("read_failed", recorded)}


def test_an_adopted_link_of_a_closed_task_stays_the_watching_devices(ops: Ops, core_org: CoreOrg) -> None:
    """Review 2 (preview) of 41613870, finding 1 (ADR-608: an open task's links are the watching device's): a closed
    task's link that an open task adopted (a working role, `watch.WATCHER`) is neither recorded without a read, nor
    read, nor settled; the other link of the closed task is."""
    close(ops, scene(ops, core_org))
    _task, session = ops.session()  # a second task, open, pushes to the pull request of `TAG`
    assert involve(ops, session, done(ops, session, "github.push"), "pushed", tag=TAG) == (200, {"replayed": False})
    # without an App the job's own due rows show `not_configured`: not the adopted one
    assert job(ops, None, scope_of(ops.scene.org, NAME)) == 0
    assert named(ops) == [(544, "device", None, None), (614, "device", None, "not_configured")]
    ops.hub.clock.advance(linked.RECHECK_OPEN_S + 1)
    github = GitHub()
    github.answers = {544: ("MERGED", at(ops)), 614: ("CLOSED", at(ops))}
    assert job(ops, github, scope_of(ops.scene.org, NAME)) == 1
    assert github.asked == [(NAME, [614])]
    assert named(ops) == [(544, "device", None, None), (614, "device", "closed", None)]
    assert ops.desk.rows("SELECT tag, state FROM hub.pr_link_watch ORDER BY tag") == [(OTHER, "closed")]
    assert going(ops)[0] == [544]
    # a stored end of the adopted link (a delivery) settles nothing either
    assert delivered(ops, 544, "merged", at(ops), at(ops)) == 1
    assert job(ops, None, None) == 0
    assert ops.desk.rows("SELECT tag, state FROM hub.pr_link_watch ORDER BY tag") == [(OTHER, "closed")]


def test_a_members_name_through_name_renames_keeps_and_is_unchanged(ops: Ops, core_org: CoreOrg) -> None:
    """`name` with `source="member"` (Review 1 of 4760e198, finding 1): a member's other number replaces a member's
    name and sets the link's watch row back to `checking`; the same name again is `unchanged`; a device's name stays
    (`kept`)."""
    close(ops, scene(ops, core_org, unnamed=(614,)))
    link, org = (UUID(ops.scene.wg), 1, OTHER), ops.scene.org
    for number in (614, 615):
        with transaction(ops.hub.pool) as connection:
            pull, by = (REPO, number), ops.scene.writer.id
            result = linked.name(connection, link=link, org_id=org, pull=pull, source="member", by=by, now=at(ops))
            assert result == "named"
        if number == 614:
            ops.desk.execute(
                "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at) VALUES (%s, 1, %s,"
                " 'closed', %s, %s)",
                ops.scene.wg,
                OTHER,
                at(ops),
                at(ops),
            )
    assert named(ops)[-1] == (615, "member", None, None)
    assert ops.desk.rows("SELECT state FROM hub.pr_link_watch WHERE tag = %s", OTHER) == [("checking",)]
    by = ops.scene.writer.id
    with transaction(ops.hub.pool) as connection:
        again = linked.name(connection, link=link, org_id=org, pull=(REPO, 615), source="member", by=by, now=at(ops))
        device = (UUID(ops.scene.wg), 1, TAG)  # named by the device (544)
        other = linked.name(connection, link=device, org_id=org, pull=(REPO, 999), source="member", by=by, now=at(ops))
    assert (again, other) == ("unchanged", "kept")
    assert named(ops) == [(544, "device", None, None), (615, "member", None, None)]


TWICE: list[tuple[int | None, tuple[int, int], dict[str, int], int, int]] = [
    # (a member's name before, the two numbers of the request, counts, the stored number, frames)
    (None, (614, 614), {"named": 1, "unchanged": 1}, 614, 0),  # the same number twice
    (614, (615, 616), {"named": 2, "unchanged": 0}, 616, 1),  # a member's name, then two other numbers
    (None, (614, 615), {"named": 2, "unchanged": 0}, 615, 1),  # a new tag, then another number
]


@pytest.mark.parametrize("case", TWICE)
def test_a_tag_twice_in_one_members_request(
    ops: Ops, core_org: CoreOrg, case: tuple[int | None, tuple[int, int], dict[str, int], int, int]
) -> None:
    """Review 1 of 4760e198, finding 1: the same tag twice in one member's request is decided item by item as `name`
    decides it (`_Plan`): the stored row is the last name, the counts and the audit rows `pr.named` follow each item,
    and a renamed link gets one frame."""
    before, numbers, counts, stored, frames = case
    close(ops, scene(ops, core_org, unnamed=(614,)))
    user, wg = UUID(ops.scene.writer.id), UUID(ops.scene.wg)
    if before is not None:
        with transaction(ops.hub.pool) as connection:
            first = [linked.Naming(1, OTHER, REPO, before)]
            assert linked.named_by_member(connection, user, wg, first, now=at(ops))["named"] == 1
    effects = Effects()
    items = [linked.Naming(1, OTHER, REPO, number) for number in numbers]
    with transaction(ops.hub.pool) as connection:
        found = linked.named_by_member(connection, user, wg, items, now=at(ops), effects=effects, online_seconds=120)
    assert found == {**counts, "kept": 0, "no_link": 0}
    assert named(ops) == [(544, "device", None, None), (stored, "member", None, None)]
    audited = len(audit_rows(ops.desk, linked.NAMED))
    assert audited == counts["named"] + (1 if before is not None else 0)
    assert [frame[1] for frame in effects.frames] == ["pr_watch"] * frames


def test_the_renames_of_one_request_read_their_watch_rows_once(
    ops: Ops, core_org: CoreOrg, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-1191 section 2: a member's request reads the `watch` of every link it renames in one read while it holds the
    audit lock and the names lock (`watch.link_frames`), and each link gets its frame with its own `watch`."""
    close(ops, scene(ops, core_org, unnamed=(544, 614)))
    user, wg = UUID(ops.scene.writer.id), UUID(ops.scene.wg)

    def request(add: int) -> Effects:
        items = [linked.Naming(1, tag, REPO, number + add) for tag, number in ((TAG, 544), (OTHER, 614))]
        effects = Effects()
        with transaction(ops.hub.pool) as connection:
            found = linked.named_by_member(connection, user, wg, items, now=at(ops), effects=effects, online_seconds=60)
        assert found == {"named": 2, "unchanged": 0, "kept": 0, "no_link": 0}
        return effects

    assert request(0).frames == []  # a first name is no rename
    ops.desk.execute(  # the watch row of one of the two links alone
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at)"
        " VALUES (%s, 1, %s, 'closed', %s, %s)",
        ops.scene.wg,
        OTHER,
        at(ops),
        at(ops),
    )
    read: list[list[tuple[int, str]]] = []
    original = watch.watches

    def counted(connection: Any, wg_id: UUID, keys: Any, **options: Any) -> Any:
        read.append(list(keys))
        return original(connection, wg_id, keys, **options)

    monkeypatch.setattr(watch, "watches", counted)
    renamed = request(1)
    assert [sorted(keys) for keys in read] == [sorted([(1, TAG), (1, OTHER)])]
    sent = {frame[2]["tag"]: frame[2] for frame in renamed.frames}
    assert (len(renamed.frames), set(sent)) == (2, {TAG, OTHER})
    assert sent[TAG]["watch"] is None
    assert sent[OTHER]["watch"]["state"] == "checking"


def test_a_repository_without_an_installation_ends_no_link(ops: Ops, core_org: CoreOrg) -> None:
    close(ops, scene(ops, core_org))
    github = GitHub()
    assert job(ops, github, scope_of(ops.scene.org, "example-org/another")) == 0
    assert github.asked == []
    assert named(ops) == [(544, "device", None, "not_installed"), (614, "device", None, "not_installed")]
    assert going(ops)[0] == [544, 614]
    assert {number: reason for number, (reason, _code) in causes(ops).items()} == {544: "not_core", 614: "not_core"}
    # without any installation the hub reads nothing at all
    ops.hub.clock.advance(linked.RECHECK_OPEN_S + 1)
    assert job(ops, None, None) == 0
    assert going(ops)[0] == [544, 614]


def test_an_open_tasks_link_stays_the_watching_devices(ops: Ops, core_org: CoreOrg) -> None:
    scene(ops, core_org)
    github = GitHub()
    github.answers = {544: ("MERGED", at(ops)), 614: ("CLOSED", at(ops))}
    assert job(ops, github, scope_of(ops.scene.org, NAME)) == 0
    assert github.asked == []
    assert going(ops)[0] == [544, 614]


def test_a_delivery_carries_the_end(ops: Ops, core_org: CoreOrg) -> None:
    close(ops, scene(ops, core_org))
    stamp = at(ops).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = {"pull_request": {"number": 544, "state": "closed", "merged": True, "updated_at": stamp}}
    orgs = [ops.scene.org]
    with transaction(ops.hub.pool) as connection:
        # a repository of another form, no pull request, no number or state, no time, no organization: nothing
        assert linked.from_delivery(connection, orgs, "no-slash", payload, at(ops)) == 0
        assert linked.from_delivery(connection, orgs, REPO, {"pull_request": None}, at(ops)) == 0
        assert linked.from_delivery(connection, [], REPO, payload, at(ops)) == 0
        for broken in ({"number": "544"}, {"state": "draft"}, {"updated_at": "yesterday"}):
            changed = {"pull_request": {**payload["pull_request"], **broken}}
            assert linked.from_delivery(connection, orgs, REPO, changed, at(ops)) == 0
        assert linked.from_delivery(connection, orgs, REPO, payload, at(ops)) == 1
        # an older delivery changes nothing
        older = {"pull_request": {**payload["pull_request"], "state": "open", "updated_at": "2020-01-01T00:00:00Z"}}
        assert linked.from_delivery(connection, orgs, REPO, older, at(ops)) == 0
    assert job(ops, None, None) == 1
    assert going(ops)[0] == [614]


@pytest.mark.parametrize("merged", [False, None, "absent"])
def test_a_closed_delivery_with_a_merge_time_is_merged(ops: Ops, core_org: CoreOrg, merged: object) -> None:
    """`from_delivery`: a closed pull request whose `merged` is not true but that carries a time-zone aware `merged_at`
    is stored `merged`, and its link leaves the open list."""
    close(ops, scene(ops, core_org))
    stamp = at(ops).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    pull: dict[str, Any] = {"number": 544, "state": "closed", "merged_at": stamp, "updated_at": stamp}
    if merged != "absent":
        pull["merged"] = merged
    with transaction(ops.hub.pool) as connection:
        assert linked.from_delivery(connection, [ops.scene.org], REPO, {"pull_request": pull}, at(ops)) == 1
    assert named(ops)[0] == (544, "device", "merged", None)
    assert job(ops, None, None) == 1
    assert going(ops)[0] == [614]


def test_a_time_without_a_utc_value_is_unreadable(ops: Ops, core_org: CoreOrg) -> None:
    """Review 1 of 2b564c22: a time at the edge of the range (`OverflowError` in UTC) is unreadable, as in
    `handoff._time`: a delivery carrying it writes nothing."""
    close(ops, scene(ops, core_org))
    edge = "0001-01-01T00:00:00+05:00"
    assert linked._time(edge) is None
    payload = {"pull_request": {"number": 544, "state": "closed", "merged": True, "updated_at": edge}}
    with transaction(ops.hub.pool) as connection:
        assert linked.from_delivery(connection, [ops.scene.org], REPO, payload, at(ops)) == 0
    assert named(ops)[0] == (544, "device", None, None)


def test_the_frames_skip_only_a_workgroup_gone_after_the_settling(ops: Ops, core_org: CoreOrg) -> None:
    """Review 1 of 2b564c22: a settled link of a workgroup removed before its frames are queued sends no frame; the
    other links' frames still go."""
    scene(ops, core_org)
    effects = Effects()
    settled = [(UUID(new_id()), 1, TAG, "merged"), (UUID(ops.scene.wg), 1, TAG, "merged")]
    with ops.hub.pool.connection() as connection:
        linked.frames(connection, settled, effects, at(ops))
    assert [frame[1] for frame in effects.frames] == ["pr_watch"]


@pytest.mark.parametrize("refusal", [GitHubAppError("forbidden", 403), GitHubAppError("not_found", 404)])
def test_a_refused_repository_records_its_code_and_ends_no_link(
    ops: Ops, core_org: CoreOrg, refusal: GitHubAppError
) -> None:
    """`read_repo`: GitHub refusing the repository records that code on every pull request of the query, in two
    passes, and never ends a link."""
    close(ops, scene(ops, core_org))
    github, scope = GitHub(), scope_of(ops.scene.org, NAME)
    github.refusal = refusal
    for _ in range(2):
        assert job(ops, github, scope) == 0
        assert named(ops) == [(544, "device", None, refusal.code), (614, "device", None, refusal.code)]
        assert going(ops)[0] == [544, 614]
        ops.hub.clock.advance(linked.RECHECK_OPEN_S + 1)
    assert len(github.asked) == 2


def test_a_devices_name_stays_the_first(ops: Ops, core_org: CoreOrg) -> None:
    """`name` with source `device`: the same pull request again is `unchanged`, another one `kept`, and the first name
    stays."""
    scene(ops, core_org)
    wg, now = UUID(ops.scene.wg), at(ops)

    def again(number: int) -> str:
        with transaction(ops.hub.pool) as connection:
            return linked.name(
                connection,
                link=(wg, 1, TAG),
                org_id=ops.scene.org,
                pull=(REPO, number),
                source="device",
                by=None,
                now=now,
            )

    assert again(544) == "unchanged"
    assert again(545) == "kept"
    assert named(ops)[0] == (544, "device", None, None)


HELD_CASES: dict[str, tuple[dict[str, Any], bool]] = {
    # the reader holds 544 current: the job leaves it (its state is the reader's `open`) and reads only 614
    "held": ({}, True),
    "overview-only": ({"coordinated": False}, True),  # ADR-1516: the reader keeps it too
    # each condition of `held.READER_HOLDS` on its own: the reader does not hold 544, the job reads it
    "unlisted": ({"unlisted_at": "now"}, False),
    "read error": ({"read_error": "forbidden"}, False),
    "read failure": ({"read_failure": "unavailable", "read_failure_at": "now"}, False),
    # `core_repo_check`: `throttled` only with `reader_reset_at`, `reconcile_seconds` only with `ok`
    "reader not ok": ({"reader": "throttled", "reader_reset_at": "now", "reconcile_seconds": None}, False),
    "another repository": ({"full_name": "example-org/another"}, False),
    "another number": ({"number": 545}, False),
}


@pytest.mark.parametrize("case", sorted(HELD_CASES))
def test_the_job_leaves_exactly_what_the_reader_holds_current(ops: Ops, core_org: CoreOrg, case: str) -> None:
    """Review of 9900bd06: the job leaves a named pull request to the reader exactly while the reader holds it current
    (`agent_hub.pulls.held.READER_HOLDS`, `_DUE_ROW`): a `hub.core_pull` row of its number in a listed repository - an
    overview-only one too - whose reader is `ok` without a read error or failure. Each case fails when its condition is
    taken out of the rule (`held` and `overview-only` when the rule is taken out of `_DUE_ROW`)."""
    close(ops, scene(ops, core_org))
    changes, holds = HELD_CASES[case]
    now = at(ops)
    repo: dict[str, Any] = {
        "full_name": NAME,
        "unlisted_at": None,
        "read_error": None,
        "read_failure": None,
        "read_failure_at": None,
        "reader": "ok",
        "reader_reset_at": None,
        "reconcile_seconds": 60,
        "coordinated": True,
        "number": 544,
    }
    repo.update({key: now if value == "now" else value for key, value in changes.items()})
    repo_id = new_id()
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, unlisted_at, reader, reader_reset_at,"
        " reconcile_seconds, read_error, read_failure, read_failure_at, coordinated)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        repo_id,
        ops.scene.org,
        repo["full_name"],
        now,
        repo["unlisted_at"],
        repo["reader"],
        repo["reader_reset_at"],
        repo["reconcile_seconds"],
        repo["read_error"],
        repo["read_failure"],
        repo["read_failure_at"],
        repo["coordinated"],
    )
    ops.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, %s,"
        " 't', 'someone', false, 'open', 'develop', 'feature', %s, %s, %s, 'waiting', true, false, false, %s, 'read')",
        new_id(),
        ops.scene.org,
        repo_id,
        repo["number"],
        "a" * 40,
        now,
        now,
        now,
    )
    github = GitHub()
    github.answers = {544: ("MERGED", at(ops)), 614: ("CLOSED", at(ops))}
    job(ops, github, scope_of(ops.scene.org, NAME))
    if holds:
        assert github.asked == [(NAME, [614])]
        assert going(ops)[0] == [544]
    else:
        assert github.asked == [(NAME, [544, 614])]
        assert going(ops)[0] == []


def test_a_core_repository_takes_the_readers_state(ops: Ops, core_org: CoreOrg) -> None:
    """A named pull request the hub's reader holds takes the reader's state while the reader keeps the repository
    current; while it does not (Review 1 of 4760e198, finding 1), the hub reads it itself like any other, and so it
    reads the one the reader holds no row of."""
    close(ops, scene(ops, core_org))
    repo_id, now = new_id(), at(ops)
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, read_error)"
        " VALUES (%s, %s, %s, %s, 'ok', 60, 'forbidden')",
        repo_id,
        ops.scene.org,
        NAME,
        now,
    )
    ops.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, 544,"
        " 't', 'someone', false, 'open', 'develop', 'feature', %s, %s, %s, 'waiting', true, false, false, %s, 'read')",
        new_id(),
        ops.scene.org,
        repo_id,
        "a" * 40,
        now,
        now,
        now,
    )
    ops.desk.execute("UPDATE hub.core_pull SET state = 'merged', merged_at = read_at WHERE repo_id = %s", repo_id)
    github = GitHub()
    github.answers = {544: ("OPEN", at(ops)), 614: ("CLOSED", at(ops))}
    # the reader's read failed: its `merged` settles nothing, the hub reads both itself and settles 614 alone; the lists
    # show 544 as ended already, for a merge the hub once held is final (`linkstates._state_of`)
    assert job(ops, github, scope_of(ops.scene.org, NAME)) == 1
    assert github.asked == [(NAME, [544, 614])]
    assert going(ops)[0] == []
    # the reader is current again: 544 is not read again, and the pass of the lists settled it already
    ops.desk.execute("UPDATE hub.core_repo SET read_error = NULL WHERE id = %s", repo_id)
    assert job(ops, github, scope_of(ops.scene.org, NAME)) == 0
    assert len(github.asked) == 1
    assert going(ops)[0] == []


def test_a_core_repositorys_pull_request_the_reader_holds_no_row_of_is_read_by_the_hub(
    ops: Ops, core_org: CoreOrg
) -> None:
    """Review 1 of 4760e198, finding 1: the reader keeps only the pull requests it saw open, so a closed task's named
    pull request of a listed core repository that ended before has no `hub.core_pull` row; the hub reads it itself
    (before, it was neither read nor settled and showed no cause), and a failed read shows its cause."""
    close(ops, scene(ops, core_org))
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds)"
        " VALUES (%s, %s, %s, %s, 'ok', 60)",
        new_id(),
        ops.scene.org,
        NAME,
        at(ops),
    )
    github = GitHub()
    github.refusal = GitHubAppError("unavailable", 502)
    assert job(ops, github, scope_of(ops.scene.org, NAME)) == 0
    assert github.asked == [(NAME, [544, 614])]
    assert named(ops) == [(544, "device", None, "unavailable"), (614, "device", None, "unavailable")]
    ops.hub.clock.advance(linked.RECHECK_OPEN_S + 1)
    github.refusal, github.answers = None, {544: ("MERGED", at(ops)), 614: ("CLOSED", at(ops))}
    assert job(ops, github, scope_of(ops.scene.org, NAME)) == 2
    assert going(ops) == ([], NONE)


def test_a_failed_read_shows_no_cause_once_the_reader_holds_the_pull_request_again(ops: Ops, core_org: CoreOrg) -> None:
    """Review 1 of b4bd5a26, finding 1: while the reader is not current the hub reads a core repository's pull request
    itself; a failed read there shows its cause, and once the reader holds that number current again the old cause is
    no longer shown (`watch.READER_HOLDS`), also while the pull request stays open; the one the reader holds no row of
    keeps its cause."""
    close(ops, scene(ops, core_org))
    repo_id, now = new_id(), at(ops)
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, read_error)"
        " VALUES (%s, %s, %s, %s, 'ok', 60, 'forbidden')",
        repo_id,
        ops.scene.org,
        NAME,
        now,
    )
    ops.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, 544,"
        " 't', 'someone', false, 'open', 'develop', 'feature', %s, %s, %s, 'waiting', true, false, false, %s, 'read')",
        new_id(),
        ops.scene.org,
        repo_id,
        "a" * 40,
        now,
        now,
        now,
    )
    github = GitHub()
    github.refusal = GitHubAppError("unavailable", 502)
    assert job(ops, github, scope_of(ops.scene.org, NAME)) == 0
    assert named(ops) == [(544, "device", None, "unavailable"), (614, "device", None, "unavailable")]
    ops.hub.clock.advance(watch.BOUND_S + 1)
    assert causes(ops) == {544: ("read_failed", "unavailable"), 614: ("read_failed", "unavailable")}
    ops.desk.execute("UPDATE hub.core_repo SET read_error = NULL WHERE id = %s", repo_id)
    # 544 is the reader's again (open); 614 has no reader row
    assert causes(ops) == {544: (None, None), 614: ("read_failed", "unavailable")}
    assert (numbers(ops, "open"), numbers(ops, "unknown")) == ([544], [614])


def test_the_same_pull_request_named_in_two_organizations_ends_only_for_the_installations_own(
    ops: Ops, core_org: CoreOrg
) -> None:
    """Review 2 of 79be33df: a read or a delivery writes the state only on the naming rows of the organization it
    belongs to. Another organization's row naming the same repository and number keeps its state, so a member there who
    named a pull request of a repository its organization cannot see never learns its end."""
    close(ops, scene(ops, core_org))
    stranger = new_id()
    ops.desk.execute(
        "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at)"
        " SELECT %s, epoch, tag, %s, repo, number, 'member', named_at FROM hub.pr_link_pull",
        new_id(),
        stranger,
    )
    others = "SELECT number, state FROM hub.pr_link_pull WHERE org_id = %s ORDER BY number"
    github = GitHub()
    github.answers = {544: ("MERGED", at(ops)), 614: ("OPEN", at(ops))}
    assert job(ops, github, scope_of(ops.scene.org, NAME)) == 1
    assert ops.desk.rows(others, ops.scene.org) == [(544, "merged"), (614, "open")]
    assert ops.desk.rows(others, stranger) == [(544, None), (614, None)]
    # a delivery: the hand-off takes the organizations whose installation reaches the repository
    # (`hub.installation_reach`, kept by the job's pass above), so the other organization's row stays as it was
    assert ops.desk.rows("SELECT org_id, repos FROM hub.installation_reach") == [(UUID(ops.scene.org), [NAME])]
    stamp = at(ops, 60).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = {
        "repository": {"full_name": REPO},
        "pull_request": {"number": 614, "state": "closed", "merged": False, "updated_at": stamp},
    }
    with transaction(ops.hub.pool) as connection:
        assert linked.delivery_orgs(connection, NAME) == [UUID(ops.scene.org)]
        assert linked.delivery_orgs(connection, "example-org/elsewhere") == []
        handoff.hand_off(connection, "pull_request", payload, 1, at(ops, 60))
    assert ops.desk.rows(others, ops.scene.org) == [(544, "merged"), (614, "closed")]
    assert ops.desk.rows(others, stranger) == [(544, None), (614, None)]


def test_the_device_list_names_the_installations_repositories_from_the_database(ops: Ops, core_org: CoreOrg) -> None:
    """Review 2 of 79be33df (E-93): `GET /v1/device/core-repos` answers from `hub.installation_reach`, which the job
    keeps from GitHub's answers; while that answer is stale or missing the device gets the core repositories alone."""
    core_org(ops.scene.org)
    client = ops.fleet.client(ops.device)
    listed = "/v1/device/core-repos"
    # the test hub has every switch on: `all_repositories` of `pull_records_all_repositories` names itself to every
    # device (as `test_core_pull_task.py` expects it)
    nothing = {"org_id": ops.scene.org, "repositories": [], "all_repositories": True}
    assert error(client.get(listed)) == (200, nothing)
    # the job keeps GitHub's answer; a failed ask keeps the list and records only its time
    answers: list[frozenset[str] | None] = [frozenset({NAME, "bad name"}), None]
    clock = [0.0]
    scope = github_access.Scope(ops.scene.org, lambda: answers.pop(0), clock=lambda: clock[0], wall=wall_of(ops))
    github = GitHub()
    job(ops, github, scope)
    kept = "SELECT repos, read_at, failed_at FROM hub.installation_reach WHERE org_id = %s"
    assert ops.desk.rows(kept, ops.scene.org) == [(sorted([NAME, "bad name"]), at(ops), None)]
    # the installation's repository is named in the list and again in `reached` (no core repository)
    assert error(client.get(listed)) == (200, {**nothing, "repositories": [NAME], "reached": [NAME]})
    clock[0] = github_access.INSTALLED_SECONDS + 1
    ops.hub.clock.advance(60)
    job(ops, github, scope)
    assert ops.desk.rows(kept, ops.scene.org) == [(sorted([NAME, "bad name"]), at(ops, -60), at(ops))]
    assert error(client.get(listed))[1]["repositories"] == [NAME]
    # a list older than `INSTALLED_FRESH_S` names nothing beyond the core repositories
    ops.hub.clock.advance(tasks.INSTALLED_FRESH_S)
    assert error(client.get(listed)) == (200, nothing)
    # the installation of another organization names nothing
    ops.desk.execute("UPDATE hub.installation_reach SET read_at = %s, org_id = %s", at(ops), new_id())
    assert error(client.get(listed))[1]["repositories"] == []


def test_a_head_names_the_pull_request_only_for_the_core_organization_and_keeps_its_record(
    ops: Ops, core_org: CoreOrg
) -> None:
    """Merge of develop 3352aac0 (switch `pull_records_all_repositories`, `agent_hub.records.outside`): a row of the
    core organization that names a repository its installation reaches with the head keeps both the pull request with
    the tag (`hub.pr_link_pull`, D-2) and its record (`hub.pull_record_pull`); a row of another organization with a head
    keeps the record alone and names no pull request for D-2 (`pulls.linked`, "Naming")."""
    core_org(ops.scene.org)
    _task, session = ops.session()
    records = "SELECT repo, number, head_sha FROM hub.pull_record_pull ORDER BY number"
    pull = {"repo": REPO, "number": 544, "head_sha": "a" * 40}
    created = done(ops, session, "github.create_pull_request")
    assert involve(ops, session, created, "created", pull=pull) == (200, {"replayed": False})
    assert named(ops) == [(544, "device", None, None)]
    assert ops.desk.rows(records) == [(NAME, 544, "a" * 40)]
    # the same session read as one of another organization: the core organization is another one now
    core_org(new_id())
    pushed = done(ops, session, "github.push")
    other = {"repo": REPO, "number": 614, "head_sha": "b" * 40}
    assert involve(ops, session, pushed, "pushed", tag=OTHER, pull=other) == (200, {"replayed": False})
    assert named(ops) == [(544, "device", None, None)]
    assert ops.desk.rows(records) == [(NAME, 544, "a" * 40), (NAME, 614, "b" * 40)]


@pytest.mark.parametrize(
    ("data", "issues", "expected"),
    [
        # the repository GitHub does not find: no end
        ({"repository": None}, [("NOT_FOUND", ("repository",))], ["not_found", "not_found"]),
        # no repository without GitHub's word why, or no field at all: an answer of another form
        ({"repository": None}, [], ["invalid_answer", "invalid_answer"]),
        ({}, [], ["invalid_answer", "invalid_answer"]),
        # an item of another form
        ({"repository": {"p544": ["OPEN"], "p614": "MERGED"}}, [], ["invalid_answer", "invalid_answer"]),
        # an unknown state, a missing, invalid or zoneless updatedAt
        (
            {
                "repository": {
                    "p544": {"state": "DRAFT", "updatedAt": "2026-12-22T10:00:00Z"},
                    "p614": {"state": "MERGED"},
                }
            },
            [],
            ["invalid_answer", "invalid_answer"],
        ),
        (
            {
                "repository": {
                    "p544": {"state": "MERGED", "updatedAt": "yesterday"},
                    "p614": {"state": "CLOSED", "updatedAt": "2026-12-22T10:00:00"},
                }
            },
            [],
            ["invalid_answer", "invalid_answer"],
        ),
        # a partial error other than NOT_FOUND: no end, and not taken for a missing pull request
        (
            {"repository": {"p544": None, "p614": None}},
            [("FORBIDDEN", ("repository", "p544")), ("INTERNAL", ("repository", "p614"))],
            ["invalid_answer", "invalid_answer"],
        ),
    ],
)
def test_no_answer_of_another_form_ends_a_link(
    ops: Ops, core_org: CoreOrg, data: dict[str, Any], issues: list[tuple[str, tuple[str, ...]]], expected: list[str]
) -> None:
    """Review 2 of 79be33df (CONTRIBUTING.md, every answer of an external service): whatever GitHub answers besides a
    pull request's state and `updatedAt` records an error code and never ends the link."""
    close(ops, scene(ops, core_org))
    github = GitHub()
    github.raw = GraphQLAnswer({"rateLimit": {}, **data}, tuple(GraphQLIssue(kind, path) for kind, path in issues))
    assert job(ops, github, scope_of(ops.scene.org, NAME)) == 0
    assert [(row[2], row[3]) for row in named(ops)] == [(None, code) for code in expected]
    assert going(ops)[0] == [544, 614]


def test_a_member_names_a_stored_link(ops: Ops, core_org: CoreOrg) -> None:
    """A link stored before (no involvement row named it) is named by a member with write access; a device's name
    stays, the same name again is unchanged, an unknown tag no link; the hub settles it by its own read."""
    task = scene(ops, core_org, unnamed=(614,))
    assert named(ops) == [(544, "device", None, None)]
    path = f"/v1/workgroups/{ops.scene.wg}/pr-links/pulls"
    unknown = linked_tag(9)
    items = [
        {"epoch": 1, "tag": OTHER, "repo": REPO, "number": 614},
        {"epoch": 1, "tag": TAG, "repo": REPO, "number": 999},
        {"epoch": 1, "tag": unknown, "repo": REPO, "number": 9},
    ]
    refused = ops.scene.reader.browser.post(path, json={"items": items})
    assert refused.status_code == 403
    answer = error(ops.scene.writer.browser.post(path, json={"items": items}))
    assert answer == (200, {"named": 1, "unchanged": 0, "kept": 1, "no_link": 1})
    assert error(ops.scene.writer.browser.post(path, json={"items": items[:1]}))[1]["unchanged"] == 1
    assert named(ops) == [(544, "device", None, None), (614, "member", None, None)]
    assert [(row[0], row[2]) for row in audit_rows(ops.desk, linked.NAMED)] == [("user", OTHER)]
    close(ops, task)
    github = GitHub()
    github.answers = {544: ("OPEN", at(ops)), 614: ("MERGED", at(ops))}
    assert job(ops, github, scope_of(ops.scene.org, NAME)) == 1
    assert going(ops)[0] == [544]


def test_a_second_members_name_is_read_afresh(ops: Ops, core_org: CoreOrg) -> None:
    """Another member's other number replaces a member's name and drops what the hub read of the old pull request: the
    link settles only after a fresh read of the new one."""
    close(ops, scene(ops, core_org, unnamed=(614,)))
    path = f"/v1/workgroups/{ops.scene.wg}/pr-links/pulls"

    def name(number: int) -> dict[str, Any]:
        body = {"items": [{"epoch": 1, "tag": OTHER, "repo": REPO, "number": number}]}
        status, answer = error(ops.scene.writer.browser.post(path, json=body))
        assert status == 200, answer
        return answer

    assert name(614)["named"] == 1
    github, scope = GitHub(), scope_of(ops.scene.org, NAME)
    github.answers = {544: ("OPEN", at(ops)), 614: ("OPEN", at(ops))}
    assert job(ops, github, scope) == 0
    assert named(ops)[1] == (614, "member", "open", None)
    assert name(615) == {"named": 1, "unchanged": 0, "kept": 0, "no_link": 0}
    assert named(ops)[1] == (615, "member", None, None)
    assert ops.desk.rows("SELECT read_at, tried_at FROM hub.pr_link_pull WHERE number = 615") == [(None, None)]
    assert going(ops)[0] == [544, 614]
    github.answers[615] = ("MERGED", at(ops))
    assert job(ops, github, scope) == 1
    assert github.asked[-1] == (NAME, [615])
    assert going(ops)[0] == [544]


def test_a_renamed_link_goes_on_until_its_new_pull_request_is_read(ops: Ops, core_org: CoreOrg) -> None:
    """Review 1 of 920c4225: the end the old (wrong) number settled does not outlive a member's other number - the
    watch row is `checking` again, without conflict, reason or told session, before any read of the new pull request,
    and stays so when that read fails; a late read or delivery of the old number settles nothing."""
    close(ops, scene(ops, core_org, unnamed=(614,)))
    path = f"/v1/workgroups/{ops.scene.wg}/pr-links/pulls"

    def name(number: int) -> None:
        body = {"items": [{"epoch": 1, "tag": OTHER, "repo": REPO, "number": number}]}
        assert error(ops.scene.writer.browser.post(path, json=body))[1]["named"] == 1

    name(614)
    github, scope = GitHub(), scope_of(ops.scene.org, NAME)
    github.answers = {544: ("OPEN", at(ops)), 614: ("MERGED", at(ops))}
    assert job(ops, github, scope) == 1
    assert going(ops)[0] == [544]
    ops.desk.execute(
        "UPDATE hub.pr_link_watch SET reason = 'quota', told_key = %s, told_at = now(), told_session_id = %s,"
        " conflict_at = now(), text_codes = '{}', text_at = now(), text_mark = %s WHERE tag = %s",
        "K" * 42 + "Q",
        new_id(),
        "a" * 64,
        OTHER,
    )
    core = new_id()  # the core pull request a report of the old number named
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%s, %s, 'example-org/core', now())",
        core,
        ops.scene.org,
    )
    ops.desk.execute("UPDATE hub.pr_link_watch SET repo_id = %s, number = 7 WHERE tag = %s", core, OTHER)
    name(615)
    watched = (
        "SELECT state, conflict_key, conflict_at, reason, told_key, told_at, told_session_id, repo_id, number,"
        " text_codes, text_at, text_mark FROM hub.pr_link_watch WHERE tag = %s"
    )
    # every cleared column is watched by the row history, so the old values are kept; `text_mark` only times the
    # next judgement and stays
    assert ops.desk.rows(watched, OTHER) == [("checking", *([None] * 10), "a" * 64)]
    kept = ops.desk.rows(
        "SELECT r.old_values ->> 'reason', r.old_values ->> 'number' FROM hub.row_history r"
        " WHERE r.table_name = 'pr_link_watch' AND r.row_key ->> 'tag' = %s ORDER BY r.changed_at DESC, r.xact DESC"
        " LIMIT 1",
        OTHER,
    )
    assert kept == [("quota", "7")]
    assert going(ops)[0] == [544, 614]
    # the read of the new number fails: the link goes on, unknown
    ops.hub.clock.advance(linked.RECHECK_OPEN_S + 1)
    github.answers = {544: ("OPEN", at(ops))}
    assert job(ops, github, scope) == 0
    assert named(ops)[1] == (615, "member", None, "not_found")
    assert going(ops)[0] == [544, 614]
    # a late read or delivery of the old number names no row any more
    with transaction(ops.hub.pool) as connection:
        old = [linked.Read(614, "merged", at(ops))]
        assert linked.store_reads(connection, ops.scene.org, NAME, old, at(ops), mark=uuid4()) == 0
        stamp = at(ops).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        late = {"pull_request": {"number": 614, "state": "closed", "merged": True, "updated_at": stamp}}
        assert linked.from_delivery(connection, [ops.scene.org], REPO, late, at(ops)) == 0
    assert job(ops, github, scope) == 0
    assert going(ops)[0] == [544, 614]


def test_a_settling_leaves_a_naming_row_a_member_holds(ops: Ops, core_org: CoreOrg) -> None:
    """The settling locks the naming rows it reads without waiting: a row a member's request holds is left to the next
    pass, so a settling that overlaps a rename never writes the old pull request's end."""
    close(ops, scene(ops, core_org))
    ops.desk.execute("UPDATE hub.pr_link_pull SET state = 'merged', github_at = now(), read_at = now()")
    with ops.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT 1 FROM hub.pr_link_pull WHERE number = 614 FOR UPDATE")
        with transaction(ops.hub.pool) as connection:
            assert [row[2] for row in linked.settle(connection, at(ops))] == [TAG]
    with transaction(ops.hub.pool) as connection:
        assert [row[2] for row in linked.settle(connection, at(ops))] == [OTHER]


def test_a_name_of_another_form_is_refused(ops: Ops, core_org: CoreOrg) -> None:
    """A repository that is no `owner/name` is no name (`invalid`); a member's request with one stores nothing."""
    scene(ops, core_org, unnamed=(544, 614))
    wg, now = UUID(ops.scene.wg), at(ops)
    with transaction(ops.hub.pool) as connection:
        for pull, source in ((("no-slash", 544), "device"), ((REPO, 0), "member")):
            found = linked.name(
                connection, link=(wg, 1, TAG), org_id=ops.scene.org, pull=pull, source=source, by=None, now=now
            )
            assert found == "invalid"
    with pytest.raises(HubError) as refused, transaction(ops.hub.pool) as connection:
        linked.named_by_member(
            connection, UUID(ops.scene.writer.id), wg, [linked.Naming(1, TAG, "no-slash", 1)], now=now
        )
    assert refused.value.code == "request_invalid"
    assert named(ops) == []
    with pytest.raises(HubError) as unknown, transaction(ops.hub.pool) as connection:
        linked.named_by_member(connection, UUID(ops.scene.writer.id), UUID(new_id()), [], now=now)
    assert unknown.value.code == "not_found"


def test_the_job_builds_its_client_once_with_the_installation_s_scope(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`app_of` takes the client of `github_access.linked_client_for` and the installation's scope, once; with the one
    App's settings it asks again while the key has not arrived (no client yet). (`ops`: the hub the module's switches
    parametrize.)"""
    del ops
    made: list[object] = []
    client, scope = object(), scope_of(new_id())

    def built(config: Any) -> object | None:
        made.append(config)
        return None if getattr(config, "dfx_app", None) is not None and len(made) == 1 else client

    monkeypatch.setattr(github_access, "linked_client_for", built)
    monkeypatch.setattr(github_access, "scope_of", lambda _context: scope)
    waiting = SimpleNamespace(config=SimpleNamespace(dfx_app=object()))
    assert linked.app_of(waiting) is None
    assert linked.app_of(waiting) is client
    assert (len(made), linked.STATE.scope) == (2, scope)
    linked.STATE.made = False
    plain = SimpleNamespace(config=SimpleNamespace(dfx_app=None))
    assert linked.app_of(plain) is client
    assert linked.app_of(plain) is client
    assert len(made) == 3


def test_before_github_named_the_installation_s_repositories_the_cause_is_shown(ops: Ops, core_org: CoreOrg) -> None:
    """Review 2 of 71576f03, defect 1: before GitHub has named the installation's repositories once, nothing is read,
    but every due row of the job's own organization shows the cause (`failed`: no answer yet), a hold of the budget
    `rate_limited`; a stored end never settles meanwhile, and a good read after the first answer clears the cause."""
    close(ops, scene(ops, core_org))
    earlier = at(ops, -60)
    ops.desk.execute(
        "UPDATE hub.pr_link_pull SET state = 'closed', github_at = %s, read_at = %s WHERE number = 614",
        earlier,
        earlier,
    )
    github, unknown = GitHub(), github_access.Scope(ops.scene.org)
    assert job(ops, github, unknown) == 0
    assert github.asked == []
    assert named(ops) == [(544, "device", None, "failed"), (614, "device", "closed", "failed")]
    shown_ended_and_not_settled(ops)
    # a hold of the budget records its own cause on the claimed rows
    ops.hub.clock.advance(linked.RECHECK_OPEN_S + 1)
    github.guard.hold(at(ops, 60).timestamp())
    assert job(ops, github, unknown) == 0
    assert [row[3] for row in named(ops)] == ["rate_limited", "rate_limited"]
    shown_ended_and_not_settled(ops)
    # GitHub names the repositories: the next read answers and the cause goes
    ops.hub.clock.advance(linked.RECHECK_OPEN_S + 1)
    github.answers = {544: ("OPEN", at(ops)), 614: ("MERGED", at(ops))}
    assert job(ops, github, scope_of(ops.scene.org, NAME)) == 1
    assert named(ops) == [(544, "device", "open", None), (614, "device", "merged", None)]
    assert going(ops)[0] == [544]


def test_an_unconfigured_job_shows_its_cause(ops: Ops, core_org: CoreOrg) -> None:
    """Review 2 of 71576f03, defect 1: without an App and without an installation scope the job reads nothing, but
    every due row shows its cause (`not_installed` for every organization's without a scope, `not_configured` for the
    scope's own without an App, Review 2 (preview) of 41613870, finding 3); a stored end never settles meanwhile, and a
    delivery's answer clears the cause and settles."""
    close(ops, scene(ops, core_org))
    earlier = at(ops, -60)
    ops.desk.execute(
        "UPDATE hub.pr_link_pull SET state = 'closed', github_at = %s, read_at = %s WHERE number = 614",
        earlier,
        earlier,
    )
    assert job(ops, None, None) == 0
    assert named(ops) == [(544, "device", None, "not_installed"), (614, "device", "closed", "not_installed")]
    shown_ended_and_not_settled(ops)
    ops.desk.execute("UPDATE hub.pr_link_pull SET read_error = NULL, tried_at = NULL")
    assert job(ops, None, scope_of(ops.scene.org, NAME)) == 0
    assert [row[3] for row in named(ops)] == ["not_configured", "not_configured"]
    shown_ended_and_not_settled(ops)
    assert delivered(ops, 614, "closed", at(ops), at(ops)) == 1
    assert named(ops)[1] == (614, "device", "closed", None)
    assert job(ops, None, None) == 1
    assert going(ops)[0] == [544]


def test_a_fresh_link_of_another_organization_shows_not_installed_without_a_request(
    ops: Ops, core_org: CoreOrg, published: publish.MemoryPublisher
) -> None:
    """Review 2 of 71576f03, defect 1: a pull request another organization's member named is never read with this
    organization's installation; the pass records `not_installed` on it without a request to GitHub and frames it like
    its own causes, it never settles, and the organization's own pull request is read and settled as before."""
    close(ops, scene(ops, core_org))
    ops.desk.execute("UPDATE hub.pr_link SET created_at = %s", at(ops, -watch.BOUND_S - 60))
    ops.desk.execute("UPDATE hub.pr_link_pull SET org_id = %s WHERE number = 614", new_id())
    github = GitHub()
    github.answers = {544: ("MERGED", at(ops)), 614: ("MERGED", at(ops))}
    published.clear()
    assert job(ops, github, scope_of(ops.scene.org, NAME)) == 1
    assert github.asked == [(NAME, [544])]
    assert named(ops) == [(544, "device", "merged", None), (614, "device", None, "not_installed")]
    assert going(ops)[0] == [614]
    shown = {
        item.data["tag"]: (item.data["untold"] or {}).get("read", {}).get("code")
        for item in published.items()
        if item.frame == watch.FRAME
    }
    assert shown == {TAG: None, OTHER: "not_installed"}  # the settled link's frame and the new cause's


def test_a_settled_link_drops_the_devices_earlier_reason(ops: Ops, core_org: CoreOrg) -> None:
    close(ops, scene(ops, core_org))
    ops.desk.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at, reason)"
        " VALUES (%s, 1, %s, 'checking', now(), now(), 'quota')",
        ops.scene.wg,
        TAG,
    )
    github = GitHub()
    github.answers = {544: ("CLOSED", at(ops)), 614: ("OPEN", at(ops))}
    assert job(ops, github, scope_of(ops.scene.org, NAME)) == 1
    assert ops.desk.rows("SELECT state, reason FROM hub.pr_link_watch") == [("closed", None)]


def test_a_low_budget_ends_the_pass_between_repositories(ops: Ops, core_org: CoreOrg) -> None:
    """The budget is read again before every repository: once it is no longer `ok` the pass stops."""
    close(ops, scene(ops, core_org))
    other = "example-org/other"
    ops.desk.execute("UPDATE hub.pr_link_pull SET repo = %s WHERE number = 614", other)
    github = GitHub()
    github.answers = {544: ("MERGED", at(ops))}
    original = github.graphql

    async def spend(query: str, variables: dict[str, Any]) -> GraphQLAnswer:
        github.guard.observe(
            10, at(ops, 3600).timestamp(), now=at(ops, 0).timestamp()
        )  # the first answer leaves the budget low
        return await original(query, variables)

    github.graphql = spend  # type: ignore[method-assign]
    job(ops, github, scope_of(ops.scene.org, NAME, other))
    assert len(github.asked) == 1
    # the repository the low budget kept from GitHub records the hold with the time the guard reads again
    [(code, reset)] = ops.desk.rows("SELECT read_error, read_reset_at FROM hub.pr_link_pull WHERE number = 614")
    assert code == "rate_limited"
    assert abs((reset - at(ops, 3600)).total_seconds()) < 1


def test_a_hold_github_names_while_reading_records_the_hold(ops: Ops, core_org: CoreOrg) -> None:
    """The claimed pull requests keep their state and record the hold (`rate_limited`, Review 2 of 0f5745ff); they are
    read again once due."""
    close(ops, scene(ops, core_org))
    github = GitHub()
    github.refusal = GitHubAppError("rate_limited", 403)
    assert job(ops, github, scope_of(ops.scene.org, NAME)) == 0
    assert len(github.asked) == 1
    assert named(ops) == [(544, "device", None, "rate_limited"), (614, "device", None, "rate_limited")]
    assert job(ops, github, scope_of(ops.scene.org, NAME)) == 0
    assert len(github.asked) == 1  # claimed: not read again before it is due
    ops.hub.clock.advance(linked.RECHECK_OPEN_S + 1)
    github.refusal, github.answers = None, {544: ("MERGED", at(ops)), 614: ("OPEN", at(ops))}
    assert job(ops, github, scope_of(ops.scene.org, NAME)) == 1


def test_a_claim_another_process_holds_reads_nothing(ops: Ops, core_org: CoreOrg) -> None:
    """While another process claims (`LOCK_KEY`), a pass reads nothing and holds no connection across GitHub."""
    close(ops, scene(ops, core_org))
    github = GitHub()
    github.answers = {544: ("MERGED", at(ops)), 614: ("CLOSED", at(ops))}
    with ops.hub.pool.connection() as holder, holder.transaction():
        holder.execute("SELECT pg_advisory_xact_lock(%s)", (linked.LOCK_KEY,))
        assert job(ops, github, scope_of(ops.scene.org, NAME)) == 0
    assert github.asked == []
    assert job(ops, github, scope_of(ops.scene.org, NAME)) == 2


def test_the_settling_waits_for_no_link_and_no_watch_row_another_transaction_holds(ops: Ops, core_org: CoreOrg) -> None:
    """Review 1 of 2f6e4aef: a person's unlink or assignee change holds the link `FOR UPDATE` and waits for the audit
    lock, which a member's naming holds while it waits for the naming row; a settling that held that naming row and
    waited for the link closed the cycle. The settling now takes the link `FOR KEY SHARE SKIP LOCKED` first and the
    watch row `SKIP LOCKED` too: with one link held by another connection and the other link's watch row held by a
    third, it finishes at once (a lock timeout would fail it) and leaves both to the next pass."""
    close(ops, scene(ops, core_org))
    ops.desk.execute("UPDATE hub.pr_link_pull SET state = 'merged', github_at = now(), read_at = now()")
    ops.desk.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at) VALUES (%s, 1, %s, 'checking',"
        " now(), now())",
        ops.scene.wg,
        OTHER,
    )
    with ops.hub.pool.connection() as person, person.transaction(), ops.hub.pool.connection() as report:
        person.execute("SELECT 1 FROM hub.pr_link WHERE tag = %s FOR UPDATE", (TAG,))  # as `store.unlink`
        with report.transaction():
            report.execute("SELECT 1 FROM hub.pr_link_watch WHERE tag = %s FOR UPDATE", (OTHER,))
            with transaction(ops.hub.pool) as connection:
                connection.execute("SET LOCAL lock_timeout = '1s'")
                assert linked.settle(connection, at(ops)) == []
    # Review 1 of 9eb24469: a device's report that inserted the missing watch row and has not committed holds the link
    # `FOR KEY SHARE` (its foreign key); the settling locks such a link `FOR UPDATE SKIP LOCKED` before it inserts, so
    # it does not wait for that insert either, and it settles the row the report committed in the next pass
    with ops.hub.pool.connection() as report, report.transaction():
        report.execute(
            "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at) VALUES (%s, 1, %s,"
            " 'checking', now(), now())",
            (ops.scene.wg, TAG),
        )
        with transaction(ops.hub.pool) as connection:
            connection.execute("SET LOCAL lock_timeout = '1s'")
            assert [(row[2], row[3]) for row in linked.settle(connection, at(ops))] == [(OTHER, "merged")]
    with transaction(ops.hub.pool) as connection:
        assert [(row[2], row[3]) for row in linked.settle(connection, at(ops))] == [(TAG, "merged")]
    assert ops.desk.rows("SELECT tag, state FROM hub.pr_link_watch ORDER BY tag") == sorted(
        [(TAG, "merged"), (OTHER, "merged")]
    )


def linked_tag(number: int) -> str:
    return context.pr_link_tag(context.pr_link_key(WK), REPO, number)


def test_a_member_renames_a_link_whose_read_was_held(ops: Ops, core_org: CoreOrg) -> None:
    """A member's other number clears the hold of the old pull request with its read (`read_reset_at` too)."""
    close(ops, scene(ops, core_org, unnamed=(614,)))
    path = f"/v1/workgroups/{ops.scene.wg}/pr-links/pulls"
    for number in (614, 615):
        if number == 615:
            ops.desk.execute(
                "UPDATE hub.pr_link_pull SET read_error = 'rate_limited', read_reset_at = now() WHERE number = 614"
            )
        body = {"items": [{"epoch": 1, "tag": OTHER, "repo": REPO, "number": number}]}
        assert error(ops.scene.writer.browser.post(path, json=body))[1]["named"] == 1
    assert ops.desk.rows("SELECT read_error, read_reset_at FROM hub.pr_link_pull WHERE number = 615") == [(None, None)]


REFUSALS = {
    "forbidden": GitHubAppError("forbidden", 403),
    "not_found": GitHubAppError("not_found", 404),
    "unavailable": GitHubAppError("unavailable", 502),
    "not_installed": None,
}


@pytest.mark.parametrize("code", sorted(REFUSALS))
def test_a_stored_end_does_not_settle_after_a_failed_read(ops: Ops, core_org: CoreOrg, code: str) -> None:
    """Review 2 of 0f5745ff, defect 1: a `closed` state stored earlier (a delivery or an older read) does not settle the
    link once the newest read failed - the pull request may have been reopened meanwhile; a later good read clears the
    error (it reads it open again: still open), and a later delivery of its end settles it."""
    close(ops, scene(ops, core_org))
    earlier = at(ops, -3600)
    ops.desk.execute(
        "UPDATE hub.pr_link_pull SET state = 'closed', github_at = %s, read_at = %s WHERE number = 614",
        earlier,
        earlier,
    )
    github = GitHub()
    github.refusal = REFUSALS[code]
    scope = scope_of(ops.scene.org, NAME if code != "not_installed" else "example-org/another")
    assert job(ops, github, scope) == 0
    assert named(ops)[1] == (614, "device", "closed", code)
    shown_ended_and_not_settled(ops)
    # a good read answers it open (reopened meanwhile): the error is gone, the link stays open
    ops.hub.clock.advance(linked.RECHECK_CLOSED_S + 1)
    github.refusal, github.answers = None, {544: ("OPEN", at(ops)), 614: ("OPEN", at(ops))}
    assert job(ops, github, scope_of(ops.scene.org, NAME)) == 0
    assert named(ops)[1] == (614, "device", "open", None)
    assert going(ops)[0] == [544, 614]
    # it fails again, then a delivery carries its end: the error is gone with it and the link settles
    ops.hub.clock.advance(linked.RECHECK_OPEN_S + 1)
    github.refusal = REFUSALS[code] or GitHubAppError("forbidden", 403)
    assert job(ops, github, scope_of(ops.scene.org, NAME)) == 0
    assert going(ops)[0] == [544, 614]
    stamp = at(ops, 1).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = {"pull_request": {"number": 614, "state": "closed", "merged": False, "updated_at": stamp}}
    with transaction(ops.hub.pool) as connection:
        assert linked.from_delivery(connection, [ops.scene.org], REPO, payload, at(ops)) == 1
    assert named(ops)[1] == (614, "device", "closed", None)
    assert job(ops, None, None) == 1
    assert going(ops)[0] == [544]


@pytest.mark.parametrize("code", [*sorted(REFUSALS), "rate_limited"])
def test_the_cause_of_a_failed_read_is_shown_with_the_link(ops: Ops, core_org: CoreOrg, code: str) -> None:
    """Review 2 of 0f5745ff, defect 2: the cause of a failed read of a closed task's named pull request, and a hold of
    the budget, is shown with the link as a core link's reader shows it: `untold` with the reason `reader` and its
    cause as `read` (source `hub`, the code, the time of the read; for a hold the time the budget reads again), past
    the bound. The pull request is unknown, not open, so the figure `untold` of the open ones does not count it."""
    close(ops, scene(ops, core_org))
    github = GitHub()
    scope = scope_of(ops.scene.org, NAME if code != "not_installed" else "example-org/another")
    if code == "rate_limited":
        github.guard.hold(at(ops, 600).timestamp())
    else:
        github.refusal = REFUSALS[code]
    tried = at(ops)
    assert job(ops, github, scope) == 0
    assert [item["untold"] for item in page(ops, "unknown")["items"]] == [None, None]  # within the bound
    ops.hub.clock.advance(watch.BOUND_S + 1)
    body = page(ops, "unknown")
    expected: dict[str, Any] = {"source": "hub", "code": code, "at": format_time(tried)}
    if code == "rate_limited":
        expected["reset_at"] = format_time(at(ops, 600 - watch.BOUND_S - 1))
    assert len(body["items"]) == 2
    for item in body["items"]:
        assert {key: item["untold"][key] for key in ("basis", "reason", "read")} == {
            "basis": "linked",
            "reason": "reader",
            "read": expected,
        }
    counts = page(ops)["counts"]
    assert (counts["open"], counts["untold"], counts["unknown"]) == (0, 0, 2)


ONE = one_pull.REPO, 4212
"""The pull request of `one_pull`'s tags (`test_pr_link_same`): no core repository, `NAME` its repository."""


def one_pull_twice(
    ops: Ops, core_org: CoreOrg, *, second_named: bool, first_named: bool = True, marked: bool = True
) -> str:
    """A task of the core organization whose session linked one pull request under epoch 1 five days ago, then, after a
    rotation of the workgroup key, again under epoch 2 with the tag of epoch 1 as its alias (`aliases`), so the hub
    marked the second link with the first (contracts/changes/PR-LINK-SAME.md) - without the alias, unmarked, unless
    `marked`; the first row names the pull request in the clear when `first_named`, the second one when
    `second_named` (a row without `pull` as an older runner stored it); the task."""
    core_org(ops.scene.org)
    task, session = ops.session()
    pull = {"pull": {"repo": ONE[0], "number": ONE[1]}}
    assert one_pull.resolve(ops, session, 1, **(pull if first_named else {})) == (200, {"replayed": False})
    one_pull.made(ops, 1, 5 * one_pull.DAY)
    one_pull.rotate(ops, 2)
    second = {**(pull if second_named else {}), **({"aliases": one_pull.aliases(1)} if marked else {})}
    assert one_pull.resolve(ops, session, 2, **second) == (200, {"replayed": False})
    mark = (1, one_pull.tag(1)) if marked else (None, None)
    assert one_pull.stored(ops) == [(1, one_pull.tag(1), None, None), (2, one_pull.tag(2), *mark)]
    return task


def settled(ops: Ops) -> list[tuple[Any, ...]]:
    return [tuple(row) for row in ops.desk.rows("SELECT epoch, state FROM hub.pr_link_watch ORDER BY epoch")]


def test_two_links_of_one_pull_request_of_a_closed_task_whose_read_failed_count_once_as_unknown(
    ops: Ops, core_org: CoreOrg
) -> None:
    """A pull request the hub could not read is no open one (contracts/changes/PULLS-LINK-STATES.md): linked under two
    epochs and marked same it counts once, in the figure and the list `unknown` with the reason `read_failed`, and in
    neither the open list nor its figure `untold`; its row still names the cause."""
    close(ops, one_pull_twice(ops, core_org, second_named=True))
    github = GitHub()
    github.refusal = GitHubAppError("unavailable", 502)
    assert job(ops, github, scope_of(ops.scene.org, NAME)) == 0
    assert named(ops) == [(4212, "device", None, "unavailable")] * 2
    ops.hub.clock.advance(watch.BOUND_S + 1)
    body = page(ops)
    assert body["items"] == []
    assert {key: body["counts"][key] for key in ("open", "untold", "unknown")} == {"open": 0, "untold": 0, "unknown": 1}
    assert body["counts"]["unknown_reasons"]["read_failed"] == 1
    [item] = page(ops, "unknown")["items"]
    assert (item["tag"], item["state_reason"]) == (one_pull.tag(2), "read_failed")
    assert item["untold"]["read"]["code"] == "unavailable"


def test_a_settled_link_of_a_group_marked_same_follows_the_rule_of_one_pull_request(
    ops: Ops, core_org: CoreOrg
) -> None:
    """The job `pulls.linked` settles every link of a group marked same once one of them is named: the unnamed second
    link takes the first one's name (`linked.spread`, Review 2 of e12388d0: before, it stayed open and stood for the
    pull request once the named one was read closed). The group follows the rule of contracts/changes/PR-LINK-SAME.md:
    closed, it leaves the list; reopened, it is one row with the age of its oldest open link; merged, it ends."""
    close(ops, one_pull_twice(ops, core_org, second_named=False))
    github, scope = GitHub(), scope_of(ops.scene.org, NAME)
    github.answers = {4212: ("CLOSED", at(ops))}
    assert job(ops, github, scope) == 2
    assert named(ops) == [(4212, "device", "closed", None)] * 2
    assert settled(ops) == [(1, "closed"), (2, "closed")]
    body = page(ops)
    assert body["items"] == []
    assert {key: body["counts"][key] for key in FIGURES} == NONE
    # reopened: one row, the newer link, aged by the first link (five days)
    ops.hub.clock.advance(linked.RECHECK_CLOSED_S + 1)
    github.answers = {4212: ("OPEN", at(ops))}
    assert job(ops, github, scope) == 2
    assert settled(ops) == [(1, "checking"), (2, "checking")]
    body = page(ops)
    assert [item["tag"] for item in body["items"]] == [one_pull.tag(2)]
    assert {key: body["counts"][key] for key in ("open", "stale")} == {"open": 1, "stale": 1}
    # merged: the whole group ends
    ops.hub.clock.advance(linked.RECHECK_OPEN_S + 1)
    github.answers = {4212: ("MERGED", at(ops))}
    assert job(ops, github, scope) == 2
    assert settled(ops) == [(1, "merged"), (2, "merged")]
    body = page(ops)
    assert body["items"] == []
    assert {key: body["counts"][key] for key in FIGURES} == NONE


def ended_once(ops: Ops, settled_links: int) -> None:
    """One pass reads the pull request closed: `settled_links` links settle, both links of the pull request are
    `closed`, and the open list and every figure are empty."""
    github = GitHub()
    github.answers = {4212: ("CLOSED", at(ops))}
    assert job(ops, github, scope_of(ops.scene.org, NAME)) == settled_links
    assert settled(ops) == [(1, "closed"), (2, "closed")]
    body = page(ops)
    assert body["items"] == []
    assert {key: body["counts"][key] for key in FIGURES} == NONE


def test_one_run_of_pr_name_ends_a_pull_request_of_two_unnamed_links_marked_same(ops: Ops, core_org: CoreOrg) -> None:
    """Review 2 of e12388d0: two links of one pull request of a closed task, marked same and stored before this change
    without a name. The list of the unknown links shows one of them (the one that counts), so `pr name` sends that one
    alone; the job gives its name to the other (`linked.spread`), reads the pull request closed and settles both: the
    open list and every figure are empty after one run."""
    close(ops, one_pull_twice(ops, core_org, second_named=False, first_named=False))
    shown = page(ops, "unknown")["items"]
    assert [(item["epoch"], item["tag"]) for item in shown] == [(2, one_pull.tag(2))]
    path = f"/v1/workgroups/{ops.scene.wg}/pr-links/pulls"
    items = [{"epoch": item["epoch"], "tag": item["tag"], "repo": ONE[0], "number": ONE[1]} for item in shown]
    assert error(ops.scene.writer.browser.post(path, json={"items": items})) == (
        200,
        {"named": 1, "unchanged": 0, "kept": 0, "no_link": 0},
    )
    ended_once(ops, 2)
    assert named(ops) == [(4212, "member", "closed", None)] * 2


def test_a_devices_row_with_pull_and_aliases_ends_the_older_unnamed_link_as_well(ops: Ops, core_org: CoreOrg) -> None:
    """The same through `involvement.register`: the device names the pull request of its new row and the tag of the
    older, unnamed link as an alias; the hub marks the two same, and the job names, reads and settles both."""
    close(ops, one_pull_twice(ops, core_org, second_named=True, first_named=False))
    assert named(ops) == [(4212, "device", None, None)]
    ended_once(ops, 2)
    assert named(ops) == [(4212, "device", "closed", None)] * 2


def test_a_link_named_before_its_group_is_marked_same_ends_the_group_as_well(
    ops: Ops, core_org: CoreOrg, migrated_db: HubDatabase
) -> None:
    """The reverse order: the second link is named (a device's row with `pull`, without `aliases`) and settled closed
    while the first, unnamed link of the same pull request is not marked with it, so that one is unknown. Once a member
    marks the two same (`pr same`), the next pass names the first link too and settles it: the same end as above. An
    unnamed link takes its group's name as stored, once; a stored name is never replaced."""
    close(ops, one_pull_twice(ops, core_org, second_named=True, first_named=False, marked=False))
    github, scope = GitHub(), scope_of(ops.scene.org, NAME)
    github.answers = {4212: ("CLOSED", at(ops))}
    assert job(ops, github, scope) == 1
    assert settled(ops) == [(2, "closed")]
    assert page(ops)["items"] == []
    assert [item["tag"] for item in page(ops, "unknown")["items"]] == [one_pull.tag(1)]
    same_path = f"/v1/workgroups/{ops.scene.wg}/pr-links/same"
    assert error(ops.scene.writer.browser.post(same_path, json={"places": one_pull.aliases(1, 2)})) == (
        200,
        {"changed": 1},
    )
    ended_once(ops, 1)
    assert named(ops) == [(4212, "device", "closed", None)] * 2
    # an unnamed link takes the group's name as stored, once
    with migrated_db.admin() as admin:  # the hub's role has no DELETE on the naming rows
        admin.execute("DELETE FROM hub.pr_link_pull WHERE epoch = 1")
    ops.desk.execute("UPDATE hub.pr_link_pull SET number = 4213 WHERE epoch = 2")
    with transaction(ops.hub.pool) as connection:
        assert linked.spread(connection, at(ops)) == 1
        assert linked.spread(connection, at(ops)) == 0
    assert ops.desk.rows("SELECT epoch, number FROM hub.pr_link_pull ORDER BY epoch") == [(1, 4213), (2, 4213)]


def test_a_group_whose_links_name_different_pull_requests_gives_no_name(ops: Ops, core_org: CoreOrg) -> None:
    """Review 2 of 22b012f0: three links of a closed task marked same, two of them named with different numbers. The hub
    cannot tell which name is right, so `linked.spread` leaves the third link unnamed; once both name one pull request
    again, the third takes that name."""
    task = one_pull_twice(ops, core_org, second_named=True)
    [(session,)] = ops.desk.rows("SELECT session_id FROM hub.pr_link WHERE epoch = 1")
    one_pull.rotate(ops, 3)
    assert one_pull.resolve(ops, str(session), 3, aliases=one_pull.aliases(1, 2)) == (200, {"replayed": False})
    root = (1, one_pull.tag(1))
    assert [row[2:] for row in one_pull.stored(ops)] == [(None, None), root, root]
    close(ops, task)
    names = "SELECT epoch, number FROM hub.pr_link_pull ORDER BY epoch"
    ops.desk.execute("UPDATE hub.pr_link_pull SET number = 4213 WHERE epoch = 2")
    with transaction(ops.hub.pool) as connection:
        assert linked.spread(connection, at(ops)) == 0
    assert ops.desk.rows(names) == [(1, 4212), (2, 4213)]
    ops.desk.execute("UPDATE hub.pr_link_pull SET number = 4212 WHERE epoch = 2")
    with transaction(ops.hub.pool) as connection:
        assert linked.spread(connection, at(ops)) == 1
    assert ops.desk.rows(names) == [(1, 4212), (2, 4212), (3, 4212)]


NUMBERS = [11, 12, 13, 21, 22, 23, 31, 32, 33]
"""The pull requests of `nine_links`: three of each of the repositories `example-org/repo-1` to `example-org/repo-3`."""


def link_tag(number: int) -> str:
    return f"{number:042d}A"


def nine_links(ops: Ops, *, org: str | None = None, naming: list[int] = NUMBERS) -> None:
    """Nine links (`NUMBERS`) of a closed task, no open task watching them; those of `naming` name their pull request
    for `org` (default: the scene's organization), never read."""
    task, _session = ops.session()
    close(ops, task)
    ops.desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, linked_by, created_at)"
        " SELECT %s, 1, t, %s, %s, %s FROM unnest(%s::text[]) t",
        ops.scene.wg,
        task,
        ops.scene.writer.id,
        at(ops),
        [link_tag(number) for number in NUMBERS],
    )
    ops.desk.execute(
        "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at)"
        " SELECT %s, 1, t, %s, 'example-org/repo-' || n / 10, n, 'device', %s"
        " FROM unnest(%s::text[], %s::int[]) AS u(t, n)",
        ops.scene.wg,
        org or ops.scene.org,
        at(ops),
        [link_tag(number) for number in naming],
        naming,
    )


def test_a_claim_takes_the_due_pull_requests_of_a_few_repositories_and_the_next_claims_the_rest(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`linked.claim`: `REPOS_PER_PASS` repositories, each with `PULLS_PER_QUERY` pull requests (here two and two); what
    a claim leaves is due in the next ones, and nothing is claimed twice before it is due again."""
    monkeypatch.setattr(linked, "REPOS_PER_PASS", 2)
    monkeypatch.setattr(linked, "PULLS_PER_QUERY", 2)
    nine_links(ops)
    claims = []
    for _ in range(5):
        with transaction(ops.hub.pool) as connection:
            claims.append(linked.claim(connection, str(ops.scene.org), at(ops), mark=uuid4()))
    assert claims == [
        [("example-org/repo-1", [11, 12]), ("example-org/repo-2", [21, 22])],
        [("example-org/repo-1", [13]), ("example-org/repo-2", [23])],
        [("example-org/repo-3", [31, 32])],
        [("example-org/repo-3", [33])],
        [],
    ]


@pytest.fixture
def woken(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The jobs the wake of the stored states began."""
    found: list[str] = []
    monkeypatch.setattr(linkstates, "wake_job", found.append)
    return found


class Watched(GitHub):
    """Every pull request is `answer`; `seen` holds, as each read of a repository runs, how many states another
    connection finds stored and how many wakes there were; the read `fails` (counted from 1) raises."""

    def __init__(self, ops: Ops, woken: list[str], answer: str | None, fails: int) -> None:
        super().__init__()
        self.answers = {number: None if answer is None else (answer, at(ops)) for number in NUMBERS}
        self.ops, self.woken, self.fails = ops, woken, fails
        self.seen: list[tuple[int, int]] = []

    async def graphql(self, query: str, variables: dict[str, Any]) -> GraphQLAnswer:
        [(stored,)] = self.ops.desk.rows("SELECT count(coalesce(state, read_error)) FROM hub.pr_link_pull")
        self.seen.append((int(stored), len(self.woken)))
        if len(self.seen) == self.fails:
            raise RuntimeError("the read broke off")
        return await super().graphql(query, variables)


@pytest.mark.parametrize("answer", ["MERGED", "OPEN", None])
def test_each_repository_of_a_pass_begins_the_stored_states_before_the_next_one_is_read(
    ops: Ops, woken: list[str], answer: str | None
) -> None:
    """KONZEPT E-105: what a read found - an end, a state or a failure - does not wait for the further reads of the
    pass, and is not lost for the lists when one of them breaks off."""
    nine_links(ops)
    github = Watched(ops, woken, answer, fails=3)
    with pytest.raises(RuntimeError):
        job(ops, github, scope_of(ops.scene.org, *(f"example-org/repo-{index}" for index in (1, 2, 3))))
    assert github.seen == [(0, 0), (3, 1), (6, 2)]
    assert woken == [linkstates.JOB] * 2


def test_the_names_a_pass_gives_begin_the_stored_states_before_its_first_read(ops: Ops, woken: list[str]) -> None:
    nine_links(ops, naming=NUMBERS[:1])
    root = link_tag(NUMBERS[0])
    ops.desk.execute("UPDATE hub.pr_link SET same_epoch = 1, same_tag = %s WHERE tag <> %s", root, root)
    github = Watched(ops, woken, "OPEN", fails=1)
    with pytest.raises(RuntimeError):
        job(ops, github, scope_of(ops.scene.org, "example-org/repo-1"))
    assert github.seen == [(0, 1)]
    assert ops.desk.rows("SELECT count(*) FROM hub.pr_link_pull") == [(len(NUMBERS),)]


def test_a_settling_ends_a_bounded_number_of_links_and_the_next_ones_the_rest(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`linked.settle` writes at most `SETTLE_MAX` links a pass (here four), in the order of their keys, until every
    merged one is settled; then it writes nothing."""
    monkeypatch.setattr(linked, "SETTLE_MAX", 4)
    nine_links(ops)
    ops.desk.execute("UPDATE hub.pr_link_pull SET state = 'merged', github_at = %s, read_at = %s", at(ops), at(ops))
    passes = []
    for _ in range(4):
        with transaction(ops.hub.pool) as connection:
            passes.append(sorted(tag for _wg, _epoch, tag, _state in linked.settle(connection, at(ops))))
    tags = [link_tag(number) for number in NUMBERS]
    assert passes == [tags[:4], tags[4:8], tags[8:], []]
    assert ops.desk.rows("SELECT tag, state FROM hub.pr_link_watch ORDER BY tag") == [(tag, "merged") for tag in tags]


def test_a_pass_names_a_bounded_number_of_links_of_groups_marked_same(
    ops: Ops, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`linked.spread` names at most `SETTLE_MAX` unnamed links a pass (here three) with the name of their group, the
    next passes the rest; then it names nothing."""
    monkeypatch.setattr(linked, "SETTLE_MAX", 3)
    nine_links(ops, naming=NUMBERS[:1])
    root = link_tag(NUMBERS[0])
    ops.desk.execute("UPDATE hub.pr_link SET same_epoch = 1, same_tag = %s WHERE tag <> %s", root, root)
    passes = []
    for _ in range(4):
        with transaction(ops.hub.pool) as connection:
            passes.append(linked.spread(connection, at(ops)))
    assert passes == [3, 3, 2, 0]
    stored = ops.desk.rows("SELECT tag, repo, number FROM hub.pr_link_pull ORDER BY tag")
    assert stored == [(link_tag(number), "example-org/repo-1", NUMBERS[0]) for number in NUMBERS]


@pytest.mark.parametrize("own", [True, False], ids=["the own organization", "every other organization"])
def test_a_pass_records_the_cause_on_a_bounded_number_of_links_it_cannot_read(
    ops: Ops, monkeypatch: pytest.MonkeyPatch, own: bool
) -> None:
    """`linked.unreadable` records the cause on at most `UNREAD_MAX` due links a pass (here four) and names each whose
    cause appeared, the next passes the rest; the rows of the other kind of organization stay as they are."""
    monkeypatch.setattr(linked, "UNREAD_MAX", 4)
    nine_links(ops, org=None if own else new_id())
    passes: list[list[str]] = []
    for mine in (not own, own, own, own, own):
        causes: list[linked.Link] = []
        with transaction(ops.hub.pool) as connection:
            linked.unreadable(connection, str(ops.scene.org), "not_installed", at(ops), own=mine, causes=causes)
        passes.append(sorted(tag for _wg, _epoch, tag in causes))
    tags = [link_tag(number) for number in NUMBERS]
    assert passes == [[], tags[:4], tags[4:8], tags[8:], []]
    assert named(ops) == [(number, "device", None, "not_installed") for number in NUMBERS]


@pytest.mark.parametrize("ended", ["merged", "closed"])
@pytest.mark.parametrize("first", ["reader_ended", "settle"])
def test_both_jobs_settle_a_link_once_in_either_order(
    checkpoints: Checkpoints, core_org: CoreOrg, first: str, ended: str
) -> None:
    """#2216 and this change meet here (module docstring of `agent_hub.pulls.linked`, "Two jobs"): a closed task's link
    of a coordinated core repository the reader keeps current, tied to the task and named in the clear, is a candidate
    of both `watch.reader_ended` (`contexts.pr_watch_outcomes`) and the settling of `pulls.linked`. Whichever runs
    first writes the reader's end - the same row in either order: the state, `checked_at` and `polled_at` the pass's
    time, the conflict and the reason cleared, nothing else - and the other writes nothing; the same for a reopened pull
    request (`checking`) after a stored `closed`, while a stored `merged` stays final for both."""
    core_org(str(checkpoints.scene.org))
    repo_id = reader_side.core_repo(checkpoints)
    reader_side.core_pull(checkpoints, repo_id)
    task, session = watch_scene(checkpoints)
    reader_side.tied(checkpoints, repo_id, task)
    seeded = reader_side.conflict_with_reason(checkpoints)
    desk, hub = checkpoints.outbox.desk, checkpoints.outbox.hub
    link = (UUID(str(desk.wg)), 1, LINK_TAG)
    pull = ("Example-Org/Example-Repo", reader_side.NUMBER)
    with transaction(hub.pool) as connection:
        found = linked.name(
            connection, link=link, org_id=checkpoints.scene.org, pull=pull, source="device", by=session, now=at_of(hub)
        )
        assert found == "named"
    closed = checkpoints.scene.writer.browser.post(f"/v1/tasks/{task}/close", json={})
    assert closed.status_code == 200, closed.text
    column = "merged_at" if ended == "merged" else "closed_at"
    desk.execute(f"UPDATE hub.core_pull SET state = %s, {column} = read_at WHERE repo_id = %s", ended, repo_id)
    second = "settle" if first == "reader_ended" else "reader_ended"

    def run(job_name: str) -> int:
        with transaction(hub.pool) as connection:
            if job_name == "reader_ended":
                return len(watch.reader_ended(connection, now=at_of(hub)))
            return len(linked.settle(connection, at_of(hub)))

    hub.clock.advance(60)
    assert run(first) == 1
    stored = reader_side.settled_row(checkpoints, seeded, ended, at_of(hub))
    assert run(second) == 0
    assert reader_side.watch_row(checkpoints) == stored
    # reopened at GitHub: a stored `closed` is open again by whichever runs first, a stored `merged` stays
    desk.execute(
        "UPDATE hub.core_pull SET state = 'open', merged_at = NULL, closed_at = NULL WHERE repo_id = %s", repo_id
    )
    hub.clock.advance(60)
    if ended == "merged":
        assert (run(first), run(second)) == (0, 0)
        assert reader_side.watch_row(checkpoints) == stored
        return
    assert run(first) == 1
    reopened = reader_side.watch_row(checkpoints)
    assert reopened == {
        **stored,
        "state": "checking",
        "checked_at": reopened["checked_at"],
        "polled_at": reopened["polled_at"],
    }
    assert datetime.fromisoformat(reopened["checked_at"]) == datetime.fromisoformat(reopened["polled_at"]) == at_of(hub)
    assert run(second) == 0
    assert reader_side.watch_row(checkpoints) == reopened


def at_of(hub: Any) -> datetime:
    now: datetime = hub.clock()
    return now


def test_a_delivery_and_an_involvement_report_of_the_same_tag_take_the_locks_in_one_order(
    ops: Ops, core_org: CoreOrg
) -> None:
    """Review 2 of 0f5745ff, defect 3: a `pull_request` delivery of a listed core repository and a device's involvement
    report of the same tag take the repository's claim lock before the naming row, both of them - before, the delivery
    locked the naming row first and then waited for the claim lock the report held, while the report waited for that
    naming row (a deadlock)."""
    close(ops, scene(ops, core_org))
    repo_id, now = new_id(), at(ops)
    ops.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at, reader, reconcile_seconds, default_branch,"
        " coordinated) VALUES (%s, %s, %s, %s, 'ok', 60, 'main', true)",
        repo_id,
        ops.scene.org,
        NAME,
        now,
    )
    ops.desk.execute(
        "INSERT INTO hub.installation_reach (org_id, repos, read_at) VALUES (%s, %s, %s)", ops.scene.org, [NAME], now
    )
    owner, name_ = REPO.split("/")
    double = Repo(owner, name_, 7, 70, "Organization", False, "main", None, 0)
    double.refs["refs/heads/feature"] = "a" * 40
    pull = Pull(
        number=614,
        id=1614,
        title="a title",
        body=None,
        head="feature",
        base="main",
        draft=False,
        state="closed",
        user="octocat",
        created=1000,
        labels=[],
    )
    payload = gh.pull_request(double, pull, "closed", int(now.timestamp()) + 60)
    failures: list[BaseException] = []
    dsn = dsn_of(ops)

    def deliver() -> None:
        # a plain connection of the same database: its wait for the claim lock is the test's own scene, not a hub
        # statement the statement budget measures
        try:
            with psycopg.connect(dsn) as connection, connection.transaction():
                connection.execute("SET LOCAL lock_timeout = '5s'")
                handoff.hand_off(connection, "pull_request", payload, 1, now)
        except BaseException as caught:
            failures.append(caught)

    with ops.hub.pool.connection() as report, report.transaction():
        report.execute("SET LOCAL lock_timeout = '3s'")
        tasks.lock_claims(report, UUID(repo_id))  # as the report's `hub.core_pull_task` insert takes it
        delivery = threading.Thread(target=deliver)
        delivery.start()
        time.sleep(1.0)  # the delivery reaches the lock it waits for
        found = linked.name(
            report,
            link=(UUID(ops.scene.wg), 1, OTHER),
            org_id=ops.scene.org,
            pull=(REPO, 614),
            source="device",
            by=None,
            now=now,
        )
        assert found == "unchanged"
    delivery.join(10)
    assert failures == []
    assert named(ops)[1][:3] == (614, "device", "closed")


def test_the_installations_list_keeps_the_times_of_githubs_answer_and_of_a_failed_ask(
    ops: Ops, core_org: CoreOrg
) -> None:
    """Review 2 of 0f5745ff, defect 4: `hub.installation_reach` keeps the time of GitHub's answer and of the failed ask,
    never the time of the pass that keeps them - an answer kept late (a keep that failed, or a later pass) is no
    fresher than it is, and an unkept answer followed by a failed ask keeps both."""
    core_org(ops.scene.org)
    kept = "SELECT repos, read_at, failed_at FROM hub.installation_reach WHERE org_id = %s"
    answers: list[frozenset[str] | None] = [frozenset({NAME}), None]
    clock = [0.0]
    scope = github_access.Scope(ops.scene.org, lambda: answers.pop(0), clock=lambda: clock[0], wall=wall_of(ops))
    answered = at(ops)
    scope.refresh_installed()  # GitHub answers now; the keep of this answer failed (no pass kept it)
    ops.hub.clock.advance(120)
    job(ops, GitHub(), scope)
    assert ops.desk.rows(kept, ops.scene.org) == [([NAME], answered, None)]
    # another answer nobody keeps, then a failed ask: the next pass keeps both with their own times
    answers[:] = [frozenset({NAME, "example-org/more"}), None]
    clock[0] = github_access.INSTALLED_SECONDS + 1
    answered = at(ops)
    scope.refresh_installed()
    ops.hub.clock.advance(30)
    clock[0] += github_access.INSTALLED_SECONDS + 1
    failed = at(ops)
    scope.refresh_installed()
    ops.hub.clock.advance(30)
    job(ops, GitHub(), scope)
    assert ops.desk.rows(kept, ops.scene.org) == [(sorted([NAME, "example-org/more"]), answered, failed)]


def delivered(ops: Ops, number: int, state: str, github_at: datetime, now: datetime) -> int:
    """A `pull_request` delivery of `number` in `state` (`open`, `closed` or `merged`), committed at `now`."""
    pull = {
        "number": number,
        "state": "open" if state == "open" else "closed",
        "merged": state == "merged",
        "updated_at": github_at.isoformat(),
    }
    with transaction(ops.hub.pool) as connection:
        return linked.from_delivery(connection, [ops.scene.org], REPO, {"pull_request": pull}, now)


@pytest.mark.parametrize("offset", [-5, 0, 1])
@pytest.mark.parametrize("failure", ["unavailable", "rate_limited"])
def test_a_failure_or_a_hold_never_hides_an_answer_that_arrived_after_the_claim(
    ops: Ops, core_org: CoreOrg, failure: str, offset: int
) -> None:
    """Review 1 of 55cfb275, defect 1, and of 1adfe8f5, defect 1: a delivery that commits between the pass's claim and
    its read's result keeps its answer when the read fails or the budget holds it, and the link settles - whatever its
    own clock says against the pass's (earlier, equal or later: the relay takes its time before its transaction, and
    it may wait on the claim's row lock)."""
    close(ops, scene(ops, core_org))
    github = GitHub()
    original = github.graphql

    async def late(query: str, variables: dict[str, Any]) -> GraphQLAnswer:
        # GitHub's delivery of the merge commits while the pass reads; then the read fails or is held
        assert delivered(ops, 614, "merged", at(ops), at(ops, offset)) == 1
        github.refusal = GitHubAppError(failure, 502 if failure == "unavailable" else 403)
        return await original(query, variables)

    github.graphql = late  # type: ignore[method-assign]
    assert job(ops, github, scope_of(ops.scene.org, NAME)) == 1
    assert named(ops) == [(544, "device", None, failure), (614, "device", "merged", None)]
    assert going(ops)[0] == [544]


def test_a_slow_failure_never_hides_the_answer_of_a_later_claim(ops: Ops, core_org: CoreOrg) -> None:
    """Review 1 of 1adfe8f5, defect 1: a failure or a hold belongs to its claim's mark, not to a time. A later claim
    replaces the mark, so the first claim's slow failure writes nothing, also after the later claim's answer repeated
    the stored state; a delivery that repeats the stored state after a claim removes the mark too, whatever its clock
    (earlier than the claim's or equal); a failure of the claim whose mark is still on the row writes its code."""
    close(ops, scene(ops, core_org))
    start, interval = at(ops), linked.RECHECK_CLOSED_S + 1
    reads = [linked.Read(544, "open", start), linked.Read(614, "closed", start)]
    failed = [linked.Read(544, error="failed"), linked.Read(614, error="failed")]
    with transaction(ops.hub.pool) as connection:
        mark = uuid4()
        assert linked.claim(connection, ops.scene.org, start, mark=mark) == [(NAME, [544, 614])]
        assert linked.store_reads(connection, ops.scene.org, NAME, reads, start, mark=mark) == 2
    first, second = uuid4(), uuid4()
    with transaction(ops.hub.pool) as connection:
        assert linked.claim(connection, ops.scene.org, at(ops, interval), mark=first) == [(NAME, [544, 614])]
    with transaction(ops.hub.pool) as connection:
        assert linked.claim(connection, ops.scene.org, at(ops, 2 * interval), mark=second) == [(NAME, [544, 614])]
        # the later claim's answer repeats the stored state (exactly as old: it confirms it for its own claim and
        # removes that claim's mark); then the first claim's failure and hold arrive
        assert linked.store_reads(connection, ops.scene.org, NAME, reads, at(ops, 2 * interval), mark=second) == 2
        linked.store_reads(connection, ops.scene.org, NAME, failed, at(ops, 2 * interval), mark=first)
        held, app = [(NAME, [544, 614])], cast(GitHubApp, GitHub())
        linked.hold_reads(connection, ops.scene.org, held, app, at(ops, 2 * interval), mark=first)
    assert named(ops) == [(544, "device", "open", None), (614, "device", "closed", None)]
    # a delivery that repeats the state after a claim, its clock earlier than the claim's and then equal to it
    for step, offset in enumerate((-60, 0), start=3):
        claimed, mark = at(ops, step * interval), uuid4()
        with transaction(ops.hub.pool) as connection:
            assert linked.claim(connection, ops.scene.org, claimed, mark=mark) == [(NAME, [544, 614])]
        assert delivered(ops, 614, "closed", start, claimed + timedelta(seconds=offset)) == 1
        with transaction(ops.hub.pool) as connection:
            linked.store_reads(connection, ops.scene.org, NAME, failed, claimed, mark=mark)
        assert named(ops) == [(544, "device", "open", "failed"), (614, "device", "closed", None)]
        ops.desk.execute("UPDATE hub.pr_link_pull SET read_error = NULL WHERE number = 544")


def test_a_stored_end_whose_newest_read_failed_is_read_again_as_an_open_one(ops: Ops, core_org: CoreOrg) -> None:
    """Review 1 of 55cfb275, defect 1: a stored `merged` whose newest read failed is due (it no longer counts, so it
    must heal), and a stored `closed` whose newest read failed is due after `RECHECK_OPEN_S`, not `RECHECK_CLOSED_S`;
    without the failure a `merged` one is never due and a `closed` one after `RECHECK_CLOSED_S`."""
    close(ops, scene(ops, core_org))
    now = at(ops)
    ops.desk.execute(
        "UPDATE hub.pr_link_pull SET state = CASE number WHEN 544 THEN 'closed' ELSE 'merged' END, github_at = %s,"
        " read_at = %s, tried_at = %s, read_error = 'failed'",
        now,
        now,
        now,
    )

    def due(seconds: int) -> list[tuple[str, list[int]]]:
        with transaction(ops.hub.pool) as connection:
            return linked.due(connection, ops.scene.org, at(ops, seconds))

    assert due(linked.RECHECK_OPEN_S - 1) == []
    assert due(linked.RECHECK_OPEN_S + 1) == [(NAME, [544, 614])]
    ops.desk.execute("UPDATE hub.pr_link_pull SET read_error = NULL")
    assert due(linked.RECHECK_OPEN_S + 1) == []
    assert due(linked.RECHECK_CLOSED_S + 1) == [(NAME, [544])]


def test_the_cause_of_a_closed_tasks_failed_read_is_audited_and_framed(
    ops: Ops, core_org: CoreOrg, published: publish.MemoryPublisher
) -> None:
    """Review 1 of 55cfb275, defect 2: the cause of a failed read of a closed task's link reaches an open page and the
    task's audit as a core link's reader cause does - the bound's pass audits it once (`pr.conflict {event: untold,
    reason: reader}`) and sends its `pr_watch` frame; past the bound the job's pass sends the frame when the cause
    changes or goes away, and none when a read only repeats it."""
    close(ops, scene(ops, core_org))
    context = SimpleNamespace(pool=ops.hub.pool, clock=ops.hub.clock, config=SimpleNamespace(device_online_seconds=120))
    github, scope = GitHub(), scope_of(ops.scene.org, NAME)

    def frames() -> list[tuple[str, str | None]]:
        found = [item for item in published.items() if item.frame == watch.FRAME]
        published.clear()
        for item in found:
            contracts_registry().validate("ws/sse/pr_watch.json", item.data)
        return sorted((item.data["tag"], (item.data["untold"] or {}).get("read", {}).get("code")) for item in found)

    def again(seconds: int = linked.RECHECK_OPEN_S + 1) -> None:
        ops.hub.clock.advance(seconds)
        assert job(ops, github, scope) == 0

    published.clear()
    github.refusal = REFUSALS["forbidden"]
    again(0)
    assert frames() == []  # within the bound: nothing shown yet
    ops.hub.clock.advance(watch.BOUND_S + 1)
    assert jobs.pr_watch_untold(context) == 2
    assert frames() == sorted([(TAG, "forbidden"), (OTHER, "forbidden")])
    assert sorted((row[2], row[3]) for row in audit_rows(ops.desk, watch.AUDIT)) == sorted(
        (tag, {"epoch": 1, "event": "untold", "reason": "reader"}) for tag in (TAG, OTHER)
    )
    assert jobs.pr_watch_untold(context) == 0  # once per reason
    assert frames() == []
    github.refusal = REFUSALS["not_found"]
    again()
    assert frames() == sorted([(TAG, "not_found"), (OTHER, "not_found")])
    again()  # the same cause again: nothing shown changes
    assert frames() == []
    github.refusal, github.answers = None, {544: ("OPEN", at(ops)), 614: ("OPEN", at(ops))}
    again()
    assert frames() == sorted([(TAG, None), (OTHER, None)])
    assert len(audit_rows(ops.desk, watch.AUDIT)) == 2


def test_every_changed_cause_past_the_bound_is_framed(
    ops: Ops, core_org: CoreOrg, published: publish.MemoryPublisher
) -> None:
    """Review 1 of 1adfe8f5, defect 2: a pass frames the changed or cleared cause of every link past the bound, none
    dropped - here 300 links whose tags all name one pull request (one number of one query), more than the 250 frames
    a pass used to send, beside the scene's two links still within the bound."""
    task = scene(ops, core_org)
    close(ops, task)
    many = 300
    tag = "substr(md5(i::text) || md5((i + 7)::text), 1, 42) || 'A'"
    ops.desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, linked_by, created_at)"
        f" SELECT %s, 1, {tag}, %s, %s, %s FROM generate_series(1, %s) i",
        ops.scene.wg,
        task,
        ops.scene.writer.id,
        at(ops, -watch.BOUND_S - 60),
        many,
    )
    ops.desk.execute(
        "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at)"
        f" SELECT %s, 1, {tag}, %s, %s, 614, 'device', %s FROM generate_series(1, %s) i",
        ops.scene.wg,
        ops.scene.org,
        NAME,
        at(ops),
        many,
    )
    github, scope = GitHub(), scope_of(ops.scene.org, NAME)

    def codes() -> list[str | None]:
        found = [item.data for item in published.items() if item.frame == watch.FRAME]
        published.clear()
        return [(data["untold"] or {}).get("read", {}).get("code") for data in found]

    published.clear()
    github.refusal = REFUSALS["forbidden"]
    assert job(ops, github, scope) == 0
    assert codes() == ["forbidden"] * many  # the cause appears: every link past the bound, not the scene's two
    ops.hub.clock.advance(linked.RECHECK_OPEN_S + 1)
    github.refusal, github.answers = None, {544: ("OPEN", at(ops)), 614: ("OPEN", at(ops))}
    assert job(ops, github, scope) == 0
    assert codes() == [None] * many  # the cause goes: every one of them again


def test_the_frames_of_a_changed_cause_follow_the_commit_of_their_repository(
    ops: Ops, core_org: CoreOrg, published: publish.MemoryPublisher
) -> None:
    """Review 1 of #4630: the frames of the causes a pass recorded waited for the read of every repository and were
    lost when a later read raised. Here the pass reads two repositories: the frames of the first one's links are sent
    when the read of the second one begins, and that read, which raises, takes none of them along."""
    task = scene(ops, core_org)
    close(ops, task)
    later = "example-org/z-read-after"  # claimed after the scene's repository, by its name
    third = context.pr_link_tag(context.pr_link_key(WK), later, 7)
    ops.desk.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, linked_by, created_at) VALUES (%s, 1, %s, %s, %s, %s)",
        ops.scene.wg,
        third,
        task,
        ops.scene.writer.id,
        at(ops),
    )
    ops.desk.execute(
        "INSERT INTO hub.pr_link_pull (wg_id, epoch, tag, org_id, repo, number, source, named_at)"
        " VALUES (%s, 1, %s, %s, %s, 7, 'device', %s)",
        ops.scene.wg,
        third,
        ops.scene.org,
        later,
        at(ops),
    )
    ops.hub.clock.advance(watch.BOUND_S + 1)  # every link is past the bound, so its cause is shown at once

    def sent() -> list[tuple[str, str | None]]:
        found = [item.data for item in published.items() if item.frame == watch.FRAME]
        return sorted((data["tag"], (data["untold"] or {}).get("read", {}).get("code")) for data in found)

    begun: list[list[tuple[str, str | None]]] = []

    class Raising(GitHub):
        async def graphql(self, query: str, variables: dict[str, Any]) -> GraphQLAnswer:
            if f"{variables['owner']}/{variables['name']}" == later:
                begun.append(sent())
                raise RuntimeError("the read of the next repository failed")
            return await super().graphql(query, variables)

    github = Raising()
    github.refusal = REFUSALS["forbidden"]
    published.clear()
    with pytest.raises(RuntimeError, match="the read of the next repository failed"):
        job(ops, github, scope_of(ops.scene.org, NAME, later))
    assert github.asked == [(NAME, [544, 614])]
    assert begun == [sorted([(TAG, "forbidden"), (OTHER, "forbidden")])]
    assert sent() == begun[0]


def test_a_rejected_older_answer_leaves_a_later_claim_s_mark(ops: Ops, core_org: CoreOrg) -> None:
    """Review 2 of 71576f03, defect 2: an answer clears the mark and the cause only together with being accepted. With
    two claims of one row, the first claim's answer older than the stored state is rejected and leaves the second
    claim's mark, so the second claim's failure records its cause and the stored `closed` does not settle; an answer
    exactly as old as the stored state confirms it only for its own claim: the first claim's changes nothing, the
    second claim's clears its cause."""
    close(ops, scene(ops, core_org))
    start, interval = at(ops), linked.RECHECK_CLOSED_S + 1
    stored = [linked.Read(544, "closed", start), linked.Read(614, "closed", start)]
    first, second = uuid4(), uuid4()
    with transaction(ops.hub.pool) as connection:
        mark = uuid4()
        linked.claim(connection, ops.scene.org, start, mark=mark)
        assert linked.store_reads(connection, ops.scene.org, NAME, stored, start, mark=mark) == 2
        assert linked.claim(connection, ops.scene.org, at(ops, interval), mark=first) == [(NAME, [544, 614])]
    with transaction(ops.hub.pool) as connection:
        assert linked.claim(connection, ops.scene.org, at(ops, 2 * interval), mark=second) == [(NAME, [544, 614])]
        older = [linked.Read(614, "open", start - timedelta(seconds=1))]
        assert linked.store_reads(connection, ops.scene.org, NAME, older, at(ops, 2 * interval), mark=first) == 0
        failed = [linked.Read(544, error="failed"), linked.Read(614, error="failed")]
        linked.store_reads(connection, ops.scene.org, NAME, failed, at(ops, 2 * interval), mark=second)
    assert named(ops) == [(544, "device", "closed", "failed"), (614, "device", "closed", "failed")]
    with transaction(ops.hub.pool) as connection:
        assert linked.settle(connection, at(ops, 2 * interval)) == []
        # exactly as old: the first claim's confirmation changes nothing, the second claim's clears its cause
        assert linked.store_reads(connection, ops.scene.org, NAME, stored, at(ops, 2 * interval), mark=first) == 0
    assert [row[3] for row in named(ops)] == ["failed", "failed"]
    with transaction(ops.hub.pool) as connection:
        assert linked.store_reads(connection, ops.scene.org, NAME, stored, at(ops, 2 * interval), mark=second) == 2
    assert named(ops) == [(544, "device", "closed", None), (614, "device", "closed", None)]
    assert job(ops, None, None) == 2
    assert going(ops)[0] == []


def test_a_rename_that_clears_a_cause_sends_the_frame(
    ops: Ops, core_org: CoreOrg, published: publish.MemoryPublisher
) -> None:
    """A member's other number clears the old pull request's cause and sets the link `checking` again: an open page
    gets the link's `pr_watch` frame without the cause at once, not only on its next load."""
    close(ops, scene(ops, core_org, unnamed=(614,)))
    ops.desk.execute("UPDATE hub.pr_link SET created_at = %s", at(ops, -watch.BOUND_S - 60))
    path = f"/v1/workgroups/{ops.scene.wg}/pr-links/pulls"

    def name(number: int) -> None:
        body = {"items": [{"epoch": 1, "tag": OTHER, "repo": REPO, "number": number}]}
        assert error(ops.scene.writer.browser.post(path, json=body))[1]["named"] == 1

    name(614)
    ops.desk.execute("UPDATE hub.pr_link_pull SET read_error = 'not_found', tried_at = now() WHERE number = 614")
    published.clear()
    name(615)
    frames = [item.data for item in published.items() if item.frame == watch.FRAME]
    assert [(data["tag"], data["untold"]) for data in frames] == [(OTHER, None)]
    contracts_registry().validate("ws/sse/pr_watch.json", frames[0])


def test_a_delivery_that_clears_a_cause_sends_the_frame(ops: Ops, core_org: CoreOrg) -> None:
    """A `pull_request` delivery that clears a recorded cause without ending the pull request queues the link's
    `pr_watch` frame without the cause, sent after the relay's commit."""
    close(ops, scene(ops, core_org))
    ops.desk.execute("UPDATE hub.pr_link SET created_at = %s", at(ops, -watch.BOUND_S - 60))
    ops.desk.execute("UPDATE hub.pr_link_pull SET read_error = 'failed', tried_at = now()")
    ops.desk.execute(
        "INSERT INTO hub.installation_reach (org_id, repos, read_at) VALUES (%s, %s, %s)",
        ops.scene.org,
        [NAME],
        at(ops),
    )
    stamp = at(ops).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = {
        "repository": {"full_name": REPO},
        "pull_request": {"number": 614, "state": "open", "merged": False, "updated_at": stamp},
    }
    with transaction(ops.hub.pool) as connection:
        reads = handoff.hand_off_safely(connection, "pull_request", payload, 1, at(ops))
    assert isinstance(reads, handoff.Reads)
    frames = reads.frames.frames
    assert [(frame[1], frame[2]["tag"], frame[2]["untold"]) for frame in frames] == [("pr_watch", OTHER, None)]
    handoff.enqueue(reads, queue=DirtyQueue())  # after the commit, with the reads: the frames go
    assert reads.frames.frames == []
    assert named(ops) == [(544, "device", None, "failed"), (614, "device", "open", None)]


def concurrently(
    ops: Ops,
    monkeypatch: pytest.MonkeyPatch,
    first: Callable[[psycopg.Connection[Any]], Any],
    second: Callable[..., Any],
) -> tuple[Any, list[BaseException]]:
    """Run `first` (a member's request) on a plain connection; once it holds its naming rows (`linked._named_all`),
    start `second` on another plain connection and go on only once `second` waits for a lock or has ended (`Side`).
    Plain connections: their waits for each other are the test's own scene, not hub statements the statement budget
    measures. `first`'s result and every failure of both (a deadlock aborts one of them)."""
    dsn = dsn_of(ops)
    failures: list[BaseException] = []
    original, calls = linked._named_all, []
    other = Side(dsn, second, failures)

    def holding(connection: Any, wg_id: Any, items: Any) -> Any:
        found = original(connection, wg_id, items)
        calls.append(items)
        if len(calls) == 1:  # the request holds its naming rows (and the names lock): the second starts now
            other.start_and_wait()
        return found

    monkeypatch.setattr(linked, "_named_all", holding)
    result = None
    try:
        with psycopg.connect(dsn) as connection, connection.transaction():
            connection.execute("SET LOCAL lock_timeout = '5s'")
            result = first(connection)
    except BaseException as caught:
        failures.append(caught)
    other.join()
    monkeypatch.setattr(linked, "_named_all", original)
    return result, failures


def dsn_of(ops: Ops) -> str:
    """The connection string of the hub's own role with its password, which `info.dsn` leaves out: a server that asks
    the client for one (the container of `platform-runner.yml` seen from outside it) refuses a connection without."""
    with ops.hub.pool.connection() as connection:
        return make_conninfo(connection.info.dsn, password=connection.info.password)


def test_an_involvement_report_holds_no_names_lock_while_its_link_insert_waits(ops: Ops, core_org: CoreOrg) -> None:
    """Review 1 of 83873638, finding 1: a person's link of a tag inserts its row before it takes the audit lock
    (develop's `store._link`); a device's involvement report of the same tag with `pull` takes the audit lock, then
    inserts the link and waits for that uncommitted row. While it waits it holds no names lock, so no writer of the
    naming rows waits with it - before, it named the pull request first and held `NAMES_LOCK` through the wait (and
    through the deadlock with the person's link that waits for the audit lock, until PostgreSQL ended one of them)."""
    core_org(ops.scene.org)
    task, session = ops.session()
    tag, number = linked_tag(731), 731
    operation = done(ops, session, "github.create_pull_request")
    person = psycopg.connect(dsn_of(ops))
    person.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, linked_by, created_at) VALUES (%s, 1, %s, %s, %s, now())",
        (ops.scene.wg, tag, task, ops.scene.writer.id),
    )
    holder = int(person.execute("SELECT pg_backend_pid()").fetchone()[0])  # type: ignore[index]
    answers: list[tuple[int, Any]] = []
    report = threading.Thread(
        target=lambda: answers.append(
            involve(ops, session, operation, "created", tag=tag, pull={"repo": REPO, "number": number})
        )
    )
    report.start()
    names_held = None
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            waiting = ops.desk.rows(
                "SELECT count(*) FROM pg_stat_activity WHERE %s = ANY(pg_blocking_pids(pid))", holder
            )[0][0]
            if waiting:
                names_held = ops.desk.rows(
                    "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND granted AND classid = 0"
                    " AND objid = %s AND objsubid = 1"
                    # only this test's database: the workers of a run share one server (platform-runner.yml)
                    " AND database = (SELECT oid FROM pg_database WHERE datname = current_database())",
                    linked.NAMES_LOCK,
                )[0][0]
                break
            time.sleep(0.001)
    finally:
        person.rollback()  # the person's link goes: the report's insert goes on at once
        person.close()
        report.join(30)
    assert names_held == 0  # the report waited for the link's row without the names lock
    assert answers == [(200, {"replayed": False})]
    assert ops.desk.rows("SELECT number, source FROM hub.pr_link_pull WHERE tag = %s", tag) == [(number, "device")]


class Side:
    """`run` on a plain connection of its own in a thread, in one transaction under a lock timeout of 5 s; its failure
    goes into `failures`. `start_and_wait` starts it and returns once its backend waits for a lock another transaction
    holds (`pg_blocking_pids`) or it has ended - a real signal, never a fixed sleep."""

    def __init__(self, dsn: str, run: Callable[..., Any], failures: list[BaseException]) -> None:
        self.dsn, self.run, self.failures = dsn, run, failures
        self.pid: int | None = None
        self.thread = threading.Thread(target=self._main)

    def _main(self) -> None:
        try:
            with psycopg.connect(self.dsn) as connection, connection.transaction():
                self.pid = connection.info.backend_pid
                connection.execute("SET LOCAL lock_timeout = '5s'")
                self.run(connection)
        except BaseException as caught:
            self.failures.append(caught)

    def start_and_wait(self) -> None:
        self.thread.start()
        with psycopg.connect(self.dsn, autocommit=True) as monitor:
            deadline = time.monotonic() + 10
            while self.thread.is_alive() and time.monotonic() < deadline:
                if self.pid is not None:
                    found = monitor.execute("SELECT cardinality(pg_blocking_pids(%s)) > 0", (self.pid,)).fetchone()
                    if found is not None and found[0]:
                        return
                time.sleep(0.01)

    def join(self) -> None:
        self.thread.join(15)


def reversed_request(ops: Ops) -> list[linked.Naming]:
    """A member's request naming the scene's two links as stored, in reverse key order."""
    rows = ops.desk.rows('SELECT tag, repo, number FROM hub.pr_link_pull ORDER BY tag COLLATE "C" DESC')
    return [linked.Naming(1, tag, repo, number) for tag, repo, number in rows]


@pytest.mark.parametrize("step", ["store_reads", "claim", "hold_reads"])
def test_a_members_request_and_the_job_take_the_naming_rows_in_key_order(
    ops: Ops, core_org: CoreOrg, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """Review 2 of 94248fbe and Review 1 of 8d897b26: a member's request in reverse key order against the job's
    `store_reads`, `claim` and `hold_reads` (across two repositories, the higher key's first), which write several
    naming rows in several statements: under the names lock the later one waits for the earlier one and both commit -
    before, each held one row and waited for the other's (a deadlock that aborted one of them)."""
    close(ops, scene(ops, core_org, unnamed=(544, 614)))
    path = f"/v1/workgroups/{ops.scene.wg}/pr-links/pulls"
    names = [
        {"epoch": 1, "tag": TAG, "repo": REPO, "number": 544},
        {"epoch": 1, "tag": OTHER, "repo": REPO, "number": 614},
    ]
    assert error(ops.scene.writer.browser.post(path, json={"items": names}))[1]["named"] == 2
    (low, _), (high, _) = sorted([(TAG, 544), (OTHER, 614)])
    mark = uuid4()
    if step != "store_reads":  # the job writes repository by repository: the lower key's repository first, while
        # the request (in reverse key order) takes the higher key first
        ops.desk.execute("UPDATE hub.pr_link_pull SET repo = 'a-org/first' WHERE tag = %s", low)
        ops.desk.execute("UPDATE hub.pr_link_pull SET repo = 'z-org/last' WHERE tag = %s", high)
    if step != "claim":  # the job's claim before its read or hold
        with transaction(ops.hub.pool) as connection:
            assert linked.claim(connection, ops.scene.org, at(ops), mark=mark)
    numbers = dict(ops.desk.rows("SELECT tag, number FROM hub.pr_link_pull"))
    request = reversed_request(ops)

    def job(connection: psycopg.Connection[Any]) -> None:
        if step == "claim":
            assert len(linked.claim(connection, ops.scene.org, at(ops), mark=uuid4())) == 2
        elif step == "hold_reads":
            work = [("a-org/first", [numbers[low]]), ("z-org/last", [numbers[high]])]
            github = GitHub()
            github.guard.hold(at(ops, 600).timestamp())
            linked.hold_reads(connection, ops.scene.org, work, cast(GitHubApp, github), at(ops), mark=mark)
        else:  # the lower key's failure is written first (`not_found` before `failed`)
            reads = [linked.Read(numbers[low], error="not_found"), linked.Read(numbers[high], error="failed")]
            linked.store_reads(connection, ops.scene.org, NAME, reads, at(ops), mark=mark)

    def member(connection: psycopg.Connection[Any]) -> dict[str, int]:
        return linked.named_by_member(connection, UUID(ops.scene.writer.id), UUID(ops.scene.wg), request, now=at(ops))

    counts, failures = concurrently(ops, monkeypatch, member, job)
    assert failures == []
    assert counts == {"named": 0, "unchanged": 2, "kept": 0, "no_link": 0}
    kept = dict(
        ops.desk.rows("SELECT tag, COALESCE(read_error, '') || ':' || (tried_at IS NOT NULL) FROM hub.pr_link_pull")
    )
    if step == "claim":
        assert kept == {low: ":true", high: ":true"}
    elif step == "hold_reads":
        assert kept == {low: "rate_limited:true", high: "rate_limited:true"}
    else:
        assert kept == {low: "not_found:true", high: "failed:true"}


@pytest.mark.parametrize("existing", [True, False])
def test_two_members_requests_over_the_same_links_in_opposite_order(
    ops: Ops, core_org: CoreOrg, monkeypatch: pytest.MonkeyPatch, existing: bool
) -> None:
    """Two members' requests over the same two links in opposite order, once with existing naming rows (each locks
    them) and once with new ones (each inserts them): both commit - each locks the same links `FOR UPDATE` in one
    statement in key order before any other lock, so one waits for the other before it holds any naming row. This
    shows the order of two requests, not the names lock: it stays green without it (that is
    `test_every_writer_of_the_naming_rows_holds_the_names_lock`)."""
    close(ops, scene(ops, core_org, unnamed=(544, 614)))
    forward = [linked.Naming(1, TAG, REPO, 544), linked.Naming(1, OTHER, REPO, 614)]
    if existing:
        with transaction(ops.hub.pool) as connection:
            linked.named_by_member(connection, UUID(ops.scene.writer.id), UUID(ops.scene.wg), forward, now=at(ops))
    user, wg = UUID(ops.scene.writer.id), UUID(ops.scene.wg)
    answers: list[dict[str, int]] = []

    def one(connection: psycopg.Connection[Any]) -> dict[str, int]:
        return linked.named_by_member(connection, user, wg, forward, now=at(ops))

    def other(connection: psycopg.Connection[Any]) -> None:
        answers.append(linked.named_by_member(connection, user, wg, list(reversed(forward)), now=at(ops)))

    counts, failures = concurrently(ops, monkeypatch, one, other)
    assert failures == []
    named_now = 0 if existing else 2
    assert counts == {"named": named_now, "unchanged": 2 - named_now, "kept": 0, "no_link": 0}
    assert answers == [{"named": 0, "unchanged": 2, "kept": 0, "no_link": 0}]
    assert named(ops) == [(544, "member", None, None), (614, "member", None, None)]


def test_a_naming_row_committed_during_a_job_transaction_waits_for_it(ops: Ops, core_org: CoreOrg) -> None:
    """Review 1 of 8d897b26, defect 2: a new naming row of a pull request the job's transaction holds rows of, and a
    delivery of that pull request, both started while the job's transaction runs, wait for it under the names lock and
    every transaction commits - before, the new row (a lower key) committed at once, the delivery locked it and waited
    for the job's higher key, and the job's next statement waited for the delivery's row (a deadlock)."""
    close(ops, scene(ops, core_org, unnamed=(544, 614)))
    (low, _), (high, _) = sorted([(TAG, 544), (OTHER, 614)])
    with transaction(ops.hub.pool) as connection:
        linked.name(
            connection,
            link=(UUID(ops.scene.wg), 1, high),
            org_id=ops.scene.org,
            pull=(REPO, 614),
            source="device",
            by=None,
            now=at(ops),
        )
    dsn, mark = dsn_of(ops), uuid4()
    failures: list[BaseException] = []

    def insert(connection: psycopg.Connection[Any]) -> None:
        linked.name(
            connection,
            link=(UUID(ops.scene.wg), 1, low),
            org_id=ops.scene.org,
            pull=(REPO, 614),
            source="device",
            by=None,
            now=at(ops),
        )

    def deliver(connection: psycopg.Connection[Any]) -> None:
        stamp = at(ops, 60).isoformat()
        payload = {"pull_request": {"number": 614, "state": "closed", "merged": True, "updated_at": stamp}}
        linked.from_delivery(connection, [ops.scene.org], REPO, payload, at(ops))

    sides = [Side(dsn, insert, failures), Side(dsn, deliver, failures)]
    try:
        with psycopg.connect(dsn) as job, job.transaction():
            job.execute("SET LOCAL lock_timeout = '5s'")
            assert linked.claim(job, ops.scene.org, at(ops), mark=mark) == [(NAME, [614])]
            for side in sides:
                side.start_and_wait()
            # the job's answer, as old as nothing stored: it writes every row of the number, the new one too
            linked.store_reads(job, ops.scene.org, NAME, [linked.Read(614, "open", at(ops))], at(ops), mark=mark)
    except BaseException as caught:
        failures.append(caught)
    for side in sides:
        side.join()
    assert failures == []
    assert ops.desk.rows("SELECT state FROM hub.pr_link_pull WHERE tag = %s", high) == [("merged",)]


def test_a_members_rename_and_a_persons_unlink_of_the_same_link(
    ops: Ops, core_org: CoreOrg, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of 8d897b26, defect 1: a member's rename and a person's unlink of the same link both commit - the
    request locks its links before the audit lock, as the unlink does, so the unlink waits for the request before it
    deletes the link (whose delete cascades to the watch row the rename writes); before, the rename held the audit
    lock and waited for the watch row the unlink's cascade held, while the unlink waited for the audit lock."""
    close(ops, scene(ops, core_org, unnamed=(544, 614)))
    user, wg = UUID(ops.scene.writer.id), UUID(ops.scene.wg)
    with transaction(ops.hub.pool) as connection:
        linked.named_by_member(connection, user, wg, [linked.Naming(1, OTHER, REPO, 614)], now=at(ops))
    ops.desk.execute(
        "UPDATE hub.pr_link SET linked_by = %s, session_id = NULL WHERE tag = %s", ops.scene.writer.id, OTHER
    )
    ops.desk.execute(
        "INSERT INTO hub.pr_link_watch (wg_id, epoch, tag, state, checked_at, polled_at) VALUES (%s, 1, %s, 'merged',"
        " now(), now())",
        ops.scene.wg,
        OTHER,
    )

    def rename(connection: psycopg.Connection[Any]) -> dict[str, int]:
        return linked.named_by_member(connection, user, wg, [linked.Naming(1, OTHER, REPO, 615)], now=at(ops))

    def unlink(connection: psycopg.Connection[Any]) -> None:
        context_store.unlink(connection, user, wg, epoch=1, tag=OTHER, now=at(ops))

    counts, failures = concurrently(ops, monkeypatch, rename, unlink)
    assert failures == []
    assert counts == {"named": 1, "unchanged": 0, "kept": 0, "no_link": 0}
    assert ops.desk.rows("SELECT count(*) FROM hub.pr_link WHERE tag = %s", OTHER) == [(0,)]


_GUARD = """
CREATE OR REPLACE FUNCTION hub.test_names_lock_held() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid()
                 AND granted AND classid = 0 AND objid = %(key)s AND objsubid = 1) THEN
    RAISE EXCEPTION 'hub.pr_link_pull written without the names lock';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER test_names_lock_held BEFORE INSERT OR UPDATE ON hub.pr_link_pull
  FOR EACH ROW EXECUTE FUNCTION hub.test_names_lock_held();
"""
"""A trigger of this test only: a row of `hub.pr_link_pull` written by a transaction that does not hold the names lock
(`linked.NAMES_LOCK`, one bigint key: class 0, object the key, subid 1 in `pg_locks`) fails the write."""


def test_every_writer_of_the_naming_rows_holds_the_names_lock(
    ops: Ops, core_org: CoreOrg, migrated_db: HubDatabase
) -> None:
    """Review 1 of 5bd7dc3a: every writer of `hub.pr_link_pull` holds the names lock when it writes - a device's name, a
    member's first name and rename, a delivery, the job's claim, an answer, a failure, a hold, `unreadable` and
    `spread` (Review 1 of cfcaa94e). A
    trigger of the test database refuses a write without the lock, so taking away any one call of `linked.lock_names`
    fails here at that writer's first write (the guard of the whole kind; each call was removed once to see it
    red)."""
    close(ops, scene(ops, core_org, unnamed=(544, 614)))
    assert linked.NAMES_LOCK < 2**32
    owner = psycopg.connect(migrated_db.owner_url, autocommit=True)
    owner.execute(_GUARD.replace("%(key)s", str(linked.NAMES_LOCK)))
    user, wg, org, now = UUID(ops.scene.writer.id), UUID(ops.scene.wg), ops.scene.org, at(ops)
    github = GitHub()
    github.guard.hold(at(ops, 600).timestamp())

    try:  # each writer in a transaction of its own on the hub's pool, as the hub runs it
        with transaction(ops.hub.pool) as connection:  # a device's name: a new row
            linked.name(connection, link=(wg, 1, TAG), org_id=org, pull=(REPO, 544), source="device", by=None, now=now)
        with transaction(ops.hub.pool) as connection:  # a member's first name, then its rename
            linked.named_by_member(connection, user, wg, [linked.Naming(1, OTHER, REPO, 614)], now=now)
        with transaction(ops.hub.pool) as connection:
            linked.named_by_member(connection, user, wg, [linked.Naming(1, OTHER, REPO, 615)], now=now)
        with transaction(ops.hub.pool) as connection:  # the job's claim and a failure of its read
            mark = uuid4()
            assert linked.claim(connection, org, now, mark=mark)
        with transaction(ops.hub.pool) as connection:
            linked.store_reads(connection, org, NAME, [linked.Read(544, error="failed")], now, mark=mark)
        with transaction(ops.hub.pool) as connection:  # a hold of the same claim
            linked.hold_reads(connection, org, [(NAME, [544, 615])], cast(GitHubApp, github), now, mark=mark)
        with transaction(ops.hub.pool) as connection:  # an answer
            linked.store_reads(connection, org, NAME, [linked.Read(615, "open", now)], now, mark=mark)
        with transaction(ops.hub.pool) as connection:  # a delivery
            stamp = at(ops, 60).isoformat()
            payload = {"pull_request": {"number": 544, "state": "closed", "merged": True, "updated_at": stamp}}
            assert linked.from_delivery(connection, [org], REPO, payload, now) == 1
        with transaction(ops.hub.pool) as connection:  # the scene: the renamed row becomes another organization's
            linked.lock_names(connection)
            connection.execute(
                "UPDATE hub.pr_link_pull SET org_id = %s, tried_at = NULL WHERE tag = %s", (new_id(), OTHER)
            )
        with transaction(ops.hub.pool) as connection:  # `unreadable` on another organization's row
            causes: list[linked.Link] = []
            linked.unreadable(connection, org, "not_installed", now, own=False, causes=causes)
            assert len(causes) == 1
        assert named(ops) == [(544, "device", "merged", None), (615, "member", "open", "not_installed")]
        # the scene: the second link loses its name and is marked same with the first, then `spread` names it
        owner.execute("DELETE FROM hub.pr_link_pull WHERE tag = %s", (OTHER,))  # the hub's role has no DELETE there
        ops.desk.execute("UPDATE hub.pr_link SET same_epoch = 1, same_tag = %s WHERE tag = %s", TAG, OTHER)
        with transaction(ops.hub.pool) as connection:
            assert linked.spread(connection, now) == 1
    finally:
        owner.execute("DROP TRIGGER test_names_lock_held ON hub.pr_link_pull")
        owner.execute("DROP FUNCTION hub.test_names_lock_held()")
        owner.close()
    assert ops.desk.rows("SELECT tag, number, source FROM hub.pr_link_pull ORDER BY tag") == sorted(
        [(TAG, 544, "device"), (OTHER, 544, "device")]
    )


WRITERS = (
    "rename",
    "same",
    "device",
    "delivery",
    "claim_store",
    "claim_hold",
    "unreadable",
    "settle",
    "unlink",
    "spread",
)
"""The writers `test_every_writer_against_every_other_in_random_order` lets run against each other."""


def test_every_writer_against_every_other_in_random_order(ops: Ops, core_org: CoreOrg) -> None:
    """Review 1 of 8d897b26: every writer of the naming rows, the links and the watch rows this pull request adds or
    joins - a member's rename and name, a device's name, a delivery, the job's claim with its read or hold,
    `unreadable`, the settling, a person's unlink and `spread` - runs against the others on the same few links, all
    started together, in an order from fixed seeds; none may fail, a deadlock above all."""
    close(ops, scene(ops, core_org, unnamed=(544, 614)))
    user, wg = UUID(ops.scene.writer.id), UUID(ops.scene.wg)
    with transaction(ops.hub.pool) as connection:
        linked.named_by_member(
            connection, user, wg, [linked.Naming(1, TAG, REPO, 544), linked.Naming(1, OTHER, REPO, 614)], now=at(ops)
        )
    ops.desk.execute(
        "UPDATE hub.pr_link SET linked_by = %s, session_id = NULL WHERE tag = %s", ops.scene.writer.id, OTHER
    )
    [(saved,)] = ops.desk.rows("SELECT to_jsonb(l) FROM hub.pr_link l WHERE tag = %s", OTHER)
    writers = Writers(ops)
    started = time.monotonic()
    for seed in range(40):
        chosen = random.Random(seed).sample(WRITERS, 4)
        failures = writers.round(chosen, seed)
        assert failures == [], (seed, chosen, failures)
        if not ops.desk.rows("SELECT 1 FROM hub.pr_link WHERE tag = %s", OTHER):
            ops.desk.execute(
                "INSERT INTO hub.pr_link SELECT (jsonb_populate_record(NULL::hub.pr_link, %s::jsonb)).*",
                json.dumps(saved),
            )
    assert time.monotonic() - started < 60


class Writers:
    """The writers of `test_every_writer_against_every_other_in_random_order` on the scene's links, each in a
    transaction of its own on a plain connection; `round` starts them together."""

    def __init__(self, ops: Ops) -> None:
        self.ops, self.dsn = ops, dsn_of(ops)
        self.user, self.wg, self.org = UUID(ops.scene.writer.id), UUID(ops.scene.wg), ops.scene.org
        self.app = GitHub()
        self.app.guard.hold(at(ops, 600).timestamp())

    def round(self, chosen: list[str], seed: int) -> list[BaseException]:
        failures: list[BaseException] = []
        barrier = threading.Barrier(len(chosen))

        def each(kind: str) -> None:
            try:
                with psycopg.connect(self.dsn) as connection, connection.transaction():
                    connection.execute("SET LOCAL lock_timeout = '5s'")
                    barrier.wait(5)
                    getattr(self, kind)(connection, seed)
            except HubError:
                pass  # an unlink of a link gone: no question of locks
            except BaseException as caught:
                failures.append(caught)

        threads = [threading.Thread(target=each, args=(kind,)) for kind in chosen]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20)
        return failures

    def rename(self, connection: psycopg.Connection[Any], seed: int) -> None:
        items = [linked.Naming(1, OTHER, REPO, 614 if seed % 2 else 615)]
        linked.named_by_member(connection, self.user, self.wg, items, now=at(self.ops, seed))

    def same(self, connection: psycopg.Connection[Any], seed: int) -> None:
        items = [linked.Naming(1, OTHER, REPO, 614), linked.Naming(1, TAG, REPO, 544)]
        linked.named_by_member(connection, self.user, self.wg, items, now=at(self.ops, seed))

    def device(self, connection: psycopg.Connection[Any], seed: int) -> None:
        link = (self.wg, 1, linked_tag(9))
        linked.name(
            connection, link=link, org_id=self.org, pull=(REPO, 614), source="device", by=None, now=at(self.ops, seed)
        )

    def delivery(self, connection: psycopg.Connection[Any], seed: int) -> None:
        now = at(self.ops, seed)
        pull = {"number": 614, "state": "closed", "merged": seed % 3 == 0, "updated_at": now.isoformat()}
        linked.from_delivery(connection, [self.org], REPO, {"pull_request": pull}, now)

    def claim_store(self, connection: psycopg.Connection[Any], seed: int) -> None:
        mark = uuid4()
        work = linked.claim(connection, self.org, at(self.ops, seed * linked.RECHECK_CLOSED_S), mark=mark)
        reads = [linked.Read(number, error="failed") for _repo, numbers in work for number in numbers]
        linked.store_reads(connection, self.org, NAME, reads, at(self.ops, seed), mark=mark)

    def claim_hold(self, connection: psycopg.Connection[Any], seed: int) -> None:
        mark = uuid4()
        work = linked.claim(connection, self.org, at(self.ops, seed * linked.RECHECK_CLOSED_S), mark=mark)
        linked.hold_reads(connection, self.org, work, cast(GitHubApp, self.app), at(self.ops, seed), mark=mark)

    def unreadable(self, connection: psycopg.Connection[Any], seed: int) -> None:
        linked.unreadable(connection, None, "not_installed", at(self.ops, seed), own=False)

    def settle(self, connection: psycopg.Connection[Any], seed: int) -> None:
        linked.settle(connection, at(self.ops, seed))

    def unlink(self, connection: psycopg.Connection[Any], seed: int) -> None:
        context_store.unlink(connection, self.user, self.wg, epoch=1, tag=OTHER, now=at(self.ops, seed))

    def spread(self, connection: psycopg.Connection[Any], seed: int) -> None:
        """The job's naming of a group's links (`linked.spread`): its read of the links and marks, and its insert
        under the names lock when it finds a candidate."""
        linked.spread(connection, at(self.ops, seed))


def test_an_older_installation_list_never_replaces_a_newer_one(ops: Ops, core_org: CoreOrg) -> None:
    """`keep_installed`: another process that keeps an older answer (or an older failed ask) later never stores it over
    the newer one."""
    core_org(ops.scene.org)
    kept = "SELECT repos, read_at, failed_at FROM hub.installation_reach WHERE org_id = %s"

    def keep(answers: int, repos: set[str], answered: datetime | None, failed: datetime | None) -> None:
        answer = github_access.Answer(
            installed=frozenset(repos),
            answers=answers,
            answered_on=None if answered is None else answered.timestamp(),
            failed_on=None if failed is None else failed.timestamp(),
        )
        linked.STATE.kept = (0, 0)
        with transaction(ops.hub.pool) as connection:
            linked.keep_installed(connection, ops.scene.org, answer)

    newer = at(ops).replace(microsecond=0)
    older = newer - timedelta(seconds=60)
    keep(1, {NAME, "example-org/more"}, newer, None)
    keep(1, {NAME}, older, None)
    assert ops.desk.rows(kept, ops.scene.org) == [(sorted([NAME, "example-org/more"]), newer, None)]
    keep(0, set(), None, newer)
    keep(0, set(), None, older)
    assert ops.desk.rows(kept, ops.scene.org) == [(sorted([NAME, "example-org/more"]), newer, newer)]


def test_the_rights_an_installation_has_in_its_repositories_are_kept_with_its_answer(
    ops: Ops, core_org: CoreOrg
) -> None:
    """Review 2 of #4995: an installation with less than the right to write contents and pull requests lists the same
    repositories (`RepositoryFacts.writes`). One whose grant nobody said is neither called read only nor writable, nor
    is any by the facts of an earlier answer (Review 2 of #5300), and the next answer replaces both lists."""
    core_org(ops.scene.org)
    repos = {"example-org/reads", "example-org/writes", "example-org/unsaid", "example-org/without"}
    fact = RepositoryFacts(1, False, False, "main")
    said: dict[str, RepositoryFacts] = {
        "example-org/reads": replace(fact, writes=False),
        "example-org/writes": replace(fact, writes=True),
        "example-org/unsaid": fact,
        "example-org/gone": replace(fact, writes=False),  # of an earlier answer
    }

    def keep(facts: dict[str, RepositoryFacts], seconds: int, facts_seconds: int | None = None) -> tuple[Any, ...]:
        now = at(ops).timestamp()
        said_on = now + (seconds if facts_seconds is None else facts_seconds)
        answer = github_access.Answer(
            installed=frozenset(repos), answers=1, answered_on=now + seconds, facts=facts, facts_on=said_on
        )
        linked.STATE.kept = (0, 0)
        with transaction(ops.hub.pool) as connection:
            linked.keep_installed(connection, ops.scene.org, answer)
        kept = "SELECT read_only, writable, writes_at = read_at FROM hub.installation_reach"
        return tuple(ops.desk.rows(kept)[0])

    assert keep(said, 0) == (["example-org/reads"], ["example-org/writes"], True)
    both = ["example-org/reads", "example-org/writes"]
    assert keep({**said, "example-org/reads": replace(fact, writes=True)}, 60) == ([], both, True)
    assert keep(said, 120, facts_seconds=60) == ([], [], True)


def test_an_answer_that_may_lack_repositories_is_kept_as_one(ops: Ops, core_org: CoreOrg) -> None:
    """Review 2 of #5535: the row says so with the answer's own time, and the next full answer takes it back."""
    core_org(ops.scene.org)
    clock = [0.0]
    answer: list[tuple[Any, ...]] = [(True, {})]
    scope = github_access.Scope(
        ops.scene.org, reach=lambda: (frozenset({NAME}), *answer[0]), clock=lambda: clock[0], wall=wall_of(ops)
    )
    kept = (
        "SELECT partial_at = read_at, partial_owners, extract(epoch FROM read_at - sure_at)::int"
        " FROM hub.installation_reach"
    )
    wall = wall_of(ops)
    for said, expected in (
        ((True, {}), (True, None, 0)),  # a source that does not say of which accounts
        ((True, {}, frozenset({"gift-org", "another-org"})), (True, ["another-org", "gift-org"], 0)),
        ((True, {}, frozenset({"", "gift-org"}), -40), (True, ["", "gift-org"], 40)),
        ((False, {}, frozenset(), 40), (None, None, 0)),  # never later than the ask itself
    ):
        answer[0] = (*said[:3], wall() + said[3]) if len(said) > 3 else said
        job(ops, GitHub(), scope)
        assert ops.desk.rows(kept) == [expected]
        clock[0] += 1000.0
        ops.hub.clock.advance(1000)


@pytest.mark.parametrize("told_here", [True, False], ids=["told here", "told to another process"])
def test_a_renamed_account_is_in_doubt_by_its_new_name_too(ops: Ops, core_org: CoreOrg, *, told_here: bool) -> None:
    """Review 2 of #5708: the account of a further installation is renamed, and GitHub does not confirm the
    installation. Red before: only the old name was in doubt, so a branch of the new one went to a fork. The next full
    answer ends it."""
    core_org(ops.scene.org)
    clock, lacking = [0.0], [frozenset({"old-org"})]
    scope = github_access.Scope(
        ops.scene.org,
        reach=lambda: (frozenset({NAME}), bool(lacking[0]), {}, lacking[0]),
        clock=lambda: clock[0],
        wall=wall_of(ops),
        renew=lambda: True,
    )

    def owners() -> Any:
        clock[0] += github_access.INSTALLED_SECONDS
        ops.hub.clock.advance(github_access.INSTALLED_SECONDS)
        job(ops, GitHub(), scope)
        return ops.desk.rows("SELECT partial_owners FROM hub.installation_reach")[0][0]

    assert owners() == ["old-org"]
    renamed = (("name", "lost", "old-org"), ("name", "gained", "new-org"))
    another = (("name", "lost", "sure-org"), ("name", "gained", "surer-org"))  # its installation is verified
    linked.installation_told((*another, *renamed) if told_here else (linked.UNSAID,))
    expected = ["new-org", "old-org"] if told_here else ["", "old-org"]
    assert [owners(), owners()] == [expected] * 2
    lacking[0] = frozenset()
    assert owners() is None
    lacking[0] = frozenset({"old-org"})
    assert owners() == ["old-org"]


def test_the_end_of_an_installation_ends_an_earlier_doubt(ops: Ops, core_org: CoreOrg) -> None:
    """Review 1 of #5708: GitHub did not confirm an installation, and then says that it ended. Red before: the doubt
    stayed, so every write was refused until the App was back instead of going to the fork."""
    core_org(ops.scene.org)
    account, now = NAME.partition("/")[0], at(ops).timestamp()
    answer = github_access.Answer(
        installed=frozenset({NAME}), answers=1, answered_on=now, partial=True, lacking=frozenset({account})
    )
    kept = "SELECT partial_at IS NULL, partial_owners, read_only FROM hub.installation_reach"
    linked.STATE.kept = (0, 0)
    with transaction(ops.hub.pool) as connection:
        linked.keep_installed(connection, ops.scene.org, answer)
    assert ops.desk.rows(kept) == [(False, [account], [])]
    with transaction(ops.hub.pool) as connection:
        linked.keep_installed(connection, ops.scene.org, replace(answer, failed_on=now + 10, ended=account))
    assert ops.desk.rows(kept) == [(True, None, [NAME])]


def test_an_answer_whose_ask_began_before_the_end_is_not_taken(ops: Ops, core_org: CoreOrg) -> None:
    """Review 1 of #5708: an ask lists the installation, then waits long for a further one; meanwhile another process
    keeps GitHub's word that it ended. Red before: the answer carried the time its ask ended and brought the rights
    back."""
    core_org(ops.scene.org)
    fact = RepositoryFacts(1, False, False, "main", writes=True)

    def reach() -> tuple[Any, ...]:
        ops.hub.clock.advance(10)
        end = github_access.Answer(failures=1, failed_on=at(ops).timestamp(), ended=NAME.partition("/")[0])
        with transaction(ops.hub.pool) as connection:
            linked.keep_installed(connection, ops.scene.org, end)
        ops.hub.clock.advance(10)
        return frozenset({NAME}), False, {NAME: fact}

    job(ops, GitHub(), github_access.Scope(ops.scene.org, reach=reach, clock=lambda: 0.0, wall=wall_of(ops)))
    assert ops.desk.rows("SELECT writable, ended_at IS NULL FROM hub.installation_reach") == [([], False)]


@pytest.mark.parametrize("account", [NAME.partition("/")[0], ""], ids=["its account is known", "after a start"])
def test_an_installation_github_ended_is_no_writer_any_more(ops: Ops, core_org: CoreOrg, account: str) -> None:
    """Review 2 of #5535: a failure of GitHub keeps the rights of the last answer, the word that the installation is
    removed or suspended takes them back at once, and it is asked no faster for it. Where the account is not known, and
    for another account's repositories, nobody knows the right. The next answer brings them back."""
    core_org(ops.scene.org)
    fact = RepositoryFacts(1, False, False, "main", writes=True)
    other = "another-org/tool"
    answers, ended, clock, asked = [True], list[str | None]([None]), [0.0], list[int]()

    def reach() -> tuple[Any, ...] | None:
        asked.append(1)
        return (frozenset({NAME, other}), False, {NAME: fact, other: fact}) if answers[0] else None

    scope = github_access.Scope(
        ops.scene.org,
        reach=reach,
        clock=lambda: clock[0],
        wall=wall_of(ops),
        renew=lambda: True,
        ended=lambda: ended[0],
    )

    def told() -> tuple[Any, ...]:
        clock[0] += github_access.INSTALLED_SECONDS
        ops.hub.clock.advance(github_access.INSTALLED_SECONDS)
        linked.installation_told(())
        job(ops, GitHub(), scope)
        return tuple(ops.desk.rows("SELECT repos, read_only, writable FROM hub.installation_reach")[0])

    both = sorted([NAME, other])
    assert told() == (both, [], both)
    answers[0] = False
    assert told() == (both, [], both)
    ended[0] = account
    assert told() == (both, [NAME] if account else [], [])
    asks = len(asked)
    job(ops, GitHub(), scope)
    assert len(asked) == asks
    answers[0], ended[0] = True, None  # the renewal that verifies it again takes the word back
    assert told() == (both, [], both)


@pytest.mark.parametrize("end_first", [True, False], ids=["the end is kept first", "the grant is kept first"])
@pytest.mark.parametrize("prior", [True, False], ids=["an earlier answer", "no row yet"])
def test_an_answer_from_before_the_end_never_brings_the_rights_back(
    ops: Ops, core_org: CoreOrg, *, prior: bool, end_first: bool
) -> None:
    """Review 2 of #5708: one process gets GitHub's grant, another one GitHub's word that the installation ended after
    it, and they keep them in either order. The rights stay taken back until an answer from after the end. Red before:
    the grant kept last restored them."""
    core_org(ops.scene.org)
    now = at(ops).timestamp()
    facts = {NAME: RepositoryFacts(1, False, False, "main", writes=True)}

    def grant(seconds: int) -> github_access.Answer:
        on = now + seconds
        return github_access.Answer(installed=frozenset({NAME}), answers=1, answered_on=on, facts=facts, facts_on=on)

    def keep(answer: github_access.Answer) -> list[str]:
        linked.STATE.kept = (0, 0)  # each of a process of its own
        with transaction(ops.hub.pool) as connection:
            linked.keep_installed(connection, ops.scene.org, answer)
        return list(ops.desk.rows("SELECT writable FROM hub.installation_reach")[0][0])

    if prior:
        assert keep(grant(10)) == [NAME]
    end = github_access.Answer(failures=1, failed_on=now + 30, ended=NAME.partition("/")[0])
    for answer in (end, grant(20)) if end_first else (grant(20), end):
        kept = keep(answer)
    assert kept == []
    # one process had both, and an answer from between them comes last
    assert keep(replace(grant(20), failures=1, failed_on=now + 50, ended=NAME.partition("/")[0])) == []
    assert keep(grant(40)) == []
    assert keep(grant(60)) == [NAME]


@pytest.mark.parametrize("told", ["never", "before", "right behind", "of another account", "of its return"])
def test_an_ended_installation_only_the_timed_ask_found_is_logged_once(
    ops: Ops, core_org: CoreOrg, caplog: pytest.LogCaptureFixture, told: str
) -> None:
    """KONZEPT E-105 point 6: GitHub suspended the installation and its delivery is lost, so the timed ask finds it and
    the hub logs it, once however often the ask fails; so is the return nobody told of, whatever was told of the end.
    Red before: the rights were taken back without a word."""
    core_org(ops.scene.org)
    account = NAME.partition("/")[0]
    fact = RepositoryFacts(1, False, False, "main", writes=True)
    facts = {NAME: fact, "another-org/tool": fact}
    ended, clock = list[str | None]([None]), [0.0]
    scope = github_access.Scope(
        ops.scene.org,
        reach=lambda: None if ended[0] else (frozenset(facts), False, facts),
        clock=lambda: clock[0],
        wall=wall_of(ops),
        renew=lambda: True,
        ended=lambda: ended[0],
    )

    def timed() -> int:
        clock[0] += github_access.INSTALLED_SECONDS
        ops.hub.clock.advance(github_access.INSTALLED_SECONDS)
        job(ops, GitHub(), scope)
        lines = [record.getMessage() for record in caplog.records if "event path" in record.getMessage()]
        assert set(lines) <= {linked.UNTOLD % (ops.scene.org, 1)}
        return len(lines)

    def suspended(name: str, way: str = "lost") -> None:
        linked.installation_told((("right", way, name), ("name", way, name)))

    assert timed() == 0
    ended[0] = account
    if told == "before":
        suspended(account)
    if told == "of another account":
        suspended("another-org")
    if told == "of its return":
        suspended(account, "gained")
    assert timed() == 0  # judged by the next pass
    if told == "right behind":
        suspended(account)
    missed = 1 if told in {"never", "of another account", "of its return"} else 0
    assert [timed(), timed()] == [missed, missed]
    ended[0] = None
    assert [timed(), timed(), timed()] == [missed, missed + 1, missed + 1]


def test_a_return_told_of_while_github_fails_is_not_called_untold(
    ops: Ops, core_org: CoreOrg, caplog: pytest.LogCaptureFixture
) -> None:
    """Review 1 of #5708: GitHub tells that the suspended installation is back, and fails when the hub asks. What was
    told waits for the next answer, so the return is not logged as one GitHub had not told of."""
    core_org(ops.scene.org)
    account = NAME.partition("/")[0]
    facts = {NAME: RepositoryFacts(1, False, False, "main", writes=True)}
    ended, renewed, clock = [False], [True], [0.0]
    scope = github_access.Scope(
        ops.scene.org,
        reach=lambda: None if ended[0] else (frozenset(facts), False, facts),
        clock=lambda: clock[0],
        wall=wall_of(ops),
        renew=lambda: renewed[0],
        ended=lambda: account if ended[0] and renewed[0] else None,  # the provider's word of this ask alone
    )

    def asked() -> tuple[Any, ...]:
        clock[0] += github_access.INSTALLED_SECONDS
        ops.hub.clock.advance(github_access.INSTALLED_SECONDS)
        job(ops, GitHub(), scope)
        return tuple(ops.desk.rows("SELECT read_only, writable FROM hub.installation_reach")[0])

    assert asked() == ([], [NAME])
    ended[0] = True
    linked.installation_told((("right", "lost", account),))
    assert asked() == ([NAME], [])
    renewed[0] = False
    linked.installation_told((("right", "gained", account),))
    assert asked() == ([NAME], [])
    ended[0], renewed[0] = False, True
    assert [asked(), asked()] == [([], [NAME])] * 2
    assert not [record for record in caplog.records if "event path" in record.getMessage()]


def test_a_change_of_an_installation_is_asked_for_and_kept_at_once(ops: Ops, core_org: CoreOrg) -> None:
    """Review 2 of #5300: an organization accepts the right to write. GitHub's delivery makes the next pass verify the
    installation again and ask it at once; a check GitHub gave no definite answer to is made again by the pass after
    it. Red before: the row kept the old right until the ask of every 300 seconds."""
    core_org(ops.scene.org)
    fact = RepositoryFacts(1, False, False, "main")
    granted = {"writes": False}
    definite = [False, True]
    renewed: list[bool] = []

    def renew() -> bool:
        renewed.append(definite.pop(0))
        if renewed[-1]:
            granted["writes"] = True
        return renewed[-1]

    scope = github_access.Scope(
        ops.scene.org,
        reach=lambda: (frozenset({NAME}), False, {NAME: replace(fact, writes=granted["writes"])}),
        clock=lambda: 0.0,
        wall=wall_of(ops),
        renew=renew,
    )
    kept = "SELECT read_only, writable FROM hub.installation_reach"
    linked.TOLD.take()
    for told, expected, asked in (
        (False, [([NAME], [])], []),
        (False, [([NAME], [])], []),  # not due: nothing is asked
        (True, [([NAME], [])], [False]),  # GitHub did not answer
        (False, [([], [NAME])], [False, True]),
        (False, [([], [NAME])], [False, True]),
    ):
        ops.hub.clock.advance(1)
        if told:
            linked.installation_told((("right", "gained", NAME.partition("/")[0]),))
        job(ops, GitHub(), scope)
        assert (ops.desk.rows(kept), renewed) == (expected, asked)
    assert linked.TOLD.take() is None


def test_an_answer_that_arrives_while_one_is_kept_is_kept_by_the_next_pass(
    ops: Ops, core_org: CoreOrg, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 2 of #5300: GitHub's next answer arrives between the read of the last one and its row. The row holds the
    names, rights and time of the one answer, never the older rights with the newer time, which no later pass of the
    same answer would correct; the next pass keeps the newer answer."""
    core_org(ops.scene.org)
    fact = RepositoryFacts(1, False, False, "main")
    more = "example-org/more"
    answers = [
        (frozenset({NAME}), False, {NAME: replace(fact, writes=False)}),
        (frozenset({NAME, more}), False, {NAME: replace(fact, writes=True), more: replace(fact, writes=False)}),
    ]
    clock = [0.0]
    scope = github_access.Scope(ops.scene.org, reach=lambda: answers.pop(0), clock=lambda: clock[0], wall=wall_of(ops))
    keep = linked.keep_installed

    def overtaken(connection: Any, org_id: str, answer: github_access.Answer) -> None:
        if answers:
            clock[0] += github_access.INSTALLED_SECONDS + 1
            ops.hub.clock.advance(1)
            scope.refresh_installed()
        keep(connection, org_id, answer)

    monkeypatch.setattr(linked, "keep_installed", overtaken)
    kept = "SELECT repos, read_only, writable, read_at, writes_at FROM hub.installation_reach"
    first = at(ops)
    job(ops, GitHub(), scope)
    assert answers == []
    assert ops.desk.rows(kept) == [([NAME], [NAME], [], first, first)]
    second = at(ops)
    job(ops, GitHub(), scope)
    assert ops.desk.rows(kept) == [([more, NAME] if more < NAME else [NAME, more], [more], [NAME], second, second)]


@pytest.mark.parametrize("change", ["a right", "a repository"])
@pytest.mark.parametrize("told", ["never", "before", "before an answer that lacks some", "right behind"])
def test_a_change_of_an_installation_only_the_timed_ask_found_is_logged(
    ops: Ops, core_org: CoreOrg, caplog: pytest.LogCaptureFixture, told: str, change: str
) -> None:
    """Review 2 of #5535 (KONZEPT E-105 point 6): the ask of every 300 seconds is the safety net of GitHub's deliveries
    about an installation. A changed answer it finds without one is a defect of the event path and logged once, by
    its number and no name; with a delivery, also one that was on its way while GitHub was asked, nothing is. Red
    before: the change was kept silently."""
    core_org(ops.scene.org)
    fact = RepositoryFacts(1, False, False, "main", writes=False)
    answers: dict[str, RepositoryFacts] = {NAME: fact}
    partial = [False]
    clock = [0.0]
    scope = github_access.Scope(
        ops.scene.org,
        reach=lambda: (frozenset(answers), partial[0], dict(answers)),
        clock=lambda: clock[0],
        wall=wall_of(ops),
    )

    def timed() -> list[str]:
        """A pass whose ask is due; what was logged of the event path so far."""
        clock[0] += github_access.INSTALLED_SECONDS
        ops.hub.clock.advance(github_access.INSTALLED_SECONDS)
        job(ops, GitHub(), scope)
        return [record.getMessage() for record in caplog.records if "event path" in record.getMessage()]

    assert timed() == []  # the first answer of the process
    assert timed() == []  # nothing changed
    partial[0], kept = True, dict(answers)
    answers.clear()
    assert timed() == []  # an answer that may lack repositories is not judged
    partial[0] = False
    answers.update(kept)
    assert timed() == []
    if change == "a right":
        answers[NAME] = replace(fact, writes=True)
        tells = ("right", "gained", NAME.partition("/")[0])
    else:
        answers["example-org/more"] = fact
        tells = ("name", "gained", "example-org/more")
    if told.startswith("before"):
        linked.installation_told((tells,))
    if told == "before an answer that lacks some":
        partial[0] = True
        assert timed() == []
        partial[0] = False
    assert timed() == []  # judged by the next pass
    rows = ops.desk.rows("SELECT repos, writable FROM hub.installation_reach")
    assert rows == [([NAME], [NAME]) if change == "a right" else (sorted([NAME, "example-org/more"]), [])]
    if told == "right behind":
        linked.installation_told((tells,))
    expected = [linked.UNTOLD % (ops.scene.org, 1)] if told == "never" else []
    assert timed() == expected
    assert timed() == expected


@pytest.mark.parametrize("when", ["before", "right behind"])
@pytest.mark.parametrize(
    "tells",
    [
        (("right", "gained", "another-org"), ("name", "gained", "another-org")),
        (("name", "gained", NAME.partition("/")[0]),),
        (("name", "gained", "example-org/more"),),
        (("right", "lost", NAME.partition("/")[0]),),
        (),
    ],
    ids=[
        "another account",
        "the names of the account",
        "another repository",
        "the opposite",
        "an action the hub does not know",
    ],
)
def test_a_delivery_about_something_else_hides_no_missed_change(
    ops: Ops, core_org: CoreOrg, caplog: pytest.LogCaptureFixture, tells: tuple[linked.Change, ...], when: str
) -> None:
    """Review 2 of #5535 (KONZEPT E-105 point 6): GitHub's delivery of an accepted right is lost and the timed ask finds
    it; a delivery about something else, before that ask or right behind it, is no word of it. Red before: any delivery
    of an installation took the warning away."""
    core_org(ops.scene.org)
    fact = RepositoryFacts(1, False, False, "main", writes=False)
    answers = {NAME: fact}
    clock = [0.0]
    scope = github_access.Scope(
        ops.scene.org,
        reach=lambda: (frozenset(answers), False, dict(answers)),
        clock=lambda: clock[0],
        wall=wall_of(ops),
    )

    def timed() -> list[str]:
        clock[0] += github_access.INSTALLED_SECONDS
        ops.hub.clock.advance(github_access.INSTALLED_SECONDS)
        job(ops, GitHub(), scope)
        return [record.getMessage() for record in caplog.records if "event path" in record.getMessage()]

    assert timed() == []
    answers[NAME] = replace(fact, writes=True)
    if when == "before":
        linked.installation_told(tells)
    assert timed() == []  # judged by the next pass
    if when == "right behind":
        linked.installation_told(tells)
    assert timed() == [linked.UNTOLD % (ops.scene.org, 1)]
    assert len(timed()) == 1


@pytest.mark.parametrize("way", ["gained", "lost"])
@pytest.mark.parametrize(
    ("what", "whom"),
    [("name", "example-org/more"), ("name", "example-org"), ("right", "example-org")],
    ids=["a repository", "the repositories of the account", "the right of the account"],
)
@pytest.mark.parametrize(
    ("order", "missed"),
    [
        ("read", 1),
        ("same read", 0),
        ("read same", 0),
        ("other read", 1),
        ("read other", 1),
        ("same other read", 1),
        ("other same read", 0),
        ("same read other", 0),
        ("other read same", 0),
        ("read same other", 0),
        ("read other same", 1),
    ],
)
def test_every_order_of_both_ways_and_the_timed_ask(
    ops: Ops,
    core_org: CoreOrg,
    caplog: pytest.LogCaptureFixture,
    *,
    order: str,
    missed: int,
    what: str,
    whom: str,
    way: str,
) -> None:
    """Review 2 of #5698 (KONZEPT E-105 point 6): the timed ask (`read`) finds a change; the delivery of the `same` way
    and one of the `other` way, as `added` for `removed`, come before it, right behind it or never. The change is logged
    unless the last delivery before the ask, or any right behind it, tells of its very way. What an `other` one right
    behind tells of may have happened after the ask, which the next answer then shows, or long before: neither is logged
    a second time. Where `other` came before `same`, the next answer decides: when the change was taken back, the two
    came in the wrong order; when it stands, one of its way before `other` was never told. Red before: `other` took the
    warning away."""
    core_org(ops.scene.org)
    more = "example-org/more"
    there = [way == "lost"]
    clock = [0.0]

    def reach() -> tuple[Any, ...]:
        facts = {NAME: RepositoryFacts(1, False, False, "main", writes=True)}
        if what == "right" or there[0]:
            facts[more] = RepositoryFacts(2, False, False, "main", writes=there[0])
        return frozenset(facts), False, facts

    scope = github_access.Scope(ops.scene.org, reach=reach, clock=lambda: clock[0], wall=wall_of(ops))

    def timed() -> int:
        clock[0] += github_access.INSTALLED_SECONDS
        ops.hub.clock.advance(github_access.INSTALLED_SECONDS)
        job(ops, GitHub(), scope)
        lines = [record.getMessage() for record in caplog.records if "event path" in record.getMessage()]
        assert set(lines) <= {linked.UNTOLD % (ops.scene.org, 1)}
        return len(lines)

    opposite = {"gained": "lost", "lost": "gained"}[way]
    before, _, behind = order.partition("read")
    assert timed() == 0
    logged = 0
    for returns in [False, True] if "other" in behind else [False]:
        there[0] = way == "lost"
        linked.STATE.known, linked.STATE.untold, linked.STATE.owed = None, frozenset(), ()
        assert timed() == logged
        there[0] = way == "gained"
        for name in before.split():
            linked.installation_told(((what, way if name == "same" else opposite, whom),))
        assert timed() == logged  # judged by the next pass
        for name in behind.split():
            linked.installation_told(((what, way if name == "same" else opposite, whom),))
        if returns:
            there[0] = way == "lost"
        logged += 0 if returns and order == "read other same" else missed
        assert [timed(), timed(), timed()] == [logged] * 3


@pytest.mark.parametrize("what", ["the right", "another name"])
def test_what_was_told_waits_for_an_answer_github_confirmed(
    ops: Ops, core_org: CoreOrg, caplog: pytest.LogCaptureFixture, what: str
) -> None:
    """Review 1 of #5698: GitHub tells of a right, and its check of the installation fails for a moment while the list
    is read, so that answer has the old right; the next one shows the new right, and nothing is logged, since it was
    told. What that answer shows all the same is told by then: the same name taken away later without a word is logged.
    Red before: the old answer used up what was told."""
    core_org(ops.scene.org)
    fact = RepositoryFacts(1, False, False, "main", writes=False)
    answers = {NAME: fact}
    more, clock, definite = "example-org/more", [0.0], [True]
    scope = github_access.Scope(
        ops.scene.org,
        reach=lambda: (frozenset(answers), False, dict(answers)),
        clock=lambda: clock[0],
        wall=wall_of(ops),
        renew=lambda: definite[0],
    )

    def timed() -> int:
        clock[0] += github_access.INSTALLED_SECONDS
        ops.hub.clock.advance(github_access.INSTALLED_SECONDS)
        job(ops, GitHub(), scope)
        return sum("event path" in record.getMessage() for record in caplog.records)

    assert timed() == 0
    definite[0] = False
    if what == "the right":
        linked.installation_told((("right", "gained", "example-org"),))
        assert timed() == 0
        definite[0], answers[NAME] = True, replace(fact, writes=True)
        assert [timed(), timed(), timed()] == [0, 0, 0]
        return
    linked.installation_told((("name", "gained", more), ("name", "lost", more), ("name", "gained", more)))
    answers[more] = fact
    assert timed() == 0
    definite[0] = True
    del answers[more]
    assert [timed(), timed(), timed()] == [0, 1, 1]


@pytest.mark.parametrize("when", ["before", "right behind"])
def test_a_change_another_process_was_told_of_is_not_called_untold(
    ops: Ops, core_org: CoreOrg, caplog: pytest.LogCaptureFixture, when: str
) -> None:
    """Review 2 of #5698: the relay of another process was told, so this one asks anew and knows only that something
    was told (`UNSAID`): it logs nothing of that answer, and the next missed change all the same."""
    core_org(ops.scene.org)
    fact = RepositoryFacts(1, False, False, "main", writes=False)
    answers = {NAME: fact}
    clock = [0.0]
    scope = github_access.Scope(
        ops.scene.org,
        reach=lambda: (frozenset(answers), False, dict(answers)),
        clock=lambda: clock[0],
        wall=wall_of(ops),
    )

    def timed() -> int:
        clock[0] += github_access.INSTALLED_SECONDS
        ops.hub.clock.advance(github_access.INSTALLED_SECONDS)
        job(ops, GitHub(), scope)
        return sum("event path" in record.getMessage() for record in caplog.records)

    assert timed() == 0
    answers[NAME] = replace(fact, writes=True)
    if when == "before":
        linked.installation_told((linked.UNSAID,))
    assert timed() == 0
    if when == "right behind":
        linked.installation_told((linked.UNSAID,))
    assert [timed(), timed()] == [0, 0]
    answers[NAME] = fact
    assert [timed(), timed(), timed()] == [0, 1, 1]


def test_a_delivery_at_any_moment_of_a_pass_is_asked_for(ops: Ops, core_org: CoreOrg) -> None:
    """Review 2 of #5535: a delivery arrives before any line of `_keep`, each once, and GitHub is asked anew after it,
    by this pass or the next. Red before: one between the look at the flag and its clearing was lost, and both passes
    asked nothing until the timer."""
    core_org(ops.scene.org)
    asked: list[int] = []

    def renew() -> bool:
        asked.append(1)
        return True

    scope = github_access.Scope(
        ops.scene.org,
        reach=lambda: (frozenset({NAME}), False, {}),
        clock=lambda: 0.0,
        wall=wall_of(ops),
        renew=renew,
    )
    code = linked._keep.__code__
    moments = sorted(
        {line for _start, _end, line in code.co_lines() if line is not None and line > code.co_firstlineno}
    )
    heard: dict[int, int] = {}

    def deliver_at(moment: int) -> Callable[..., Any]:
        def line(frame: Any, event: str, _argument: Any) -> Any:
            if event == "line" and frame.f_lineno == moment and moment not in heard:
                heard[moment] = len(asked)
                linked.installation_told(())
            return line

        return lambda frame, _event, _argument: line if frame.f_code is code else None

    for moment in moments:
        ops.hub.clock.advance(1)
        before = sys.gettrace()
        sys.settrace(deliver_at(moment))
        try:
            job(ops, GitHub(), scope)
        finally:
            sys.settrace(before)
        ops.hub.clock.advance(1)
        job(ops, GitHub(), scope)
        if moment in heard:
            assert len(asked) > heard[moment], f"a delivery before line {moment} was lost"
        linked.TOLD.take()
    assert len(heard) > 5


STEPS = (
    "claim",
    "delivery merged",
    "delivery closed",
    "delivery reopened",
    "delivery merged early",
    "delivery closed same",
    "read open",
    "read closed",
    "read merged",
    "read fails",
    "budget hold",
    "settle",
)
"""The steps; `early` is a delivery whose clock is earlier than the newest claim's but that commits after it, `same` one
whose clock equals the claim's (Review 1 of 1adfe8f5)."""
SEQUENCE_MAX = 3
"""The longest sequence of `test_every_short_sequence_ends_as_github_says`: 1,884 sequences of up to three steps (the
asked four would be 22,620 and take about a minute)."""


class World:
    """GitHub's true state of the pull request 614 and what the hub was told of it, for one sequence of steps."""

    def __init__(self, start: datetime) -> None:
        self.now = start
        self.true, self.true_at = "open", start - timedelta(hours=1)
        self.known: tuple[str, datetime] | None = None
        self.claimed = start - timedelta(seconds=1)
        """The time of the claim the next read belongs to: one before the sequence until a claim step claims."""
        self.mark = uuid4()
        """That claim's mark."""
        self.fresh = False
        """Whether the newest answer arrived after that claim."""

    def answer(self, state: str) -> datetime:
        """GitHub's `updated_at` of an answer `state`: a change GitHub made now unless the pull request is merged (a
        merge is final: then an answer of another state is an older one)."""
        if self.true == "merged" and state != "merged":
            return self.true_at - timedelta(seconds=1)
        if state != self.true:
            self.true, self.true_at = state, self.now
        return self.true_at

    def told(self, state: str, github_at: datetime) -> None:
        if self.known is None or github_at >= self.known[1]:
            self.known, self.fresh = (state, github_at), True


def play(connection: psycopg.Connection[Any], org: str, sequence: tuple[str, ...], start: datetime) -> str | None:
    """Play `sequence` on the pull request 614 with the real functions in `connection`; what went wrong, or None."""
    world, app = World(start), cast(GitHubApp, GitHub())
    linked.claim(connection, org, world.claimed, mark=world.mark)  # the claim before the sequence

    def row() -> tuple[Any, ...]:
        found = connection.execute(
            "SELECT p.read_error, w.state FROM hub.pr_link_pull p LEFT JOIN hub.pr_link_watch w ON w.wg_id = p.wg_id"
            " AND w.epoch = p.epoch AND w.tag = p.tag WHERE p.number = 614"
        ).fetchone()
        return tuple(found or ())

    for step in sequence:
        world.now += timedelta(seconds=1)
        kind, what, clock = [*step.split(" "), "", ""][:3]
        if step == "claim":
            world.now += timedelta(seconds=linked.RECHECK_CLOSED_S)
            mark = uuid4()
            if any(614 in numbers for _repo, numbers in linked.claim(connection, org, world.now, mark=mark)):
                # else the next read belongs to the earlier claim
                world.claimed, world.mark, world.fresh = world.now, mark, False
        elif kind == "delivery":
            state = "open" if what == "reopened" else what
            github_at = world.answer(state)
            pull = {
                "number": 614,
                "state": "open" if state == "open" else "closed",
                "merged": state == "merged",
                "updated_at": github_at.isoformat(),
            }
            relay = {"early": world.claimed - timedelta(seconds=30), "same": world.claimed}.get(clock, world.now)
            linked.from_delivery(connection, [org], REPO, {"pull_request": pull}, relay)
            world.told(state, github_at)
        elif step == "read fails":
            failed = [linked.Read(614, error="failed")]
            linked.store_reads(connection, org, NAME, failed, world.now, mark=world.mark)
        elif step == "budget hold":
            linked.hold_reads(connection, org, [(NAME, [614])], app, world.now, mark=world.mark)
        elif kind == "read":
            github_at = world.answer(what)
            read = [linked.Read(614, what, github_at)]
            linked.store_reads(connection, org, NAME, read, world.now, mark=world.mark)
            world.told(what, github_at)
        else:
            linked.settle(connection, world.now)
            if row()[1] in ("merged", "closed") and world.known is not None and world.known[0] == "open":
                return f"settled {row()[1]} while the newest known state is open"
        if step in ("read fails", "budget hold") and world.fresh and row()[0] is not None:
            return f"{step} hid the answer that arrived after the claim"
    # one good read of the true state and a settling
    world.now += timedelta(seconds=linked.RECHECK_CLOSED_S + 1)
    mark = uuid4()
    linked.claim(connection, org, world.now, mark=mark)
    read = [linked.Read(614, world.true, world.true_at)]
    linked.store_reads(connection, org, NAME, read, world.now, mark=mark)
    linked.settle(connection, world.now)
    ended = row()[1] in ("merged", "closed")
    if ended != (world.true in ("merged", "closed")):
        return f"the link is {row()[1]} after a good read of {world.true}"
    return None


def test_every_short_sequence_ends_as_github_says(ops: Ops, core_org: CoreOrg) -> None:
    """Review 1 of 55cfb275 and of 1adfe8f5: every sequence of up to `SEQUENCE_MAX` steps of claims, deliveries (also
    one whose clock is earlier than the claim's or equal to it), reads (answered, failed or held by the budget) and
    settlings, played with the real functions on the database (each sequence in a
    transaction rolled back after it, so they share one scene): no settling ends the link while the newest state the hub
    was told is open, no failure or hold hides an answer that arrived after its claim, and one good read of GitHub's
    true state and a settling leave the link off the open list exactly when the pull request is merged or closed."""
    close(ops, scene(ops, core_org))
    sequences = [sequence for size in range(1, SEQUENCE_MAX + 1) for sequence in itertools.product(STEPS, repeat=size)]
    assert len(sequences) == 1884
    wrong: list[tuple[tuple[str, ...], str]] = []
    with ops.hub.pool.connection() as connection:
        for sequence in sequences:
            with connection.transaction(force_rollback=True):
                found = play(connection, ops.scene.org, sequence, at(ops))
            if found is not None:
                wrong.append((sequence, found))
    assert wrong == []
    assert named(ops)[1] == (614, "device", None, None)  # every sequence was rolled back


OVERLAPS = (
    "claim 1",
    "claim 2",
    "answer 1 older",
    "answer 1 equal",
    "answer 1 newer",
    "answer 2 older",
    "answer 2 equal",
    "answer 2 newer",
    "fail 1",
    "fail 2",
    "hold 2",
    "delivery equal",
    "delivery newer",
    "settle",
)
"""The steps of `test_every_overlap_of_two_claims_keeps_the_newest_answer`: two claims of one row, each giving one
result (an answer older than, as old as or newer than the stored state, a failure, a hold), deliveries as old as or
newer than the stored state, and settlings (Review 2 of 71576f03)."""
OVERLAP_MAX = 4
"""The longest sequence of `OVERLAPS`: 1,579 valid sequences of up to four steps."""


def valid(sequence: tuple[str, ...]) -> bool:
    """Each claim at most once, each claim's one result only after it."""
    claimed: set[str] = set()
    results: set[str] = set()
    for step in sequence:
        kind, *rest = step.split(" ")
        if kind == "claim":
            if rest[0] in claimed:
                return False
            claimed.add(rest[0])
        elif kind in ("answer", "fail", "hold"):
            if rest[0] not in claimed or rest[0] in results:
                return False
            results.add(rest[0])
    return True


def overlap(connection: psycopg.Connection[Any], org: str, sequence: tuple[str, ...], start: datetime) -> str | None:
    """Play `sequence` on the pull request 614 (stored `closed`) with the real functions; what went wrong, or None. The
    rule the steps check, independent of the code: an older answer is rejected; a newer one is accepted and removes the
    cause and the mark; one exactly as old is accepted only for the claim whose mark is on the row (the newest claim,
    while no answer was accepted since it), a delivery as old as the state where it changes or clears something; a
    failure or a hold writes only for the claim whose mark is on the row."""
    play = Overlap(connection, org, start)
    for step in sequence:
        found = play.step(step)
        if found is not None:
            return found
        row = play.row()
        if (row[0] is not None, row[1]) != (play.error, play.known[0]):
            return f"after {step}: cause {row[0]}, state {row[1]}; expected cause {play.error}, state {play.known[0]}"
    # one good read of the newest state and a settling
    play.now += timedelta(seconds=linked.RECHECK_CLOSED_S + 1)
    mark = uuid4()
    linked.claim(connection, org, play.now, mark=mark)
    newest = [linked.Read(614, play.known[0], play.known[1])]
    linked.store_reads(connection, org, NAME, newest, play.now, mark=mark)
    linked.settle(connection, play.now)
    if (play.row()[2] == "closed") != (play.known[0] == "closed"):
        return f"the link is {play.row()[2]} after a good read of {play.known[0]}"
    return None


class Overlap:
    """The pull request 614 of one sequence of `overlap`, stored `closed`, and what the rule expects of it."""

    def __init__(self, connection: psycopg.Connection[Any], org: str, start: datetime) -> None:
        self.connection, self.org, self.now = connection, org, start
        self.known = ("closed", start - timedelta(hours=1))
        connection.execute(
            "UPDATE hub.pr_link_pull SET state = %s, github_at = %s, read_at = %s, claim_id = NULL, read_error = NULL,"
            " tried_at = NULL WHERE number = 614",
            (self.known[0], self.known[1], self.known[1]),
        )
        self.marks: dict[str, UUID] = {}
        self.newest: str | None = None
        """The claim whose mark the rule expects on the row while `marked`."""
        self.marked = self.error = False

    def row(self) -> tuple[Any, ...]:
        """The row's cause, state and watch state."""
        found = self.connection.execute(
            "SELECT p.read_error, p.state, w.state FROM hub.pr_link_pull p LEFT JOIN hub.pr_link_watch w"
            " ON w.wg_id = p.wg_id AND w.epoch = p.epoch AND w.tag = p.tag WHERE p.number = 614"
        ).fetchone()
        return tuple(found or ())

    def step(self, step: str) -> str | None:
        """Play one step; what went wrong, or None."""
        self.now += timedelta(seconds=1)
        kind, *rest = step.split(" ")
        if kind == "claim":
            return self.claim(rest[0])
        if kind in ("answer", "delivery"):
            self.answer(rest[0] if kind == "answer" else None, rest[-1])
            return None
        if kind in ("fail", "hold"):
            self.fail(rest[0], kind)
            return None
        return self.settle()

    def claim(self, which: str) -> str | None:
        self.now += timedelta(seconds=linked.RECHECK_CLOSED_S)
        self.marks[which] = uuid4()
        claimed = linked.claim(self.connection, self.org, self.now, mark=self.marks[which])
        if not any(614 in numbers for _repo, numbers in claimed):
            return "a claim found the row not due"
        self.newest, self.marked = which, True
        return None

    def answer(self, which: str | None, age: str) -> None:
        """An answer of the claim `which`, or a delivery (`which` None), `age` against the stored state."""
        stamp = {"older": self.known[1] - timedelta(seconds=1), "equal": self.known[1], "newer": self.now}[age]
        state = self.known[0] if age == "equal" else ("open" if self.known[0] == "closed" else "closed")
        if which is not None:
            linked.store_reads(
                self.connection, self.org, NAME, [linked.Read(614, state, stamp)], self.now, mark=self.marks[which]
            )
            accepted = age == "newer" or (age == "equal" and self.newest == which and self.marked)
        else:
            pull = {"number": 614, "state": state, "merged": False, "updated_at": stamp.isoformat()}
            linked.from_delivery(self.connection, [self.org], REPO, {"pull_request": pull}, self.now)
            accepted = age == "newer" or self.error or self.marked
        if accepted:
            self.known, self.error, self.marked = (state, stamp), False, False

    def fail(self, which: str, kind: str) -> None:
        if kind == "fail":
            failed = [linked.Read(614, error="failed")]
            linked.store_reads(self.connection, self.org, NAME, failed, self.now, mark=self.marks[which])
        else:
            app = cast(GitHubApp, GitHub())
            linked.hold_reads(self.connection, self.org, [(NAME, [614])], app, self.now, mark=self.marks[which])
        self.error = self.error or (self.newest == which and self.marked)

    def settle(self) -> str | None:
        linked.settle(self.connection, self.now)
        watched = self.row()[2]
        if self.known[0] == "open" and watched == "closed":
            return "settled closed while the newest known state is open"
        if not self.error and self.known[0] == "closed" and watched != "closed":
            return f"not settled closed by a counting closed: {watched}"
        return None


def test_every_overlap_of_two_claims_keeps_the_newest_answer(ops: Ops, core_org: CoreOrg) -> None:
    """Review 2 of 71576f03: every valid sequence of up to `OVERLAP_MAX` steps of `OVERLAPS` - two overlapping claims of
    one row, each result belonging to the first or the second, answers older than, as old as and newer than the stored
    state - played with the real functions on the database (each in a transaction rolled back after it): after every
    step the stored state and cause are exactly what the rule of `overlap` says, no settling ends the link while the
    newest state is open or leaves a counting `closed` open, and a good read of the newest state settles it as GitHub
    says."""
    close(ops, scene(ops, core_org))
    sequences = [
        sequence
        for size in range(1, OVERLAP_MAX + 1)
        for sequence in itertools.product(OVERLAPS, repeat=size)
        if valid(sequence)
    ]
    wrong: list[tuple[tuple[str, ...], str]] = []
    with ops.hub.pool.connection() as connection:
        for sequence in sequences:
            with connection.transaction(force_rollback=True):
                found = overlap(connection, ops.scene.org, sequence, at(ops))
            if found is not None:
                wrong.append((sequence, found))
    assert wrong == []
