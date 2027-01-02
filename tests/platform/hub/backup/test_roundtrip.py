"""Export and restore on real PostgreSQL (DR-01, 02-data-model.md section 3, 07-testing.md section 5.6).

The filled hub (`Estate`: a row in every exported table) is exported org by org, restored into an empty migrated
database, compared table by table, exported again (byte-identical files) and served by a hub started on the restored
database: same log head, same scope heads, a new event continues its scope and the audit chain.
"""

from __future__ import annotations

import io
from collections.abc import Generator, Iterator
from datetime import datetime, timedelta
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
from agent_hub.errors import HubError
from agent_hub.workitems import store as workitems_store
from tests.platform.hub.backup.support import LAUNCHER_ORDER, Estate, lines, rows_of, table_rows
from tests.platform.hub.conftest import HubDatabase, HubHarness, hub_environ, start_hub
from tests.platform.hub.orgs.support import new_id

Pool = ConnectionPool[psycopg.Connection[Any]]
SEEDED_EXCLUDED_ROWS: dict[str, list[tuple[str]]] = {
    "github_delivery_relay": [("(1,0,)",)],
    "gh_position": [
        ('(compare_pull,0,,,,f,,,,,,t,0,0,"")',),
        ('(compare_review,0,,,,f,,,,,,t,0,0,"")',),
        ('(projector,0,,,,f,,,,,,t,0,0,"")',),
    ],
    "subscription_step_fill": [("(1,,,f,,,,,f,,,f,,,f)",)],
    "org_member_span_fill": [("(1,,t,{})",)],
    "fleet_step_cursor": [("(1,,,f,,)",)],
}
"""The rows a restored hub holds of a table no export carries (`tables.EXCLUDED_SEEDED`): as its migration seeded them
- the relay's position at 0, before any delivery (ADR-1937), and the positions of the mirror's projector and comparison
at their start (ADR-2032), with S4's columns `checks_since` and `checks_through` NULL, `checks_cleared` true and
`checks_rebuilds` 0 (ADR-2032 S4, migration `20261223164829_github_mirror_checks`), and S3b's clearing cursor
`cleared_attempt` 0 and `cleared_owner` empty (ADR-2032 S3b, migration `20261223224127_github_mirror_owner`), and the
cursor of the step tables' backfill before its first step (migration `20261224093006_subscription_step_fill`; the
place of its newest figures from `20261224221700_subscription_newest`), the cursor of the fleet's steps before its first
pass (migration `20261226213000_fleet_steps`), and the finished cursor of the fill of the membership spans (migration
`20261227003000_org_member_span_fill_seed`)."""
COUNTED_AUDIT = ("audit_count_open", "audit_count_closed", "audit_prefix_count", "audit_count_cursor")
"""The counts of the audit, which the restore fills from its restored rows (step `counts`), with their seeded cursor.
The estate's audit covers no whole day, so none of its counts is over (`audit_count_closed` is empty; the move of a
restore: `test_a_restore_moves_the_days_that_are_over` of `tests/platform/hub/analysis/test_audit_counts.py`)."""
TIMED_EXCLUDED = "ci_controller"
"""The table no export carries whose one row holds the time of its migration (`20261230133000_hub_ci_controller`)."""
assert {*SEEDED_EXCLUDED_ROWS, "audit_count_cursor", TIMED_EXCLUDED} == EXCLUDED_SEEDED
RECOUNTED_EXCLUDED = ("session_open_count", "session_open_delta")
"""The tables no export carries that the triggers of a restored table count again while the restore inserts its rows:
the numbers of open sessions per workgroup and VM, counted from the restored sessions as delta rows (migration
`20261222182519_session_active_order`), so the restored hub holds the source's numbers (`open_numbers`: the totals and
the deltas summed, as the overview reads them; how they are split between the two tables depends on the folds)."""
REFILLED_EXCLUDED = (
    "community_reader",
    "merge_obligation_open",
    "pr_part_total",
    "pr_task_part",
    "subscription_address_head",
    "subscription_usage_hour",
    "wg_merge_constraints_state",
)
"""The tables no export carries that the insert trigger of a restored table fills again from its restored rows: the
links of the open merge obligations (migration `20261226171500_merge_obligation_open`), the
current address per subscription record and organization, kept from the restored history `subscription_address`
(migration `20261224090137_subscription_address_head`), the token use of a subscription per hour, summed from the
restored rows of `subscription_usage` (migration `20261225031248_subscription_usage_hour`), and what the kept merge
constraints of a workgroup are worth, from its restored settings events and constraints (migration
`20261231214800_merge_constraints_state`), and the community figures of each reader, from the restored members and
messages (migration `20270101140428_community_reader`), and the tasks that took part in a pull request
with their number, from the restored involvement rows and links (migration `20270102011538_pr_task_part`), so the
restored hub holds the source's rows."""
COMPUTED_EXCLUDED = "task_figure"
"""The table no export carries whose row the trigger of `hub.task` gives every restored task, still without a figure:
the job `consumption.task_figures` computes them (migration `20261229023000_task_figures`)."""
LINKED_EXCLUDED = "pr_link_state"
"""The table no export carries whose row the trigger of `hub.pr_link` gives every restored link, still unknown and not
counted: the job `contexts.link_states` works it out (migration `20261229143000_pr_link_state`)."""
BUILDING_EXCLUDED = "cost_day_org"
"""The table no export carries that a restore marks: every organization with a restored hour row stands as
`building`, so the job `costs.days` sums its rows (migration `20261226115850_cost_day`); until then the sums themselves
are empty."""
OPEN_NUMBERS = (
    "SELECT wg_id::text, vm_id, sum(sessions)::integer FROM (SELECT wg_id, vm_id, sessions FROM hub.session_open_count"
    " UNION ALL SELECT wg_id, vm_id, sessions FROM hub.session_open_delta) x GROUP BY 1, 2 HAVING sum(sessions) <> 0"
    " ORDER BY 1, 2"
)

