"""U-HUB-fleet (FLEET-ASSIGNMENT): `GET /v1/platform/fleet` names which VM on which device carries which CI check or
test run of which task, what it does now, why work waits and the restriction of its cores - from the hub's database
alone (contracts/changes/FLEET-ASSIGNMENT.md, `agent_hub.platform.fleet`)."""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_hub.crypto.ids import uuid7
from agent_hub.monitoring.read import STALE_SECONDS
from agent_hub.platform import fleet
from agent_hub.sessions import work_cap
from tests.platform.hub.fleet_beat import built
from tests.platform.hub.monitoring.support import Watch
from tests.platform.hub.monitoring.test_fleet import HeldBuild, admin, grant, read, refused


def in_thread(call: Any) -> tuple[threading.Thread, list[Any]]:
    """`call` in a thread of its own: the thread, and the list its answer goes into."""
    found: list[Any] = []
    thread = threading.Thread(target=lambda: found.append(call()))
    thread.start()
    return thread, found


CI_VM, RUN_VM, WORK_VM, OLD_RUNNER_VM, SILENT_VM, START_VM, STALE_CI_VM = (
    "wvm-c1000001",
    "wvm-c1000002",
    "wvm-c1000003",
    "wvm-c1000004",
    "wvm-c1000005",
    "wvm-c1000006",
    "wvm-c1000007",
)
STUCK_VM = "wvm-c1000008"
SHA, OTHER_SHA = "c" * 40, "d" * 40


def assign(
    watch: Watch,
    vm: str,
    session: str,
    role: str,
    *,
    executing: bool,
    age: int = 1,
    at: datetime | None = None,
    **check: Any,
) -> None:
    """The row the outbox handler keeps for a work VM's newest assignment (`handlers_metrics.ASSIGNMENT`), `age`
    seconds old or at the time `at` (the time of a sample that carried it)."""
    watch.desk.execute(
        "INSERT INTO hub.workvm_assignment (vm_id, session_id, device_id, ts, role, image, executing, check_id,"
        " check_name, head_sha) VALUES (%s, %s, %s, %s, %s, 'work-2026.12.20', %s, %s, %s, %s)",
        vm,
        session,
        watch.own.id,
        at if at is not None else watch.now() - timedelta(seconds=age),
        role,
        executing,
        check.get("check_id"),
        check.get("check_name"),
        check.get("sha"),
    )


def record_test_vm(watch: Watch, vm: str, session: str, purpose: str) -> None:
    """The row of `hub.test_vm` that makes a work VM a test VM (ADR-1836)."""
    watch.desk.execute(
        "INSERT INTO hub.test_vm (vm_id, session_id, purpose, device_id, cpus, first_seen_at)"
        " VALUES (%s, %s, %s, %s, 2, now())",
        vm,
        session,
        purpose,
        watch.own.id,
    )


def pull(watch: Watch, org: str, number: int, sha: str, name: str = "dfxswiss/agent") -> None:
    """An open pull request with the head `sha` as the hub keeps it for the core repositories of `org` (ADR-1137)."""
    repo = uuid7()
    now = watch.now()
    watch.desk.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, github_id, listed_at, reader, reconcile_seconds)"
        " VALUES (%s, %s, %s, 1001, %s, 'ok', 60)",
        repo,
        org,
        name,
        now,
    )
    watch.desk.execute(
        "INSERT INTO hub.core_pull (id, org_id, repo_id, number, title, author, draft, state, base, head, head_sha,"
        " created_at, updated_at, class, counted, merge_ready, release, read_at, written_by) VALUES (%s, %s, %s, %s,"
        " 'A change', 'someone', true, 'open', 'develop', 'feature/x', %s, %s, %s, 'conflict', true, false, false, %s,"
        " 'reconcile')",
        uuid7(),
        org,
        repo,
        number,
        sha,
        now,
        now,
        now,
    )


def queue(watch: Watch, device: str, *, age: int, counts: dict[str, int], entries: list[dict[str, Any]]) -> None:
    watch.desk.execute(
        "INSERT INTO hub.device_vm_queue (device_id, ts, counts, entries) VALUES (%s, %s, %s::jsonb, %s::jsonb)",
        device,
        watch.now() - timedelta(seconds=age),
        json.dumps(counts),
        json.dumps(entries),
    )


