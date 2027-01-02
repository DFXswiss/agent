"""The start by hand, the plan of the VMs and the reads of the measuring runs (03-api.md section 4.22, ADR-2852): an
admin starts and stops, a member reads, a second start joins, and the job plans the VMs from the hub's lists."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from agent_hub.db.pool import transaction
from agent_hub.measuring import plan, read, repositories, routes, rules, settings, standstill, store
from agent_hub.pulls.lists import mark
from tests.platform.hub.contexts.support import NOT_CONTRACT
from tests.platform.hub.credentials.support import Desk
from tests.platform.hub.measuring.support import prompted
from tests.platform.hub.pulls.routes.support import SHA_A, SHA_B, Seed

Json = dict[str, Any]
CORE, OTHER = "invented-org/core", "invented-org/other"
BLOB = "e" * 40
LISTS = ("test-results", "response-times")


@pytest.fixture
def seed(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> Seed:
    """Two measured repositories of the organization, the second known by its alias alone and not read yet."""
    measured = (repositories.Repository(CORE, 2, 30), repositories.Repository("alias:back", 1, 5))
    monkeypatch.setattr(repositories, "measured", lambda: measured)
    seed = Seed(desk.hub.pool, desk.scene.org, desk.hub.clock())
    core = seed.repo(CORE)
    seed.branch(core, "develop", head_sha=SHA_A, lists_sha=SHA_A)
    seed.branch(core, "staging", head_sha=SHA_B)
    seed.branch(seed.repo(None, alias="back"), "develop")
    seed.branch(seed.repo(OTHER), "develop", head_sha=SHA_A, lists_sha=SHA_A)  # listed, not measured
    for branch in ("develop", "staging"):
        for name in LISTS:
            lists(seed, core, name, branch)
    row(seed, core, "test-results", "long", duration=900, cores=3)
    row(seed, core, "test-results", "never", state="never")
    row(seed, core, "test-results", "gone", gone_at=seed.now)
    row(seed, core, "test-results", "released", branch="staging")
    for endpoint in ("GET /a", "GET /b", "GET /c"):
        row(seed, core, "response-times", endpoint)
    task = seed.task(desk.scene.wg, str(desk.scene.writer.id))
    kept = {"org_id": seed.org, "task_id": task, "free_percent": 30, "set_by": str(desk.scene.admin.id)}
    seed.insert("measuring_setting", {**kept, "set_at": seed.now})
    return seed


def lists(seed: Seed, repo: str, name: str, branch: str = "develop") -> None:
    """The hub holds the list of the branch's head."""
    kept = {"org_id": seed.org, "repo_id": repo, "branch": branch, "list": name, "path": f"docs/{name}.csv"}
    read = {"seen_sha": BLOB, "seen_at": seed.now, "blob_sha": mark(BLOB), "written_at": seed.now}
    seed.insert("core_list", {**kept, **read})


def planned(desk: Desk) -> int:
    return plan.plan_waiting(desk.hub.app.state.hub)


def ended(desk: Desk) -> tuple[str, str | None]:
    """The state and the reason of the newest run."""
    run = listed(desk)["runs"][0]
    return run["state"], run["reason"]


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


@pytest.mark.parametrize(
    "gap",
    [
        "UPDATE hub.core_list SET failed_at = seen_at",
        "UPDATE hub.core_branch SET head_sha = repeat('c', 40)",
        "UPDATE hub.measuring_setting SET org_id = gen_random_uuid()",
    ],
)
def test_a_second_start_joins_whatever_the_hub_knows_by_now(desk: Desk, seed: Seed, gap: str) -> None:
    [first] = start(desk, CORE)["runs"]
    seed.run(gap, {})
    assert start(desk, CORE)["runs"] == [{**first, "joined": True}]


def test_a_member_reads_since_when_and_why_a_run_stands_still(desk: Desk, seed: Seed) -> None:
    [begun] = start(desk, CORE)["runs"]
    assert listed(desk)["runs"][0]["stands"] is None
    kept = "UPDATE hub.measuring_run SET stands_since = created_at, stands_at = created_at, stands_why = %(why)s"
    seed.run(kept, {"why": "not_planned"})
    [run] = listed(desk)["runs"]
    assert run["stands"] == {"since": run["created_at"], "at": run["created_at"], "reason": "not_planned"}
    assert run["stands_failed"] is None
    seed.run(
        "UPDATE hub.measuring_run SET stands_failed = %(kind)s, stands_failed_at = created_at", {"kind": "deadlock"}
    )
    assert listed(desk)["runs"][0]["stands_failed"] == {"since": run["created_at"], "reason": "deadlock"}
    stop(desk, begun["id"])
    [ended] = listed(desk)["runs"]
    assert (ended["stands"], ended["stands_failed"]) == (None, None)


