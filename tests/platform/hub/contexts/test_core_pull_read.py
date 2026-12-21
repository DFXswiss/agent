"""U-HUB-pulls (ADR-1417 addendum of 2026-12-21): `GET /v1/device/core-pulls/{owner}/{name}/{number}?session=<id>`
answers the state of a core pull request the hub's reader keeps fresh, on a real PostgreSQL
(`agent_hub.pulls.device_pull`), so a session's brief `github.get_pull_request` needs no request to GitHub; the hub also
decides that a write of the session's task it may not have read yet sends the device to GitHub."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from agent_hub.crypto.encoding import format_time
from agent_hub.pulls import device_pull
from tests.platform.hub.contexts.support import NOT_CONTRACT, error
from tests.platform.hub.contexts.test_core_pull_task import SHA, CoreOrg, core_org, fresh_budget, ops, pull_row, repo
from tests.platform.hub.contexts.test_pr_involvement import REPO
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows

__all__ = ["core_org", "fresh_budget", "ops"]  # the fixtures of the module they come from
BASE_SHA = "b" * 40


def path(session: str, number: int = 7, repo_name: str = REPO) -> str:
    return f"/v1/device/core-pulls/{repo_name}/{number}?session={session}"


def kept(ops: Ops, repo_id: str) -> None:
    """Pull request #7 of `repo_id` as a reconciliation of the reader leaves it: reader `ok`, merge state current."""
    pull_row(ops, repo_id, 7, "01a29973 - Fewer GitHub requests")
    ops.desk.execute(
        "UPDATE hub.core_repo SET reader = 'ok', reconcile_seconds = 60, reconciled_at = %s WHERE id = %s",
        ops.hub.clock(),
        repo_id,
    )
    ops.desk.execute(
        "UPDATE hub.core_pull SET mergeable = 'clean', mergeable_head_sha = head_sha, mergeable_base_sha = %s,"
        " mergeable_current = true, ci = 'pending', draft = true WHERE repo_id = %s AND number = 7",
        BASE_SHA,
        repo_id,
    )


def operation(ops: Ops, task: str, session: str, op_type: str, *, state: str, finished: float | None) -> None:
    """An operation of the task, finished `finished` seconds after the hub's time (None: not finished)."""
    now = ops.hub.clock()
    ops.desk.execute(
        "INSERT INTO hub.operation (id, org_id, wg_id, task_id, session_id, device_id, actor_id, type, state,"
        " created_at, finished_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        new_id(),
        ops.scene.org,
        ops.desk.wg,
        task,
        session,
        ops.device.id,
        ops.scene.writer.id,
        op_type,
        state,
        now - timedelta(minutes=5),
        None if finished is None else now + timedelta(seconds=finished),
    )


def test_a_fresh_core_pull_request_is_answered_from_the_hub(ops: Ops, core_org: CoreOrg) -> None:
    client = ops.fleet.client(ops.device)
    _task, session = ops.session()
    not_core = (200, {"kept": False, "reason": "not_core"})
    assert error(client.get(path(session))) == not_core  # no core organization
    repo_id = repo(ops, REPO.lower())
    core_org(ops.scene.org)
    # the reader is not configured
    assert error(client.get(path(session))) == (200, {"kept": False, "reason": "reader"})
    kept(ops, repo_id)
    answer = {
        "number": 7,
        "title": "01a29973 - Fewer GitHub requests",
        "state": "open",
        "draft": True,
        "head": {"ref": "feature", "sha": SHA},
        "base": {"ref": "develop", "sha": BASE_SHA},
        "mergeable": "clean",
        "ci": "pending",
        "as_of": format_time(ops.hub.clock()),
    }
    assert error(client.get(path(session))) == (200, {"kept": True, "pull": answer})
    # the owner and name in any case: GitHub's names are case-insensitive
    assert error(client.get(path(session, repo_name=REPO.upper()))) == (200, {"kept": True, "pull": answer})
    assert error(client.get(path(session, 8))) == (200, {"kept": False, "reason": "not_kept"})
    assert error(client.get(path(session, repo_name="example-org/unknown"))) == not_core
    # a session placed on no device (or another one), or one the hub does not know, is no session of this device
    other = ops.session()[1]
    ops.desk.execute("UPDATE hub.session SET device_id = NULL WHERE id = %s", other)
    assert error(client.get(path(other))) == (200, {"kept": False, "reason": "session"})
    assert error(client.get(path(new_id()))) == (200, {"kept": False, "reason": "session"})
    # a session of another organization on the same device (a device may serve several) reads GitHub with its own
    # identity: the hub names a core pull request in the clear only to a session of the core organization
    foreign = ops.session()[1]
    ops.desk.execute("UPDATE hub.session SET org_id = %s WHERE id = %s", new_id(), foreign)
    assert error(client.get(path(foreign))) == not_core
    # a device of no workgroup of the core organization reads GitHub
    core_org(new_id())
    assert error(client.get(path(session))) == not_core
    # the read log (repeated reads of one target fold into one row, `audit.repeat`)
    logged = {(row[0], row[2]) for row in audit_rows(ops.desk, "read.device.core_pull")}
    assert logged == {("device", "7"), ("device", "8")}