def entry(kind: str, reason: str | None, since: str) -> dict[str, Any]:
    return {
        "kind": kind,
        "task_id": None,
        "memory_mib": 4096,
        "cpus": 2,
        "since": since,
        "reason": reason,
        "hold": False,
    }


def test_every_work_ci_and_test_vm_names_what_it_carries(watch: Watch) -> None:
    reader = admin(watch)
    task, session = watch.session(watch.own, watch.mine.default_wg)
    for vm in (CI_VM, RUN_VM, WORK_VM, OLD_RUNNER_VM, SILENT_VM):
        watch.sample("workvm", vm, watch.own, session=session, cpus=2)
    watch.sample("workvm", START_VM, watch.own, session=session, state="starting", cpus=2)
    # a start whose runner went silent two minutes ago: not known, never still starting
    watch.sample("workvm", STUCK_VM, watch.own, session=session, state="starting", cpus=2, age=120)
    record_test_vm(watch, CI_VM, session, "ci")
    record_test_vm(watch, RUN_VM, session, "test_run")
    assign(watch, CI_VM, session, "ci", executing=True, check_id="ck-0123456789ab", check_name="light", sha=SHA)
    assign(watch, RUN_VM, session, "run", executing=True)
    assign(watch, WORK_VM, session, "task", executing=False)
    assign(watch, SILENT_VM, session, "task", executing=True, age=STALE_SECONDS + 30)
    assign(watch, START_VM, session, "session", executing=False)
    watch.sample("workvm", STALE_CI_VM, watch.own, session=session, cpus=2)
    record_test_vm(watch, STALE_CI_VM, session, "ci")
    stale: dict[str, Any] = {"check_id": "ck-0123456789ac", "check_name": "heavy", "sha": OTHER_SHA}
    assign(watch, STALE_CI_VM, session, "ci", executing=True, age=STALE_SECONDS + 30, **stale)
    pull(watch, watch.mine.id, 1888, SHA)
    found = read(reader, extensions={"contract": True})
    vms = {item["vm_id"]: item for item in found["vms"]}
    ci = vms[CI_VM]
    assert (ci["device_id"], ci["kind"], ci["task_id"]) == (watch.own.id, "ci", task)
    assert ci["assignment"] == {
        "role": "ci",
        "image": 0,  # the index of its image in `images`, the name sent once
        "activity": "executing",
        "reported_at": ci["assignment"]["reported_at"],
        "ci": {"check": "light", "check_id": "ck-0123456789ab"},
    }
    assert found["images"] == ["work-2026.12.20"]
    # the cap as the hub's switch `work_vm_one_core` names it, once for the whole answer
    assert found["assignment_cap"] == fleet.assignment_cap(work_cap.work_max_cpus(watch.hub.config.features))
    # a platform admin outside the org gets no head, repository or pull request of its checks
    assert found["ci_pulls"] == []
    assert SHA not in json.dumps(found)
    # a check of a report older than 60 s is never shown as current
    assert (vms[STALE_CI_VM]["assignment"]["activity"], vms[STALE_CI_VM]["assignment"]["ci"]) == ("unknown", None)
    # a platform admin who is a member of the org reads them for its own org's checks only
    grant(watch, watch.admin, "operator")
    own = read(watch.admin, extensions={"contract": True})["ci_pulls"]
    assert own == [{"vm_id": CI_VM, "session_id": session, "sha": SHA, "repo": "dfxswiss/agent", "number": 1888}]
    assert (vms[RUN_VM]["kind"], vms[RUN_VM]["assignment"]["activity"], vms[RUN_VM]["task_id"]) == (
        "test_run",
        "executing",
        task,
    )
    assert vms[WORK_VM]["assignment"]["activity"] == "idle"
    # an older runner reports no assignment; a report older than 60 s is not known; a VM that starts waits for it
    assert vms[OLD_RUNNER_VM]["assignment"] | {"reported_at": None} == {
        "role": None,
        "image": None,
        "activity": "unknown",
        "reported_at": None,
        "ci": None,
    }
    assert vms[SILENT_VM]["assignment"]["activity"] == "unknown"
    assert vms[START_VM]["assignment"]["activity"] == "starting"
    assert vms[STUCK_VM]["assignment"]["activity"] == "unknown"
    # agent and pool VMs carry no assignment and no task
    assert all(
        item["assignment"] is None and item["task_id"] is None for item in found["vms"] if item["kind"] == "agent"
    )
    # a test never counts as work: each kind apart
    state = found["work_state"]["vms"]
    assert state["work"] == {"starting": 1, "executing": 0, "idle": 1, "unknown": 3}
    assert state["ci"] == {"starting": 0, "executing": 1, "idle": 0, "unknown": 1}
    assert state["test_run"] == {"starting": 0, "executing": 1, "idle": 0, "unknown": 0}


