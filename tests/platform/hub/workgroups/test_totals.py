"""U-HUB-scheduler (stored totals, KONZEPT E-101, migration `20261229204500_list_totals`): which change marks which
total, that a page names no total while a mark stands and the right one after the job, and that no count hides a later
change (`agent_hub.workgroups.totals`)."""

from __future__ import annotations

from importlib.resources import files
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg.types.json import Jsonb

from agent_hub.db import snapshot
from agent_hub.workgroups import jobs, read, routes, totals
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.device.support import Fleet
from tests.platform.hub.orgs.support import World
from tests.platform.hub.tasks.support import Desk

STEM = "20261229204500_list_totals"
OUTDATED, CANDIDATES, DEVICES = totals.OUTDATED, totals.CANDIDATES, totals.DEVICES
REPORT = Jsonb(
    {
        "golden_version": "golden-2",
        "golden_built_at": "2026-12-01T00:00:00.000Z",
        "state": "waiting",
        "holds": [],
        "sessions": [],
    }
)
KEPT = "SELECT list, scope_id, totals FROM hub.list_total ORDER BY list, scope_id"


def marks(desk: Desk) -> list[tuple[str, str | None]]:
    """The lists and scopes that wait for the job, each once."""
    rows = desk.rows("SELECT list, scope_id FROM hub.list_total_due")
    return sorted({(listed, None if scope is None else str(scope)) for listed, scope in rows}, key=str)


def shown(desk: Desk) -> dict[str, int | None]:
    """The totals the three pages of the desk's organization and workgroup name, None where a page names none."""
    browser = desk.scene.admin.browser
    asked = {
        OUTDATED: (f"/v1/workgroups/{desk.wg}?outdated=10", "outdated_total"),
        CANDIDATES: (f"/v1/workgroups/{desk.wg}/device-candidates?limit=10", "total"),
        DEVICES: (f"/v1/orgs/{desk.org}/devices?limit=10", "total"),
        "none": (f"/v1/orgs/{desk.org}/devices?limit=10&retired=none", "total"),
        "only.org": (f"/v1/orgs/{desk.org}/devices?limit=10&retired=only&kind=org", "total"),
    }
    found = {}
    for name, (path, field) in asked.items():
        response = browser.get(path)
        assert response.status_code == 200, response.text
        found[name] = response.json().get(field)
    return found


def report(desk: Desk, vm: str) -> None:
    """The device reports that the VM is outdated."""
    desk.execute("UPDATE hub.vm SET upgrade = %s WHERE id = %s", REPORT, vm)


def retire(desk: Desk, device: str) -> None:
    desk.execute(
        "UPDATE hub.device SET state = 'removed', retired_at = %s, retired_by = %s, retire_reason = 'broken'"
        " WHERE id = %s",
        desk.hub.clock(),
        desk.scene.admin.id,
        device,
    )


def test_a_page_names_a_total_only_once_it_is_counted(desk: Desk) -> None:
    """Only that of the outdated VMs is always named: while it waits for its count, the rows of the request give it."""
    nothing = {OUTDATED: 0, **dict.fromkeys((CANDIDATES, DEVICES, "none", "only.org"))}
    assert shown(desk) == nothing  # the job never ran
    vm = desk.vm(desk.scene.device, "running")
    totals.count(desk.hub.pool)
    assert shown(desk) == {OUTDATED: 0, CANDIDATES: 0, DEVICES: 2, "none": 2, "only.org": 0}
    report(desk, vm)
    assert marks(desk) == [(OUTDATED, desk.wg)]
    assert shown(desk) == {OUTDATED: 1, CANDIDATES: 0, DEVICES: 2, "none": 2, "only.org": 0}
    totals.count(desk.hub.pool)
    assert shown(desk)[OUTDATED] == 1
    # a retired device leaves the workgroup's numbers with its VMs, and moves between those of the organization
    retire(desk, desk.scene.device.id)
    assert shown(desk) == {**nothing, CANDIDATES: 0}
    totals.count(desk.hub.pool)
    assert shown(desk) == {OUTDATED: 0, CANDIDATES: 0, DEVICES: 2, "none": 1, "only.org": 1}
    assert marks(desk) == []