def test_a_member_reads_whose_source_a_run_lacks_and_why(desk: Desk, seed: Seed) -> None:
    """Also once it ended."""
    [begun] = start(desk, CORE)["runs"]
    assert listed(desk)["runs"][0]["lacks"] is None
    lacks = "UPDATE hub.measuring_run SET lacks_why = 'source_http_404', lacks = (SELECT id FROM hub.core_repo"
    seed.run(f"{lacks} WHERE alias = %(alias)s)", {"alias": "back"})
    found = {"repo": None, "alias": "back", "reason": "source_http_404"}
    assert listed(desk)["runs"][0]["lacks"] == found
    stop(desk, begun["id"])
    assert listed(desk)["runs"][0]["lacks"] == found


def test_the_plan_of_a_run_that_stands_still_ends_its_standstill(desk: Desk, seed: Seed) -> None:
    """The job `measuring.plan` sends the event after its commit (`measuring.signals`)."""
    context = desk.hub.app.state.hub
    start(desk, CORE)
    seed.run("UPDATE hub.measuring_run SET created_at = created_at - %(waited)s", {"waited": rules.STANDS})
    assert standstill.watch(context) == 1
    stands = listed(desk)["runs"][0]["stands"]
    assert stands is not None
    assert stands["reason"] == "not_planned"
    with prompted(context):
        assert planned(desk) == 1
    [run] = listed(desk)["runs"]
    assert (run["state"], run["stands"]) == ("measuring", None)


def test_a_run_keeps_the_heads_of_the_repositories_beside_it(
    desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch
) -> None:
    core = repositories.Repository(CORE, 2, 30, beside=("alias:back", OTHER))
    monkeypatch.setattr(repositories, "measured", lambda: (core,))
    assert start(desk, CORE)["runs"][0]["reason"] == "not_read"  # the head of `back` is not known yet
    seed.run("UPDATE hub.core_branch SET head_sha = %(head)s WHERE head_sha IS NULL", {"head": SHA_B})
    assert start(desk, CORE)["runs"][0]["reason"] is None
    [(beside, heads)] = desk.fleet.rows("SELECT beside, beside_heads FROM hub.measuring_run")
    names = dict(desk.fleet.rows("SELECT id, COALESCE(alias, full_name) FROM hub.core_repo"))
    assert {names[ident]: head for ident, head in zip(beside, heads, strict=True)} == {"back": SHA_B, OTHER: SHA_A}


@pytest.mark.parametrize("repo", [OTHER, "invented-org/unknown", "nope"])
def test_only_a_measured_repository_is_started(desk: Desk, seed: Seed, repo: str) -> None:
    assert start(desk, repo, status=404)["error"] == "not_found"
    assert listed(desk)["runs"] == []


def test_the_hub_plans_the_vms_from_its_lists_of_develop(desk: Desk, seed: Seed) -> None:
    # a push the reader has not followed yet: the lists the hub holds are those of the commit before it
    seed.run("UPDATE hub.core_branch SET head_sha = %(head)s WHERE name = 'develop'", {"head": SHA_B})
    assert start(desk, CORE)["runs"][0]["reason"] == "not_read"
    seed.run("UPDATE hub.core_branch SET lists_sha = head_sha WHERE name = 'develop'", {})  # with the same lists
    start(desk, CORE)
    moved = "UPDATE hub.core_branch SET head_sha = %(head)s, lists_sha = %(head)s WHERE name = 'develop'"
    seed.run(moved, {"head": SHA_A})
    assert planned(desk) == 1
    assert planned(desk) == 0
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
    assert (run["state"], run["head"]) == ("measuring", SHA_B)  # the commit of its start
    assert run["vms"] == {"waiting": 4, "placed": 0, "done": 0, "unfinished": 0}
    assert run["rows"] == {"total": 5, "passed": 0, "failed": 0}