def test_a_check_is_named_with_a_pull_request_of_its_own_organization_only(watch: Watch) -> None:
    """Tenant boundary: the hub names the repository and pull request of a CI check's head only from an open pull
    request of the organization of the VM's session, and only to a reader who is a member of that organization; the
    same head in another organization's repository stays unnamed, and so does a head the hub keeps no open pull request
    for. A platform admin of the other organization sees neither the head nor any name."""
    grant(watch, watch.admin, "operator")
    _task, session = watch.session(watch.own, watch.mine.default_wg)
    watch.sample("workvm", CI_VM, watch.own, session=session)
    watch.sample("workvm", RUN_VM, watch.own, session=session)
    assign(watch, CI_VM, session, "ci", executing=True, check_id="ck-0123456789ab", check_name="light", sha=SHA)
    assign(watch, RUN_VM, session, "ci", executing=True, check_id="ck-0123456789ac", check_name="heavy", sha=OTHER_SHA)
    pull(watch, watch.other.id, 7, SHA, "other/secret")
    own = read(watch.admin, extensions={"contract": True})["ci_pulls"]
    assert sorted(own, key=lambda item: item["vm_id"]) == [
        {"vm_id": CI_VM, "session_id": session, "sha": SHA, "repo": None, "number": None},
        {"vm_id": RUN_VM, "session_id": session, "sha": OTHER_SHA, "repo": None, "number": None},
    ]
    grant(watch, watch.other.founder, "operator")
    foreign = read(watch.other.founder)
    assert foreign["ci_pulls"] == []
    assert SHA not in json.dumps(foreign)
    assert "other/secret" not in json.dumps(foreign) + json.dumps(own)


def ci_check(watch: Watch) -> list[dict[str, Any]]:
    """A CI VM of `watch.mine` with a fresh check whose head is an open pull request of that org; the `ci_pulls` a
    member of the org reads for it."""
    _task, session = watch.session(watch.own, watch.mine.default_wg)
    watch.sample("workvm", CI_VM, watch.own, session=session)
    assign(watch, CI_VM, session, "ci", executing=True, check_id="ck-0123456789ab", check_name="light", sha=SHA)
    pull(watch, watch.mine.id, 1888, SHA)
    return [{"vm_id": CI_VM, "session_id": session, "sha": SHA, "repo": "dfxswiss/agent", "number": 1888}]


def test_a_removed_membership_or_a_device_membership_names_no_pull_request(watch: Watch) -> None:
    """Review 1 of #1888: only an active user membership counts (`fleet.READER_ORGS_SQL`): a platform admin whose
    membership of the org was removed, and a membership row of the kind `device` under the reader's ID, give no head
    and no name."""
    own_pull = ci_check(watch)
    grant(watch, watch.admin, "operator")
    assert read(watch.admin)["ci_pulls"] == own_pull  # a member while the membership holds
    watch.desk.execute(
        "UPDATE hub.org_member SET removed_seq = joined_seq + 1 WHERE org_id = %s AND principal_id = %s",
        watch.mine.id,
        watch.admin.id,
    )
    removed = read(watch.admin, extensions={"contract": True})
    assert removed["ci_pulls"] == []
    assert SHA not in json.dumps(removed)
    reader = admin(watch)
    watch.desk.execute(
        "INSERT INTO hub.org_member (org_id, principal_id, kind, role, joined_seq)"
        " VALUES (%s, %s, 'device', 'device', 0)",
        watch.mine.id,
        reader.id,
    )
    as_device = read(reader)
    assert as_device["ci_pulls"] == []
    assert SHA not in json.dumps(as_device)


