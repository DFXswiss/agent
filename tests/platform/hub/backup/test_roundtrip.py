"""Export and restore on real PostgreSQL (DR-01, 02-data-model.md section 3, 07-testing.md section 5.6).

The filled hub (`Estate`: a row in every exported table) is exported org by org, restored into an empty migrated
database, compared table by table, exported again (byte-identical files) and served by a hub started on the restored
database: same log head, same scope heads, a new event continues its scope and the audit chain.
"""

from __future__ import annotations

import io
from collections.abc import Generator, Iterator
from datetime import timedelta
from typing import Any, cast
from uuid import UUID

import psycopg
import pytest
from psycopg_pool import ConnectionPool

from agent_core.record.connection import parse_connection_string
from agent_hub.audit.query import verify as verify_audit
from agent_hub.backup.export import write_export
from agent_hub.backup.restore import SESSION_STATEMENTS, restore
from agent_hub.backup.tables import EXCLUDED, EXCLUDED_SEEDED, RULES
from agent_hub.boards import rank
from agent_hub.config import HubConfig, load_config
from agent_hub.db.pool import open_pool
from tests.platform.hub.backup.support import LAUNCHER_ORDER, Estate, lines, rows_of, table_rows
from tests.platform.hub.conftest import HubDatabase, HubHarness, hub_environ, start_hub
from tests.platform.hub.orgs.support import new_id

Pool = ConnectionPool[psycopg.Connection[Any]]
SEEDED_EXCLUDED_ROWS: dict[str, list[tuple[str]]] = {
    "github_delivery_relay": [("(1,0,)",)],
    "gh_position": [("(compare_pull,0,,,,f,,,)",), ("(compare_review,0,,,,f,,,)",), ("(projector,0,,,,f,,,)",)],
}
"""The rows a restored hub holds of a table no export carries (`tables.EXCLUDED_SEEDED`): as its migration seeded them
- the relay's position at 0, before any delivery (ADR-1937), and the positions of the mirror's projector and comparison
at their start (ADR-2032)."""
assert set(SEEDED_EXCLUDED_ROWS) == EXCLUDED_SEEDED
RECOUNTED_EXCLUDED = ("session_open_count", "session_open_delta")
"""The tables no export carries that the triggers of a restored table count again while the restore inserts its rows:
the numbers of open sessions per workgroup and VM, counted from the restored sessions as delta rows (migration
`20261222182519_session_active_order`), so the restored hub holds the source's numbers (`open_numbers`: the totals and
the deltas summed, as the overview reads them; how they are split between the two tables depends on the folds)."""
OPEN_NUMBERS = (
    "SELECT wg_id::text, vm_id, sum(sessions)::integer FROM (SELECT wg_id, vm_id, sessions FROM hub.session_open_count"
    " UNION ALL SELECT wg_id, vm_id, sessions FROM hub.session_open_delta) x GROUP BY 1, 2 HAVING sum(sessions) <> 0"
    " ORDER BY 1, 2"
)


def open_numbers(database: HubDatabase) -> list[tuple[Any, ...]]:
    """The open sessions per workgroup and VM of `database` (`OPEN_NUMBERS`)."""
    with database.admin() as connection:
        return connection.execute(OPEN_NUMBERS).fetchall()


RESTARTED_LISTS = (
    "SELECT t.topic_id::text, t.org_id::text, l.version FROM (SELECT DISTINCT topic_id, org_id FROM hub.topic_type) t"
    " LEFT JOIN hub.topic_type_list l ON l.topic_id = t.topic_id ORDER BY 1"
)
"""The version of every topic's list of types (migration `20261223132236_topic_type_list_version`): its trigger counts
each list the restore inserts once, in the restore's transaction - every restored list has version 1 (a caller holding
a higher version of before the restore is refused and reads the list again, `tables.EXCLUDED`)."""


def assert_excluded_restored(target: HubDatabase, source: HubDatabase, table: str) -> None:
    """A restored hub holds of a table no export carries the source's open numbers for a recounted table (non-empty:
    the estate has open sessions, one of them on a VM), version 1 of every restored list of a topic's types (non-empty:
    the estate stores one), else the seeded rows."""
    if table in RECOUNTED_EXCLUDED:
        expected = open_numbers(source)
        assert any(row[1] != "" for row in expected), table
        assert open_numbers(target) == expected, table
    elif table == "topic_type_list":
        with source.admin() as connection:
            lists = [(topic, org) for topic, org, _version in connection.execute(RESTARTED_LISTS).fetchall()]
        with target.admin() as connection:
            found = connection.execute(RESTARTED_LISTS).fetchall()
            extra = connection.execute("SELECT count(*) FROM hub.topic_type_list").fetchone()
        assert lists != [], table
        assert found == [(topic, org, 1) for topic, org in lists], table
        assert extra == (len(lists),), table
    else:
        assert table_rows(target, table) == SEEDED_EXCLUDED_ROWS.get(table, []), table