@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        ("UPDATE hub.vm SET upgrade = NULL WHERE id = %(vm)s", {(OUTDATED, "wg")}),
        ("UPDATE hub.vm SET state = 'deleted' WHERE id = %(vm)s", {(OUTDATED, "wg")}),
        ("UPDATE hub.vm SET wg_id = NULL WHERE id = %(vm)s", {(OUTDATED, "wg")}),
        ("UPDATE hub.vm SET wg_id = %(default)s WHERE id = %(vm)s", {(OUTDATED, "wg"), (OUTDATED, "default")}),
        ("UPDATE hub.vm SET device_id = %(other)s WHERE id = %(vm)s", {(OUTDATED, "wg")}),
        ("DELETE FROM hub.vm WHERE id = %(vm)s", {(OUTDATED, "wg")}),
        ('UPDATE hub.vm SET upgrade = \'{"state": "switching"}\'::jsonb WHERE id = %(vm)s', set()),
        ("UPDATE hub.vm SET state = 'stopped', golden_version = 'golden-2' WHERE id = %(vm)s", set()),
        ("UPDATE hub.vm SET state = 'deleted' WHERE id = %(current)s", set()),
        (
            "UPDATE hub.wg_device SET unassigned_seq = 99 WHERE wg_id = %(wg)s AND device_id = %(device)s",
            {(OUTDATED, "wg"), (CANDIDATES, "wg")},
        ),
        (
            "DELETE FROM hub.wg_device WHERE wg_id = %(wg)s AND device_id = %(device)s",
            {(OUTDATED, "wg"), (CANDIDATES, "wg")},
        ),
        ("UPDATE hub.wg_device SET assigned_seq = assigned_seq WHERE wg_id = %(wg)s", set()),
        (
            "UPDATE hub.org_member SET removed_seq = 99 WHERE principal_id = %(device)s",
            {(DEVICES, "org"), (OUTDATED, "wg"), (OUTDATED, "default")},
        ),
        (
            "DELETE FROM hub.org_member WHERE principal_id = %(device)s",
            {(DEVICES, "org"), (OUTDATED, "wg"), (OUTDATED, "default")},
        ),
        ("UPDATE hub.org_member SET role = role WHERE principal_id = %(device)s", set()),
        ("UPDATE hub.org_member SET removed_seq = 99 WHERE principal_id = %(reader)s", set()),
        ("UPDATE hub.device SET state = 'decertified' WHERE id = %(device)s", {(OUTDATED, None)}),
        (
            "UPDATE hub.device SET state = 'removed', retired_at = now(), retired_by = %(reader)s, retire_reason = 'x'"
            " WHERE id = %(device)s",
            {(OUTDATED, None), (DEVICES, None)},
        ),
        ("UPDATE hub.device SET agent_version = '9.9.9', state = 'active' WHERE id = %(device)s", set()),
        ("UPDATE hub.org SET platform_access = NOT platform_access WHERE id = %(org)s", {(CANDIDATES, None)}),
        ("UPDATE hub.org SET platform_access = platform_access, private = private", set()),
    ],
)
def test_a_change_marks_the_totals_it_moves_and_no_others(
    desk: Desk, statement: str, expected: set[tuple[str, str | None]]
) -> None:
    device = desk.scene.device
    outdated, current = desk.vm(device, "running"), desk.vm(device, "running")
    report(desk, outdated)
    totals.count(desk.hub.pool)
    ids = {
        "wg": desk.wg,
        "default": desk.scene.draft.default_wg,
        "org": desk.org,
        "device": device.id,
        "other": desk.scene.other_device.id,
        "reader": desk.scene.reader.id,
        "vm": outdated,
        "current": current,
    }
    with desk.hub.pool.connection() as connection, connection.transaction():
        connection.execute(statement, ids)
    assert marks(desk) == sorted(
        {(listed, None if scope is None else ids[scope]) for listed, scope in expected}, key=str
    )
    totals.count(desk.hub.pool)
    # what the job stored is what a count over everything finds
    kept = desk.rows(KEPT)
    desk.execute("DELETE FROM hub.list_total_due")
    with desk.hub.pool.connection() as connection, connection.transaction():
        for listed, count in totals.COUNTS.items():
            scopes = [row[0] for row in connection.execute(totals.SCOPES[listed])]
            connection.execute(count, {"ids": scopes})
    assert desk.rows(KEPT) == kept


def test_new_rows_mark_their_totals(world: World, desk: Desk) -> None:
    totals.count(desk.hub.pool)
    draft = world.private_org()
    # the platform log's own acts for a new private organization may offer every candidate again
    found = [mark for mark in marks(desk) if mark != (CANDIDATES, None)]
    assert found == sorted([(DEVICES, draft.id), (OUTDATED, draft.default_wg), (CANDIDATES, draft.default_wg)], key=str)
    totals.count(desk.hub.pool)
    vm = desk.vm(desk.scene.device, "running")
    assert marks(desk) == []
    # a VM that is reported outdated with its first report
    desk.execute("DELETE FROM hub.vm WHERE id = %s", vm)
    desk.execute(
        "INSERT INTO hub.vm (id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib, created_at,"
        " state_at, upgrade) VALUES (%s, %s, %s, 'running', 'golden-1', 4, 8192, 20, now(), now(), %s)",
        vm,
        desk.scene.device.id,
        desk.wg,
        REPORT,
    )
    assert marks(desk) == [(OUTDATED, desk.wg)]


