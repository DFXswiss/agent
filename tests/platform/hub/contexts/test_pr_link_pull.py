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
from uuid import UUID

import pytest

from agent_hub import github_access
from agent_hub.crypto import context
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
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
        # a repository of another form, no pull request, no number or state, no time: nothing
        assert linked.from_delivery(connection, "no-slash", payload, at(ops)) == 0
        assert linked.from_delivery(connection, REPO, {"pull_request": None}, at(ops)) == 0
        for broken in ({"number": "544"}, {"state": "draft"}, {"updated_at": "yesterday"}):
            assert (
                linked.from_delivery(connection, REPO, {"pull_request": {**payload["pull_request"], **broken}}, at(ops))
                == 0
            )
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
    assert open_list(ops)[0] == [544, 614]
    github.answers[615] = ("MERGED", at(ops))
    assert job(ops, github, scope) == 1
    assert github.asked[-1] == (NAME, [615])
    assert open_list(ops)[0] == [544]


def test_a_renamed_link_is_open_again_until_its_new_pull_request_is_read(ops: Ops, core_org: CoreOrg) -> None:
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
    assert open_list(ops)[0] == [544]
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
    assert open_list(ops)[0] == [544, 614]
    # the read of the new number fails: the link stays open
    ops.hub.clock.advance(linked.RECHECK_OPEN_S + 1)
    github.answers = {544: ("OPEN", at(ops))}
    assert job(ops, github, scope) == 0
    assert named(ops)[1] == (615, "member", None, "not_found")
    assert open_list(ops)[0] == [544, 614]
    # a late read or delivery of the old number names no row any more
    with transaction(ops.hub.pool) as connection:
        assert linked.store_reads(connection, ops.scene.org, NAME, [linked.Read(614, "merged", at(ops))], at(ops)) == 0
        stamp = at(ops).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        late = {"pull_request": {"number": 614, "state": "closed", "merged": True, "updated_at": stamp}}
        assert linked.from_delivery(connection, REPO, late, at(ops)) == 0
    assert job(ops, github, scope) == 0
    assert open_list(ops)[0] == [544, 614]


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


def test_nothing_is_read_before_github_named_the_installation_s_repositories(ops: Ops, core_org: CoreOrg) -> None:
    close(ops, scene(ops, core_org))
    github = GitHub()
    assert job(ops, github, github_access.Scope(ops.scene.org)) == 0
    assert github.asked == []
    assert ops.desk.rows("SELECT count(*) FROM hub.pr_link_pull WHERE tried_at IS NOT NULL") == [(0,)]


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
        github.guard.observe(10, at(ops, 3600).timestamp())  # the first answer leaves the budget low
        return await original(query, variables)

    github.graphql = spend  # type: ignore[method-assign]
    job(ops, github, scope_of(ops.scene.org, NAME, other))
    assert len(github.asked) == 1


def test_a_hold_github_names_while_reading_records_no_state_and_no_error(ops: Ops, core_org: CoreOrg) -> None:
    """The claimed pull requests keep their state and error; they are read again once due."""
    close(ops, scene(ops, core_org))
    github = GitHub()
    github.refusal = GitHubAppError("rate_limited", 403)
    assert job(ops, github, scope_of(ops.scene.org, NAME)) == 0
    assert len(github.asked) == 1
    assert named(ops) == [(544, "device", None, None), (614, "device", None, None)]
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