def restored(target: HubDatabase, files: list[bytes]) -> int:
    """Restore `files` into `target` as its owner; the number of rows."""
    config = load_config(hub_environ(target))
    with target.connect(target.owner_role, autocommit=True) as connection:
        for statement in SESSION_STATEMENTS:
            connection.execute(statement)
        return restore(connection, target.owner_role, files, config)


@pytest.fixture
def exported(estate: Estate) -> list[bytes]:
    """The exports of both orgs of the estate."""
    return [estate.export(), estate.export(estate.other_org)]


@pytest.fixture
def target_hub(estate: Estate, exported: list[bytes], target: HubDatabase) -> Iterator[HubHarness]:
    """A hub on the restored target, with the source's clock and key resolvers (the clients keep their keys)."""
    restored(target, exported)
    config: HubConfig = load_config(hub_environ(target))
    pool: Pool = open_pool(parse_connection_string(target.writer_url), min_size=1, max_size=4)
    try:
        yield from start_hub(config, pool, estate.hub.clock, resolvers=estate.hub.keys.resolvers())
    finally:
        pool.close()


def test_every_exported_table_holds_rows_of_the_estate(estate: Estate) -> None:
    data = estate.export()
    assert {item["table"] for item in lines(data)[1:-1]} == {rule.table for rule in RULES}


def test_restore_of_every_org_reproduces_every_table(
    estate: Estate, migrated_db: HubDatabase, target: HubDatabase
) -> None:
    files = [estate.export(), estate.export(estate.other_org)]
    count = restored(target, files)
    assert count == len({(item["table"], str(item["row"])) for data in files for item in lines(data)[1:-1]})
    changed_on_export = {"agent", "ceremony", "device_presence", "device_vm_queue", "launcher_order", "row_history"}
    for rule in RULES:
        if rule.table not in changed_on_export:
            assert table_rows(target, rule.table) == table_rows(migrated_db, rule.table), rule.table
    # rule E-66: the kept rows come back, the archives with their order of removal ...
    assert table_rows(target, "context_object_removed") != []
    # (a row of no org, `sel_kind` `none`, stays in the hub database only: KONZEPT part D, E-66 (f))
    plain = "SELECT id, table_name, op, row_key, sel_kind, sel_id, changed_at, xact FROM hub.row_history ORDER BY id"
    with target.admin() as connection:
        restored_history = connection.execute(plain).fetchall()
        restored_queue = connection.execute("SELECT entries, counts FROM hub.device_vm_queue").fetchall()
        presence = connection.execute(
            "SELECT device_id, last_heartbeat_at, disconnected_at FROM hub.device_presence ORDER BY 1"
        ).fetchall()
    with migrated_db.admin() as connection:
        source_history = connection.execute(plain.replace("ORDER", "WHERE sel_kind <> 'none' ORDER")).fetchall()
        source_queue = connection.execute("SELECT entries, counts FROM hub.device_vm_queue").fetchall()
        source_presence = connection.execute(
            "SELECT device_id, last_heartbeat_at FROM hub.device_presence ORDER BY 1"
        ).fetchall()
    assert restored_history == source_history != []
    # ... a VM start queue only with the entries of the org's own tasks (the old queue in the history alike) ...
    [(entries, counts)] = restored_queue
    assert [entry["task_id"] for entry in entries] == [estate.task]
    assert counts == source_queue[0][1]
    kept_queue = "SELECT old_values -> 'entries' FROM hub.row_history WHERE table_name = 'device_vm_queue'"
    with target.admin() as connection:
        assert [[e["task_id"] for e in row[0]] for row in connection.execute(kept_queue)] == [[estate.task]]
    with migrated_db.admin() as connection:
        assert [len(row[0]) for row in connection.execute(kept_queue)] == [3]
    # ... and every device's last contact, ended at the export at the latest
    assert [row[:2] for row in presence] == source_presence
    assert all(row[2] is not None for row in presence)
    # the restore added no history of its own and the archives number on after the restored rows (rollups: a receipt
    # leaves no copy since decision B, migration 20261214164822_narrow_archives)
    with target.connect(target.writer_role, autocommit=True) as connection:
        connection.execute("DELETE FROM hub.metric_rollup")
        numbers = connection.execute("SELECT removed_seq FROM hub.metric_rollup_removed ORDER BY 1").fetchall()
    assert len(numbers) == len({number for (number,) in numbers}) >= 2
    # agents are restored revoked and without their sealed identity (decisions KOR-24 item 16)
    agents = "SELECT id, user_id, state, bundle_ct, revoked_at FROM hub.agent ORDER BY id"
    with target.admin() as connection:
        restored_agents = connection.execute(agents).fetchall()
    with migrated_db.admin() as connection:
        source_agents = connection.execute(agents).fetchall()
    assert [row[:2] for row in restored_agents] == [row[:2] for row in source_agents]
    assert {row[2:] for row in restored_agents} == {("revoked", None, estate.hub.clock())}
    # every ceremony of an owner comes back (rule E-66: by its user, its pairing's user or its invitation; one with
    # none of them in no export) without its secrets: zeros, a hub value only where one was set (so the recovery
    # readers classify it as before), `used_at` as it was, and expired
    ceremonies = (
        "SELECT id, user_id, invite_id, hub_value IS NULL, used_at, challenge, hub_value, expires_at <= %s"
        " FROM hub.ceremony WHERE num_nonnulls(user_id, pairing_id, invite_id) > 0 ORDER BY id"
    )
    after = estate.hub.clock() + timedelta(microseconds=1)
    with target.admin() as connection:
        restored_ceremonies = connection.execute(ceremonies, (after,)).fetchall()
    with migrated_db.admin() as connection:
        source_ceremonies = connection.execute(ceremonies, (after,)).fetchall()
    assert [row[:5] for row in restored_ceremonies] == [row[:5] for row in source_ceremonies] != []
    assert {bytes(row[5]) for row in restored_ceremonies} == {bytes(32)}
    assert {bytes(row[6]) for row in restored_ceremonies if row[6] is not None} == {bytes(32)}
    assert {row[7] for row in restored_ceremonies} == {True}
    assert table_rows(target, "request_nonce_removed") == table_rows(migrated_db, "request_nonce_removed") != []
    for table in sorted(set(EXCLUDED) - {"schema_version"}):
        assert_excluded_restored(target, migrated_db, table)