def test_the_candidates_follow_the_platform_devices(world: World, fleet: Fleet) -> None:
    """The stored number is that of the candidates the page lists: certified, active and not yet assigned."""
    draft = world.private_org()
    desk = Desk.build(world)
    url = f"/v1/workgroups/{draft.default_wg}/device-candidates"

    def found() -> tuple[int, int | None]:
        totals.count(desk.hub.pool)
        body = draft.founder.browser.get(url, params={"limit": "10"}).json()
        return len(body["candidates"]), body.get("total")

    devices = [fleet.platform_device() for _ in range(3)]
    assert found() == (3, 3)
    desk.execute("UPDATE hub.device SET certified_seq = NULL WHERE id = %s", devices[0][0].id)
    assert marks(desk) == [(CANDIDATES, None)]
    assert draft.founder.browser.get(url, params={"limit": "10"}).json().get("total") is None
    assert found() == (2, 2)
    device, seq = devices[1]
    draft.add("device_assign", draft.founder, device=device.id, wg=draft.default_wg, platform_seq=seq)
    response = draft.post(draft.founder, draft.wraps(draft.founder, "wg", draft.default_wg, 1, [device]))
    assert response.status_code == 200, response.text
    assert found() == (1, 1)
    # a search is counted with its rows, also while a mark stands
    desk.execute("UPDATE hub.device SET certified_seq = %s WHERE id = %s", devices[0][1], devices[0][0].id)
    searched = draft.founder.browser.get(url, params={"limit": "10", "search": devices[2][0].id}).json()
    assert (len(searched["candidates"]), searched["total"]) == (1, 1)


@pytest.mark.parametrize("listed", [OUTDATED, CANDIDATES, DEVICES])
def test_a_change_and_its_count_between_the_rows_and_the_total_contradict_nothing(
    world: World, fleet: Fleet, monkeypatch: pytest.MonkeyPatch, listed: str
) -> None:
    """Review 2 of #4444: after a request read its rows, another commits a change and the job counts it, before the
    request reads the total. Rows and total are of one snapshot, so the answer names the number of its rows, and the
    next answer both as they are then."""
    draft = world.private_org()
    desk = Desk.build(world)
    devices = [fleet.platform_device()[0] for _ in range(2)]
    vms = [desk.vm(desk.scene.device, "running") for _ in range(2)]
    report(desk, vms[0])
    totals.count(desk.hub.pool)
    candidates = f"/v1/workgroups/{draft.default_wg}/device-candidates?limit=10"
    browser, path, change, args = {
        OUTDATED: (
            desk.scene.admin.browser,
            f"/v1/workgroups/{desk.wg}?outdated=10",
            "UPDATE hub.vm SET upgrade = %s WHERE id = %s",
            (REPORT, vms[1]),
        ),
        CANDIDATES: (
            draft.founder.browser,
            candidates,
            "UPDATE hub.device SET certified_seq = NULL WHERE id = %s",
            (devices[0].id,),
        ),
        DEVICES: (
            desk.scene.admin.browser,
            f"/v1/orgs/{desk.org}/devices?limit=10",
            "UPDATE hub.org_member SET removed_seq = 99 WHERE principal_id = %s",
            (desk.scene.other_device.id,),
        ),
    }[listed]

    def numbers() -> tuple[int, int | None]:
        """The rows the answer lists and the total it names."""
        response = browser.get(path)
        assert response.status_code == 200, response.text
        body = response.json()
        if listed == OUTDATED:
            return sum(len(device["vms"]) for device in body["devices"]), body.get("outdated_total")
        return len(body["candidates" if listed == CANDIDATES else "devices"]), body.get("total")

    before, total = numbers()
    assert total == before > 0
    original = totals.stored
    asked: list[str] = []

    def overtaken(*given: Any) -> int | None:
        asked.append(given[1])
        if len(asked) == 1:
            desk.execute(change, *args)
            totals.count(desk.hub.pool)
        return original(*given)

    monkeypatch.setattr(totals, "stored", overtaken)
    assert numbers() == (before, before)
    after = before + (1 if listed == OUTDATED else -1)
    assert numbers() == (after, after)
    assert asked == [listed, listed]


