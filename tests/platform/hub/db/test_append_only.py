"""Append-only tables (02-data-model.md section 1.2): UPDATE, DELETE and TRUNCATE fail on every [AO] table.

The owner holds every privilege, so for the owner the trigger `hub.refuse_change()` is what refuses; the writer
additionally lacks the UPDATE, DELETE and TRUNCATE privileges. `ENABLE ALWAYS` keeps the triggers active under
`session_replication_role = replica`.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest
from psycopg import sql
from psycopg.types.json import Jsonb

from agent_hub.storage.history import ARCHIVED, HISTORY
from tests.platform.hub.conftest import HubDatabase
from tests.platform.hub.schema_tables import APPEND_ONLY, KEEP_TABLES, OWNER_WRITTEN

NOW = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
HASH = "a" * 64


def _row(table: str) -> dict[str, Any]:
    """One valid row of an [AO] table."""
    new = uuid.uuid4
    case = new()  # a `found` row of the moved-target check is its own case (`case_id` = `id`)
    rows: dict[str, dict[str, Any]] = {
        "membership_entry": {
            "org_id": new(),
            "seq": 0,
            "entry_text": "{}",
            "entry_hash": "h",
            "type": "genesis",
            "by_id": new(),
            "subject_id": None,
            "received_at": NOW,
        },
        "platform_entry": {
            "seq": 0,
            "entry_text": "{}",
            "entry_hash": "h",
            "type": "root",
            "subject_id": None,
            "received_at": NOW,
        },
        "event": {
            "scope_id": new(),
            "scope_seq": 1,
            "id": new(),
            "scope": "wg",
            "org_id": new(),
            "wg_id": None,
            "task_id": None,
            "session_id": None,
            "author_id": new(),
            "author_kind": "user",
            "kind": "prompt",
            "ref": "",
            "epoch": 1,
            "ts": NOW,
            "lh": 0,
            "header_text": "{}",
            "ct": b"ct",
            "sig": bytes(64),
            "size": 2,
            "origin_device_id": None,
            "origin_seq": None,
            "received_at": NOW,
        },
        # the placeholder of a removed event content (migration 20261215135002_event_contents_cleanup)
        "event_removed": {
            "scope_id": new(),
            "scope_seq": 1,
            "id": new(),
            "org_id": new(),
            "wg_id": None,
            "task_id": None,
            "session_id": None,
            "author_id": new(),
            "kind": "session.tool",
            "ts": NOW,
            "size": 9000,
            "received_at": NOW,
            "reason": "cleanup-2026-12",
            "removed_at": NOW,
        },
        # a start of the prompt routing (migration 20261215234412_prompt_route_start)
        "prompt_route_start": {
            "session_id": new(),
            "task_id": new(),
            "created_at": NOW,
            "seq_mark": 0,
            "sessions_before": 1,
            "recorded_at": NOW,
        },
        "task_transition": {
            "task_id": new(),
            "seq": 1,
            "state": "scheduling",
            "reason": None,
            "at": NOW,
            "by_id": None,
        },
        "session_transition": {
            "session_id": new(),
            "seq": 1,
            "state": "requested",
            "reason": None,
            "at": NOW,
            "received_at": NOW,
            "reported_by": None,
        },
        "session_release": {
            "session_id": new(),
            "seq": 1,
            "kind": "requested",
            "at": NOW,
            "requested_at": NOW,
            "target": new(),
            "cut": False,
            "event_id": None,
            "need_mib": 4096,
            "outcome": None,
            "closed_at": None,
        },
        "operation_transition": {
            "operation_id": new(),
            "seq": 1,
            "state": "received",
            "error_code": None,
            "at": NOW,
            "by_id": None,
        },
        "audit": {
            "seq": 1,
            "at": NOW,
            "actor_kind": "hub",
            "action": "auth.login",
            "result": "ok",
            "prev_hash": None,
            "hash": HASH,
        },
        "audit_checkpoint": {
            "hub_key_id": "hub-test",
            "seq": 1,
            "hash": HASH,
            "published_at": NOW,
            "signature": bytes(64),
        },
        # the signed anchor of the audit (ADR-063 addendum of 2026-12-15)
        "audit_anchor": {
            "seq": 3,
            "hash": HASH,
            "kept": 2,
            "kept_digest": HASH,
            "removed": 1,
            "removed_first": 1,
            "removed_last": 1,
            "session_reads_before": NOW,
            "device_reads_before": NOW,
            "hub_key_id": "hub-test",
            "published_at": NOW,
            "signature": bytes(64),
        },
        # billing (KOR-31, ADR-062)
        "price_list": {"version": 1, "valid_from": NOW, "document": "{}", "created_at": NOW},
        "fx_rate": {
            "n": 1,
            "day": NOW.date(),
            "chf_per_usd_e8": 84_860_000,
            "source": "BAZG",
            "set_at": NOW,
            "actor": "operator",
            "reason": None,
        },
        "credit_entry": {
            "org_id": new(),
            "n": 1,
            "at": NOW,
            "kind": "start",
            "amount_micro_usd": 1,
            "balance_micro_usd": 1,
            "reason": None,
            "actor": "hub",
        },
        "charge": {
            "id": new(),
            "org_id": new(),
            "wg_id": new(),
            "task_id": new(),
            "session_id": new(),
            "device_id": new(),
            "origin_seq": 1,
            "kind": "runtime",
            "at": NOW,
            "amount_micro_usd": 1,
            "price_version": 1,
            "quantity": "{}",
        },
        # referral credit (ADR-1104, migration 20261214090514_referral_credit)
        "referral": {
            "org_id": new(),
            "referrer_org_id": new(),
            "invite_id": "A" * 22,
            "since": NOW,
            "created_at": NOW,
        },
        "charge_cover": {
            "charge_id": new(),
            "org_id": new(),
            "at": NOW,
            "amount_micro_usd": 3,
            "purchased_micro_usd": 1,
            "other_micro_usd": 1,
            "uncovered_micro_usd": 1,
        },
        "referral_paid": {"org_id": new(), "entry_n": 1, "earning_micro_usd": 10, "at": NOW},
        # the load measurements of the devices (ADR-819 section 3, migration 20261210092700_device_load); `device_id`
        # refers to a device row, which `_insert` creates first
        "device_load": {
            "device_id": new(),
            "measured_at": NOW,
            "cpu_use_pct": 63,
            "memory_use_pct": 41,
            "score": 63,
        },
        # a monitor's sealed check version and a telling of a hit by a wake (ADR-940, migration
        # 20261211141501_monitor)
        "monitor_check": {
            "task_id": new(),
            "version": 1,
            "sealed": b"sealed",
            "sha256": HASH,
            "size": 6,
            "set_by_session": new(),
            "set_at": NOW,
        },
        "monitor_tell": {
            "wake_id": new(),
            "hit_id": new(),
            "task_id": new(),
            "before_at": None,
            "before_wake": None,
            "told_at": NOW,
        },
        # every state a milestone took (ADR-1049 section 4, migration 20261212151830_milestones)
        "milestone_transition": {
            "milestone_id": new(),
            "seq": 1,
            "state": "open",
            "reasons": ["prs_open"],
            "at": NOW,
            "cause": "write",
            "notified": None,
        },
        # the kept answer of a session's link to a milestone (ADR-1049 section 8)
        "milestone_operation": {
            "operation_id": new(),
            "milestone_id": new(),
            "link_id": new(),
            "created": True,
            "state": "open",
            "error": None,
            "reason": None,
            "at": NOW,
        },
        # every change of a core pull request and every task link of one (ADR-1137 section 4, migration
        # 20261214110324_core_pulls); `repo_id` is set by `_insert` (foreign key)
        "core_pull_change": {
            "id": new(),
            "org_id": new(),
            "repo_id": None,
            "number": 1,
            "at": NOW,
            "kind": "opened",
            "from_value": None,
            "to_value": "open",
            "cause": "reconcile",
            "delivery_seq": None,
        },
        "core_pull_task": {
            "id": new(),
            "org_id": new(),
            "repo_id": None,
            "number": 1,
            "task_id": new(),
            "session_id": None,
            "operation_id": None,
            "role": None,
            "source": "title",
            "at": NOW,
        },
        # a revert of a core pull request (TASK-GLANCE, migration 20261214173809_core_pull_stages)
        "core_pull_revert": {
            "id": new(),
            "org_id": new(),
            "repo_id": None,
            "number": 1,
            "by_number": 2,
            "found_at": NOW,
        },
        # the monthly price of a subscription tier and the tier of a subscription (ADR-1164, migration
        # 20261214135959_ai_value_settings)
        "subscription_tier_price": {
            "org_id": new(),
            "tier": "pro",
            "valid_from": NOW,
            "monthly_price_micro_usd": 20_000_000,
            "set_by": new(),
        },
        "subscription_tier_assignment": {
            "org_id": new(),
            "credential_id": new(),
            "set_at": NOW,
            "tier": "max_5x",
            "set_by": new(),
        },
        # what a merge left open and every change of it (ADR-1153, migration 20261214132141_merge_obligation)
        "merge_obligation": {
            "id": new(),
            "org_id": new(),
            "wg_id": new(),
            "task_id": new(),
            "epoch": 1,
            "tag": "t",
            "repo_id": None,
            "number": None,
            "opened_at": NOW,
        },
        "merge_obligation_step": {
            "obligation_id": new(),
            "seq": 1,
            "at": NOW,
            "kind": "facts",
            "source": "device",
            "review1": "ok",
            "review2": "missing",
            "epoch": None,
            "tag": None,
            "number": None,
        },
        "merge_review": {
            "wg_id": new(),
            "epoch": 1,
            "tag": "t",
            "seq": 1,
            "at": NOW,
            "review1": None,
            "review2": None,
        },
        # the pinned answer of a session's github.merge (ADR-1905, migration 20261221135740_merge_operation)
        "merge_operation": {
            "operation_id": new(),
            "wg_id": new(),
            "task_id": new(),
            "actor_id": new(),
            "repo": "o/r",
            "number": 1,
            "head_sha": "a" * 40,
            "epoch": 1,
            "tag": "t" * 43,
            "answer": Jsonb({"error": "rights_denied", "reason": "no_grant"}),
            "at": NOW,
        },
        # every step of a case of the moved-target check (ADR-1316 P9b, migration 20261221212136_moved_target_event)
        "moved_target_event": {
            "id": case,
            "case_id": case,
            "org_id": new(),
            "wg_id": new(),
            "task_id": new(),
            "session_id": new(),
            "event": "found",
            "rule": 2,
            "turn_at": NOW,
            "at": NOW,
        },
        # every accepted GitHub delivery, whole (ADR-1937 W1, migration 20261221213000_github_delivery_raw)
        "github_delivery_raw": {
            "seq": 1,
            "delivery_id": "d-1",
            "hook_id": new(),
            "event": "projects_v2_item",
            "action": "created",
            "owner": "o",
            "repository": None,
            "headers": Jsonb({"x-github-event": "projects_v2_item"}),
            "body": b"{}",
            "size": 2,
            "digest": b"\x00" * 32,
            "received_at": NOW,
        },
        # a start of the hub process (agent_hub.health.restarts, migration 20261222203500_hub_start)
        "hub_start": {
            "id": new(),
            "kind": "start",
            "at": NOW,
            "version": "0.1.0",
            "commit_sha": "unknown",
            "clean": True,
            "oom_kill": 0,
        },
        # the hub's supervision of a task (ADR-1490, migration 20261217164326_task_supervision)
        "task_supervision": {
            "id": new(),
            "org_id": new(),
            "task_id": new(),
            "session_id": new(),
            "event": "woken",
            "key": "0" * 64,
            "at": NOW,
        },
        # one entry of a deploy target's sealed mailbox (ADR-849, migration 20261219165955_deploy_mailbox)
        "deploy_entry": {
            "target_id": new(),
            "seq": 1,
            "id": new(),
            "org_id": new(),
            "wg_id": new(),
            "kind": "status",
            "deployed": "",
            "entry": "{}",
            "received_at": NOW,
        },
        # a snapshot of the open pull requests and its counts per person (#1831, migration
        # 20261219191842_core_pull_open_history)
        "core_pull_open_snapshot": {
            "id": new(),
            "org_id": new(),
            "slot": NOW,
            "at": NOW,
            "repos": ["o/r"],
            "total": 1,
            "uncounted": 0,
            "complete": True,
            "unattributed": 0,
        },
        "core_pull_open_person": {
            "snapshot_id": None,  # the snapshot it counts (`_insert`, foreign key)
            "org_id": new(),
            "slot": NOW,
            "person_id": new(),
            "wg_id": new(),
            "open": 1,
        },
        # one verified release approval (ADR-1821, migration 20261219170459_release_approvals)
        "release_approval": {
            "id": new(),
            "org_id": new(),
            "wg_id": new(),
            "person_id": new(),
            "credential_id": b"\x01",
            "fingerprint": "SHA256:" + "A" * 43,
            "signature": "s",
            "at": NOW,
        },
    }
    return rows[table]


def _release_request(connection: psycopg.Connection[Any]) -> uuid.UUID:
    """A release request row: what a release approval refers to (ADR-1821, foreign key)."""
    request = uuid.uuid4()
    connection.execute(
        "INSERT INTO hub.release_request (id, request_id, org_id, wg_id, number, base, head, tree, target, seq, text,"
        " proposal_sig, issued, not_after, state, created_by, created_at, updated_at) VALUES (%s, %s, %s, %s, 1, %s,"
        " %s, %s, %s, 1, 't', 's', %s, %s, 'open', %s, %s, %s)",
        (
            request,
            HASH,
            uuid.uuid4(),
            uuid.uuid4(),
            "b" * 40,
            "c" * 40,
            "d" * 40,
            uuid.uuid4(),
            NOW,
            NOW,
            uuid.uuid4(),
            NOW,
            NOW,
        ),
    )
    return request


def _core_repo(connection: psycopg.Connection[Any]) -> uuid.UUID:
    """A core repository row: what a change or task link of a core pull request refers to (ADR-1137, foreign key)."""
    repo = uuid.uuid4()
    connection.execute(
        "INSERT INTO hub.core_repo (id, org_id, full_name, listed_at) VALUES (%s, %s, 'dfxswiss/agent', %s)",
        (repo, uuid.uuid4(), NOW),
    )
    return repo


def _milestone(connection: psycopg.Connection[Any]) -> uuid.UUID:
    """A milestone row: what a transition refers to (ADR-1049, foreign key)."""
    milestone = uuid.uuid4()
    connection.execute(
        "INSERT INTO hub.milestone (id, org_id, responsible_id, target_day, target_zone, due_at, created_at,"
        " created_by, updated_at, updated_by) VALUES (%s, %s, %s, '2026-12-31', 'UTC', %s, %s, %s, %s, %s)",
        (milestone, uuid.uuid4(), uuid.uuid4(), NOW, NOW, uuid.uuid4(), NOW, uuid.uuid4()),
    )
    return milestone


def _device(connection: psycopg.Connection[Any]) -> uuid.UUID:
    """A device row: what a load measurement refers to (the one [AO] table with a foreign key)."""
    device = uuid.uuid4()
    connection.execute("INSERT INTO hub.principal (id, kind, created_at) VALUES (%s, 'device', %s)", (device, NOW))
    connection.execute(
        "INSERT INTO hub.device (id, kind, kem_pub, sig_pub, owner_org, state, enrolled_at, agent_version, os, arch,"
        " updated_at) VALUES (%s, 'org', %s, %s, %s, 'active', %s, '0.1.0', 'macos', 'arm64', %s)",
        (device, bytes(32), device.bytes * 2, uuid.uuid4(), NOW, NOW),
    )
    return device


def _insert(connection: psycopg.Connection[Any], table: str) -> None:
    row = _row(table)
    if table == "device_load":
        row["device_id"] = _device(connection)
    if table == "milestone_transition":
        row["milestone_id"] = _milestone(connection)
    if table in ("core_pull_change", "core_pull_task", "core_pull_revert"):
        row["repo_id"] = _core_repo(connection)
    if table == "release_approval":
        row["release_id"] = _release_request(connection)
    if table == "core_pull_open_person":
        snapshot = _row("core_pull_open_snapshot")
        connection.execute(
            sql.SQL("INSERT INTO hub.core_pull_open_snapshot ({}) VALUES ({})").format(
                sql.SQL(", ").join(sql.Identifier(column) for column in snapshot),
                sql.SQL(", ").join(sql.Placeholder() for _ in snapshot),
            ),
            list(snapshot.values()),
        )
        row["snapshot_id"] = snapshot["id"]
    connection.execute(
        sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
            sql.Identifier("hub", table),
            sql.SQL(", ").join(sql.Identifier(column) for column in row),
            sql.SQL(", ").join(sql.Placeholder() for _ in row),
        ),
        list(row.values()),
    )


TRUNCATED_WITH = {"core_pull_open_snapshot": "core_pull_open_person"}
"""An append-only table another one references: PostgreSQL refuses its TRUNCATE for the foreign key before any trigger
runs, so the TRUNCATE names the referencing table too, after it - the table's own truncate guard fires first."""