def test_what_the_hub_does_not_keep_fresh_goes_to_github(ops: Ops, core_org: CoreOrg) -> None:
    client = ops.fleet.client(ops.device)
    _task, session = ops.session()
    repo_id = repo(ops, REPO.lower())
    core_org(ops.scene.org)
    kept(ops, repo_id)

    def reason() -> Any:
        status, body = error(client.get(path(session)))
        assert status == 200
        return body.get("reason")

    assert reason() is None
    old = ops.hub.clock() - timedelta(seconds=device_pull.FRESH_S + 1)
    ops.desk.execute("UPDATE hub.core_pull SET read_at = %s WHERE repo_id = %s", old, repo_id)
    assert reason() is None  # the repository's last reconciliation is fresh: so is the row
    ops.desk.execute("UPDATE hub.core_repo SET reconciled_at = %s WHERE id = %s", old, repo_id)
    assert reason() == "stale"
    ops.desk.execute("UPDATE hub.core_pull SET read_at = %s WHERE repo_id = %s", ops.hub.clock(), repo_id)
    assert reason() is None
    # GitHub computes the merge state of a new head or base: the hub has none of the current head
    ops.desk.execute("UPDATE hub.core_pull SET mergeable_current = false WHERE repo_id = %s", repo_id)
    assert reason() == "mergeable"
    ops.desk.execute(
        "UPDATE hub.core_pull SET mergeable_current = true, head_sha = %s WHERE repo_id = %s", "c" * 40, repo_id
    )
    assert reason() == "mergeable"
    # a merged pull request keeps its last merge state and needs none of a head: mergeable null
    ops.desk.execute("UPDATE hub.core_pull SET state = 'merged' WHERE repo_id = %s", repo_id)
    status, body = error(client.get(path(session)))
    assert (status, body["pull"]["state"], body["pull"]["mergeable"]) == (200, "merged", None)
    ops.desk.execute(
        "UPDATE hub.core_repo SET reader = 'throttled', reconcile_seconds = NULL, reader_reset_at = %s WHERE id = %s",
        ops.hub.clock(),
        repo_id,
    )
    assert reason() == "reader"
    # a malformed owner, name or number names nothing; a missing or malformed session is refused
    for bad in ("-x/r/7", "o/r/0", "o/r/2147483648", "o/r/x"):
        assert error(client.get(f"/v1/device/core-pulls/{bad}?session={session}"))[0] == 404
    refused = (400, {"error": "request_invalid", "detail": {"pointers": ["/session"]}})
    assert error(client.get(f"/v1/device/core-pulls/{REPO}/7", extensions=NOT_CONTRACT)) == refused
    assert error(client.get(path("x"), extensions=NOT_CONTRACT)) == refused


def test_a_write_of_the_task_the_hub_has_not_read_goes_to_github(ops: Ops, core_org: CoreOrg) -> None:
    """The hub decides: a push, a change of the pull request or a dispatch of the session's task still running, or
    finished after the hub's state less `SKEW_S`, sends the device to GitHub; one the reader read after it does not,
    nor does a write that changes nothing the answer names, a refused one or one of another task."""
    client = ops.fleet.client(ops.device)
    task, session = ops.session()
    other_task, other_session = ops.session()
    repo_id = repo(ops, REPO.lower())
    core_org(ops.scene.org)
    kept(ops, repo_id)

    def reason() -> Any:
        return error(client.get(path(session)))[1].get("reason")

    operation(ops, task, session, "github.commit", state="succeeded", finished=30)  # moves nothing on GitHub
    operation(ops, task, session, "github.push", state="rejected", finished=None)  # did nothing
    operation(ops, other_task, other_session, "github.push", state="succeeded", finished=30)  # another task's
    operation(ops, task, session, "github.push", state="succeeded", finished=-device_pull.SKEW_S - 1)  # read after it
    assert reason() is None
    operation(ops, task, session, "github.push", state="executing", finished=None)
    assert reason() == "written"
    finish = "UPDATE hub.operation SET state = 'succeeded', finished_at = %s WHERE state = 'executing'"
    ops.desk.execute(finish, ops.hub.clock())
    assert reason() == "written"  # finished within `SKEW_S` of the hub's state: maybe unread
    ops.hub.clock.advance(device_pull.SKEW_S + 1)
    ops.desk.execute("UPDATE hub.core_pull SET read_at = %s WHERE repo_id = %s", ops.hub.clock(), repo_id)
    assert reason() is None  # the reader read the pull request after the push
    operation(ops, task, session, "github.workflow_dispatch", state="succeeded", finished=1)
    assert reason() == "written"