def test_the_lists_are_read_in_one_snapshot(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without a database: each of the three routes hands its whole read to `agent_hub.db.snapshot`, and asks the pool
    for no connection of its own."""
    monkeypatch.setattr(snapshot, "read", lambda pool, _work: {"snapshot of": pool})
    context: Any = SimpleNamespace(pool="the pool")
    scope = UUID("0190f000-0000-7000-8000-000000000001")
    window = read.device_window(None, "10")
    found = (
        routes._workgroup(context, scope, scope, 10),
        routes._candidates(context, scope, scope, window, None),
        routes._org_devices(context, scope, scope, window, retired=None, kind=None, device=None),
    )
    assert found == ({"snapshot of": "the pool"},) * 3


def test_a_change_during_the_count_keeps_its_mark(desk: Desk, migrated_db: HubDatabase) -> None:
    """A change that commits while the job counts leaves its mark for the next pass: the stored total is not served
    meanwhile, the page names the number of its rows."""

    def stored() -> int | None:
        with desk.hub.pool.connection() as connection:
            return totals.stored(connection, OUTDATED, UUID(desk.wg))

    vm = desk.vm(desk.scene.device, "running")
    totals.count(desk.hub.pool)
    with migrated_db.connect(migrated_db.writer_role, autocommit=True) as other:
        with other.transaction():
            other.execute("UPDATE hub.vm SET upgrade = %s WHERE id = %s", (REPORT, vm))
            assert totals.count(desk.hub.pool) == 0
            assert shown(desk)[OUTDATED] == 0  # not committed: as before
        assert (stored(), shown(desk)[OUTDATED]) == (None, 1)
        # another process counts: this one leaves the marks alone
        with other.transaction():
            other.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (totals.TOTALS_LOCK,))
            assert totals.count(desk.hub.pool) == 0
        assert marks(desk) == [(OUTDATED, desk.wg)]
    assert totals.count(desk.hub.pool) == 1
    assert (stored(), shown(desk)[OUTDATED]) == (1, 1)


def test_many_marks_and_scopes_are_counted_in_steps(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(totals, "MARKS_MAX", 2)
    monkeypatch.setattr(totals, "SCOPES_MAX", 1)
    [(waiting,)] = desk.rows("SELECT count(*) FROM hub.list_total_due")
    assert waiting > 2
    (job,) = jobs.JOBS
    assert job.name == "workgroups.list_totals"
    assert jobs.count_totals(SimpleNamespace(pool=desk.hub.pool)) == waiting
    assert (marks(desk), shown(desk)[DEVICES]) == ([], 2)


def test_the_names_of_the_filters() -> None:
    names = [totals.choice(retired, kind) for retired in (None, "none", "only") for kind in (None, "org", "platform")]
    assert names == ["all", "org", "platform", "none", "none.org", "none.platform", "only", "only.org", "only.platform"]


def test_the_migration_counts_the_rows_there_are(desk: Desk, owner: psycopg.Connection[Any]) -> None:
    """The migration itself over the rows of the hub before it: it marks every scope, and the first pass counts them.
    Before that pass a page names no total but that of the outdated VMs, counted from its rows."""
    report(desk, desk.vm(desk.scene.device, "running"))
    retire(desk, desk.scene.other_device.id)
    for table, trigger in owner.execute(
        "SELECT c.relname, t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid"
        " JOIN pg_proc p ON p.oid = t.tgfoid WHERE p.proname LIKE 'list\\_total\\_mark%'"
    ).fetchall():
        owner.execute(f"DROP TRIGGER {trigger} ON hub.{table}")
    owner.execute("DROP FUNCTION hub.list_total_mark()")
    owner.execute("DROP FUNCTION hub.list_total_mark_member()")
    owner.execute("DROP TABLE hub.list_total, hub.list_total_due")
    [(writer,)] = desk.rows("SELECT current_user")
    text = files("agent_hub.db").joinpath("migrations", f"{STEM}.sql").read_text(encoding="utf-8")
    with owner.transaction():
        owner.execute(text.replace("{writer}", f'"{writer}"'))
    assert marks(desk) == sorted([(OUTDATED, None), (CANDIDATES, None), (DEVICES, None)], key=str)
    uncounted = shown(desk)
    assert (uncounted.pop(OUTDATED), set(uncounted.values())) == (1, {None})
    totals.count(desk.hub.pool)
    assert shown(desk) == {OUTDATED: 1, CANDIDATES: 0, DEVICES: 2, "none": 1, "only.org": 1}
