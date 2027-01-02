"""U-HUB-pulls (HOT-33 addendum of 2026-12-31, contracts/changes/CORE-WRITER.md): the hub names the company account that
writes a core repository in place of a device's acting account that may only read it, and decides whether a branch stays
in a fork (`GET /v1/device/core-writer/{owner}/{name}`, `agent_hub.pulls.device_writer`), on a real PostgreSQL."""

from __future__ import annotations

import json
import secrets
from datetime import timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from uuid import UUID

import pytest
from psycopg.types.json import Jsonb

from agent_hub.device.access import DeviceView
from agent_hub.dfx_app import identity
from agent_hub.pulls import device_writer, handoff
from tests.platform.hub.contexts.support import NOT_CONTRACT, error
from tests.platform.hub.contexts.test_core_pull_read import kept
from tests.platform.hub.contexts.test_core_pull_task import SHA, CoreOrg, core_org, fresh_budget, link, ops, repo
from tests.platform.hub.contexts.test_pr_involvement import REPO
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.seeding import storing
from tests.platform.hub.tasks.support import audit_rows

__all__ = ["core_org", "fresh_budget", "ops"]  # the fixtures of the module they come from
CONTRACTS = Path(__file__).resolve().parents[4] / "contracts"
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
    """GitHub's last answer to what the organization's installation reaches, all of which it may write."""
    ops.desk.execute(
        "INSERT INTO hub.installation_reach (org_id, repos, writable, read_at, writes_at)"
        " VALUES (%s, %s, %s, now(), now()) ON CONFLICT (org_id) DO UPDATE SET repos = EXCLUDED.repos,"
        " writable = EXCLUDED.writable, read_at = EXCLUDED.read_at, writes_at = EXCLUDED.writes_at",
        ops.scene.org,
        list(repos),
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


def wrote(
    ops: Ops, repo_id: str, task: str, branch: str = "feature", *, at: float = 0, began: float | None = None
) -> None:
    """A task wrote `branch` of the repository itself: the hub heard of it `at` seconds after its time, and the
    operation began then, or `began` seconds after the hub's time."""
    ops.desk.execute(
        "INSERT INTO hub.core_head_write (operation_id, org_id, task_id, repo_id, branch, head_sha, at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s)",
        UUID(int=written(ops, at if began is None else began).int | secrets.randbits(62)),
        ops.scene.org,
        task,
        repo_id,
        branch,
        SHA,
        ops.hub.clock() + timedelta(seconds=at),
    )


HOMES = {"fork": "fork", "no_writer": "fork", "chosen": "repository"}
"""Where the branch lives by the reason, unless a test names it; the other reasons name no place."""


def none(reason: str, home: str | None = None) -> tuple[int, dict[str, Any]]:
    return 200, {"writer": None, "reason": reason, "home": home or HOMES.get(reason)}


def named(found: str, login: str = LOGIN, home: str | None = "repository") -> tuple[int, dict[str, Any]]:
    return 200, {"writer": {"identity": found, "login": login, "installed": True}, "home": home}


def opens(found: str, login: str = LOGIN) -> tuple[int, dict[str, Any]]:
    """The account that changes a pull request: no branch is written, so none has a place."""
    return named(found, login, None)


def test_the_hub_names_the_platforms_app_that_reaches_the_core_repository(ops: Ops, core_org: CoreOrg) -> None:
    client = ops.fleet.client(ops.device)
    _task, session = ops.session()
    assert error(client.get(path(session))) == none("no_writer")
    # a token, and the platform's App where the workgroup may not use it: none of them writes here
    record(ops, app=None)
    released = record(ops, enabled=False)
    reach(ops, REPO.lower())
    assert error(client.get(path(session))) == none("no_writer")
    record(ops, app=OTHER_APP, slug="other-app")  # the hub knows nothing of its installation
    assert error(client.get(path(session))) == none("unread")
    first = record(ops)
    second = record(ops)
    assert error(client.get(path(session))) == named(min(first, second))
    assert released not in (first, second)
    assert error(client.get(path(session, REPO.upper(), branch="work"))) == named(min(first, second))
    assert error(client.get(path(session, act="pull", branch="work", here=1))) == named(min(first, second))
    # coordinated, listed or unknown to the hub: the App writes wherever its installation reaches
    repo_id = repo(ops, REPO.lower())
    core_org(ops.scene.org)
    for change in ("coordinated = true", "coordinated = false", "unlisted_at = now()"):
        ops.desk.execute(f"UPDATE hub.core_repo SET {change} WHERE id = %s", repo_id)
        assert error(client.get(path(session))) == named(min(first, second))
    assert {row[0] for row in audit_rows(ops.desk, "read.device.core_writer")} == {"device"}


def test_an_app_whose_installation_the_hub_does_not_know_is_a_gap_and_named_nowhere(ops: Ops) -> None:
    """Blocker 2 of Review 2 of #4889: nobody looks at GitHub for it. Naming an identity is the way out."""
    client = ops.fleet.client(ops.device)
    _task, session = ops.session()
    record(ops)
    ask = path(session, "someone-else/tool", branch="feature")
    assert error(client.get(ask)) == none("unread")  # GitHub never answered what the platform's App reaches
    assert error(client.get(f"{ask}&chosen=1")) == none("chosen", "fork")
    assert error(client.get(f"{ask}&fork=1")) == none("fork")
    ops.desk.execute(
        "INSERT INTO hub.installation_reach (org_id, repos, failed_at) VALUES (%s, '{}', now())", ops.scene.org
    )
    assert error(client.get(ask)) == none("unread")  # asked, and no answer yet
    ops.desk.execute("UPDATE hub.installation_reach SET read_at = now(), writes_at = now()")
    assert error(client.get(ask)) == none("no_writer")  # it does not reach the repository
    assert error(client.get(f"{ask}&chosen=1")) == none("no_writer")
    record(ops, app=OTHER_APP, slug="other-app")
    assert error(client.get(ask)) == none("unread")


def covered(ops: Ops, author: str = "unknown") -> str:
    """The open pull request #7 of the branch `feature` of a repository that is no core one, as the hub keeps it; the
    repository's ID."""
    repo_id = new_id()
    ops.desk.execute(
        "INSERT INTO hub.covered_repo (id, org_id, full_name, state, due_at, first_seen_at)"
        " VALUES (%s, %s, 'someone-else/tool', 'covered', now(), now())",
        repo_id,
        ops.scene.org,
    )
    ops.desk.execute(
        "INSERT INTO hub.covered_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, changed_at, platform) VALUES (%s, %s, %s, 7, 'x', %s, false, 'open', 'main',"
        " 'feature', %s, now(), now(), now(), true)",
        new_id(),
        ops.scene.org,
        repo_id,
        author,
        SHA,
    )
    return repo_id


def mirrored(ops: Ops, head: int | None) -> None:
    """The mirror's pull request #7 of `someone-else/tool` with the head in the repository `head`."""
    ops.desk.execute(
        "INSERT INTO hub.gh_repo (id, owner, owner_id, owner_login, full_name, private, fork, archived, fact_digest,"
        " seq, as_of, written_at, source) VALUES (70, 'someone-else', 7, 'someone-else', 'someone-else/tool', false,"
        " false, false, sha256('r'), 1, now(), now(), 'delivery') ON CONFLICT DO NOTHING"
    )
    ops.desk.execute(
        "INSERT INTO hub.gh_pull (id, owner, repository_id, number, state, merged, draft, head_ref, head_sha,"
        " head_repository_id, base_ref, base_sha, label_ids, labels, created_at, auto_merge, declared_switches,"
        " text_digest, fact_digest, as_of, written_at, source) VALUES (7000, 'someone-else', 70, 7, 'open', false,"
        " false, 'feature', %s, %s, 'main', %s, '{}', '{}', now(), false, '{}', sha256('a'), sha256('b'), now(),"
        " now(), 'read')"
        " ON CONFLICT (id, owner) DO UPDATE SET head_repository_id = EXCLUDED.head_repository_id",
        SHA,
        head,
        SHA,
    )


def test_the_mirror_says_where_an_open_pull_request_outside_the_core_repositories_comes_from(ops: Ops) -> None:
    client = ops.fleet.client(ops.device)
    _task, session = ops.session()
    writer = record(ops)
    reach(ops, "someone-else/tool")
    repo_id = covered(ops, author="SomeOne")
    there = named(writer)
    ask = path(session, "someone-else/tool", branch="feature", login="someone")
    assert error(client.get(ask)) == none("unknown")
    assert error(client.get(f"{ask}&chosen=1")) == none("unknown")  # a choice says nothing about the place
    assert error(client.get(f"{ask}&chosen=1&named=1")) == none("fork")
    mirrored(ops, None)  # a fork that is gone, or one GitHub did not name
    assert error(client.get(ask)) == none("unknown")
    mirrored(ops, 71)
    assert error(client.get(ask)) == none("fork")
    assert error(client.get(f"{ask}&here=1")) == there
    mirrored(ops, 70)
    assert error(client.get(ask)) == there
    assert error(client.get(ask.replace("act=branch", "act=pull"))) == there
    mirrored(ops, 71)
    assert error(client.get(f"{ask}&fork=1")) == none("fork")
    assert error(client.get(path(session, "someone-else/tool", branch="other", login="someone"))) == there
    assert error(client.get(path(session, "someone-else/tool", branch="feature", login="another"))) == there
    assert error(client.get(path(session, "someone-else/tool"))) == there
    # a repository that became a core one keeps its old rows, which nobody reads any more
    ops.desk.execute("UPDATE hub.covered_repo SET state = 'retired' WHERE id = %s", repo_id)
    assert error(client.get(ask)) == there
    ops.desk.execute("UPDATE hub.covered_repo SET state = 'covered' WHERE id = %s", repo_id)
    assert error(client.get(ask)) == none("fork")
    listed = repo(ops, "someone-else/tool")
    assert error(client.get(ask)) == there
    ops.desk.execute("UPDATE hub.core_repo SET unlisted_at = now() WHERE id = %s", listed)
    assert error(client.get(ask)) == none("fork")
    ops.desk.execute("UPDATE hub.covered_pull SET state = 'closed', closed_at = now() WHERE repo_id = %s", repo_id)
    assert error(client.get(ask)) == there


def test_the_author_of_a_pull_request_outside_the_core_repositories_counts_once_it_is_read(ops: Ops) -> None:
    client = ops.fleet.client(ops.device)
    _task, session = ops.session()
    opener, other = record(ops, app=OTHER_APP, slug="other-app"), record(ops)
    ask = path(session, "someone-else/tool", act="change", number=7)
    assert error(client.get(ask)) == none("author")
    assert error(client.get(f"{ask}&opened={opener}")) == opens(opener, "other-app[bot]")
    repo_id = covered(ops)
    assert error(client.get(f"{ask}&opened={opener}")) == opens(opener, "other-app[bot]")  # not read yet
    for author, expected in (
        ("other-app[bot]", opens(opener, "other-app[bot]")),
        (LOGIN, opens(other)),
        ("x", none("author")),
    ):
        ops.desk.execute("UPDATE hub.covered_pull SET author = %s WHERE repo_id = %s", author, repo_id)
        assert error(client.get(f"{ask}&opened={opener}")) == expected


def test_only_a_session_of_the_asking_device_gets_an_account(
    ops: Ops, core_org: CoreOrg, monkeypatch: pytest.MonkeyPatch
) -> None:
    core(ops, core_org)
    record(ops)
    client = ops.fleet.client(ops.device)
    _task, session = ops.session()
    assert error(client.get(path(new_id()))) == none("session")
    with monkeypatch.context() as patched:  # the device is not assigned to the workgroup any more
        patched.setattr(DeviceView, "reads_wg", lambda _view, _wg: False)
        assert error(client.get(path(session))) == none("session")
    ops.desk.execute("UPDATE hub.session SET device_id = %s WHERE id = %s", new_id(), session)
    assert error(client.get(path(session))) == none("session")


def test_a_chosen_account_opens_the_pull_request_of_the_repositorys_branch_itself(ops: Ops, core_org: CoreOrg) -> None:
    """Review 2 of #4995: only where the hub knows the branch there. A choice for the session or the task is no answer
    to where a branch is; naming the account in the operation is one, its fork."""
    repo_id = core(ops, core_org)
    writer = record(ops)
    client = ops.fleet.client(ops.device)
    _task, session = ops.session()
    ask = path(session, act="pull", branch="work", chosen=1)
    assert error(client.get(ask)) == none("unknown")
    assert error(client.get(f"{ask}&named=1")) == none("fork")
    assert error(client.get(f"{ask}&here=1")) == none("chosen")
    placed(ops, repo_id, present=True, at=5, branch="work")
    for known in (ask, f"{ask}&named=1"):
        assert error(client.get(known)) == none("chosen")
    assert error(client.get(path(session, branch="work", chosen=1, named=1))) == named(writer)
    assert error(client.get(f"{ask}&fork=1")) == none("fork")


def test_history_the_device_could_not_read_names_no_place(ops: Ops, core_org: CoreOrg) -> None:
    """Review 2 of #4995: the device only says what is missing. The missing write may be newer than the open pull
    request from the fork and than all else the hub keeps, so the hub names no place where an account writes the
    repository; without one a commit or a push can only go to the fork, while the head of a pull request stays without
    a place (Review 2 of #5252)."""
    repo_id = core(ops, core_org)
    client = ops.fleet.client(ops.device)
    _task, session = ops.session()
    pulled(ops, repo_id, fork=True)
    asks = [path(session, act=act, branch="feature", login="someone", missing=1) for act in ("branch", "pull")]
    assert [error(client.get(ask)) for ask in asks] == [none("no_writer"), none("history")]
    other = record(ops, app=OTHER_APP, slug="other-app")
    for ask in asks:
        assert error(client.get(ask)) == none("unread")
        assert error(client.get(f"{ask}&chosen=1")) == none("unread")  # a choice does not say where the branch is
        assert error(client.get(f"{ask}&chosen=1&named=1")) == none("fork")
    ops.desk.execute("DELETE FROM hub.github_enablement WHERE identity_id = %s", other)
    record(ops)
    placed(ops, repo_id, present=True, at=5)
    for ask in asks:
        assert error(client.get(ask.replace("&missing=1", ""))) == none("fork")
        assert error(client.get(ask)) == none("history")
        assert error(client.get(f"{ask}&chosen=1")) == none("history")
        assert error(client.get(f"{ask}&chosen=1&named=1")) == none("fork")


def test_the_head_of_a_new_pull_request_nobody_wrote_in_the_repository_is_unknown(ops: Ops, core_org: CoreOrg) -> None:
    """A person may have pushed it into a fork alone: nothing is decided. A commit or a push makes its branch."""
    repo_id = core(ops, core_org)
    client = ops.fleet.client(ops.device)
    task, session = ops.session()
    ask = path(session, act="pull", branch="feature")
    # Review 2 of #5252: without an account that writes here the head is no more known than with one
    assert error(client.get(ask)) == none("unknown")
    placed(ops, repo_id, present=True, at=5, branch="there")
    assert error(client.get(path(session, act="pull", branch="there"))) == none("no_writer", "repository")
    assert error(client.get(path(session, branch="there"))) == none("no_writer", "fork")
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


def placed(
    ops: Ops, repo_id: str, *, present: bool | None, at: float, branch: str = "feature", timed: bool = False
) -> None:
    """The last delivered push or deletion of `branch`, `at` seconds after the hub's time, as a hub of before the bounds
    keeps it; `timed`: GitHub named the same time."""
    when = ops.hub.clock() + timedelta(seconds=at)
    ops.desk.execute(
        "INSERT INTO hub.core_branch_place AS b (repo_id, name, org_id, present, at, pushed_at)"
        " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (repo_id, name) DO UPDATE SET present = EXCLUDED.present,"
        " at = EXCLUDED.at, pushed_at = coalesce(EXCLUDED.pushed_at, b.pushed_at)",
        repo_id,
        branch,
        ops.scene.org,
        present,
        when,
        when if timed else None,
    )


def written(ops: Ops, at: float) -> UUID:
    """The event of a write the device saw end `at` seconds after the hub's time (a UUIDv7)."""
    millis = int((ops.hub.clock() + timedelta(seconds=at)).timestamp() * 1000)
    return UUID(int=millis << 80 | 7 << 76 | 2 << 62)


def lost(ops: Ops, repository: int | None, event: str | None, *, at: float, closed_by: str | None = None) -> None:
    """A delivery GitHub lists, `at` seconds after the hub's time, that the hub never got (`hub.gh_delivery_gap`)."""
    when = ops.hub.clock() + timedelta(seconds=at)
    ops.desk.execute(
        "INSERT INTO hub.gh_delivery_gap (hook, delivery_id, event, http_status, reason, delivered_at, listed_at,"
        " repository_id, closed_at, closed_by) VALUES ('app:agent', %s, %s, 502, 'failed', %s, %s, %s, %s, %s)",
        new_id(),
        event,
        when,
        when,
        repository,
        None if closed_by is None else when,
        closed_by,
    )


def test_a_write_counts_until_the_branch_is_deleted(ops: Ops, core_org: CoreOrg) -> None:
    """Blocker 3 of Review 2 of #4889: a task wrote the branch once, it was deleted, and its name is used again in a
    fork alone. Its pull request comes from the fork; the next write in the repository counts again."""
    repo_id = core(ops, core_org)
    writer = record(ops)
    client = ops.fleet.client(ops.device)
    task, session = ops.session()
    ask = path(session, act="pull", branch="feature", login="someone")
    wrote(ops, repo_id, task, at=10)
    assert error(client.get(ask)) == named(writer)
    placed(ops, repo_id, present=True, at=12)
    assert error(client.get(ask)) == named(writer)
    placed(ops, repo_id, present=False, at=20)
    assert error(client.get(ask)) == none("fork")
    assert error(client.get(path(session, branch="feature"))) == named(writer)  # a write makes the branch
    # the task's own newest write counts by its time; without one it is the commit to push, made for the repository
    assert error(client.get(f"{ask}&here=1&wrote={written(ops, 19)}")) == none("fork")
    assert error(client.get(f"{ask}&here=1&wrote={written(ops, 21)}")) == named(writer)
    assert error(client.get(f"{ask}&here=1")) == named(writer)
    pulled(ops, repo_id, fork=True)  # the deleted branch does not hold the next step of this pull request here
    again = path(session, branch="feature", login="someone", here=1)
    assert error(client.get(path(session, branch="feature", login="someone"))) == none("fork")
    assert error(client.get(f"{again}&wrote={written(ops, 19)}")) == none("fork")
    assert error(client.get(f"{again}&wrote={written(ops, 21)}")) == named(writer)
    wrote(ops, repo_id, task, at=30)
    assert error(client.get(ask)) == named(writer)
    placed(ops, repo_id, present=True, at=5, branch="person")  # pushed by nobody the hub knows a write of
    assert error(client.get(path(session, act="pull", branch="person"))) == named(writer)


def test_githubs_own_time_of_a_deletion_orders_it_with_the_tasks_write(ops: Ops, core_org: CoreOrg) -> None:
    """The deletion was made before the write and delivered after it: the write stands."""
    repo_id = core(ops, core_org)
    writer = record(ops)
    client = ops.fleet.client(ops.device)
    _task, session = ops.session()
    placed(ops, repo_id, present=False, at=40)
    ask = f"{path(session, act='pull', branch='feature')}&here=1&wrote={written(ops, 30)}"
    assert error(client.get(ask)) == none("fork")
    ops.desk.execute("UPDATE hub.core_branch_place SET pushed_at = %s", ops.hub.clock() + timedelta(seconds=25))
    assert error(client.get(ask)) == named(writer)


def test_a_deletion_delivered_late_takes_no_later_write_of_a_task_away(ops: Ops, core_org: CoreOrg) -> None:
    """Review 2 of #4995: a task made the branch again after its deletion, and the deletion is delivered last. By
    GitHub's time the write is the later one, so the pull request does not go to a fork."""
    repo_id = core(ops, core_org)
    writer = record(ops)
    client = ops.fleet.client(ops.device)
    task, session = ops.session()
    ask = path(session, act="pull", branch="feature")
    wrote(ops, repo_id, task, at=30)
    placed(ops, repo_id, present=False, at=40)
    assert error(client.get(ask)) == none("fork")  # without GitHub's time the delivery counts
    for deleted, expected in ((25, named(writer)), (30, named(writer)), (31, none("fork"))):
        when = ops.hub.clock() + timedelta(seconds=deleted)
        ops.desk.execute("UPDATE hub.core_branch_place SET pushed_at = %s", when)
        assert error(client.get(ask)) == expected


def test_a_place_the_deliveries_do_not_prove_is_unknown_until_a_write_since(ops: Ops, core_org: CoreOrg) -> None:
    """Review 2 of #4995: a push and a deletion of the same second (`handoff.PLACE`). Neither the repository nor the
    fork is named, unless a task wrote the branch since."""
    repo_id = core(ops, core_org)
    writer = record(ops)
    client = ops.fleet.client(ops.device)
    task, session = ops.session()
    ask = path(session, act="pull", branch="feature")
    wrote(ops, repo_id, task, at=10)
    placed(ops, repo_id, present=None, at=20)
    assert error(client.get(ask)) == none("unknown")
    assert error(client.get(f"{ask}&here=1&wrote={written(ops, 19)}")) == none("unknown")
    assert error(client.get(f"{ask}&here=1&wrote={written(ops, 21)}")) == named(writer)
    assert error(client.get(path(session, branch="feature"))) == named(writer)  # a write makes the branch
    wrote(ops, repo_id, task, at=21)
    assert error(client.get(ask)) == named(writer)


def test_a_deletion_without_githubs_time_takes_the_writes_before_its_delivery(ops: Ops, core_org: CoreOrg) -> None:
    """Review 2 of #5185: pushed at 10, written by the task at 11, and a deletion delivered at 20 that names no time. It
    may be the later one, so neither the kept write nor the device's own proves the branch; one since then does."""
    repo_id = core(ops, core_org)
    writer = record(ops)
    client = ops.fleet.client(ops.device)
    task, session = ops.session()
    now = ops.hub.clock()
    ask = path(session, act="pull", branch="feature")
    for present, at, pushed in ((True, 10, now + timedelta(seconds=10)), (False, 20, None)):
        place = {"full_name": REPO.lower(), "name": "feature", "present": present, "pushed": pushed}
        with storing(ops.hub.pool) as connection:
            connection.execute(handoff.PLACE, {**place, "received": now + timedelta(seconds=at)})
        if present:
            wrote(ops, repo_id, task, at=11)
            assert error(client.get(ask)) == named(writer)
    assert error(client.get(ask)) == none("unknown")
    assert error(client.get(f"{ask}&here=1&wrote={written(ops, 11)}")) == none("unknown")
    assert error(client.get(f"{ask}&here=1&wrote={written(ops, 21)}")) == named(writer)
    wrote(ops, repo_id, task, at=21)
    assert error(client.get(ask)) == named(writer)


def test_a_push_without_githubs_time_takes_no_proven_write_away(ops: Ops, core_org: CoreOrg) -> None:
    """Review 2 of #5282: deleted at 10, made again by the task at 11, and a push delivered at 20 without a time. The
    place itself is not proven any more, but the write is later than every deletion, whichever delivery came first."""
    repo_id = core(ops, core_org)
    writer = record(ops)
    client = ops.fleet.client(ops.device)
    task, session = ops.session()
    now = ops.hub.clock()
    deliveries = ((False, 10, now + timedelta(seconds=10)), (True, 20, None))
    for branch, order in (("feature", deliveries), ("other", deliveries[::-1])):
        ask = path(session, act="pull", branch=branch)
        wrote(ops, repo_id, task, branch, at=11)
        for present, at, pushed in order:
            place = {"full_name": REPO.lower(), "name": branch, "present": present, "pushed": pushed}
            with storing(ops.hub.pool) as connection:
                connection.execute(handoff.PLACE, {**place, "received": now + timedelta(seconds=at)})
        assert error(client.get(ask)) == named(writer)
        assert error(client.get(f"{ask}&here=1&wrote={written(ops, 11)}")) == named(writer)


@pytest.mark.parametrize(
    ("present", "counts"), [(None, 20), (False, 10)], ids=["the order is not known", "the branch is deleted"]
)
def test_a_row_of_a_hub_of_before_the_bounds_is_read_by_its_two_times(
    ops: Ops, core_org: CoreOrg, present: bool | None, counts: int
) -> None:
    """Review 2 of #5282: a row with GitHub's time 10 and the delivery at 20. Where that hub did not know the order, the
    deletion can have been made until the delivery; a deletion it knew was made at GitHub's time."""
    repo_id = core(ops, core_org)
    writer = record(ops)
    client = ops.fleet.client(ops.device)
    _task, session = ops.session()
    placed(ops, repo_id, present=present, at=20)
    ops.desk.execute("UPDATE hub.core_branch_place SET pushed_at = %s", ops.hub.clock() + timedelta(seconds=10))
    ask = f"{path(session, act='pull', branch='feature')}&here=1"
    before = none("unknown") if present is None else none("fork")
    assert error(client.get(f"{ask}&wrote={written(ops, counts - 1)}")) == before
    assert error(client.get(f"{ask}&wrote={written(ops, counts + 1)}")) == named(writer)


@pytest.mark.parametrize("present", [True, False])
def test_a_push_the_hub_never_stored_makes_the_kept_place_unknown(ops: Ops, core_org: CoreOrg, present: bool) -> None:
    """Review 1 of #4995: the lost push may have made or deleted the branch, so neither the repository nor the fork is
    named for the head of a new pull request. What a task wrote since and a later push count again."""
    repo_id = core(ops, core_org)
    writer = record(ops)
    client = ops.fleet.client(ops.device)
    task, session = ops.session()
    ops.desk.execute("UPDATE hub.core_repo SET github_id = 70 WHERE id = %s", repo_id)
    placed(ops, repo_id, present=present, at=20, timed=True)
    ask = path(session, act="pull", branch="feature")
    kept_place = named(writer) if present else none("fork")
    for repository, event, at, closed in (
        (70, "push", 10, None),  # before the kept one
        (71, "push", 30, None),  # another repository's
        (70, "issues", 30, None),
        (70, "push", 30, "stored"),  # it came after all
    ):
        lost(ops, repository, event, at=at, closed_by=closed)
        assert error(client.get(ask)) == kept_place
    unnamed: tuple[tuple[int | None, str | None], ...] = ((70, None), (None, "push"), (70, "push"))
    for repo_named, event_named in unnamed:
        ops.desk.execute("UPDATE hub.gh_delivery_gap SET closed_at = now(), closed_by = 'stored'")
        assert error(client.get(ask)) == kept_place
        lost(ops, repo_named, event_named, at=30)
        assert error(client.get(ask)) == none("unknown")
    assert error(client.get(f"{ask}&chosen=1")) == none("unknown")
    assert error(client.get(f"{ask}&chosen=1&named=1")) == none("fork")  # the way out
    # a write from before the lost push proves nothing, also one after the kept place: that push may have deleted it
    wrote(ops, repo_id, task, at=25)
    assert error(client.get(ask)) == none("unknown")
    for seconds, expected in ((19, none("unknown")), (29, none("unknown")), (30, named(writer))):
        assert error(client.get(f"{ask}&here=1&wrote={written(ops, seconds)}")) == expected
    assert error(client.get(path(session, branch="feature"))) == named(writer)  # a write makes the branch
    wrote(ops, repo_id, task, at=31)
    assert error(client.get(ask)) == named(writer)
    placed(ops, repo_id, present=present, at=35, timed=True)
    assert error(client.get(ask)) == kept_place


@pytest.mark.parametrize("order", [(10, 20), (20, 10)], ids=["in order", "the older one last"])
def test_pushes_without_githubs_time_prove_nothing_against_a_lost_one(
    ops: Ops, core_org: CoreOrg, order: tuple[int, int]
) -> None:
    """Review 2 of #5535: two pushes received at 10 and 20, neither with GitHub's time, and one lost at 15. Both may
    have been made before it, so the place is not known, whichever is handed on last. Red before: the newest one handed
    on decided it."""
    repo_id = core(ops, core_org)
    writer = record(ops)
    client = ops.fleet.client(ops.device)
    _task, session = ops.session()
    ops.desk.execute("UPDATE hub.core_repo SET github_id = 70 WHERE id = %s", repo_id)
    ask = path(session, act="pull", branch="feature")
    for seconds in order:
        received = ops.hub.clock() + timedelta(seconds=seconds)
        place = {"full_name": REPO.lower(), "name": "feature", "present": True, "pushed": None, "received": received}
        with storing(ops.hub.pool) as connection:
            connection.execute(handoff.PLACE, place)
    assert error(client.get(ask)) == named(writer)
    lost(ops, 70, "push", at=15)
    assert error(client.get(ask)) == none("unknown")
    assert error(client.get(path(session, branch="feature"))) == named(writer)  # a write makes the branch


def test_a_deletion_known_before_an_older_hub_wrote_stays_known(ops: Ops, core_org: CoreOrg) -> None:
    """Review 2 of #5535: written by the task in its fork at 10 and in the repository at 20, deleted there at 30, and
    made again by somebody else at 40, which a hub of before the bounds kept during a release. The write of 20 is not
    the one that made the branch, by that row and after the next delivery. Red before: the deletion was forgotten."""
    repo_id = core(ops, core_org)
    writer = record(ops)
    client = ops.fleet.client(ops.device)
    task, session = ops.session()
    now = ops.hub.clock()

    def delivered(present: bool, at: int) -> None:
        when = now + timedelta(seconds=at)
        place = {"full_name": REPO.lower(), "name": "feature", "present": present, "pushed": when, "received": when}
        with storing(ops.hub.pool) as connection:
            connection.execute(handoff.PLACE, place)

    forked = f"{path(session, branch='feature')}&fork=1&wrote={written(ops, 10)}"
    wrote(ops, repo_id, task, at=20)
    delivered(present=False, at=30)
    assert error(client.get(forked)) == none("fork")
    placed(ops, repo_id, present=True, at=40, timed=True)
    assert error(client.get(forked)) == none("fork")
    delivered(present=True, at=50)
    assert error(client.get(forked)) == none("fork")
    wrote(ops, repo_id, task, at=60)
    assert error(client.get(forked)) == named(writer)


def test_a_lost_push_counts_also_where_the_hub_keeps_no_place(ops: Ops, core_org: CoreOrg) -> None:
    """Review 2 of #4995: no push of the branch was ever delivered, and a later one of the repository was lost."""
    repo_id = core(ops, core_org)
    writer = record(ops)
    client = ops.fleet.client(ops.device)
    task, session = ops.session()
    ops.desk.execute("UPDATE hub.core_repo SET github_id = 70 WHERE id = %s", repo_id)
    ask = path(session, act="pull", branch="feature")
    wrote(ops, repo_id, task, at=10)
    assert error(client.get(ask)) == named(writer)
    lost(ops, 70, "push", at=20)
    assert error(client.get(ask)) == none("unknown")
    wrote(ops, repo_id, task, at=21)
    assert error(client.get(ask)) == named(writer)


def test_a_lost_push_before_one_without_githubs_time_counts_as_well(ops: Ops, core_org: CoreOrg) -> None:
    """Review 2 of #5282 with that of #4995: deleted at 10, made again by the task at 11, a push lost at 15, and one
    delivered at 20 that names no time. The lost one may have deleted the branch after the write, and the newest
    delivery does not say that it did not: only a write since the lost push counts."""
    repo_id = core(ops, core_org)
    writer = record(ops)
    client = ops.fleet.client(ops.device)
    task, session = ops.session()
    now = ops.hub.clock()
    ops.desk.execute("UPDATE hub.core_repo SET github_id = 70 WHERE id = %s", repo_id)
    ask = path(session, act="pull", branch="feature")
    wrote(ops, repo_id, task, at=11)
    for present, at, pushed in ((False, 10, now + timedelta(seconds=10)), (True, 20, None)):
        place = {"full_name": REPO.lower(), "name": "feature", "present": present, "pushed": pushed}
        with storing(ops.hub.pool) as connection:
            connection.execute(handoff.PLACE, {**place, "received": now + timedelta(seconds=at)})
    assert error(client.get(ask)) == named(writer)
    lost(ops, 70, "push", at=15)
    assert error(client.get(ask)) == none("unknown")
    wrote(ops, repo_id, task, at=16)
    assert error(client.get(ask)) == named(writer)


def test_a_write_the_hub_hears_of_after_a_deletion_revives_no_branch(ops: Ops, core_org: CoreOrg) -> None:
    """Review 2 of #4995: the device's report of a push waited, the branch was deleted meanwhile. The hub's time of the
    report is later than the deletion, the push may not be: neither the repository nor the fork is named."""
    repo_id = core(ops, core_org)
    writer = record(ops)
    client = ops.fleet.client(ops.device)
    task, session = ops.session()
    ask = path(session, act="pull", branch="feature")
    placed(ops, repo_id, present=False, at=20)
    wrote(ops, repo_id, task, began=10, at=15)
    assert error(client.get(ask)) == none("fork")  # heard before the deletion: it came before
    wrote(ops, repo_id, task, began=11, at=40)
    assert error(client.get(ask)) == none("unknown")
    assert error(client.get(path(session, branch="feature"))) == named(writer)  # a write makes the branch
    pulled(ops, repo_id, fork=True)  # the acting account's open pull request proves the fork
    assert error(client.get(path(session, branch="feature", login="someone"))) == none("fork")
    wrote(ops, repo_id, task, began=20, at=41)
    assert error(client.get(ask)) == named(writer)


def test_a_branch_the_task_made_again_in_the_repository_leaves_the_fork(ops: Ops, core_org: CoreOrg) -> None:
    """Review 2 of #4995: the task pushed in the fork on one device, made the branch in the repository on another one
    and came back. The device knows only the pushes, so it says `fork`; the hub kept the later write."""
    repo_id = core(ops, core_org)
    writer = record(ops)
    client = ops.fleet.client(ops.device)
    task, session = ops.session()
    ask = f"{path(session, branch='feature')}&fork=1"
    mine = f"{ask}&wrote={written(ops, 20)}"
    wrote(ops, repo_id, new_id(), at=30)  # another task's
    wrote(ops, repo_id, task, at=10)
    assert error(client.get(mine)) == none("fork")
    wrote(ops, repo_id, task, began=19, at=40)  # heard later, made before
    assert error(client.get(mine)) == none("fork")
    wrote(ops, repo_id, task, at=21)
    assert error(client.get(mine)) == named(writer)
    assert error(client.get(mine.replace("act=branch", "act=pull"))) == named(writer)
    assert error(client.get(ask)) == none("fork")  # the commit to push was made for the fork
    placed(ops, repo_id, present=False, at=25)
    assert error(client.get(mine)) == none("fork")


def test_an_app_that_may_only_read_the_repository_is_not_named(ops: Ops, core_org: CoreOrg) -> None:
    """Review 2 of #4995: the installation reaches the repository without the right to write it or to open a pull
    request there. GitHub would refuse the operation, so the acting account goes on as without an App."""
    repo_id = core(ops, core_org)
    writer = record(ops)
    client = ops.fleet.client(ops.device)
    _task, session = ops.session()
    placed(ops, repo_id, present=True, at=1)
    asked = [path(session), path(session, act="pull", branch="feature")]
    assert [error(client.get(ask)) for ask in asked] == [named(writer)] * 2
    ops.desk.execute("UPDATE hub.installation_reach SET read_only = %s", ["example-org/other"])
    assert [error(client.get(ask)) for ask in asked] == [named(writer)] * 2
    ops.desk.execute("UPDATE hub.installation_reach SET read_only = %s, writable = '{}'", [REPO.lower()])
    assert [error(client.get(ask)) for ask in asked] == [none("no_writer"), none("no_writer", "repository")]


def test_an_app_whose_right_to_write_the_kept_answer_does_not_say_is_a_gap(ops: Ops, core_org: CoreOrg) -> None:
    """Review 2 of #5300: a row of a hub of before the rights, one that hub answered again since, and a repository the
    answer said nothing about. None of them is taken for a right."""
    core(ops, core_org)
    writer = record(ops)
    client = ops.fleet.client(ops.device)
    _task, session = ops.session()
    ask = path(session)
    assert error(client.get(ask)) == named(writer)
    for change in (
        "writes_at = NULL, writable = '{}'",  # kept before the migration
        "writes_at = now(), read_at = now() + interval '1 second', writable = repos",  # the hub of before, later
        "writes_at = now(), read_at = now(), writable = '{}'",  # nothing said of the repository
    ):
        ops.desk.execute(f"UPDATE hub.installation_reach SET {change}")
        assert error(client.get(ask)) == none("unread"), change
    ops.desk.execute("UPDATE hub.installation_reach SET read_at = now(), writes_at = now(), writable = repos")
    assert error(client.get(ask)) == named(writer)


def test_an_answer_that_may_lack_repositories_refuses_no_writer(ops: Ops) -> None:
    """Review 2 of #5535: a further installation could not be verified, so the kept list does not name its repositories.
    That is no word that nobody writes them, also for an owner the list names: what is kept of that installation may be
    older than a new repository (Review 2 of #5708). A later full answer is. Red before: `no_writer`, and the branch
    went to a fork."""
    record(ops)
    client = ops.fleet.client(ops.device)
    _task, session = ops.session()
    reach(ops, "example-org/one")
    missing, listed = path(session, "someone-else/tool"), path(session, "example-org/two")
    assert [error(client.get(ask)) for ask in (missing, listed)] == [none("no_writer")] * 2
    ops.desk.execute("UPDATE hub.installation_reach SET partial_at = read_at")
    assert [error(client.get(ask)) for ask in (missing, listed)] == [none("unread")] * 2
    # only the account of the installation GitHub did not confirm is in doubt, there also what it calls read only
    read_only = path(session, "example-org/one")
    ops.desk.execute("UPDATE hub.installation_reach SET read_only = repos, writable = '{}'")
    for owners, expected in (
        (["example-org"], ("no_writer", "unread", "unread")),
        (["someone-else"], ("unread", "no_writer", "no_writer")),
        (None, ("unread", "unread", "no_writer")),
        ([""], ("unread", "unread", "no_writer")),  # an account the hub does not know
        (["", "example-org"], ("unread", "unread", "unread")),  # and one it knows beside it
    ):
        ops.desk.execute("UPDATE hub.installation_reach SET partial_owners = %s", owners)
        assert [error(client.get(ask)) for ask in (missing, listed, read_only)] == [none(item) for item in expected]
    moved = "read_at = read_at + interval '1 second', writes_at = writes_at + interval '1 second'"
    ops.desk.execute(f"UPDATE hub.installation_reach SET {moved}")
    assert [error(client.get(ask)) for ask in (missing, listed)] == [none("no_writer")] * 2


def delivered(ops: Ops, event: str, action: str | None, name: str, seconds: float) -> None:
    """A delivery about the repository `name`, stored `seconds` after the kept answer."""
    ops.desk.execute(
        "INSERT INTO hub.github_delivery_raw (seq, delivery_id, hook_id, event, action, owner, repository, headers,"
        " body, size, digest, received_at) SELECT (SELECT coalesce(max(seq), 0) + 1 FROM hub.github_delivery_raw),"
        " %s, %s, %s, %s, split_part(%s, '/', 1), %s, '{}', '{}', 2, sha256('{}'), i.read_at + %s * interval '1 second'"
        " FROM hub.installation_reach i",
        new_id(),
        new_id(),
        event,
        action,
        name,
        name,
        seconds,
    )


def test_an_answer_older_than_a_repository_refuses_no_writer(ops: Ops, monkeypatch: pytest.MonkeyPatch) -> None:
    """Review 2 of #5708: a second repository is made within the minute in which the asks of GitHub are spaced. The kept
    answer cannot name it, so the hub says that it does not know, from the moment the delivery is stored. Red before:
    `no_writer`, and the first branch went to a fork for up to 59 seconds."""
    writer = record(ops)
    client = ops.fleet.client(ops.device)
    _task, session = ops.session()
    reach(ops, "example-org/one")
    new, other = path(session, "Example-Org/New"), path(session, "example-org/other")
    for event, action, name, seconds in (
        ("repository", "created", "example-org/new", -1),  # the answer asked for after it
        ("repository", "deleted", "example-org/new", 5),
        ("repository", "edited", "example-org/new", 5),
        ("push", None, "example-org/new", 5),
    ):
        delivered(ops, event, action, name, seconds)
        assert error(client.get(new)) == none("no_writer"), (event, action)
    delivered(ops, "repository", "created", "example-org/new", 5)
    assert [error(client.get(ask)) for ask in (new, other)] == [none("unread"), none("no_writer")]
    delivered(ops, "repository", "renamed", "example-org/other", -5)
    assert error(client.get(other)) == none("no_writer")
    # an answer that rests on an earlier check of an installation knows only what GitHub told of before that one
    ops.desk.execute("UPDATE hub.installation_reach SET sure_at = read_at - interval '10 seconds'")
    assert error(client.get(other)) == none("unread")
    # the next answer names one of them, and not the other
    reached = "repos = %s, writable = %s, read_at = read_at + interval '90 seconds'"
    ops.desk.execute(
        f"UPDATE hub.installation_reach SET {reached}, writes_at = read_at + interval '90 seconds', sure_at = NULL",
        ["example-org/new"],
        ["example-org/new"],
    )
    assert [error(client.get(ask)) for ask in (new, other)] == [named(writer), none("no_writer")]
    # more deliveries than are looked through since the answer: nothing is known of a name
    monkeypatch.setattr(device_writer, "TOLD_MAX", 1)
    delivered(ops, "push", None, "example-org/new", 1)
    assert error(client.get(other)) == none("unread")


@pytest.mark.parametrize(
    ("event", "action", "read_only", "unnamed"),
    [
        ("installation", "new_permissions_accepted", "unread", "unread"),
        ("installation", "unsuspend", "unread", "unread"),
        ("installation", "created", "unread", "unread"),
        ("installation_repositories", "added", "no_writer", "unread"),
        ("installation_target", "renamed", "no_writer", "unread"),
        ("installation_repositories", "removed", "no_writer", "no_writer"),
        ("installation", "suspend", "no_writer", "no_writer"),
        ("installation", "deleted", "no_writer", "no_writer"),
    ],
)
def test_an_answer_older_than_an_installations_gain_refuses_no_writer(
    ops: Ops, event: str, action: str, read_only: str, unnamed: str
) -> None:
    """Review 1 of #5708: an installation gained rights or repositories after the kept answer, and GitHub has not
    answered since. The hub does not know then whether the App writes a repository of that account, and it knows it of
    every other account's. Red before: `no_writer`, and the branch went to a fork."""
    record(ops)
    client = ops.fleet.client(ops.device)
    _task, session = ops.session()
    reach(ops, "example-org/one", "another-org/one")
    ops.desk.execute("UPDATE hub.installation_reach SET read_only = repos, writable = '{}'")
    asked = [
        path(session, name) for name in ("example-org/one", "example-org/new", "another-org/one", "another-org/new")
    ]

    def found() -> list[Any]:
        return [error(client.get(ask)) for ask in asked]

    delivered(ops, event, action, "example-org/any", -1)  # the answer it asked for: no doubt is left of it
    assert found() == [none("no_writer")] * 4
    delivered(ops, event, action, "example-org/any", 5)
    assert found() == [none(read_only), none(unnamed), none("no_writer"), none("no_writer")]
    # GitHub said since that the installation ended, and then told of its return, which no answer confirmed yet
    ops.desk.execute("UPDATE hub.installation_reach SET ended_at = read_at + interval '90 seconds'")
    assert found() == [none("no_writer")] * 4
    ops.desk.execute("UPDATE hub.installation_reach SET failed_at = read_at + interval '1 hour'")
    delivered(ops, "installation", "unsuspend", "example-org/any", 95)
    assert found() == [none("unread"), none("unread"), none("no_writer"), none("no_writer")]


@pytest.mark.parametrize("cause", ["a deletion", "a lost push"])
def test_a_branch_somebody_else_made_again_is_not_the_tasks(ops: Ops, core_org: CoreOrg, cause: str) -> None:
    """Review 2 of #5300: written by the task in its fork at 10 and in the repository at 20, deleted there at 30, and
    made again at 40 by somebody else. The branch is there, and the task's write of 20 is not the one that made it: the
    task goes on in its fork until it writes the branch in the repository again. Red before: the push at 40 brought the
    write of 20 back."""
    repo_id = core(ops, core_org)
    writer = record(ops)
    client = ops.fleet.client(ops.device)
    task, session = ops.session()
    now = ops.hub.clock()
    ops.desk.execute("UPDATE hub.core_repo SET github_id = 70 WHERE id = %s", repo_id)

    def delivered(present: bool, at: int) -> None:
        when = now + timedelta(seconds=at)
        place = {"full_name": REPO.lower(), "name": "feature", "present": present, "pushed": when, "received": when}
        with storing(ops.hub.pool) as connection:
            connection.execute(handoff.PLACE, place)

    ask = path(session, branch="feature", login="someone")
    forked = f"{ask}&fork=1&wrote={written(ops, 10)}"
    here = f"{ask}&here=1&wrote={written(ops, 20)}"
    wrote(ops, repo_id, task, at=20)
    assert error(client.get(forked)) == named(writer)
    if cause == "a deletion":
        delivered(present=False, at=30)
    else:
        lost(ops, 70, "push", at=30)
    assert error(client.get(forked)) == none("fork")
    delivered(present=True, at=40)
    assert error(client.get(forked)) == none("fork")
    assert error(client.get(forked.replace("act=branch", "act=pull"))) == none("fork")
    assert error(client.get(ask)) == named(writer)  # nothing of the task's is in a fork: the branch is there
    pulled(ops, repo_id, fork=True)
    for asked in (ask, here):  # the open pull request from the fork: no write since holds the branch here
        assert error(client.get(asked)) == none("fork")
    wrote(ops, repo_id, new_id(), at=45)  # another task's own
    assert error(client.get(forked)) == none("fork")
    wrote(ops, repo_id, task, at=50)
    for asked in (forked, ask, here.replace(str(written(ops, 20)), str(written(ops, 50)))):
        assert error(client.get(asked)) == named(writer)


def test_a_request_reads_no_file_of_the_app(ops: Ops, core_org: CoreOrg, monkeypatch: pytest.MonkeyPatch) -> None:
    """Blocker 5 of Review 2 of #4889: the App's identity is read and checked when the hub starts."""
    core(ops, core_org)
    writer = record(ops)
    _task, session = ops.session()

    def read_again() -> None:
        raise AssertionError("the request read the App's identity")

    monkeypatch.setattr(identity, "load", read_again)
    assert APP.app_id == device_writer.APP_ID
    assert error(ops.fleet.client(ops.device).get(path(session))) == named(writer)


def test_a_branch_of_a_fork_stays_there(ops: Ops, core_org: CoreOrg) -> None:
    """What the device made in a fork, and the head of an open pull request from a fork that the acting account opened
    while no task wrote the branch in the repository, or for the asking task's own not the task itself since."""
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
    assert error(client.get(mine)) == none("fork")
    # another account's pull request the task took over comes from that account's fork
    for other in (ask, f"{ask}&login=other"):
        assert error(client.get(other)) == named(writer)
    # another task's later write leaves it there; the task's own later one takes the branch into the repository
    wrote(ops, repo_id, new_id(), at=30)
    assert error(client.get(mine)) == none("fork")
    wrote(ops, repo_id, task, at=60)
    assert error(client.get(mine)) == named(writer)
    ops.desk.execute("UPDATE hub.core_pull SET state = 'closed', closed_at = now() WHERE repo_id = %s", repo_id)
    assert error(client.get(mine)) == named(writer)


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
    assert error(client.get(f"{ask}&opened={opener}")) == opens(opener, "other-app[bot]")
    for other in (new_id(), record(ops, app=None), record(ops, enabled=False)):
        assert error(client.get(f"{ask}&opened={other}")) == none("author")
    pulled(ops, repo_id, fork=True)
    assert error(client.get(ask)) == none("author")  # a person opened it: no writer takes its place
    assert error(client.get(f"{ask}&opened={opener}")) == none("author")  # the author the hub keeps counts
    for author, expected in (
        ("Other-App[bot]", opens(opener, "other-app[bot]")),
        (LOGIN, opens(writer)),
        ("other-app", none("author")),
        ("third-app[bot]", none("author")),
    ):
        ops.desk.execute("UPDATE hub.core_pull SET author = %s WHERE repo_id = %s", author, repo_id)
        assert error(client.get(ask)) == expected
    # the App that opened it, once the workgroup may not use it any more
    ops.desk.execute("UPDATE hub.core_pull SET author = %s WHERE repo_id = %s", "other-app[bot]", repo_id)
    ops.desk.execute("DELETE FROM hub.github_enablement WHERE identity_id = %s", opener)
    assert error(client.get(ask)) == none("author")


def test_where_a_branch_is_counts_in_a_repository_that_is_only_shown_as_well(ops: Ops, core_org: CoreOrg) -> None:
    """The hub keeps pull requests and writes of a core repository it does not coordinate, so they decide there too."""
    repo_id = core(ops, core_org)
    writer = record(ops)
    pulled(ops, repo_id, fork=True)
    ops.desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", repo_id)
    client = ops.fleet.client(ops.device)
    task, session = ops.session()
    ask = path(session, branch="feature", login="someone")
    assert error(client.get(ask)) == none("fork")
    wrote(ops, repo_id, task)
    assert error(client.get(ask)) == named(writer)


def test_every_branch_name_an_operation_takes_can_be_asked_for(ops: Ops) -> None:
    """An operation counts characters (200), so a name of two-byte letters has more bytes than a limit in bytes of the
    same number would let through after the branch was made."""
    limit = json.loads((CONTRACTS / "ops" / "rules.json").read_text(encoding="utf-8"))["branch"]["max_length"]
    writer = record(ops)
    reach(ops, REPO.lower())
    _task, session = ops.session()
    name = "\u00e4" * 130 + "/" + "\u00e4" * (limit - 131)
    assert (len(name), len(name.encode()) > device_writer.BRANCH_MAX) == (limit, True)
    client = ops.fleet.client(ops.device)
    assert error(client.get(path(session, branch=name))) == named(writer)
    longest = "\u00e4" * device_writer.BRANCH_MAX
    assert error(client.get(path(session, branch=longest))) == named(writer)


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
        ({"here": "1", "wrote": "x"}, ["/wrote"]),
        ({"missing": "0", "named": "0"}, ["/missing", "/named"]),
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