RECOUNTED_OPERATIONS = ("operation_count", "operation_count_delta")
"""The numbers of the operations per workgroup, hour, type, state and error code, counted again from the restored
operations as delta rows (migration `20261226160742_operation_counts`); compared as the sum of both tables."""
OPERATION_NUMBERS = (
    "SELECT wg_id::text, start, type, state, error_code, sum(operations)::integer FROM (SELECT wg_id, start, type,"
    " state, error_code, operations FROM hub.operation_count WHERE hours = 1 UNION ALL SELECT wg_id, hour, type, state,"
    " error_code, operations FROM hub.operation_count_delta) x GROUP BY 1, 2, 3, 4, 5 HAVING sum(operations) <> 0"
    " ORDER BY 1, 2, 3, 4, 5"
)


def operation_numbers(database: HubDatabase) -> list[tuple[Any, ...]]:
    """The operations per workgroup, hour, type, state and error code of `database` (`OPERATION_NUMBERS`)."""
    with database.admin() as connection:
        return connection.execute(OPERATION_NUMBERS).fetchall()


SUMMED_FIGURES = ("session_figure", "session_figure_delta")
"""The figures per session, summed again from the restored sessions, counters, charges and operations by their triggers
(migration `20261226123000_session_figures`); compared as the sum of both tables."""
_FIGURES = (
    *("requests", "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "cost_micro_usd"),
    *("charged_micro_usd", "ended_ms", "operations", "failed_operations"),
)
FIGURE_SUMS = (
    "SELECT f.session_id::text, f.wg_id::text, f.task_id::text, f.started_at, "
    + ", ".join(f"(f.{name} + coalesce(sum(d.{name}), 0))::bigint" for name in _FIGURES)
    + " FROM hub.session_figure f LEFT JOIN hub.session_figure_delta d ON d.session_id = f.session_id"
    " GROUP BY f.session_id ORDER BY 1"
)


def figure_sums(database: HubDatabase) -> list[tuple[Any, ...]]:
    """The figures of every session of `database` (`FIGURE_SUMS`)."""
    with database.admin() as connection:
        return connection.execute(FIGURE_SUMS).fetchall()


def open_numbers(database: HubDatabase) -> list[tuple[Any, ...]]:
    """The open sessions per workgroup and VM of `database` (`OPEN_NUMBERS`)."""
    with database.admin() as connection:
        return connection.execute(OPEN_NUMBERS).fetchall()


def assert_lists_marked(target: HubDatabase) -> None:
    """The triggers of the restored tables mark every restored organization and workgroup, so the job
    `workgroups.list_totals` counts their totals (migration `20261229204500_list_totals`)."""
    with target.admin() as connection:
        due = set(connection.execute("SELECT list, scope_id FROM hub.list_total_due").fetchall())
        wgs = connection.execute("SELECT id FROM hub.wg").fetchall()
        orgs = connection.execute("SELECT id FROM hub.org").fetchall()
    restored_scopes = {("org_devices", org) for (org,) in orgs}
    restored_scopes |= {(name, wg) for (wg,) in wgs for name in ("outdated_vms", "device_candidates")}
    assert set() != restored_scopes <= due


def assert_releases_marked(target: HubDatabase) -> None:
    """The triggers of the restored tables mark every restored member and the organization of every restored
    workgroup, so the job `release.totals` counts their totals (migration `20270101203000_release_total`)."""
    with target.admin() as connection:
        marks = connection.execute("SELECT person_id, org_id FROM hub.release_total_due").fetchall()
        members = connection.execute(
            "SELECT principal_id FROM hub.org_member WHERE removed_seq IS NULL AND role IN ('admin', 'member')"
        ).fetchall()
        orgs = connection.execute("SELECT org_id FROM hub.wg WHERE archived_seq IS NULL").fetchall()
    assert set() != {person for (person,) in members} <= {person for person, _org in marks}
    assert set() != {org for (org,) in orgs} <= {org for _person, org in marks}


def assert_organizations_marked(target: HubDatabase) -> None:
    """The triggers of the restored tables mark every restored member, so the job `attention.organizations` counts all
    their organizations (migration `20270102011540_attention_org_total`)."""
    with target.admin() as connection:
        marks = connection.execute("SELECT person_id FROM hub.attention_org_due").fetchall()
        members = connection.execute(
            "SELECT principal_id FROM hub.org_member WHERE removed_seq IS NULL AND role IN ('admin', 'member')"
        ).fetchall()
    assert set() != set(members) <= set(marks)


STORED_BYTES = "context_use"
"""The table no export carries to which the triggers of the restored checkpoints and archives add their bytes again
(migration `20270102140412_context_use`); compared as the sum per organization and kind."""


def stored_bytes(database: HubDatabase) -> list[tuple[Any, ...]]:
    """The stored bytes per organization, the checkpoints and the archives of subagents apart, of `database`."""
    with database.admin() as connection:
        return connection.execute(
            "SELECT org_id::text, archive, sum(bytes)::bigint FROM hub.context_use GROUP BY 1, 2 ORDER BY 1, 2"
        ).fetchall()


MARKED_EXCLUDED = {
    "attention_org_due": assert_organizations_marked,
    "list_total_due": assert_lists_marked,
    "release_total_due": assert_releases_marked,
}
"""The tables no export carries in which the triggers of the restored tables mark what waits for a count."""


def assert_excluded_restored(target: HubDatabase, source: HubDatabase, table: str) -> None:
    """A restored hub holds of a table no export carries the source's open numbers for a recounted table (non-empty:
    the estate has open sessions, one of them on a VM), the source's numbers of the operations and its figures per
    session for their tables (non-empty as well), the source's rows for a refilled table (non-empty: the estate
    has an open obligation, a subscription address, a row of token use and kept merge constraints) and its counts of
    the audit, else the seeded rows. No change waits for a fold."""
    if table.endswith("_delta"):
        assert table_rows(target, table) == [], table
    if table in COUNTED_AUDIT:
        assert table_rows(target, table) == table_rows(source, table), table
        assert (table_rows(source, table) == []) == (table == "audit_count_closed"), table
    elif table in RECOUNTED_OPERATIONS:
        kept = operation_numbers(source)
        assert kept != [], table
        assert operation_numbers(target) == kept, table
    elif table in SUMMED_FIGURES:
        figures = figure_sums(source)
        assert any(any(row[4:]) for row in figures), table
        assert figure_sums(target) == figures, table
    elif table in RECOUNTED_EXCLUDED:
        expected = open_numbers(source)
        assert any(row[1] != "" for row in expected), table
        assert open_numbers(target) == expected, table
    elif table in REFILLED_EXCLUDED:
        assert table_rows(target, table) == table_rows(source, table) != [], table
    elif table == STORED_BYTES:
        assert stored_bytes(target) == stored_bytes(source) != [], table
    elif table == TIMED_EXCLUDED:
        assert len(table_rows(target, table)) == 1, table
    elif table == COMPUTED_EXCLUDED:
        with target.admin() as connection:
            tasks = connection.execute("SELECT id, wg_id FROM hub.task ORDER BY 1").fetchall()
            kept = connection.execute("SELECT task_id, wg_id FROM hub.task_figure ORDER BY 1").fetchall()
        assert kept == tasks != [], table
    elif table == LINKED_EXCLUDED:
        with target.admin() as connection:
            links = connection.execute("SELECT wg_id, epoch, tag FROM hub.pr_link ORDER BY 1, 2, 3").fetchall()
            stored = connection.execute(
                "SELECT wg_id, epoch, tag FROM hub.pr_link_state WHERE state = 'unknown' AND NOT counted"
                " ORDER BY 1, 2, 3"
            ).fetchall()
        assert stored == links != [], table
    elif table in MARKED_EXCLUDED:
        MARKED_EXCLUDED[table](target)
    elif table == BUILDING_EXCLUDED:
        with target.admin() as connection:
            marked = connection.execute("SELECT org_id, state, cursor_day FROM hub.cost_day_org ORDER BY 1").fetchall()
            orgs = connection.execute("SELECT DISTINCT org_id FROM hub.cost_hour ORDER BY 1").fetchall()
        assert marked == [(org, "building", None) for (org,) in orgs] != [], table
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


def assert_agents_revoked(target: HubDatabase, source: HubDatabase, at: datetime) -> None:
    """Every agent of `source` is there, revoked at `at` and without its sealed identity."""
    agents = "SELECT id, user_id, state, bundle_ct, revoked_at FROM hub.agent ORDER BY id"
    with target.admin() as connection:
        restored_agents = connection.execute(agents).fetchall()
    with source.admin() as connection:
        source_agents = connection.execute(agents).fetchall()
    assert [row[:2] for row in restored_agents] == [row[:2] for row in source_agents]
    assert {row[2:] for row in restored_agents} == {("revoked", None, at)}


def test_restore_of_every_org_reproduces_every_table(
    estate: Estate, migrated_db: HubDatabase, target: HubDatabase
) -> None:
    files = [estate.export(), estate.export(estate.other_org)]
    with migrated_db.admin() as connection:  # the source's audit counted to its last row, as the restore counts its own
        connection.execute("SELECT hub.audit_count_fold(2147483647)")
    count = restored(target, files)
    assert count == len({(item["table"], str(item["row"])) for data in files for item in lines(data)[1:-1]})
    changed_on_export = {
        "agent",
        "ceremony",
        "device_presence",
        "device_vm_queue",
        "launcher_order",
        "row_history",
        "topic_type_list",
    }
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
    assert_agents_revoked(target, migrated_db, estate.hub.clock())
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


FREEZE_REVISIONS = (
    "SELECT z.revision, d.freeze_revision FROM hub.merge_freeze z"
    " JOIN hub.core_pull_decision d ON d.org_id = z.org_id WHERE z.org_id = %s"
)
"""The revision of the organization's freeze and the one its stored decision was computed on (ADR-2363 point 5)."""


def test_a_restore_keeps_the_freeze_revision_and_a_later_change_moves_it(
    estate: Estate, migrated_db: HubDatabase, target: HubDatabase
) -> None:
    """Migration `20261223225500_merge_freeze_revision_restore`: the restore writes the freeze with its exported
    revision, so the restored decision names the same revision as its freeze; after the restore, a change of the freeze
    moves the revision forward again."""
    with migrated_db.admin() as connection:
        source = connection.execute(FREEZE_REVISIONS, (estate.org,)).fetchall()
    assert source == [(1, 1)]
    restored(target, [estate.export(), estate.export(estate.other_org)])
    with target.admin() as connection:
        assert connection.execute(FREEZE_REVISIONS, (estate.org,)).fetchall() == source
    with target.connect(target.writer_role, autocommit=True) as connection:
        connection.execute("UPDATE hub.merge_freeze SET frozen = false WHERE org_id = %s", (estate.org,))
        moved = connection.execute(FREEZE_REVISIONS, (estate.org,)).fetchall()
    assert moved == [(2, 1)]


REPO_REVISIONS = (
    "SELECT r.decision_revision, d.repo_revision FROM hub.core_repo r"
    " JOIN hub.core_pull_decision d ON d.repo_id = r.id WHERE r.org_id = %s"
)
"""The revision of the repository's row the stored decision reads and the one the decision was computed on (#2383)."""


def test_a_restore_keeps_the_repository_revision_and_a_later_change_moves_it(
    estate: Estate, migrated_db: HubDatabase, target: HubDatabase
) -> None:
    """Migration `20261223230115_core_repo_decision_revision`: the restore writes the repository with its exported
    revision, and the restored decision names the revision it was computed on; after the restore, a read error of the
    repository moves the revision forward again."""
    with migrated_db.admin() as connection:
        source = connection.execute(REPO_REVISIONS, (estate.org,)).fetchall()
    [(revision, computed_on)] = source
    assert computed_on == 1
    assert revision >= computed_on
    restored(target, [estate.export(), estate.export(estate.other_org)])
    with target.admin() as connection:
        assert connection.execute(REPO_REVISIONS, (estate.org,)).fetchall() == source
    with target.connect(target.writer_role, autocommit=True) as connection:
        connection.execute("UPDATE hub.core_repo SET read_error = 'forbidden' WHERE org_id = %s", (estate.org,))
        moved = connection.execute(REPO_REVISIONS, (estate.org,)).fetchall()
    assert moved == [(revision + 1, 1)]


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


def test_the_turns_of_the_covered_pull_requests_continue_after_the_restored_generations(
    estate: Estate, target: HubDatabase
) -> None:
    """Review 1 of #4657: `covered_pull.generation` keeps a turn of the sequence `hub.covered_turn`, which no column
    owns, so the restore left it at its start while the generations came back: a reconciliation's mark and the next
    delivery's generation stood below the restored ones, and a stale list looked newer than a restored delivery. The
    restore sets the sequence to the highest restored generation. Red before: the next turn was 1."""
    with estate.hub.pool.connection() as connection:
        connection.execute("UPDATE hub.covered_pull SET generation = 41")
    restored(target, [estate.export(), estate.export(estate.other_org)])
    with target.connect(target.owner_role, autocommit=True) as copy:
        assert copy.execute("SELECT max(generation) FROM hub.covered_pull").fetchone() == (41,)
        assert copy.execute("SELECT nextval('hub.covered_turn')").fetchone() == (42,)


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


LIST_VERSIONS = "SELECT org_id::text, topic_id::text, version FROM hub.topic_type_list ORDER BY 1, 2"
LIST_ROWS = "SELECT topic_id, org_id, version, xact FROM hub.topic_type_list ORDER BY org_id, topic_id"


@pytest.fixture
def versioned(estate: Estate) -> Estate:
    """The estate with two lists of topic types at different versions before the export: the estate's list changed in
    two more transactions (version 3) and a second topic's list stored once (version 1)."""
    [(listed,)] = estate.rows("SELECT DISTINCT topic_id::text FROM hub.topic_type WHERE org_id = %s", estate.org)
    with estate.hub.pool.connection() as connection:
        for position in (1, 2):
            with connection.transaction():
                connection.execute(
                    "UPDATE hub.topic_type SET position = %s WHERE org_id = %s AND topic_id = %s",
                    (position, estate.org, listed),
                )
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
    exported as 0, which no transaction has): the check of `PUT …/topics/{topic}/types` still refuses a caller holding
    an earlier version (the estate's topics are rows only, no topic the route knows, so the check is called itself),
    the version of the restored list is never handed out again for another list, and the list's next write counts on
    from it."""
    source = versioned.rows(LIST_VERSIONS)
    assert len({version for _org, _topic, version in source}) >= 2, source
    with target_hub.pool.connection() as connection:
        assert connection.execute(LIST_VERSIONS).fetchall() == source
        restored_rows = connection.execute(LIST_ROWS).fetchall()
    assert restored_rows == [(*row[:3], 0) for row in versioned.rows(LIST_ROWS)]
    for org, listed, version in source:
        with target_hub.pool.connection() as connection, connection.transaction():
            with pytest.raises(HubError) as refused:
                workitems_store._checked_version(connection, UUID(org), UUID(listed), version - 1)
            assert (refused.value.code, refused.value.detail) == ("version_conflict", {"expected": version})
            assert workitems_store._checked_version(connection, UUID(org), UUID(listed), version) == version
            connection.execute(
                "UPDATE hub.topic_type SET hidden_at = now() WHERE org_id = %s AND topic_id = %s", (org, listed)
            )
        with target_hub.pool.connection() as connection:
            assert connection.execute(
                "SELECT version FROM hub.topic_type_list WHERE org_id = %s AND topic_id = %s", (org, listed)
            ).fetchone() == (version + 1,)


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
