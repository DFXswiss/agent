"""U-RUN-github (ADR-681 section 2): the company account's GitHub App on a private repository of a second GitHub
organization, where the App is installed but the record names no installation of that organization (it is found with
`GET /repos/{r}/installation`). Where the App pushes and opens pull requests, the other writes of a task's pull
request work the same way: `github.merge_base` (it reads the pull request, `GET /pulls/{n}`, which GitHub refuses to a
token without `pull_requests` on a private repository), ready for review (`github.update_pull_request` with `draft`
false, the hub's write since WP-29b) and back to draft (`draft` true, whose GraphQL mutation GitHub refuses without
`contents: write`) and closing a pull request (`github.update_issue` with
`state` on a pull request's number). Where the App really cannot, every step names the same cause and next step: a
missing installation (held, "install the App"), a permission the installation does not grant (named), a permission
the platform did not ask for (named as such, never "The repository could not be checked at GitHub.")."""

from __future__ import annotations

import asyncio
import copy
from pathlib import Path
from typing import Any, cast

import httpx
import pytest

from agent_runner.github import app, issues, precheck, reach, rebase
from agent_runner.github.client import GitHubError
from agent_runner.operations.extensions import CheckFailed

from ..credentials.identity_kit import choose
from ..operations.kit import TASK, WG
from .conftest import PUBLIC, REPO
from .run10_kit import R10, hub_readies, refused, run10
from .test_app_pipeline import APP_ID, SLUG, Kit, app_world, mock_client

SECOND = "second-org/stuff"
THIRD = "third-org/stuff"
INSTALLATION = 42


def repository(name: str) -> dict[str, Any]:
    """A private repository: `main`, the branch `old` with pull request #1 (a draft, as the replaced one)."""
    return {
        "full_name": name,
        "private": True,
        "branches": [
            {"name": "main", "commits": [{"message": "Start.", "files": {"README.md": "stuff\n", "a.txt": "a\n"}}]},
            {"name": "old", "from": "main", "commits": [{"files": {"a.txt": "old\n"}}]},
        ],
        "pulls": [{"title": "Old", "head": "old", "base": "main", "draft": True, "user": "octo-user"}],
    }


def second_org(permissions: dict[str, str] | None = None) -> dict[str, Any]:
    """`app_world()` with `second-org/stuff`, on which the same App is installed (installation 42 of `second-org`,
    `permissions` on top of the double's defaults), and `third-org/stuff`, on which it is not."""
    data = copy.deepcopy(app_world())
    data["repositories"] += [repository(SECOND), repository(THIRD)]
    installation: dict[str, Any] = {
        "id": INSTALLATION,
        "account": "second-org",
        "app_id": APP_ID,
        "repositories": [SECOND],
    }
    if permissions:
        installation["permissions"] = permissions
    data["installations"].append(installation)
    return data


def minted(github: Any) -> list[dict[str, Any]]:
    """The bodies of the access-token requests of the second organization's installation, in order."""
    path = f"/app/installations/{INSTALLATION}/access_tokens"
    return [record["body"] for record in github.double.journal.records() if record["path"] == path]


async def defaulted(r: R10) -> str:
    """A started session whose workgroup acts with the App by default (as the task of the incident)."""
    kit = Kit(r)
    company = await kit.company()
    sid = await kit.started()
    await choose(kit.env.pool, enabled=[(company, WG)], defaults=[("wg", WG, company)], session_id=sid, task_id=TASK)
    return sid


async def pushed_and_opened(r: R10, sid: str) -> int:
    """What worked already: a branch, a signed commit, its push and a draft pull request of the App, in the
    repository itself (no fork); the pull request's number."""
    made = await r.run(sid, "github.create_branch", {"repo": SECOND, "branch": "new", "from": "main"})
    assert made.state == "succeeded", made.answer
    assert made.result is not None
    assert "fork" not in made.result
    assert (await r.run(sid, "github.checkout", {"repo": SECOND, "ref": "new"})).state == "succeeded"
    (r.guest.work(sid) / "repos" / "second-org" / "stuff" / "a.txt").write_text("new\n")
    commit = await r.run(sid, "github.commit", {"repo": SECOND, "branch": "new", "message": "Change."})
    assert commit.state == "succeeded", commit.answer
    assert commit.result is not None
    pushed = {"repo": SECOND, "branch": "new", "commit_sha": commit.result["commit_sha"]}
    assert (await r.run(sid, "github.push", pushed)).state == "succeeded"
    pull = {"repo": SECOND, "head": "new", "base": "main", "title": "New", "body": "Changes it.", "draft": True}
    opened = await r.run(sid, "github.create_pull_request", pull)
    assert opened.state == "succeeded", opened.answer
    assert opened.result is not None
    number: int = opened.result["number"]
    return number


