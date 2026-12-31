"""U-HUB-pulls (HOT-33 addendum of 2026-12-31, contracts/changes/CORE-WRITER.md): the hub names the company account that
writes a core repository in place of a device's acting account that may only read it, and decides whether a branch stays
in a fork (`GET /v1/device/core-writer/{owner}/{name}`, `agent_hub.pulls.device_writer`), on a real PostgreSQL."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from urllib.parse import urlencode

import pytest
from psycopg.types.json import Jsonb

from agent_hub.dfx_app import identity
from tests.platform.hub.contexts.support import NOT_CONTRACT, error
from tests.platform.hub.contexts.test_core_pull_read import kept
from tests.platform.hub.contexts.test_core_pull_task import SHA, CoreOrg, core_org, fresh_budget, link, ops, repo
from tests.platform.hub.contexts.test_pr_involvement import REPO
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows

__all__ = ["core_org", "fresh_budget", "ops"]  # the fixtures of the module they come from
APP = identity.load()
LOGIN = f"{APP.slug}[bot]"
OTHER_APP = APP.app_id + 1


def path(session: str, repo_name: str = REPO, **query: Any) -> str:
    return f"/v1/device/core-writer/{repo_name}?{urlencode({'session': session, 'act': 'branch', **query})}"


def record(ops: Ops, *, app: int | None = APP.app_id, slug: str = APP.slug, enabled: bool = True) -> str:
    """A company record of the organization, with the GitHub App `app` (None: a token), enabled for the workgroup."""
    found = new_id()
    ops.desk.execute(
        "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at, created_at,"
        " is_primary, owner_kind) VALUES (%s, %s, 'github', 1, 1, '{}', %s, %s, now(), now(), false, 'org')",
        found,
        ops.scene.org,
        bytes(40),
        bytes(64),
    )
    if app is not None:
        ops.desk.execute(
            "INSERT INTO hub.github_app (identity_id, app_id, slug, set_by, set_at) VALUES (%s, %s, %s, %s, now())",
            found,
            app,
            slug,
            ops.scene.writer.id,
        )
    if enabled:
        ops.desk.execute(
            "INSERT INTO hub.github_enablement (identity_id, wg_id, set_by, set_at) VALUES (%s, %s, %s, now())",
            found,
            ops.desk.wg,
            ops.scene.writer.id,
        )
    return found


def reach(ops: Ops, *repos: str) -> None:
    """GitHub's last answer to what the organization's installation reaches."""
    ops.desk.execute(
        "INSERT INTO hub.installation_reach (org_id, repos, read_at) VALUES (%s, %s, now())"
        " ON CONFLICT (org_id) DO UPDATE SET repos = EXCLUDED.repos",
        ops.scene.org,
        list(repos),
    )


def core(ops: Ops, core_org: CoreOrg) -> str:
    """The core repository the installation reaches; its ID."""
    repo_id = repo(ops, REPO.lower())
    core_org(ops.scene.org)
    reach(ops, REPO.lower())
    return repo_id


def pulled(ops: Ops, repo_id: str, *, fork: bool, author: str = "someone") -> None:
    """The open pull request #7 of the branch `feature`, as the hub's reader keeps it."""
    kept(ops, repo_id)
    ops.desk.execute("UPDATE hub.core_pull SET author = %s WHERE repo_id = %s", author, repo_id)
    ops.desk.execute(
        "INSERT INTO hub.core_pull_facts (repo_id, number, org_id, head_sha, base_ref, facts, checks_read, built_at,"
        " source_read_at) VALUES (%s, 7, %s, %s, 'develop', %s, true, now(), now())",
        repo_id,
        ops.scene.org,
        SHA,
        Jsonb({"fork": fork}),
    )


def wrote(ops: Ops, repo_id: str, task: str, branch: str = "feature", *, at: float = 0) -> None:
    """A task wrote `branch` of the repository itself, `at` seconds after the hub's time."""
    ops.desk.execute(
        "INSERT INTO hub.core_head_write (operation_id, org_id, task_id, repo_id, branch, head_sha, at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)",
        new_id(),
        ops.scene.org,
        task,
        repo_id,
        branch,
        SHA,
        ops.hub.clock() + timedelta(seconds=at),
    )


def none(reason: str) -> tuple[int, dict[str, Any]]:
    return 200, {"writer": None, "reason": reason}


def named(found: str, login: str = LOGIN) -> tuple[int, dict[str, Any]]:
    return 200, {"writer": {"identity": found, "login": login}}