def test_a_queued_launcher_start_comes_back_without_its_boot_data(
    estate: Estate, migrated_db: HubDatabase, target: HubDatabase
) -> None:
    """ML-03 (migration 20261222201830_launcher_orders): the export carries a queued start of the minimal VM launcher
    without its boot data (the single-use enrollment code of D-2020-9 never leaves the hub); the restored row is the
    source's otherwise, still queued and valid under the table's checks."""
    files = [estate.export(), estate.export(estate.other_org)]
    [exported_order] = rows_of(files[0], "launcher_order")
    assert exported_order["id"] == LAUNCHER_ORDER
    assert exported_order["boot"] is None
    restored(target, files)
    order = (
        "SELECT id::text, device_id, kind, spec, state, created_at, expires_at, ended_at, boot IS NULL"
        " FROM hub.launcher_order"
    )
    with migrated_db.admin() as connection:
        [source_order] = connection.execute(order).fetchall()
    with target.admin() as connection:
        [restored_order] = connection.execute(order).fetchall()
    assert source_order[-1] is False
    assert restored_order == (*source_order[:-1], True)
    assert restored_order[0] == LAUNCHER_ORDER
    assert restored_order[4] == "queued"
    assert restored_order[7] is None


def test_a_restored_hub_exports_byte_identical_files(estate: Estate, target_hub: HubHarness) -> None:
    for org in (estate.org, estate.other_org):
        original = estate.export(org)
        out = io.BytesIO()
        with target_hub.pool.connection() as connection:
            connection.autocommit = True
            write_export(connection, UUID(org), target_hub.config.signer(), out, target_hub.clock())
        again = out.getvalue()
        assert again == original