def test_readers_of_one_stored_answer_each_get_their_own_pull_requests(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review 1 of #1888: a member and a non-member who read the same stored answer of the fleet - also at once, while
    the next build runs - get the same shared answer, each with its own `ci_pulls` - the member its org's check, the
    non-member none - both by the contract."""
    own_pull = ci_check(watch)
    grant(watch, watch.admin, "operator")
    stranger = admin(watch, "inviter")
    built(watch.admin.browser)
    held = HeldBuild()
    held.install(monkeypatch)
    try:
        assert watch.admin.browser.get("/v1/platform/fleet").status_code == 200  # the next build begins, held
        assert held.started.wait(30)
        one, member = in_thread(lambda: watch.admin.browser.get("/v1/platform/fleet", extensions={"contract": True}))
        two, other = in_thread(lambda: stranger.browser.get("/v1/platform/fleet", extensions={"contract": True}))
        for thread in (one, two):
            thread.join(30)
    finally:
        held.released.set()
    mine, theirs = member[0].json(), other[0].json()
    assert (mine["ci_pulls"], theirs["ci_pulls"]) == (own_pull, [])
    assert SHA not in json.dumps(theirs)
    assert {key: value for key, value in mine.items() if key != "ci_pulls"} == {
        key: value for key, value in theirs.items() if key != "ci_pulls"
    }


def test_an_assignment_of_another_session_with_the_same_vm_id_is_not_shown(watch: Watch) -> None:
    """The key is the VM ID and its session: a former VM of another session that drew the same random ID never lends
    its assignment (stale rows are never read for a VM they do not belong to)."""
    reader = admin(watch)
    _task, session = watch.session(watch.own, watch.mine.default_wg)
    _task, former = watch.session(watch.own, watch.mine.default_wg)
    watch.sample("workvm", WORK_VM, watch.own, session=session)
    assign(watch, WORK_VM, former, "ci", executing=True, check_id="ck-0123456789ab", check_name="light", sha=SHA)
    found = read(reader)
    vms = {item["vm_id"]: item for item in found["vms"]}
    assert (vms[WORK_VM]["assignment"]["role"], vms[WORK_VM]["assignment"]["ci"]) == (None, None)
    assert found["ci_pulls"] == []


def test_a_pull_request_entry_names_its_vm_by_id_and_session() -> None:
    """Review 2 of #1888: `ci_pulls` names each CI VM by its ID and session, as its assignment is keyed, so two CI VMs
    that drew the same random ID give two entries a reader tells apart by the session, never one VM's pull request on
    the other's row; only the entries of the reader's own organizations leave, without the organization."""
    first, second = str(uuid7()), str(uuid7())
    pulls = [
        {**fleet.pull_of(ORG_A, CI_VM, first, [None] * 6 + [SHA]), "repo": "dfxswiss/agent", "number": 1888},
        fleet.pull_of(ORG_A, CI_VM, second, [None] * 6 + [OTHER_SHA]),
        fleet.pull_of(ORG_B, RUN_VM, second, [None] * 6 + [SHA]),
    ]
    assert fleet.ci_pulls_for(pulls, [ORG_A]) == [
        {"vm_id": CI_VM, "session_id": first, "sha": SHA, "repo": "dfxswiss/agent", "number": 1888},
        {"vm_id": CI_VM, "session_id": second, "sha": OTHER_SHA, "repo": None, "number": None},
    ]
    assert fleet.ci_pulls_for(pulls, []) == []


ORG_A = "01930001-0000-7000-8000-00000000000a"
ORG_B = "01930001-0000-7000-8000-00000000000b"


def test_the_starts_that_wait_for_a_vm_and_why(watch: Watch) -> None:
    """A device's fresh queue names how many starts wait for a VM per kind and why; a queue older than 60 s is not
    known (null), never zero, and `work_state` counts it apart."""
    reader = admin(watch)
    since = (watch.now() - timedelta(minutes=3)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    later = (watch.now() - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    queue(
        watch,
        watch.own.id,
        age=5,
        counts={"session": 0, "work": 2, "ci": 1},
        entries=[entry("work", "memory", since), entry("work", "cpu", later), entry("ci", None, later)],
    )
    queue(watch, watch.shared.id, age=STALE_SECONDS + 5, counts={"session": 1, "work": 0, "ci": 0}, entries=[])
    found = read(reader, extensions={"contract": True})
    devices = {item["device_id"]: item for item in found["devices"]}
    own = devices[watch.own.id]["vm_queue"]
    assert (own["waiting"], own["reasons"], own["oldest_since"]) == (
        {"session": 0, "work": 2, "ci": 1},
        {"cpu": 1, "memory": 1, "none": 1},
        since,
    )
    assert devices[watch.shared.id]["vm_queue"] is None
    state = found["work_state"]
    assert state["waiting_for_vm"] == {"session": 0, "work": 2, "ci": 1}
    assert state["queues_unknown"] == len(found["devices"]) - 1
    with watch.hub.pool.connection() as connection:
        assert fleet.vm_queues(connection, [], watch.now()) == {}  # no device listed: no statement


def test_the_core_cap_is_stated_once_for_the_roles_it_holds_for(watch: Watch) -> None:
    """`assignment_cap` names the hub's cap of the ordinary work VMs (`work_vm_one_core`) once, with the roles it holds
    for - a task VM's role among them, a CI VM's not (a test VM keeps its size) - and null without the switch; no VM
    repeats it."""
    _task, session = watch.session(watch.own, watch.mine.default_wg)
    watch.sample("workvm", WORK_VM, watch.own, session=session)
    watch.sample("workvm", CI_VM, watch.own, session=session)
    assign(watch, WORK_VM, session, "task", executing=True)
    assign(watch, CI_VM, session, "ci", executing=True, check_id="ck-0123456789ab", check_name="light")
    with watch.hub.pool.connection() as connection:
        capped = fleet.overview(connection, watch.now(), 60, 1)
        free = fleet.overview(connection, watch.now(), 60)
    assert capped["assignment_cap"] == {"cpus_max": 1, "roles": ["browser", "session", "task"]}
    assert free["assignment_cap"] is None
    for answer in (capped, free):
        assert all("cpus_max" not in (item["assignment"] or {}) for item in answer["vms"])
    # a page of the VMs alone states the cap of its answer too, also for a VM behind the first ones of its group
    reader = admin(watch).browser
    built(reader)
    whole = reader.get("/v1/platform/fleet").json()
    listed, before = [], None
    while True:
        asked = {"part": "vms", "limit": "1", **({} if before is None else {"before": before})}
        page = reader.get("/v1/platform/fleet", params=asked).json()
        assert page["assignment_cap"] == whole["assignment_cap"]
        listed += [vm["vm_id"] for vm in page["vms"]]
        before = page["next_before"]
        if before is None:
            break
    assert {WORK_VM, CI_VM} <= set(listed)


def test_a_report_with_the_newest_sample_names_no_time_of_its_own(watch: Watch) -> None:
    """`reported_at` is null when the assignment came with the VM's newest sample (its time is in `latest`), and the
    report's own time when it came with another one - the same detail, sent once."""
    _task, session = watch.session(watch.own, watch.mine.default_wg)
    sampled = watch.sample("workvm", WORK_VM, watch.own, session=session, age=5)
    watch.sample("workvm", RUN_VM, watch.own, session=session, age=5)
    assign(watch, WORK_VM, session, "task", executing=True, at=sampled)
    assign(watch, RUN_VM, session, "run", executing=True, age=20)
    vms = {item["vm_id"]: item for item in read(admin(watch), extensions={"contract": True})["vms"]}
    assert vms[WORK_VM]["assignment"]["reported_at"] is None
    assert vms[WORK_VM]["latest"]["ts"] is not None
    assert vms[RUN_VM]["assignment"]["reported_at"] is not None
    assert vms[RUN_VM]["assignment"]["reported_at"] != vms[RUN_VM]["latest"]["ts"]


def test_the_pull_requests_are_named_in_one_statement_over_the_distinct_heads(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`pull_names`: one statement for every listed check together (two VMs of one head ask once), never a probe per
    VM in the read of the work VMs; none at all while no listed check names a head."""
    _task, session = watch.session(watch.own, watch.mine.default_wg)
    for vm in (CI_VM, RUN_VM):
        watch.sample("workvm", vm, watch.own, session=session)
        assign(watch, vm, session, "ci", executing=True, check_id="ck-0123456789ab", check_name="light", sha=SHA)
    pull(watch, watch.mine.id, 1888, SHA)
    statements: list[Any] = []
    real = fleet.pull_names

    def counted(connection: Any, pulls: list[dict[str, Any]]) -> list[dict[str, Any]]:
        statements.append(sorted({(item["org_id"], item["sha"]) for item in pulls}))
        return real(connection, pulls)

    monkeypatch.setattr(fleet, "pull_names", counted)
    with watch.hub.pool.connection() as connection:
        answer = fleet.overview(connection, watch.now(), 60)
        assert real(connection, []) == []  # no head: no statement
    assert statements == [[(watch.mine.id, SHA)]]
    assert sorted(item["vm_id"] for item in answer["ci_pulls"] if item["number"] == 1888) == sorted((CI_VM, RUN_VM))


def test_the_assignments_are_read_in_one_keyed_statement_over_the_listed_vms(
    watch: Watch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`assignments`: one statement by the key of exactly the work VMs and sessions the read of the work VMs listed,
    outside that read; a row of another session or of a VM that is not listed is never returned, and nothing is read
    while no work VM is listed."""
    _task, session = watch.session(watch.own, watch.mine.default_wg)
    _task, former = watch.session(watch.own, watch.mine.default_wg)
    watch.sample("workvm", WORK_VM, watch.own, session=session)
    assign(watch, WORK_VM, session, "task", executing=True)
    assign(watch, WORK_VM, former, "ci", executing=True, check_id="ck-0123456789ab", check_name="light", sha=SHA)
    assign(watch, RUN_VM, session, "run", executing=True)
    calls: list[list[tuple[str, str]]] = []
    real = fleet.assignments

    def counted(connection: Any, pairs: list[tuple[str, Any]]) -> dict[tuple[str, str], list[Any]]:
        calls.append(sorted((vm, str(owner)) for vm, owner in pairs))
        return real(connection, pairs)

    monkeypatch.setattr(fleet, "assignments", counted)
    with watch.hub.pool.connection() as connection:
        answer = fleet.overview(connection, watch.now(), 60)
        assert real(connection, []) == {}  # nothing listed: no statement
        found = real(connection, [(WORK_VM, session), (RUN_VM, former)])
    assert calls == [[(WORK_VM, str(session))]]
    assert list(found) == [(WORK_VM, str(session))]
    assert found[(WORK_VM, str(session))][1] == "task"
    vms = {item["vm_id"]: item for item in answer["vms"]}
    assert (vms[WORK_VM]["assignment"]["role"], RUN_VM in vms) == ("task", False)


def test_the_warm_pool_total_and_the_new_fields_stay_with_platform_admins(watch: Watch) -> None:
    """The warm pool total sums only the online devices with a fresh newest sample: `own` (sampled now) counts its 2,
    `shared` (sampled 10 minutes ago, stale) adds nothing although its last heartbeat said 1."""
    watch.desk.set_capacity(watch.own, {"pool_ready": 2})
    watch.desk.set_capacity(watch.shared, {"pool_ready": 1})
    watch.sample("device", watch.own.id, watch.own)
    watch.sample("device", watch.shared.id, watch.shared, age=600)
    refused(watch.admin)  # an org admin sees no assignment of the platform
    refused(watch.member)
    found = read(admin(watch))
    devices = {item["device_id"]: item for item in found["devices"]}
    assert (devices[watch.own.id]["capacity"]["pool_ready"], devices[watch.shared.id]["capacity"]["pool_ready"]) == (
        2,
        1,
    )
    assert (devices[watch.own.id]["stale"], devices[watch.shared.id]["stale"]) == (False, True)
    # the sum over the listed devices that are online with a fresh newest sample: `own`'s 2, never `shared`'s 1
    assert (
        found["hardware_total"]["pool_ready"]
        == 2
        == sum(
            int(item["capacity"].get("pool_ready") or 0)
            for item in found["devices"]
            if item["online"] and not item["stale"]
        )
    )
    assert found["work_state"]["queued"] == sum(
        (item["work_starts"] or {}).get("waiting", 0) for item in found["devices"]
    )


def test_the_activity_of_a_vm() -> None:
    """`starting` while it starts, `executing` or `idle` only from a fresh report of a running VM, else `unknown` -
    never guessed from a size or a sample."""
    now = datetime(2026, 12, 21, 9, tzinfo=UTC)
    fresh, stale = now - timedelta(seconds=5), now - timedelta(seconds=STALE_SECONDS + 1)
    assert fleet.activity_of("starting", fresh, None, None, now) == "starting"
    # Review 1 of #1888: a start whose newest sample is not fresh (a runner restarted or went silent) is not known
    assert fleet.activity_of("starting", stale, None, None, now) == "unknown"
    assert fleet.activity_of("running", fresh, True, fresh, now) == "executing"
    assert fleet.activity_of("running", fresh, False, fresh, now) == "idle"
    assert fleet.activity_of("running", fresh, True, stale, now) == "unknown"
    assert fleet.activity_of("running", stale, True, fresh, now) == "unknown"
    assert fleet.activity_of("running", fresh, None, None, now) == "unknown"
    assert fleet.activity_of("stopped", fresh, True, fresh, now) == "unknown"