def test_the_hub_names_the_platforms_app_that_reaches_the_core_repository(ops: Ops, core_org: CoreOrg) -> None:
    client = ops.fleet.client(ops.device)
    _task, session = ops.session()
    assert error(client.get(path(session))) == none("not_core")  # no core organization
    repo_id = repo(ops, REPO.lower())
    core_org(ops.scene.org)
    assert error(client.get(path(session))) == none("no_writer")
    # a token, another App, and the platform's App where the workgroup may not use it: none of them writes here
    record(ops, app=None)
    record(ops, app=OTHER_APP, slug="other-app")
    released = record(ops, enabled=False)
    reach(ops, REPO.lower())
    assert error(client.get(path(session))) == none("no_writer")
    first = record(ops)
    second = record(ops)
    assert error(client.get(path(session))) == named(min(first, second))
    assert released not in (first, second)
    assert error(client.get(path(session, REPO.upper(), branch="work"))) == named(min(first, second))
    assert error(client.get(path(session, act="pull", branch="work", here=1))) == named(min(first, second))
    # the installation does not reach the repository
    reach(ops, "example-org/other")
    assert error(client.get(path(session))) == none("no_writer")
    reach(ops, REPO.lower())
    assert error(client.get(path(session, "example-org/unknown"))) == none("not_core")
    for change in ("coordinated = false", "coordinated = true, unlisted_at = now()"):
        ops.desk.execute(f"UPDATE hub.core_repo SET {change} WHERE id = %s", repo_id)
        assert error(client.get(path(session))) == none("not_core")
    core_org(new_id())  # a device of no workgroup of the core organization
    assert error(client.get(path(session))) == none("not_core")
    assert {row[0] for row in audit_rows(ops.desk, "read.device.core_writer")} == {"device"}


def test_only_a_session_of_the_asking_device_gets_an_account(ops: Ops, core_org: CoreOrg) -> None:
    core(ops, core_org)
    record(ops)
    client = ops.fleet.client(ops.device)
    _task, session = ops.session()
    assert error(client.get(path(new_id()))) == none("session")
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", new_id(), session)
    assert error(client.get(path(session))) == none("session")


def test_a_chosen_account_opens_the_pull_request_of_the_repositorys_branch_itself(ops: Ops, core_org: CoreOrg) -> None:
    core(ops, core_org)
    writer = record(ops)
    client = ops.fleet.client(ops.device)
    _task, session = ops.session()
    assert error(client.get(path(session, act="pull", branch="work", chosen=1))) == none("chosen")
    assert error(client.get(path(session, branch="work", chosen=1))) == named(writer)
    assert error(client.get(path(session, act="pull", branch="work", chosen=1, fork=1))) == none("fork")


def test_the_head_of_a_new_pull_request_nobody_wrote_in_the_repository_is_unknown(ops: Ops, core_org: CoreOrg) -> None:
    """A person may have pushed it into a fork alone: the device looks. A commit or a push makes its branch."""
    repo_id = core(ops, core_org)
    client = ops.fleet.client(ops.device)
    task, session = ops.session()
    ask = path(session, act="pull", branch="feature")
    assert error(client.get(ask)) == none("no_writer")
    writer = record(ops)
    assert error(client.get(ask)) == none("unknown")
    assert error(client.get(f"{ask}&here=1")) == named(writer)
    assert error(client.get(path(session, branch="feature"))) == named(writer)
    pulled(ops, repo_id, fork=True)  # another account's fork
    assert error(client.get(ask)) == none("unknown")
    ops.desk.execute("UPDATE hub.core_pull_facts SET facts = '{\"fork\": false}' WHERE repo_id = %s", repo_id)
    assert error(client.get(ask)) == named(writer)  # an open pull request from the repository
    wrote(ops, repo_id, task, "other")
    assert error(client.get(path(session, act="pull", branch="other"))) == named(writer)


def test_a_branch_of_a_fork_stays_there(ops: Ops, core_org: CoreOrg) -> None:
    """What the device made in a fork, and the head of an open pull request from a fork that the acting account opened
    while no task wrote the branch in the repository, or that is the asking task's own until the task writes the
    branch in the repository."""
    repo_id = core(ops, core_org)
    writer = record(ops)
    client = ops.fleet.client(ops.device)
    task, session = ops.session()
    ask = path(session, branch="feature")
    assert error(client.get(path(session, branch="feature", fork=1))) == none("fork")
    assert error(client.get(ask)) == named(writer)
    pulled(ops, repo_id, fork=True)
    assert error(client.get(ask)) == named(writer)  # another account's fork
    assert error(client.get(f"{ask}&login=other")) == named(writer)
    mine = f"{ask}&login=SomeOne"
    assert error(client.get(mine)) == none("fork")
    assert error(client.get(path(session, act="pull", branch="feature", login="someone"))) == none("fork")
    assert error(client.get(f"{mine}&here=1")) == named(writer)
    assert error(client.get(path(session))) == named(writer)  # a new branch
    assert error(client.get(path(session, branch="other"))) == named(writer)
    # a branch of the same name a task wrote in the repository: a fork's pull request of another one decides nothing
    wrote(ops, repo_id, task, at=-60)
    assert error(client.get(mine)) == named(writer)
    link(ops, repo_id, 7, task, role="created", at=1)
    assert error(client.get(ask)) == none("fork")
    # another task's later write leaves it there; the task's own later one takes the branch into the repository
    wrote(ops, repo_id, new_id(), at=30)
    assert error(client.get(ask)) == none("fork")
    wrote(ops, repo_id, task, at=60)
    assert error(client.get(ask)) == named(writer)
    ops.desk.execute("UPDATE hub.core_pull SET state = 'closed', closed_at = now() WHERE repo_id = %s", repo_id)
    assert error(client.get(ask)) == named(writer)


