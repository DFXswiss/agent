"""U-HUB-contexts (ADR-1316 D-2, contracts/changes/PR-LINK-PULLS.md): a linked pull request of a repository outside the
core list leaves the open list and every figure once it ended, also when its task was closed before - the hub keeps the
pull request a device's involvement row or a member names (`hub.pr_link_pull`), reads its state with its own
installation (`agent_hub.pulls.linked`) and settles the closed task's link on its watch row.

Red on develop: no `agent_hub.pulls.linked`, no `hub.pr_link_pull`; such a link stayed open for ever.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from agent_hub import github_access
from agent_hub.crypto import context
from agent_hub.db.pool import transaction
from agent_hub.operations import limits
from agent_hub.pulls import linked
from agent_hub.pulls.github_app import GitHubAppError, GraphQLAnswer, GraphQLIssue, RateGuard
from tests.platform.hub.autofix.support import without_auto_fix
from tests.platform.hub.contexts.support import WK, Checkpoints, error
from tests.platform.hub.contexts.test_pr_involvement import OTHER, REPO, TAG, done, involve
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
    linked.STATE.app, linked.STATE.scope, linked.STATE.made = None, None, False
    yield
    linked.STATE.app, linked.STATE.scope, linked.STATE.made = None, None, False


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
        self.asked: list[tuple[str, list[int]]] = []

    async def graphql(self, query: str, variables: dict[str, Any]) -> GraphQLAnswer:
        numbers = [int(found) for found in re.findall(r"p([0-9]+): pullRequest", query)]
        self.asked.append((f"{variables['owner']}/{variables['name']}", numbers))
        if self.refusal is not None:
            raise self.refusal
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


def scope_of(org: str, *installed: str) -> github_access.Scope:
    scope = github_access.Scope(org)
    scope.set_installed(frozenset(installed))
    return scope


def job(ops: Ops, github: GitHub | None, scope: github_access.Scope | None) -> int:
    """One pass of `pulls.linked` with the installation `github` bound to `scope`."""
    linked.STATE.app, linked.STATE.scope, linked.STATE.made = github, scope, True  # type: ignore[assignment]
    context = SimpleNamespace(pool=ops.hub.pool, clock=ops.hub.clock, config=SimpleNamespace(dfx_app=None))
    return linked.run_job(context)


def open_list(ops: Ops) -> tuple[list[int], dict[str, int]]:
    """The numbers of the workgroup's open list (`state=open`) and its figures."""
    status, body = error(ops.scene.writer.browser.get(f"/v1/workgroups/{ops.scene.wg}/pr-links?state=open"))
    assert status == 200, body
    tags = {TAG: 544, OTHER: 614}
    return sorted(tags[item["tag"]] for item in body["items"]), {key: body["counts"][key] for key in FIGURES}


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
    assert open_list(ops)[0] == [544, 614]
    close(ops, task)
    github, scope = GitHub(), scope_of(ops.scene.org, NAME)
    github.answers = {544: ("MERGED", at(ops)), 614: ("CLOSED", at(ops))}
    assert job(ops, github, scope) == 2
    assert github.asked == [(NAME, [544, 614])]
    assert named(ops) == [(544, "device", "merged", None), (614, "device", "closed", None)]
    assert open_list(ops) == ([], NONE)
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
    assert open_list(ops)[0] == [614]
    assert ops.desk.rows("SELECT state FROM hub.pr_link_watch ORDER BY state") == [("checking",), ("merged",)]
    # an older answer never sets a newer state back
    ops.hub.clock.advance(linked.RECHECK_OPEN_S + 1)
    github.answers = {614: ("CLOSED", at(ops, -3600))}
    job(ops, github, scope)
    assert open_list(ops)[0] == [614]


