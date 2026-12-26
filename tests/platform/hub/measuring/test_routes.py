"""The start by hand, the plan of the VMs and the reads of the measuring runs (03-api.md section 4.22, ADR-2852): an
admin starts and stops, a member reads, a second start joins, and the job plans the VMs from the hub's lists."""

from __future__ import annotations

from typing import Any

import pytest

from agent_hub.measuring import plan, read, repositories
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.pulls.routes.support import SHA_A, SHA_B, Seed

Json = dict[str, Any]
CORE, OTHER = "invented-org/core", "invented-org/other"


@pytest.fixture
def seed(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> Seed:
    """Two measured repositories of the organization, the second known by its alias alone and not read yet."""
    measured = (repositories.Repository(CORE, 2, 30), repositories.Repository("alias:back", 1, 5))
    monkeypatch.setattr(repositories, "measured", lambda: measured)
    seed = Seed(desk.hub.pool, desk.scene.org, desk.hub.clock())
    core = seed.repo(CORE)
    seed.branch(core, "develop", head_sha=SHA_A)
    seed.branch(core, "staging", head_sha=SHA_B)
    seed.branch(seed.repo(None, alias="back"), "develop")
    seed.branch(seed.repo(OTHER), "develop", head_sha=SHA_A)  # listed, not measured
    for branch in ("develop", "staging"):
        for name in ("test-results", "response-times"):
            kept = {"org_id": seed.org, "repo_id": core, "branch": branch, "list": name, "seen_at": seed.now}
            seed.insert("core_list", {**kept, "path": f"docs/{name}.csv"})
    row(seed, core, "test-results", "long", duration=900, cores=3)
    row(seed, core, "test-results", "never", state="never")
    row(seed, core, "test-results", "gone", gone_at=seed.now)
    row(seed, core, "test-results", "released", branch="staging")
    for endpoint in ("GET /a", "GET /b", "GET /c"):
        row(seed, core, "response-times", endpoint)
    return seed


def row(seed: Seed, repo: str, name: str, entry: str, **values: Any) -> None:
    kept = {"org_id": seed.org, "repo_id": repo, "branch": "develop", "list": name, "entry": entry, "state": "run"}
    seed.insert("core_list_row", {**kept, "at": seed.now, **values})


def path(desk: Desk) -> str:
    return f"/v1/orgs/{desk.scene.org}/measuring-runs"


def start(desk: Desk, repo: Any, status: int = 200, actor: Any = None) -> Json:
    extensions = NOT_CONTRACT if status == 400 else {}
    answer = (actor or desk.scene.admin).browser.post(path(desk), json={"repo": repo}, extensions=extensions)
    assert answer.status_code == status, answer.text
    return dict(answer.json())


def listed(desk: Desk, status: int = 200, actor: Any = None, **params: str) -> Json:
    extensions = NOT_CONTRACT if status == 400 else {}
    answer = (actor or desk.scene.reader).browser.get(path(desk), params=params, extensions=extensions)
    assert answer.status_code == status, answer.text
    return dict(answer.json())


def stop(desk: Desk, run: str, status: int = 200, actor: Any = None) -> Json:
    path = f"/v1/orgs/{desk.scene.org}/measuring-runs/{run}/stop"
    answer = (actor or desk.scene.admin).browser.post(path, json={})
    assert answer.status_code == status, answer.text
    return dict(answer.json())


def audit(desk: Desk, action: str) -> list[tuple[str, str]]:
    rows = desk.fleet.rows("SELECT actor_id, target_id FROM hub.audit WHERE action = %s ORDER BY seq", action)
    return [(str(item[0]), str(item[1])) for item in rows]


def test_an_admin_starts_all_and_a_second_start_joins(desk: Desk, seed: Seed) -> None:
    [core, back] = start(desk, None)["runs"]
    assert (core["repo"], core["alias"], core["joined"], core["reason"]) == (CORE, None, False, None)
    assert back == {"repo": None, "alias": "back", "id": None, "joined": False, "reason": "not_read"}
    assert start(desk, "Invented-Org/Core")["runs"] == [{**core, "joined": True}]
    assert audit(desk, "measuring_run.start") == [(str(desk.scene.admin.id), core["id"])]
    [run] = listed(desk)["runs"]
    assert (run["id"], run["head"], run["state"]) == (core["id"], SHA_A, "listing")
    assert (run["started_by"], run["night"]) == (str(desk.scene.admin.id), None)
    assert start(desk, "back")["runs"] == [back]
    assert listed(desk)["repositories"] == [{"repo": CORE, "alias": None}, {"repo": None, "alias": "back"}]


@pytest.mark.parametrize("repo", [OTHER, "invented-org/unknown", "nope"])
def test_only_a_measured_repository_is_started(desk: Desk, seed: Seed, repo: str) -> None:
    assert start(desk, repo, status=404)["error"] == "not_found"
    assert listed(desk)["runs"] == []


def test_the_hub_plans_the_vms_from_its_lists_of_develop(desk: Desk, seed: Seed) -> None:
    start(desk, CORE)
    assert plan.plan_waiting(desk.hub.app.state.hub) == 1
    assert plan.plan_waiting(desk.hub.app.state.hub) == 0
    vms = desk.fleet.rows(
        "SELECT j.kind, j.cores, j.seconds, array_agg(r.entry ORDER BY r.entry) FROM hub.measuring_job j"
        " JOIN hub.measuring_row r ON r.job_id = j.id GROUP BY j.id ORDER BY j.seconds DESC"
    )
    assert [tuple(vm) for vm in vms] == [
        ("test", 4, 1800, ["never"]),
        ("test", 4, 900, ["long"]),  # three cores are no size of a VM
        ("time", 2, 60, ["GET /a", "GET /b"]),
        ("time", 2, 30, ["GET /c"]),
    ]
    [run] = listed(desk)["runs"]
    assert run["state"] == "measuring"
    assert run["vms"] == {"waiting": 4, "placed": 0, "done": 0, "unfinished": 0}
    assert run["rows"] == {"total": 5, "passed": 0, "failed": 0}


def test_a_repository_that_left_the_file_fails(desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch) -> None:
    start(desk, CORE)
    monkeypatch.setattr(repositories, "measured", lambda: ())
    assert plan.plan_waiting(desk.hub.app.state.hub) == 1
    [run] = listed(desk)["runs"]
    assert (run["state"], run["reason"], run["ended_at"] is None) == ("failed", "lists_empty", False)


def test_an_admin_stops_a_run_once(desk: Desk, seed: Seed) -> None:
    run = start(desk, CORE)["runs"][0]["id"]
    assert stop(desk, run) == {"id": run, "stopped": True}
    assert audit(desk, "measuring_run.stop") == [(str(desk.scene.admin.id), run)]
    [shown] = listed(desk)["runs"]
    assert (shown["state"], shown["stopped_by"]) == ("stopped", str(desk.scene.admin.id))
    assert stop(desk, run, status=404)["error"] == "not_found"
    assert stop(desk, seed.id(), status=404)["error"] == "not_found"


def test_the_runs_are_paged_the_newest_first(desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(read, "PAGE", 2)
    made = []
    for _ in range(3):
        made.append(start(desk, CORE)["runs"][0]["id"])
        stop(desk, made[-1])
    newest = sorted(made, reverse=True)
    first = listed(desk)
    assert ([run["id"] for run in first["runs"]], first["next_before"]) == (newest[:2], newest[1])
    last = listed(desk, before=newest[1])
    assert ([run["id"] for run in last["runs"]], last["next_before"]) == (newest[2:], None)
    assert listed(desk, status=400, before="yesterday")["detail"] == {"pointers": ["/before"]}


def test_a_full_page_of_whole_nights_is_counted(desk: Desk, seed: Seed) -> None:
    """Every run with 2,000 rows, more than the largest repository has; a statement over 100 ms fails every hub test."""
    made = []
    for _ in range(read.PAGE + 1):
        run, job = start(desk, CORE)["runs"][0]["id"], seed.id()
        made.append(run)
        job_row = {"id": job, "org_id": seed.org, "run_id": run, "kind": "time", "state": "waiting"}
        seed.insert("measuring_job", {**job_row, "cores": 2, "seconds": 1})
        for first in range(0, 2000, 500):
            seed.run(
                "INSERT INTO hub.measuring_row (org_id, run_id, list, entry, job_id, report, verdict, at)"
                " SELECT %(org)s, %(run)s, 'response-times', 'GET /' || n, %(job)s, 'line', 'pass', %(now)s"
                " FROM generate_series(%(first)s::int, %(first)s::int + 499) AS n",
                {"org": seed.org, "run": run, "job": job, "now": seed.now, "first": first},
            )
        stop(desk, run)
    runs = listed(desk)["runs"]
    assert [run["id"] for run in runs] == sorted(made, reverse=True)[: read.PAGE]
    assert {run["rows"]["passed"] for run in runs} == {2000}


def test_only_an_admin_starts_and_stops_and_only_a_member_reads(desk: Desk, seed: Seed) -> None:
    run = start(desk, CORE)["runs"][0]["id"]
    for actor in (desk.scene.writer, desk.scene.stranger):
        assert start(desk, CORE, status=403, actor=actor)["error"] == "forbidden"
        assert stop(desk, run, status=403, actor=actor)["error"] == "forbidden"
    listed(desk, status=404, actor=desk.scene.stranger)
    assert listed(desk)["runs"][0]["state"] == "listing"


@pytest.mark.parametrize("repo", ["Core", "no repo", 7, ""])
def test_a_malformed_repository_is_refused(desk: Desk, seed: Seed, repo: Any) -> None:
    start(desk, repo, status=400)