def test_a_pull_request_of_the_repository_keeps_no_branch_in_a_fork(ops: Ops, core_org: CoreOrg) -> None:
    repo_id = core(ops, core_org)
    writer = record(ops)
    pulled(ops, repo_id, fork=False)
    _task, session = ops.session()
    client = ops.fleet.client(ops.device)
    assert error(client.get(path(session, branch="feature"))) == named(writer)


def test_only_the_account_that_opened_a_pull_request_is_named_to_change_it(ops: Ops, core_org: CoreOrg) -> None:
    repo_id = core(ops, core_org)
    client = ops.fleet.client(ops.device)
    _task, session = ops.session()
    ask = path(session, act="change", number=7)
    writer = record(ops)
    opener = record(ops, app=OTHER_APP, slug="other-app")
    assert error(client.get(ask)) == none("author")  # the hub does not keep it
    # until it does, the record the task opened it with counts, one the workgroup may use
    assert error(client.get(f"{ask}&opened={opener}")) == named(opener, "other-app[bot]")
    for other in (new_id(), record(ops, app=None), record(ops, enabled=False)):
        assert error(client.get(f"{ask}&opened={other}")) == none("author")
    pulled(ops, repo_id, fork=True)
    assert error(client.get(ask)) == none("author")  # a person opened it: no writer takes its place
    assert error(client.get(f"{ask}&opened={opener}")) == none("author")  # the author the hub keeps counts
    for author, expected in (
        ("Other-App[bot]", named(opener, "other-app[bot]")),
        (LOGIN, named(writer)),
        ("other-app", none("author")),
        ("third-app[bot]", none("author")),
    ):
        ops.desk.execute("UPDATE hub.core_pull SET author = %s WHERE repo_id = %s", author, repo_id)
        assert error(client.get(ask)) == expected
    # the App that opened it, once the workgroup may not use it any more
    ops.desk.execute("UPDATE hub.core_pull SET author = %s WHERE repo_id = %s", "other-app[bot]", repo_id)
    ops.desk.execute("DELETE FROM hub.github_enablement WHERE identity_id = %s", opener)
    assert error(client.get(ask)) == none("author")


@pytest.mark.parametrize(
    ("query", "pointers"),
    [
        ({"session": "x"}, ["/session"]),
        ({"act": "merge"}, ["/act"]),
        ({"act": "pull"}, ["/branch"]),
        ({"branch": ""}, ["/branch"]),
        ({"branch": "b" * 256}, ["/branch"]),
        ({"act": "change"}, ["/number"]),
        ({"act": "change", "number": "0"}, ["/number"]),
        ({"act": "change", "number": "2147483648"}, ["/number"]),
        ({"fork": "0"}, ["/fork"]),
        ({"chosen": "yes", "session": ""}, ["/session", "/chosen"]),
        ({"here": "0"}, ["/here"]),
        ({"login": "octo-app[bot]"}, ["/login"]),
        ({"opened": "x"}, ["/opened"]),
    ],
)
def test_a_malformed_request_is_refused(ops: Ops, query: dict[str, str], pointers: list[str]) -> None:
    client = ops.fleet.client(ops.device)
    asked = path(**{"session": new_id(), **query})
    refused = (400, {"error": "request_invalid", "detail": {"pointers": pointers}})
    assert error(client.get(asked, extensions=NOT_CONTRACT)) == refused


def test_a_request_without_its_parameters_or_with_a_malformed_name_is_refused(ops: Ops) -> None:
    client = ops.fleet.client(ops.device)
    bare = client.get(f"/v1/device/core-writer/{REPO}", extensions=NOT_CONTRACT)
    assert error(bare) == (400, {"error": "request_invalid", "detail": {"pointers": ["/session", "/act"]}})
    for bad in ("-x/r", "o/r%20x"):
        assert error(client.get(path(new_id(), bad), extensions=NOT_CONTRACT))[0] == 404
