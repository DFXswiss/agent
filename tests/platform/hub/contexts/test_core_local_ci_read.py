"""U-HUB-records (docs/platform/pull-request-records.md, "The local CI record"):
`GET /v1/device/core-local-ci/{owner}/{name}/{number}?head=<sha>` answers the local CI records of one head of a pull
request of a core repository while the switches `pull_records`, `pull_records_local_ci` and `records_decide` are on
(`agent_hub.records.device_local_ci`), so a device that judges the local CI report reads the records instead of the
comments; while one of them is off it answers that the comments decide."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from agent_hub import features
from agent_hub.features import Switches
from agent_hub.records import device_local_ci
from tests.platform.hub.contexts.support import NOT_CONTRACT, error
from tests.platform.hub.contexts.test_core_pull_read import kept
from tests.platform.hub.contexts.test_core_pull_task import SHA, CoreOrg, core_org, fresh_budget, ops, repo
from tests.platform.hub.contexts.test_pr_involvement import REPO
from tests.platform.hub.operations.support import Ops
from tests.platform.hub.orgs.support import new_id
from tests.platform.hub.tasks.support import audit_rows

__all__ = ["core_org", "fresh_budget", "ops"]  # the fixtures of the module they come from
BASE = "e" * 40
DIGESTS = ["a" * 64, "b" * 64]
"""The digests of the definitions of the two jobs of `record`."""
RECORD = """
INSERT INTO hub.pull_record (id, org_id, wg_id, repo_id, number, kind, head_sha, session_id, task_id, at, base_sha,
  ran_at, runner_version, ci_private, ci_omitted, ci_jobs, ci_outcomes, ci_exits, ci_durations_ms, ci_timeouts_ms,
  ci_digests)
VALUES (gen_random_uuid(), %s, %s, %s, 7, 'local_ci', %s, gen_random_uuid(), gen_random_uuid(), %s, %s, %s, 47, true,
  %s, %s, %s, %s, %s, %s, %s)
"""
"""One local CI record of #7 of a session the test does not need."""
IN_ADDITION = Switches("dev", frozenset(features.FEATURES) - {features.RECORDS_DECIDE})
"""`pull_records` on, `records_decide` off: the comments decide."""
KIND_OFF = Switches("dev", frozenset(features.FEATURES) - {features.PULL_RECORDS_LOCAL_CI})
"""`pull_records` and `records_decide` on, the switch of the kind `local_ci` off: the comments decide."""
NO_PULL_RECORDS = Switches("dev", frozenset(features.FEATURES) - {features.PULL_RECORDS})
"""`records_decide` and the switch of the kind on, `pull_records` off: the comments decide."""


def path(number: int = 7, head: str = SHA, repo_name: str = REPO) -> str:
    return f"/v1/device/core-local-ci/{repo_name}/{number}?head={head}"


def record(ops: Ops, repo_id: str, *, head: str = SHA, minutes: int = 0, omitted: str | None = None) -> None:
    """A local CI record of #7 at `head`, run `minutes` before the hub's time: two jobs, one failed (none when
    `omitted`)."""
    ran_at = ops.hub.clock().replace(microsecond=0) - timedelta(minutes=minutes)
    jobs = [] if omitted else ["ruff", "pytest-unit"]
    ops.desk.execute(
        RECORD,
        ops.scene.org,
        ops.desk.wg,
        repo_id,
        head,
        ran_at,
        BASE,
        ran_at,
        omitted,
        jobs,
        ["pass", "fail"][: len(jobs)],
        [0, 1][: len(jobs)],
        [4200, 91_000][: len(jobs)],
        [600_000, 1_800_000][: len(jobs)],
        DIGESTS[: len(jobs)],
    )