def test_merge_base_ready_and_close_work_where_the_app_pushes_and_opens_pull_requests(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    github = start_github(world=second_org())

    async def body(r: R10) -> None:
        sid = await defaulted(r)
        number = await pushed_and_opened(r, sid)
        stuff: Any = github.double.world.repo("second-org", "stuff")
        assert stuff.pulls[number].draft is True
        # `main` moved on: the base merged into the pull request's branch in the workspace
        github.double.world.add_commit({"repo": SECOND, "branch": "main", "commit": {"files": {"b.txt": "b\n"}}})
        merged = await r.run(sid, "github.merge_base", {"repo": SECOND, "number": number})
        assert merged.state == "succeeded", merged.answer
        assert merged.result is not None
        assert (merged.result["up_to_date"], merged.result["conflicts_total"]) == (False, 0)
        assert (r.guest.work(sid) / "repos" / "second-org" / "stuff" / "b.txt").read_text() == "b\n"
        # ready for review is the hub's since WP-29b (ADR-1939): a hub of `limits.api` 9 accepts it and its own writer
        # marks the draft ready; the device writes nothing, and the result still shows the draft
        hub_readies(r)
        ready = await r.run(sid, "github.update_pull_request", {"repo": SECOND, "number": number, "draft": False})
        assert ready.state == "succeeded", ready.answer
        assert ready.result is not None
        assert ready.result["draft"] is True
        assert stuff.pulls[number].draft is True
        # back to draft after the hub's writer marked it ready: the device's GraphQL mutation (`contents: write`)
        stuff.pulls[number].draft = False
        drafted = await r.run(sid, "github.update_pull_request", {"repo": SECOND, "number": number, "draft": True})
        assert drafted.state == "succeeded", drafted.answer
        assert drafted.result is not None
        assert drafted.result["draft"] is True
        assert stuff.pulls[number].draft is True
        # the replaced pull request closed (its pointer is a comment)
        comment = {"repo": SECOND, "number": 1, "body": f"Replaced by #{number}."}
        assert (await r.run(sid, "github.comment", comment)).state == "succeeded"
        closed = await r.run(sid, "github.update_issue", {"repo": SECOND, "number": 1, "state": "closed"})
        assert closed.state == "succeeded", closed.answer
        assert closed.result is not None
        assert closed.result["state"] == "closed"
        assert stuff.pulls[1].state == "closed"
        # and reopened the same way
        reopened = await r.run(sid, "github.update_issue", {"repo": SECOND, "number": 1, "state": "open"})
        assert reopened.state == "succeeded", reopened.answer
        assert stuff.pulls[1].state == "open"
        # a pull request's title, text or labels stay `github.update_pull_request`'s, and nothing is changed
        titled = await r.run(sid, "github.update_issue", {"repo": SECOND, "number": 1, "title": "Other"})
        assert titled.state == "failed"
        assert issues.PULL_REQUEST in str(titled.answer)
        assert stuff.pulls[1].title == "Old"

    run10(store_dsn, github, tmp_path, body, allowed=(REPO, SECOND), keyed=False)
    paths = github.paths()
    assert f"GET /repos/{SECOND}/installation" in paths  # the record names no installation of the second organization
    bodies = minted(github)
    assert {"repositories": ["stuff"], "permissions": dict(app.ON_BRANCH)} in bodies  # merge_base reads the pull
    drafting = {**app.META, "pull_requests": "write", "contents": "write"}
    assert {"repositories": ["stuff"], "permissions": drafting} in bodies  # the draft mutation writes contents
    assert {"repositories": ["stuff"], "permissions": dict(app.EITHER)} in bodies  # an issue number's state


def test_a_permission_the_installation_does_not_grant_is_named(
    store_dsn: str, start_github: Any, tmp_path: Path
) -> None:
    """The installation of the second organization grants contents only to read: turning a pull request into a draft
    (the device's GraphQL mutation, `contents: write`; Ready is the hub's since WP-29b) is refused with the permission
    it lacks and the step for an owner of the organization - never the step to install the App."""
    github = start_github(world=second_org({"contents": "read"}))
    stuff: Any = github.double.world.repo("second-org", "stuff")
    stuff.pulls[1].draft = False

    async def body(r: R10) -> None:
        sid = await defaulted(r)
        drafted = await r.run(sid, "github.update_pull_request", {"repo": SECOND, "number": 1, "draft": True})
        assert drafted.state == "failed"
        assert drafted.answer is not None
        error = drafted.answer["error"]
        lacking = reach.PERMISSION_LACKING.format(slug=SLUG, owner="second-org", repo=SECOND, lacking="contents: write")
        assert (error["code"], error["message"]) == ("upstream_error", lacking)
        assert stuff.pulls[1].draft is False

    run10(store_dsn, github, tmp_path, body, allowed=(REPO, SECOND), keyed=False)


@pytest.mark.parametrize("op_type", ["github.merge_base", "github.merge"])
def test_a_permission_the_platform_did_not_ask_for_is_named_in_the_pre_check(
    store_dsn: str, start_github: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, op_type: str
) -> None:
    """The table of `github.merge_base` and `github.merge` as it was before (`contents` alone): GitHub refuses `GET
    /pulls/{n}` after the repository check passed, and the pre-check names the permission the platform did not ask
    for, as the repository check and every executor would, instead of its general sentence ("The repository could not
    be checked at GitHub.", "GitHub could not be read for the merge."). The repository's read token reads every
    permission an operation type uses (`app.READER`), so it is narrowed the same way here. The installation grants
    what the light-check rule of every merge reads beyond that (`actions`, `checks`, ADR-1153 decision 10), so only
    `pull_requests` is missing."""
    monkeypatch.setitem(cast(dict[str, Any], app.WANTED), op_type, app.BRANCH)
    monkeypatch.setattr(app, "READER", {name: level for name, level in app.READER.items() if name != "pull_requests"})
    github = start_github(world=second_org({"actions": "read", "checks": "read"}))
    stuff: Any = github.double.world.repo("second-org", "stuff")
    params = {"repo": SECOND, "number": 1, "head_sha": stuff.refs["refs/heads/old"]}

    async def body(r: R10) -> None:
        await r.ok.settings([REPO, SECOND], protected=[])
        sid = await defaulted(r)
        op = await r.run(sid, op_type, params if op_type == "github.merge" else {"repo": SECOND, "number": 1})
        assert refused(op) == "upstream_error"
        assert op.answer is not None
        message = op.answer["error"]["message"]
        assert message == reach.PERMISSION_UNASKED.format(slug=SLUG, owner="second-org", repo=SECOND, lacking="")
        assert message != precheck.ACCESS_FAILED
        assert stuff.pulls[1].state == "open"

    run10(store_dsn, github, tmp_path, body, allowed=(REPO, SECOND), keyed=False)


def test_a_refusal_of_the_upstream_names_the_upstream() -> None:
    """`github.rebase` reads the upstream's tip with a client of its own: GitHub's `403` there is the upstream's refusal
    (its owner and next step), never one of the fork the operation names; any other failure passes on."""
    upstream = "upstream-org/stuff"
    answers = [
        httpx.Response(403, json={"message": "Resource not accessible by personal access token"}),
        httpx.Response(500, json={"message": "Server Error"}),
    ]

    async def main() -> None:
        async with mock_client(lambda _request: answers.pop(0)) as client:
            with pytest.raises(CheckFailed) as refused_upstream:
                await rebase.upstream_head(client, upstream, "main")
            assert refused_upstream.value.code == "repo_not_accessible"
            assert upstream in str(refused_upstream.value.message)
            assert "upstream-org" in str(refused_upstream.value.next_step)
            with pytest.raises(GitHubError):
                await rebase.upstream_head(client, upstream, "main")

    asyncio.run(main())
    assert answers == []


@pytest.mark.parametrize(
    ("op_type", "params"),
    [
        ("github.merge_base", {"number": 1}),
        ("github.update_pull_request", {"number": 1, "draft": False}),
        ("github.update_issue", {"number": 1, "state": "closed"}),
    ],
)
def test_a_repository_the_app_is_not_installed_on_waits_for_its_installation(
    store_dsn: str, start_github: Any, tmp_path: Path, op_type: str, params: dict[str, Any]
) -> None:
    """Each of the three steps on a repository of an organization without the App: held with the one next step,
    install the App (as a push or a pull request would be)."""
    github = start_github(world=second_org())
    install = {"action": "install_app", "owner": "third-org", "url": f"{PUBLIC}/apps/{SLUG}/installations/new"}

    async def body(r: R10) -> None:
        sid = await defaulted(r)
        op = await r.run(sid, op_type, {"repo": THIRD, **params})
        assert (op.state, op.held_reason, op.held_next) == ("received", "github_access", install), op

    run10(store_dsn, github, tmp_path, body, allowed=(REPO, THIRD), keyed=False)