def test_a_restored_hub_serves_the_same_heads_and_continues(
    estate: Estate, exported: list[bytes], target_hub: HubHarness
) -> None:
    scene = estate.scene
    with target_hub.pool.connection() as connection:
        restored_audit = connection.execute("SELECT max(seq) FROM hub.audit").fetchone()
    assert restored_audit == (lines(exported[1])[0]["audit_head"]["seq"],)
    old_log = scene.writer.browser.get(f"/v1/orgs/{estate.org}/log").json()
    writer = target_hub.client(scene.writer.browser.key)
    assert writer.get(f"/v1/orgs/{estate.org}/log").json() == old_log
    old_events = scene.read(scene.writer).json()
    assert writer.get(f"/v1/scopes/{scene.wg}/events").json() == old_events
    head = estate.rows("SELECT seq FROM hub.scope_head WHERE scope_id = %s", scene.wg)[0][0]
    response = writer.post("/v1/events", json={"events": [{"event": scene.wg_event(scene.writer, ref=new_id())}]})
    assert response.status_code == 200, response.text
    assert response.json()["results"][0]["scope_seq"] == head + 1
    signer = target_hub.config.signer()
    with target_hub.pool.connection() as connection:
        result = verify_audit(connection, signer.key_id, signer.public_key)
    assert result["ok"] is True
    assert result["head"]["seq"] > restored_audit[0]


FUTURE = 3_000_000_000_000_000
"""A head ahead of the database's clock (microseconds since 1970: the year 2065)."""


@pytest.fixture
def ahead(estate: Estate) -> Estate:
    """The estate with one task of its organization holding a head ahead of the clock: the organization's source
    (`hub.task_counter.rank_last`) stands there before the export."""
    with estate.hub.pool.connection() as connection:
        connection.execute(
            "UPDATE hub.task SET rank = %s WHERE id = (SELECT id FROM hub.task WHERE org_id = %s ORDER BY id LIMIT 1)",
            (rank.head(FUTURE), estate.scene.org),
        )
    return estate


@pytest.mark.parametrize("estate_of", ["estate", "ahead"])
def test_a_task_created_on_a_restored_hub_stands_after_every_restored_task(
    request: pytest.FixtureRequest, estate_of: str, target: HubDatabase
) -> None:
    """ADR-906 section 3 (WM-05): the restore writes the exported ranks and the organization's exported source of new
    ranks (`hub.task_counter.rank_last`), so the first task created on the restored hub is answered 200 and stands
    after every restored task of its organization - also after a head ahead of the clock (`ahead`) - and a move to the
    end, of one task and of many, is answered 200 and stands last."""
    estate: Estate = request.getfixturevalue(estate_of)
    scene = estate.scene
    restored(target, [estate.export(), estate.export(estate.other_org)])
    with (
        estate.hub.pool.connection() as source,
        target.connect(target.owner_role, autocommit=True) as copy,
    ):
        query = "SELECT rank_last FROM hub.task_counter WHERE org_id = %s"
        assert copy.execute(query, (scene.org,)).fetchall() == source.execute(query, (scene.org,)).fetchall()
    config: HubConfig = load_config(hub_environ(target))
    pool: Pool = open_pool(parse_connection_string(target.writer_url), min_size=1, max_size=4)
    started = cast(
        Generator[HubHarness], start_hub(config, pool, estate.hub.clock, resolvers=estate.hub.keys.resolvers())
    )
    try:
        _create_and_move_last(scene, next(started), ahead=estate_of == "ahead")
    finally:
        started.close()
        pool.close()


def _create_and_move_last(scene: Any, target_hub: HubHarness, *, ahead: bool) -> None:
    with target_hub.pool.connection() as connection:
        restored_ranks = [
            str(row[0])
            for row in connection.execute("SELECT rank FROM hub.task WHERE org_id = %s", (scene.org,)).fetchall()
        ]
    assert restored_ranks
    writer = target_hub.client(scene.writer.browser.key)
    task = new_id()
    meta = scene.wg_event(scene.writer, "task.meta", task=task, scope_id=scene.wg, wg=scene.wg)
    response = writer.post("/v1/tasks", json={"task_id": task, "wg_id": scene.wg, "events": [meta]})
    assert response.status_code == 200, response.text
    with target_hub.pool.connection() as connection:
        found = connection.execute("SELECT rank FROM hub.task WHERE id = %s", (task,)).fetchone()
    assert found is not None
    assert all(str(found[0]) > other for other in restored_ranks)
    if ahead:
        assert str(found[0]) == rank.head(FUTURE + 1)
    # a move to the end - after the new task, the last one - is answered as well and stands last; so is a move of many
    with target_hub.pool.connection() as connection:
        oldest = [
            str(row[0])
            for row in connection.execute(
                "SELECT id FROM hub.task WHERE org_id = %s AND wg_id = %s ORDER BY rank LIMIT 2", (scene.org, scene.wg)
            ).fetchall()
        ]
    assert len(oldest) == 2
    moved = writer.put(f"/v1/tasks/{oldest[0]}/fields", json={"rank": {"after_task_id": task}})
    assert moved.status_code == 200, moved.text
    with target_hub.pool.connection() as connection:
        after = connection.execute("SELECT rank FROM hub.task WHERE id = %s", (oldest[0],)).fetchone()
    assert after is not None
    assert str(after[0]) > str(found[0])
    many = writer.post("/v1/tasks/rank", json={"task_ids": [oldest[1]], "after_task_id": oldest[0]})
    assert many.status_code == 200, many.text
    with target_hub.pool.connection() as connection:
        last = connection.execute(
            "SELECT id FROM hub.task WHERE org_id = %s ORDER BY rank DESC LIMIT 2", (scene.org,)
        ).fetchall()
    assert [str(row[0]) for row in last] == [oldest[1], oldest[0]]


