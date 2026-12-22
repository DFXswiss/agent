"""U-HUB-schema (R-0.2, R-2.10, R-5.3, R-11.9, R-12.2, R-14.7): the hub schema equals 02-data-model.md section 2.

The expectation table below is written from the specification, not from the migration: every table of section 2.1-
2.9 with its exact column names and types in order. An extra column (for example one that would hold confidential
plaintext), a missing one, a project or pull-request table fails the test. Further checks: append-only triggers on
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
from tests.platform.hub.conftest import HubDatabase

MIGRATIONS = Path(agent_hub.db.__file__).parent / "migrations"

U = "uuid"
T = "text"
TS = "timestamp with time zone"
B = "bytea"
BOOL = "boolean"
INT = "integer"
SI = "smallint"
BI = "bigint"
J = "jsonb"
R = "real"
A = "ARRAY"
N = "numeric"

EXPECTED: dict[str, list[tuple[str, str]]] = {
    # `version` is widened to bigint by `agent-hub migrate` itself (ADR-504 section 3)
    "schema_version": [("version", BI), ("name", T), ("checksum", T), ("applied_at", TS)],
    # 2.1
    "principal": [("id", U), ("kind", T), ("created_at", TS), ("disabled_at", TS)],
    "user_identity": [
        ("user_id", U),
        ("kem_pub", B),
        ("sig_pub", B),
        ("recovery_id", T),
        ("created_at", TS),
        ("id_sig", B),
        ("id_invite_seq", INT),
    ],
    "user_settings": [
        ("user_id", U),
        ("model_access", T),
        ("model_id", T),
        ("locale", T),
        ("updated_at", TS),
        ("fallback_own_to_dfx", BOOL),  # KOR-50, migration 0025 (ADR-081)
        ("fallback_operator_to_platform", BOOL),
        ("theme", T),  # WM-04, migration 20261211172650_user_theme (ADR-906 section 10)
        # the notification preferences of work management (ADR-906 section 9, migration 20261211180947_work_watchers)
        ("work_notifications", J),
        ("subagent_model_id", T),  # ADR-1032, migration 20261212110636_subagent_model: the model of the subagents
    ],
    "identity_bundle": [("user_id", U), ("slot", T), ("ct", B), ("updated_at", TS)],
    # the hosted orchestrator of a user (ADR-320, migration 0053)
    "hosted_orchestrator": [("user_id", U), ("task_id", U), ("created_at", TS)],
    # the user's hosted orchestrators, one row per task (ADR-432 section 7, migration 0088_hosted_orchestrator_tasks)
    "hosted_orchestrator_task": [("task_id", U), ("user_id", U), ("created_at", TS), ("number", INT)],
    "passkey": [
        ("credential_id", B),
        ("user_id", U),
        ("public_key", B),
        ("sign_count", BI),
        ("transports", A),
        ("prf_seen", BOOL),
        ("created_at", TS),
        ("last_used_at", TS),
        ("removed_at", TS),
    ],
    # the approval passkeys of deploy approvals (migration 20261216011500_approval_passkey, ADR-849 section 5)
    "approval_passkey": [
        ("credential_id", B),
        ("user_id", U),
        ("public_key", B),
        ("sign_count", BI),
        ("created_at", TS),
        ("retired_at", TS),
    ],
    # the deploy targets of a workgroup and their sealed mailbox (migration 20261219165955_deploy_mailbox, ADR-849
    # sections 3 and 4): public keys, the people to ask and a record sealed under the workgroup key; the mailbox is
    # append-only
    "deploy_target": [
        ("id", U),
        ("org_id", U),
        ("wg_id", U),
        ("device_sig", T),
        ("device_kem", B),
        ("reader_kem", B),
        ("ask", A),
        ("version", INT),
        ("epoch", INT),
        ("header_text", T),
        ("ct", B),
        ("sig", B),
        ("created_by", U),
        ("created_at", TS),
        ("updated_by", U),
        ("updated_at", TS),
        ("retired_by", U),
        ("retired_at", TS),
        ("refused_at", TS),
    ],
    "deploy_entry": [
        ("target_id", U),
        ("seq", BI),
        ("id", U),
        ("org_id", U),
        ("wg_id", U),
        ("kind", T),
        ("request", T),
        ("fingerprint", T),
        ("not_after", TS),
        ("deployed", T),
        ("by_user", U),
        ("entry", T),
        ("received_at", TS),
    ],
    "ceremony": [
        ("id", U),
        ("kind", T),
        ("challenge", B),
        ("user_id", U),
        ("invite_id", T),
        ("hub_value", B),
        ("created_at", TS),
        ("expires_at", TS),
        ("used_at", TS),
        ("pairing_id", U),  # KOR-24, migration 0010
    ],
    "browser_session": [
        ("key_id", T),
        ("user_id", U),
        ("credential_id", B),
        ("public_key", B),
        ("statement", T),
        ("created_at", TS),
        ("expires_at", TS),
        ("ended_at", TS),
        ("pairing_id", U),  # KOR-24, migration 0010
    ],
    # delegated agent access (KOR-24, ADR-056, migration 0010)
    "agent": [
        ("id", U),
        ("user_id", U),
        ("kem_pub", B),
        ("sig_pub", B),
        ("state", T),
        ("bundle_ct", B),
        ("label_ct", B),
        ("claim_hash", B),
        ("claim_misses", INT),
        ("source", T),
        ("source_net", T),
        ("created_at", TS),
        ("expires_at", TS),
        ("confirmed_at", TS),
        ("claimed_at", TS),
        ("last_used_at", TS),
        ("revoked_at", TS),
        ("replaces", U),
        ("remote", BOOL),  # KOR-42, migration 0017
        ("nonce", B),
        ("handover_ct", B),
        ("own_identity", BOOL),  # KOR-57, migration 0026 (ADR-082)
        ("held_identity", BOOL),
        ("gen", INT),
        ("cert", B),
        ("user_ct", B),
        ("session_id", U),
        ("revoked_reason", T),
        ("device_id", U),  # KOR-57, migration 0032 (ADR-082 section 6)
        ("device_sig", B),
        ("handover_sig", B),
        ("vm_claim", T),  # ADR-320 section 4, migration 20261212103500_orchestrator_vm_claim
        ("vm_claim_at", TS),
        ("vm_claim_outcome", T),
        ("vm_claim_missing_since", TS),
    ],
    # the owner of the key, for the export (rule E-66, migration 20261210092541_removed_archives)
    "request_nonce": [("key_id", T), ("nonce", T), ("seen_at", TS), ("owner_kind", T), ("owner_id", U)],
    "device": [
        ("id", U),
        ("kind", T),
        ("kem_pub", B),
        ("sig_pub", B),
        ("owner_org", U),
        ("state", T),
        ("enrolled_at", TS),
        ("certified_seq", INT),
        ("agent_version", T),
        ("os", T),
        ("arch", T),
        ("capacity", J),
        ("updated_at", TS),
        ("features", A),
        ("offline_since", TS),  # KOR-58, migration 0031 (ADR-087)
        ("name_hint", T),  # migration 0049: the hardware name the runner proposes
        # migration 0091_device_placement_pause: a platform operator closed the device for new sessions
        ("placement_paused_at", TS),
        ("placement_paused_by", U),
        ("placement_pause_reason", T),
        # migration 20261210092700_device_load: the copy of the device's newest load measurement (ADR-819 section 3)
        ("load_score", SI),
        ("load_measured_at", TS),
        # migration 20261212091414_device_retirement: a platform operator retired the device for good (ADR-1006)
        ("retired_at", TS),
        ("retired_by", U),
        ("retire_reason", T),
        # migration 20261214092727_device_vm_class: the stored class of the device (ADR-1085 D15)
        ("vm_class", T),
        # migration 20261215141500_device_runner_version: the runner version of the last connection (E-89, ADR-1299)
        ("runner_version", INT),
        # migration 20261221172355_device_runner_below_since: since when its runner is below the minimum (ADR-1299)
        ("runner_below_since", TS),
        # migration 20261222145000_device_free_figure: the copy of the newest free figure (ADR-2020 D-2020-15)
        ("free_milli", SI),
        ("free_binding", T),
    ],
    # the append-only history of the load measurements (migration 20261210092700_device_load, 02-data-model.md
    # section 2.8), with the free figure of each (migration 20261222145000_device_free_figure)
    "device_load": [
        ("device_id", U),
        ("measured_at", TS),
        ("cpu_use_pct", SI),
        ("memory_use_pct", SI),
        ("score", SI),
        ("free_milli", SI),
        ("free_binding", T),
        ("free_cpu_milli", SI),
        ("free_memory_milli", SI),
        ("free_disk_milli", SI),
    ],
    "device_presence": [
        ("device_id", U),
        ("hub_instance", T),
        ("connected_at", TS),
        ("last_heartbeat_at", TS),
        ("inbox_drained", A),  # migration 0063_device_pull_epochs: the scopes the device's last pull drained
        ("disconnected_at", TS),  # migration 0095_device_presence_kept: when the row's connection ended
        # migration 20261215141500_device_runner_version: the connection's runner version was judged (E-89)
        ("runner_reported", BOOL),
    ],
    # the newest VM start queue of a device (VM-QUEUE, migration 0068_device_vm_queue, 02-data-model.md section 2.8)
    "device_vm_queue": [("device_id", U), ("ts", TS), ("counts", J), ("entries", J)],
    "device_enrollment": [("invite_id", T), ("device_id", U), ("request", J), ("created_at", TS), ("certified_at", TS)],
    "invite": [
        ("id", T),
        ("scope", T),
        ("kind", T),
        ("org_id", U),
        ("log_seq", INT),
        ("created_by", U),
        ("created_at", TS),
        ("expires_at", TS),
        ("registered_user", U),
        ("registered_at", TS),
        ("used_at", TS),
        ("used_by", U),
        ("revoked_at", TS),
        ("package_ct", B),
        ("pk_inv", B),  # migration 0007 (KOR-01, ADR-043)
    ],
    # 2.2
    "org": [
        ("id", U),
        ("private", BOOL),
        ("platform_access", BOOL),
        ("default_wg", U),
        ("created_by", U),
        ("created_at", TS),
        ("log_head_seq", INT),
        ("log_head_hash", T),
        ("rotation_pending", J),
        ("platform_access_grant", BOOL),  # 0023 (ADR-079)
    ],
    "membership_entry": [
        ("org_id", U),
        ("seq", INT),
        ("entry_text", T),
        ("entry_hash", T),
        ("type", T),
        ("by_id", U),
        ("subject_id", U),
        ("received_at", TS),
    ],
    "platform_entry": [
        ("seq", INT),
        ("entry_text", T),
        ("entry_hash", T),
        ("type", T),
        ("subject_id", U),
        ("received_at", TS),
    ],
    "org_member": [
        ("org_id", U),
        ("principal_id", U),
        ("kind", T),
        ("role", T),
        ("joined_seq", INT),
        ("removed_seq", INT),
        ("consented", BOOL),
    ],
    # every membership of a member, one row per join (a projection of the log, the device capacity chart)
    "org_member_span": [
        ("org_id", U),
        ("principal_id", U),
        ("kind", T),
        ("joined_seq", INT),
        ("removed_seq", INT),
    ],
    # the cursor of the one-time fill of the membership spans (migration 20261215074814_org_member_span)
    "org_member_span_fill": [("id", SI), ("after_org", U), ("done", BOOL), ("pending", A)],
    # the totals of an organization's accounts and access the job orgs.access_totals counts (ADR-1811, migration
    # 20261219165512_org_access_totals)
    "org_access_totals": [
        ("org_id", U),
        ("requested_at", TS),
        ("counted_at", TS),
        ("accounts", INT),
        ("admins", INT),
        ("passkeys", INT),
        ("removed_passkeys", INT),
        ("agents", INT),
        ("inactive_agents", INT),
        ("sessions", INT),
        ("org_devices", INT),
        ("platform_devices", INT),
        ("run_at", TS),
        ("run_after", U),
        ("run_counts", J),
    ],
    # `session_vm_cpus`: the cores of the workgroup's session VM (ADR-1085 D5, migration 20261214082227_session_vm_cpus)
    "wg": [
        ("id", U),
        ("org_id", U),
        ("is_default", BOOL),
        ("created_seq", INT),
        ("archived_seq", INT),
        ("session_vm_cpus", INT),
    ],
    "wg_access": [
        ("wg_id", U),
        ("user_id", U),
        ("access", T),
        ("granted_seq", INT),
        ("revoked_seq", INT),
        ("inherited", BOOL),
    ],
    "wg_device": [("wg_id", U), ("device_id", U), ("assigned_seq", INT), ("unassigned_seq", INT)],
    # resource choice (KOR-41, ADR-075, migration 0020)
    "org_device": [("org_id", U), ("device_id", U), ("assigned_seq", INT), ("unassigned_seq", INT)],
    "wg_placement": [("wg_id", U), ("device_id", U), ("vm_id", T), ("set_by", U), ("set_at", TS)],
    # 0048 (HOT-38, ADR-112): a test workgroup runs every task in a VM of its own
    "wg_vm_policy": [("wg_id", U), ("vm_per_task", BOOL), ("set_by", U), ("set_at", TS)],
    # the default combination of a workgroup's new tasks (ADR-1027, migration 20261212110500_agent_combinations)
    "wg_agent_default": [
        ("wg_id", U),
        ("org_id", U),
        ("agent_program", T),
        ("provider_family", T),
        ("access_kind", T),
        ("model_id", T),
        ("set_by", U),
        ("set_at", TS),
    ],
    "platform_role": [("user_id", U), ("role", T), ("granted_seq", INT), ("revoked_seq", INT)],
    "platform_policy": [("name", T), ("on", BOOL), ("seq", INT)],  # 0023 (ADR-079)
    # support (KOR-56, ADR-096, migration 0038)
    "support_person": [("user_id", U), ("active", BOOL), ("name", T), ("changed_at", TS)],
    "support_release": [("wg_id", U), ("org_id", U), ("access", T), ("granted_seq", INT), ("granted_at", TS)],
    "support_access": [("wg_id", U), ("user_id", U), ("granted_seq", INT), ("first_at", TS)],
    "scope_epoch": [("scope", T), ("scope_id", U), ("epoch", INT), ("created_at", TS), ("created_seq", INT)],
    "key_wrap": [
        ("scope", T),
        ("scope_id", U),
        ("epoch", INT),
        ("recipient_id", U),
        ("wrap", B),
        ("wrapped_by", U),
        ("sig", B),
        ("created_at", TS),
    ],
    # 2.3
    "scope_head": [("scope_id", U), ("scope", T), ("seq", BI)],
    "event": [
        ("scope_id", U),
        ("scope_seq", BI),
        ("id", U),
        ("scope", T),
        ("org_id", U),
        ("wg_id", U),
        ("task_id", U),
        ("session_id", U),
        ("author_id", U),
        ("author_kind", T),
        ("kind", T),
        ("ref", T),
        ("epoch", INT),
        ("ts", TS),
        ("lh", INT),
        ("header_text", T),
        ("ct", B),
        ("sig", B),
        ("size", INT),
        ("origin_device_id", U),
        ("origin_seq", BI),
        ("received_at", TS),
    ],
    "device_stream": [("device_id", U), ("last_origin_seq", BI)],
    # receipts of the device outbox (ADR-030, migration 0002)
    "outbox_receipt": [
        ("device_id", U),
        ("origin_seq", BI),
        ("item_kind", T),
        ("item_sha256", B),
        ("status", T),
        ("error", T),
        ("received_at", TS),
    ],
    # 2.4
    "task": [
        ("id", U),
        ("org_id", U),
        ("wg_id", U),
        ("owner_id", U),
        ("state", T),
        ("state_reason", T),
        ("created_at", TS),
        ("state_at", TS),
        ("last_activity_at", TS),
        ("closed_at", TS),
        ("placement_device_id", U),  # KOR-41, migration 0020
        ("placement_vm_id", T),
        ("github_identity", U),  # KOR-47, migration 0022
        ("model_consent", BOOL),  # KOR-50, migration 0025 (ADR-081)
        ("agent_profile", J),  # KOR-51, migration 0036 (ADR-094)
        ("number", BI),  # KOR-52, migration 0037 (ADR-095)
        ("analysis", J),  # KOR-53, migration 0039 (ADR-097)
        ("status", T),  # KOR-77, migration 0044 (ADR-107)
        ("urgency", T),
        ("assignee_id", U),
        ("topic_id", U),
        ("request_operation_id", U),  # ADR-351, migration 0054
        ("completed_by", T),  # HOT-53, migration 0058: who booked a closed task as completed
        ("model_id", T),  # ADR-641, migration 0094_task_model: the model chosen for the task
        ("moved_at", TS),  # ADR-631, migration 0103_task_move_marks: the cooldown of capacity.rebalance
        ("move_after_turn", TS),
        # ADR-906 section 1, migration 20261211180655_workflows: the own status in the workflow of the task's topic
        # (NULL: the default status of the category), the resolution and the time of the last status change
        ("status_id", U),
        ("resolution_id", U),
        ("status_at", TS),
        ("handling", T),  # ADR-1012, migration 20261212092241_task_handling: todo, session or orchestrator
        ("model_by_role", BOOL),  # the same migration: the hub stored the role model as the task's model
        # the type, the parent and the colour of an epic (ADR-906 section 2, migration 20261212172315_issue_types)
        ("issue_type", T),
        ("type_id", U),
        ("parent_id", U),
        ("color", T),
        # the original and the remaining time estimate in seconds (ADR-906 section 9, migration
        # 20261214072516_work_logs)
        ("estimate_seconds", INT),
        ("remaining_seconds", INT),
        # the rank in the one order of the organization (ADR-906 section 3, migration 20261214072649_boards)
        ("rank", T),
        # the sprint and the story points (ADR-906 section 4, migration 20261216091619_sprints)
        ("sprint_id", U),
        ("points", INT),
        # the start and the due date (ADR-906 section 5, migration 20261216091853_work_dates)
        ("start_date", "date"),
        ("due_date", "date"),
    ],
    # the due days the job reached, the record of "once" and the event of the rules (ADR-906 section 9, migration
    # 20261216091853_work_dates); append-only by grant
    "task_due_day": [("task_id", U), ("day", "date"), ("org_id", U), ("wg_id", U), ("at", TS)],
    # automation rules, their runs, the offers to start an agent and the job's place in the audit chain (ADR-906
    # section 8, migration 20261219174512_automation_rules): IDs, codes, numbers and times; rules and offers are
    # archived or answered, runs only added (E-66)
    "automation_rule": [
        ("id", U),
        ("org_id", U),
        ("topic_id", U),
        ("trigger", T),
        ("trigger_field", T),
        ("condition", J),
        ("actions", J),
        ("state", T),
        ("version", INT),
        ("saved_by", U),
        ("saved_at", TS),
        ("created_by", U),
        ("created_at", TS),
        ("archived_by", U),
        ("archived_at", TS),
        ("since_seq", BI),
    ],
    "automation_run": [
        ("id", U),
        ("rule_id", U),
        ("rule_version", INT),
        ("org_id", U),
        ("wg_id", U),
        ("task_id", U),
        ("trigger", T),
        ("seq", BI),
        ("event_key", T),
        ("chain_id", U),
        ("depth", SI),
        ("outcome", T),
        ("acted_as", U),
        ("at", TS),
    ],
    "automation_offer": [
        ("id", U),
        ("rule_id", U),
        ("run_id", U),
        ("org_id", U),
        ("wg_id", U),
        ("task_id", U),
        ("offered_to", U),
        ("created_at", TS),
        ("state", T),
        ("answered_by", U),
        ("answered_at", TS),
    ],
    "automation_cursor": [
        ("id", SI),
        ("seq", BI),
        ("at", TS),
        ("paused", "boolean"),
        ("held_seq", BI),
        ("held_tries", SI),
    ],
    # the follow of a parent's sub-tasks after its move to another topic, one row per parent (inventory V39, migration
    # 20261222125420_task_follow)
    "task_follow": [
        ("task_id", U),
        ("org_id", U),
        ("wg_id", U),
        ("topic_id", U),
        ("requested_by", U),
        ("requested_at", TS),
        ("state", T),
        ("attempts", INT),
        ("next_at", TS),
        ("finished_at", TS),
        ("reason", T),
        ("frames", BOOL),
        ("generation", BI),
        # the requester of a follow a rule's action caused: the hub, with the rule and the run (WM-14, migration
        # 20261222223457_task_follow_requester)
        ("requested_kind", T),
        ("rule_id", U),
        ("run_id", U),
    ],
    # 2.4.4 the numbering of an org's tasks (KOR-52, migration 0037)
    # ... and the last head of its tasks with how far its heads run ahead of the clock, the source of the rank of a new
    # task (ADR-906 section 3, migration 20261214072649_boards)
    "task_counter": [("org_id", U), ("last", BI), ("rank_last", BI), ("rank_offset", BI)],
    # the combination a task is pinned to (ADR-1027, migration 20261212110500_agent_combinations)
    "task_combination": [
        ("task_id", U),
        ("agent_program", T),
        ("provider_family", T),
        ("access_kind", T),
        ("created_at", TS),
    ],
    # the own combination of a review child of the second program (ADR-1882, migration
    # 20261221084416_session_combination)
    "session_combination": [
        ("session_id", U),
        ("agent_program", T),
        ("provider_family", T),
        ("access_kind", T),
        ("model_id", T),
        ("created_at", TS),
    ],
    "task_transition": [("task_id", U), ("seq", INT), ("state", T), ("reason", T), ("at", TS), ("by_id", U)],
    # links between two tasks (ADR-455 section 4, migration 0082_task_links): IDs, a kind code and a time
    "task_link": [
        ("id", U),
        ("org_id", U),
        ("from_task_id", U),
        ("to_task_id", U),
        ("kind", T),
        ("created_by", U),
        ("created_at", TS),
    ],
    # workflows with their statuses and transitions, the resolutions of an organization and the workflow a topic
    # uses (ADR-906 section 1, migration 20261211180655_workflows): IDs, codes, positions and times; names are sealed
    "workflow": [
        ("id", U),
        ("org_id", U),
        ("version", INT),
        ("created_by", U),
        ("created_at", TS),
        ("archived_at", TS),
        ("archived_by", U),
    ],
    "workflow_status": [
        ("id", U),
        ("workflow_id", U),
        ("org_id", U),
        ("category", T),
        ("position", INT),
        ("category_default", BOOL),
        ("archived_at", TS),
        ("archived_by", U),
        ("move_to", U),
    ],
    "workflow_transition": [
        ("id", U),
        ("workflow_id", U),
        ("org_id", U),
        ("from_status_id", U),
        ("to_status_id", U),
        ("conditions", J),
        ("position", INT),
        ("archived_at", TS),
    ],
    "resolution": [
        ("id", U),
        ("org_id", U),
        ("position", INT),
        ("created_by", U),
        ("created_at", TS),
        ("archived_at", TS),
    ],
    "topic_workflow": [
        ("topic_id", U),
        ("org_id", U),
        ("workflow_id", U),
        ("mapping", J),
        ("updated_by", U),
        ("updated_at", TS),
    ],
    # own issue types, the types a topic offers and the keys of a topic (ADR-906 section 2, migration
    # 20261212172315_issue_types): IDs, codes, numbers and times; the name of a type and a key prefix are sealed
    "issue_type": [
        ("id", U),
        ("org_id", U),
        ("level", T),
        ("icon", T),
        ("color", T),
        ("created_by", U),
        ("created_at", TS),
        ("archived_at", TS),
    ],
    "topic_type": [
        ("id", U),
        ("topic_id", U),
        ("org_id", U),
        ("issue_type", T),
        ("type_id", U),
        ("position", INT),
        ("hidden_at", TS),
    ],
    "topic_key_counter": [
        ("topic_id", U),
        ("org_id", U),
        ("last", BI),
        ("adopted", INT),
        ("started_by", U),
        ("started_at", TS),
    ],
    "task_key": [
        ("topic_id", U),
        ("number", BI),
        ("task_id", U),
        ("org_id", U),
        ("assigned_at", TS),
        ("ended_at", TS),
    ],
    # the boards of a topic with their columns and status map (ADR-906 section 3, migration 20261214072649_boards):
    # IDs, codes, numbers and times; the names of a board and its columns and its quick filters are sealed
    "board": [
        ("id", U),
        ("org_id", U),
        ("topic_id", U),
        ("mode", T),
        ("swimlane", T),
        ("position", INT),
        ("version", INT),
        ("created_by", U),
        ("created_at", TS),
        ("updated_by", U),
        ("updated_at", TS),
        ("archived_at", TS),
        # the unit the board counts in (ADR-906 section 4, migration 20261216091619_sprints)
        ("estimate_unit", T),
    ],
    "board_column": [
        ("id", U),
        ("board_id", U),
        ("org_id", U),
        ("position", INT),
        ("wip_max", INT),
        ("archived_at", TS),
    ],
    "board_column_status": [
        ("id", U),
        ("board_id", U),
        ("column_id", U),
        ("org_id", U),
        ("status_id", U),
        ("category", T),
        ("added_at", TS),
        ("ended_at", TS),
    ],
    # the sprints of a Scrum board (ADR-906 section 4, migration 20261216091619_sprints): IDs, codes, numbers, UTC days
    # and times; the name and goal of a sprint are sealed; a planned sprint is archived, a closed one stays (E-66)
    "sprint": [
        ("id", U),
        ("org_id", U),
        ("board_id", U),
        ("number", INT),
        ("state", T),
        ("start_date", "date"),
        ("end_date", "date"),
        ("started_at", TS),
        ("started_by", U),
        ("completed_at", TS),
        ("completed_by", U),
        ("created_by", U),
        ("created_at", TS),
        ("archived_at", TS),
        ("archived_by", U),
    ],
    # the tasks a person pinned to the top of "Who started whom" (ADR-715, migration 0096_task_pins): IDs and the
    # times; an unpin ends the row, the hub does not delete it (E-66)
    "task_pin": [
        ("id", U),
        ("user_id", U),
        ("task_id", U),
        ("org_id", U),
        ("pinned_at", TS),
        ("unpinned_at", TS),
    ],
    # who watches a task and whom a text of a task mentions (ADR-906 section 9, migration
    # 20261211180947_work_watchers): IDs, a source code and times; a watch is ended, never deleted (E-66)
    "task_watcher": [
        ("id", U),
        ("task_id", U),
        ("org_id", U),
        ("user_id", U),
        ("since", TS),
        ("source", T),
        ("ended_at", TS),
        ("ended_by", U),
    ],
    "task_mention": [
        ("id", U),
        ("org_id", U),
        ("task_id", U),
        ("event_id", U),
        ("user_id", U),
        ("by_id", U),
        ("at", TS),
    ],
    # the work logs of a task (ADR-906 section 9, migration 20261214072516_work_logs): IDs, seconds and times; a log
    # is voided or replaced, never changed or deleted (E-66)
    "work_log": [
        ("id", U),
        ("org_id", U),
        ("task_id", U),
        ("user_id", U),
        ("started_at", TS),
        ("seconds", INT),
        ("created_at", TS),
        ("created_by", U),
        ("voided_at", TS),
        ("voided_by", U),
        ("replaces_id", U),
    ],
    # the hub's supervision of a task's unfinished pull request work (ADR-1490, migration
    # 20261217164326_task_supervision), append-only
    "task_supervision": [
        ("id", U),
        ("org_id", U),
        ("task_id", U),
        ("session_id", U),
        ("event", T),
        ("key", T),
        ("person_at", TS),
        ("heads", J),
        ("wake_id", U),
        ("reason", T),
        ("at", TS),
    ],
    # KOR-39, migration 0011 (ADR-076): the attention record of a task, a projection
    "task_attention": [
        ("task_id", U),
        ("org_id", U),
        ("wg_id", U),
        ("owner_id", U),
        ("category", T),
        ("reason", T),
        ("ref_kind", T),
        ("ref_id", U),
        ("since", TS),
        ("seq", INT),
        ("subagents_total", INT),
        ("subagents_active", INT),
        ("updated_at", TS),
        ("wait_until", TS),  # KOR-50, migration 0025 (ADR-081)
        ("asked_since", TS),  # ADR-076 addendum 2026-12-14, migration 20261214195512_open_questions
    ],
    "session": [
        ("id", U),
        ("task_id", U),
        ("org_id", U),
        ("wg_id", U),
        ("owner_id", U),
        ("device_id", U),
        ("vm_id", T),
        ("parent_session_id", U),
        ("origin_operation_id", U),
        ("depth", INT),
        ("state", T),
        ("state_reason", T),
        ("model_access", T),
        ("model_id", T),
        ("agent_kind", T),
        ("agent_version", T),
        ("estimate_ms", INT),
        ("created_at", TS),
        ("ready_at", TS),
        ("first_working_at", TS),
        ("ended_at", TS),
        ("context_restore", T),
        ("context_reason", T),
        ("not_before", TS),  # KOR-41, migration 0020
        ("github_identity", U),  # KOR-47, migration 0022
        ("wait_until", TS),  # KOR-50, migration 0025 (ADR-081)
        ("dfx_choice", BOOL),
        ("wait_at", TS),
        ("triggered_by", U),  # KOR-46
        ("interrupted_at", TS),  # KOR-58, migration 0031 (ADR-087)
        ("interruption_ended_at", TS),
        ("failover_of", U),
        ("redeliver_event_id", U),
        ("restore_object", U),
        ("orchestrator_at", TS),  # KOR-57, migration 0032 (ADR-082 section 6)
        ("agent_profile", J),  # KOR-51, migration 0036 (ADR-094)
        ("agent_path", T),  # KOR-52, migration 0037 (ADR-095)
        ("local_session", BOOL),  # LCL-01, migration 0050 (ADR-308)
        ("recovery_of", U),  # HOT-51, migration 0059 (ADR-371)
        ("recovery_cause", T),
        ("recovery_attempt", SI),
        ("placed_at", TS),
        ("local_seen_at", TS),  # migration 0065: the last call of a local session's starter's agent (ADR-308)
        ("local_control", T),  # migration 0065: a control kept for that call
        ("draft_missing_since", TS),  # DRAFT-PR, migration 0066_pr_missing: the "no PR" mark of the session's task
        ("github_wait_until", TS),  # HOT-52, migration 0074 (ADR-370)
        ("github_wait_at", TS),
        ("bound_family", T),  # ADR-791, migration 0101_session_model_binding: the session's provider family
        ("bound_model_id", T),  # and its model, both fixed for its lifetime
        ("release_requested_at", TS),  # ADR-631, migration 0103_task_move_marks: the mark release_requested
        ("release_closed_at", TS),
        ("release_target", U),
        ("release_cut", BOOL),
        ("release_event_id", U),
        ("release_outcome", T),
        ("release_need_mib", INT),
        ("moved_from", U),
        ("outside_claimed_at", TS),  # ADR-775 section 3, migration 0108_outside_claims (LOKI-02)
        ("outside_claim_position", BI),
        # ADR-818 section 5, migration 20261210100511_access_orders: the model a subagent asked for
        ("requested_model", T),
        # ADR-064 section 1a, migration 20261210234751_context_overflow_fallback: the facts of a too-long conversation
        ("overflow_at", TS),
        ("compaction_started_at", TS),
        ("compaction_finished_at", TS),
        ("turn_failed_at", TS),
        ("turn_finished_at", TS),
        ("answered_at", TS),
        ("context_fact_received_at", TS),
        # FIX-02 amendment 2026-12-11, migration 20261210235036_retry_wait: when a turn a model error ended goes on
        ("retry_wait_until", TS),
        ("retry_wait_at", TS),
        # ADR-1012 section 4, migration 20261212092241_task_handling: the requested model is the executor model the hub
        # chose for a subagent of an orchestrator task at any depth, a preference
        ("requested_by_role", BOOL),
        # ADR-1032 section 2, migration 20261212110636_subagent_model: the model a child took from the owner's setting
        ("subagent_setting_model", T),
        # migration 20261215151500_session_retry_of (#1310): for the hub's next attempt of a child a device refused
        # with `capacity_exhausted` before it worked, the first child of the chain; NULL for every other session
        ("retry_of", U),
        # V57, migration 20261222182519_session_active_order: the newest transition's received_at, else created_at
        ("active_at", TS),
    ],
    # 2.4.2 context checkpoints and pull-request links (KOR-33, ADR-072)
    "context_object": [
        ("id", U),
        ("org_id", U),
        ("wg_id", U),
        ("task_id", U),
        ("session_id", U),
        ("author_id", U),
        ("state", T),
        ("chunks", INT),
        ("size", BI),
        ("epoch", INT),
        ("digest", T),
        ("manifest_text", T),
        ("sig", B),
        ("created_at", TS),
        ("updated_at", TS),
        ("completed_at", TS),
        ("kind", T),  # KOR-43, migration 0024
        ("released_at", TS),  # ADR-631 section 8, migration 0105_handed_runs: a workspace copy no longer used (E-66)
    ],
    "context_chunk": [("object_id", U), ("chunk_index", INT), ("ct", B), ("sha256", B)],
    # failed starts from a checkpoint (migration 0073_context_start_failures)
    "context_start_failure": [("session_id", U), ("task_id", U), ("object_id", U), ("failed_at", TS)],
    # instructions of a child on another device than its parent (ADR-631 section 7, migration 0104_child_prompts)
    "child_prompt": [
        ("operation_id", U),
        ("session_id", U),
        ("routed_at", TS),
        ("accepted_at", TS),
        ("refusal", T),
    ],
    "child_jobs": [("id", U), ("session_id", U), ("reported_at", TS), ("ended_at", TS)],
    # 2.4.5 attachments of prompts (ATT-01, ADR-109, migration 0045)
    "attachment_object": [
        ("id", U),
        ("org_id", U),
        ("wg_id", U),
        ("author_id", U),
        ("state", T),
        ("chunks", INT),
        ("size", BI),
        ("digest", T),
        ("created_at", TS),
        ("updated_at", TS),
        ("completed_at", TS),
    ],
    "attachment_chunk": [("object_id", U), ("chunk_index", INT), ("ct", B), ("sha256", B)],
    "pr_link": [
        ("wg_id", U),
        ("epoch", INT),
        ("tag", T),
        ("task_id", U),
        ("session_id", U),
        ("created_at", TS),
        ("sealed", T),  # KOR-48, migration 0028: the AEAD body naming the pull request (04-crypto.md section 4.11a)
        ("linked_by", U),  # KOR-48, migration 0028: the user who linked it by its address
        ("outcome", T),  # HOT-53, migration 0058: what became of it (merged, closed)
        ("outcome_at", TS),
        ("outcome_seen_at", TS),
        # PR-AGE-RESPONSIBLE, migration 20261214115742_pr_link_assignee: the person a member set for the link by hand
        ("assignee_id", U),
    ],
    # ADR-608, migration 0093_pr_watch: the merge state of a link and the conflict notice that waits for a session
    "pr_link_watch": [
        ("wg_id", U),
        ("epoch", INT),
        ("tag", T),
        ("state", T),
        ("conflict_key", T),
        ("checked_at", TS),
        ("polled_at", TS),
        ("conflict_since", TS),
        ("told_key", T),
        ("told_at", TS),
        ("told_session_id", U),
        ("conflict_at", TS),  # hub migration 20261212151132_pr_watch_bound (ADR-608 amendment 2026-12-12)
        ("reason", T),
        ("text_codes", A),  # hub migration 20261214113029_pr_watch_text (owner decision 2026-12-14)
        ("text_at", TS),
        # hub migration 20261221213001_pr_watch_pull (ADR-1316 P3): the link's core pull request, for the reader's state
        ("repo_id", U),
        ("number", INT),
        ("text_mark", T),  # the same migration: the reader's state the last judgement of the text was asked under
    ],
    "pr_link_notice": [
        ("wg_id", U),
        ("epoch", INT),
        ("tag", T),
        ("task_id", U),
        ("conflict_key", T),
        ("sealed", T),
        ("created_at", TS),
    ],
    # ADR-650, migration 0081_pr_involvement: who took part in a pull request
    "pr_involvement": [
        ("id", U),
        ("wg_id", U),
        ("epoch", INT),
        ("tag", T),
        ("task_id", U),
        ("session_id", U),
        ("user_id", U),
        ("role", T),
        ("sealed", T),
        ("at", TS),
        ("created_at", TS),
    ],
    "session_transition": [
        ("session_id", U),
        ("seq", INT),
        ("state", T),
        ("reason", T),
        ("at", TS),
        ("received_at", TS),
        ("reported_by", U),
    ],
    # ADR-631, migration 0103_task_move_marks: every release request and its answer, kept for good (E-66)
    "session_release": [
        ("session_id", U),
        ("seq", INT),
        ("kind", T),
        ("at", TS),
        ("requested_at", TS),
        ("target", U),
        ("cut", BOOL),
        ("event_id", U),
        ("need_mib", INT),
        ("outcome", T),
        ("closed_at", TS),
    ],
    # the model access the hub decided for a session (ADR-818, migration 20261210100509_access_decisions): its current
    # order,
    # and the append-only log of the decisions with their candidates; IDs, keys, figures and times
    "session_access": [
        ("session_id", U),
        ("seq", INT),
        ("kind", T),
        ("source", T),
        ("key", T),
        ("wait", J),
        ("cause", J),
        ("applied", BOOL),
        ("decided_at", TS),
        ("placed_at", TS),
    ],
    "access_decision": [
        ("id", U),
        ("session_id", U),
        ("seq", INT),
        ("org_id", U),
        ("device_id", U),
        ("trigger", T),
        ("kind", T),
        ("source", T),
        ("chosen", T),
        ("wait", J),
        ("reason", T),
        ("candidates", J),
        ("applied", BOOL),
        ("decided_at", TS),
    ],
    # what the runners observed of the model accesses and the limits the hub keeps from it (ADR-818 section 6,
    # migration 20261210100510_access_limits): IDs, access keys, status codes, model IDs and times
    "access_observation": [
        ("id", U),
        ("session_id", U),
        ("seq", INT),
        ("org_id", U),
        ("device_id", U),
        ("access_key", T),
        ("status", T),
        ("model", T),
        ("effect", T),
        ("at", TS),
        ("received_at", TS),
        ("retry_after", INT),  # FIX-02 amendment 2026-12-11, migration 20261210235036_retry_wait
        ("record_version", INT),  # ADR-818 section 6 amendment 2026-12-14, 20261214165218_observation_record_version
    ],
    "access_limit": [
        ("id", U),
        ("access_key", T),
        ("kind", T),
        ("model", T),
        ("identity", T),
        ("at", TS),
        ("until", TS),
        ("ended_at", TS),
        ("org_id", U),
        ("session_id", U),
        ("device_id", U),
        ("created_at", TS),
        ("reason", T),  # migration 20261210100511_access_orders: the reason of a runner's refusal (`access_refused`)
        ("ended_by", T),  # migration 20261214163844_access_limit_ended_by: the newer fact that set `ended_at`
    ],
    # the holds of main sessions by their task's urgency (ADR-1148 section 6, migration 20261214121724_urgency_hold):
    # IDs, codes, figures and times
    "urgency_hold": [
        ("id", U),
        ("session_id", U),
        ("task_id", U),
        ("org_id", U),
        ("urgency", T),
        ("threshold", R),
        ("variant", T),
        ("free_percent", R),
        ("measured_at", TS),
        ("held_at", TS),
        ("released_at", TS),
        ("release_cause", T),
        ("release_percent", R),
    ],
    # the figure of an organization per variant as the hub last computed it for the holds (ADR-1148 section 7,
    # migration 20261215092422_urgency_figure): an ID, a code, a figure and times
    "urgency_figure": [
        ("org_id", U),
        ("variant", T),
        ("free_percent", R),
        ("measured_at", TS),
        ("computed_at", TS),
    ],
    "vm": [
        ("id", T),
        ("device_id", U),
        ("wg_id", U),
        ("state", T),
        ("golden_version", T),
        ("cpus", INT),
        ("memory_mib", INT),
        ("disk_gib", INT),
        ("created_at", TS),
        ("state_at", TS),
        # 0035 (KOR-70, ADR-093): the switch to the newest golden
        ("upgrade", J),
        ("replaced_by", T),
        ("switch_requested_at", TS),
        ("switch_requested_by", U),
        # 20261220024000_vm_taken_at (#1855): when the VM got its workgroup
        ("taken_at", TS),
    ],
    # 2.5
    "operation": [
        ("id", U),
        ("org_id", U),
        ("wg_id", U),
        ("task_id", U),
        ("session_id", U),
        ("device_id", U),
        ("actor_id", U),
        ("type", T),
        ("state", T),
        ("error_code", T),
        ("retryable", BOOL),
        ("dedupe_epoch", INT),
        ("dedupe_tag", T),
        ("duplicate_of", U),
        ("attempt", INT),
        ("params_event_id", U),
        ("result_event_id", U),
        ("created_at", TS),
        ("decided_at", TS),
        ("started_at", TS),
        ("finished_at", TS),
        ("github_identity", U),  # KOR-47, migration 0022
        ("triggered_by", U),
        ("handed_to", U),  # ADR-631 section 8, migration 0105_handed_runs: a test run handed to another device
        ("handed_object", U),
        ("handed_mib", INT),
        ("executor_id", U),  # ADR-538 step P1, migration 20261210111730_central_executor
        ("boot_key", B),  # ADR-538 section 4b point 1, migration 20261216063512_operation_handover
        ("boot_sig", B),
    ],
    # ADR-631 section 8, migration 0105_handed_runs: CI checks handed to a device with room
    "ci_handover": [
        ("id", U),
        ("org_id", U),
        ("wg_id", U),
        ("task_id", U),
        ("session_id", U),
        ("source_id", U),
        ("target_id", U),
        ("object_id", U),
        ("memory_mib", INT),
        ("state", T),
        ("cancel", T),
        ("outcome", J),
        ("started_at", TS),
        ("created_at", TS),
        ("updated_at", TS),
    ],
    "operation_transition": [
        ("operation_id", U),
        ("seq", INT),
        ("state", T),
        ("error_code", T),
        ("at", TS),
        ("by_id", U),
    ],
    "dedupe_slot": [("wg_id", U), ("epoch", INT), ("tag", T), ("operation_id", U), ("expires_at", TS)],
    # ADR-1145, migration 20261214181503_review_claims: one live review comment of a kind per pull request, head and
    # result; the model of a Review 2 and whether the registration named it (migration
    # 20261219191839_review_claim_model, #1839, #1842)
    "review_claim": [
        ("operation_id", U),
        ("wg_id", U),
        ("epoch", INT),
        ("tag", T),
        ("head", T),
        ("run", T),
        ("defects", INT),
        ("blocks_merge", BOOL),
        ("created_at", TS),
        ("released_at", TS),
        ("model", T),
        ("model_read", BOOL),
    ],
    # 2.6
    "whiteboard_entry": [
        ("id", U),
        ("org_id", U),
        ("level", T),
        ("wg_id", U),
        ("task_id", U),
        ("author_id", U),
        ("created_event_id", U),
        ("latest_event_id", U),
        ("created_at", TS),
        ("updated_at", TS),
        ("deleted", BOOL),
        ("notify", BOOL),
    ],
    "session_ping": [
        ("id", U),
        ("session_id", U),
        ("kind", T),
        ("level", T),
        ("ref", T),
        ("created_at", TS),
        ("delivered_at", TS),
    ],
    "notification": [
        ("id", U),
        ("recipient_id", U),
        ("kind", T),
        ("org_id", U),
        ("wg_id", U),
        ("task_id", U),
        ("ref", T),
        ("created_at", TS),
        ("read_at", TS),
    ],
    # 2.7
    "credential": [
        ("id", U),
        ("owner_id", U),
        ("kind", T),
        ("version", INT),
        ("epoch", INT),
        ("header_text", T),
        ("ct", B),
        ("sig", B),
        ("updated_at", TS),
        ("owner_kind", T),  # KOR-47, migration 0022
        ("created_at", TS),
        ("is_primary", BOOL),
    ],
    # the model-access records sealed only to the central executor (ADR-1027, 20261212104023_central_credential)
    "central_credential": [
        ("id", U),
        ("owner_id", U),
        ("kind", T),
        ("version", INT),
        ("header_text", T),
        ("ct", B),
        ("sig", B),
        ("recipients", A),
        ("created_at", TS),
        ("updated_at", TS),
        ("removed_at", TS),
    ],
    # default GitHub identities of orgs and workgroups (KOR-47, migration 0022)
    "github_default": [("scope", T), ("scope_id", U), ("identity_id", U), ("set_by", U), ("set_at", TS)],
    # the workgroups a company GitHub record is enabled for (ADR-113, migration 0060)
    "github_enablement": [("identity_id", U), ("wg_id", U), ("set_by", U), ("set_at", TS)],
    # production logs (ADR-775, migration 0106_production_logs): the released workgroups and the record of every query
    # the hub ran for a session (the LogQL text and metadata, never a log line)
    "logs_release": [("wg_id", U), ("org_id", U), ("enabled", BOOL), ("set_by", U), ("set_at", TS)],
    # the laptop bridge (ADR-904 stage S4a, migration 20261212012623_host_bridge): the owner's switch and last poll,
    # the releases to workgroups and one row per attempt of a host operation (its sealed answer, never content)
    "host_bridge": [("user_id", U), ("agent_id", U), ("enabled", BOOL), ("switched_at", TS), ("seen_at", TS)],
    "host_release": [("user_id", U), ("wg_id", U), ("org_id", U), ("enabled", BOOL), ("set_at", TS)],
    "host_request": [
        ("operation_id", U),
        ("attempt", INT),
        ("type", T),
        ("org_id", U),
        ("wg_id", U),
        ("task_id", U),
        ("session_id", U),
        ("device_id", U),
        ("owner_id", U),
        ("agent_id", U),
        ("state", T),
        ("outcome", T),
        ("sealed", J),
        ("created_at", TS),
        ("take_by", TS),
        ("taken_at", TS),
        ("finished_at", TS),
    ],
    # auto-merge (ADR-695 section 10, migration 20261211124936_auto_merge): the workgroup switch with its merge
    # account, the setting of a pull-request link and the hub's decision state
    "auto_merge_release": [
        ("wg_id", U),
        ("org_id", U),
        ("enabled", BOOL),
        ("identity_id", U),
        ("set_by", U),
        ("set_at", TS),
    ],
    "pr_link_auto_merge": [
        ("wg_id", U),
        ("epoch", INT),
        ("tag", T),
        ("setting", T),
        ("conditions", J),
        ("set_by", U),
        ("set_at", TS),
        # the core pull request of the link (ADR-695 section 1 amendment of 2026-12-22, migration
        # 20261222193551_pr_link_auto_merge_pull)
        ("repo_id", U),
        ("number", INT),
    ],
    "auto_merge_state": [
        ("wg_id", U),
        ("epoch", INT),
        ("tag", T),
        ("state", T),
        ("reason", T),
        ("head_key", T),
        ("facts_key", T),
        ("attempt", U),
        ("refusals", INT),
        ("updated_at", TS),
        ("restarted", BOOL),  # 20261212055535_auto_merge_restarted
        ("classed", BOOL),  # 20261214104512_auto_merge_classed
        ("dispatched", T),  # 20261214182732_auto_merge_finished
        ("method", T),  # 20261214182732_auto_merge_finished
        ("readied", T),  # 20261214182732_auto_merge_finished
        ("told_key", T),  # 20261214182732_auto_merge_finished
        ("ordered", U),  # 20261214182732_auto_merge_finished
        ("reason_detail", J),  # 20261215194512_auto_merge_read_reasons (ADR-1316 P5)
        ("head_sha", T),  # 20261215213012_core_pull_facts (ADR-1316 P5): the head of the hub's own facts
        ("class_reason", T),  # 20261216021500_auto_merge_class_reason
        ("handed", U),  # 20261219082642_auto_merge_handed (ADR-1660 section 3)
    ],
    # the merge orders of a person (ADR-1433, migration 20261216200512_auto_merge_orders): ended, never deleted
    "auto_merge_order": [
        ("id", U),
        ("org_id", U),
        ("wg_id", U),
        ("person_id", U),
        ("repo", T),
        ("base", T),
        ("until", TS),
        ("set_by", U),
        ("set_at", TS),
        ("ended_by", U),
        ("ended_at", TS),
    ],
    # merge grants, merge requests and the merge freeze (ADR-1660, migration 20261218170000_merge_requests)
    "merge_grant": [
        ("id", U),
        ("org_id", U),
        ("wg_id", U),
        ("person_id", U),
        ("repo", T),
        ("base", T),
        ("release", BOOL),
        ("until", TS),
        ("set_by", U),
        ("set_at", TS),
        ("revoked_by", U),
        ("revoked_at", TS),
    ],
    "merge_request": [
        ("id", U),
        ("org_id", U),
        ("wg_id", U),
        ("repo", T),
        ("number", INT),
        ("base", T),
        ("head_sha", T),
        ("actor_kind", T),
        ("actor_id", U),
        ("origin", T),
        ("grant_id", U),
        ("order_id", U),
        ("policy_version", T),
        ("idempotency_key", T),
        ("state", T),
        ("reason", T),
        ("cancel_requested", BOOL),
        ("attempts", INT),
        ("lease_until", TS),
        ("merge_sha", T),
        ("created_at", TS),
        ("updated_at", TS),
        ("ended_at", TS),
        ("claim_id", U),
        ("enqueued_at", TS),
        ("looked_at", TS),
        ("blockers", A),  # hub migration 20261219171500_merge_request_blockers (ADR-1822)
    ],
    "merge_freeze": [
        ("org_id", U),
        ("frozen", BOOL),
        ("set_by", U),
        ("set_at", TS),
    ],
    # the pinned answer of a session's github.merge (ADR-1905, migration 20261221135740_merge_operation)
    "merge_operation": [
        ("operation_id", U),
        ("wg_id", U),
        ("task_id", U),
        ("actor_id", U),
        ("repo", T),
        ("number", INT),
        ("head_sha", T),
        ("epoch", INT),
        ("tag", T),
        ("answer", J),
        ("at", TS),
    ],
    # the release gate of ADR-1821 (migration 20261219170459_release_approvals): release texts, their approvals and
    # the facts of the release pull request
    "release_request": [
        ("id", U),
        ("request_id", T),
        ("org_id", U),
        ("wg_id", U),
        ("number", INT),
        ("base", T),
        ("head", T),
        ("tree", T),
        ("target", U),
        ("seq", BI),
        ("text", T),
        ("proposal_sig", T),
        ("issued", TS),
        ("not_after", TS),
        ("state", T),
        ("reason", T),
        ("merge_request_id", U),
        ("created_by", U),
        ("created_at", TS),
        ("updated_at", TS),
    ],
    "release_approval": [
        ("id", U),
        ("release_id", U),
        ("org_id", U),
        ("wg_id", U),
        ("person_id", U),
        ("credential_id", B),
        ("fingerprint", T),
        ("signature", T),
        ("at", TS),
    ],
    "release_fact": [
        ("org_id", U),
        ("number", INT),
        ("head_sha", T),
        ("main_sha", T),
        ("merge_sha", T),
        ("parent_base", T),
        ("parent_head", T),
        ("tree", T),
        ("read_at", TS),
        ("read_error", T),
        ("error_at", TS),
    ],
    # the model access decisions a request or a device push leaves for just after its answer (ADR-1191 section 4,
    # migration 20261218193348_access_pending)
    "access_pending": [
        ("occasion", T),
        ("subject", T),
        ("trigger", T),
        ("user_id", U),
        ("kind", T),
        ("record_id", U),
        ("removed", BOOL),
        ("pos", BI),
        ("requested_at", TS),
        ("decided_at", TS),
        ("attempts", INT),
        ("retry_at", TS),
    ],
    # the merge managers of an organization (ADR-1660 amendment of 2026-12-18, migration 20261218190121_merge_managers)
    "merge_manager": [
        ("id", U),
        ("org_id", U),
        ("person_id", U),
        ("set_by", U),
        ("set_at", TS),
        ("ended_by", U),
        ("ended_at", TS),
    ],
    # the person's step confirmations (ADR-1750 gap G1, migration 20261219174500_step_confirmation)
    "step_confirmation": [
        ("id", U),
        ("user_id", U),
        ("agent_id", U),
        ("method", T),
        ("route", T),
        ("target", T),
        ("request_sha256", B),
        ("fields", J),
        ("created_at", TS),
        ("expires_at", TS),
        ("decided_at", TS),
        ("outcome", T),
        ("proven_by", T),
        ("used_at", TS),
    ],
    # the merge constraints the hub keeps of a workgroup (ADR-1316 D-7, migration 20261219132049_wg_merge_constraints)
    "wg_merge_constraints": [
        ("wg_id", U),
        ("org_id", U),
        ("scope_seq", BI),
        ("event_id", U),
        ("passed_verdicts", INT),
        ("verdict_profile", T),
        ("checks_green", BOOL),
        ("github_approvals", INT),
        ("separate_duties", BOOL),
        ("protected_branches", A),
        ("published_kind", T),
        ("published_by", U),
        ("published_at", TS),
        ("disputed_at", TS),
    ],
    # auto-fix of conflicts (ADR-1088 as reworked, migration 20261214082911_pr_auto_fix): a person's setting of a pull
    # request of the central state, the hub's orders and blocked conflicts, and the newest version decided
    "pr_fix_setting": [("pull_id", U), ("org_id", U), ("setting", T), ("set_by", U), ("set_at", TS)],
    "pr_fix": [
        ("id", U),
        ("pull_id", U),
        ("org_id", U),
        ("task_id", U),
        ("head_sha", T),
        ("base_sha", T),
        ("base_ref", T),
        ("state", T),
        ("reason", T),
        ("priority", INT),
        ("text", T),
        ("session_id", U),
        ("started_session_id", U),
        ("error_code", T),
        ("ordered_at", TS),
        ("handed_at", TS),
        ("taken_at", TS),
        ("ended_at", TS),
        ("cleared_at", TS),
        ("notified_at", TS),
        ("checked_at", TS),
        ("settled_at", TS),
    ],
    "pr_fix_state": [("pull_id", U), ("org_id", U), ("version", BI), ("decided_at", TS)],
    # the guard of open pull requests (ADR-1517, migration 20261217203000_core_pull_orders): the hub's orders
    "core_pull_order": [
        ("id", U),
        ("org_id", U),
        ("repo_id", U),
        ("number", INT),
        ("head_sha", T),
        ("task_id", U),
        ("kind", T),
        ("session_id", U),
        ("ordered_at", TS),
        ("delivered_at", TS),
        ("delivered_by", U),
        # the model a notice names for a new Review 2 (ADR-1882 decision 8, migration
        # 20261221221500_core_pull_order_review2): a model number, no personal data
        ("review2_model", T),
    ],
    # the open pull requests of an organization over time (#1831, migration 20261219191842_core_pull_open_history):
    # one snapshot per organization and slot, and its counts per person and workgroup
    "core_pull_open_snapshot": [
        ("id", U),
        ("org_id", U),
        ("slot", TS),
        ("at", TS),
        ("repos", A),
        ("total", INT),
        ("uncounted", INT),
        ("complete", BOOL),
        ("unattributed", INT),
        # the open pull requests older than each bound of the age filter (ADR-1516 section 11, migration
        # 20261222132551_core_pull_open_history_age), null in a snapshot written before it
        ("older_24h", INT),
        ("older_3d", INT),
        ("older_7d", INT),
    ],
    "core_pull_open_person": [
        ("snapshot_id", U),
        ("org_id", U),
        ("slot", TS),
        ("person_id", U),
        ("wg_id", U),
        ("open", INT),
        ("older_24h", INT),
        ("older_3d", INT),
        ("older_7d", INT),
    ],
    # the shadow of the hub's pull request orchestration (ADR-1661, migration 20261218175158_pr_flow_intent)
    "core_pull_intent": [
        ("id", U),
        ("org_id", U),
        ("repo_id", U),
        ("number", INT),
        ("head_sha", T),
        ("kind", T),
        ("key", T),
        ("mode", T),
        ("detail", J),
        ("recorded_at", TS),
    ],
    # the runs of the recorded GitHub writes (ADR-1661 step 5, migration 20261218193540_core_pull_intent_run)
    "core_pull_intent_run": [
        ("id", U),
        ("org_id", U),
        ("key", T),
        ("outcome", T),
        ("ran_at", TS),
    ],
    "log_query": [
        ("operation_id", U),
        ("attempt", INT),
        ("org_id", U),
        ("wg_id", U),
        ("task_id", U),
        ("session_id", U),
        ("owner_id", U),
        ("triggered_by", U),
        ("device_id", U),
        ("logql", T),
        ("range_start", TS),
        ("range_end", TS),
        ("row_limit", INT),
        ("direction", T),
        ("outcome", T),
        ("entries", INT),
        ("started_at", TS),
        ("finished_at", TS),
    ],
    # the public part of a company record that holds a GitHub App (ADR-681, migration 0080_github_app)
    # and the installation the organization chose for it (ADR-1759 section 1, 20261219114809_github_app_installation)
    "github_app": [
        ("identity_id", U),
        ("app_id", BI),
        ("slug", T),
        ("set_by", U),
        ("set_at", TS),
        ("installation_id", BI),
        ("account_id", BI),
        # the second installation of the same App for the central build head read (migration
        # 20261221090532_github_app_head_read_installation, #1890): numbers of GitHub, no personal data
        ("head_read_installation_id", BI),
        ("head_read_account_id", BI),
    ],
    # GitHub's webhooks (ADR-798 addendum 1, migrations 0100_github_webhooks and 0102_github_delivery_sealed): the
    # hub's own secrets, the deliveries
    # with their routed fields only sealed for the platform key, and the daily counters
    "github_hook": [
        ("id", U),
        ("owner", T),
        ("secret", B),
        ("created_at", TS),
        ("created_by", U),
        ("retired_at", TS),
    ],
    "github_delivery": [
        ("seq", BI),
        ("delivery_id", T),
        ("hook_id", U),
        ("event", T),
        ("action", T),
        ("sent_at", TS),
        ("received_at", TS),
        ("epoch", INT),  # migration 0102_github_delivery_sealed
        ("sealed", T),
    ],
    "github_delivery_count": [("day", "date"), ("outcome", T), ("reason", T), ("count", BI)],
    # every accepted delivery of every event completely and in the clear, and the relay's position (ADR-1937 W1,
    # migration 20261221213000_github_delivery_raw)
    "github_delivery_raw": [
        ("seq", BI),
        ("delivery_id", T),
        ("hook_id", U),
        ("event", T),
        ("action", T),
        ("owner", T),
        ("repository", T),
        ("headers", J),
        ("body", B),
        ("size", INT),
        ("digest", B),
        ("received_at", TS),
    ],
    "github_delivery_relay": [("id", SI), ("seq", BI), ("relayed_at", TS)],
    # every start and orderly stop of the hub process (agent_hub.health.restarts, migration 20261222203500_hub_start)
    "hub_start": [
        ("id", U),
        ("kind", T),
        ("at", TS),
        ("version", T),
        ("commit_sha", T),
        ("clean", BOOL),
        ("oom_kill", BI),
    ],
    # the GitHub budgets the central executors report and the words for the webhook alarms (ADR-1051, migration
    # 20261212160512_github_budgets)
    "github_budget_word": [
        ("device_id", U),
        ("identity", T),
        ("resource", T),
        ("rate_limit", INT),
        ("remaining", INT),
        ("reset_at", TS),
        ("seen_at", TS),
        ("received_at", TS),
    ],
    "github_budget_count": [
        ("identity", T),
        ("resource", T),
        ("minute", TS),
        ("rate_limit", INT),
        ("remaining_min", INT),
        ("counted_write", INT),
        ("counted_read", INT),
        ("counted_background", INT),
        ("held_write", INT),
        ("held_read", INT),
        ("held_background", INT),
        ("longest_write", INT),
        ("longest_read", INT),
        ("longest_background", INT),
    ],
    "github_budget_window": [("identity", T), ("resource", T), ("reset_at", TS), ("sessions", A)],
    # the hours of the capacity view and the count of every GitHub quota wait (ADR-1914, 20261221151506_github_capacity)
    "github_budget_hour": [
        ("identity", T),
        ("resource", T),
        ("hour", TS),
        ("rate_limit", INT),
        ("remaining_min", INT),
        ("counted_write", BI),
        ("counted_read", BI),
        ("counted_background", BI),
        ("held_write", BI),
        ("held_read", BI),
        ("held_background", BI),
        ("longest_write", INT),
        ("longest_read", INT),
        ("longest_background", INT),
        ("limit_live", BOOL),
    ],
    "github_limit_change": [("identity", T), ("resource", T), ("at", TS), ("rate_limit", INT)],
    # the executors' reports held until their fold deletes them (ADR-1914 section 2b and gap G6,
    # 20261221151506_github_capacity)
    "github_budget_report": [("id", BI), ("device_id", U), ("received_at", TS), ("budgets", J)],
    # the breakdown per caller, endpoint, outcome and task (ADR-1914 addendum, 20261221151507_github_breakdown)
    "github_call_hour": [
        ("identity", T),
        ("resource", T),
        ("hour", TS),
        ("kind", T),
        ("endpoint", T),
        ("outcome", T),
        ("calls", BI),
    ],
    "github_task_hour": [("identity", T), ("resource", T), ("hour", TS), ("task_id", U), ("calls", BI)],
    "github_quota_wait": [
        ("identity", T),
        ("resource", T),
        ("lane", T),
        ("waits", BI),
        ("longest_s", INT),
        ("first_at", TS),
        ("last_at", TS),
    ],
    "github_app_word": [("device_id", U), ("slug", T), ("events", A), ("received_at", TS)],
    "github_owner_word": [("device_id", U), ("owner", T), ("open_changes", INT), ("received_at", TS)],
    # the central repository overview (ADR-1035, migration 20261212121117_repo_overview): names and pull request
    # bodies only sealed under the workgroup key, states beside an opaque tag
    "repo_watch": [
        ("id", U),
        ("org_id", U),
        ("wg_id", U),
        ("epoch", INT),
        ("sealed", T),
        ("added_by", U),
        ("added_at", TS),
        ("removed_by", U),
        ("removed_at", TS),
        ("read_at", TS),
        ("read_error", T),
        ("read_by", U),
    ],
    "repo_snapshot": [
        ("id", U),
        ("org_id", U),
        ("watch_id", U),
        ("at", TS),
        ("private", BOOL),
        ("open_issues", INT),
        ("ci_develop", T),
        ("ci_staging", T),
        ("ci_main", T),
        ("superseded_at", TS),
    ],
    "repo_item": [
        ("id", U),
        ("org_id", U),
        ("watch_id", U),
        ("tag", T),
        ("at", TS),
        ("state", T),
        ("class", T),
        ("draft", BOOL),
        ("release", BOOL),
        ("counted", BOOL),
        ("ci", T),
        ("mergeable", T),
        ("review", T),
        ("epoch", INT),
        ("sealed", T),
        ("fp", T),
        ("links", J),
        ("superseded_at", TS),
    ],
    "repo_change": [
        ("id", U),
        ("org_id", U),
        ("watch_id", U),
        ("at", TS),
        ("kind", T),
        ("tag", T),
        ("item_id", U),
        ("ref", T),
        ("from_value", T),
        ("to_value", T),
    ],
    # the pull requests of the core repositories, in the clear by the owner's decision (ADR-1137 sections 4 and 8,
    # migration 20261214110324_core_pulls)
    # the facts of auto-merge the hub builds (ADR-1316 P5, migration 20261215213012_core_pull_facts)
    "core_pull_facts": [
        ("repo_id", U),
        ("number", INT),
        ("org_id", U),
        ("head_sha", T),
        ("base_ref", T),
        ("facts", J),
        ("checks_read", BOOL),
        ("merge_sha", T),
        ("failure", T),
        ("built_at", TS),
        ("source_read_at", TS),
    ],
    # the stored decision of a pull request (E-93, ADR-1869 part 1, migration 20261222132748_e93_pull_decision)
    "core_pull_decision": [
        ("repo_id", U),
        ("number", INT),
        ("org_id", U),
        ("head_sha", T),
        ("assessed_sha", T),
        ("verdict", T),
        ("blockers", A),
        ("rule_version", T),
        ("assessed_at", TS),
        ("facts_built_at", TS),
        ("source_changed_at", TS),
    ],
    "core_repo": [
        ("id", U),
        ("org_id", U),
        ("full_name", T),
        ("alias", T),
        ("github_id", BI),
        ("private", BOOL),
        ("default_branch", T),
        ("listed_at", TS),
        ("unlisted_at", TS),
        ("read_at", TS),
        ("read_error", T),
        ("open_issues", INT),
        ("reader", T),
        ("reader_reset_at", TS),
        ("reconcile_seconds", INT),
        # the one-review waiver list of the repository's `.github/pr-guard.json` (ADR-1137 sections 4 and 5, migration
        # 20261214152049_core_repo_one_review)
        ("one_review_authors", A),
        # the reader's newest failed read with GitHub's code, status and words and its budget then (ADR-1316 P5,
        # migration 20261215194512_auto_merge_read_reasons)
        ("read_failure", T),
        ("read_failure_status", INT),
        ("read_failure_words", T),
        ("read_failure_at", TS),
        ("read_failure_remaining", INT),
        ("read_failure_reset_at", TS),
        # a repository read only for the open pull request overview takes no part in coordination (ADR-1516 section 2,
        # migration 20261217195912_pull_overview)
        ("coordinated", BOOL),
        # the start of the newest completed reconciliation (ADR-1490, migration 20261217214854_core_repo_reconciled)
        ("reconciled_at", TS),
    ],
    "core_branch": [
        ("id", U),
        ("org_id", U),
        ("repo_id", U),
        ("name", T),
        ("listed_at", TS),
        ("unlisted_at", TS),
        ("head_sha", T),
        ("ci", T),
        ("ci_counts", J),
        ("read_at", TS),
    ],
    "core_pull": [
        ("id", U),
        ("org_id", U),
        ("repo_id", U),
        ("number", INT),
        ("title", T),
        ("author", T),
        ("draft", BOOL),
        ("labels", A),
        ("state", T),
        ("base", T),
        ("head", T),
        ("head_sha", T),
        ("merged_by", T),
        ("created_at", TS),
        ("updated_at", TS),
        ("merged_at", TS),
        ("closed_at", TS),
        ("review_decision", T),
        ("mergeable", T),
        ("mergeable_head_sha", T),
        ("mergeable_base_sha", T),
        ("mergeable_current", BOOL),
        ("mergeable_pending_since", TS),
        ("ci", T),
        ("ci_counts", J),
        ("review1_count", INT),
        ("review1_result", T),
        ("review1_head_sha", T),
        ("review1_on_head", BOOL),
        ("review2_count", INT),
        ("review2_result", T),
        ("review2_head_sha", T),
        ("review2_on_head", BOOL),
        ("comments", INT),
        ("comment_id", BI),
        ("comment_author", T),
        ("comment_at", TS),
        ("class", T),
        ("counted", BOOL),
        ("merge_ready", BOOL),
        ("release", BOOL),
        ("read_at", TS),
        ("written_by", T),
        ("delivery_seq", BI),
        ("claimed", BOOL),
        # the time of the newest change (ADR-1316 P5, migration 20261215213012_core_pull_facts)
        ("changed_at", TS),
        # the Review 2 model of the policy the runs were counted under (migration 20261221172108_core_review_model)
        ("review2_model", T),
    ],
    "core_check": [
        ("id", U),
        ("org_id", U),
        ("repo_id", U),
        ("head_sha", T),
        ("kind", T),
        ("workflow", T),
        ("name", T),
        ("status", T),
        ("conclusion", T),
        ("github_id", BI),
        ("started_at", TS),
        ("completed_at", TS),
        ("updated_at", TS),
        ("heavy", BOOL),
        ("read_at", TS),
    ],
    "core_review": [
        ("id", U),
        ("org_id", U),
        ("repo_id", U),
        ("number", INT),
        ("comment_id", BI),
        ("run", SI),
        ("head_sha", T),
        ("result", T),
        ("defects", INT),
        ("author", T),
        ("at", TS),
        ("read_at", TS),
        # the model of a Review 2 and whether it was read (migration 20261221172108_core_review_model): a model number
        # and a flag, no personal data
        ("model", T),
        ("model_read", BOOL),
        # whether a valid Review 2 record blocks the merge (ADR-1882 decision 8, migration
        # 20261221221500_core_pull_order_review2): a flag, no personal data
        ("blocks_merge", BOOL),
    ],
    "core_pull_change": [
        ("id", U),
        ("org_id", U),
        ("repo_id", U),
        ("number", INT),
        ("at", TS),
        ("kind", T),
        ("from_value", T),
        ("to_value", T),
        ("cause", T),
        ("delivery_seq", BI),
    ],
    "core_pull_task": [
        ("id", U),
        ("org_id", U),
        ("repo_id", U),
        ("number", INT),
        ("task_id", U),
        ("session_id", U),
        ("operation_id", U),
        ("role", T),
        ("source", T),
        ("at", TS),
    ],
    # the core pull requests a person ignores in their own reads (ADR-1035 amendment 1 as ADR-1137 re-keys it,
    # migration 20261214222314_core_pull_ignore)
    "core_pull_ignore": [
        ("id", U),
        ("org_id", U),
        ("user_id", U),
        ("core_pull_id", U),
        ("created_at", TS),
        ("removed_at", TS),
        ("removed_by", U),
    ],
    # an organization's list of repositories of the open pull request overview (ADR-1516 section 1, migration
    # 20261217195912_pull_overview)
    "core_pull_overview": [
        ("org_id", U),
        ("repos", A),
        ("set_by", U),
        ("set_at", TS),
    ],
    # the stages of a merged core pull request and its revert (TASK-GLANCE, migration
    # 20261214173809_core_pull_stages)
    "core_pull_stage": [
        ("id", U),
        ("org_id", U),
        ("repo_id", U),
        ("number", INT),
        ("branch", T),
        ("state", T),
        ("via", T),
        ("reached_at", TS),
        ("reason", T),
        ("release_number", INT),
        ("merge_sha", T),
        ("carrier_sha", T),
        ("branch_sha", T),
        ("checked_at", TS),
    ],
    "core_pull_revert": [
        ("id", U),
        ("org_id", U),
        ("repo_id", U),
        ("number", INT),
        ("by_number", INT),
        ("found_at", TS),
    ],
    # own rights profiles of orgs and workgroups (KOR-51, migration 0036, ADR-094)
    "agent_profile": [
        ("scope", T),
        ("scope_id", U),
        ("org_id", U),
        ("name", T),
        ("operations", A),
        ("reads", T),
        ("updated_by", U),
        ("updated_at", TS),
    ],
    # the organization's role models and preselected handling (ADR-1012 section 4, migration
    # 20261212092241_task_handling): model IDs and a code, no row = DFX's defaults
    "org_task_handling": [
        ("org_id", U),
        ("orchestrator_model", T),
        ("executor_model", T),
        ("session_model", T),
        ("default_handling", T),
        ("set_by", U),
        ("set_at", TS),
    ],
    # the working modes of tasks (KOR-75, migration 0057, ADR-098)
    "task_mode": [
        ("task_id", U),
        ("mode", T),
        ("version", INT),
        ("state", T),
        ("chosen_by", U),
        ("way", T),
        ("op_id", U),
        ("origin_task", U),
        ("changed_at", TS),
        ("changed_by", U),
        ("reason", T),
        ("driver_state", J),
        ("settings_sealed", J),
    ],
    # the working mode monitor (ADR-940, migration 20261211141501_monitor): plaintext figures, digests and the sealed
    # check versions and run results the hub never opens; `asked_at` and `monitor_notice`: 20261211195311_monitor_notice
    "monitor": [
        ("task_id", U),
        ("org_id", U),
        ("wg_id", U),
        ("state", T),
        ("reason", T),
        ("interval_s", INT),
        ("wakes_per_hour", INT),
        ("daily_cost_cap_micro_usd", BI),
        ("check_version", INT),
        ("last_started_at", TS),
        ("last_ok_at", TS),
        ("last_reported_at", TS),
        ("last_hit_at", TS),
        ("last_error_code", T),
        ("paused_by", U),
        ("cap_since", TS),
        ("cost_day", "date"),
        ("cost_base_micro_usd", BI),
        ("state_at", TS),
        ("created_at", TS),
        ("updated_at", TS),
        ("asked_at", TS),
        ("asked_event", U),  # 20261212065926_monitor_turn_end
        ("asked_session", U),
        ("asked_ended_at", TS),
        ("asked_end_reason", T),
        ("down_since", TS),  # 20261217171500_monitor_message
        ("down_restart", T),
        ("down_ok_at", TS),
    ],
    "monitor_check": [
        ("task_id", U),
        ("version", INT),
        ("sealed", B),
        ("sha256", T),
        ("size", INT),
        ("set_by_session", U),
        ("set_at", TS),
    ],
    "monitor_run": [
        ("id", U),
        ("task_id", U),
        ("session_id", U),
        ("device_id", U),
        ("check_version", INT),
        ("state", T),
        ("error_code", T),
        ("timeout_s", INT),
        ("ordered_at", TS),
        ("started_at", TS),
        ("ended_at", TS),
        ("reported_at", TS),
        ("operations", INT),
        ("hits", INT),
        ("woke", BOOL),
        ("result_sealed", B),
        ("state_sealed", B),
    ],
    "monitor_hit": [
        ("id", U),
        ("task_id", U),
        ("digest", T),
        ("fingerprint", T),
        ("severity", T),
        ("state", T),
        ("opened_run", U),
        ("changed_run", U),
        ("cleared_run", U),
        ("opened_at", TS),
        ("changed_at", TS),
        ("cleared_at", TS),
        ("acked", BOOL),
        ("muted_until", TS),
        ("told_at", TS),
        ("told_wake", U),
    ],
    "monitor_wake": [
        ("id", U),
        ("task_id", U),
        ("run_id", U),
        ("kind", T),
        ("new_hits", INT),
        ("changed_hits", INT),
        ("cleared_hits", INT),
        ("ordered_at", TS),
        ("delivered_at", TS),
        ("delivered_by", U),
        ("cancelled_at", TS),
        ("turn_session", U),  # 20261212065926_monitor_turn_end
        ("turn_ended_at", TS),
        ("turn_end_reason", T),
    ],
    "monitor_tell": [
        ("wake_id", U),
        ("hit_id", U),
        ("task_id", U),
        ("before_at", TS),
        ("before_wake", U),
        ("told_at", TS),
    ],
    "monitor_notice": [
        ("id", U),
        ("task_id", U),
        ("owner_id", U),
        ("event", T),
        ("ordered_at", TS),
        ("delivered_at", TS),
        ("delivered_by", U),
    ],
    # the restart prompts and dead-man messages of monitors (ADR-1495, 20261217171500_monitor_message): the hub's fixed
    # texts with a task number and times only
    "monitor_message": [
        ("id", U),
        ("task_id", U),
        ("owner_id", U),
        ("channel", T),
        ("event", T),
        ("text", T),
        ("session_id", U),
        ("ordered_at", TS),
        ("outcome", T),
        ("outcome_at", TS),
        ("outcome_by", U),
    ],
    # milestones (ADR-1049 section 1, migration 20261212151830_milestones): IDs, times, codes and counts; title, goal
    # and item texts are sealed events
    "milestone": [
        ("id", U),
        ("org_id", U),
        ("wg_id", U),
        ("responsible_id", U),
        ("target_day", "date"),
        ("target_time", "time without time zone"),
        ("target_zone", T),
        ("due_at", TS),
        ("reached_at", TS),
        ("cancelled_at", TS),
        ("cancelled_by", U),
        ("created_at", TS),
        ("created_by", U),
        ("updated_at", TS),
        ("updated_by", U),
    ],
    "milestone_pr": [
        ("id", U),
        ("milestone_id", U),
        ("wg_id", U),
        ("epoch", INT),
        ("tag", T),
        ("task_id", U),
        ("added_at", TS),
        ("added_by", U),
        ("session_id", U),
        ("ended_at", TS),
        ("ended_by", U),
    ],
    "milestone_task": [
        ("id", U),
        ("milestone_id", U),
        ("task_id", U),
        ("added_at", TS),
        ("added_by", U),
        ("session_id", U),
        ("ended_at", TS),
        ("ended_by", U),
    ],
    "milestone_item": [
        ("id", U),
        ("milestone_id", U),
        ("org_id", U),
        ("position", INT),
        ("created_at", TS),
        ("created_by", U),
        ("done_at", TS),
        ("done_by", U),
        ("ended_at", TS),
        ("ended_by", U),
    ],
    "merge_obligation": [
        ("id", U),
        ("org_id", U),
        ("wg_id", U),
        ("task_id", U),
        ("epoch", INT),
        ("tag", T),
        ("repo_id", U),
        ("number", INT),
        ("opened_at", TS),
    ],
    "merge_obligation_step": [
        ("obligation_id", U),
        ("seq", INT),
        ("at", TS),
        ("kind", T),
        ("source", T),
        ("review1", T),
        ("review2", T),
        ("epoch", INT),
        ("tag", T),
        ("number", INT),
    ],
    "merge_review": [
        ("wg_id", U),
        ("epoch", INT),
        ("tag", T),
        ("seq", INT),
        ("at", TS),
        ("review1", T),
        ("review2", T),
    ],
    "milestone_transition": [
        ("milestone_id", U),
        ("seq", INT),
        ("state", T),
        ("reasons", A),
        ("at", TS),
        ("cause", T),
        ("notified", U),
    ],
    "milestone_operation": [
        ("operation_id", U),
        ("milestone_id", U),
        ("link_id", U),
        ("created", BOOL),
        ("state", T),
        ("error", T),
        ("reason", T),
        ("at", TS),
    ],
    "device_request": [
        ("id", U),
        ("user_id", U),
        ("device_id", U),
        ("kind", T),
        ("state", T),
        ("envelope", T),
        ("created_at", TS),
        ("expires_at", TS),
        ("org_id", U),  # KOR-47, migration 0022
        ("slot", U),  # KOR-73, migration 0041 (ADR-100)
    ],
    # credential-change notices for devices (HUB-13, ADR-035, migration 0003)
    "credential_notice": [("device_id", U), ("owner_id", U), ("kind", T), ("changed_at", TS)],
    "device_response": [("request_id", U), ("seq", INT), ("envelope", T), ("created_at", TS)],
    # 2.8
    "metric_sample": [
        ("entity_kind", T),
        ("entity_id", T),
        ("ts", TS),
        ("device_id", U),
        ("cpu_ratio", R),
        ("mem_used_bytes", BI),
        ("mem_limit_bytes", BI),
        ("disk_used_bytes", BI),
        ("disk_limit_bytes", BI),
        ("net_rx_bytes", BI),
        ("net_tx_bytes", BI),
        ("uptime_seconds", BI),
        ("reachable", BOOL),
        ("state", T),
        ("free_vm_slots", INT),
        ("free_mem_bytes", BI),
        # when the hub stored the sample (HUB-16, migration 0005)
        ("received_at", TS),
        # the session of a work VM sample (KOR-29, migration 0012)
        ("session_id", U),
        # the vCPUs of a VM or work VM sample (platform overview) and the memory inside it
        # (migration 0072_sample_vm_values)
        ("cpus", SI),
        ("guest_mem_total_bytes", BI),
        ("guest_mem_available_bytes", BI),
        ("mem_reserve_bytes", BI),
        ("swap_total_bytes", BI),
        ("mem_psi_some_avg10", R),
        ("mem_psi_some_avg60", R),
        ("mem_psi_full_avg10", R),
        ("mem_psi_full_avg60", R),
        ("oom_kills", BI),
        ("mem_state", T),
        ("mem_alarms", A),
        # the CPU health measured inside the guest (CPU-HEALTH, migration 20261210090918_cpu_health)
        ("cpu_busy_ratio", R),
        ("cpu_job_busy_ratio", R),
        ("cpu_psi_some_avg10", R),
        ("cpu_psi_some_total_usec", BI),
        ("load1", R),
        ("cpu_probe", T),
        # the disk reads and the guest's file systems (DISK-SERIES, migration 20261219200000_disk_series)
        ("disk_host_probe", T),
        ("disk_guest_probe", T),
        ("disk_avail_bytes", BI),
        ("host_work_total_bytes", BI),
        ("host_work_used_bytes", BI),
        ("host_work_avail_bytes", BI),
        ("guest_root_total_bytes", BI),
        ("guest_root_used_bytes", BI),
        ("guest_root_avail_bytes", BI),
        ("guest_root_inodes_free", BI),
        ("guest_task_total_bytes", BI),
        ("guest_task_used_bytes", BI),
        ("guest_task_avail_bytes", BI),
        ("guest_task_inodes_free", BI),
    ],
    # the memory and CPU timeline of one ended job of a work VM (JOB-TIMELINE, migration 20261210090918_cpu_health)
    "job_memory": [
        ("device_id", U),
        ("job_id", T),
        ("run_id", T),
        ("workvm_id", T),
        ("session_id", U),
        ("started_at", TS),
        ("ended_at", TS),
        ("interval_ms", INT),
        ("step_ms", INT),
        ("peak_bytes", BI),
        ("oom_kills", BI),
        ("samples", J),
        ("received_at", TS),
    ],
    # what the rollup job has seen (HUB-16, migration 0005)
    # `folded_through`: how far the totals of the tasks are folded (ADR-477, migration 0070_task_consumption)
    # `coarse_before`: how far the back-fill of metric_rollup_2h reached (migration 20261214200254_metric_rollup_2h)
    # `steps_before`: how far the back-fill of device_capacity_step reached (20261214230136_device_capacity_step)
    # `usage_before`: how far the back-fill of the runner usage reached (20261215032233_runner_usage)
    # `hours_before`: how far the back-fill of the hours of the runner usage reached (20261215132200_runner_usage_hour)
    "metric_rollup_cursor": [
        ("id", SI),
        ("received_through", TS),
        ("folded_through", TS),
        ("coarse_before", TS),
        ("steps_before", TS),
        ("usage_before", TS),
        ("hours_before", TS),
    ],
    # per session and work VM that measured CPU: the session it counts for, its owner and workgroup, the first and the
    # last measured 5-minute bucket (20261215032233_runner_usage)
    "runner_usage_entity": [
        ("entity_kind", T),
        ("entity_id", T),
        ("session_id", U),
        ("owner_id", U),
        ("wg_id", U),
        ("first_at", TS),
        ("last_at", TS),
    ],
    # per workgroup, UTC day, owner and kind the entities whose last measured bucket lies on it
    # (20261215032233_runner_usage)
    "runner_usage_last": [
        ("wg_id", U),
        ("day", "date"),
        ("owner_id", U),
        ("entity_kind", T),
        ("entities", INT),
    ],
    # the same sums per UTC day (20261215032233_runner_usage)
    "runner_usage_day": [
        ("wg_id", U),
        ("day", "date"),
        ("owner_id", U),
        ("entity_kind", T),
        ("core_seconds", N),
        ("cpu_seconds", BI),
    ],
    # per workgroup, two-hour bucket, owner and kind the sums of the two-hour rollups (20261215032233_runner_usage)
    "runner_usage_2h": [
        ("wg_id", U),
        ("ts", TS),
        ("owner_id", U),
        ("entity_kind", T),
        ("core_seconds", N),
        ("cpu_seconds", BI),
    ],
    # per workgroup, UTC hour, owner and kind the core-seconds of the 5-minute rollups
    # (20261215132200_runner_usage_hour)
    "runner_usage_hour": [
        ("wg_id", U),
        ("ts", TS),
        ("owner_id", U),
        ("kind", T),
        ("core_seconds", N),
    ],
    # the same sums per workgroup, UTC hour and kind (20261215132200_runner_usage_hour)
    "runner_usage_hour_kind": [
        ("wg_id", U),
        ("ts", TS),
        ("kind", T),
        ("core_seconds", N),
    ],
    # the same sums per workgroup, UTC hour and person (20261222135242_runner_usage_person_hour)
    "runner_usage_person_hour": [
        ("wg_id", U),
        ("ts", TS),
        ("owner_id", U),
        ("core_seconds", N),
    ],
    # the same sums per workgroup, UTC day and person (20261215132200_runner_usage_hour)
    "runner_usage_person_day": [
        ("wg_id", U),
        ("day", "date"),
        ("owner_id", U),
        ("core_seconds", N),
    ],
    # the CI VMs the runtime items named (20261215132200_runner_usage_hour)
    "ci_vm": [
        ("vm_id", T),
        ("session_id", U),
        ("recorded_at", TS),
    ],
    # the test VMs by the purpose their runner names (ADR-1836, migration 20261219183000_test_vm)
    "test_vm": [
        ("vm_id", T),
        ("session_id", U),
        ("purpose", T),
        ("device_id", U),
        ("cpus", INT),
        ("first_seen_at", TS),
        ("recorded_at", TS),
    ],
    # the central queue of pending work VM starts, unassigned until admission (WORK-START, migration
    # 20261217193407_work_start_queue); its primary key is the single column `seq`
    "work_start": [
        ("seq", BI),
        ("session_id", U),
        ("caller", U),
        ("ticket", T),
        ("cpus", INT),
        ("memory_mib", INT),
        ("kind", T),
        ("created_at", TS),
        ("expires_at", TS),
        ("retry_at", TS),
        ("target", U),
        ("closed_at", TS),
        # the disk of the size and why the ticket has no grant (WORK-DISK, migration 20261218034512_work_start_reason)
        ("disk_mib", INT),
        ("reason", T),
        ("yield_pool", BOOL),
        # when it was granted, so the hub counts its disk until the device measures it (#1855, migration
        # 20261219213156_work_start_granted_at)
        ("granted_at", TS),
        # whether another eligible device had room while the ticket had no grant (ML-18, migration
        # 20261222190010_work_start_room_elsewhere)
        ("room_elsewhere", BOOL),
    ],
    # the hub's order queue per device for the minimal VM launcher and its newest report (ADR-2020 section 4, ML-03,
    # migration 20261222201830_launcher_orders)
    "launcher_order": [
        ("id", U),
        ("device_id", U),
        ("kind", T),
        ("spec", J),
        ("boot", B),
        ("state", T),
        ("created_at", TS),
        ("expires_at", TS),
        ("ended_at", TS),
        ("fault", T),
        ("tail", T),
    ],
    "launcher_report": [
        ("device_id", U),
        ("received_at", TS),
        ("measured_at", TS),
        ("version", T),
        ("uptime_s", BI),
        ("instances", J),
        ("images", J),
        ("capacity", J),
        ("health", J),
        ("running", J),
        ("evidence", J),
        ("evidence_at", TS),
    ],
    # the averaged CPU and memory of a device per step of the capacity chart (20261214230136_device_capacity_step)
    "device_capacity_step": [
        ("device_id", U),
        ("step", INT),
        ("ts", TS),
        ("cpu_ratio", "double precision"),
        ("mem_used_bytes", "double precision"),
        ("mem_limit_bytes", "double precision"),
    ],
    # the two-hour sums of the 5-minute rollups (migration 20261214200254_metric_rollup_2h)
    "metric_rollup_2h": [
        ("entity_kind", T),
        ("entity_id", T),
        ("ts", TS),
        ("device_id", U),
        ("samples", BI),
        ("cpu_samples", BI),
        ("cpu_sum", N),
        ("mem_used_samples", BI),
        ("mem_used_sum", N),
        ("mem_limit_samples", BI),
        ("mem_limit_sum", N),
        ("cpu_seconds", BI),
        ("cpu_core_seconds", N),
    ],
    # since when a step delivers only a prompt received before it (migration 0083_prompt_steps_by_time)
    "prompt_steps_by_time": [("only_row", BOOL), ("since", TS)],
    # the number of open sessions per workgroup and VM: the folded totals and the delta rows the triggers insert (V57,
    # migration 20261222182519_session_active_order)
    "session_open_count": [("wg_id", U), ("vm_id", T), ("sessions", INT)],
    "session_open_delta": [("id", BI), ("wg_id", U), ("vm_id", T), ("sessions", INT)],
    # the newest sample of every device, VM, session and work VM (#1832, migration 20261219175412_metric_latest)
    "metric_latest": [
        ("entity_kind", T),
        ("entity_id", T),
        ("ts", TS),
        ("device_id", U),
        ("session_id", U),
        ("state", T),
    ],
    # the folded CPU and memory of every session and work VM, and its newest egress counter (ADR-477, migration
    # 0070_task_consumption)
    "metric_total": [
        ("entity_kind", T),
        ("entity_id", T),
        ("session_id", U),
        ("task_id", U),
        ("samples", BI),
        ("measured_seconds", BI),
        ("cpu_seconds", BI),
        ("cpu_core_seconds", "double precision"),
        ("cpu_peak", R),
        ("mem_seconds", BI),
        ("mem_byte_seconds", "double precision"),
        ("mem_peak_bytes", BI),
        ("first_at", TS),
        ("last_at", TS),
        ("net_tx_last", BI),
    ],
    # the market prices of the USD equivalent and the capacity reserved per session, VM, resource and price (ADR-477
    # section 7, migration 0070_task_consumption)
    "market_price": [
        ("id", BI),
        ("resource", T),
        ("unit", T),
        ("price_pico_usd", BI),
        ("provider", T),
        ("product", T),
        ("region", T),
        ("price_page", T),
        ("read_on", "date"),
        ("valid_from", TS),
        ("created_at", TS),
    ],
    "reservation_counter": [
        ("session_id", U),
        ("vm_id", T),
        ("vm_kind", T),
        ("resource", T),
        ("price_id", BI),
        ("quantity", BI),
    ],
    # the computed costs per UTC hour (ADR-1010 section 4, migration 20261212093011_cost_hour)
    "cost_hour": [
        ("hour", TS),
        ("session_id", U),
        ("task_id", U),
        ("org_id", U),
        ("wg_id", U),
        ("source", T),
        ("model_id", T),
        ("price_id", BI),
        ("quantity", BI),
        ("value_micro_usd", BI),
        ("spread", "boolean"),
    ],
    # the consumption of VMs no session held per UTC hour (ADR-1085 D15, migration 20261214122510_unheld_cost_hour)
    "unheld_cost_hour": [
        ("hour", TS),
        ("device_id", U),
        ("bearer_kind", T),
        ("bearer_id", T),
        ("org_id", U),
        ("wg_id", U),
        ("vm_id", T),
        ("vm_kind", T),
        ("vm_class", T),
        ("resource", T),
        ("price_id", BI),
        ("quantity", BI),
    ],
    # the usage counters per session and model (ADR-477, migration 0070_task_consumption)
    "usage_model_counter": [
        ("session_id", U),
        ("model_id", T),
        ("requests", BI),
        ("input_tokens", BI),
        ("output_tokens", BI),
        ("cache_read_tokens", BI),
        ("cache_write_tokens", BI),
        ("thinking_tokens", BI),
        ("cost_micro_usd", BI),
    ],
    # the tokens per session, slot, person and access kind (ADR-896 section 8, migration 20261212095519_token_usage)
    "token_usage": [
        ("slot", TS),
        ("session_id", U),
        ("org_id", U),
        ("user_id", U),
        ("access", T),
        ("model_id", T),
        ("requests", BI),
        ("input_tokens", BI),
        ("output_tokens", BI),
        ("cache_read_tokens", BI),
        ("cache_write_tokens", BI),
        ("cost_micro_usd", BI),
    ],
    # how far the audit job summarised the session's own events per scope (KOR-40, migration 0015, ADR-063)
    "event_audit_cover": [("scope_id", U), ("covered_seq", BI)],
    # what the terminal cleanup removed per scope (HOT-37, migration 0051, ADR-111 section 2)
    "event_pruned": [("scope_id", U), ("events", BI), ("seq_xor", BI), ("bytes", BI), ("updated_at", TS)],
    # the placeholders of the event contents the cleanup removed (owner's decision of 2026-12-15, migration
    # 20261215135002_event_contents_cleanup, ADR-111 addendum 2026-12-15 on event contents)
    "event_removed": [
        ("scope_id", U),
        ("scope_seq", BI),
        ("id", U),
        ("org_id", U),
        ("wg_id", U),
        ("task_id", U),
        ("session_id", U),
        ("author_id", U),
        ("kind", T),
        ("ts", TS),
        ("size", INT),
        ("received_at", TS),
        ("reason", T),
        ("removed_at", TS),
    ],
    # the subscription refuses the read of its quotas (KOR-40, migration 0016)
    "quota_unreadable": [("owner_id", U), ("since", TS), ("device_id", U)],
    # the use of a further subscription as its owner's client tells it (KOR-69, migration 0034, ADR-090 section 3)
    "subscription_use": [("credential_id", U), ("owner_id", U), ("pool", BOOL), ("orgs", J), ("set_at", TS)],
    # the tokens per person on each subscription (KOR-75, migration 0042, ADR-103)
    "subscription_usage": [
        ("credential_id", U),
        ("owner_id", U),
        ("user_id", U),
        ("org_id", U),
        ("session_id", U),
        ("slot", TS),
        ("requests", BI),
        ("input_tokens", BI),
        ("output_tokens", BI),
        ("cache_read_tokens", BI),
        ("cache_write_tokens", BI),
    ],
    # a dedicated Mac booked by a workgroup for at least 24 hours and its holders (ADR-1106, migration
    # 20261214091252_mac_booking)
    "mac_booking": [
        ("id", U),
        ("org_id", U),
        ("wg_id", U),
        ("device_id", U),
        ("operation_id", U),
        ("booked_by", U),
        ("state", T),
        ("minimum_hours", INT),
        ("created_at", TS),
        ("started_at", TS),
        ("minimum_until", TS),
        ("ends_at", TS),
        ("ended_at", TS),
        ("ended_by", U),
        ("minimum_charged", BOOL),
        ("duration_minutes", INT),  # 20261214170512_mac_booking_duration
    ],
    "mac_booking_holder": [
        ("id", U),
        ("booking_id", U),
        ("seq", INT),
        ("session_id", U),
        ("task_id", U),
        ("operation_id", U),
        ("assigned_by", U),
        ("assigned_at", TS),
        ("unassigned_at", TS),
        ("reason", T),
        ("release_operation_id", U),
    ],
    # the release of a mailbox as its owner's client tells it (KOR-74, migration 0040, ADR-099 section 3)
    "mailbox_use": [("credential_id", U), ("owner_id", U), ("wgs", J), ("set_at", TS)],
    # the owner's settings of the writing mail operations (migration 20261211171931_mailbox_write, ADR-904 stage S2a;
    # a held mail.send is in the one hold, vault_send)
    "mailbox_write": [("credential_id", U), ("owner_id", U), ("business", BOOL), ("confirm", BOOL), ("set_at", TS)],
    # the workgroup of a personal rules record as its owner's client tells it (migration
    # 0075_personal_rules_per_workgroup, ADR-478 section 3)
    "personal_rules_use": [("credential_id", U), ("owner_id", U), ("wg_id", U), ("set_at", TS)],
    # the bot of a telegram_bot record as its owner's client names it, and the bot's state as the device of the owner's
    # hosted orchestrator reports it (migration 0099_telegram_bot, ADR-706)
    "telegram_bot_use": [
        ("id", U),
        ("credential_id", U),
        ("owner_id", U),
        ("bot_id", BI),
        ("state", T),
        ("refused", INT),
        ("blocked", INT),
        ("state_at", TS),
        ("device_id", U),
        ("claimed", BOOL),
        ("removed_at", TS),
    ],
    # the items of the agent vault with their routing metadata (migration 20261210225037_vault_items, ADR-904 S1a)
    "vault_item": [
        ("id", U),
        ("scope", T),
        ("scope_id", U),
        ("org_id", U),
        ("kind", T),
        ("version", INT),
        ("epoch", INT),
        ("header_text", T),
        ("ct", B),
        ("sig", B),
        ("expires_at", TS),
        ("policy_wgs", J),
        ("policy_tasks", J),
        ("policy_tools", J),
        ("policy_set_at", TS),
        ("policy_set_by", U),
        ("created_at", TS),
        ("created_by", U),
        ("updated_at", TS),
        ("updated_by", U),
        ("revoked_at", TS),
        ("revoked_by", U),
        # the owner's release into the VMs of a task (ADR-904 decision 3, migration 20261211035859_vault_vm_release)
        ("vm_task_id", U),
        ("vm_until", TS),
        ("vm_set_at", TS),
        ("vm_set_by", U),
        # the owner's optional confirmation per session of SSH forwarding (ADR-904 decision 9, migration
        # 20261211055448_vault_ssh_confirm)
        ("vm_confirm", BOOL),
        ("vm_sessions", A),
        # the owner's confirmation per message of telegram.send (ADR-904 decision 8, migration
        # 20261211193612_vault_telegram)
        ("send_confirm_by", U),
    ],
    # the telegram.send operations the hub was asked about, held or not (ADR-904 stage S2b, same migration), and the
    # mail.send operations held for a mailbox's owner (stage S2a): the one hold, keyed by operation and subject
    # (migration 20261212090949_hold_subjects)
    "vault_send": [
        ("operation_id", U),
        ("item_id", U),
        ("org_id", U),
        ("wg_id", U),
        ("task_id", U),
        ("session_id", U),
        ("asked_at", TS),
        ("confirm_by", U),
        ("until", TS),
        ("allow", BOOL),
        ("decided_at", TS),
        ("subject", T),
        ("mailbox_id", U),
        ("subject_id", U),
    ],
    # the hub's push key and the browsers with push notifications (migration 0067, ADR-456)
    "push_key": [("id", SI), ("private_key", B), ("public_key", B), ("created_at", TS)],
    "push_subscription": [
        ("id", U),
        ("user_id", U),
        ("endpoint", T),
        ("service", T),
        ("p256dh", B),
        ("auth", B),
        ("lang", T),
        ("created_at", TS),
        ("updated_at", TS),
        ("last_used_at", TS),
    ],
    # the newest reading of every non-primary subscription (KOR-69, migration 0033, ADR-090)
    "subscription_quota": [
        ("credential_id", U),
        ("owner_id", U),
        ("windows", J),
        ("unreadable", BOOL),
        ("fetched_at", TS),
        ("device_id", U),
    ],
    # the Claude account behind each subscription record (HOT-39, migration 0047, ADR-081 section 8)
    "subscription_account": [
        ("credential_id", U),
        ("owner_id", U),
        ("account_ref", T),
        ("seen_at", TS),
        ("source", T),
    ],
    # what a subscription needs before it can be measured again (SUB-NEED, migration 0052)
    "subscription_need": [
        ("credential_id", U),
        ("owner_id", U),
        ("cause", T),
        ("blocker", T),
        ("since", TS),
        ("fetched_at", TS),
        ("device_id", U),
    ],
    # transfer jobs of subscriptions between a user and an organization (ADR-1892, migration
    # 20261221110000_subscription_transfer)
    "subscription_transfer": [
        ("id", U),
        ("org_id", U),
        ("started_by", U),
        ("direction", T),
        ("filter", T),
        ("items", INT),
        ("done", INT),
        ("failed", INT),
        ("created_at", TS),
        ("updated_at", TS),
    ],
    "subscription_transfer_item": [
        ("transfer_id", U),
        ("credential_id", U),
        ("from_owner", U),
        ("to_owner", U),
        ("state", T),
        ("reason", T),
        ("updated_at", TS),
    ],
    # model access with fallback (KOR-50, migration 0025, ADR-081)
    "quota_limit": [
        ("owner_id", U),
        ("at", TS),
        ("until", TS),
        ("readable", BOOL),
        ("device_id", U),
        ("fetched_at", TS),
    ],
    "operator_quota": [("device_id", U), ("at", TS), ("snapshot", J), ("received_at", TS)],
    # the course of the readings for the chart "net free" (SUB-HISTORY, migration 0062_subscription_history, ADR-091
    # section 3c)
    "subscription_sample": [
        ("credential_id", U),
        ("owner_id", U),
        ("bucket", TS),
        ("at", TS),
        ("reading", J),
        ("state", J),
        ("fable_state", J),
    ],
    "operator_sample": [("device_id", U), ("label", T), ("bucket", TS), ("at", TS), ("entry", J)],
    "dfx_issuer": [("device_id", U), ("announced_at", TS)],
    "dfx_key": [
        ("request_id", U),
        ("org_id", U),
        ("device_id", U),
        ("requested_at", TS),
        ("issuer_device_id", U),
        ("key_ref", T),
        ("envelope", T),
        ("issued_at", TS),
        ("booked_micro_usd", BI),
        ("booked_at", TS),
        ("revoked_at", TS),
        ("closed_at", TS),
    ],
    "dfx_key_cost": [("device_id", U), ("session_id", U), ("org_id", U), ("cost_micro_usd", BI)],
    "metric_rollup": [
        ("entity_kind", T),
        ("entity_id", T),
        ("ts", TS),
        ("device_id", U),
        ("samples", INT),
        ("cpu_ratio_avg", R),
        ("cpu_ratio_max", R),
        ("mem_used_bytes_avg", BI),
        ("mem_used_bytes_max", BI),
        ("mem_limit_bytes_avg", BI),
        ("mem_limit_bytes_max", BI),
        ("disk_used_bytes_avg", BI),
        ("disk_used_bytes_max", BI),
        ("disk_limit_bytes_avg", BI),
        ("disk_limit_bytes_max", BI),
        ("free_vm_slots_avg", R),
        ("free_vm_slots_max", INT),
        ("free_mem_bytes_avg", BI),
        ("free_mem_bytes_max", BI),
        ("net_rx_bytes", BI),
        ("net_tx_bytes", BI),
        ("uptime_seconds", BI),
        ("reachable", BOOL),
        ("state", T),
        # CPU-HEALTH (migration 20261210090918_cpu_health)
        ("cpu_busy_ratio_avg", R),
        ("cpu_busy_ratio_max", R),
        ("cpu_job_busy_ratio_avg", R),
        ("cpu_job_busy_ratio_max", R),
        ("cpu_psi_some_avg10_avg", R),
        ("cpu_psi_some_avg10_max", R),
        ("load1_avg", R),
        ("load1_max", R),
        ("cpu_psi_some_total_usec", BI),
        # the memory inside a VM or work VM as series (migration 20261210090918_cpu_health)
        ("guest_mem_total_bytes_avg", BI),
        ("guest_mem_total_bytes_max", BI),
        ("guest_mem_available_bytes_avg", BI),
        ("guest_mem_available_bytes_max", BI),
        ("swap_total_bytes_avg", BI),
        ("swap_total_bytes_max", BI),
        ("mem_psi_some_avg10_avg", R),
        ("mem_psi_some_avg10_max", R),
        ("mem_psi_full_avg10_avg", R),
        ("mem_psi_full_avg10_max", R),
        ("mem_psi_some_avg60_avg", R),
        ("mem_psi_some_avg60_max", R),
        ("mem_psi_full_avg60_avg", R),
        ("mem_psi_full_avg60_max", R),
        ("oom_kills", BI),
        # the newest received_at the rollup took in (migration 20261214164822_narrow_archives, decision B)
        ("received_through", TS),
        # disk peaks, low watermarks and coverage (DISK-SERIES, migration 20261219200000_disk_series)
        ("guest_root_used_bytes_max", BI),
        ("guest_root_avail_bytes_min", BI),
        ("guest_task_used_bytes_max", BI),
        ("guest_task_avail_bytes_min", BI),
        ("guest_root_inodes_free_min", BI),
        ("guest_task_inodes_free_min", BI),
        ("disk_avail_bytes_min", BI),
        ("host_work_avail_bytes_min", BI),
        ("disk_probed", INT),
        ("disk_missing", INT),
    ],
    "usage_counter": [
        ("session_id", U),
        ("requests", BI),
        ("input_tokens", BI),
        ("output_tokens", BI),
        ("cache_read_tokens", BI),
        ("cache_write_tokens", BI),
        ("thinking_tokens", BI),
        ("cost_micro_usd", BI),
        ("cost_basis", T),
        ("context_used_tokens", BI),
        ("context_window_tokens", BI),
        ("last_provider", T),
        ("updated_at", TS),
    ],
    "quota_snapshot": [
        ("owner_id", U),
        ("window", T),
        ("used_percent", R),
        ("resets_at", TS),
        ("severity", T),
        ("fetched_at", TS),
        ("device_id", U),
    ],
    # platform spend per org and UTC day (HUB-14, migration 0006)
    "usage_daily": [("org_id", U), ("day", "date"), ("device_id", U), ("cost_micro_usd", BI)],
    # usage charges and prepaid credit (KOR-31, migration 0014, 12-billing.md section 3)
    "price_list": [("version", INT), ("valid_from", TS), ("document", J), ("created_at", TS)],
    "fx_rate": [
        ("n", INT),
        ("day", "date"),
        ("chf_per_usd_e8", BI),
        ("source", T),
        ("set_at", TS),
        ("actor", T),
        ("reason", T),
    ],
    "credit_account": [("org_id", U), ("balance_micro_usd", BI), ("booked_micro_usd", BI), ("updated_at", TS)],
    "credit_entry": [
        ("org_id", U),
        ("n", INT),
        ("at", TS),
        ("kind", T),
        ("amount_micro_usd", BI),
        ("balance_micro_usd", BI),
        ("reason", T),
        ("actor", T),
        ("fx_n", INT),
        ("fx_day", "date"),
        ("chf_per_usd_e8", BI),
        ("amount_micro_chf", BI),
    ],
    "charge": [
        ("id", U),
        ("org_id", U),
        ("wg_id", U),
        ("task_id", U),
        ("session_id", U),
        ("device_id", U),
        ("origin_seq", BI),
        ("kind", T),
        ("at", TS),
        ("amount_micro_usd", BI),
        ("price_version", INT),
        ("quantity", J),
        ("fx_n", INT),
        ("fx_day", "date"),
        ("chf_per_usd_e8", BI),
        ("amount_micro_chf", BI),
        ("part", INT),  # KOR-50, migration 0025: the shares of one per-device key booking
        ("triggered_by", U),
    ],
    "charge_pending": [("charge_id", U), ("org_id", U), ("amount_micro_usd", BI)],
    # referral credit (ADR-1104, migration 20261214090514_referral_credit)
    "referral": [
        ("org_id", U),
        ("referrer_org_id", U),
        ("invite_id", T),
        ("since", TS),
        ("created_at", TS),
    ],
    "credit_origin": [
        ("org_id", U),
        ("purchased_micro_usd", BI),
        ("other_micro_usd", BI),
        ("deficit_micro_usd", BI),
        ("deficit_runtime_micro_usd", BI),
        ("entry_n", INT),
        ("referral_earned_micro_usd", BI),
        ("referral_credited_micro_usd", BI),
        ("referral_day", "date"),
        ("updated_at", TS),
    ],
    "charge_cover": [
        ("charge_id", U),
        ("org_id", U),
        ("at", TS),
        ("amount_micro_usd", BI),
        ("purchased_micro_usd", BI),
        ("other_micro_usd", BI),
        ("uncovered_micro_usd", BI),
    ],
    "referral_paid": [("org_id", U), ("entry_n", INT), ("earning_micro_usd", BI), ("at", TS)],
    # the AI value overview (ADR-1164, migration 20261214135959_ai_value_settings)
    "subscription_tier_price": [
        ("org_id", U),
        ("tier", T),
        ("valid_from", TS),
        ("monthly_price_micro_usd", BI),
        ("set_by", U),
    ],
    "subscription_tier_assignment": [("org_id", U), ("credential_id", U), ("set_at", TS), ("tier", T), ("set_by", U)],
    "referral_earning": [
        ("org_id", U),
        ("invite_id", T),
        ("day", "date"),
        ("earning_micro_usd", BI),
        ("sources", INT),
        ("booked_entry_n", INT),
        ("booked_at", TS),
        ("updated_at", TS),
    ],
    "charge_daily": [
        ("org_id", U),
        ("day", "date"),
        ("wg_id", U),
        ("device_id", U),
        ("kind", T),
        ("amount_micro_usd", BI),
        ("quantity", BI),
    ],
    # consumption per person and withdrawn prompts (KOR-46, ADR-083 sections 2 and 3)
    "charge_person_daily": [
        ("org_id", U),
        ("day", "date"),
        ("user_id", U),
        ("kind", T),
        ("amount_micro_usd", BI),
        ("quantity", BI),
    ],
    "prompt_withdrawal": [
        ("event_id", U),
        ("task_id", U),
        ("requested_by", U),
        ("requested_at", TS),
        ("withdrawn_at", TS),
    ],
    # anonymous UI health counters of the web clients (KOR-35, ADR-086 section 5, migration 0030): no identity
    "ui_health_daily": [
        ("day", "date"),
        ("version", T),
        ("view", T),
        ("reports", BI),
        ("blocks", BI),
        ("blocked_ms", BI),
        ("max_bucket", SI),
    ],
    # ... and their slots, which concurrent reports add to (migration 20261219013056_ui_health_slot)
    "ui_health_slot": [
        ("day", "date"),
        ("version", T),
        ("view", T),
        ("slot", SI),
        ("reports", BI),
        ("blocks", BI),
        ("blocked_ms", BI),
        ("max_bucket", SI),
    ],
    # 2.9
    "audit": [
        ("seq", BI),
        ("at", TS),
        ("actor_id", U),
        ("actor_kind", T),
        ("action", T),
        ("result", T),
        ("org_id", U),
        ("wg_id", U),
        ("task_id", U),
        ("session_id", U),
        ("device_id", U),
        ("target_kind", T),
        ("target_id", T),
        ("detail", J),
        ("event_id", U),
        ("prev_hash", T),
        ("hash", T),
        ("agent_id", U),  # KOR-24, migration 0010
        ("on_behalf_of", U),  # KOR-52, migration 0037 (ADR-095)
    ],
    # the community (KOR-26, ADR-069, 14-community.md section 2, migration 0018)
    "community_epoch": [("epoch", INT), ("key_check", B), ("created_by", U), ("created_at", TS)],
    "community_wrap": [("epoch", INT), ("user_id", U), ("wrap", B), ("sig", B), ("created_at", TS)],
    # the platform key (ADR-470, migration 0071_platform_key)
    "platform_key": [("epoch", INT), ("kem", B), ("seq", BI), ("sig", B), ("created_at", TS)],
    # the central certificates (ADR-538 section 1, migration 20261210111730_central_executor)
    "central_certificate": [("device_id", U), ("seq", BI), ("sig", B), ("created_at", TS)],
    # the pending renewals handed to a central executor (ADR-538 section 6, migration 20261211140635_renewal_handover)
    "renewal_handover": [
        ("id", U),
        ("device_id", U),
        ("executor_id", U),
        ("executor_seq", BI),
        ("subscription_id", U),
        ("owner_id", U),
        ("base_version", BI),
        ("sealed", B),
        ("sig", B),
        ("created_at", TS),
        ("confirmed_at", TS),
        ("confirmed_by", U),
        ("outcome", T),
    ],
    # the minted GitHub tokens handed to a central executor (ADR-538 section 6, migration
    # 20261215193222_minted_handover)
    "minted_handover": [
        ("id", U),
        ("device_id", U),
        ("executor_id", U),
        ("executor_seq", BI),
        ("owner_id", U),
        ("ref", T),
        ("sealed", B),
        ("sig", B),
        ("created_at", TS),
        ("confirmed_at", TS),
        ("confirmed_by", U),
        ("outcome", T),
    ],
    # the routes and the record of the transfer relay of handed-over operations, metadata only (ADR-538 section 4b,
    # migration 20261216020141_central_transfer)
    "central_route": [
        ("id", BI),
        ("operation_id", U),
        ("session_id", U),
        ("device_id", U),
        ("type", T),
        ("executor_id", U),
        ("executor_seq", BI),
        ("routed_at", TS),
    ],
    "central_transfer": [
        ("id", BI),
        ("operation_id", U),
        ("session_id", U),
        ("step", T),
        ("kind", T),
        ("device_id", U),
        ("executor_id", U),
        ("boot_key", B),
        ("boot_sig", B),
        ("at", TS),
    ],
    # the addresses of the central executors' archive channels, routing metadata (ADR-538 section 4b point 3,
    # migration 20261216122457_central_channel)
    "central_channel": [("id", BI), ("executor_id", U), ("url", T), ("reported_at", TS)],
    # the central model relay: the boot keys runners reported and the grants of the central executors (ADR-538
    # section 3a, migration 20261212130513_relay_grants), and the operator's secrets sealed to the executors (section
    # 5, migration 20261212130514_central_secrets)
    "relay_key": [("id", BI), ("session_id", U), ("device_id", U), ("boot_key", B), ("reported_at", TS)],
    "relay_grant": [
        ("grant_id", U),
        ("session_id", U),
        ("executor_id", U),
        ("boot_key", B),
        ("sealed", B),
        ("created_at", TS),
    ],
    # the root-signed build rules of the image builds (ADR-538 section 4c,
    # migration 20261216102453_central_build_records)
    "build_rule": [
        ("id", U),
        ("version", INT),
        ("label", T),
        ("removed", BOOL),
        ("rule", J),
        ("created_at", TS),
        ("sig", B),
        ("stored_at", TS),
    ],
    "central_secret": [
        ("id", U),
        ("version", INT),
        ("device_id", U),
        ("kind", T),
        ("name", T),
        ("created_at", TS),
        ("sealed", B),
        ("sig", B),
        ("stored_at", TS),
    ],
    # the states of the central image builds and the reads of the rules' branches (ADR-538 section 4c, migration
    # 20261216134418_central_builds)
    "central_build": [
        ("id", U),
        ("seq", INT),
        ("rule_id", U),
        ("version", INT),
        ("label", T),
        ("image", T),
        ("head", T),
        ("state", T),
        ("reason", T),
        ("executor_id", U),
        ("device_id", U),
        ("placements", INT),
        ("retries", INT),
        ("size", BI),
        ("sha256", T),
        ("at", TS),
        ("n", BI),
        ("digest", T),  # 20261218133619_central_build_external
        ("tag", T),
    ],
    "central_build_read": [
        ("id", BI),
        ("rule_id", U),
        ("head", T),
        ("failure", T),
        ("failure_text", T),
        ("status", INT),
        ("quota_remaining", INT),
        ("quota_limit", INT),
        ("quota_reset", TS),
        ("at", TS),
    ],
    "platform_key_wrap": [
        ("epoch", INT),
        ("device_id", U),
        ("wrap", B),
        ("wrapped_by", U),
        ("sig", B),
        ("created_at", TS),
    ],
    "platform_cred_wrap": [
        ("user_id", U),
        ("cred_epoch", INT),
        ("platform_epoch", INT),
        ("wrap", B),
        ("wrapped_by", U),
        ("sig", B),
        ("created_at", TS),
    ],
    "community_request": [
        ("user_id", U),
        ("id", U),
        ("kem_pub", B),
        ("sig", B),
        ("created_at", TS),
        ("offered_at", TS),
        ("epoch", INT),
        ("wrap", B),
        ("wrapped_by", U),
        ("wrap_sig", B),
        ("wrapped_at", TS),
    ],
    "community_reject": [("wrapper_id", U), ("user_id", U), ("rejected_at", TS)],
    "community_member": [
        ("user_id", U),
        ("joined_at", TS),
        ("last_read_seq", BI),
        ("muted_at", TS),
        ("muted_by", U),
    ],
    "community_moderator": [("user_id", U), ("granted_at", TS)],
    "community_message": [
        ("seq", BI),
        ("id", U),
        ("author_id", U),
        ("epoch", INT),
        ("created_at", TS),
        ("ct_bytes", INT),
        ("header", J),
        ("ct", B),
        ("sig", B),
        ("deleted_at", TS),
        ("deleted_as", T),
        ("deleted_by", U),
    ],
    # direct messages between members (ADR-1050, migration 20261212154500_direct_messages)
    "direct_message": [
        ("id", U),
        ("org_id", U),
        ("sender_id", U),
        ("author_id", U),
        ("recipient_id", U),
        ("reply_to", U),
        ("thread_id", U),
        ("created_at", TS),
        ("ct_bytes", INT),
        ("header", J),
        ("ct", B),
        ("sig", B),
        ("read_at", TS),
    ],
    "audit_checkpoint": [
        ("hub_key_id", T),
        ("seq", BI),
        ("hash", T),
        ("published_at", TS),
        ("signature", B),
    ],
    # the signed anchor after the removal of the legacy read rows (ADR-063 addendum of 2026-12-15, migration
    # 20261215135608_audit_anchor)
    "audit_anchor": [
        ("seq", BI),
        ("hash", T),
        ("kept", BI),
        ("kept_digest", T),
        ("removed", BI),
        ("removed_first", BI),
        ("removed_last", BI),
        ("session_reads_before", TS),
        ("device_reads_before", TS),
        ("hub_key_id", T),
        ("published_at", TS),
        ("signature", B),
    ],
    # the stored verification of the audit chain the job audit.verify moves (ADR-1191, migration
    # 20261215151724_audit_verify)
    "audit_verify": [
        ("id", SI),
        ("seq", BI),
        ("hash", T),
        ("broken_seq", BI),
        ("checked_at", TS),
        ("sweep_started_at", TS),
        ("sweep_seq", BI),
        ("sweep_hash", T),
        ("sweep_broken_seq", BI),
        ("swept_started_at", TS),
        ("swept_seq", BI),
    ],
    # the first rows of reads that wait for their place in the audit chain (ADR-063 section 3 amendment of 2026-12-18,
    # migration 20261218173012_audit_read_wait)
    "audit_read_wait": [
        ("id", BI),
        ("at", TS),
        ("actor_id", U),
        ("actor_kind", T),
        ("action", T),
        ("result", T),
        ("org_id", U),
        ("wg_id", U),
        ("task_id", U),
        ("session_id", U),
        ("device_id", U),
        ("target_kind", T),
        ("target_id", T),
        ("detail", J),
        ("event_id", U),
        ("agent_id", U),
        ("on_behalf_of", U),
        ("chained_seq", BI),
    ],
    # the starts of the prompt routing: a main session whose predecessor ended and hands it nothing (ADR-1191,
    # migration 20261215234412_prompt_route_start)
    "prompt_route_start": [
        ("session_id", U),
        ("task_id", U),
        ("created_at", TS),
        ("seq_mark", BI),
        ("sessions_before", INT),
        ("recorded_at", TS),
    ],
    # the platform browser's watch leases and latest live frame (KOR-44, 13-work-vm.md section 13.6, migration 0029)
    "browser_watch": [("session_id", U), ("instance", T), ("until", TS), ("kbps", INT)],
    "browser_live": [("session_id", U), ("browser_id", T), ("seq", BI), ("frame", J), ("received_at", TS)],
    # the relayed picture of a check for humans of a login, the newest only (ADR-100 amendment of 2026-12-12, migration
    # 20261212144627_request_pictures)
    "request_picture": [("request_id", U), ("frame", INT), ("after_seq", INT), ("envelope", T), ("received_at", TS)],
    # what the hub deletes or overwrites (rule E-66, migration 20261210092540_row_history)
    "row_history": [
        ("id", U),
        ("table_name", T),
        ("op", T),
        ("row_key", J),
        ("old_values", J),
        ("sel_kind", T),
        ("sel_id", U),
        ("changed_at", TS),
        ("xact", BI),
    ],
}
ARCHIVED = (
    "context_object",
    "context_chunk",
    "attachment_object",
    "attachment_chunk",
    "outbox_receipt",
    "metric_sample",
    "metric_rollup",
    "request_nonce",
)
"""The bulk tables whose removed rows move to `<table>_removed` (rule E-66, migration 20261210092541_removed_archives):
the live columns with their names and types after the order of removal and its time."""
for _table in ARCHIVED:
    EXPECTED[f"{_table}_removed"] = [("removed_seq", BI), ("removed_at", TS), *EXPECTED[_table]]
NOT_COPIED = ("outbox_receipt", "request_nonce")
"""The tables of `ARCHIVED` whose copy trigger and function decision B dropped (migration
20261214164822_narrow_archives); their archives stay with the rows copied before."""
KEEP_TABLES = ("row_history", *(f"{table}_removed" for table in ARCHIVED))
"""Append-only like the [AO] tables, but only their triggers write: the writer may read them, nothing else."""
OWNER_WRITTEN = ("audit_anchor", "event_removed", "session_open_count", "session_open_delta")
"""[AO] tables only the owner role writes (`agent-hub audit prune-reads --apply`, ADR-063 addendum of 2026-12-15; the
placeholders of removed event contents only through the owner's function `hub.prune_event_contents`, migration
20261215135002_event_contents_cleanup; the numbers of open sessions only through the owner's trigger function
`hub.session_open_delta` and fold `hub.session_open_fold`, migration 20261222182519_session_active_order): the writer
may read them, nothing else."""

UNLOGGED = ("browser_watch", "browser_live", "request_picture")
"""Live state only: the browser's watch leases and live frame (KOR-44) and the relayed picture of a check for humans
(ADR-100 amendment of 2026-12-12) - in no write-ahead log and no backup."""

APPEND_ONLY = (
    "membership_entry",
    "platform_entry",
    "event",
    "task_transition",
    "session_transition",
    "session_release",  # ADR-631, migration 0103_task_move_marks (E-66)
    "operation_transition",
    "audit",
    "audit_checkpoint",
    "audit_anchor",  # ADR-063 addendum of 2026-12-15, migration 20261215135608_audit_anchor
    "price_list",
    "fx_rate",
    "credit_entry",
    "charge",
    # referral credit (ADR-1104, migration 20261214090514_referral_credit)
    "referral",
    "charge_cover",
    "referral_paid",
    # every change of the AI value settings of an organization (ADR-1164, migration 20261214135959_ai_value_settings)
    "subscription_tier_price",
    "subscription_tier_assignment",
    "device_load",  # the load measurements of the devices (ADR-819 section 3, E-66): one row per heartbeat, kept
    # every version of a monitor's sealed check and every telling of a hit by a wake (ADR-940, migration
    # 20261211141501_monitor)
    "monitor_check",
    "monitor_tell",
    # every state a milestone took (ADR-1049 section 4, migration 20261212151830_milestones)
    "milestone_transition",
    # the kept answer of a session's link to a milestone (ADR-1049 section 8, migration 20261212151830_milestones)
    "milestone_operation",
    # every change of a core pull request the hub wrote and every task link of one (ADR-1137 section 4, migration
    # 20261214110324_core_pulls)
    "core_pull_change",
    "core_pull_task",
    # every revert of a core pull request the hub found (TASK-GLANCE, migration 20261214173809_core_pull_stages)
    "core_pull_revert",
    # a snapshot of the open pull requests and its counts per person, written once and kept (E-66, #1831, migration
    # 20261219191842_core_pull_open_history)
    "core_pull_open_snapshot",
    "core_pull_open_person",
    # what a merge left open and every change of it (ADR-1153, migration 20261214132141_merge_obligation)
    "merge_obligation",
    "merge_obligation_step",
    "merge_review",
    # the pinned answer of a session's github.merge, once per operation (ADR-1905, migration
    # 20261221135740_merge_operation)
    "merge_operation",
    # every accepted GitHub delivery, stored once and kept (E-66, ADR-1937 W1, migration
    # 20261221213000_github_delivery_raw)
    "github_delivery_raw",
    # every start and orderly stop of the hub process (agent_hub.health.restarts, migration 20261222203500_hub_start)
    "hub_start",
    # every wake, delivery, escalation and clearing of the hub's supervision of a task (ADR-1490, migration
    # 20261217164326_task_supervision)
    "task_supervision",
    # every sealed mailbox entry of a deploy target (ADR-849 section 3.4, migration 20261219165955_deploy_mailbox)
    "deploy_entry",
    # a start of the prompt routing stays a start (ADR-1191, migration 20261215234412_prompt_route_start)
    "prompt_route_start",
    # the placeholders of removed event contents (owner's decision of 2026-12-15, migration
    # 20261215135002_event_contents_cleanup)
    "event_removed",
    # a verified approval of a release of DFXswiss/agent stays as it was given (ADR-1821, migration
    # 20261219170459_release_approvals)
    "release_approval",
)

PRIMARY_KEYS: dict[str, tuple[str, ...]] = {
    # the counts of one open-pull-request snapshot per person and workgroup (#1831, migration
    # 20261219191842_core_pull_open_history)
    "core_pull_open_person": ("snapshot_id", "person_id", "wg_id"),
    "metric_latest": ("entity_kind", "entity_id"),  # #1832, migration 20261219175412_metric_latest
    "session_open_count": ("wg_id", "vm_id"),  # V57, migration 20261222182519_session_active_order
    # one item per transfer job and record (ADR-1892, migration 20261221110000_subscription_transfer)
    "subscription_transfer_item": ("transfer_id", "credential_id"),
    # the facts of one release pull request of an organization (ADR-1821, migration 20261219170459_release_approvals)
    "release_fact": ("org_id", "number"),
    "identity_bundle": ("user_id", "slot"),
    # one open decision per occasion, subject and trigger (migration 20261218193348_access_pending)
    "access_pending": ("occasion", "subject", "trigger"),
    # the figure of an organization per variant the hub last computed for the holds by urgency (ADR-1148 section 7,
    # migration 20261215092422_urgency_figure)
    "urgency_figure": ("org_id", "variant"),
    # every key a task was given in a topic: a number is the topic's, never reused (ADR-906 section 2)
    "task_key": ("topic_id", "number"),
    # one row per task and due day the job reached (ADR-906 section 9, migration 20261216091853_work_dates)
    "task_due_day": ("task_id", "day"),
    # automation (ADR-906 section 8, migration 20261219174512_automation_rules)
    "automation_rule": ("id",),
    "automation_run": ("id",),
    "automation_offer": ("id",),
    "automation_cursor": ("id",),
    # a held send per operation and subject (vault item or mailbox): each subject's user confirms an own hold (ADR-904
    # stages S2b and S2a, migration 20261212090949_hold_subjects)
    "vault_send": ("operation_id", "subject_id"),
    "hosted_orchestrator": ("user_id",),
    "hosted_orchestrator_task": ("task_id",),
    "request_nonce": ("key_id", "nonce"),
    "membership_entry": ("org_id", "seq"),
    "org_member": ("org_id", "principal_id"),
    "org_member_span": ("org_id", "principal_id", "joined_seq"),
    "org_member_span_fill": ("id",),
    "org_access_totals": ("org_id",),
    "wg_access": ("wg_id", "user_id"),
    "wg_device": ("wg_id", "device_id"),
    "org_device": ("org_id", "device_id"),
    "platform_role": ("user_id", "role"),
    "support_access": ("wg_id", "user_id", "granted_seq"),  # KOR-56, migration 0038
    "scope_epoch": ("scope", "scope_id", "epoch"),
    "key_wrap": ("scope", "scope_id", "epoch", "recipient_id"),
    "event": ("scope_id", "scope_seq"),
    "event_removed": ("scope_id", "scope_seq"),  # one placeholder per removed event (20261215135002)
    "task_transition": ("task_id", "seq"),
    "session_transition": ("session_id", "seq"),
    "session_release": ("session_id", "seq"),
    # a start of the prompt routing with the fingerprint it was recorded with (ADR-1191, migration
    # 20261215234412_prompt_route_start)
    "prompt_route_start": ("session_id", "seq_mark", "sessions_before"),
    "operation_transition": ("operation_id", "seq"),
    "dedupe_slot": ("wg_id", "epoch", "tag"),
    "device_response": ("request_id", "seq"),
    "credential_notice": ("device_id", "owner_id", "kind"),
    "github_default": ("scope", "scope_id"),
    "github_enablement": ("identity_id", "wg_id"),
    "log_query": ("operation_id", "attempt"),  # ADR-775
    "host_release": ("user_id", "wg_id"),  # ADR-904 stage S4a
    "host_request": ("operation_id", "attempt"),  # ADR-904 stage S4a
    "github_delivery_count": ("day", "outcome", "reason"),  # ADR-798 addendum 1
    # one row per budget and executor, per budget and minute, per budget and window, per App and executor, per owner and
    # executor; the reports upsert on these keys (ADR-1051, 20261212160512_github_budgets)
    "github_budget_word": ("identity", "resource", "device_id"),
    "github_budget_count": ("identity", "resource", "minute"),
    "github_budget_window": ("identity", "resource", "reset_at"),
    "github_budget_hour": ("identity", "resource", "hour"),  # ADR-1914
    "github_quota_wait": ("identity", "resource", "lane"),  # ADR-1914
    "github_limit_change": ("identity", "resource", "at"),  # ADR-1914
    "github_budget_report": ("id",),  # ADR-1914 section 2b
    "github_call_hour": ("identity", "resource", "hour", "kind", "endpoint", "outcome"),  # ADR-1914 addendum
    "github_task_hour": ("identity", "resource", "hour", "task_id"),  # ADR-1914 addendum
    "github_app_word": ("slug", "device_id"),
    "github_owner_word": ("owner", "device_id"),
    "agent_profile": ("scope", "scope_id", "name"),
    "task_mode": ("task_id", "mode"),
    "monitor_check": ("task_id", "version"),  # ADR-940, migration 20261211141501_monitor
    "monitor_tell": ("wake_id", "hit_id"),  # ADR-940, migration 20261211141501_monitor
    "milestone_transition": ("milestone_id", "seq"),  # ADR-1049, migration 20261212151830_milestones
    "milestone_operation": ("operation_id",),  # ADR-1049, migration 20261212151830_milestones
    "merge_obligation": ("id",),  # ADR-1153, migration 20261214132141_merge_obligation
    "merge_obligation_step": ("obligation_id", "seq"),  # ADR-1153, migration 20261214132141_merge_obligation
    "merge_review": ("wg_id", "epoch", "tag", "seq"),  # ADR-1153, migration 20261214132141_merge_obligation
    "device_load": ("device_id", "measured_at"),  # ADR-819, migration 20261210092700_device_load
    "metric_sample": ("entity_kind", "entity_id", "ts"),
    "metric_rollup": ("entity_kind", "entity_id", "ts"),
    "metric_rollup_2h": ("entity_kind", "entity_id", "ts"),  # migration 20261214200254_metric_rollup_2h
    "device_capacity_step": ("device_id", "step", "ts"),  # migration 20261214230136_device_capacity_step
    "runner_usage_entity": ("entity_kind", "entity_id"),  # migration 20261215032233_runner_usage
    "runner_usage_2h": ("wg_id", "ts", "owner_id", "entity_kind"),  # migration 20261215032233_runner_usage
    "runner_usage_last": ("wg_id", "day", "owner_id", "entity_kind"),  # migration 20261215032233_runner_usage
    "runner_usage_day": ("wg_id", "day", "owner_id", "entity_kind"),  # migration 20261215032233_runner_usage
    "runner_usage_hour": ("wg_id", "ts", "owner_id", "kind"),  # migration 20261215132200_runner_usage_hour
    "runner_usage_hour_kind": ("wg_id", "ts", "kind"),  # migration 20261215132200_runner_usage_hour
    "runner_usage_person_hour": ("wg_id", "ts", "owner_id"),  # migration 20261222135242_runner_usage_person_hour
    "runner_usage_person_day": ("wg_id", "day", "owner_id"),  # migration 20261215132200_runner_usage_hour
    "ci_vm": ("vm_id", "session_id"),  # migration 20261215132200_runner_usage_hour
    "test_vm": ("vm_id", "session_id"),  # ADR-1836, migration 20261219183000_test_vm
    "job_memory": ("device_id", "job_id"),
    "metric_total": ("entity_kind", "entity_id"),  # ADR-477, migration 0070_task_consumption
    "usage_model_counter": ("session_id", "model_id"),  # ADR-477, migration 0070_task_consumption
    "token_usage": ("slot", "session_id", "user_id", "access", "model_id"),  # ADR-896 section 8
    "reservation_counter": ("session_id", "vm_id", "resource", "price_id"),  # ADR-477 section 7, migration 0070
    "cost_hour": ("hour", "session_id", "source", "model_id", "price_id", "spread"),  # ADR-1010 section 4
    # ADR-1085 D15, migration 20261214122510_unheld_cost_hour
    "unheld_cost_hour": ("hour", "device_id", "bearer_kind", "bearer_id", "vm_id", "resource", "price_id"),
    "quota_snapshot": ("owner_id", "window"),
    "usage_daily": ("org_id", "day", "device_id"),
    "credit_entry": ("org_id", "n"),
    "referral_paid": ("org_id", "entry_n"),  # ADR-1104: a purchase earns once
    "referral_earning": ("org_id", "invite_id", "day"),  # ADR-1104: one row per referrer, invitation and day
    "subscription_tier_price": ("org_id", "tier", "valid_from"),  # ADR-1164: a tier's prices in time
    "subscription_tier_assignment": ("org_id", "credential_id", "set_at"),  # ADR-1164: a subscription's tiers in time
    "charge_daily": ("org_id", "day", "wg_id", "device_id", "kind"),
    "dfx_key_cost": ("device_id", "session_id"),
    "charge_person_daily": ("org_id", "day", "user_id", "kind"),
    "subscription_usage": ("credential_id", "slot", "user_id", "session_id"),
    "subscription_sample": ("credential_id", "bucket"),  # SUB-HISTORY, migration 0062_subscription_history
    "operator_sample": ("device_id", "label", "bucket"),
    "context_chunk": ("object_id", "chunk_index"),
    "attachment_chunk": ("object_id", "chunk_index"),
    "pr_link": ("wg_id", "epoch", "tag"),
    "pr_link_watch": ("wg_id", "epoch", "tag"),  # ADR-608
    "pr_link_notice": ("wg_id", "epoch", "tag"),  # ADR-608
    "pr_link_auto_merge": ("wg_id", "epoch", "tag"),  # ADR-695
    "auto_merge_state": ("wg_id", "epoch", "tag"),  # ADR-695
    "core_pull_facts": ("repo_id", "number"),  # ADR-1316 P5
    "core_pull_decision": ("repo_id", "number"),  # E-93, ADR-1869 part 1
    "pr_involvement": ("id",),  # ADR-650
    "ui_health_daily": ("day", "version", "view"),
    "ui_health_slot": ("day", "version", "view", "slot"),
    "outbox_receipt": ("device_id", "origin_seq"),
    "audit_checkpoint": ("hub_key_id", "seq"),
    "audit_anchor": ("seq",),
    "audit_verify": ("id",),
    "audit_read_wait": ("id",),  # ADR-063 section 3 amendment of 2026-12-18 (20261218173012_audit_read_wait)
    "community_wrap": ("epoch", "user_id"),
    "community_reject": ("wrapper_id", "user_id"),
    "platform_key_wrap": ("epoch", "device_id"),
    "central_certificate": ("device_id", "seq"),  # every certificate kept (E-66; 20261210111730_central_executor)
    "renewal_handover": ("id",),  # ADR-538 section 6, step P2 (20261211140635_renewal_handover)
    "minted_handover": ("id",),  # ADR-538 section 6, step P4 (20261215193222_minted_handover)
    "central_route": ("id",),  # ADR-538 section 4b, step P4 (20261216020141_central_transfer)
    "central_transfer": ("id",),  # ADR-538 section 4b, step P4 (20261216020141_central_transfer)
    "central_channel": ("id",),  # ADR-538 section 4b, step P4 (20261216122457_central_channel)
    # every version of a secret per recipient, all kept (ADR-538 section 5; 20261212130514_central_secrets)
    "central_secret": ("id", "version", "device_id"),
    # every version of a build rule, all kept (ADR-538 section 4c; 20261216102453_central_build_records)
    "build_rule": ("id", "version"),
    # every state of a build, all kept (ADR-538 section 4c; 20261216134418_central_builds)
    "central_build": ("id", "seq"),
    "platform_cred_wrap": ("user_id", "cred_epoch", "platform_epoch"),
    "browser_watch": ("session_id", "instance"),
    "deploy_entry": ("target_id", "seq"),  # ADR-849 section 3.4: seq counts per target
}

# Words that would name confidential plaintext (00-overview.md section 3) in a column; 04-crypto.md section 7 lists
# what the hub may see. `entry_text`/`header_text` hold the canonical signed structures, `statement` the session
# certificate statement, `name` only the migration name.
PLAINTEXT_WORDS = re.compile(
    r"(^|_)(title|description|prompt|answer|content|message|email|mail|url|token|password|secret|repo|branch|"
    r"body|plaintext|whiteboard_text|comment|code|params|result|filename|path)($|_)"
)
PLAINTEXT_ALLOWED = {
    ("operation", "params_event_id"),
    ("operation", "result_event_id"),
    ("operation", "error_code"),
    ("operation_transition", "error_code"),
    # the error code of a monitor's run, a code of the contract, never the check's output (ADR-940, migration
    # 20261211141501_monitor)
    ("monitor", "last_error_code"),
    ("monitor_run", "error_code"),
    # the refusal of an auto-fix order: an error code of the contract, of the session's operation or the guest
    # (ADR-1088 section 8, migration 20261214082911_pr_auto_fix)
    ("pr_fix", "error_code"),
    ("monitor_run", "result_sealed"),  # the run's result sealed under the workgroup key; the hub never opens it
    ("audit", "result"),  # closed list ok/denied/rejected/duplicate/failed
    ("audit_read_wait", "result"),  # the same closed list: the row of `audit` a read appends once chained
    ("session", "agent_path"),  # ordinals joined by dots, a subagent's place below its main agent (ADR-095)
    # the hub's own HMAC secret of a GitHub webhook, which the hub makes and must hold to verify GitHub's signature
    # (ADR-798 A1.2, 04-crypto.md section 7); no user's or organization's secret, it never leaves the hub
    ("github_hook", "secret"),
    # every GitHub delivery the hub accepted, its body as GitHub sent it, in the clear for every repository by the
    # owner's decision of 2026-12-21 (rule E-94, ADR-1937 section 4.4, migration 20261221213000_github_delivery_raw)
    ("github_delivery_raw", "body"),
    # the pull requests of the core repositories, in the clear by the owner's decision (ADR-1137 section 8, migration
    # 20261214110324_core_pulls): a repository's row ID, its default branch, a pull request's title (300 characters at
    # most) and the newest comment's ID, author and time - never a comment's text
    ("core_repo", "default_branch"),
    # the GitHub logins of `one_review_authors` of the repository's `.github/pr-guard.json` (ADR-1137 sections 4, 5
    # and 8, migration 20261214152049_core_repo_one_review)
    ("core_repo", "one_review_authors"),
    ("core_branch", "repo_id"),
    ("core_pull", "repo_id"),
    ("core_pull", "title"),
    ("core_pull", "comment_id"),
    ("core_pull", "comment_author"),
    ("core_pull", "comment_at"),
    ("core_pull", "review1_result"),  # closed list no_defect/defects/invalid
    ("core_pull", "review2_result"),
    ("core_pull", "labels"),  # the names of a pull request's labels (ADR-1137 sections 4 and 8)
    ("core_pull", "review_decision"),  # GitHub's closed list APPROVED/CHANGES_REQUESTED/REVIEW_REQUIRED, display only
    ("core_check", "repo_id"),
    ("core_review", "repo_id"),
    ("core_review", "comment_id"),
    ("core_review", "result"),  # closed list no_defect/defects/invalid
    ("core_pull_change", "repo_id"),
    ("core_pull_task", "repo_id"),
    # the core repository of a watched link's pull request, a row ID of `core_repo`, kept only for a core repository
    # (ADR-1316 P3, migration 20261221213001_pr_watch_pull; ADR-1137 section 8)
    ("pr_link_watch", "repo_id"),
    # the core repository of the pull request of a link's auto-merge setting, a row ID of `core_repo`, kept only for a
    # core repository (ADR-695 section 1 amendment of 2026-12-22, migration 20261222193551_pr_link_auto_merge_pull)
    ("pr_link_auto_merge", "repo_id"),
    # the stages of a merged core pull request (TASK-GLANCE, migration 20261214173809_core_pull_stages): the
    # repository's row ID, the name of a branch of its release flow and the head the check saw - never a file
    ("core_pull_stage", "repo_id"),
    ("core_pull_stage", "branch"),
    ("core_pull_stage", "branch_sha"),
    ("core_pull_revert", "repo_id"),
    # the facts of auto-merge the hub builds (ADR-1316 P5, migration 20261215213012_core_pull_facts): the repository's
    # row ID, never a name
    ("core_pull_facts", "repo_id"),
    # the stored decision of a pull request (E-93, ADR-1869 part 1, migration 20261222132748_e93_pull_decision): the
    # repository's row ID, never a name
    ("core_pull_decision", "repo_id"),
    # the orders of the guard of open pull requests (ADR-1517, migration 20261217203000_core_pull_orders): the
    # repository's row ID, never a name
    ("core_pull_order", "repo_id"),
    # the intents of the shadow of the hub's pull request orchestration (ADR-1661, migration
    # 20261218175158_pr_flow_intent): the repository's row ID, never a name
    ("core_pull_intent", "repo_id"),
    # the core repository row of a merge obligation (ADR-1153, migration 20261214132141_merge_obligation), an ID of
    # `core_repo` and never a name
    ("merge_obligation", "repo_id"),
    # the repository a merge order names (ADR-1433, migration 20261216200512_auto_merge_orders): `owner/name` in lower
    # case, which the hub matches against the core pull requests it reads in the clear (ADR-1137 section 8) - a name,
    # never a file or a text of the repository
    ("auto_merge_order", "repo"),
    # the repository of a merge grant and of a merge request (ADR-1660, migrations 20261218170000_merge_requests and
    # 20261219110644_merge_repo_scope): `owner/name` in lower case (a CHECK of the form) - a name, never content
    ("merge_grant", "repo"),
    ("merge_request", "repo"),
    # the same repository of a session's merge request, pinned with its operation (ADR-1905, migration
    # 20261221135740_merge_operation)
    ("merge_operation", "repo"),
    # the hub's own answer to that registration: the merge request it asked (IDs, repository, number, base, head, state
    # and the hub's codes) or a refusal code - written by the hub, never a text of a person or of the repository
    ("merge_operation", "answer"),
    # the address of a central executor's archive channel, routing metadata the executor reports from its setting
    # `ARCHIVE_URL` - an operator's host, never a user's content (ADR-538 section 4b point 3, migration
    # 20261216122457_central_channel)
    ("central_channel", "url"),
}


def _columns(connection: psycopg.Connection[Any]) -> dict[str, list[tuple[str, str]]]:
    rows = connection.execute(
        "SELECT table_name, column_name, data_type FROM information_schema.columns"
        " WHERE table_schema = 'hub' ORDER BY table_name, ordinal_position"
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


def _names_pull_request(name: str) -> bool:
    """The name of a relation, index or column says it holds pull-request data (ADR-072 section 8), but for the
    exceptions named below. No index has an exception of its own: the one index that had one, `audit_pr_outcome` on
    `hub.audit` (#1327), is built as `audit_link_outcome` and dropped by migration
    `20261215201500_audit_link_outcome`."""
    if name.startswith(("pr_link", "pr_involvement", "milestone_pr")):
        # an opaque HMAC tag of a pull request, no pull-request data (KOR-33, ADR-072 section 8; ADR-650; the link
        # rows a milestone holds, ADR-1049)
        return False
    if name.startswith("core_pull"):
        # the pull requests of the core repositories, in the clear by the owner's decision (ADR-1137 section 8,
        # migration 20261214110324_core_pulls); every other repository keeps only the opaque tag
        return False
    if name.startswith("pr_fix") or name == "pull_id":
        # auto-fix of conflicts (ADR-1088 as reworked): an order names a pull request of the hub's central state of
        # the core repositories, which the owner's decision of 2026-12-14 keeps in the clear (ADR-1137, E-83)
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
            ("audit_read_wait_kept",),  # ADR-063 section 3 amendment of 2026-12-18: only the chain place, once
            ("core_pull_changed",),
            ("core_pull_changed_by",),
            ("core_pull_claimed",),
            ("core_pull_claimed_now",),
            ("device_presence_kept",),
            ("device_retired_final",),
            ("direct_message_kept",),  # ADR-1050: only the read time changes, once (E-66)
            ("keep_in_place",),
            ("keep_row",),
            ("nonce_owner",),
            ("request_nonce_owner",),
            # the core pull request of a link's auto-merge setting (ADR-695 section 1 amendment of 2026-12-22,
            # migration 20261222193551_pr_link_auto_merge_pull)
            ("pr_link_auto_merge_pull",),
            ("prune_audit_reads",),
            ("prune_browser",),
            ("prune_terminal",),
            # the owner's rule of 2026-12-15 on stored event contents and the one way they leave the event table
            # (migration 20261215135002_event_contents_cleanup)
            ("event_contents_2026_12",),
            ("prune_event_contents",),
            ("refuse_audit_change",),
            ("refuse_change",),
            ("session_active_at",),  # V57, migration 20261222182519_session_active_order: the order key of a session
            ("session_agent_path",),
            ("session_binding_fixed",),
            ("session_combination_fixed",),  # ADR-1882, migration 20261221084416_session_combination
            # V57, migration 20261222182519_session_active_order: the open sessions' delta rows and their fold
            ("session_open_delta",),
            ("session_open_fold",),
            ("session_transition_active_at",),  # V57, the same migration: the order key moved by a new transition
            ("task_combination_fixed",),  # ADR-1027, migration 20261212110500_agent_combinations
            ("task_key_assign",),
            ("task_level",),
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
            ("task_reopen_sprint",),  # ADR-906 section 4, migration 20261216091619_sprints: a reopened task leaves
            ("task_tree_sprint",),  # ADR-906 section 4, migration 20261216091619_sprints: a task's sprint kept valid
            ("task_workflow_status",),
            ("vault_send_subject",),
            ("work_log_kept",),  # ADR-906 section 9, migration 20261214072516_work_logs: a log is only voided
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
    rows = owner.execute(
        "SELECT a.attname FROM pg_index i"
        " JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY (i.indkey)"
        " WHERE i.indrelid = %s::regclass AND i.indisprimary ORDER BY array_position(i.indkey, a.attnum)",
        (f"hub.{table}",),
    ).fetchall()
    assert tuple(row[0] for row in rows) == key


def test_every_other_table_has_a_single_column_primary_key(owner: psycopg.Connection[Any]) -> None:
    rows = owner.execute(
        "SELECT c.relname, i.indnatts FROM pg_index i JOIN pg_class c ON c.oid = i.indrelid"
        " JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'hub' AND i.indisprimary"
    ).fetchall()
    primary = dict(rows)
    assert sorted(primary) == sorted(EXPECTED)
    for table, count in primary.items():
        assert count == len(PRIMARY_KEYS.get(table, ("one",))), table


@pytest.mark.parametrize(
    ("table", "columns"),
    [
        ("user_identity", "recovery_id"),
        ("membership_entry", "entry_hash"),
        ("platform_entry", "entry_hash"),
        ("event", "id"),
        ("credential", "owner_id, kind"),
        ("audit", "hash"),
        ("invite", "registered_user"),
        ("charge", "device_id, origin_seq, part"),
        ("referral", "invite_id"),  # ADR-1104: one referred org per invitation
        ("dfx_key", "key_ref"),
        ("dfx_key", "org_id, device_id) WHERE (revoked_at IS NULL"),
        ("task", "org_id, number"),  # KOR-52
        ("session", "task_id, agent_path"),
        ("push_subscription", "endpoint"),  # migration 0067 (ADR-456)
        ("agent", "user_id, gen) WHERE (gen IS NOT NULL"),  # ADR-432, migration 0087_agents_alongside
        ("personal_rules_use", "owner_id, wg_id"),  # migration 0075_personal_rules_per_workgroup (ADR-478)
        # one bot per user among the rows not removed (migration 0099_telegram_bot, ADR-706, E-66; one user per claimed
        # bot: `test_partial_unique`)
        ("telegram_bot_use", "owner_id) WHERE (removed_at IS NULL"),
        ("telegram_bot_use", "credential_id) WHERE (removed_at IS NULL"),
        ("central_credential", "owner_id, kind) WHERE (removed_at IS NULL"),  # ADR-1027, one live record per kind
        ("task_pin", "user_id, task_id) WHERE (unpinned_at IS NULL"),  # one open pin, ADR-715, 0096_task_pins
        # ADR-906 section 9, migration 20261211180947_work_watchers: one open watch per task and person, one mention
        # per event and person
        ("task_watcher", "task_id, user_id) WHERE (ended_at IS NULL"),
        ("task_mention", "event_id, user_id"),
        # ADR-906 section 9, migration 20261214072516_work_logs: a log is replaced at most once
        ("work_log", "replaces_id) WHERE (replaces_id IS NOT NULL"),
        ("session", "moved_from) WHERE (moved_from IS NOT NULL"),  # 0103_task_move_marks: one next session (ADR-631)
        ("hosted_orchestrator_task", "user_id"),  # ADR-763, migration 0097_hosted_orchestrator_one_per_user
        ("access_decision", "session_id, seq"),  # one decision per order, ADR-818, 20261210100509_access_decisions
        # one open hit per digest of a monitor (ADR-940, migration 20261211141501_monitor)
        ("monitor_hit", "task_id, digest) WHERE (state = 'open'::text"),
        # one live review comment of a kind per pull request, head and result - defects and, for Review 2, blocks_merge,
        # a null equal to another (ADR-1145, migration 20261214181503_review_claims) - and model of a Review 2
        # (migration 20261219191839_review_claim_model)
        (
            "review_claim",
            "wg_id, tag, head, run, defects, blocks_merge, model) NULLS NOT DISTINCT WHERE (released_at IS NULL",
        ),
        # one open hold per session (ADR-1148 section 6, migration 20261214121724_urgency_hold)
        ("urgency_hold", "session_id) WHERE (released_at IS NULL"),
    ],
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
    [
        ("event", "(task_id, scope_seq)"),
        ("event", "(session_id, kind, scope_seq)"),
        ("event", "(kind, ref)"),
        ("event", "(received_at)"),
        ("event", "(session_id, scope_seq) WHERE (session_id IS NOT NULL)"),
        ("dedupe_slot", "(wg_id, epoch, tag)"),
        (
            "review_claim",
            "(wg_id, tag, head, run, defects, blocks_merge, model) NULLS NOT DISTINCT WHERE (released_at IS NULL)",
        ),
        ("wg", "(org_id) WHERE is_default"),
        ("task_attention", "(org_id, category, since DESC, task_id DESC)"),
        ("task_attention", "(wg_id, category, since)"),
        ("task_attention", "(owner_id, category, wg_id)"),
        # the open question of a task and the typed turns (ADR-076 addendum 2026-12-14, 20261214195512_open_questions)
        (
            "operation",
            "(task_id, created_at DESC, id DESC) WHERE ((state = 'succeeded'::text)"
            " AND (type = ANY (ARRAY['human.approval'::text, 'human.question'::text])))",
        ),
        (
            "session_transition",
            "(session_id, received_at) WHERE ((state = 'working'::text) AND (reason = 'typed_prompt'::text))",
        ),
        ("task_mode", "(chosen_by) WHERE (state = 'on'::text)"),
        ("event", "(task_id, received_at DESC) WHERE (kind = 'prompt'::text)"),
        ("credential", "(owner_id, kind) WHERE is_primary"),
        ("credential", "(owner_id, updated_at DESC, id DESC) WHERE (kind = 'claude_subscription'::text)"),
        ("subscription_quota", "(owner_id)"),
        ("subscription_account", "(account_ref)"),  # HOT-39, migration 0047
        ("subscription_account", "(owner_id)"),
        ("subscription_need", "(owner_id)"),  # SUB-NEED, migration 0052
        # ADR-1892, migration 20261221110000_subscription_transfer
        ("subscription_transfer", "(org_id, created_at DESC, id DESC)"),
        ("subscription_transfer_item", "(credential_id)"),
        ("subscription_transfer_item", "(to_owner) WHERE (state = 'pending'::text)"),
        ("job_memory", "(job_id)"),  # JOB-TIMELINE, migration 20261210090918_cpu_health
        ("job_memory", "(run_id) WHERE (run_id IS NOT NULL)"),
        ("subscription_usage", "(user_id, slot)"),  # KOR-75, migration 0042 (ADR-103)
        ("subscription_usage", "(owner_id)"),
        ("subscription_usage", "(session_id)"),  # ADR-103 section 5, migration 0078_subscription_usage_session
        # the AI value overview (ADR-1164, migration 20261215104012_subscription_usage_org_credential)
        ("subscription_usage", "(org_id, credential_id, slot)"),
        # the responsible person's first task.meta (ADR-1164, migration 20261214162345_event_task_meta_scope)
        ("event", "(task_id, scope_id, scope_seq) WHERE (kind = 'task.meta'::text)"),
        # SUB-HISTORY, migration 0062_subscription_history (ADR-091 section 3c)
        ("subscription_sample", "(owner_id, bucket)"),
        ("subscription_sample", "(bucket)"),
        ("operator_sample", "(bucket)"),
        ("credential", "(owner_id, updated_at DESC, id DESC) WHERE (kind = 'mailbox'::text)"),  # KOR-74, migration 0040
        ("mailbox_use", "USING gin (wgs)"),
        # the held sends of a user, both subjects (ADR-904 decision 8, migration 20261212090949_hold_subjects)
        (
            "vault_send",
            "(confirm_by, asked_at DESC, operation_id DESC, subject_id DESC) WHERE (confirm_by IS NOT NULL)",
        ),
        ("push_subscription", "(user_id, created_at)"),  # migration 0067 (ADR-456)
        ("approval_passkey", "(user_id, created_at)"),  # migration 20261216011500_approval_passkey (ADR-849)
        ("pr_link", '(wg_id, created_at DESC, epoch DESC, tag COLLATE "C" DESC)'),
        ("pr_link", "(session_id)"),  # spec 16 section 18.6, migration 0079_pr_link_session
        # the open list of a workgroup (`state=open`), migration 20261212090638_pr_link_open
        ("pr_link", '(wg_id, created_at DESC, epoch DESC, tag COLLATE "C" DESC) WHERE (outcome IS NULL)'),
        ("pr_link_notice", "(task_id)"),  # ADR-608, migration 0093_pr_watch
        # ADR-1088, migration 20261214082911_pr_auto_fix
        (
            "pr_fix",
            "(pull_id, head_sha, base_sha) WHERE ((cleared_at IS NULL) AND (state <> 'blocked'::text))",
        ),
        ("pr_fix", "(pull_id, ordered_at DESC)"),
        ("pr_fix", "(ordered_at) WHERE (state = ANY (ARRAY['ordered'::text, 'handed'::text, 'taken'::text]))"),
        ("pr_fix", "(task_id)"),
        (
            "pr_fix",
            "(task_id) WHERE ((state = ANY (ARRAY['ordered'::text, 'handed'::text, 'taken'::text]))"
            " AND (settled_at IS NULL))",
        ),
        ("pr_fix", "(session_id) WHERE (state = ANY (ARRAY['ordered'::text, 'handed'::text]))"),
        # ADR-2020 section 4 (ML-03), migration 20261222201830_launcher_orders: a device's queued orders in their order
        # and the overdue ones of the job launcher.expire, each one probe
        ("launcher_order", "(device_id, created_at) WHERE (state = 'queued'::text)"),
        ("launcher_order", "(expires_at) WHERE (state = 'queued'::text)"),
        # ADR-1517, migrations 20261217203000_core_pull_orders and 20261219185000_open_pull_counts
        (
            "core_pull_order",
            "(repo_id, number, head_sha, kind)"
            " WHERE (kind = ANY (ARRAY['gave_up'::text, 'waits'::text, 'no_task'::text]))",
        ),
        ("core_pull_order", "(repo_id, number, head_sha, kind, ordered_at DESC)"),
        ("core_pull_order", "(session_id, ordered_at) WHERE (delivered_at IS NULL)"),
        # ADR-1661, migrations 20261218175158_pr_flow_intent and 20261218175406_core_pull_ended
        ("core_pull_intent", "(org_id, key)"),
        ("core_pull_intent", "(repo_id, number, head_sha, recorded_at)"),
        ("core_pull", "(closed_at, repo_id, number) WHERE (state <> 'open'::text)"),
        ("core_pull", "(repo_id, number) WHERE (state = 'open'::text)"),
        # E-93, ADR-1869 part 1, migration 20261222132748_e93_pull_decision: the decisions whose pull request may end
        ("core_pull_decision", "(repo_id, number) WHERE (verdict <> 'ended'::text)"),
        # ADR-1661 step 5, migrations 20261218193540_core_pull_intent_run and 20261218193541_core_pull_intent_recorded
        ("core_pull_intent_run", "(org_id, key, outcome)"),
        ("core_pull_intent_run", "(org_id, key) WHERE (outcome <> 'claimed'::text)"),
        ("core_pull_intent", "(recorded_at, org_id, key)"),
        # the read-only view of the intents (ADR-1661), migration 20261219082502_core_pull_intent_org_recorded
        ("core_pull_intent", "(org_id, recorded_at DESC, id DESC)"),
        ("pr_involvement", "(wg_id, epoch, tag, at, id)"),  # ADR-650, migration 0081_pr_involvement
        ("pr_involvement", "(task_id)"),
        ("task", "(org_id, owner_id, last_activity_at DESC, id DESC) WHERE (state <> 'closed'::text)"),  # KOR-52
        ("audit", "(on_behalf_of, seq DESC) WHERE (on_behalf_of IS NOT NULL)"),
        ("event", "(task_id, scope_seq DESC) WHERE (kind = 'task.agent_name'::text)"),
        ("session", "(wg_id, created_at DESC, id DESC)"),  # KOR-53, migration 0039 (ADR-097)
        # V57, migration 20261222182519_session_active_order: the newest open sessions of a workgroup, the ended ones
        ("session", "(wg_id, active_at DESC, id DESC) WHERE (ended_at IS NULL)"),
        ("session", "(wg_id, ended_at) WHERE (ended_at IS NOT NULL)"),
        ("session_open_delta", "(wg_id)"),
        ("operation", "(wg_id, created_at DESC, id DESC)"),
        # ADR-538 step P1, migration 20261210111730_central_executor: the routed operations the desired state reads
        ("operation", "(device_id, decided_at) WHERE (executor_id IS NOT NULL)"),
        (
            "operation",
            "(executor_id, decided_at) WHERE ((executor_id IS NOT NULL)"
            " AND (state = ANY (ARRAY['accepted'::text, 'executing'::text])))",
        ),
        # 0105_handed_runs (ADR-631 section 8): the runs and checks booked on a device
        ("operation", "(handed_to) WHERE (handed_to IS NOT NULL)"),
        ("ci_handover", "(target_id) WHERE (state = ANY (ARRAY['booked'::text, 'running'::text]))"),
        ("context_object", "(org_id) WHERE ((kind = 'workspace'::text) AND (released_at IS NULL))"),
        ("audit", "(wg_id, seq DESC) WHERE (wg_id IS NOT NULL)"),
        ("task", "(wg_id, status, last_activity_at DESC, id DESC)"),  # KOR-77, migration 0044 (ADR-107)
        ("task", "(wg_id, assignee_id, last_activity_at DESC, id DESC) WHERE (assignee_id IS NOT NULL)"),
        ("task", "(wg_id, topic_id, last_activity_at DESC, id DESC) WHERE (topic_id IS NOT NULL)"),
        # ADR-455 section 4, migration 0082_task_links: one link of a kind per unordered pair
        ("task_link", "(LEAST(from_task_id, to_task_id), GREATEST(from_task_id, to_task_id), kind)"),
        ("task_link", "(from_task_id)"),
        ("task_link", "(to_task_id)"),
        # ADR-715, migration 0096_task_pins: the open pins of a person in an organization, and the pins of a task
        ("task_pin", "(user_id, org_id, pinned_at DESC) WHERE (unpinned_at IS NULL)"),
        ("task_pin", "(task_id)"),
        # ADR-906 section 9, migration 20261211180947_work_watchers: the open watchers of a task newest first, the
        # watches of a person, the mentions of a task
        ("task_watcher", "(task_id, since DESC, id DESC) WHERE (ended_at IS NULL)"),
        ("task_watcher", "(user_id, task_id)"),
        ("task_mention", "(task_id)"),
        # ADR-906 section 9, migration 20261214072516_work_logs: the logs of a task newest first, and the live logs
        # with their seconds for the sums
        ("work_log", "(task_id, created_at DESC, id DESC)"),
        ("work_log", "(task_id) INCLUDE (seconds) WHERE (voided_at IS NULL)"),
        # ADR-906 sections 5 and 9, migration 20261216091853_work_dates: a date within the workgroup of the task list,
        # the open tasks of a due day for the job, the due days in the order a rule reads them
        ("task", "(wg_id, due_date) WHERE (due_date IS NOT NULL)"),
        ("task", "(wg_id, start_date) WHERE (start_date IS NOT NULL)"),
        ("task", "(due_date, id) WHERE ((due_date IS NOT NULL) AND (status <> 'completed'::text))"),
        ("task_due_day", "(at, task_id)"),
        # inventory V39, migration 20261222125420_task_follow: the running follows in the order the job takes them
        ("task_follow", "(next_at, task_id) WHERE (state = 'running'::text)"),
        # ADR-818, migration 20261210100509_access_decisions: the placements on a subscription, and the decisions of an
        # organization by time
        ("session_access", "(key) WHERE ((key IS NOT NULL) AND applied)"),
        ("access_decision", "(org_id, decided_at)"),
        # ADR-818 section 6, migration 20261210100510_access_limits: the observations of an access (its streak), of a
        # session
        # (the limit of the untrusted guest) and of an organization; the limits of an access and of an organization
        ("access_observation", "(access_key, at) WHERE (access_key IS NOT NULL)"),
        ("access_observation", "(session_id, at)"),
        ("access_observation", "(org_id, received_at)"),
        ("access_limit", "(access_key, at)"),
        ("access_limit", "(org_id, created_at)"),
        # ADR-1148 section 6, migration 20261214121724_urgency_hold: the holds of a task by time, the open holds of an
        # organization
        ("urgency_hold", "(task_id, held_at)"),
        (
            "urgency_hold",
            "(org_id) WHERE (released_at IS NULL)",
        ),  # the time window of the audit lists, migration 0084_audit_time_window (rule E-58)
        ("audit", "(org_id, at) WHERE (org_id IS NOT NULL)"),
        ("audit", "(actor_id, at) WHERE ((actor_id IS NOT NULL) AND (org_id IS NULL))"),
        ("audit", "(agent_id, at) WHERE (agent_id IS NOT NULL)"),
        # the keep tables by table and time and by their export selection (rule E-66, migration
        # 20261210092540_row_history), the archives by their export key (migration 20261210092541_removed_archives)
        ("row_history", "(table_name, changed_at)"),
        ("row_history", "(sel_kind, sel_id)"),
        ("context_object_removed", "(org_id)"),
        ("context_chunk_removed", "(object_id)"),
        ("attachment_object_removed", "(org_id)"),
        ("attachment_chunk_removed", "(object_id)"),
        ("outbox_receipt_removed", "(device_id)"),
        ("metric_sample_removed", "(device_id)"),
        ("metric_rollup_removed", "(device_id)"),
        ("request_nonce_removed", "(owner_kind, owner_id)"),
        # the archive trigger of the chunks finds a removed object and the newer checkpoints of its session (migration
        # 20261214164822_narrow_archives)
        ("context_object_removed", "(id)"),
        ("context_object_removed", "(session_id, id) WHERE ((kind = 'context'::text) AND (state = 'complete'::text))"),
        # the owner of a removed credential record for the history of its cascade children (`github_app`)
        (
            "row_history",
            "(((row_key ->> 'id'::text))) WHERE ((table_name = 'credential'::text) AND (op = 'delete'::text))",
        ),
        # production logs, migration 0106_production_logs (ADR-775)
        ("logs_release", "(org_id)"),
        # auto-merge, migration 20261211124936_auto_merge (ADR-695)
        ("auto_merge_release", "(org_id)"),
        ("log_query", "(wg_id, started_at DESC, operation_id DESC)"),
        ("log_query", "(owner_id, started_at DESC)"),
        ("log_query", "(task_id, started_at DESC)"),
        ("log_query", "(started_at) WHERE (finished_at IS NULL)"),
        # the laptop bridge, migration 20261212012623_host_bridge (ADR-904 stage S4a)
        ("host_release", "(wg_id)"),
        ("host_request", "(owner_id, created_at) WHERE (finished_at IS NULL)"),
        ("host_request", "(task_id, created_at DESC)"),
        # 0103_task_move_marks (ADR-631): the open release marks per target, read for the bookings
        ("session", "(release_target) WHERE ((release_requested_at IS NOT NULL) AND (release_closed_at IS NULL))"),
        # the working mode monitor (ADR-940, migration 20261211141501_monitor): the list of a workgroup, the runs of a
        # task and of a device, the hits of a task and the wakes of a task and those still to deliver
        ("monitor", "(wg_id, updated_at DESC, task_id DESC)"),
        ("monitor_run", "(task_id, ordered_at DESC, id DESC)"),
        ("monitor_run", "(device_id, ordered_at) WHERE (state = 'ordered'::text)"),
        ("monitor_run", "(task_id, ended_at DESC) WHERE (state = 'ok'::text)"),
        ("monitor_hit", "(task_id, opened_at DESC, id DESC)"),
        ("monitor_wake", "(task_id, ordered_at DESC, id DESC)"),
        ("monitor_wake", "(task_id, ordered_at) WHERE ((delivered_at IS NULL) AND (cancelled_at IS NULL))"),
        # ADR-1049 section 1, migration 20261212151830_milestones
        ("milestone", "(org_id, due_at, id) WHERE ((reached_at IS NULL) AND (cancelled_at IS NULL))"),
        (
            "milestone",
            "(org_id, updated_at DESC, id DESC) WHERE ((reached_at IS NOT NULL) OR (cancelled_at IS NOT NULL))",
        ),
        ("milestone_pr", "(milestone_id, wg_id, epoch, tag) WHERE (ended_at IS NULL)"),
        ("milestone_pr", "(wg_id, epoch, tag) WHERE (ended_at IS NULL)"),
        ("milestone_task", "(milestone_id, task_id) WHERE (ended_at IS NULL)"),
        ("milestone_task", "(task_id) WHERE (ended_at IS NULL)"),
        ("milestone_item", '(milestone_id, "position") WHERE (ended_at IS NULL)'),
        # rule E-87, migration 20261215134311_session_live: the reads of the live sessions' access orders
        ("session", "(id) WHERE (state <> ALL (ARRAY['stopped'::text, 'failed'::text]))"),
        # and the limits that can still hold, which `_UNDECIDED` probes for each live session
        ("access_limit", "(access_key) WHERE ((ended_at IS NULL) AND (kind <> 'deferred'::text))"),
        # the routing from its newest start on (ADR-1191, migrations 20261215234412_prompt_route_start and
        # 20261215234413_prompt_route_start_index): a task's starts, and its prompts from the index alone
        ("prompt_route_start", "(task_id, created_at, session_id)"),
        ("event", "(task_id, received_at) INCLUDE (id, scope_id, scope_seq, author_id) WHERE (kind = 'prompt'::text)"),
        ("event", "(task_id, scope_id, scope_seq) INCLUDE (received_at) WHERE (kind = 'prompt'::text)"),
        # rule E-87, migration 20261217172331_quota_push_indexes: an owner's credentials by kind (the device that polls
        # the owner, `agent_hub.usage.polling`) and the orders without an access (`agent_hub.models.limits._UNSERVED`)
        ("credential", "(owner_id, kind)"),
        ("session_access", "(session_id) WHERE (kind IS NULL)"),
        # ADR-1191, migration 20261218173012_audit_read_wait: the reads that still wait for their place in the chain,
        # which the sweeper's pass and `reads_waiting` read without the chained rows (`agent_hub.audit.readwait`)
        ("audit_read_wait", "(id) INCLUDE (at) WHERE (chained_seq IS NULL)"),
        # ADR-2020 (ML-03), migration 20261222201831_audit_wait_open_target: the waiting rows of one launcher order
        # (`agent_hub.audit.readwait.record_targeted`)
        ("audit_read_wait", "(action, target_id) WHERE (chained_seq IS NULL)"),
    ],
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
    [
        # ADR-906 section 3, migration 20261214072649_boards: the form of a rank, and the offset of an organization's
        # heads below the number of heads (36^10), so the trigger's sum of the clock and the offset never passes bigint
        ("task", "task_rank_form", "CHECK ((rank ~ '^[0-9a-z]{0,39}[1-9a-z]$'::text))"),
        (
            "task_counter",
            "task_counter_rank_offset",
            "CHECK (((rank_offset >= 0) AND (rank_offset < '3656158440062976'::bigint)))",
        ),
    ],
)
def test_named_checks(owner: psycopg.Connection[Any], table: str, name: str, definition: str) -> None:
    rows = owner.execute(
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid = %s::regclass AND conname = %s",
        (f"hub.{table}", name),
    ).fetchall()
    assert rows == [(definition,)]


@pytest.mark.parametrize(
    ("table", "column", "values"),
    [
        ("principal", "kind", ["user", "device"]),
        ("user_settings", "model_access", ["auto", "subscription", "api_key", "platform"]),
        ("user_settings", "locale", ["de", "en"]),
        ("user_settings", "theme", ["system", "light", "dark"]),
        # migration 20261216011500_approval_passkey (ADR-849 section 5)
        (
            "ceremony",
            "kind",
            ["register", "login", "add_passkey", "recovery", "recovery_rotate", "add_approval_passkey"],
        ),
        ("device", "kind", ["platform", "org"]),
        ("device", "state", ["pending_certification", "active", "decertified", "removed"]),
        ("invite", "scope", ["platform", "org"]),
        ("invite", "kind", ["user", "device"]),
        ("org_member", "role", ["admin", "member", "device"]),
        ("wg_access", "access", ["read", "write"]),
        ("scope_epoch", "scope", ["org", "wg", "cred"]),
        ("task", "state", ["scheduling", "starting", "working", "idle", "failed", "closed"]),
        ("task", "status", ["todo", "inProgress", "completed"]),  # KOR-77, migration 0044 (ADR-107)
        ("task", "urgency", ["low", "normal", "high", "urgent"]),
        ("session", "model_access", ["subscription", "api_key", "platform"]),
        ("session", "release_outcome", ["releasing", "cutting", "busy"]),  # ADR-631, migration 0103_task_move_marks
        ("session_release", "kind", ["requested", "answered", "cut", "closed"]),  # ADR-631, 0103_task_move_marks
        ("session_release", "outcome", ["releasing", "cutting", "busy"]),
        # the rule that ties the two columns names the reasons as well (test_context_reasons_equal_the_contract)
        (
            "session",
            "context_restore",
            [
                "restored",
                "fallback",
                "context_missing",
                "context_invalid",
                "context_unavailable",
                "version_incompatible",
                "restore_failed",
                "model_family_changed",  # ADR-791
                "context_overflow",  # ADR-064 section 1a
                "workspace_partial",
                "workspace_omitted",
                "golden_switch",  # KOR-70 (ADR-093 section 4)
                "workspace_from_git",  # ADR-072 addendum 2026-12-12
                "workspace_unsaved",
            ],
        ),
        ("context_object", "state", ["uploading", "complete"]),
        ("context_object", "kind", ["context", "log", "workspace"]),  # workspace: ADR-631, 0105_handed_runs
        ("ci_handover", "state", ["booked", "running", "ended", "gone"]),  # ADR-631, migration 0105_handed_runs
        ("ci_handover", "cancel", ["superseded", "closed", "stopped"]),
        ("attachment_object", "state", ["uploading", "complete"]),
        ("vm", "state", ["pool", "assigning", "running", "stopping", "stopped", "deleted"]),
        (
            "operation",
            "state",
            ["received", "rejected", "accepted", "duplicate", "denied", "executing", "succeeded", "failed", "expired"],
        ),
        ("whiteboard_entry", "level", ["org", "workgroup", "task"]),
        ("platform_role", "role", ["inviter", "operator", "support"]),
        ("support_release", "access", ["read", "write"]),
        ("task_attention", "category", ["needs_decision", "blocked", "working", "done"]),
        ("task_attention", "ref_kind", ["operation", "session", "user"]),  # ADR-351
        ("task_mode", "state", ["on", "off"]),
        ("task_mode", "way", ["web", "tool", "sentence", "inherited"]),
        ("task_mode", "reason", ["person", "session", "chooser_left"]),
        # the working mode monitor (ADR-940, migration 20261211141501_monitor)
        ("monitor_run", "state", ["ordered", "ok", "error", "timeout"]),
        ("monitor_hit", "severity", ["info", "warn", "critical"]),
        ("monitor_hit", "state", ["open", "cleared"]),
        # the hub's supervision (ADR-1490, migrations 20261217164326_task_supervision and
        # 20261217214854_core_repo_reconciled: `resolved` ends a wake whose case resolved)
        ("task_supervision", "event", ["woken", "delivered", "escalated", "cleared", "resolved"]),
        ("monitor_wake", "kind", ["hits", "degraded"]),
        ("session_ping", "kind", ["whiteboard.entry", "subagent.finished", "operation.finished"]),
        (
            "notification",
            "kind",
            [
                "whiteboard.entry",
                "task.idle",
                "task.failed",
                "task.attention",
                "invite.accepted",
                "rotation.required",
                "agent.account_change",
                "org.admitted",
                "operator.request",
                "device.needed",
                "model.switched",
                "prompt.waiting_for_device",
                "support.release",
                "support.access",
                "support.people",
                "subscription.attention",
                "task.reply",  # ADR-351
                "skills.failed",  # ADR-433, migration 0098_skill_sets
                "monitor.alert",  # ADR-940, migration 20261211141501_monitor
                "host.waiting",  # ADR-904 stage S4b, migration 20261212145433_host_bridge_apps
                # ADR-906 section 9, migration 20261211180947_work_watchers: the kinds of the watchers, and the
                # kinds admitted for the packages of their data (a due day, a sprint, an offer, a rule's notice)
                "task.assigned",
                "task.status",
                "task.changed",
                "task.mentioned",
                "task.due",
                "sprint.state",
                "task.agent_offer",
                "automation.notice",
                "message.direct",  # ADR-1050, migration 20261212154500_direct_messages
                "milestone.at_risk",  # ADR-1049, migration 20261212151830_milestones
                "milestone.overdue",
                "milestone.reached",
                "pr.conflict_unfixable",  # ADR-1088, migration 20261214082911_pr_auto_fix
                "model.access_none",  # 2026-12-14, migration 20261214221240_model_access_none
            ],
        ),
        ("task_watcher", "source", ["manual", "creator", "assignee", "mention", "rule"]),
        (
            "device_request",
            "kind",
            [
                "github.connect",
                "claude.login",
                "credential.check",
                "mailbox.check",
                "github.pull_status",
                "vnc.open",
                "mac.restore",
                "process.profile",
                "terminal.attach",
                "telegram.link",  # migration 0099_telegram_bot (ADR-706)
                "model.check",  # 20261212104023_central_credential (ADR-1027): central executors only
                "model.login",
                "program.login",  # 20261214065326_second_program_credentials: the second program's login
            ],
        ),
        ("device_request", "state", ["pending", "delivered", "answered", "failed", "expired"]),
        # the change notices know every credential kind, the personal rules (ADR-344, migration 0055), the KAS
        # login (migration `0061_kas_credential`), the Cloudflare Pages token (ADR-524, migration
        # `0090_cloudflare_pages_credential`), the Telegram bot (migration `0099_telegram_bot`, ADR-706) and the second
        # agent program's API key and subscription (migration `20261214065326_second_program_credentials`) too
        (
            "credential_notice",
            "kind",
            [
                "github",
                "anthropic_api_key",
                "claude_subscription",
                "mailbox",
                "dfx_debug",
                "personal_rules",
                "kas",
                "cloudflare_pages",
                "telegram_bot",
                "openai_api_key",
                "openai_subscription",
            ],
        ),
        # rows of the family `openai` written before 20261214065326_second_program_credentials stay valid (E-66)
        (
            "central_credential",
            "kind",
            ["openai_api_key", "openai_subscription", "google_api_key", "google_subscription"],
        ),
        (
            "telegram_bot_use",
            "state",
            ["unchecked", "ok", "token_revoked", "conflict", "unreachable", "mismatch"],
        ),
        ("github_default", "scope", ["org", "wg"]),
        ("push_subscription", "service", ["apple", "google", "mozilla", "microsoft"]),  # migration 0067 (ADR-456)
        ("push_subscription", "lang", ["de", "en"]),
        ("metric_sample", "entity_kind", ["device", "vm", "session", "workvm"]),
        ("metric_sample", "cpu_probe", ["ok", "unavailable"]),  # CPU-HEALTH, migration 20261210090918_cpu_health
        ("usage_counter", "cost_basis", ["provider", "list_price", "subscription_equivalent"]),
        (
            "audit",
            "actor_kind",
            ["user", "device", "session", "hub", "operator", "anonymous", "main_agent", "subagent"],  # KOR-52
        ),
        ("audit", "result", ["ok", "denied", "rejected", "duplicate", "failed"]),
    ],
)
def test_closed_value_lists(owner: psycopg.Connection[Any], table: str, column: str, values: list[str]) -> None:
    definition = _check_values(owner, table, column)
    listed = re.findall(r"'([^']*)'::text", definition)
    assert set(values) <= set(listed)
    # no other value is allowed; the task's closed ⇔ completed rule names one value of each column (ADR-107)
    tied = {"closed", "completed"} if table == "task" else set()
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
    [
        ("user_settings", "model_access", "'auto'::text"),
        ("user_settings", "locale", "'en'::text"),
        ("user_settings", "theme", "'system'::text"),
        # ADR-906 section 9: the previous hub code inserts a settings row without the preferences
        ("user_settings", "work_notifications", "'{}'::jsonb"),
        ("session", "agent_kind", "'claude-code'::text"),
        ("task", "status", "'inProgress'::text"),  # KOR-77: the previous hub code inserts agent tasks
        ("task", "urgency", "'normal'::text"),
        # a bot no device has reported yet (migration 0099_telegram_bot, ADR-706)
        ("telegram_bot_use", "state", "'unchecked'::text"),
        ("telegram_bot_use", "refused", "0"),
        ("telegram_bot_use", "blocked", "0"),
        ("telegram_bot_use", "claimed", "false"),
    ],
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


SINGLE_GRANTS: dict[str, set[str]] = {
    # the timeline of an ended job is inserted once and kept (E-66, JOB-TIMELINE, 20261210090918_cpu_health)
    "job_memory": {"SELECT", "INSERT"},
    # a report is inserted once, never changed, and deleted by the fold pass that folded it: the owner's explicit
    # exception to E-66 of 2026-12-22 for exactly these rows (ADR-1914 gap G6, KONZEPT part D); UPDATE only of the
    # identity `id`, for the row lock of the fold's FOR UPDATE SKIP LOCKED, which no table right shows; the trigger
    # `github_budget_report_no_update` refuses every UPDATE (tests/platform/hub/monitoring/test_github_capacity.py)
    "github_budget_report": {"SELECT", "INSERT", "DELETE"},
}
"""Tables whose writer grant `test_writer_rights` names one by one."""


def test_writer_rights(migrated_db: HubDatabase, owner: psycopg.Connection[Any]) -> None:
    for table in EXPECTED:
        granted = _privileges(owner, migrated_db.writer_role, table)
        if table in ("schema_version", "event_removed") or table in KEEP_TABLES or table in OWNER_WRITTEN:
            # the keep tables are written by their triggers only (rule E-66): the hub code cannot forge a row; the
            # placeholders of removed event contents only by `hub.prune_event_contents` (owner's decision of
            # 2026-12-15, migration 20261215135002_event_contents_cleanup)
            assert granted == {"SELECT"}, table
        elif table in (
            "event_audit_cover",
            "task_counter",
            "event_pruned",
            "telegram_bot_use",
            "central_credential",
            "child_prompt",
            "child_jobs",
            "log_query",
            "logs_release",
            "auto_merge_release",
            "pr_link_auto_merge",
            "auto_merge_state",
            "auto_merge_order",  # ended, never deleted (E-66, migration 20261216200512_auto_merge_orders)
            "merge_grant",  # revoked, never deleted (E-66, migration 20261218170000_merge_requests)
            "merge_request",  # ended, never deleted (E-66, migration 20261218170000_merge_requests)
            "merge_freeze",  # overwritten, never deleted (E-66, migration 20261218170000_merge_requests)
            "access_pending",  # opened and closed again, never deleted (migration 20261218193348_access_pending)
            "merge_manager",  # ended, never deleted (E-66, migration 20261218190121_merge_managers)
            "step_confirmation",  # decided and used, never deleted (E-66, migration 20261219174500_step_confirmation)
            "release_request",  # ordered or void, never deleted (E-66, migration 20261219170459_release_approvals)
            "release_fact",  # overwritten, never deleted (E-66, migration 20261219170459_release_approvals)
            "subscription_transfer",  # never deleted (E-66, ADR-1892, migration 20261221110000_subscription_transfer)
            "subscription_transfer_item",  # never deleted (E-66, ADR-1892)
            "wg_merge_constraints",  # overwritten, never deleted (E-66, migration 20261219132049_wg_merge_constraints)
            "deploy_target",  # retired, never deleted (E-66, migration 20261219165955_deploy_mailbox)
            "core_pull_facts",  # never deleted (E-66, migration 20261215213012_core_pull_facts)
            "core_pull_decision",  # overwritten, never deleted (E-66, migration 20261222132748_e93_pull_decision)
            "pr_fix_setting",
            "pr_fix",
            "pr_fix_state",
            "core_pull_order",  # never deleted (E-66, migration 20261217203000_core_pull_orders)
            "monitor_notice",
            "monitor_message",  # never deleted (E-66, migration 20261217171500_monitor_message)
            "cost_hour",
            "unheld_cost_hour",
            "metric_rollup_2h",  # derived, never deleted (E-66, migration 20261214200254_metric_rollup_2h)
            "metric_latest",  # overwritten, never deleted (E-66, migration 20261219175412_metric_latest)
            "device_capacity_step",  # derived, never deleted (E-66, migration 20261214230136_device_capacity_step)
            "runner_usage_entity",  # derived, never deleted (E-66, migration 20261215032233_runner_usage)
            "runner_usage_2h",  # derived, never deleted (E-66, migration 20261215032233_runner_usage)
            "runner_usage_last",  # derived, never deleted (E-66, migration 20261215032233_runner_usage)
            "runner_usage_day",  # derived, never deleted (E-66, migration 20261215032233_runner_usage)
            "runner_usage_hour",  # derived, never deleted (E-66, migration 20261215132200_runner_usage_hour)
            "runner_usage_hour_kind",  # derived, never deleted (E-66, migration 20261215132200_runner_usage_hour)
            "runner_usage_person_hour",  # derived, never deleted (E-66, 20261222135242_runner_usage_person_hour)
            "runner_usage_person_day",  # derived, never deleted (E-66, migration 20261215132200_runner_usage_hour)
            "ci_vm",  # derived, never deleted (E-66, migration 20261215132200_runner_usage_hour)
            "test_vm",  # derived, never deleted (E-66, ADR-1836, migration 20261219183000_test_vm)
            "work_start",  # a closed or lapsed ticket stays (E-66, migration 20261217193407_work_start_queue)
            "launcher_order",  # ended, never deleted (E-66, migration 20261222201830_launcher_orders)
            "launcher_report",  # replaced, never deleted (E-66, migration 20261222201830_launcher_orders)
            "task_combination",
            "wg_agent_default",
            "host_bridge",
            "host_release",
            "host_request",
            "org_task_handling",
            "github_budget_word",
            "github_budget_count",
            "github_budget_window",
            "github_budget_hour",  # only added to (E-66, ADR-1914, 20261221151506_github_capacity)
            "github_quota_wait",  # only added to (E-66, ADR-1914, 20261221151506_github_capacity)
            "github_limit_change",  # only appended (E-66, ADR-1914, 20261221151506_github_capacity)
            "github_call_hour",  # only added to (E-66, ADR-1914 addendum, 20261221151507_github_breakdown)
            "github_task_hour",  # only added to (E-66, ADR-1914 addendum, 20261221151507_github_breakdown)
            "github_app_word",
            "github_owner_word",
            "direct_message",
            "mac_booking",
            "mac_booking_holder",
            "credit_origin",
            "referral_earning",
            "review_claim",
        ):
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
            assert granted == {"SELECT", "INSERT", "UPDATE"}, table
        elif table in APPEND_ONLY or table in ("market_price", "access_decision", "access_observation", "repo_change"):
            # the market prices (ADR-477 section 7) are append-only for the writer by its grant alone: no refuse-change
            # trigger, since a restore replaces the seeded rows (`agent_hub.backup.restore.insert`); so is the log of
            # the decisions of a session's model access (E-66; ADR-818 section 8, migration
            # 20261210100509_access_decisions)
            assert granted == {"SELECT", "INSERT"}, table
        elif table in SINGLE_GRANTS:
            assert granted == SINGLE_GRANTS[table], table
        elif table in (
            "github_delivery",
            "task_mention",
            "task_due_day",
            "automation_run",
            "core_pull_intent",
            "core_pull_intent_run",
            "session_combination",
        ):
            # the combination of a review child is written once and its trigger refuses a change (E-66, ADR-1882,
            # migration 20261221084416_session_combination; the snapshots of the open pull requests are `APPEND_ONLY`);
            # the intents of the shadow of the hub's pull request orchestration, recorded once per key and never
            # changed (E-66; ADR-1661, migration 20261218175158_pr_flow_intent);
            # a verified GitHub delivery, append-only by its grant (E-66, ADR-798 A1.1, 0100_github_webhooks); a
            # mention is stored once and kept, append-only by its grant (E-66; ADR-906 section 9, migration
            # 20261211180947_work_watchers); a due day the job reached likewise (20261216091853_work_dates)
            assert granted == {"SELECT", "INSERT"}, table
        elif table in ("github_hook", "github_delivery_count"):
            # a hook is retired, never deleted; the daily counters only grow (E-66, ADR-798 A1.2)
            assert granted == {"SELECT", "INSERT", "UPDATE"}, table
        elif table in (
            "task_pin",
            "task_watcher",
            "work_log",
            "session_access",
            "access_limit",
            "urgency_hold",
            "urgency_figure",
            "vault_item",
            "vault_send",
            "mailbox_write",
            "repo_watch",
            "repo_snapshot",
            "repo_item",
            "renewal_handover",
            "minted_handover",
            "monitor",
            "monitor_run",
            "monitor_hit",
            "monitor_wake",
            "workflow",
            "workflow_status",
            "workflow_transition",
            "resolution",
            "topic_workflow",
            "issue_type",
            "topic_type",
            "topic_key_counter",
            "task_key",
            "task_follow",
            "board",
            "board_column",
            "board_column_status",
            "sprint",
            "automation_rule",  # replaced, disabled or archived, never deleted (E-66, ADR-906 section 8)
            "automation_offer",  # answered once, never deleted (E-66, ADR-906 section 8)
            "automation_cursor",  # the rules job's place in the audit chain, only moved forward (ADR-906 section 8)
            "milestone",
            "milestone_pr",
            "milestone_task",
            "milestone_item",
            "core_repo",
            "core_branch",
            "core_pull",
            "core_check",
            "core_review",
            "core_pull_ignore",
            "core_pull_stage",
            "core_pull_overview",
        ):
            # a board and a column are archived, a status leaves a column by an ended row (E-66; ADR-906 section 3,
            # migration 20261214072649_boards);
            # the stages of a merged core pull request are overwritten by the next check, every version kept by
            # hub.keep_row() (E-66; TASK-GLANCE, migration 20261214173809_core_pull_stages);
            # the current rows of the core repositories' pull requests are overwritten, every version kept by
            # hub.keep_row(), an unlisted repository or branch is marked (E-66; ADR-1137 section 4, migration
            # 20261214110324_core_pulls); an ignored core pull request is ended by a mark (migration
            # 20261214222314_core_pull_ignore); the list of the open pull request overview is overwritten by an
            # admin's change, every version kept by hub.keep_row() (ADR-1516, migration 20261217195912_pull_overview);
            # a handed-over renewal is kept, its confirmation is set once (E-66; ADR-538 section 6, migration
            # 20261211140635_renewal_handover); a handed-over minted token alike (migration
            # 20261215193222_minted_handover);
            # a watch is ended, never deleted (E-66; ADR-906 section 9, migration 20261211180947_work_watchers);
            # an own issue type is archived, a type a topic offers is hidden, a key is ended and a topic's counter only
            # grows - never deleted (E-66; ADR-906 section 2, migration 20261212172315_issue_types); the follow of a
            # parent's sub-tasks is overwritten by the next move and its end, every version kept by hub.keep_row()
            # (E-66; inventory V39, migration 20261222125420_task_follow);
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
            assert granted == {"SELECT", "INSERT", "UPDATE"}, table
        elif table in (
            "central_certificate",
            "relay_key",
            "relay_grant",
            "central_secret",
            "central_route",
            "central_transfer",
            "central_channel",
            "build_rule",
            "central_build",
            "central_build_read",
        ):
            # every certificate is kept, a newer one is a new row: none is changed or deleted (E-66; ADR-538,
            # migration 20261210111730_central_executor); the same for the boot keys and grants of the central model
            # relay (section 3a, migration 20261212130513_relay_grants), every version of a central secret (section
            # 5, migration 20261212130514_central_secrets), the routes and the record of the transfer relay
            # (section 4b, migration 20261216020141_central_transfer), the archive channel addresses (section 4b,
            # migration 20261216122457_central_channel) and the states of the central image builds and the reads of
            # their branches (section 4c, migration 20261216134418_central_builds)
            assert granted == {"SELECT", "INSERT"}, table
        elif table == "task_link":
            # a link is created or deleted, never changed (ADR-455 section 4, migration 0082_task_links)
            assert granted == {"SELECT", "INSERT", "DELETE"}, table
        elif table in ("ci_handover", "audit_verify", "audit_read_wait", "github_delivery_relay", "org_access_totals"):
            # a handed CI check is kept after it ended (KONZEPT E-66, migration 0105_handed_runs); the stored
            # verification of the audit chain is only moved by the job's steps, never deleted (ADR-1191, migration
            # 20261215151724_audit_verify); a read's first row that waited for its place in the chain is kept, its
            # chained_seq set once (ADR-063 section 3 amendment of 2026-12-18, migration 20261218173012_audit_read_wait)
            # - the relay's position in the stored GitHub deliveries is only moved forward, never deleted
            # (ADR-1937 section 4.5, migration 20261221213000_github_delivery_raw) - and the totals of an
            # organization's accounts and access are replaced by the job's steps, never deleted (ADR-1811, migration
            # 20261219165512_org_access_totals)
            assert granted == {"SELECT", "INSERT", "UPDATE"}, table
        else:
            assert granted == {"SELECT", "INSERT", "UPDATE", "DELETE"}, table


@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("operation", "handed_to"),
        ("ci_handover", "session_id"),
        ("ci_handover", "source_id"),
        ("ci_handover", "target_id"),
    ],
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
        "prune_audit_reads",  # ADR-063 addendum of 2026-12-15: only the owner calls it, nobody else is granted it
        "device_presence_kept",
        "keep_row",
        "keep_in_place",
        "nonce_owner",
        "request_nonce_owner",
        *(f"{table}_removed" for table in ARCHIVED if table not in NOT_COPIED),
        "session_binding_fixed",
        "task_combination_fixed",
        "device_retired_final",
        "core_pull_claimed",
        "core_pull_claimed_now",
        "core_pull_changed",
        "core_pull_changed_by",
        "pr_link_auto_merge_pull",  # migration 20261222193551_pr_link_auto_merge_pull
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