def _changes(table: str) -> list[sql.Composed]:
    first = next(iter(_row(table)))
    name = sql.Identifier("hub", table)
    truncated = [name, *(sql.Identifier("hub", other) for other in [TRUNCATED_WITH.get(table)] if other)]
    return [
        sql.SQL("UPDATE {} SET {} = {}").format(name, sql.Identifier(first), sql.Identifier(first)),
        sql.SQL("DELETE FROM {}").format(name),
        sql.SQL("TRUNCATE {}").format(sql.SQL(", ").join(truncated)),
    ]


ROW_GUARDS = {"audit": "refuse_audit_change"}
"""The append-only tables whose row trigger runs a guard of their own instead of `hub.refuse_change()`: `hub.audit`
(migration 20261215135608_audit_anchor, ADR-063 section 6). Every other append-only table, and every TRUNCATE trigger,
keeps `hub.refuse_change()`."""


def test_every_append_only_table_has_both_triggers_enabled_always(owner: psycopg.Connection[Any]) -> None:
    rows = owner.execute(
        "SELECT c.relname, t.tgname, t.tgenabled, t.tgtype, p.proname FROM pg_trigger t"
        " JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace"
        " JOIN pg_proc p ON p.oid = t.tgfoid WHERE n.nspname = 'hub' AND NOT t.tgisinternal ORDER BY 1, 2"
    ).fetchall()
    expected = []
    for table in sorted(APPEND_ONLY):
        # tgtype bits: 1 row, 2 before, 8 delete, 16 update, 32 truncate.
        expected.append((table, f"{table}_no_change", "A", 1 | 2 | 8 | 16, ROW_GUARDS.get(table, "refuse_change")))
        expected.append((table, f"{table}_no_truncate", "A", 2 | 32, "refuse_change"))
    # the other triggers: the guard of the kept presence rows before every update and delete, also against the
    # previous hub code (migration 0095_device_presence_kept);
    expected.append(("device_presence", "device_presence_kept", "O", 1 | 2 | 8 | 16, "device_presence_kept"))
    # and after a delete, which writes the deleted row back as ended (0 = after)
    expected.append(("device_presence", "device_presence_kept_after", "O", 1 | 8, "device_presence_kept"))
    # the numbering of tasks and subagents before an insert (KOR-52, migration 0037; 4 = insert)
    expected.append(("session", "session_agent_path", "O", 1 | 2 | 4, "session_agent_path"))
    expected.append(("task", "task_number", "O", 1 | 2 | 4, "task_number"))
    # and closed ⇔ completed of the ticket status before every insert and update (KOR-77, migration 0044)
    expected.append(("task", "task_status", "O", 1 | 2 | 4 | 16, "task_status"))
    # and the workflow status of a task (a status_id that is no live status of its category in its topic's workflow
    # cleared, the resolution cleared outside completed, status_at set) before every insert and update (ADR-906
    # section 1, migration 20261211180655_workflows)
    expected.append(("task", "task_workflow_status", "O", 1 | 2 | 4 | 16, "task_workflow_status"))
    # and the hierarchy and keys of a task (ADR-906 section 2, migration 20261212172315_issue_types): the guard of its
    # tree before an insert and an update (a sub-task takes its parent's topic, a colour stays only on an epic), the
    # topic of its sub-tasks after an update, and the end of its key and the next one of its topic after an insert and
    # an update
    expected.append(("task", "task_key_assign", "O", 1 | 4 | 16, "task_key_assign"))
    expected.append(("task", "task_subtask_topic", "O", 1 | 16, "task_subtask_topic"))
    expected.append(("task", "task_tree", "O", 1 | 2 | 4 | 16, "task_tree"))
    # and the rank of a new task from the sequence before every insert, also for an insert of the previous hub code, and
    # the sequence moved above a rank of a new task's form written explicitly, before an insert or an update of the rank
    # (ADR-906 section 3, migration 20261214072649_boards; 16 = update)
    expected.append(("task", "task_rank_assign", "O", 1 | 2 | 4 | 16, "task_rank_assign"))
    # and the sprint of a task kept valid before an update of its sprint, parent, type or topic, also for a write of the
    # previous hub code and under replication (ADR-906 section 4, migration 20261216091619_sprints; 16 = update)
    expected.append(("task", "task_tree_sprint", "A", 1 | 2 | 16, "task_tree_sprint"))
    # and a task reopened in a closed sprint taken out of it after the update, for every writer (the same migration)
    expected.append(("task", "task_reopen_sprint", "A", 1 | 16, "task_reopen_sprint"))
    # rule E-66: the keep tables are append-only as well (migrations 20261210092540_row_history,
    # 20261210092541_removed_archives); the history of a deleted or overwritten row after the change
    # (`agent_hub.storage.history`, 0 = after) ...
    for table in KEEP_TABLES:
        expected.append((table, f"{table}_no_change", "A", 1 | 2 | 8 | 16, "refuse_change"))
        expected.append((table, f"{table}_no_truncate", "A", 2 | 32, "refuse_change"))
    for table, triggers in HISTORY.items():
        for kept in triggers:
            before = 2 if kept.timing == "BEFORE" else 0
            kind = 1 | before | (8 if kept.covers_delete() else 0) | (16 if kept.covers_update() else 0)
            expected.append((table, f"{table}_{kept.suffix}", "O", kind, "keep_row"))
    # ... the move of a deleted row of a bulk table into its archive ...
    for table in ARCHIVED:
        expected.append((table, f"{table}_removed", "O", 1 | 8, f"{table}_removed"))
    # ... and the anonymous UI counters, never deleted, also by the previous hub code
    expected.append(("ui_health_daily", "ui_health_daily_kept", "O", 1 | 2 | 8, "keep_in_place"))
    expected.append(("ui_health_slot", "ui_health_slot_kept", "O", 1 | 2 | 8, "keep_in_place"))
    # the owner of a request nonce's key before its insert, for the export (migration 20261210092541_removed_archives)
    expected.append(("request_nonce", "request_nonce_owner", "O", 1 | 2 | 4, "request_nonce_owner"))
    # and the model binding of a session that never changes, before an update of its columns (ADR-791, migration
    # 0101_session_model_binding; 16 = update)
    expected.append(("session", "session_binding_fixed", "O", 1 | 2 | 16, "session_binding_fixed"))
    # and the combination of a task that never changes, before every update (ADR-1027, migration
    # 20261212110500_agent_combinations)
    expected.append(("task_combination", "task_combination_fixed", "O", 1 | 2 | 16, "task_combination_fixed"))
    # and the combination of a review child that never changes, before every update (ADR-1882, migration
    # 20261221084416_session_combination)
    expected.append(("session_combination", "session_combination_fixed", "O", 1 | 2 | 16, "session_combination_fixed"))
    # and the subject of the one hold of a send before its insert, also for an insert of the previous hub code (ADR-904
    # stages S2a and S2b, migration 20261212090949_hold_subjects)
    expected.append(("vault_send", "vault_send_subject", "O", 1 | 2 | 4, "vault_send_subject"))
    # and the retirement of a device that stays final before every update, enabled always (ADR-1006, migration
    # 20261212091414_device_retirement)
    expected.append(("device", "device_retired_final", "A", 1 | 2 | 16, "device_retired_final"))
    # rule E-66: a direct message is never deleted or changed but for its read time, set once, before every update and
    # delete and before a truncate, also by the previous hub code (ADR-1050, migration 20261212154500_direct_messages)
    expected.append(("direct_message", "direct_message_kept", "A", 1 | 2 | 8 | 16, "direct_message_kept"))
    expected.append(("direct_message", "direct_message_no_truncate", "A", 2 | 32, "direct_message_kept"))
    # and a work log that is only voided, once, never changed or deleted, also under replication (ADR-906 section 9,
    # migration 20261214072516_work_logs; 8 = delete, 16 = update)
    # and the time spent on its task kept on the task's row after the insert of logs and after their void, once per
    # statement over its transition tables, also under replication (ADR-1191, migration
    # 20261222131500_task_spent_seconds; no 1 = per statement, 4 = insert, 16 = update)
    expected.extend(
        [
            ("work_log", "work_log_kept", "A", 1 | 2 | 8 | 16, "work_log_kept"),
            ("work_log", "work_log_spent", "A", 4, "work_log_spent"),
            ("work_log", "work_log_spent_void", "A", 16, "work_log_spent"),
        ]
    )
    # and the claim of a core pull request by its links: before the insert of the pull request, after the insert of a
    # link and after a task is closed or opened again (ADR-1137 section 7, migration 20261214231556_core_pull_claimed;
    # 4 = insert, 16 = update)
    expected.append(("core_pull", "core_pull_claimed", "O", 1 | 2 | 4, "core_pull_claimed"))
    # rule E-66: a read's first row that waits for its place in the chain is never deleted, and only its chain place is
    # set, once, before every update and delete and before a truncate, also by the previous hub code (ADR-063 section 3
    # amendment of 2026-12-18, migration 20261218173012_audit_read_wait)
    expected.append(("audit_read_wait", "audit_read_wait_kept", "A", 1 | 2 | 8 | 16, "audit_read_wait_kept"))
    expected.append(("audit_read_wait", "audit_read_wait_no_truncate", "A", 2 | 32, "audit_read_wait_kept"))
    expected.extend(
        [
            ("core_pull_task", "core_pull_task_claims", "O", 1 | 4, "core_pull_claimed"),
            ("task", "task_core_pull_claims", "O", 1 | 16, "core_pull_claimed"),
            # and the stored responsible task of a core pull request: before an update of its title, after the insert
            # of a task and after an update of a repository's `coordinated` (ADR-1137 section 6 amendment of
            # 2026-12-22, migration 20261222190503_core_pull_responsible_task; 4 = insert, 16 = update)
            ("core_pull", "core_pull_responsible", "O", 1 | 2 | 16, "core_pull_claimed"),
            ("task", "task_core_pull_titles", "O", 1 | 4, "core_pull_claimed"),
            ("core_repo", "core_repo_core_pull_titles", "O", 1 | 16, "core_pull_claimed"),
        ]
    )
    # and the time of the newest change of a core pull request: set before an insert or update of the pull request, and
    # after an insert or update of one of its check runs or review comments (ADR-1316 P5, migration
    # 20261215213012_core_pull_facts; 4 = insert, 16 = update)
    expected.append(("core_pull", "core_pull_changed", "O", 1 | 2 | 4 | 16, "core_pull_changed"))
    expected.append(("core_check", "core_check_changed", "O", 1 | 4 | 16, "core_pull_changed_by"))
    expected.append(("core_review", "core_review_changed", "O", 1 | 4 | 16, "core_pull_changed_by"))
    # a kept GitHub budget report is inserted, locked and deleted by the fold, never updated: the owner's explicit
    # exception to E-66 of 2026-12-22 covers only that delete (ADR-1914 gap G6), so every UPDATE is refused, also the
    # writer's `SET id = DEFAULT` (migration 20261221151506_github_capacity; 16 = update)
    expected.append(("github_budget_report", "github_budget_report_no_update", "A", 1 | 2 | 16, "refuse_change"))
    # and the order key of a session and the numbers of the open sessions, enabled always (V57, migration
    # 20261222182519_session_active_order): the key before an insert of a session and, deferred to the commit, after
    # each added transition; the delta rows of the numbers after each statement (0 = statement) that inserts, updates
    # or deletes sessions
    expected.append(("session", "session_active_at", "A", 1 | 2 | 4, "session_active_at"))
    expected.append(("session_transition", "session_transition_active_at", "A", 1 | 4, "session_transition_active_at"))
    expected.append(("session", "session_open_delta", "A", 4, "session_open_delta"))
    expected.append(("session", "session_open_delta_change", "A", 16, "session_open_delta"))
    expected.append(("session", "session_open_delta_delete", "A", 8, "session_open_delta"))
    # and the core pull request of a link's auto-merge setting: before the insert of the setting and after the insert of
    # a task link (ADR-695 section 1 amendment of 2026-12-22, migration 20261222193551_pr_link_auto_merge_pull)
    expected.append(("pr_link_auto_merge", "pr_link_auto_merge_pull", "O", 1 | 2 | 4, "pr_link_auto_merge_pull"))
    expected.append(("core_pull_task", "core_pull_task_link_pull", "O", 1 | 4, "pr_link_auto_merge_pull"))
    assert sorted(rows) == sorted(expected)