def test_a_repository_that_left_the_file_fails(desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch) -> None:
    start(desk, CORE)
    monkeypatch.setattr(repositories, "measured", lambda: ())
    assert planned(desk) == 1
    assert ended(desk) == ("failed", "not_measured")
    assert listed(desk)["runs"][0]["ended_at"] is not None


@pytest.mark.parametrize(
    "gap",
    [
        "blob_sha = repeat('f', 40)",
        "blob_sha = seen_sha",  # rows of this very file, read by a hub of other rules
        "blob_sha = NULL, written_at = NULL",
        "failed_at = seen_at",
    ],
)
def test_a_run_waits_for_the_rows_of_its_lists_and_gives_up(desk: Desk, seed: Seed, gap: str) -> None:
    """The rows the hub holds belong to an older commit until the reader has read the new list."""
    start(desk, CORE)
    seed.run(f"UPDATE hub.core_list SET {gap} WHERE branch = 'develop' AND list = 'response-times'", {})
    assert planned(desk) == 0
    assert ended(desk) == ("listing", None)
    seed.run("UPDATE hub.measuring_run SET created_at = created_at - %(waited)s", {"waited": plan.LISTS_WITHIN})
    assert planned(desk) == 1
    assert ended(desk) == ("failed", "lists_not_read")


REFUSED = (
    f"UPDATE hub.core_list SET seen_sha = repeat('f', 40), refused_sha = '{mark('f' * 40)}',"
    " refused = 'unreadable' WHERE branch = 'develop' AND list = 'response-times'"
)
"""The hub refused the newest list of response times: it holds the rows of the file before, not those of this one."""


@pytest.mark.parametrize("code", ["unreadable", "too_large"])
def test_a_run_with_a_refused_list_fails_at_once(desk: Desk, seed: Seed, code: str) -> None:
    seed.run(REFUSED, {})
    seed.run("UPDATE hub.core_list SET refused = %(code)s WHERE refused IS NOT NULL", {"code": code})
    start(desk, CORE)
    assert planned(desk) == 1
    assert ended(desk) == ("failed", "lists_refused")


def test_a_refusal_that_no_longer_holds_ends_no_run(desk: Desk, seed: Seed) -> None:
    """While GitHub fails, the hub does not know the newest file; a mark of a hub with other rules is not its own."""
    seed.run(REFUSED, {})
    start(desk, CORE)
    seed.run("UPDATE hub.core_list SET failed_at = seen_at WHERE refused IS NOT NULL", {})
    assert planned(desk) == 0
    seed.run("UPDATE hub.core_list SET failed_at = NULL, refused_sha = seen_sha WHERE refused IS NOT NULL", {})
    assert planned(desk) == 0
    assert ended(desk) == ("listing", None)


@pytest.mark.parametrize("seen", ["repeat('f', 40)", "NULL"])
def test_a_run_whose_lists_changed_before_its_plan_fails(desk: Desk, seed: Seed, seen: str) -> None:
    """It measures the commit of its start, whose lists the hub will not read any more."""
    start(desk, CORE)
    seed.run(f"UPDATE hub.core_list SET seen_sha = {seen} WHERE branch = 'develop' AND list = 'test-results'", {})
    assert planned(desk) == 1
    assert ended(desk) == ("failed", "lists_moved")
    [again] = start(desk, CORE)["runs"]
    assert (again["joined"], again["reason"]) == (False, "not_read" if seen == "NULL" else None)
    if again["id"] is not None:
        stop(desk, again["id"])
    seed.run("UPDATE hub.core_list SET failed_at = seen_at", {})  # the reader could not read them at this head
    assert start(desk, CORE)["runs"][0]["reason"] == "not_read"


def test_a_list_that_is_being_written_is_left_to_the_next_pass(desk: Desk, seed: Seed) -> None:
    start(desk, CORE)
    with desk.hub.pool.connection() as reader, reader.transaction():
        reader.execute("UPDATE hub.core_list SET seen_at = seen_at WHERE branch = 'develop' AND list = 'test-results'")
        assert planned(desk) == 0  # and it does not wait for the reader
    assert planned(desk) == 1