def test_the_records_of_a_head_are_answered_while_they_decide(ops: Ops, core_org: CoreOrg) -> None:
    """The comments decide for a device outside the core organization and for a repository outside the core list;
    for a core repository the records of the head, newest run first, also when the hub keeps no such pull request."""
    client = ops.fleet.client(ops.device)
    not_core = (200, {"records": False, "reason": "not_core"})
    assert error(client.get(path())) == not_core  # no core organization
    repo_id = repo(ops, REPO.lower())
    core_org(ops.scene.org)
    assert error(client.get(path())) == (200, {"records": True, "head_sha": SHA, "pull": None, "local_ci": []})
    kept(ops, repo_id)
    pull = {"number": 7, "head_sha": SHA}
    assert error(client.get(path())) == (200, {"records": True, "head_sha": SHA, "pull": pull, "local_ci": []})
    record(ops, repo_id, minutes=30)
    record(ops, repo_id, minutes=5, omitted="markdown")
    record(ops, repo_id, head="c" * 40)  # another head: not named
    status, body = error(client.get(path()))
    assert (status, body["pull"], len(body["local_ci"])) == (200, pull, 2)
    newest, older = body["local_ci"]
    assert (newest["omitted"], newest["jobs"]) == ("markdown", [])
    assert older == {
        "ran_at": older["ran_at"],
        "base_sha": BASE,
        "private": True,
        "omitted": None,
        "jobs": [
            {
                "id": "ruff",
                "result": "pass",
                "exit_code": 0,
                "duration_ms": 4200,
                "timeout_ms": 600_000,
                "digest": DIGESTS[0],
            },
            {
                "id": "pytest-unit",
                "result": "fail",
                "exit_code": 1,
                "duration_ms": 91_000,
                "timeout_ms": 1_800_000,
                "digest": DIGESTS[1],
            },
        ],
    }
    assert newest["ran_at"] > older["ran_at"]
    # an earlier head the device still judges: its records, with the head the hub keeps now
    status, body = error(client.get(path(head="c" * 40)))
    assert (body["head_sha"], body["pull"], len(body["local_ci"])) == ("c" * 40, pull, 1)
    # the owner and name in any case; another repository, an unlisted or uncoordinated one: the comments decide
    assert error(client.get(path(repo_name=REPO.upper())))[1]["records"] is True
    assert error(client.get(path(repo_name="example-org/unknown"))) == not_core
    ops.desk.execute("UPDATE hub.core_repo SET coordinated = false WHERE id = %s", repo_id)
    assert error(client.get(path())) == not_core
    ops.desk.execute("UPDATE hub.core_repo SET coordinated = true, unlisted_at = now() WHERE id = %s", repo_id)
    assert error(client.get(path())) == not_core
    # a device of no workgroup of the core organization
    core_org(new_id())
    assert error(client.get(path())) == not_core
    assert {row[0] for row in audit_rows(ops.desk, "read.device.core_local_ci")} == {"device"}


def test_at_most_max_runs_records_are_named(ops: Ops, core_org: CoreOrg) -> None:
    client = ops.fleet.client(ops.device)
    repo_id = repo(ops, REPO.lower())
    core_org(ops.scene.org)
    kept(ops, repo_id)
    for minutes in range(device_local_ci.MAX_RUNS + 2):
        record(ops, repo_id, minutes=minutes)
    found = error(client.get(path()))[1]["local_ci"]
    assert len(found) == device_local_ci.MAX_RUNS
    assert found == sorted(found, key=lambda item: item["ran_at"], reverse=True)


@pytest.mark.parametrize(
    "switches", [IN_ADDITION, KIND_OFF, NO_PULL_RECORDS], ids=["records-in-addition", "kind-off", "no-pull-records"]
)
def test_while_records_decide_is_off_the_comments_decide(ops: Ops, core_org: CoreOrg) -> None:
    """A switch off: the hub answers `switch` and reads nothing, also for a core repository with records."""
    client = ops.fleet.client(ops.device)
    repo_id = repo(ops, REPO.lower())
    core_org(ops.scene.org)
    kept(ops, repo_id)
    record(ops, repo_id)
    assert error(client.get(path())) == (200, {"records": False, "reason": "switch"})


def test_a_malformed_request_is_refused(ops: Ops, core_org: CoreOrg) -> None:
    client = ops.fleet.client(ops.device)
    core_org(ops.scene.org)
    for bad in ("-x/r/7", "o/r/0", "o/r/2147483648", "o/r/x"):
        assert error(client.get(f"/v1/device/core-local-ci/{bad}?head={SHA}"))[0] == 404
    refused: Any = (400, {"error": "request_invalid", "detail": {"pointers": ["/head"]}})
    assert error(client.get(f"/v1/device/core-local-ci/{REPO}/7", extensions=NOT_CONTRACT)) == refused
    assert error(client.get(path(head="A" * 40), extensions=NOT_CONTRACT)) == refused
    assert error(client.get(path(head="a" * 39), extensions=NOT_CONTRACT)) == refused