@pytest.mark.parametrize("table", APPEND_ONLY)
def test_owner_cannot_change_append_only_rows(owner: psycopg.Connection[Any], table: str) -> None:
    _insert(owner, table)
    for statement in _changes(table):
        with pytest.raises(psycopg.errors.RaiseException, match="append-only rows are never changed or removed"):
            owner.execute(statement)
    count = owner.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier("hub", table))).fetchone()
    assert count == (1,)


@pytest.mark.parametrize("table", APPEND_ONLY)
def test_writer_inserts_but_cannot_change_append_only_rows(
    writer: psycopg.Connection[Any], owner: psycopg.Connection[Any], table: str
) -> None:
    if table in OWNER_WRITTEN:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            _insert(writer, table)
        writer.rollback()
        _insert(owner, table)
    else:
        _insert(writer, table)
    for statement in _changes(table):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            writer.execute(statement)


@pytest.mark.parametrize("table", APPEND_ONLY)
def test_triggers_fire_in_replica_mode(migrated_db: HubDatabase, table: str) -> None:
    with migrated_db.admin() as admin:
        _insert(admin, table)
        admin.execute("SET session_replication_role = replica")
        for statement in _changes(table):
            with pytest.raises(psycopg.errors.RaiseException):
                admin.execute(statement)