def test_a_read_error_keeps_it_open(ops: Ops, core_org: CoreOrg) -> None:
    close(ops, scene(ops, core_org))
    github, scope = GitHub(), scope_of(ops.scene.org, NAME)
    github.refusal = GitHubAppError("unavailable", 502)
    assert job(ops, github, scope) == 0
    assert named(ops) == [(544, "device", None, "failed"), (614, "device", None, "failed")]
    # GitHub finds one of them and not the other: the missing one is no end either
    ops.hub.clock.advance(linked.RECHECK_OPEN_S + 1)
    github.refusal, github.answers = None, {614: ("CLOSED", at(ops))}
    assert job(ops, github, scope) == 1
    assert named(ops) == [(544, "device", None, "not_found"), (614, "device", "closed", None)]
    assert open_list(ops)[0] == [544]
    # a hold of the budget reads nothing and records nothing
    ops.hub.clock.advance(linked.RECHECK_OPEN_S + 1)
    github.guard.hold(at(ops, 600).timestamp())
    assert job(ops, github, scope) == 0
    assert named(ops)[0] == (544, "device", None, "not_found")
    assert open_list(ops)[0] == [544]


def test_a_repository_without_an_installation_keeps_it_open(ops: Ops, core_org: CoreOrg) -> None:
    close(ops, scene(ops, core_org))
    github = GitHub()
    assert job(ops, github, scope_of(ops.scene.org, "example-org/another")) == 0
    assert github.asked == []
    assert named(ops) == [(544, "device", None, "not_installed"), (614, "device", None, "not_installed")]
    assert open_list(ops)[0] == [544, 614]
    # without any installation the hub reads nothing at all
    ops.hub.clock.advance(linked.RECHECK_OPEN_S + 1)
    assert job(ops, None, None) == 0
    assert open_list(ops)[0] == [544, 614]


def test_an_open_tasks_link_stays_the_watching_devices(ops: Ops, core_org: CoreOrg) -> None:
    scene(ops, core_org)
    github = GitHub()
    github.answers = {544: ("MERGED", at(ops)), 614: ("CLOSED", at(ops))}
    assert job(ops, github, scope_of(ops.scene.org, NAME)) == 0
    assert github.asked == []
    assert open_list(ops)[0] == [544, 614]


def test_a_delivery_carries_the_end(ops: Ops, core_org: CoreOrg) -> None:
    close(ops, scene(ops, core_org))
    stamp = at(ops).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = {"pull_request": {"number": 544, "state": "closed", "merged": True, "updated_at": stamp}}
    with transaction(ops.hub.pool) as connection:
        assert linked.from_delivery(connection, REPO, payload, at(ops)) == 1
        # an older delivery changes nothing
        older = {"pull_request": {**payload["pull_request"], "state": "open", "updated_at": "2020-01-01T00:00:00Z"}}
        assert linked.from_delivery(connection, REPO, older, at(ops)) == 0
    assert job(ops, None, None) == 1
    assert open_list(ops)[0] == [614]


def test_a_core_repository_takes_the_readers_state(ops: Ops, core_org: CoreOrg) -> None:
    """A named pull request of a repository the hub keeps itself is never read here: its state is the reader's, only
    while the reader keeps the repository current."""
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
    assert job(ops, github, scope_of(ops.scene.org, NAME)) == 0  # the reader's read failed: no end
    assert github.asked == []
    ops.desk.execute("UPDATE hub.core_repo SET read_error = NULL WHERE id = %s", repo_id)
    assert job(ops, github, scope_of(ops.scene.org, NAME)) == 1
    assert github.asked == []
    assert open_list(ops)[0] == [614]


def test_the_device_list_names_the_installations_repositories(
    ops: Ops, core_org: CoreOrg, monkeypatch: pytest.MonkeyPatch
) -> None:
    core_org(ops.scene.org)
    client = ops.fleet.client(ops.device)
    monkeypatch.setattr(github_access, "scope_of", lambda _context: None)
    assert error(client.get("/v1/device/core-repos")) == (200, {"org_id": ops.scene.org, "repositories": []})
    reached = scope_of(ops.scene.org, NAME, "Bad Name")
    monkeypatch.setattr(github_access, "scope_of", lambda _context: reached)
    assert error(client.get("/v1/device/core-repos")) == (200, {"org_id": ops.scene.org, "repositories": [NAME]})
    # the installation of another organization names nothing
    monkeypatch.setattr(github_access, "scope_of", lambda _context: scope_of(new_id(), NAME))
    assert error(client.get("/v1/device/core-repos"))[1]["repositories"] == []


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
    assert open_list(ops)[0] == [544]


def linked_tag(number: int) -> str:
    return context.pr_link_tag(context.pr_link_key(WK), REPO, number)