def test_a_run_that_waits_for_its_lists_holds_no_other(desk: Desk, seed: Seed) -> None:
    """A repository the hub knows by its alias alone is planned like the others."""
    known = "UPDATE hub.core_branch SET head_sha = %(head)s, lists_sha = %(head)s WHERE head_sha IS NULL"
    seed.run(known, {"head": SHA_B})
    [found] = desk.fleet.rows("SELECT id FROM hub.core_repo WHERE alias = 'back'")
    lists(seed, str(found[0]), LISTS[0])
    assert start(desk, "back")["runs"][0]["reason"] == "not_read"  # one of its lists is not known yet
    lists(seed, str(found[0]), LISTS[1])
    core, back = start(desk, None)["runs"]
    assert [run["joined"] for run in (core, back)] == [False, False]
    assert len(audit(desk, "measuring_run.start")) == 2
    row(seed, str(found[0]), "test-results", "unit", duration=0, cores=1)
    seed.run(
        "UPDATE hub.core_list SET blob_sha = NULL, written_at = NULL WHERE repo_id <> %(back)s", {"back": found[0]}
    )
    assert planned(desk) == 1
    states = {run["alias"]: (run["state"], run["head"]) for run in listed(desk)["runs"]}
    assert states == {None: ("listing", SHA_A), "back": ("measuring", SHA_B)}
    # a run too fast for its clock has a time of 0, which is known
    assert desk.fleet.rows("SELECT cores, seconds FROM hub.measuring_job") == [(1, 0.0)]


BOUNDS = {"device_vms": 2, "device_cores": 4, "total_vms": 8, "total_cores": 24, "renew_hours": 24}
"""The bounds and the lead time of a setting nobody gave other ones."""


def setting(
    desk: Desk, task: str, free: int | None = 40, status: int = 200, actor: Any = None, **bounds: int | None
) -> Json:
    """`free` None names no free share."""
    path = f"/v1/orgs/{desk.scene.org}/measuring-setting"
    body = {"task_id": task, **({} if free is None else {"free_percent": free}), **bounds}
    extensions = NOT_CONTRACT if status == 400 else {}
    answer = (actor or desk.scene.admin).browser.put(path, json=body, extensions=extensions)
    assert answer.status_code == status, answer.text
    return dict(answer.json())


def test_no_run_starts_without_a_task_for_its_vms(desk: Desk, seed: Seed) -> None:
    seed.run("UPDATE hub.measuring_setting SET org_id = gen_random_uuid()", {})  # another organization's
    assert listed(desk)["setting"] is None
    assert {run["reason"] for run in start(desk, None)["runs"]} == {"no_task"}
    assert listed(desk)["runs"] == audit(desk, "measuring_run.start") == []
    task = seed.task(desk.scene.wg, str(desk.scene.writer.id))
    assert setting(desk, task) == {"task_id": task, "free_percent": 40, **BOUNDS}
    assert start(desk, CORE)["runs"][0]["reason"] is None


def test_an_admin_sets_the_task_and_the_free_share(desk: Desk, seed: Seed) -> None:
    task = seed.task(desk.scene.wg, str(desk.scene.writer.id))
    assert setting(desk, task) == setting(desk, task) == listed(desk)["setting"]
    kept = "SELECT actor_id, task_id, detail FROM hub.audit WHERE action = 'measuring_setting.set'"
    [(actor, about, detail)] = desk.fleet.rows(kept)  # the same setting again leaves no row
    assert (str(actor), str(about), detail) == (str(desk.scene.admin.id), task, {"free_percent": 40, **BOUNDS})
    for unknown in (seed.id(), seed.task(desk.scene.wg, str(desk.scene.writer.id), session=None)):
        assert setting(desk, unknown, status=404)["error"] == "not_found"
    for actor in (desk.scene.writer, desk.scene.stranger):
        assert setting(desk, task, status=403, actor=actor)["error"] == "forbidden"
    for free in (-1, 91):
        setting(desk, task, free, status=400)
    assert listed(desk)["setting"] == {"task_id": task, "free_percent": 40, **BOUNDS}