WAITING_ROW = (
    "INSERT INTO hub.audit_read_wait (at, actor_kind, action, result, detail)"
    " VALUES (now(), 'user', 'read.me', 'ok', '{}'::jsonb) RETURNING id"
)
"""A read's first row that waits for its place in the chain (migration 20261218173012_audit_read_wait)."""


@pytest.mark.parametrize("replica", [False, True])
def test_a_waiting_read_row_changes_only_its_chain_place_once(migrated_db: HubDatabase, *, replica: bool) -> None:
    """The guard of `hub.audit_read_wait` (`hub.audit_read_wait_kept`, enabled always): for the owner, who holds every
    privilege, also under `session_replication_role = replica`, the database refuses a delete, a truncate, a change of
    any other column and every change of the chain place but the first setting; that one setting passes."""
    with migrated_db.admin() as admin:
        if replica:
            admin.execute("SET session_replication_role = replica")
        found = admin.execute(WAITING_ROW).fetchone()
        assert found is not None
        row = found[0]
        refused_before = (
            ("DELETE FROM hub.audit_read_wait WHERE id = %s", (row,)),
            ("TRUNCATE hub.audit_read_wait", None),
            ("UPDATE hub.audit_read_wait SET action = 'read.org' WHERE id = %s", (row,)),
            ("UPDATE hub.audit_read_wait SET chained_seq = 7, detail = '{\"x\": 1}'::jsonb WHERE id = %s", (row,)),
        )
        for statement, params in refused_before:
            with pytest.raises(psycopg.errors.RaiseException):
                admin.execute(statement, params)
        admin.execute("UPDATE hub.audit_read_wait SET chained_seq = 7 WHERE id = %s", (row,))
        for statement, params in (
            ("UPDATE hub.audit_read_wait SET chained_seq = 8 WHERE id = %s", (row,)),
            ("UPDATE hub.audit_read_wait SET chained_seq = NULL WHERE id = %s", (row,)),
            ("DELETE FROM hub.audit_read_wait WHERE id = %s", (row,)),
        ):
            with pytest.raises(psycopg.errors.RaiseException):
                admin.execute(statement, params)
        assert admin.execute("SELECT chained_seq FROM hub.audit_read_wait WHERE id = %s", (row,)).fetchone() == (7,)
