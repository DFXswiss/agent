"""U-HUB-pulls (ADR-1417 amendment of 2026-12-21): `GET /v1/device/core-pulls/{owner}/{name}/{number}` answers the state
of a core pull request the hub's reader keeps fresh, on a real PostgreSQL (`agent_hub.pulls.device_pull`), so a
session's brief `github.get_pull_request` needs no request to GitHub; anything else tells the device to read GitHub."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from agent_hub.crypto.encoding import format_time
from agent_hub.pulls import device_pull
from tests.platform.hub.contexts.support import error
from tests.platform.hub.contexts.test_core_pull_task import SHA, CoreOrg, core_org, fresh_budget, ops, pull_row, repo
from tests.platform.hub.contexts.test_pr_involvement import REPO
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows

__all__ = ["core_org", "fresh_budget", "ops"]  # the fixtures of the module they come from
BASE_SHA = "b" * 40
PATH = f"/v1/device/core-pulls/{REPO}/7"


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


def test_a_fresh_core_pull_request_is_answered_from_the_hub(ops: Ops, core_org: CoreOrg) -> None:
    client = ops.fleet.client(ops.device)
    not_core = (200, {"kept": False, "reason": "not_core"})
    assert error(client.get(PATH)) == not_core  # no core organization
    repo_id = repo(ops, REPO.lower())
    core_org(ops.scene.org)
    assert error(client.get(PATH)) == (200, {"kept": False, "reason": "reader"})  # the reader is not configured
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
    assert error(client.get(PATH)) == (200, {"kept": True, "pull": answer})
    # the owner and name in any case: GitHub's names are case-insensitive
    assert error(client.get(f"/v1/device/core-pulls/{REPO.upper()}/7")) == (200, {"kept": True, "pull": answer})
    assert error(client.get(f"/v1/device/core-pulls/{REPO}/8")) == (200, {"kept": False, "reason": "not_kept"})
    assert error(client.get("/v1/device/core-pulls/example-org/unknown/7")) == not_core
    # a device of no workgroup of the core organization reads GitHub
    core_org(new_id())
    assert error(client.get(PATH)) == not_core
    # the read log (repeated reads of one target fold into one row, `audit.repeat`)
    logged = {(row[0], row[2]) for row in audit_rows(ops.desk, "read.device.core_pull")}
    assert logged == {("device", "7"), ("device", "8")}


def test_what_the_hub_does_not_keep_fresh_goes_to_github(ops: Ops, core_org: CoreOrg) -> None:
    client = ops.fleet.client(ops.device)
    repo_id = repo(ops, REPO.lower())
    core_org(ops.scene.org)
    kept(ops, repo_id)

    def reason() -> Any:
        status, body = error(client.get(PATH))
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
    status, body = error(client.get(PATH))
    assert (status, body["pull"]["state"], body["pull"]["mergeable"]) == (200, "merged", None)
    ops.desk.execute(
        "UPDATE hub.core_repo SET reader = 'throttled', reconcile_seconds = NULL, reader_reset_at = %s WHERE id = %s",
        ops.hub.clock(),
        repo_id,
    )
    assert reason() == "reader"
    # a malformed owner, name or number names nothing
    for path in ("-x/r/7", "o/r/0", "o/r/2147483648", "o/r/x"):
        assert error(client.get(f"/v1/device/core-pulls/{path}"))[0] == 404
