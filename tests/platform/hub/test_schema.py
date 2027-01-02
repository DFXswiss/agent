"""U-HUB-schema (R-0.2, R-2.10, R-5.3, R-11.9, R-12.2, R-14.7): the hub schema equals 02-data-model.md section 2.

The expectations are written from the specification, not from the migration, one file per table in `schema/` beside
this module (`schema_tables`): every table of section 2.1-2.9 with its exact column names and types in order. An extra
column (for example one that would hold confidential plaintext), a missing one, a project or pull-request table fails
the test. Further checks: append-only triggers on
every [AO] table, rights of section 1.4, constraints and indexes the specification names.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import psycopg
import pytest

import agent_hub.db
from tests.platform.hub import schema_tables
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.schema_tables import (
    APPEND_ONLY,
    ARCHIVED,
    CHECKS,
    CLOSED,
    DEFAULTS,
    EXPECTED,
    HANDED,
    INDEXES,
    NOT_COPIED,
    PLAINTEXT_ALLOWED,
    PRIMARY_KEYS,
    UNIQUE,
    UNLOGGED,
    WRITER,
)

MIGRATIONS = Path(agent_hub.db.__file__).parent / "migrations"


# Words that would name confidential plaintext (00-overview.md section 3) in a column; 04-crypto.md section 7 lists
# what the hub may see. `entry_text`/`header_text` hold the canonical signed structures, `statement` the session
# certificate statement, `name` only the migration name.
PLAINTEXT_WORDS = re.compile(
    r"(^|_)(title|description|prompt|answer|content|message|email|mail|url|token|password|secret|repo|branch|"
    r"body|plaintext|whiteboard_text|comment|code|params|result|filename|path)($|_)"
)


def _columns(connection: psycopg.Connection[Any]) -> dict[str, list[tuple[str, str]]]:
    rows = connection.execute(
        "SELECT table_name, column_name, data_type FROM information_schema.columns"
        " WHERE table_schema = 'hub' AND table_name NOT IN (SELECT viewname FROM pg_views WHERE schemaname = 'hub')"
        " ORDER BY table_name, ordinal_position"
    ).fetchall()
    result: dict[str, list[tuple[str, str]]] = {}
    for table, column, data_type in rows:
        result.setdefault(table, []).append((column, data_type))
    return result


def test_tables_and_columns_equal_the_specification(owner: psycopg.Connection[Any]) -> None:
    actual = _columns(owner)
    assert sorted(actual) == sorted(EXPECTED)
    for table, columns in EXPECTED.items():
        assert actual[table] == columns, table


def test_a_size_a_check_enforces_names_a_column_with_a_check(owner: psycopg.Connection[Any]) -> None:
    """KONZEPT E-111, ADR-5855: a table file that gives a CHECK as the reason of a column's largest value (`sizes`,
    `check: ...`) names a column a CHECK constraint of the migrated schema covers. The static guard
    `tests/platform/test_column_sizes.py` trusts that reason; what the CHECK says is for the review."""
    rows = owner.execute(
        "SELECT c.relname, a.attname FROM pg_constraint k"
        " JOIN pg_class c ON c.oid = k.conrelid JOIN pg_namespace n ON n.oid = c.relnamespace"
        " JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = ANY (k.conkey)"
        " WHERE n.nspname = 'hub' AND k.contype = 'c'"
    ).fetchall()
    checked = {(str(table), str(column)) for table, column in rows}
    declared = {
        (name, column)
        for name, table in schema_tables.TABLES.items()
        for column, _number, reason in table.sizes
        if reason.startswith("check: ")
    }
    assert sorted(declared - checked) == []


def test_the_one_view_reads_two_tables_of_its_columns(owner: psycopg.Connection[Any]) -> None:
    """`hub.audit_count` (migration 20261227073011_audit_count_closed): both tables have its columns and only the owner
    writes them."""
    views = owner.execute("SELECT viewname, viewowner FROM pg_views WHERE schemaname = 'hub'").fetchall()
    assert [row[0] for row in views] == ["audit_count"]
    assert views[0][1] == owner.info.user
    shown = owner.execute(
        "SELECT column_name, data_type FROM information_schema.columns"
        " WHERE table_schema = 'hub' AND table_name = 'audit_count' ORDER BY ordinal_position"
    ).fetchall()
    assert shown == EXPECTED["audit_count_open"] == EXPECTED["audit_count_closed"]


COLUMN = "column"
"""The kind `_hub_names` gives a column (a relation carries its `pg_class.relkind`)."""


def _hub_names(connection: psycopg.Connection[Any]) -> list[tuple[str, str, str | None]]:
    """Every relation of schema `hub` as `(name, relkind, indexed table)` (the table only for an index) and every
    column as `(name, COLUMN, None)`."""
    rows = connection.execute(
        "SELECT c.relname, c.relkind::text, t.relname FROM pg_class c"
        " JOIN pg_namespace n ON n.oid = c.relnamespace"
        " LEFT JOIN pg_index i ON i.indexrelid = c.oid LEFT JOIN pg_class t ON t.oid = i.indrelid"
        " WHERE n.nspname = 'hub'"
        " UNION ALL SELECT column_name, %s, NULL FROM information_schema.columns WHERE table_schema = 'hub'",
        (COLUMN,),
    ).fetchall()
    return [(str(row[0]), str(row[1]), None if row[2] is None else str(row[2])) for row in rows]


NOT_PULL_REQUEST_PREFIXES = (
    # an opaque HMAC tag of a pull request, no pull-request data (KOR-33, ADR-072 section 8; ADR-650; the link rows a
    # milestone holds, ADR-1049)
    "pr_link",
    "pr_involvement",
    "milestone_pr",
    # the tasks of such a tag and their number, stored beside the two above with the same opaque tag and nothing else of
    # the pull request (KONZEPT E-101, migration 20270102011538_pr_task_part)
    "pr_task_part",
    "pr_part_total",
    # the pull requests of the core repositories, in the clear by the owner's decision (ADR-1137 section 8, migration
    # 20261214110324_core_pulls); every other repository keeps only the opaque tag
    "core_pull",
    # the mirror of GitHub's facts of every hooked owner, written from the deliveries the hub stores in the clear since
    # the owner's decision of 2026-12-21 (E-94, ADR-1937 section 4.4; ADR-2032 S3a, migration
    # 20261222201947_github_mirror); who may read them the owner decided on 2026-12-23 (O-2), each row is bound to the
    # owner whose hook spoke for it (ADR-2032 S3b, 20261223224127_github_mirror_owner), and no route reads them before
    # the packages that serve them
    "gh_",
    # the records of a core pull request and their findings, in the clear facts of the owner's order of 2026-12-23
    # (docs/platform/pull-request-records.md, migration 20261223134000_pull_records); each names a pull request of a
    # listed core repository, their texts are sealed; `pull_record_pull` and its indexes the pull requests outside them
    # (migration 20261223213000_pull_record_pull)
    "pull_record",
    "pull_finding",
    # the notes of tasks about a pull request, `pull_note` and its indexes, beside the records above (ADR-2925,
    # migration 20261226153000_pull_note): each names a pull request the hub keeps, its text is sealed
    "pull_note",
    # who a pull request waits for, `pull_person_wait` and its indexes (ADR-1517 section 8, migration
    # 20261227120033_pull_person_wait): it names the row of `hub.core_pull` or `hub.pull_record_pull`, whose facts the
    # hub keeps in the clear, and the login only for a core repository
    "pull_person_wait",
    # a pull request a person named for an act of their own outside the kept repositories, `person_pull` and its index
    # (ADR-3819, migration 20261228191500_person_acts_any_repository): only the facts the act pins, for that person
    "person_pull",
    # the pull requests of the other repositories of a GitHub owner with an active webhook, `covered_pull` and
    # `covered_pull_shown` with their indexes, for display only and in the clear like those of the core repositories
    # (ADR-4518, migration 20261230120622_covered_pulls)
    "covered_pull",
    # when the pull requests of these and of the core repositories were open, `pull_life` and `pull_life_repo`, and the
    # counts of them over time, `pull_course` and `pull_course_line`, with their indexes: numbers, times and IDs of what
    # the hub keeps in the clear above (ADR-1516 section 17, migration 20261231104300_pull_course)
    "pull_life",
    "pull_course",
    # auto-fix of conflicts (ADR-1088 as reworked): an order names a pull request of the hub's central state of the core
    # repositories, which the owner's decision of 2026-12-14 keeps in the clear (ADR-1137, E-83)
    "pr_fix",
)
"""The prefixes of names that hold no pull-request data in the sense of ADR-072 section 8, each with its reason."""

NOT_PULL_REQUEST_NAMES = frozenset(
    {
        # the index of the to-dos a pull request left, with the records above (migration 20261223134000_pull_records)
        "task_todo_item_pull",
        # the index of the measuring runs by the pull request they ended with, of a listed core repository, whose pull
        # requests the hub keeps in the clear (ADR-1137, ADR-2852, migration 20261227030000_measuring_changes)
        "measuring_run_pull",
        # the auto-fix order's pull request, with `pr_fix` above (ADR-1088, ADR-1137, E-83); also the row of
        # `hub.pull_record_pull` a record or to-do names outside the core repositories (20261223213000_pull_record_pull)
        "pull_id",
        # the row of `hub.pull_record_pull` a to-do was done by outside the core repositories, the done counterpart of
        # `task_todo_item.pull_id` (migration 20261223213000_pull_record_pull): an ID, the clear facts are that row's
        "done_pull_id",
        # whose pull requests a rule of `hub.core_merge_rule` holds for, `all` or `admins`: an organization's setting
        # that names no pull request (ADR-1153, amendment of 2026-12-26, migration 20261227090552_core_merge_rule)
        # Also the numbers of the pull requests merged before a listed branch of a core repository turned red, in the
        # clear like `core_pull` (`hub.core_branch_red_cause`, ADR-4679, migration 20261231070500_core_branch_red)
        "pulls",
        # the count of the heads there whose pull request the hub does not know, beside those numbers: it names none
        "pulls_unnamed",
        # how many those numbers are, kept beside them: it names none (migration
        # 20270101073000_core_branch_stored_figures)
        "pulls_total",
        # the index of the acts of a person on GitHub by their pull request, of a listed core repository, whose pull
        # requests the hub keeps in the clear (ADR-1137, ADR-3726, migration 20261228123000_person_acts), or of one the
        # person named themselves (`person_pull` above)
        "person_act_pull",
        # the pull request a merge release was given to, in `hub.core_pull_merge_release`: GitHub's node ID as
        # `hub.core_pull` keeps it in the clear (ADR-1137, ADR-1153, migration 20270101234500_merge_release_identity)
        "pull_node_id",
    }
)
"""The exact names that hold no pull-request data in the sense of ADR-072 section 8, each with its reason."""


def _names_pull_request(name: str) -> bool:
    """The name of a relation, index or column says it holds pull-request data (ADR-072 section 8), but for the
    exceptions of `NOT_PULL_REQUEST_PREFIXES` and `NOT_PULL_REQUEST_NAMES`. An index has an exception only for the pull
    requests of a listed core repository, which the hub keeps in the clear (ADR-1137). `audit_pr_outcome` on `hub.audit`
    (#1327) has none: it is built as `audit_link_outcome` and dropped by migration
    `20261215201500_audit_link_outcome`."""
    if name in NOT_PULL_REQUEST_NAMES or name.startswith(NOT_PULL_REQUEST_PREFIXES):
        return False
    return re.search(r"(^|_)(pr|pull|pulls|pull_request)(_|$)", name) is not None


def test_no_project_level_and_no_pull_request_table(owner: psycopg.Connection[Any]) -> None:
    for name, kind, table in _hub_names(owner):
        assert "project" not in name
        assert not _names_pull_request(name), (name, kind, table)


def test_the_index_of_pull_request_outcomes_is_named_by_the_rule(owner: psycopg.Connection[Any]) -> None:
    """The index of the audit rows `pr.outcome` is `audit_link_outcome` on `hub.audit`, and `audit_pr_outcome` is gone
    (migration `20261215201500_audit_link_outcome`), so the rule keeps no exception for it: that name is refused as an
    index, also on `hub.audit`, as a table or as a column, like any other `audit_pr_` name; and a real index, table and
    column of such a name are found by the schema check."""
    names = _hub_names(owner)
    assert ("audit_link_outcome", "i", "audit") in names
    assert [entry for entry in names if entry[0] == "audit_pr_outcome"] == []
    assert not _names_pull_request("audit_link_outcome")
    for refused in ("audit_pr_outcome", "audit_pr_other", "audit_pr_number"):
        assert _names_pull_request(refused), refused
    with owner.transaction(force_rollback=True):
        owner.execute("CREATE TABLE hub.audit_pr_probe (audit_pr_note integer)")
        owner.execute("CREATE INDEX audit_pr_outcome ON hub.audit (task_id, target_id) WHERE action = 'pr.outcome'")
        found = [entry for entry in _hub_names(owner) if _names_pull_request(entry[0])]
    assert ("audit_pr_probe", "r", None) in found
    assert ("audit_pr_note", COLUMN, None) in found
    assert ("audit_pr_outcome", "i", "audit") in found


def test_no_column_names_confidential_plaintext(owner: psycopg.Connection[Any]) -> None:
    for table, columns in _columns(owner).items():
        for column, _type in columns:
            if (table, column) in PLAINTEXT_ALLOWED:
                continue
            assert PLAINTEXT_WORDS.search(column) is None, (table, column)


def test_the_audit_guards_its_rows_with_its_own_function(owner: psycopg.Connection[Any]) -> None:
    """ADR-063 section 6 (migration 20261215135608_audit_anchor): the row trigger of `hub.audit` runs
    `hub.refuse_audit_change()`, enabled always; every other trigger that guards an append-only table - also the
    TRUNCATE trigger of `hub.audit` - runs `hub.refuse_change()`, and that function has no branch for the audit, so a
    migration that replaces it (for example for `hub.event`) neither drops nor needs the audit's branch."""
    guards = owner.execute(
        "SELECT c.relname, t.tgname, t.tgenabled, p.proname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid"
        " JOIN pg_namespace n ON n.oid = c.relnamespace JOIN pg_proc p ON p.oid = t.tgfoid"
        " WHERE n.nspname = 'hub' AND NOT t.tgisinternal"
        " AND p.proname IN ('refuse_change', 'refuse_audit_change') ORDER BY 1, 2"
    ).fetchall()
    assert ("audit", "audit_no_change", "A", "refuse_audit_change") in guards
    assert ("audit", "audit_no_truncate", "A", "refuse_change") in guards
    others = [guard for guard in guards if guard[:2] != ("audit", "audit_no_change")]
    assert {table for table, *_ in others} >= set(APPEND_ONLY)
    assert {(function, enabled) for _table, _name, enabled, function in others} == {("refuse_change", "A")}
    source = owner.execute(
        "SELECT p.prosrc FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace"
        " WHERE n.nspname = 'hub' AND p.proname = 'refuse_change'"
    ).fetchone()
    assert source is not None
    assert "audit" not in source[0]
    assert "OLD.kind IN ('session.terminal', 'browser.action')" in source[0]  # the event branch of 0051_storage_bounds
    migration = MIGRATIONS / "20261215135608_audit_anchor.sql"
    defines = re.compile(r"CREATE\s+(OR\s+REPLACE\s+)?FUNCTION\s+hub\.refuse_change\b", re.IGNORECASE)
    assert defines.search(migration.read_text(encoding="utf-8")) is None


def test_only_the_hub_schema_and_the_trigger_functions_exist(owner: psycopg.Connection[Any]) -> None:
    schemas = owner.execute(
        "SELECT nspname FROM pg_namespace WHERE nspname NOT LIKE 'pg\\_%' AND nspname NOT IN"
        " ('information_schema', 'public')"
    ).fetchall()
    assert schemas == [("hub",)]
    functions = owner.execute(
        "SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'hub'"
        " ORDER BY p.proname"
    ).fetchall()
    # the append-only guard, the numbering triggers of the main agents (KOR-52, migration 0037) and the status rule of
    # the ticket fields (KOR-77, migration 0044), and the one way terminal output leaves the event table (HOT-37,
    # migration 0051), prepared the same for the browser's pictures (HOT-37, migration 0051), and the guard of the kept
    # presence rows, also against the previous hub code (migration 0095_device_presence_kept), the guard of a
    # session's model binding (ADR-791, migration 0101_session_model_binding), and what keeps the rows the hub deletes
    # or overwrites (rule E-66, migrations 20261210092540_row_history and 20261210092541_removed_archives), the
    # subject of the one hold of a send, also for an insert of the previous hub code (ADR-904 stages S2a and S2b,
    # migration 20261212090949_hold_subjects), and the guard that keeps a retired device retired (ADR-1006, migration
    # 20261212091414_device_retirement), and the hierarchy and keys of tasks (ADR-906 section 2, migration
    # 20261212172315_issue_types: the level of a type, the guard of a tree, the topic of a sub-task, the next key), and
    # the claim of a core pull request by its links (ADR-1137 section 7, migration 20261214231556_core_pull_claimed),
    # and the time of a core pull request's newest change (ADR-1316 P5, migration 20261215213012_core_pull_facts)
    assert functions == sorted(
        [
            ("audit_piece_window_kept",),  # ADR-063 section 1, amendment of 2026-12-25: a window only gains pieces
            # V54, migration 20261226113000_audit_counts: the step of the audit's kept counts
            ("audit_count_close",),  # migration 20261227073011_audit_count_closed: moves the days that are over
            ("audit_count_fold",),
            ("audit_read_wait_kept",),  # ADR-063 section 3 amendment of 2026-12-18: only the chain place, once
            # the task of a check of the hub's own queue (migration 20270101185500_ci_placement_task)
            ("ci_placement_task",),
            # the stored community figures of each reader (ADR-4749, migration 20270101140428_community_reader)
            ("community_person",),
            ("community_reader_member",),
            ("community_reader_posted",),
            ("community_reader_removed",),
            # how many pull requests are in question for a red branch and how many checks are red on it (KONZEPT E-101,
            # migration 20270101073000_core_branch_stored_figures)
            ("core_branch_red_cause_pulls_total",),
            ("core_branch_red_checks_total",),
            # the writes of the heads of a branch back to its creation (ADR-695 addendum of 2026-12-29, migration
            # 20261229120000_owner_head_writes)
            # the current line of a default branch (migration 20261229214500_core_default_head_confirmed)
            ("core_default_line",),
            # a row in doubt the hub of before writes ends the answer of the default branch's ancestry (migration
            # 20261230100000_core_default_ancestry)
            ("core_default_doubted",),
            # from when an answer of the default branch's ancestry counts (migration
            # 20261230100000_core_default_ancestry)
            ("core_default_since",),
            ("core_head_chain",),
            ("core_pull_changed",),
            ("core_pull_changed_by",),
            ("core_pull_claimed",),
            ("core_pull_claimed_now",),
            # how many blockers a stored decision holds (KONZEPT E-101, migration
            # 20261229125830_decision_blockers_total)
            ("core_pull_decision_blockers_total",),
            # what holds a pull request's merge, as the pages show it (KONZEPT E-101, migration
            # 20261231145500_core_pull_merge_state)
            ("core_pull_merge_state",),
            # the stored size of an overview setting (KONZEPT E-101, migration 20261231082400_pull_overview_size)
            ("core_pull_overview_size",),
            # the stored entries of an overview setting no pass has settled yet (KONZEPT E-101, migration
            # 20270101235000_pull_overview_unsettled)
            ("core_pull_overview_unsettled",),
            # the stored responsible task (ADR-1191 V47, migration 20261222190503_core_pull_responsible_task)
            ("core_pull_responsible_now",),
            ("core_pull_title_lock",),
            ("core_pull_title_task",),
            # the revision of the columns of a core repository the stored decision reads (#2383, migration
            # 20261223230115_core_repo_decision_revision)
            ("core_repo_decision_revision",),
            # the mirror of a subscription an organization owns (ADR-1882 amendment of 2026-12-27, migration
            # 20261227160000_subscription_org_use)
            ("credential_org_use",),
            # the differences of the computed costs and the sum of whole numbers (ADR-1010 section 4a, migration
            # 20261226115850_cost_day)
            ("cost_day_delta",),
            ("sum_bigint",),
            # the packed steps of a course: the newer sample per step wins, and what a write changes (ADR-3046,
            # migration 20261226203500_subscription_course)
            ("course_changes",),
            ("course_merge",),
            # a subscription record holds its sealed address (ADR-1892 section 6e, migration
            # 20261227164000_subscription_owner_address)
            ("credential_address",),
            # the digest of a record's stored bytes (ADR-1963, migration 20261222135549_credential_digest)
            ("credential_digest",),
            # every write of a person's primary github record ends the proof of their account, and no write of the
            # account stores the proof of before (ADR-3819, migration 20261228231500_person_proof_record)
            ("credential_ends_proof",),
            ("github_account_proof",),
            # a deleted record ends its pending transfer items (ADR-1882 amendment, migration
            # 20261223172212_subscription_transfer_item_further)
            ("credential_ends_transfer_items",),
            # #3290, migration 20261227164500_credit_account_refilled: when a change by hand filled up used up credit
            ("credit_account_refilled",),
            # how many people a deploy target asks (KONZEPT E-101, migration 20261228124942_deploy_target_ask_total)
            ("deploy_target_ask_total",),
            # how many conditions an act passed over and a release offer holds (KONZEPT E-101, migration
            # 20261229050500_condition_totals)
            ("person_act_passed_over_total",),
            ("release_own_conditions_total",),
            # the gesture of a release approval, also one the previous hub code inserts (follow-up of #4452, migration
            # 20261230080000_release_gesture)
            ("release_gesture_kept",),
            ("release_gesture_r",),
            # one valid release text rolls a merge out, also when the previous hub code writes it (follow-up of
            # #4464, migration 20261230215000_release_request_one_rollout)
            ("release_request_one_rollout",),
            # a rollout writes no second record of a merge, also when the previous hub code writes it (follow-up of
            # #4464, migration 20261230215100_merge_request_one_rollout_record)
            ("merge_request_one_rollout_record",),
            ("device_presence_kept",),
            # a write of the previous hub code keeps a login request's binding (Review 2 of #2401, migration
            # 20261224012514_request_binding_kept)
            ("device_request_binding_kept",),
            ("device_retired_final",),
            ("direct_message_kept",),  # ADR-1050: only the read time changes, once (E-66)
            # the free percentages of the fleet's stored steps (E-101, migration 20261228174450_fleet_step_free)
            ("fleet_device_step_free",),
            ("fleet_platform_step_free",),
            # the held requests and the newest hour of the GitHub identities (ADR-1914, migration
            # 20261227150750_github_quota_shares)
            ("github_quota_kept",),
            # the history of updated credential records, once per statement (ADR-1191, migration
            # 20261227125214_credential_update_history)
            ("keep_credential_updates",),
            ("keep_in_place",),
            ("keep_row",),
            # a kept firing period never ends before it begins (ADR-4754, migration 20270101172500_alert_period_end)
            ("row_history_alert_end",),
            # which stored totals a change moves (KONZEPT E-101, migration 20261229204500_list_totals)
            ("list_total_mark",),
            ("list_total_mark_member",),
            # which totals of the releases a change moves (KONZEPT E-101, migration 20270101203000_release_total)
            ("release_total_mark",),
            # which numbers of the organizations of a person a change moves (KONZEPT E-101, migration
            # 20270102011540_attention_org_total)
            ("attention_org_mark",),
            # the tasks that took part in a pull request and their number (KONZEPT E-101, migration
            # 20270102011538_pr_task_part)
            ("pr_task_part_keep",),
            # the revision of a freeze, moved by every change (ADR-2363 point 5, migration
            # 20261223215905_merge_freeze_revision)
            ("merge_freeze_revision",),
            # the links of the open merge obligations (ADR-1191, migration 20261226171500_merge_obligation_open)
            ("merge_obligation_open",),
            # the kept state of a pull request of a milestone (ADR-1049 section 3, migration
            # 20261226105659_milestone_pr_state)
            ("milestone_pr_state",),
            ("milestone_pr_state_kept",),
            ("milestone_pr_state_new",),
            ("nonce_owner",),
            # V54, migration 20261226160742_operation_counts: the operations' delta rows and their fold
            ("operation_count_delta",),
            ("operation_count_fold",),
            # a confirmation names the login it ends (ADR-538 section 7, migration 20261229090300_renewal_proof)
            ("renewal_handover_proof",),
            # a new copy of a renewal opened again is marked (migration 20261229123000_renewal_reopened), and none
            # of one that ended is stored (migration 20261229133000_renewal_reopened_at)
            ("renewal_handover_reopened",),
            # the end of a renewal ends the copies stored beside it (migration 20261229170000_renewal_settled)
            ("renewal_handover_settled",),
            ("request_nonce_owner",),
            # the core pull request of a link's auto-merge setting (ADR-695 section 1 amendment of 2026-12-22,
            # migration 20261222193551_pr_link_auto_merge_pull)
            ("pr_link_auto_merge_pull",),
            ("pr_link_state_new",),  # PULLS-LINK-STATES, migration 20261229143000_pr_link_state: the row of a new link
            ("prune_audit_reads",),
            ("prune_browser",),
            ("prune_terminal",),
            # the owner's rule of 2026-12-15 on stored event contents and the one way they leave the event table
            # (migration 20261215135002_event_contents_cleanup)
            ("event_contents_2026_12",),
            ("prune_event_contents",),
            # what bounds the archive of removed chunks and the hook and read records, and the one way out of each
            # (ADR-3022, migration 20261226200100_bounded_retention)
            ("context_archive_expired",),
            ("event_expired",),
            ("prune_context_archive",),
            ("prune_expired_events",),
            # what a read said of a head goes with that head (ADR-4405, migration
            # 20261229161742_pull_record_pull_head_read)
            ("pull_record_pull_left",),
            # the head and time of the hub's newest read that showed one (the same migration)
            ("pull_record_pull_observed",),
            # a registration of the hub before it is compared with the true time of the newest one (the same migration)
            ("pull_record_pull_registered",),
            # the hold the page shows, in the write that changes it (migration 20261231183000_pull_record_pull_hold)
            ("pull_record_pull_shown",),
            ("refuse_audit_change",),
            ("refuse_change",),
            ("session_active_at",),  # V57, migration 20261222182519_session_active_order: the order key of a session
            ("session_agent_path",),
            ("session_binding_fixed",),
            # V54, migration 20261226123000_session_figures: the figures per session, their delta rows and their fold
            ("session_figure_charge",),
            ("session_figure_fold",),
            ("session_figure_operation",),
            ("session_figure_session",),
            ("session_figure_usage",),
            # the device of a child's parent on the child's row (ADR-1191, migration
            # 20261224133000_session_parent_device_kept): written into the children on a move, read from the parent
            ("session_children_device",),
            ("session_combination_fixed",),  # ADR-1882, migration 20261221084416_session_combination
            # V57, migration 20261222182519_session_active_order: the open sessions' delta rows and their fold
            ("session_open_delta",),
            ("session_open_fold",),
            ("session_parent_device",),
            ("session_transition_active_at",),  # V57, the same migration: the order key moved by a new transition
            # the current address of a subscription per organization (ADR-1892 section 6c, migration
            # 20261224090137_subscription_address_head)
            ("subscription_address_head",),
            ("task_figure_task",),  # ADR-477, migration 20261229023000_task_figures: the kept figures of a new task
            # the token use of a subscription per hour (ADR-103 section 6, migration
            # 20261225031248_subscription_usage_hour)
            ("subscription_usage_hour",),
            # what is added to an hour in the day sums (ADR-2880, migration 20261226115432_usage_day)
            ("subscription_usage_late",),
            ("token_usage_late",),
            # the completion order of a record's done moves (ADR-1882 amendment, migration
            # 20261223200001_transfer_login_replay_order)
            ("subscription_transfer_item_done_seq",),
            # the mark of a transfer item of a further subscription (ADR-1882 amendment, migration
            # 20261223172212_subscription_transfer_item_further; of either program since
            # 20261224093007_org_program_subscriptions, with the program since 20261224204425_transfer_item_program)
            ("subscription_transfer_item_further",),
            # no move of a login while its former owner has an open login request (Review 2 of #2325, migration
            # 20261223200001_transfer_login_replay_order; bound or not since 20261223233051_transfer_login_open_any)
            ("subscription_transfer_item_login_open",),
            ("task_combination_fixed",),  # ADR-1027, migration 20261212110500_agent_combinations
            # the program of a combination kept in the row of its task (KONZEPT E-101, migration
            # 20261231053644_task_agent_program)
            ("task_combination_program",),
            # the marks of the kept task counts (ADR-108 section 1b, migration 20261223094944_task_counts_kept)
            ("task_attention_count_mark",),
            ("task_attention_count_unmark",),
            ("task_count_mark",),
            # a write of the kept counts' state by other code than this release's job (ADR-108 section 1b part 2,
            # Review 2 of #2239, migration 20261223162335_task_counts_by)
            ("task_count_writer",),
            ("task_key_assign",),
            ("task_level",),
            # the workgroup of a mode, set from its task (ADR-1191, migration 20261227070500_task_mode_wg)
            ("task_mode_wg",),
            ("task_number",),
            # the rank and the boards (ADR-906 section 3, migration 20261214072649_boards: the head of a value, the
            # value of a head, the rank of every insert from its organization's source, the status a task stands in on
            # a board)
            ("rank_head",),
            ("rank_value",),
            ("task_rank_assign",),
            ("board_status_key",),
            ("task_status",),
            ("task_subtask_topic",),
            ("task_tree",),
            # a person's write of a follow is a person's, also the previous hub code's (WM-14, migration
            # 20261222223457_task_follow_requester)
            ("task_follow_requester_kind",),
            ("task_reopen_sprint",),  # ADR-906 section 4, migration 20261216091619_sprints: a reopened task leaves
            ("task_tree_sprint",),  # ADR-906 section 4, migration 20261216091619_sprints: a task's sprint kept valid
            ("task_workflow_status",),
            # ADR-906 section 2, migration 20261223132236_topic_type_list_version: a list's version counted once per
            # transaction that wrote it, also by the previous hub code
            ("topic_type_list_version",),
            ("vault_send_subject",),
            # what the hub derives from a VM's switch status (KONZEPT E-101, migration 20261229181000_vm_upgrade_shown)
            ("vm_upgrade_shown",),
            # what the merge constraints of a workgroup are worth now (KONZEPT E-101, migration
            # 20261231214800_merge_constraints_state): moved by a settings event and by a publication or a dispute
            ("wg_merge_constraints_state_event",),
            ("wg_merge_constraints_state_kept",),
            # the note of an archive by a writer that records no move (migration 20261223205700_topic_move: the
            # trigger `workflow_status_archive_noted`)
            ("workflow_status_archive_noted",),
            ("work_log_kept",),  # ADR-906 section 9, migration 20261214072516_work_logs: a log is only voided
            ("work_log_spent",),  # ADR-1191, migration 20261222131500_task_spent_seconds: the time spent on the task
            # ADR-097, migration 20261229040702_work_start_refusals: the workgroup of a VM start from its session
            ("work_start_wg",),
            # one key over both tables of the workflow requests (ADR-3800, migration
            # 20261228190500_workflow_run_outside)
            ("workflow_run_key",),
            *((f"{table}_removed",) for table in ARCHIVED if table not in NOT_COPIED),
        ]
    )


def test_only_the_live_state_of_the_browser_is_unlogged(owner: psycopg.Connection[Any]) -> None:
    rows = owner.execute(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'hub' AND c.relkind = 'r' AND c.relpersistence = 'u' ORDER BY c.relname"
    ).fetchall()
    assert tuple(row[0] for row in rows) == tuple(sorted(UNLOGGED))


@pytest.mark.parametrize(("table", "key"), sorted(PRIMARY_KEYS.items()))
def test_composite_primary_keys(owner: psycopg.Connection[Any], table: str, key: tuple[str, ...]) -> None:
    """The key's own columns; the ones a covering key only carries (`INCLUDE`) are named by its index definition."""
    rows = owner.execute(
        "SELECT a.attname FROM pg_index i CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, ordinality)"
        " JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.attnum"
        " WHERE i.indrelid = %s::regclass AND i.indisprimary AND k.ordinality <= i.indnkeyatts ORDER BY k.ordinality",
        (f"hub.{table}",),
    ).fetchall()
    assert tuple(row[0] for row in rows) == key


def test_every_other_table_has_a_single_column_primary_key(owner: psycopg.Connection[Any]) -> None:
    rows = owner.execute(
        "SELECT c.relname, i.indnkeyatts FROM pg_index i JOIN pg_class c ON c.oid = i.indrelid"
        " JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'hub' AND i.indisprimary"
    ).fetchall()
    primary = dict(rows)
    assert sorted(primary) == sorted(EXPECTED)
    for table, count in primary.items():
        assert count == len(PRIMARY_KEYS.get(table, ("one",))), table


@pytest.mark.parametrize(
    ("table", "columns"),
    UNIQUE,
)
def test_unique_constraints(owner: psycopg.Connection[Any], table: str, columns: str) -> None:
    rows = owner.execute(
        "SELECT pg_get_indexdef(indexrelid) FROM pg_index WHERE indrelid = %s::regclass AND indisunique",
        (f"hub.{table}",),
    ).fetchall()
    assert any(f"({columns})" in row[0] for row in rows), rows


def test_partial_unique(owner: psycopg.Connection[Any]) -> None:
    """One user per claimed bot (migration 0099_telegram_bot, ADR-706 section 2): `bot_id` is unique among the claimed
    rows not removed only (a removed row is never claimed: `telegram_bot_use_removed_unclaimed`)."""
    rows = owner.execute(
        "SELECT pg_get_indexdef(indexrelid) FROM pg_index WHERE indrelid = 'hub.telegram_bot_use'::regclass"
        " AND indisunique AND indexrelid = 'hub.telegram_bot_use_bot_id_key'::regclass"
    ).fetchall()
    assert [row[0].split(" USING btree ")[1] for row in rows] == ["(bot_id) WHERE (claimed AND (removed_at IS NULL))"]


@pytest.mark.parametrize(
    ("table", "definition"),
    INDEXES,
)
def test_named_indexes(owner: psycopg.Connection[Any], table: str, definition: str) -> None:
    rows = owner.execute(
        "SELECT pg_get_indexdef(indexrelid) FROM pg_index WHERE indrelid = %s::regclass", (f"hub.{table}",)
    ).fetchall()
    assert any(row[0].endswith(definition) for row in rows), rows


def _check_values(connection: psycopg.Connection[Any], table: str, column: str) -> str:
    rows = connection.execute(
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid = %s::regclass AND contype = 'c'",
        (f"hub.{table}",),
    ).fetchall()
    found = [row[0] for row in rows if re.search(rf"\b{column}\b", row[0])]
    assert found, (table, column)
    return " ".join(found)


@pytest.mark.parametrize(
    ("table", "name", "definition"),
    CHECKS,
)
def test_named_checks(owner: psycopg.Connection[Any], table: str, name: str, definition: str) -> None:
    rows = owner.execute(
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid = %s::regclass AND conname = %s",
        (f"hub.{table}", name),
    ).fetchall()
    assert rows == [(definition,)]


@pytest.mark.parametrize(
    ("table", "column", "values"),
    CLOSED,
)
def test_closed_value_lists(owner: psycopg.Connection[Any], table: str, column: str, values: list[str]) -> None:
    definition = _check_values(owner, table, column)
    listed = re.findall(r"'([^']*)'::text", definition)
    assert set(values) <= set(listed)
    # no other value is allowed; the task's closed ⇔ completed rule names one value of each column (ADR-107), and what
    # ties a carried review's facts to their kind names that kind (ADR-2930; the column's own check is in `CHECKS`)
    tied = {"closed", "completed"} if table == "task" else set()
    if (table, column) == ("pull_record", "carried_proof"):
        tied = {"carried_review"}
    if (table, column) == (
        "person_act",
        "role",
    ):  # only a rollout has no account and no role, a re-run may have none (ADR-3726, ADR-3819)
        tied = {"rollout", "rerun"}
    if (table, column) == ("person_pull", "state"):  # the facts belong to a read that brought them (ADR-3819)
        tied = {"read"}
    if (table, column) == ("core_pull_open_slot", "state"):  # the state of its figures by age follows it (ADR-1516)
        tied = {"absent"}
    if (table, column) == ("core_pull_person_figure", "name"):  # a figure of everybody names no person (ADR-1516)
        tied = {""}
    assert set(listed) - set(values) <= {"session.state"} | tied


def test_context_reasons_equal_the_contract(owner: psycopg.Connection[Any], repo_root: Any) -> None:
    """The reasons of a session's continuation (KOR-33) are the closed lists of the contracts: a fallback names a
    fallback reason, a restore at most what was missing of the workspace."""
    definitions = json.loads((repo_root / "contracts/common.json").read_text())["$defs"]
    reasons = definitions["context_reason"]["enum"]
    fallback = definitions["context_fallback_reason"]["enum"]
    restored = ["workspace_partial", "workspace_omitted", "golden_switch", "workspace_from_git", "workspace_unsaved"]
    assert reasons == [*fallback, *restored]
    listed = re.findall(r"'([^']*)'::text", _check_values(owner, "session", "context_reason"))
    assert set(listed) == {*reasons, "fallback", "restored"}


def test_session_states_equal_the_contract(owner: psycopg.Connection[Any], repo_root: Any) -> None:
    states = json.loads((repo_root / "contracts/enums/session-states.json").read_text())["states"]
    for table in ("session", "session_transition"):
        listed = re.findall(r"'([^']*)'::text", _check_values(owner, table, "state"))
        assert sorted(listed) == sorted(states)


@pytest.mark.parametrize(
    ("table", "column", "default"),
    DEFAULTS,
)
def test_defaults(owner: psycopg.Connection[Any], table: str, column: str, default: str) -> None:
    row = owner.execute(
        "SELECT column_default FROM information_schema.columns WHERE table_schema = 'hub' AND table_name = %s"
        " AND column_name = %s",
        (table, column),
    ).fetchone()
    assert row == (default,)


# --- rights (section 1.4) ------------------------------------------------------------------------------------------

PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")


def _privileges(connection: psycopg.Connection[Any], role: str, table: str) -> set[str]:
    return {
        privilege
        for privilege in PRIVILEGES
        if connection.execute("SELECT has_table_privilege(%s, %s, %s)", (role, f"hub.{table}", privilege)).fetchone()
        == (True,)
    }


def test_writer_rights(migrated_db: HubDatabase, owner: psycopg.Connection[Any]) -> None:
    """Section 1.4: the writer role holds exactly the rights the table's file names (`writer` of
    `schema_tables`; an archive `<table>_removed` is written by its trigger only, so the writer may only read it). Why
    a table holds fewer rights than all four is in its file's notes and, for the groups of tables, below."""
    # SELECT:
    # the keep tables are written by their triggers only (rule E-66): the hub code cannot forge a row; the
    # placeholders of removed event contents only by `hub.prune_event_contents` (owner's decision of
    # 2026-12-15, migration 20261215135002_event_contents_cleanup)
    # SELECT, INSERT, UPDATE:
    # (and the organization's role models, overwritten by an admin's next change, ADR-1012)
    # a cursor the audit job moves (ADR-063), the task numbers, never reused (KOR-52), the counts of the
    # pruned terminal output (HOT-37), the mirror of a Telegram bot, marked `removed_at` (E-66,
    # 0099_telegram_bot), the instructions and runs of jobs of a child on another device (ADR-631 section 7,
    # E-66: the hub does not delete), the record of the log queries and the releases for production logs,
    # switched off by `enabled` (ADR-775, rule E-66), and the records of auto-merge, overwritten by their next
    # change (ADR-695; a link's rows go with the link), the notices of monitors to their owner's hosted
    # orchestrator, delivered once (ADR-940 section 7, E-66), the computed costs per hour and those of VMs no
    # session held, which an update only adds to (ADR-1010 section 4, ADR-1085 D15), the combination of a
    # task (its trigger refuses a change), the default of a workgroup, overwritten by an admin (ADR-1027), the
    # laptop bridge's switch, releases and requests (ADR-904 stage S4a), the GitHub budgets and webhook words
    # the executors report, replaced by the next report or only added up (ADR-1051,
    # 20261212160512_github_budgets), the direct messages, whose read time is set once (ADR-1050), the
    # purchased and other credit of an org, which every settle updates, a referrer's day rows, which only add
    # until they are booked (ADR-1104), the bookings of a dedicated Mac with their holders, ended once
    # (ADR-1106), and the claims of review comments, released once (ADR-1145): never removed
    # SELECT, INSERT:
    # the market prices (ADR-477 section 7) are append-only for the writer by its grant alone: no refuse-change
    # trigger, since a restore replaces the seeded rows (`agent_hub.backup.restore.insert`); so is the log of
    # the decisions of a session's model access (E-66; ADR-818 section 8, migration
    # 20261210100509_access_decisions)
    # SELECT, INSERT:
    # the timeline of an ended job is inserted once and kept (E-66, JOB-TIMELINE, 20261210090918_cpu_health)
    # SELECT, INSERT:
    # the combination of a review child is written once and its trigger refuses a change (E-66, ADR-1882,
    # migration 20261221084416_session_combination; the snapshots of the open pull requests are `APPEND_ONLY`);
    # the intents of the shadow of the hub's pull request orchestration, recorded once per key and never
    # changed (E-66; ADR-1661, migration 20261218175158_pr_flow_intent);
    # a verified GitHub delivery, append-only by its grant (E-66, ADR-798 A1.1, 0100_github_webhooks); a
    # mention is stored once and kept, append-only by its grant (E-66; ADR-906 section 9, migration
    # 20261211180947_work_watchers); a due day the job reached likewise (20261216091853_work_dates)
    # SELECT, INSERT, UPDATE:
    # a hook is retired, never deleted; the daily counters and each hook's kept figures only grow (E-66, ADR-798 A1.2,
    # V-PR2114 of docs/platform/hub-call-inventory.md)
    # SELECT, INSERT, UPDATE:
    # a board and a column are archived, a status leaves a column by an ended row (E-66; ADR-906 section 3,
    # migration 20261214072649_boards);
    # the stages of a merged core pull request are overwritten by the next check, every version kept by
    # hub.keep_row() (E-66; TASK-GLANCE, migration 20261214173809_core_pull_stages);
    # the current rows of the core repositories' pull requests are overwritten, every version kept by
    # hub.keep_row(), an unlisted repository or branch is marked (E-66; ADR-1137 section 4, migration
    # 20261214110324_core_pulls); an ignored core pull request is ended by a mark (migration
    # 20261214222314_core_pull_ignore); the list of the open pull request overview is overwritten by an
    # admin's change, every version kept by hub.keep_row() (ADR-1516, migration 20261217195912_pull_overview); a rule
    # of when the hub merges likewise, `both` being the stored form of its default (ADR-1153, amendment of 2026-12-26,
    # migration 20261227090552_core_merge_rule);
    # a handed-over renewal is kept, its confirmation is set once (E-66; ADR-538 section 6, migration
    # 20261211140635_renewal_handover); a handed-over minted token alike (migration
    # 20261215193222_minted_handover);
    # a watch is ended, never deleted (E-66; ADR-906 section 9, migration 20261211180947_work_watchers);
    # an own issue type is archived, a type a topic offers is hidden, a key is ended and a topic's counter only
    # grows - never deleted (E-66; ADR-906 section 2, migration 20261212172315_issue_types); the follow of a
    # parent's sub-tasks is overwritten by the next move and its end, every version kept by hub.keep_row()
    # (E-66; inventory V39, migration 20261222125420_task_follow); the move of a topic's tasks likewise by the
    # next change, the job's steps and a retry (E-66; inventory V-PR2190-b, migration 20261223205700_topic_move);
    # workflows, statuses, transitions and resolutions are archived and a topic's workflow is replaced, never
    # deleted (E-66; ADR-906 section 1, migration 20261211180655_workflows);
    # a pin is ended, never deleted (E-66; ADR-715, migration 0096_task_pins); the current access order of a
    # session is replaced by its newest one, never deleted (ADR-818, migration 20261210100509_access_decisions);
    # a hold by urgency is ended by a mark, never deleted (ADR-1148, migration 20261214121724_urgency_hold),
    # and the figure kept for it is overwritten by a newer one (migration 20261215092422_urgency_figure);
    # a vault item is revoked by a mark, never deleted (ADR-904 S1a, migration 20261210225037_vault_items); a
    # held telegram.send is decided once, never deleted (ADR-904 S2b, migration 20261211193612_vault_telegram);
    # a mailbox's writing settings are replaced, never deleted (ADR-904 S2a, migration
    # 20261211171931_mailbox_write); a held mail.send is a row of vault_send (migration
    # 20261212090949_hold_subjects); a watched repository is removed by a mark, an older version of a pull
    # request or a snapshot is marked superseded (ADR-1035, migration 20261212121117_repo_overview); a
    # monitor, its runs, hits and wakes are kept when the mode goes off, its check versions and tellings are
    # append-only (E-66; ADR-940, migration 20261211141501_monitor)
    # SELECT, INSERT:
    # every certificate is kept, a newer one is a new row: none is changed or deleted (E-66; ADR-538,
    # migration 20261210111730_central_executor); the same for the boot keys and grants of the central model
    # relay (section 3a, migration 20261212130513_relay_grants), every version of a central secret (section
    # 5, migration 20261212130514_central_secrets), the routes and the record of the transfer relay
    # (section 4b, migration 20261216020141_central_transfer), the archive channel addresses (section 4b,
    # migration 20261216122457_central_channel) and the states of the central image builds and the reads of
    # their branches (section 4c, migration 20261216134418_central_builds)
    # SELECT, INSERT, DELETE:
    # a link is created or deleted, never changed (ADR-455 section 4, migration 0082_task_links)
    # SELECT, INSERT, UPDATE:
    # a handed CI check is kept after it ended (KONZEPT E-66, migration 0105_handed_runs); the stored
    # verification of the audit chain is only moved by the job's steps, never deleted (ADR-1191, migration
    # 20261215151724_audit_verify); a read's first row that waited for its place in the chain is kept, its
    # chained_seq set once (ADR-063 section 3 amendment of 2026-12-18, migration 20261218173012_audit_read_wait)
    # - so is a window of accepted pieces, which only gains positions until its audit row is written (ADR-063 section 1,
    # amendment of 2026-12-25, migration 20261225101500_audit_piece_window) -
    # - the relay's position in the stored GitHub deliveries is only moved forward, never deleted
    # (ADR-1937 section 4.5, migration 20261221213000_github_delivery_raw) - and the totals of an
    # organization's accounts and access are replaced by the job's steps, never deleted (ADR-1811, migration
    # 20261219165512_org_access_totals), as is the place of the round of the job workflows.moves over every topic
    # (inventory V-PR2190-b, migration 20261223205700_topic_move)
    # the migrations' own record carries no flag: the writer reads it, nothing else
    assert WRITER["schema_version"] == {"SELECT"}
    for table in EXPECTED:
        assert _privileges(owner, migrated_db.writer_role, table) == WRITER[table], table


@pytest.mark.parametrize(
    ("table", "column"),
    HANDED,
)
def test_handed_rows_never_go_with_a_device_or_session(owner: psycopg.Connection[Any], table: str, column: str) -> None:
    """0105_handed_runs (KONZEPT E-66): no delete of a device or session takes a handed run or check along."""
    row = owner.execute(
        "SELECT c.confdeltype FROM pg_constraint c JOIN pg_attribute a ON a.attrelid = c.conrelid"
        " AND a.attnum = ANY(c.conkey) WHERE c.conrelid = %s::regclass AND c.contype = 'f' AND a.attname = %s",
        (f"hub.{table}", column),
    ).fetchone()
    assert row == ("r",)


def test_public_has_no_rights(migrated_db: HubDatabase, owner: psycopg.Connection[Any]) -> None:
    acls = owner.execute(
        "SELECT c.relname, c.relacl::text FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
        " WHERE n.nspname = 'hub' AND c.relkind = 'r'"
    ).fetchall()
    for table, acl in acls:
        assert acl is not None
        assert not re.search(r"[{,]=", acl), table
    schema_acl = owner.execute("SELECT nspacl::text FROM pg_namespace WHERE nspname = 'hub'").fetchone()
    assert schema_acl is not None
    assert not re.search(r"[{,]=", schema_acl[0])
    database_acl = owner.execute("SELECT datacl::text FROM pg_database WHERE datname = current_database()").fetchone()
    assert database_acl is not None
    assert not re.search(r"[{,]=", database_acl[0])
    assert f"{migrated_db.writer_role}=c/" in database_acl[0]
    functions = (
        "refuse_change",
        "refuse_audit_change",  # the row guard of `hub.audit` (ADR-063 section 6)
        "task_number",
        "session_agent_path",
        "task_status",
        "task_workflow_status",
        "prune_terminal",
        "prune_browser",
        "event_contents_2026_12",
        "prune_event_contents",
        "context_archive_expired",
        "event_expired",
        "prune_context_archive",
        "prune_expired_events",
        "prune_audit_reads",  # ADR-063 addendum of 2026-12-15: only the owner calls it, nobody else is granted it
        "device_presence_kept",
        "keep_row",
        "keep_credential_updates",
        "row_history_alert_end",  # migration 20270101172500_alert_period_end
        "keep_in_place",
        "nonce_owner",
        "request_nonce_owner",
        *(f"{table}_removed" for table in ARCHIVED if table not in NOT_COPIED),
        "session_binding_fixed",
        "task_combination_fixed",
        "device_retired_final",
        "core_pull_claimed",
        "core_pull_claimed_now",
        "core_pull_responsible_now",
        "core_pull_title_lock",
        "core_pull_title_task",
        "core_pull_changed",
        "core_pull_changed_by",
        "milestone_pr_state",  # migration 20261226105659_milestone_pr_state
        "milestone_pr_state_kept",
        "milestone_pr_state_new",
        "session_parent_device",  # ADR-1191, migration 20261224133000_session_parent_device_kept
        "session_children_device",
        "merge_obligation_open",  # migration 20261226171500_merge_obligation_open
        "pr_link_auto_merge_pull",  # migration 20261222193551_pr_link_auto_merge_pull
        "pr_link_state_new",  # migration 20261229143000_pr_link_state
        "topic_type_list_version",  # migration 20261223132236_topic_type_list_version
        "deploy_target_ask_total",  # migration 20261228124942_deploy_target_ask_total
        "person_act_passed_over_total",  # migration 20261229050500_condition_totals
        "release_own_conditions_total",
        "core_pull_decision_blockers_total",  # migration 20261229125830_decision_blockers_total
        "core_pull_overview_size",  # migration 20261231082400_pull_overview_size
        "core_pull_overview_unsettled",  # migration 20270101235000_pull_overview_unsettled
        "core_branch_red_checks_total",  # migration 20270101073000_core_branch_stored_figures
        "core_branch_red_cause_pulls_total",
        "core_pull_merge_state",  # migration 20261231145500_core_pull_merge_state
        "renewal_handover_proof",  # migration 20261229090300_renewal_proof
        "core_head_chain",  # migration 20261229120000_owner_head_writes
        "core_default_line",  # migration 20261229214500_core_default_head_confirmed
        "core_default_doubted",  # migration 20261230100000_core_default_ancestry
        "core_default_since",
        "renewal_handover_reopened",  # migration 20261229123000_renewal_reopened
        "pull_record_pull_left",  # migration 20261229161742_pull_record_pull_head_read
        "pull_record_pull_observed",
        "pull_record_pull_registered",
        "pull_record_pull_shown",  # migration 20261231183000_pull_record_pull_hold
        "renewal_handover_settled",  # migration 20261229170000_renewal_settled
        "vm_upgrade_shown",  # migration 20261229181000_vm_upgrade_shown
        "list_total_mark",  # migration 20261229204500_list_totals
        "list_total_mark_member",
        "attention_org_mark",  # migration 20270102011540_attention_org_total
        "pr_task_part_keep",  # migration 20270102011538_pr_task_part
        "release_total_mark",  # migration 20270101203000_release_total
        "release_gesture_kept",  # migration 20261230080000_release_gesture
        "release_gesture_r",
        "release_request_one_rollout",  # migration 20261230215000_release_request_one_rollout
        "merge_request_one_rollout_record",  # migration 20261230215100_merge_request_one_rollout_record
        "task_combination_program",  # migration 20261231053644_task_agent_program
        "wg_merge_constraints_state_event",  # migration 20261231214800_merge_constraints_state
        "wg_merge_constraints_state_kept",
        "community_person",  # migration 20270101140428_community_reader
        "community_reader_member",
        "community_reader_posted",
        "community_reader_removed",
        "ci_placement_task",  # migration 20270101185500_ci_placement_task
    )
    for function in functions:
        function_acl = owner.execute("SELECT proacl::text FROM pg_proc WHERE proname = %s", (function,)).fetchone()
        assert function_acl is not None
        assert function_acl[0] is not None
        assert not re.search(r"[{,]=", function_acl[0]), function


def test_a_role_without_grants_cannot_read(migrated_db: HubDatabase) -> None:
    stranger = f"t_hub_stranger_{migrated_db.name[-12:]}"
    with migrated_db.admin() as admin:
        admin.execute(f"CREATE ROLE {stranger} LOGIN PASSWORD 'x'")
        try:
            with pytest.raises(psycopg.OperationalError, match="permission denied"):
                psycopg.connect(
                    host=migrated_db.host, port=migrated_db.port, dbname=migrated_db.name, user=stranger, password="x"
                )
        finally:
            admin.execute(f"DROP ROLE {stranger}")


# --- the table files (`schema_tables`) ----------------------------------------------------------------------------

GOOD = {"columns": [["id", "uuid"]], "writer": ["SELECT", "INSERT"]}
AO = {**GOOD, "append_only": True}
"""An [AO] table, which also needs its `append_only_sample`."""


def _write(directory: Path, name: str, data: object) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


def test_every_table_has_one_file_and_every_file_reads() -> None:
    """The file name is the table: no table twice; every file read strictly at import (`schema_tables.TABLES`)."""
    files = sorted(path.name.removesuffix(".json") for path in schema_tables.DIRECTORY.glob("*.json"))
    assert files == sorted(schema_tables.TABLES)
    assert sorted(EXPECTED) == sorted([*files, *(f"{table}_removed" for table in ARCHIVED)])
    assert set(APPEND_ONLY) <= set(EXPECTED)
    assert set(NOT_COPIED) <= set(ARCHIVED)
    assert set(WRITER) == set(EXPECTED)


@pytest.mark.parametrize(
    ("name", "data", "message"),
    [
        ("Event.json", GOOD, "not <table>.json"),
        ("event.json", "[1]", "not an object"),
        ("event.json", "{", "Expecting"),
        # a clean merge of two pull requests that each added the same key
        (
            "event.json",
            '{"columns": [["id", "uuid"]], "writer": ["SELECT"], "indexes": ["(a)"], "indexes": ["(b)"]}',
            "key 'indexes' twice",
        ),
        (
            "event.json",
            '{"columns": [["id", "uuid"]], "writer": ["SELECT"], "notes": {"columns": ["a"], "columns": ["b"]}}',
            "key 'columns' twice",
        ),
        ("event.json", {**GOOD, "indexs": ["(id)"]}, "unknown keys"),
        ("event.json", {"writer": ["SELECT"]}, "no columns"),
        ("event.json", {"columns": [["id", "uuid"]]}, "no writer"),
        ("event.json", {**GOOD, "columns": []}, "columns: none"),
        ("event.json", {**GOOD, "columns": [["id"]]}, "columns: a list of"),
        ("event.json", {**GOOD, "writer": ["INSERT"]}, "SELECT among them"),
        ("event.json", {**GOOD, "writer": ["SELECT", "READ"]}, "privileges of"),
        ("event.json", {**GOOD, "unique": []}, "empty"),
        ("event.json", {**GOOD, "indexes": [3]}, "indexes: a list of texts"),
        ("event.json", {**GOOD, "checks": [["only_a_name"]]}, "checks: a list of"),
        ("event.json", {**GOOD, "closed": [["kind", [3]]]}, "closed kind: a list of texts"),
        ("event.json", {**GOOD, "closed": [["kind", []]]}, "closed: a list of"),
        ("event.json", {**GOOD, "closed": [["kind"]]}, "closed: a list of"),
        ("event.json", {**GOOD, "append_only": False}, "only true"),
        ("event.json", {**GOOD, "archive_indexes": ["(id)"]}, "only for an archived table"),
        ("event.json", {**GOOD, "notes": {"colums": ["x"]}}, "notes: per key"),
        # the writer's rights the flags fix (section 1.4)
        ("event.json", {**GOOD, "keep": True}, "a kept or owner-written table is only read"),
        ("event.json", {**GOOD, "append_only": True, "owner_written": True}, "a kept or owner-written table"),
        ("event.json", {**GOOD, "writer": ["SELECT", "INSERT", "UPDATE"], "append_only": True}, "reads and appends"),
        # the one valid row of an [AO] table (`append_only_sample`, tests/platform/hub/db/test_append_only.py)
        ("event.json", {**GOOD, "append_only": True}, "append_only_sample: exactly an [AO] table holds one"),
        ("event.json", {**GOOD, "append_only_sample": {"id": {"uuid": "new"}}}, "exactly an [AO] table holds one"),
        ("event.json", {**AO, "append_only_sample": {}}, "empty"),
        ("event.json", {**AO, "append_only_sample": "id"}, "append_only_sample: an object of the table's columns"),
        ("event.json", {**AO, "append_only_sample": {"idd": 1}}, "columns the table does not have ['idd']"),
        ("event.json", {**AO, "append_only_sample": {"id": {"uuid": "old"}}}, "append_only_sample id: an object is"),
        ("event.json", {**AO, "append_only_sample": {"id": {"bytes": "0g"}}}, "append_only_sample id: an object is"),
        ("event.json", {**AO, "append_only_sample": {"id": {"time": "now", "date": "today"}}}, "an object is one of"),
        # the triggers beside those the flags and the row history derive (`triggers`)
        ("event.json", {**GOOD, "triggers": []}, "empty"),
        ("event.json", {**GOOD, "triggers": [["other_kept", "O", ["row", "insert"], "f"]]}, "triggers: a list of"),
        ("event.json", {**GOOD, "triggers": [["event_kept", "X", ["row", "insert"], "f"]]}, "triggers: a list of"),
        ("event.json", {**GOOD, "triggers": [["event_kept", "O", ["row", "insert"], ""]]}, "triggers: a list of"),
        ("event.json", {**GOOD, "triggers": [["event_kept", "O", "row insert", "f"]]}, "triggers: a list of"),
        ("event.json", {**GOOD, "triggers": [["event_kept", "O", ["insert", "row"], "f"]]}, "in that order"),
        ("event.json", {**GOOD, "triggers": [["event_kept", "O", ["row", "inserts"], "f"]]}, "in that order"),
        ("event.json", {**GOOD, "triggers": [["event_kept", "O", ["row", "before"], "f"]]}, "an event among them"),
        (
            "event.json",
            {**GOOD, "triggers": [["event_kept", "O", ["row", "insert"], "f"], ["event_kept", "A", ["delete"], "g"]]},
            "a trigger twice",
        ),
    ],
)
def test_a_table_file_out_of_form_is_refused(tmp_path: Path, name: str, data: object, message: str) -> None:
    """Every refusal names the file and what is out of form."""
    with pytest.raises(schema_tables.TableFileError) as refused:
        schema_tables.read_table(_write(tmp_path, name, data))
    assert str(refused.value).startswith(name), refused.value
    assert message in str(refused.value), refused.value


def test_a_good_table_file_reads_with_every_aspect(tmp_path: Path) -> None:
    data = {
        **GOOD,
        "primary_key": ["id", "seq"],
        "unique": ["id"],
        "indexes": ["(id)"],
        "checks": [["event_kind", "CHECK (true)"]],
        "closed": [["kind", ["a", "b"]]],
        "defaults": [["kind", "'a'::text"]],
        "plaintext_allowed": ["id"],
        "handed": ["id"],
        "append_only": True,
        "append_only_sample": {
            "id": {"uuid": "new"},
            "at": {"time": "now"},
            "day": {"date": "today"},
            "sig": {"bytes": "00ff"},
            "detail": {"jsonb": {"a": [1]}},
            "seq": 1,
            "reason": None,
        },
        "triggers": [["event_kept", "A", ["row", "before", "delete", "update"], "keep_event"]],
        "notes": {"columns": ["why"], "triggers": ["why the trigger"]},
    }
    data["columns"] = [
        ["id", "uuid"],
        ["at", "timestamp with time zone"],
        ["day", "date"],
        ["sig", "bytea"],
        ["detail", "jsonb"],
        ["seq", "bigint"],
        ["reason", "text"],
    ]
    found = schema_tables.read_table(_write(tmp_path, "event.json", data))
    assert found.columns[0] == ("id", "uuid")
    assert found.writer == {"SELECT", "INSERT"}
    assert (found.primary_key, found.unique, found.indexes) == (("id", "seq"), ("id",), ("(id)",))
    assert found.checks == (("event_kind", "CHECK (true)"),)
    assert found.closed == (("kind", ("a", "b")),)
    assert found.defaults == (("kind", "'a'::text"),)
    assert (found.plaintext_allowed, found.handed, found.flags) == (("id",), ("id",), frozenset({"append_only"}))
    assert found.notes == {"columns": ("why",), "triggers": ("why the trigger",)}
    assert found.sample == data["append_only_sample"]
    assert list(found.sample) == ["id", "at", "day", "sig", "detail", "seq", "reason"]  # the file's order
    assert found.triggers == (
        schema_tables.Trigger("event_kept", "A", ("row", "before", "delete", "update"), "keep_event"),
    )
    assert found.triggers[0].tgtype == 1 | 2 | 8 | 16


def test_every_append_only_table_has_its_sample_row() -> None:
    """`tests/platform/hub/db/test_append_only.py` inserts `SAMPLES[table]` into every [AO] table, and the trigger test
    expects every trigger of `TRIGGERS` on the table whose file names it."""
    assert sorted(schema_tables.SAMPLES) == sorted(APPEND_ONLY)
    names = [trigger.name for _table, trigger in schema_tables.TRIGGERS]
    assert len(names) == len(set(names))


def test_a_derived_archive_or_another_file_in_the_directory_is_refused(tmp_path: Path) -> None:
    _write(tmp_path, "metric_sample.json", {**GOOD, "archived": True})
    assert sorted(schema_tables.read_tables(tmp_path)) == ["metric_sample"]
    _write(tmp_path, "metric_sample_removed.json", GOOD)
    with pytest.raises(schema_tables.TableFileError, match="derived archives"):
        schema_tables.read_tables(tmp_path)
    (tmp_path / "metric_sample_removed.json").unlink()
    _write(tmp_path, "notes.txt", "x")
    with pytest.raises(schema_tables.TableFileError, match=r"only <table>\.json files"):
        schema_tables.read_tables(tmp_path)