def test_the_bounds_have_a_default_and_keep_what_is_not_named(desk: Desk, seed: Seed) -> None:
    """The row of the scene was written without a bound, as one from before the migration."""
    kept = listed(desk)["setting"]
    assert {name: kept[name] for name in BOUNDS} == BOUNDS
    task = kept["task_id"]
    changed = {"task_id": task, **BOUNDS, "total_cores": 16, "device_vms": 1}
    assert setting(desk, task, free=50, total_cores=16, device_vms=1) == {**changed, "free_percent": 50}
    assert setting(desk, task, free=None, total_vms=8) == {**changed, "free_percent": 50}  # nothing changed
    assert setting(desk, task, free=None, total_vms=7) == {**changed, "free_percent": 50, "total_vms": 7}
    kept = {**changed, "free_percent": 20, "total_vms": 7}
    assert setting(desk, task, free=20) == kept
    details = desk.fleet.rows("SELECT detail FROM hub.audit WHERE action = 'measuring_setting.set' ORDER BY seq")
    assert [(detail["free_percent"], detail["total_vms"]) for (detail,) in details] == [(50, 8), (50, 7), (20, 7)]
    limits = {"device_vms": (0, 5), "device_cores": (0, 7), "total_vms": (0, 33), "total_cores": (15, 65)}
    for name, refused in {**limits, "free_percent": (-1, 91), "renew_hours": (3, 49)}.items():
        for value in (*refused, None):  # null names no value: only an absent name keeps the one there is
            pointed = setting(desk, task, status=400, **{name: value})
            assert (pointed["error"], pointed["detail"]) == ("request_invalid", {"pointers": [f"/{name}"]})
    assert listed(desk)["setting"] == kept
    old = "SELECT 1 FROM hub.row_history WHERE table_name = 'measuring_setting' AND old_values->>'total_cores' = '24'"
    assert desk.fleet.rows(old)  # the overwritten bound is kept


def test_a_first_setting_names_what_it_wants_alone(desk: Desk, seed: Seed) -> None:
    task = listed(desk)["setting"]["task_id"]
    seed.run("UPDATE hub.measuring_setting SET org_id = gen_random_uuid()", {})  # another organization's
    first = setting(desk, task, free=None, device_vms=1)
    assert first == {"task_id": task, "free_percent": 30, **BOUNDS, "device_vms": 1}


def test_two_changes_at_the_same_time_keep_each_other(desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch) -> None:
    """The second one names another bound: it is written between the first one's rights and its own write."""
    task = listed(desk)["setting"]["task_id"]
    write = settings.write

    def after_another(*given: Any, **by: Any) -> Any:
        seed.run("UPDATE hub.measuring_setting SET device_vms = 1, free_percent = 50", {})
        return write(*given, **by)

    monkeypatch.setattr(settings, "write", after_another)
    answer = setting(desk, task, free=None, total_vms=3)
    assert answer == {"task_id": task, "free_percent": 50, **BOUNDS, "device_vms": 1, "total_vms": 3}
    assert listed(desk)["setting"] == answer


def test_an_admin_stops_a_run_once(desk: Desk, seed: Seed) -> None:
    run = start(desk, CORE)["runs"][0]["id"]
    assert stop(desk, run) == {"id": run, "stopped": True}
    assert audit(desk, "measuring_run.stop") == [(str(desk.scene.admin.id), run)]
    [shown] = listed(desk)["runs"]
    assert (shown["state"], shown["stopped_by"]) == ("stopped", str(desk.scene.admin.id))
    assert stop(desk, run, status=404)["error"] == "not_found"
    assert stop(desk, seed.id(), status=404)["error"] == "not_found"


def test_a_run_that_writes_its_pull_request_is_not_stopped(desk: Desk, seed: Seed) -> None:
    run = start(desk, CORE)["runs"][0]["id"]
    seed.run("UPDATE hub.measuring_run SET state = 'publishing'", {})
    assert stop(desk, run, status=409)["error"] == "conflict"
    assert listed(desk)["runs"][0]["state"] == "publishing"
    assert audit(desk, "measuring_run.stop") == []


def test_a_stop_tells_the_devices_that_hold_a_vm(desk: Desk, seed: Seed, monkeypatch: pytest.MonkeyPatch) -> None:
    told: list[tuple[UUID, str]] = []
    monkeypatch.setattr(routes, "hint", lambda device, kind: told.append((device, kind)))
    run = start(desk, CORE)["runs"][0]["id"]
    assert planned(desk) == 1
    device, session = UUID(seed.id()), UUID(seed.id())
    with transaction(desk.hub.pool) as connection:
        for job in store.waiting(connection, 2):
            assert store.place(connection, job.id, device, desk.hub.clock(), session) is not None
    stop(desk, run)
    assert told == [(device, "reconcile")]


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
    """Every run with 2,000 rows, more than the largest repository has; a statement over the maximum fails every hub
    test."""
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