LIST_VERSIONS = "SELECT topic_id::text, version FROM hub.topic_type_list ORDER BY 1"


@pytest.fixture
def versioned(estate: Estate) -> Estate:
    """The estate with two lists of topic types at different versions before the export: the estate's list changed in
    two more transactions (version 3) and a second topic's list stored once (version 1)."""
    [(listed,)] = estate.rows("SELECT DISTINCT topic_id::text FROM hub.topic_type WHERE org_id = %s", estate.org)
    with estate.hub.pool.connection() as connection:
        for position in (1, 2):
            with connection.transaction():
                connection.execute("UPDATE hub.topic_type SET position = %s WHERE topic_id = %s", (position, listed))
        with connection.transaction():
            connection.execute(
                "INSERT INTO hub.topic_type (id, topic_id, org_id, issue_type, type_id, position)"
                " VALUES (%s, %s, %s, 'bug', NULL, 0)",
                (new_id(), new_id(), estate.org),
            )
    return estate


def test_a_restored_list_keeps_its_version_and_refuses_a_stale_write(
    versioned: Estate, exported: list[bytes], target_hub: HubHarness
) -> None:
    """The version of a topic's list of types is restored as it was exported (`hub.topic_type_list`, its `xact`
    exported as 0, which no transaction has): a caller holding an earlier version is still refused, the version of the
    restored list is never handed out again for another list, and the list's next write counts on from it."""
    source = versioned.rows(LIST_VERSIONS)
    assert len({version for _topic, version in source}) >= 2, source
    with target_hub.pool.connection() as connection:
        assert connection.execute(LIST_VERSIONS).fetchall() == source
    [(listed, version)] = [(topic, version) for topic, version in source if version > 1]
    [(own_type,)] = versioned.rows("SELECT type_id::text FROM hub.topic_type WHERE topic_id = %s", listed)
    writer = target_hub.client(versioned.scene.writer.browser.key)
    path = f"/v1/orgs/{versioned.org}/topics/{listed}/types"
    entries = [{"issue_type": "custom", "type_id": own_type}, {"issue_type": "bug"}]
    stale = writer.put(path, json={"types": entries, "expected_version": version - 1})
    assert (stale.status_code, stale.json()["error"]["code"]) == (409, "version_conflict"), stale.text
    assert stale.json()["error"]["detail"] == {"expected": version}
    saved = writer.put(path, json={"types": entries, "expected_version": version})
    assert saved.status_code == 200, saved.text
    assert saved.json()["topic"]["version"] == version + 1


def test_the_export_holds_the_checkpoint_and_the_whole_audit_chain(estate: Estate) -> None:
    data = estate.export()
    audit = rows_of(data, "audit")
    (anchor,) = rows_of(data, "audit_anchor")  # the estate removed its legacy read rows (ADR-063 addendum 2026-12-15)
    seqs = [row["seq"] for row in audit]
    removed = sorted(set(range(1, anchor["seq"] + 1)) - set(seqs))
    named = (anchor["removed"], anchor["removed_first"], anchor["removed_last"])
    assert (len(removed), removed[0], removed[-1]) == named
    assert seqs == sorted(seqs)
    assert seqs[-1] - len(seqs) == anchor["removed"]  # no other row is missing, also after the anchor
    assert rows_of(data, "audit_checkpoint")[0]["seq"] <= seqs[-1]
