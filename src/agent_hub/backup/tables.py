"""What an org export holds and how a stored value is written (02-data-model.md section 3, DR-01).

Every table of the hub schema has exactly one rule here, or is named in `EXCLUDED` with its reason; a test compares the
rules with the migrated schema, so a later migration that adds a table cannot be forgotten by the export. A rule is the
condition that selects the rows of one org (`%(org)s`, the ID sets of `Selection` and subqueries) and whether the rows
are append-only (two exports of one hub must agree on such a row; for every other row the newest export wins when
several exports are restored together, `agent_hub.backup.restore`).

The org's own rows are those of the org, its workgroups, tasks, sessions and operations. Rows of principals (users,
devices) belong to every org the principal is a member of, so they appear in each of its exports. The platform log,
the platform roles and invitations, the platform devices, the audit chain and its checkpoints are hub-wide: they are
single hash chains (or derived from one) that can only be verified and continued as a whole, so every self-contained
export carries them completely (decision DR-01 1). The community (ADR-069) belongs to all users of the hub and is
carried completely by every self-contained export as well. In the split form of a backup the hub-wide file carries the
tables of `HUB_WIDE` once and its org files leave them out; the rules that select by a platform scope or kind (the
platform invitations, the platform devices, the hub's nonces, `row_history` of kind `hub`) stay in every org file.

Values are written by their column type (`encode`/`decode`): `uuid` and text as JSON strings, integers and booleans as
JSON literals, `timestamptz` as `YYYY-MM-DDTHH:MM:SS.ffffffZ` (microseconds: the stored precision), `date` as
`YYYY-MM-DD`, `time` (without a zone) as `HH:MM:SS` (`.ffffff` only for a value with fractions), `bytea` as b64u,
`jsonb` as its JSON value, `real` as a JSON number, `numeric` as a JSON string of its exact decimal digits
(`-?[0-9]+(.[0-9]+)?`, never an exponent, so no digit is lost), `text[]` as a JSON array of strings, `uuid[]` as a JSON
array of `uuid` strings (read back as `uuid[]`; a file written before kept such a column only when it was empty, `[]`),
`int8[]` and `int4[]` as JSON arrays of integers (an `int4[]` read back only within the signed 32-bit range),
`timestamptz[]` as a JSON array of `timestamptz` strings in the form above, `float8[]` as a JSON array of numbers,
`bool[]` as a JSON array of booleans, null where an element is null.
An array column is known by its element type (`Column.data_type` `<element>[]`, from the catalog's `udt_name`). A column
of any other type stops the export (`ValueUnwritable`), so a new type needs a new rule here.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time
from decimal import Decimal
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.crypto.encoding import b64u_decode, b64u_encode, is_b64u

FORMAT = "agent-hub-export-v1"
SCHEMA = "hub"

ORG_ROWS = "org_id = %(org)s"
WG_ROWS = "wg_id = ANY(%(wgs)s)"
USER_ROWS = "user_id = ANY(%(users)s)"
DEVICE_ROWS = "device_id = ANY(%(devices)s)"
ALL_ROWS = "TRUE"
# The org's tasks, sessions and operations grow with its work: selected by subqueries in the export's snapshot, never
# as ID lists in memory (HOT-27).
TASK_ROWS = "task_id IN (SELECT id FROM hub.task WHERE org_id = %(org)s)"
SESSION_ROWS = "session_id IN (SELECT id FROM hub.session WHERE org_id = %(org)s)"
OPERATION_ROWS = "operation_id IN (SELECT id FROM hub.operation WHERE org_id = %(org)s)"
CONTEXT_CHUNK_ROWS = "object_id IN (SELECT id FROM hub.context_object WHERE org_id = %(org)s)"
ATTACHMENT_CHUNK_ROWS = "object_id IN (SELECT id FROM hub.attachment_object WHERE org_id = %(org)s)"
GITHUB_APP_ROWS = "identity_id IN (SELECT id FROM hub.credential WHERE owner_id = %(org)s)"
# Rule E-66: an archived chunk belongs to an archived object of the org (the hub removes chunks only with their object)
REMOVED_CONTEXT_CHUNK_ROWS = "object_id IN (SELECT id FROM hub.context_object_removed WHERE org_id = %(org)s)"
REMOVED_ATTACHMENT_CHUNK_ROWS = "object_id IN (SELECT id FROM hub.attachment_object_removed WHERE org_id = %(org)s)"
MILESTONE_ROWS = "milestone_id IN (SELECT id FROM hub.milestone WHERE org_id = %(org)s)"
"""The recorded states of the org's milestones (ADR-1049 section 4), selected by their milestone."""
OBLIGATION_ROWS = "obligation_id IN (SELECT id FROM hub.merge_obligation WHERE org_id = %(org)s)"
"""The steps of the org's merge obligations (ADR-1153), selected by their obligation."""
OWNED_DEVICE_ROWS = "device_id IN (SELECT id FROM hub.device WHERE owner_org = %(org)s)"
"""The devices the org owns: a VM start queue names the tasks a device waits for, of every org on a platform device,
so only the owner's export carries it (and only the entries of its own tasks, `QUEUE_ENTRIES`)."""
OWN_ORG_ROWS = frozenset(
    {
        ORG_ROWS,
        WG_ROWS,
        TASK_ROWS,
        SESSION_ROWS,
        OPERATION_ROWS,
        CONTEXT_CHUNK_ROWS,
        ATTACHMENT_CHUNK_ROWS,
        GITHUB_APP_ROWS,
        REMOVED_CONTEXT_CHUNK_ROWS,
        REMOVED_ATTACHMENT_CHUNK_ROWS,
        OWNED_DEVICE_ROWS,
        MILESTONE_ROWS,
        OBLIGATION_ROWS,
    }
)
"""Conditions only the export of the org that owns the rows selects (its org, workgroups, tasks, sessions, operations,
objects, company records and owned devices): such a row is in one file of a restore. Every other condition may select a
row in several files (hub-wide rows, rows of a principal of several orgs), which the restore compares across the
files."""
SCOPE_ROWS = (
    "(scope = 'org' AND scope_id = %(org)s) OR (scope = 'wg' AND scope_id = ANY(%(wgs)s))"
    " OR (scope = 'cred' AND (scope_id = ANY(%(users)s) OR scope_id = %(org)s))"
)
HISTORY_ROWS = (
    "(sel_kind = 'org' AND sel_id = %(org)s) OR (sel_kind = 'wg' AND sel_id = ANY(%(wgs)s))"
    " OR (sel_kind = 'user' AND sel_id = ANY(%(users)s))"
    " OR (sel_kind = 'device' AND table_name <> 'device_vm_queue' AND sel_id = ANY(%(devices)s))"
    " OR (table_name = 'device_vm_queue' AND sel_id IN (SELECT id FROM hub.device WHERE owner_org = %(org)s))"
    " OR (sel_kind = 'task' AND sel_id IN (SELECT id FROM hub.task WHERE org_id = %(org)s))"
    " OR (sel_kind = 'session' AND sel_id IN (SELECT id FROM hub.session WHERE org_id = %(org)s))"
    " OR sel_kind = 'hub'"
)
"""The kept rows of the org (rule E-66, `agent_hub.storage.history`): selected like the live rows they were - by the
org, its workgroups, users, devices, tasks and sessions. `hub` rows belong to the hub-wide tables (the community, the
platform's invitations), which every self-contained export carries completely, so every export carries their history
as well - every org file of the split form too, since `row_history` is no table of `HUB_WIDE`. The
history of a VM start queue follows its live rule (`OWNED_DEVICE_ROWS`, `QUEUE_ENTRIES`)."""


def queue_entries(column: str) -> str:
    """The entries of a VM start queue (`column`, a JSON array) that name a task of the org; an entry of another org's
    task or of no task leaves the export."""
    return (
        f"COALESCE((SELECT jsonb_agg(e ORDER BY n) FROM jsonb_array_elements({column}) WITH ORDINALITY AS q(e, n)"
        " WHERE e ->> 'task_id' IN (SELECT id::text FROM hub.task WHERE org_id = %(org)s)), '[]'::jsonb)"
    )


QUEUE_ENTRIES: Mapping[str, str] = {"entries": queue_entries("entries")}
_KEPT_ENTRIES = queue_entries("old_values -> 'entries'")
HISTORY_EXPORT: Mapping[str, str] = {
    "old_values": (
        "CASE WHEN table_name = 'device_vm_queue' AND old_values ? 'entries'"
        f" THEN jsonb_set(old_values, '{{entries}}', {_KEPT_ENTRIES})"
        " WHEN table_name = 'device_presence' THEN old_values - 'inbox_drained' - 'reported_states'"
        " - 'worked_at' - 'operations_waiting'"
        " ELSE old_values END"
    ),
}
"""The kept old values as they leave the hub: a VM start queue only with the entries of the org's own tasks; a
device's presence without the workgroups a pull drained and the session states of its heartbeat (other orgs'
workgroups and sessions, `PRESENCE_EXPORT`)."""
NONCE_ROWS = (
    "(owner_kind = 'device' AND owner_id = ANY(%(devices)s)) OR (owner_kind = 'user' AND owner_id = ANY(%(users)s))"
    " OR (owner_kind = 'session' AND owner_id IN (SELECT id FROM hub.session WHERE org_id = %(org)s))"
    " OR owner_kind = 'hub'"
)
"""A request nonce by the owner of its key (`hub.nonce_owner()`): a device, a user (its agents and browser sessions),
the org of an orchestrator pairing's session, or the hub (the platform root). `none` (a key without an owner) goes
into no export."""
CEREMONY_ROWS = (
    "user_id = ANY(%(users)s)"
    " OR (user_id IS NULL AND invite_id IN (SELECT id FROM hub.invite WHERE org_id = %(org)s))"
    " OR (user_id IS NULL AND pairing_id IN (SELECT id FROM hub.agent WHERE user_id = ANY(%(users)s)))"
    " OR (user_id IS NULL AND pairing_id IN (SELECT id FROM hub.agent WHERE user_id IS NULL"
    " AND session_id IN (SELECT id FROM hub.session WHERE org_id = %(org)s)))"
    " OR (user_id IS NULL AND invite_id IN (SELECT id FROM hub.invite WHERE org_id IS NULL))"
)
"""A ceremony by its user; before it has one, by the org of its invitation or by the pairing it confirms (the
pairing's user, else the org of an orchestrator pairing's session); a ceremony of a platform invitation goes to every
export; any other (a login without a pairing, the login of an anonymous pairing) goes into none: it belongs to no org
(KONZEPT part D, E-66 (f)). The pairing is read from the live `hub.agent`, for the user and the session alike."""
ZEROS = "decode(repeat('00', 32), 'hex')"
CEREMONY_EXPORT: Mapping[str, str] = {
    "challenge": ZEROS,
    "hub_value": f"CASE WHEN hub_value IS NULL THEN NULL::bytea ELSE {ZEROS} END",
    "expires_at": "GREATEST(LEAST(expires_at, %(now)s), created_at + interval '1 microsecond')",
}
"""A ceremony leaves the hub without its challenge and hub value, and spent (`TableRule("ceremony")`)."""
PRESENCE_EXPORT: Mapping[str, str] = {
    "inbox_drained": "NULL::uuid[]",
    "reported_states": "NULL::jsonb",
    "worked_at": "NULL::jsonb",
    "operations_waiting": "NULL::jsonb",
    "disconnected_at": "COALESCE(disconnected_at, %(now)s)",
}
"""A device's last contact leaves the hub as ended at the latest at the export: a restored hub counts the device as
offline until it connects to the restored hub (as without the row). The workgroups its last pull drained
(`inbox_drained`) stay behind: a platform device drains the workgroups of every org it serves, and the row is in the
export of every such org, which the restore compares; the column is read only while the connection lasts
(`agent_hub.scheduler.load`) and a connect clears it, so the ended restored row needs none. The same holds for the
session states of its last heartbeat (`reported_states`) and the times its sessions were last named at work
(`worked_at`): a platform device runs sessions of every org it serves. Its waiting operations (`operations_waiting`) are
those of every org as well, and the restored hub counts its own."""


@dataclass(frozen=True)
class TableRule:
    """The rows of `table` that belong to the export of one org."""

    table: str
    where: str
    append_only: bool = False
    seeded: bool = False
    """The migration inserts a row (an empty database holds it), or a trigger of a table restored before it does while
    the restore inserts that table's rows; the restore replaces them by the exported rows."""
    columns: Mapping[str, str] = field(default_factory=dict)
    """SQL expressions that replace stored columns in the export (a value that must not leave the hub as it is);
    `%(now)s` is the export time."""


AGENT_EXPORT: Mapping[str, str] = {
    "state": "'revoked'",
    "bundle_ct": "NULL::bytea",
    "user_ct": "NULL::bytea",
    "handover_ct": "NULL::bytea",
    "revoked_at": "COALESCE(revoked_at, %(now)s)",
}

RULES: tuple[TableRule, ...] = (
    # Principals first: user_identity, user_settings and device reference principal; the context tables reference
    # task and context_object (the only other foreign keys, KOR-33).
    TableRule("principal", "id = ANY(%(principals)s)"),
    TableRule("user_identity", USER_ROWS),
    TableRule("user_settings", USER_ROWS),
    TableRule("identity_bundle", USER_ROWS),
    TableRule("passkey", USER_ROWS),
    TableRule("approval_passkey", USER_ROWS),
    TableRule("browser_session", USER_ROWS),
    # agents of the org's users (ADR-056); open pairings (no user yet) live ten minutes and are not exported. An agent
    # is exported revoked and without its sealed identity (review L3, decisions KOR-24): an export file never opens an
    # access, and a restored hub has no working agent (the user pairs again).
    TableRule("agent", USER_ROWS, columns=AGENT_EXPORT),
    # the person's step confirmations of the org's users' agents (ADR-1750 gap G1): bound to one request and expired
    # within minutes, so a restored row admits nothing
    TableRule("step_confirmation", USER_ROWS),
    # the own proofs of the org's users' agents (ADR-4880): an agent is restored revoked, so no restored row is acted on
    TableRule("agent_proof", USER_ROWS),
    # who runs the user's passes, who leads what, and the watched tasks: IDs, names of sessions and times only
    TableRule("orchestrator_claim", USER_ROWS),
    TableRule("orchestrator_lead", USER_ROWS),
    TableRule("orchestrator_passes", USER_ROWS),
    TableRule("orchestrator_watch", USER_ROWS),
    # the nonces of the org's devices, of its users' agents and browser sessions and of its sessions' orchestrator
    # pairings, and those of the hub's own keys (the owner the insert stored, 20261210092541_removed_archives), live and
    # those the replay window moved out (rule E-66)
    TableRule("request_nonce", NONCE_ROWS),
    TableRule("request_nonce_removed", NONCE_ROWS, append_only=True),
    # the passkey ceremonies of the org's users, invitations and pairings without their secrets (rule E-66): the
    # challenge as zeros (the column needs 32 bytes), a hub value as zeros where one was set (the recovery readers tell
    # the two kinds of `recovery` ceremony apart by it), expired at the export at the latest: none completes
    TableRule("ceremony", CEREMONY_ROWS, columns=CEREMONY_EXPORT),
    TableRule("device", "id = ANY(%(devices)s)"),
    TableRule("device_enrollment", DEVICE_ROWS),
    TableRule("invite", "org_id = %(org)s OR scope = 'platform'"),
    TableRule("org", "id = %(org)s"),
    TableRule("membership_entry", ORG_ROWS, append_only=True),
    TableRule("platform_entry", ALL_ROWS, append_only=True),
    TableRule("org_member", ORG_ROWS),
    # every membership of a member, one row per join (migration of `org_member_span`, a projection of the log)
    TableRule("org_member_span", ORG_ROWS),
    TableRule("wg", ORG_ROWS),
    TableRule("wg_access", WG_ROWS),
    TableRule("wg_device", WG_ROWS),
    TableRule("org_device", ORG_ROWS),
    TableRule("wg_placement", WG_ROWS),
    TableRule("wg_vm_policy", WG_ROWS),
    TableRule("wg_agent_default", WG_ROWS),  # the default combination of new tasks (ADR-1027)
    # the deploy targets of a workgroup and their sealed mailbox, append-only (ADR-849 sections 3 and 4, migration
    # 20261219165955_deploy_mailbox)
    TableRule("deploy_target", WG_ROWS),
    TableRule("deploy_entry", WG_ROWS, append_only=True),
    # the attention records of open deploy requests (ADR-849 section 7): a projection the job `deploy.attention` derives
    # again; exported like `task_attention`, so an import shows the open requests at once
    TableRule("deploy_attention", WG_ROWS),
    TableRule("platform_role", ALL_ROWS),
    TableRule("platform_policy", ALL_ROWS),  # the switches of the platform log (ADR-079)
    # support (ADR-096): the roster with its names is hub-wide like the platform roles; releases belong to the org
    TableRule("support_person", ALL_ROWS),
    TableRule("support_release", ORG_ROWS),
    TableRule("support_access", WG_ROWS),
    # the first accesses still to be told (migration 20261227101518_support_access_due): the job tells the restored ones
    TableRule("support_access_due", ORG_ROWS),
    # the organizations still to be told of a change of the roster (migration 20270102014000_support_people_due): a row
    # names several organizations, so it belongs to none of them
    TableRule("support_people_due", ALL_ROWS),
    TableRule("scope_epoch", SCOPE_ROWS),
    TableRule("key_wrap", SCOPE_ROWS),
    TableRule("scope_head", "scope_id = %(org)s OR scope_id = ANY(%(wgs)s)"),
    TableRule("event", ORG_ROWS, append_only=True),
    # how far the audit job summarised the events of `BATCHED_KINDS` of the org's scopes (ADR-063 section 4)
    TableRule("event_audit_cover", "scope_id = %(org)s OR scope_id = ANY(%(wgs)s)"),
    # what the cleanups (HOT-37, ADR-111 section 2) and the 14-day retention (ADR-3022) removed per scope: the restore
    # checks the gaps with it
    TableRule("event_pruned", "scope_id = %(org)s OR scope_id = ANY(%(wgs)s)"),
    # the placeholders of the events the class event-contents-2026-12 removed (owner's decision of 2026-12-15)
    TableRule("event_removed", "scope_id = %(org)s OR scope_id = ANY(%(wgs)s)", append_only=True),
    TableRule("device_stream", DEVICE_ROWS),
    # the decisions of the org's devices and the defaults of the platform and the kinds (ADR-820, 20261221211500): the
    # migration seeds the platform and kind defaults, which the exported rows replace
    TableRule("device_decision", "device_id IS NULL OR device_id = ANY(%(devices)s)", seeded=True),
    # the last contact of the org's devices (0095_device_presence_kept), ended at the export at the latest, and the
    # newest VM start queue of the devices it owns with the entries of its own tasks (rule E-66: no longer runtime
    # state that only the hub had)
    TableRule("device_presence", DEVICE_ROWS, columns=PRESENCE_EXPORT),
    TableRule("device_vm_queue", OWNED_DEVICE_ROWS, columns=QUEUE_ENTRIES),
    TableRule("outbox_receipt", DEVICE_ROWS),
    TableRule("outbox_receipt_removed", DEVICE_ROWS, append_only=True),
    # the workflows of the org with their statuses and transitions, its resolutions and the workflow of each topic
    # (ADR-906 section 1): before the task rows, whose own status and resolution refer to them
    TableRule("workflow", ORG_ROWS),
    TableRule("workflow_status", ORG_ROWS),
    TableRule("workflow_transition", ORG_ROWS),
    TableRule("resolution", ORG_ROWS),
    TableRule("topic_workflow", ORG_ROWS),
    # the own issue types of the org and the types each topic offers (ADR-906 section 2): before the task rows, whose
    # own type refers to them
    TableRule("issue_type", ORG_ROWS),
    TableRule("topic_type", ORG_ROWS),
    # the version of each list (migration 20261223132236_topic_type_list_version), after the lists: the trigger of
    # topic_type counts each restored list at 1, and those rows give way to the exported versions (`seeded`), so a
    # restored list keeps the version a caller read before and none is handed out again for another list; `xact`, the
    # source's transaction that counted last, is exported as 0, which no transaction has, so the next write counts
    TableRule("topic_type_list", ORG_ROWS, seeded=True, columns={"xact": "0::bigint"}),
    # the boards of the org's topics (ADR-906 section 3): a column refers to its board, a status of a column to both and
    # to the workflow's status; before the task rows, because a task's sprint refers to a sprint of a board
    TableRule("board", ORG_ROWS),
    TableRule("board_column", ORG_ROWS),
    TableRule("board_column_status", ORG_ROWS),
    # the sprints of the org's boards (ADR-906 section 4): after their board, before the task rows that name them
    TableRule("sprint", ORG_ROWS),
    TableRule("task", ORG_ROWS),
    # the keys of the org's topics (ADR-906 section 2): after the task rows they name; exported keys keep their
    # numbers, so each topic's counter continues
    TableRule("topic_key_counter", ORG_ROWS),
    TableRule("task_key", ORG_ROWS),
    # the numbering of the org's tasks (ADR-095 section 1): exported rows keep their numbers, so the counter continues
    TableRule("task_counter", ORG_ROWS),
    # the combination each task of the org was created with (ADR-1027): it stays the task's for its whole life
    TableRule("task_combination", TASK_ROWS),
    # the hosted orchestrator of a user whose task is one of the org's (ADR-320): it stays the user's one orchestrator
    TableRule("hosted_orchestrator", TASK_ROWS),
    # the user's hosted orchestrators with their numbers whose tasks are the org's (ADR-432 section 7)
    TableRule("hosted_orchestrator_task", TASK_ROWS),
    # the attention records (ADR-076): a projection whose `since` and `seq` keep the history of the occasions, so it is
    # exported rather than derived again (a missing row is derived by the job `attention.backfill`)
    TableRule("task_attention", ORG_ROWS),
    TableRule("task_transition", TASK_ROWS, append_only=True),
    # the working modes of the org's tasks (ADR-098 section 3)
    TableRule("task_mode", TASK_ROWS),
    # the monitors of the org's tasks (ADR-940, migration 20261211141501_monitor): the record, its sealed check
    # versions and every telling of a hit (append-only), its runs, hits and wakes
    TableRule("monitor", ORG_ROWS),
    TableRule("monitor_check", TASK_ROWS, append_only=True),
    TableRule("monitor_run", TASK_ROWS),
    TableRule("monitor_hit", TASK_ROWS),
    TableRule("monitor_wake", TASK_ROWS),
    TableRule("monitor_tell", TASK_ROWS, append_only=True),
    # the notices of the org's monitors to their owner's hosted orchestrator (ADR-940 section 7, migration
    # 20261211195311_monitor_notice)
    TableRule("monitor_notice", TASK_ROWS),
    # the restart prompts and dead-man messages of the org's monitors (ADR-1495, migration
    # 20261217171500_monitor_message); a person's test message has no task and belongs to no organization's export
    TableRule("monitor_message", TASK_ROWS),
    # the links between the org's tasks (ADR-455 section 4): both tasks are the org's, after the task rows
    TableRule("task_link", ORG_ROWS),
    # the tasks a person pinned in "Who started whom" (ADR-715; listed first there), open and ended ones: the org's
    # rows
    TableRule("task_pin", ORG_ROWS),
    # the central repository overview (ADR-1035): the watched list of the org and what its reader reported
    TableRule("repo_watch", ORG_ROWS),
    TableRule("repo_snapshot", ORG_ROWS),
    TableRule("repo_item", ORG_ROWS),
    TableRule("repo_change", ORG_ROWS, append_only=True),
    # the pull requests of the core repositories the hub reads itself (ADR-1137 section 4): the repository first, its
    # branches, pull requests, checks, review comments, changes and task links after it (foreign keys)
    TableRule("core_repo", ORG_ROWS),
    TableRule("installation_reach", ORG_ROWS),
    TableRule("core_branch", ORG_ROWS),
    TableRule("core_base_move", ORG_ROWS),  # ADR-3826: the newest move of a branch
    TableRule("core_pull_awaited", ORG_ROWS),  # ADR-4716: the check results the pull readers still wait for
    TableRule("core_branch_place", ORG_ROWS),
    # the heads of a branch, its red phases and then their causes (ADR-4679) and notices (ADR-4979)
    TableRule("core_branch_head", ORG_ROWS),
    TableRule("core_branch_red", ORG_ROWS),
    TableRule("core_branch_red_cause", ORG_ROWS),
    TableRule("core_branch_notice", ORG_ROWS),
    # its lists of test runs and response times, the file before its rows (ADR-2784)
    TableRule("core_list", ORG_ROWS),
    TableRule("core_list_row", ORG_ROWS),
    TableRule("core_skip_read", ORG_ROWS),
    TableRule("core_skip", ORG_ROWS),
    TableRule("core_pull", ORG_ROWS),
    # the covered repositories beside the core ones and the state of their pull requests, the repository first (foreign
    # key, ADR-4518)
    TableRule("covered_repo", ORG_ROWS),
    TableRule("covered_pull", ORG_ROWS),
    # the records of a pull request, the to-dos of a task they opened and their findings (docs/platform/
    # pull-request-records.md): after the repository and the task rows, before the review rows that name a record; a
    # pull request outside the core repositories (its last step) before the records and to-dos that name its row
    TableRule("pull_record_pull", ORG_ROWS),
    TableRule("pull_record", ORG_ROWS, append_only=True),
    # the comparisons of a new head with the head a review record names (ADR-2930), after the record (foreign key)
    TableRule("pull_record_comparison", ORG_ROWS, append_only=True),
    # when a verdict that waits for an observation of the hub first came (ADR-4405)
    TableRule("pull_record_wait", ORG_ROWS, append_only=True),
    TableRule("task_todo_item", ORG_ROWS),
    TableRule("pull_finding", ORG_ROWS, append_only=True),
    TableRule("core_check", ORG_ROWS),
    TableRule("core_review", ORG_ROWS),
    TableRule("core_pull_facts", ORG_ROWS),  # ADR-1316 P5: the facts of auto-merge the hub built
    TableRule("core_pull_decision", ORG_ROWS),  # E-93, ADR-1869 part 1: the stored decision of a pull request
    TableRule("core_head_light", ORG_ROWS),  # PR-2915: the CI entry posted on a head of a pull request
    TableRule("core_run_check", ORG_ROWS),  # ADR-3794: the check run that shows a dispatched run on its pull request
    TableRule("core_pull_change", ORG_ROWS, append_only=True),
    TableRule("core_pull_task", ORG_ROWS, append_only=True),
    # the core pull requests a member ignores in their own reads (ADR-1035 amendment 1), after the pull requests
    TableRule("core_pull_ignore", ORG_ROWS),
    # the stages of a merged core pull request and its revert (TASK-GLANCE), after the repository (foreign key)
    TableRule("core_pull_stage", ORG_ROWS),
    TableRule("core_pull_revert", ORG_ROWS, append_only=True),
    # the open requests of the count of a repository's release pull requests (task_todos, migration
    # 20261224090000_release_todos_due), after the repository (foreign key): a restored request is counted again
    TableRule("release_todos_due", ORG_ROWS),
    # who watches the org's tasks, open and ended watches, and whom a text of a task mentions (ADR-906 section 9)
    TableRule("task_watcher", ORG_ROWS),
    TableRule("task_mention", ORG_ROWS, append_only=True),
    # the work logs of the org's tasks, live, voided and replaced (ADR-906 section 9)
    TableRule("work_log", ORG_ROWS),
    # the due days the job reached for the org's tasks (ADR-906 section 9): the record of "once" and the event of the
    # rules, never changed
    TableRule("task_due_day", ORG_ROWS, append_only=True),
    # the automation rules of the org, their runs and the offers to start an agent (ADR-906 section 8)
    TableRule("automation_rule", ORG_ROWS),
    TableRule("automation_run", ORG_ROWS, append_only=True),
    TableRule("automation_offer", ORG_ROWS),
    # the place of the job automation.rules in the audit chain: one row of the hub, seeded by its migration
    TableRule("automation_cursor", ALL_ROWS, seeded=True),
    # the follow of a parent's sub-tasks after its move to another topic (V39): after the task rows it names (foreign
    # key); a restored running follow is finished by the job of the restored hub
    TableRule("task_follow", ORG_ROWS),
    # the move of a topic's tasks after a change of its workflow or an archive (V-PR2190-b): after the topic's workflow
    # it names (foreign key); a restored running move is finished by the job of the restored hub
    TableRule("topic_move", ORG_ROWS),
    # the milestones of the org with their scope, checklist and every recorded state (ADR-1049 section 1): after the
    # task rows, which a linked task refers to; the scope, items and states after their milestone (foreign keys). Ended
    # links and removed items are rows too (E-66).
    TableRule("milestone", ORG_ROWS),
    TableRule("milestone_pr", WG_ROWS),
    TableRule("milestone_task", TASK_ROWS),
    TableRule("milestone_item", ORG_ROWS),
    TableRule("milestone_transition", MILESTONE_ROWS, append_only=True),
    # the kept answer of a session's link to a milestone (ADR-1049 section 8), by its operation
    TableRule("milestone_operation", OPERATION_ROWS, append_only=True),
    # what a merge of a task's pull request left open and every change of it (ADR-1153), after the task rows
    TableRule("merge_obligation", WG_ROWS, append_only=True),
    TableRule("merge_obligation_step", OBLIGATION_ROWS, append_only=True),
    TableRule("merge_review", WG_ROWS, append_only=True),
    # the hub's supervision of a task's unfinished pull request work: every wake, delivery, escalation and clearing
    # (ADR-1490, migration 20261217164326_task_supervision), append-only (E-66)
    TableRule("task_supervision", ORG_ROWS, append_only=True),
    # the dedicated Macs the org's workgroups booked and who held them (ADR-1106, migration 20261214091252_mac_booking):
    # the booking before its holders (foreign key); a holder is a session and task of the booking's workgroup, so it is
    # selected by its task. Ended and void bookings and every past holder are rows too (E-66).
    TableRule("mac_booking", ORG_ROWS),
    TableRule("mac_booking_holder", TASK_ROWS),
    TableRule("session", ORG_ROWS),
    TableRule("session_transition", SESSION_ROWS, append_only=True),
    # every release request of a main session and its answer, kept for good (ADR-631, KONZEPT E-66)
    TableRule("session_release", SESSION_ROWS, append_only=True),
    # the model access the hub decided for the org's sessions (ADR-818): the current order of each session and the
    # append-only log of the decisions with their candidates; no foreign key, by their session and organization
    TableRule("session_access", SESSION_ROWS),
    # the own combination of a subagent (ADR-1882; ADR-1027 section 5): written once, never changed, so
    # append-only - its migration grants the writer only SELECT and INSERT, and the rebuild does not lock it
    TableRule("session_combination", SESSION_ROWS, append_only=True),
    # the tasks whose Review 2 fell back to the base's model, with the reason (ADR-1882 amendment of 2026-12-23):
    # written once, never changed - its migration grants the writer only SELECT and INSERT
    TableRule("review2_fallback", TASK_ROWS, append_only=True),
    # the boot keys of the org's sessions and the grants of the central model relay sealed to them (ADR-538 section
    # 3a): appended, never changed (E-66)
    TableRule("relay_key", SESSION_ROWS, append_only=True),
    TableRule("relay_grant", SESSION_ROWS, append_only=True),
    # the routes and the record of the transfer relay of the org's handed-over operations, metadata only (ADR-538
    # section 4b): appended, never changed (E-66)
    TableRule("central_route", SESSION_ROWS, append_only=True),
    TableRule("central_transfer", SESSION_ROWS, append_only=True),
    TableRule("access_decision", ORG_ROWS, append_only=True),
    # what the org's sessions observed of their model accesses and the limits the hub keeps from it (ADR-818 section
    # 6): the append-only record of the observations, and the limits with their ends
    TableRule("access_observation", ORG_ROWS, append_only=True),
    TableRule("access_limit", ORG_ROWS),
    # the holds of the org's main sessions by their task's urgency (ADR-1148 section 6): ended by a mark, never deleted
    TableRule("urgency_hold", ORG_ROWS),
    # the figure of the org per variant as the hub last computed it for those holds (ADR-1148 section 6 point 5):
    # overwritten by a newer computation, never deleted
    TableRule("urgency_figure", ORG_ROWS),
    TableRule("vm", "wg_id = ANY(%(wgs)s) OR (wg_id IS NULL AND device_id = ANY(%(devices)s))"),
    TableRule("operation", ORG_ROWS),
    TableRule("operation_transition", OPERATION_ROWS, append_only=True),
    # the CI checks of the org's sessions handed to a device with room (ADR-631 section 8): after session and device,
    # kept after they ended (KONZEPT E-66); source and target are devices of the org's workgroups
    TableRule("ci_handover", ORG_ROWS),
    # the work VM starts of the org's sessions, waiting, granted and closed (WORK-START, migration
    # 20261217193407_work_start_queue): their own record, never deleted; after session and device (foreign keys)
    TableRule("work_start", SESSION_ROWS),
    # the attempts of the org's placed test runs (ADR-1776, migration 20261219103000_run_placement): metadata only (IDs,
    # devices, size, states, times), never deleted; after work_start, session, task and device (foreign keys)
    TableRule("run_placement", SESSION_ROWS),
    # the model access those runs asked for, the key of each run's VM and its grant of the central model relay
    # (ADR-2970, migration 20261226141210_run_relay): appended, never changed (E-66); each after the one it names
    TableRule("run_relay_ask", SESSION_ROWS, append_only=True),
    TableRule("run_relay_key", SESSION_ROWS, append_only=True),
    TableRule("run_relay_grant", SESSION_ROWS, append_only=True),
    # the heads the hub checks and their checks (20261230133000_hub_ci_controller): before the placements that name
    # them
    TableRule("ci_head", ORG_ROWS),
    TableRule("ci_check", ORG_ROWS),
    # the check runs that report those heads (20261230184500_hub_ci_report)
    TableRule("ci_report", ORG_ROWS),
    # the CI checks of the org's sessions the hub placed on a device with room (ML-20, migration
    # 20261222190103_ci_placement): kept after they ended (KONZEPT E-66); after session and device (foreign keys)
    TableRule("ci_placement", SESSION_ROWS),
    # the placements of those starts on a device (ML-18, migration 20261222222426_work_placement): their own record,
    # never deleted; after work_start, session and device (foreign keys)
    TableRule("work_placement", SESSION_ROWS),
    # instructions of a child on another device than its parent (ADR-631 section 7): they go with their child
    TableRule("child_prompt", SESSION_ROWS),
    TableRule("child_jobs", SESSION_ROWS),
    TableRule("dedupe_slot", WG_ROWS),
    # who repairs an ignored entry of a repository's lists, one target per entry of the org's repositories (ADR-2778)
    TableRule("entry_repair", ORG_ROWS),
    # the measuring runs of the org's core repositories, then their VMs, then their rows (foreign keys, ADR-2852)
    TableRule("measuring_run", ORG_ROWS),
    TableRule("measuring_job", ORG_ROWS),
    TableRule("measuring_row", ORG_ROWS),
    TableRule("measuring_setting", ORG_ROWS),
    TableRule("measuring_night", ORG_ROWS),
    # the repairs of the red branches, their orders to tasks and who owns new ones (ADR-4983): after the causes, the
    # measuring runs and the tasks they name (foreign keys)
    TableRule("core_branch_repair", ORG_ROWS),
    TableRule("core_branch_repair_order", ORG_ROWS),
    TableRule("core_branch_repair_owner", ORG_ROWS),
    # the notes of tasks about a pull request (ADR-2925); it names rows of `core_repo` and `pull_record_pull` above
    TableRule("pull_note", ORG_ROWS),
    # the review comments the org's workgroups' operations post or posted, one live claim per pull request, head, kind
    # and result (defects and, for Review 2, blocks_merge and model; ADR-1145, migrations
    # 20261214181503_review_claims and 20261219191839_review_claim_model); a released claim stays
    TableRule("review_claim", WG_ROWS),
    TableRule("whiteboard_entry", ORG_ROWS),
    # the sealed direct messages between members of the org (ADR-1050)
    TableRule("direct_message", ORG_ROWS),
    TableRule("session_ping", SESSION_ROWS),
    # the org's notifications and the account notifications of its users (`agent.account_change`, no org; ADR-056)
    TableRule("notification", "org_id = %(org)s OR (org_id IS NULL AND recipient_id = ANY(%(users)s))"),
    # the records of the org's users and the org's own company records (ADR-078)
    TableRule("credential", "owner_id = ANY(%(users)s) OR owner_id = %(org)s"),
    TableRule("github_default", "(scope = 'org' AND scope_id = %(org)s) OR (scope = 'wg' AND scope_id = ANY(%(wgs)s))"),
    # the workgroups the org's company records are enabled for (ADR-113)
    TableRule("github_enablement", "wg_id = ANY(%(wgs)s)"),
    # production logs (ADR-775): the release of a workgroup and the record of its log queries
    TableRule("logs_release", "wg_id = ANY(%(wgs)s)"),
    # the auto-merge switch of a workgroup and its merge account (ADR-695 section 10)
    TableRule("auto_merge_release", "wg_id = ANY(%(wgs)s)"),
    # whether the hub leads the pull requests of a workgroup (ADR-1417, the owner's order of 2026-12-28)
    TableRule("wg_hub_leads", "wg_id = ANY(%(wgs)s)"),
    # the figures of the pull request process a reader of the workgroup asked for (20261231080000_coordinator_figures)
    TableRule("coordinator_figures", "wg_id = ANY(%(wgs)s)"),
    # the merge orders of a person a workgroup keeps (ADR-1433)
    TableRule("auto_merge_order", "wg_id = ANY(%(wgs)s)"),
    # merge grants, merge requests and the merge freeze (ADR-1660)
    TableRule("merge_grant", "wg_id = ANY(%(wgs)s)"),
    TableRule("merge_request", "wg_id = ANY(%(wgs)s)"),
    # the base merges the hub ordered for a finished pull request (ADR-1660 section 4, 20261231040500_base_take), after
    # their pull request (foreign key)
    TableRule("base_take", "org_id = %(org)s"),
    # the starts of checks as a platform action (20261223180000_ci_start)
    TableRule("ci_start", "wg_id = ANY(%(wgs)s)"),
    # the starts and re-runs of workflows a user asked the hub for (20261226100904_workflow_run_request)
    TableRule("workflow_run_request", "org_id = %(org)s"),
    # an admin's re-runs outside the coordinated repositories (20261228190500_workflow_run_outside)
    TableRule("workflow_run_outside", "org_id = %(org)s"),
    # the pinned answer of a session's github.merge (ADR-1905, 20261221135740_merge_operation)
    TableRule("merge_operation", "wg_id = ANY(%(wgs)s)", append_only=True),
    # the cases of the moved-target check, every step append-only (ADR-1316 P9b, 20261221212136_moved_target_event)
    TableRule("moved_target_event", "wg_id = ANY(%(wgs)s)", append_only=True),
    # the cases of the early-stop check, every step append-only (#2194, 20261223084500_early_stop_event)
    TableRule("early_stop_event", "wg_id = ANY(%(wgs)s)", append_only=True),
    # the hub's continuations after a refusal of the model provider (ADR-4686, 20261231081500_model_wake)
    TableRule("model_wake", "wg_id = ANY(%(wgs)s)", append_only=True),
    TableRule("merge_freeze", "org_id = %(org)s"),
    # the merge managers of the organization (ADR-1660, owner decision of 2026-12-18)
    TableRule("merge_manager", "org_id = %(org)s"),
    # the release gate of ADR-1821 (20261219170459_release_approvals): requests, their approvals (append-only) and
    # the facts of the release pull request
    TableRule("release_request", "wg_id = ANY(%(wgs)s)"),
    TableRule("release_approval", "wg_id = ANY(%(wgs)s)", append_only=True),
    TableRule("release_fact", "org_id = %(org)s"),
    # what the release brings and the exceptions for its red checks (append-only; ADR-1821, 20261224111936_release_page)
    TableRule("release_overview", "org_id = %(org)s"),
    TableRule("release_exception", "wg_id = ANY(%(wgs)s)", append_only=True),
    # the GitHub approval each release approval ordered (20261224102037_release_review)
    TableRule("release_review", "wg_id = ANY(%(wgs)s)"),
    # the acts of a person on GitHub, the named accounts and their rights (20261228123000_person_acts)
    TableRule("person_act", ORG_ROWS),
    TableRule("github_account", USER_ROWS),
    TableRule("github_right", ORG_ROWS),
    # the pull requests people named in repositories the hub does not keep (20261228191500_person_acts_any_repository)
    TableRule("person_pull", ORG_ROWS),
    TableRule("release_approval_again", "wg_id = ANY(%(wgs)s)", append_only=True),
    # the gesture of every release approval, once in any encoding (20261230080000_release_gesture)
    TableRule("release_gesture", "wg_id = ANY(%(wgs)s)", append_only=True),
    # the canary task of a release request (ADR-1821 section 13, 20261224114757_release_canary)
    TableRule("release_canary", "wg_id = ANY(%(wgs)s)"),
    # the reviews of a release a person started, after their records (20261226105959_release_review_run)
    TableRule("release_review_run", "wg_id = ANY(%(wgs)s)"),
    # the update of a runner device in a rollout (ADR-1821 section 14, 20261225105448_release_update)
    TableRule("release_update", "wg_id = ANY(%(wgs)s)"),
    # the merge constraints the hub keeps of each workgroup (ADR-1316 D-7)
    TableRule("wg_merge_constraints", "wg_id = ANY(%(wgs)s)"),
    TableRule("log_query", WG_ROWS),
    # the laptop bridge (ADR-904 stage S4a): the switch of the org's users, the releases to its workgroups and the
    # requests of its workgroups' sessions (their sealed answers, which only the workgroup's key holders open)
    TableRule("host_bridge", USER_ROWS),
    TableRule("host_release", "wg_id = ANY(%(wgs)s)"),
    TableRule("host_request", WG_ROWS),
    # the App ID and slug of the org's company records that hold a GitHub App (ADR-681)
    TableRule("github_app", GITHUB_APP_ROWS),
    # the GitHub owners the org asked to map and an operator confirmed (ADR-2032 S3b)
    TableRule("gh_owner_map", ORG_ROWS),
    # the own rights profiles of the org and its workgroups (ADR-094)
    TableRule("agent_profile", "org_id = %(org)s"),
    # the org's role models and preselected task handling (ADR-1012 section 4)
    TableRule("org_task_handling", "org_id = %(org)s"),
    # the org's list of repositories of the open pull request overview (ADR-1516 section 1)
    TableRule("core_pull_overview", "org_id = %(org)s"),
    # every unique name the org ever had, before the current one, which refers to its row (ADR-2813)
    TableRule("org_unique_name", ORG_ROWS, append_only=True),
    TableRule("org_current_name", ORG_ROWS),
    # when the hub merges, per repository and base (ADR-1153, amendment of 2026-12-26)
    TableRule("core_merge_rule", "org_id = %(org)s"),
    # what the check names of a repository mean (ADR-4679): the org's own rows and those for every org, which the
    # migration seeds and the exported rows replace
    TableRule("core_branch_rule", "org_id IS NULL OR org_id = %(org)s", seeded=True),
    # whose finished pull requests the hub merges at once (ADR-695, addendum of 2026-12-28)
    TableRule("org_merge_owner", "org_id = %(org)s"),
    TableRule("core_pull_merge_release", "org_id = %(org)s"),
    TableRule("task_merge_release", "org_id = %(org)s"),
    # the heads the platform's writes published, for the merge owner's exemption (ADR-695, addendum of 2026-12-29);
    # append-only: the writer may select and insert, never update or delete, so the rebuild does not lock it
    TableRule("core_head_write", "org_id = %(org)s", append_only=True),
    # the releases of pull requests that change rules documents (20261231140500_rules_release, ADR-4767), after the
    # repository (foreign key); append-only by grant
    TableRule("rules_release", "org_id = %(org)s", append_only=True),
    # the line of each core repository's default branch of before (ADR-695, addendum of 2026-12-29,
    # 20261229160000_core_default_head), after the repository (foreign key); append-only by grant. Since
    # 20261230100000_core_default_ancestry no proof counts against it (GitHub's answers in `hub.core_default_answer`
    # do, which are not carried: a restored hub's reads answer again); carried as the record while the table exists
    TableRule("core_default_head", "org_id = %(org)s", append_only=True),
    # the org's release branches (ADR-3800, amendment of 2026-12-29)
    TableRule("org_release_branches", "org_id = %(org)s"),
    # who a pull request waits for (`agent_hub.personwaits`)
    TableRule("pull_person_wait", "org_id = %(org)s"),
    # the history of the open pull requests of the overview's list, append-only (`agent_hub.pulls.history`)
    TableRule("core_pull_open_snapshot", "org_id = %(org)s", append_only=True),
    TableRule("core_pull_open_person", "org_id = %(org)s", append_only=True),
    TableRule("credential_notice", "owner_id = ANY(%(users)s) OR owner_id = %(org)s"),
    # the open mark of a model credential write that left tasks for after its answer (ADR-2431, migration
    # 20261224160512_model_retry_due): a restored open mark is continued by the job scheduler.reschedule
    TableRule("model_retry_due", "owner_id = ANY(%(users)s) OR owner_id = %(org)s"),
    TableRule("device_request", USER_ROWS),
    TableRule("device_response", "request_id IN (SELECT id FROM hub.device_request WHERE user_id = ANY(%(users)s))"),
    # the binding of a login request to its record (migration 20261224005232_request_binding), with its request;
    # append-only: the writer may select and insert, never update or delete
    TableRule(
        "request_binding",
        "request_id IN (SELECT id FROM hub.device_request WHERE user_id = ANY(%(users)s))",
        append_only=True,
    ),
    # the load measurements of the org's devices (ADR-819 section 3): the append-only history behind the load score
    TableRule("device_load", DEVICE_ROWS, append_only=True),
    # the orders of the minimal VM launcher and its newest report (ADR-2020 section 4, ML-03, migration
    # 20261222201830_launcher_orders): never deleted; the boot data of a queued start carry a single-use enrollment code
    # (D-2020-9) and never leave the hub
    TableRule("launcher_order", DEVICE_ROWS, columns={"boot": "NULL::bytea"}),
    TableRule("launcher_report", DEVICE_ROWS),
    # the guest's own link to the hub of each work VM of the org's devices (ML-06, migration 20261223113814_guest_link):
    # never deleted; it holds the hash of a single-use code that expired minutes after the link was made and the
    # guest's public key, no secret
    TableRule("guest_link", DEVICE_ROWS),
    # the check run creations of a device's CI controller without an answer (ADR-4550, migration
    # 20261231083000_ci_creation): never deleted; what was authorized once is authorized no second time after a move
    TableRule("ci_creation", DEVICE_ROWS),
    TableRule("metric_sample", DEVICE_ROWS),
    # the newest sample of each entity (migration 20261219175412_metric_latest), kept like the samples
    TableRule("metric_latest", DEVICE_ROWS),
    # what each work VM carries now (migration 20261221090000_workvm_assignment), kept like the newest samples
    TableRule("workvm_assignment", DEVICE_ROWS),
    TableRule("metric_rollup", DEVICE_ROWS),
    # the two-hour sums of the 5-minute rollups (migration 20261214200254_metric_rollup_2h), kept like them
    TableRule("metric_rollup_2h", DEVICE_ROWS),
    # the averaged CPU and memory of the org's devices per step of the capacity chart
    # (migration 20261214230136_device_capacity_step)
    TableRule("device_capacity_step", DEVICE_ROWS),
    # the sums of the load measurements of the org's devices per step of the fleet's charts
    # (migration 20261226213000_fleet_steps)
    TableRule("fleet_device_step", DEVICE_ROWS),
    TableRule("metric_sample_removed", DEVICE_ROWS, append_only=True),
    TableRule("metric_rollup_removed", DEVICE_ROWS, append_only=True),
    TableRule("metric_rollup_cursor", ALL_ROWS, seeded=True),
    # the memory timelines of the org's sessions' jobs (JOB-TIMELINE): inserted once and kept (E-66), so the writer may
    # not lock or change them and the rebuild leaves them out
    TableRule("job_memory", SESSION_ROWS, append_only=True),
    # since when a step delivers only a prompt received before it (migration 0083_prompt_steps_by_time): hub-wide
    TableRule("prompt_steps_by_time", ALL_ROWS, seeded=True),
    TableRule("usage_counter", SESSION_ROWS),
    # the consumption of the org's tasks (ADR-477): per session and model, and the folded CPU and memory per session
    # and work VM - kept after the rollups, so a restore keeps it too
    TableRule("usage_model_counter", SESSION_ROWS),
    # the tokens of the org's sessions per slot, person and access kind (ADR-896 section 8), by token_usage_org
    TableRule("token_usage", ORG_ROWS),
    TableRule("metric_total", SESSION_ROWS),
    # the runner usage of the capacity charts (migration 20261215032233_runner_usage): per session and work VM of the
    # org its measured span, per workgroup, day and person how many have their last measured bucket on that day, and
    # per workgroup, two-hour bucket and person the sums of its two-hour rollups
    TableRule("runner_usage_entity", SESSION_ROWS),
    TableRule("runner_usage_last", WG_ROWS),
    TableRule("runner_usage_2h", WG_ROWS),
    TableRule("runner_usage_day", WG_ROWS),
    # per workgroup, UTC hour, person and kind the core-seconds of the hourly charts (migration
    # 20261215132200_runner_usage_hour), and the CI VMs the org's sessions bore
    TableRule("runner_usage_hour", WG_ROWS),
    TableRule("runner_usage_hour_kind", WG_ROWS),
    TableRule("runner_usage_person_hour", WG_ROWS),
    TableRule("runner_usage_person_day", WG_ROWS),
    TableRule("ci_vm", SESSION_ROWS),
    # the test VMs of the org's sessions by the purpose their runner named (ADR-1836)
    TableRule("test_vm", SESSION_ROWS),
    # the capacity the org's sessions reserved with the price of its time (ADR-477 section 7)
    TableRule("reservation_counter", SESSION_ROWS),
    # the computed costs of the org's sessions per UTC hour (ADR-1010 section 4)
    TableRule("cost_hour", SESSION_ROWS),
    # the computed consumption of the org's VMs no session held per UTC hour (ADR-1085 D15): the rows of its
    # workgroups; a pool VM or a Mac between tasks names no organization and is no org's row
    TableRule("unheld_cost_hour", ORG_ROWS),
    TableRule("quota_snapshot", "owner_id = ANY(%(users)s)"),
    TableRule("quota_unreadable", "owner_id = ANY(%(users)s)"),
    # the newest reading of each non-primary subscription of the org's users and of the org itself (KOR-69, ADR-090,
    # ADR-1892: a subscription the org owns carries its mirrors under the org)
    TableRule("subscription_quota", "owner_id = ANY(%(users)s) OR owner_id = %(org)s"),
    TableRule("subscription_use", "owner_id = ANY(%(users)s) OR owner_id = %(org)s"),
    TableRule("subscription_account", "owner_id = ANY(%(users)s) OR owner_id = %(org)s"),  # HOT-39, ADR-081 section 8
    TableRule("subscription_need", "owner_id = ANY(%(users)s) OR owner_id = %(org)s"),  # SUB-NEED, 05-runner.md 10.6a
    TableRule("subscription_failure", "owner_id = ANY(%(users)s) OR owner_id = %(org)s"),  # ADR-1892 section 6d
    # the transfer jobs of subscriptions between the org's users and the org, with their items (ADR-1892); every item of
    # a job of the org moves a record between the org and one of its users, so the org is its old or its new owner,
    # read from the item itself (no subquery per row and file)
    TableRule("subscription_transfer", "org_id = %(org)s"),
    TableRule("subscription_transfer_item", "from_owner = %(org)s OR to_owner = %(org)s"),
    # the addresses of subscriptions sealed for the org's members (ADR-1892 section 6c): every row names the org whose
    # key seals it
    TableRule("subscription_address", "org_id = %(org)s", append_only=True),
    # the course of the readings of the org's users' subscriptions and of the org's own (ADR-091 section 3c, ADR-1892)
    TableRule("subscription_sample", "owner_id = ANY(%(users)s) OR owner_id = %(org)s"),
    # its steps per owner (migration 20261224091001_subscription_step; empty since 20261226203500_subscription_course,
    # rows only of the previous hub code after a rollback)
    TableRule("subscription_step", "owner_id = ANY(%(users)s) OR owner_id = %(org)s"),
    # its steps per owner and step length, packed (migration 20261226203500_subscription_course)
    TableRule("subscription_course", "owner_id = ANY(%(users)s) OR owner_id = %(org)s"),
    # the samples among them whose steps the job subscriptions.fill_gaps has still to write (migration
    # 20261226092037_subscription_step_gap): a restored hub completes them
    TableRule(
        "subscription_step_gap",
        "(credential_id, bucket) IN (SELECT credential_id, bucket FROM hub.subscription_sample"
        " WHERE owner_id = ANY(%(users)s) OR owner_id = %(org)s)",
    ),
    # the figures of its newest sample per owner (migration 20261224221700_subscription_newest)
    TableRule("subscription_newest", "owner_id = ANY(%(users)s) OR owner_id = %(org)s"),
    # the tokens per person on each subscription of the org's users and of the org's own (ADR-103, ADR-1892)
    TableRule("subscription_usage", "owner_id = ANY(%(users)s) OR owner_id = %(org)s"),
    TableRule("mailbox_use", "owner_id = ANY(%(users)s)"),  # KOR-74, ADR-099 section 3
    TableRule("mailbox_write", "owner_id = ANY(%(users)s) OR owner_id = %(org)s"),  # ADR-904 S2a, ADR-1892
    TableRule("personal_rules_use", "owner_id = ANY(%(users)s)"),  # ADR-478 section 3
    # the agent vault (ADR-101, ADR-904 S1a): the items of the org's, its workgroups' and its users' collections
    TableRule("vault_item", SCOPE_ROWS),
    # the telegram.send operations of the org the hub was asked about, held or not (ADR-904 stage S2b)
    TableRule("vault_send", ORG_ROWS),
    # the bot of a user's hosted orchestrator and its status (metadata only; the token stays in the sealed record)
    TableRule("telegram_bot_use", "owner_id = ANY(%(users)s)"),
    # the model-access records of the org's users sealed only to the central executor (ADR-1027): ciphertext and
    # metadata, removed ones kept (E-66)
    TableRule("central_credential", "owner_id = ANY(%(users)s)"),
    # the browsers of the org's users that get push notifications (ADR-456)
    TableRule("push_subscription", USER_ROWS),
    # model access with fallback (KOR-50, ADR-081): the limit of an owner, the snapshots and issuers of the devices,
    # the per-device DFX keys of the org (envelope ciphertext only) and the cost waiting for a key's booking
    TableRule("quota_limit", "owner_id = ANY(%(users)s)"),
    TableRule("operator_quota", DEVICE_ROWS),
    TableRule("operator_sample", DEVICE_ROWS),  # the course of the token files' readings (ADR-091 section 3c)
    # its steps (migration 20261224091001_subscription_step; empty since 20261226203500_subscription_course)
    TableRule("operator_step", DEVICE_ROWS),
    TableRule("operator_course", DEVICE_ROWS),  # its steps per length, packed (20261226203500_subscription_course)
    TableRule("operator_step_gap", DEVICE_ROWS),  # the gaps of its steps (20261226092037_subscription_step_gap)
    TableRule("operator_newest", DEVICE_ROWS),  # its newest figures (migration 20261224221700_subscription_newest)
    TableRule("dfx_issuer", DEVICE_ROWS),
    TableRule("dfx_key", ORG_ROWS),
    TableRule("dfx_key_cost", ORG_ROWS),
    TableRule("usage_daily", ORG_ROWS),
    TableRule("price_list", ALL_ROWS, append_only=True),
    # the market prices of the USD equivalent (ADR-477 section 7): the platform's list, in every self-contained export
    # like the price list (in the split form, the hub-wide file); the migration seeds the first entries, which the
    # exported ones replace
    TableRule("market_price", ALL_ROWS, append_only=True, seeded=True),
    TableRule("fx_rate", ALL_ROWS, append_only=True),
    TableRule("credit_account", ORG_ROWS),
    TableRule("credit_entry", ORG_ROWS, append_only=True),
    TableRule("charge", ORG_ROWS, append_only=True),
    TableRule("charge_pending", ORG_ROWS),
    TableRule("charge_daily", ORG_ROWS),
    # referral credit (ADR-1104): the relation of a referred org (its own row), its purchased and other credit, the
    # cover of its charges, its purchases that paid earning deficit and the day rows of what it earned as referrer
    TableRule("referral", ORG_ROWS, append_only=True),
    TableRule("credit_origin", ORG_ROWS),
    TableRule("charge_cover", ORG_ROWS, append_only=True),
    TableRule("referral_paid", ORG_ROWS, append_only=True),
    TableRule("referral_earning", ORG_ROWS),
    # the AI value overview (ADR-1164): an organization's monthly prices per subscription tier and the tiers of its
    # subscriptions, each change a row of its own
    TableRule("subscription_tier_price", ORG_ROWS, append_only=True),
    TableRule("subscription_tier_assignment", ORG_ROWS, append_only=True),
    # the consumption per person (KOR-46; the nil UUID is the unattributed consumption)
    TableRule("charge_person_daily", ORG_ROWS),
    # The community is hub-wide (ADR-069): every self-contained export carries it completely (in the split form, the
    # hub-wide file); its user columns have no foreign key.
    TableRule("community_epoch", ALL_ROWS),
    TableRule("community_wrap", ALL_ROWS),
    TableRule("community_request", ALL_ROWS),
    TableRule("community_reject", ALL_ROWS),
    TableRule("community_member", ALL_ROWS),
    TableRule("community_moderator", ALL_ROWS),
    TableRule("community_message", ALL_ROWS),
    # The platform key (ADR-470) is hub-wide like the platform log it is bound to: certificates, the wraps for the
    # platform devices and the users' credential keys sealed for it (ciphertext only; no foreign key to a principal).
    TableRule("platform_key", ALL_ROWS),
    TableRule("platform_key_wrap", ALL_ROWS),
    TableRule("platform_cred_wrap", ALL_ROWS),
    # The central certificates (ADR-538 section 1) are hub-wide like the platform log they are judged against; every
    # certificate is kept and none changes (E-66), so the writer may only insert.
    TableRule("central_certificate", ALL_ROWS, append_only=True),
    # the operator's secrets sealed to the central executors (ADR-538 section 5): hub-wide ciphertext, every version
    # kept (E-66), the writer may only insert
    TableRule("central_secret", ALL_ROWS, append_only=True),
    # the addresses of the central executors' archive channels (ADR-538 section 4b point 3): hub-wide routing metadata
    # like the certificates that name the executors, every report kept (E-66), the writer may only insert
    TableRule("central_channel", ALL_ROWS, append_only=True),
    # the operator's root-signed build rules of the image builds (ADR-538 section 4c): hub-wide, every version kept
    # (E-66), the writer may only insert
    TableRule("build_rule", ALL_ROWS, append_only=True),
    # the states of the central image builds and the reads of the rules' branches (ADR-538 section 4c): hub-wide like
    # the build rules, every row kept (E-66), the writer may only insert
    TableRule("central_build", ALL_ROWS, append_only=True),
    TableRule("central_build_read", ALL_ROWS, append_only=True),
    # the builds and the published images of the VMs (ADR-2020 D-2020-8, ML-05, migration 20261223114500_vm_images):
    # hub-wide like the central builds (no foreign key to a task or a device), never deleted (E-66); a build ends once,
    # an image is retired once; an image after its build (foreign key)
    TableRule("vm_image_build", ALL_ROWS),
    TableRule("vm_image", ALL_ROWS),
    # the executors the job images.loop last verified as keepers of images (ML-05): hub-wide like the certificates it
    # is derived from (no foreign key), replaced by every pass
    TableRule("vm_image_executor", ALL_ROWS),
    # The pending renewals runner devices handed to a central executor (ADR-538 section 6, step P2) are hub-wide like
    # the certificates that name the executors (ciphertext sealed to a device key and metadata; no foreign key); a
    # row is kept, its confirmation is set once (E-66).
    TableRule("renewal_handover", ALL_ROWS),
    # the minted GitHub tokens runner devices handed to a central executor (ADR-538 section 6, step P4), alike
    TableRule("minted_handover", ALL_ROWS),
    # context checkpoints and pull-request links reference their task (and the chunks their object): after `task`
    TableRule("context_object", ORG_ROWS),
    TableRule("context_chunk", CONTEXT_CHUNK_ROWS),
    # what the retention moved out of the live tables (rule E-66, migration 20261210092541_removed_archives), scoped
    # alike
    TableRule("context_object_removed", ORG_ROWS, append_only=True),
    TableRule("context_chunk_removed", REMOVED_CONTEXT_CHUNK_ROWS, append_only=True),
    # failed starts from a checkpoint (`agent_hub.contexts.start_failures`): no foreign key, by their task
    TableRule("context_start_failure", TASK_ROWS),
    TableRule("pr_link", WG_ROWS),
    # the pull request of a tag in the clear and the hub's own read of it (ADR-1316 D-2)
    TableRule("pr_link_pull", WG_ROWS),
    # the merge state of a link and the conflict notice that waits for a session (ADR-608): after their link
    TableRule("pr_link_watch", WG_ROWS),
    TableRule("pr_link_notice", WG_ROWS),
    # the hub's own outcome of a link beside the booked one (ADR-1316 P8, `tasks.hub_outcomes`): after its link
    TableRule("pr_link_outcome_compare", WG_ROWS),
    # the hub's booking of a link's outcome from its own state (ADR-1316 P8, `tasks.hub_booking`): after its link; a
    # restored hub keeps the device's report off the links it booked
    TableRule("pr_link_outcome_booking", WG_ROWS),
    # auto-merge (ADR-695 section 10): the setting of a link and the hub's decision state, after their link
    TableRule("pr_link_auto_merge", WG_ROWS),
    TableRule("auto_merge_state", WG_ROWS),
    # auto-fix of conflicts (ADR-1088): the setting, the orders and the decided versions per pull request of the org
    TableRule("pr_fix_setting", ORG_ROWS),
    TableRule("pr_fix", ORG_ROWS),
    TableRule("pr_fix_state", ORG_ROWS),
    # the orders of the guard of open pull requests (ADR-1517): rows of the org
    TableRule("core_pull_order", ORG_ROWS),
    # the intents of the shadow of the hub's pull request orchestration (ADR-1661): rows of the org, append-only (the
    # writer may only read and insert, migration `20261218175158_pr_flow_intent`), so the rebuild never locks them
    TableRule("core_pull_intent", ORG_ROWS, append_only=True),
    # the runs of the recorded GitHub writes of the hub's pull request orchestration (ADR-1661 step 5): rows of the org,
    # append-only as well (the writer may only read and insert, migration `20261218193540_core_pull_intent_run`)
    TableRule("core_pull_intent_run", ORG_ROWS, append_only=True),
    # who took part in a pull request (ADR-650): rows of a workgroup, by their task
    TableRule("pr_involvement", WG_ROWS),
    # attachments of prompts (ADR-109): the chunks reference their object
    TableRule("attachment_object", ORG_ROWS),
    TableRule("attachment_chunk", ATTACHMENT_CHUNK_ROWS),
    TableRule("attachment_object_removed", ORG_ROWS, append_only=True),
    TableRule("attachment_chunk_removed", REMOVED_ATTACHMENT_CHUNK_ROWS, append_only=True),
    # withdrawals of waiting prompts reference their task (KOR-46, ADR-083 section 3)
    TableRule("prompt_withdrawal", TASK_ROWS),
    # the anonymous daily counters of the web clients (ADR-086 section 5), hub-wide and kept (rule E-66)
    TableRule("ui_health_daily", ALL_ROWS),
    # ... and their slots, which concurrent reports add to (20261219013056_ui_health_slot), likewise
    TableRule("ui_health_slot", ALL_ROWS),
    # the changes of the outcome comparison's kinds per UTC day (ADR-1316 P8), hub-wide counts of kinds and kept (E-66)
    TableRule("pr_link_outcome_compare_day", ALL_ROWS),
    # the device's items for links the hub booked per UTC day (ADR-1316 P8), hub-wide counts, kept like the above
    TableRule("pr_link_outcome_report_day", ALL_ROWS),
    # what the hub deleted or overwrote (rule E-66, `HISTORY_ROWS`)
    TableRule("row_history", HISTORY_ROWS, append_only=True, columns=HISTORY_EXPORT),
    TableRule("audit", ALL_ROWS, append_only=True),
    # the first rows of reads that wait for their place in the chain (ADR-063 section 3 amendment of 2026-12-18): a
    # restored hub appends the ones that still wait
    TableRule("audit_read_wait", ALL_ROWS),
    # the accepted pieces of uploads whose audit row is not written yet (ADR-063 section 1, amendment of 2026-12-25): a
    # restored hub writes the rows of the windows that are still open
    TableRule("audit_piece_window", ALL_ROWS),
    TableRule("audit_checkpoint", ALL_ROWS, append_only=True),
    # the signed anchor after the removal of the legacy read rows (ADR-063 addendum of 2026-12-15), at most one
    TableRule("audit_anchor", ALL_ROWS, append_only=True),
)

_MIRROR_EXCLUDED = (
    "the mirror of GitHub's facts of every hooked owner (ADR-2032 S3a), each row bound to the GitHub owner whose hook"
    " spoke for it, not to an org (S3b; O-2 decided yes on 2026-12-23); the projector writes it again from"
    " github_delivery_raw, which no export carries either"
)

EXCLUDED: Mapping[str, str] = {
    "schema_version": "the target is migrated by `agent-hub migrate`; the header names the applied migrations",
    "browser_watch": "runtime state: watch leases end within 30 s and the open streams write them again (KOR-44)",
    "renewal_claim": (
        "runtime state: a device's claim on a renewal at the provider, good for 15 min (ADR-092 section 2); a device"
        " claims anew before its next renewal"
    ),
    "ci_wait": (
        "runtime state: a CI check without room counts as waiting for 60 s (ADR-2852); its controller asks again and"
        " writes the row again"
    ),
    "ci_controller": (
        "runtime state: when a device's CI controller last asked and whether the hub leads (ADR-1316 P11a); a"
        " restored hub begins with the row of its migration and waits its 5 minutes of silence anew"
    ),
    "quota_unopened": (
        "runtime state: a record a device could not open for its reading, counted for an hour (ADR-1027 section 2); the"
        " device reports it again"
    ),
    "browser_live": "runtime state: the latest live frame of a watched browser, replaced by the next one (KOR-44)",
    "request_picture": (
        "runtime state: the newest picture of a check for humans of an active login, relayed only; the hub stores no"
        " pictures (ADR-100 amendment of 2026-12-12)"
    ),
    "sign_in_place": (
        "runtime state: the automatic sign-ins a device holds and the free memory decides about (05-runner.md section"
        " 11.3); the device's next report writes the rows again"
    ),
    "push_key": (
        "the hub's private push key never leaves the hub (ADR-456): a restored hub creates a new one on first use and"
        " every app subscribes again with it at its next start"
    ),
    "github_hook": (
        "the platform's GitHub webhooks and their secrets, which never leave the hub (ADR-798 A1.2): no org's data; a"
        " restored hub gets new hooks from a platform operator, who enters their secrets at GitHub"
    ),
    "ops_source": (
        "the platform's registered operations sources (ADR-4755), no org's data: which environments exist and the"
        " digests of their report tokens never leave the hub; an operator registers them again at a restored hub"
    ),
    "ops_report": (
        "the newest result of each operations source (ADR-4755), no org's data: the job and the next reports write it"
        " again"
    ),
    "github_delivery": (
        "the platform-wide feed of GitHub's deliveries (ADR-798 A1.3), no org's data: devices read it from its current"
        " end, and a missed delivery is covered by the slow fallback poll"
    ),
    "measuring_source": (
        "runtime state: the short-lived download links of the VMs of measuring runs that wait for their source"
        " (migration 20261227073000_measuring_sources); a link opens a private repository for some minutes, and a"
        " restored hub's devices ask again"
    ),
    "org_rotation_record": (
        "runtime state: the uploaded records of a rotation that did not switch the key yet (migration"
        " 20261225014115_org_rotation_record); the client of an admin uploads them again"
    ),
    "subscription_address_head": (
        "the current row of subscription_address per record and organization (migration"
        " 20261224090137_subscription_address_head), derived: the insert trigger of subscription_address fills it"
        " again from the restored rows"
    ),
    "merge_obligation_open": (
        "the links of the open rows of merge_obligation (migration 20261226171500_merge_obligation_open), derived: the"
        " insert triggers of merge_obligation and merge_obligation_step fill it again from the restored rows"
    ),
    "subscription_usage_hour": (
        "the sums of subscription_usage per UTC hour (migration 20261225031248_subscription_usage_hour), derived: the"
        " trigger of subscription_usage fills them again from the restored rows"
    ),
    "core_pull_next": (
        "the next step of every open pull request as a hub from before core_pull_shown held it writes and reads it"
        " (migration 20261228113748_core_pull_next), derived: the job coordinator.next_steps works it out again"
    ),
    "core_pull_shown": (
        "what a list shows of every open pull request, its next step included (migration"
        " 20261229140500_pull_figures), derived: the restored hub's job coordinator.next_steps works it out"
        " again within seconds"
    ),
    "core_pull_merge_after": (
        "by which level Review 2 follows the merge of each core pull request as its page shows it (migration"
        " 20261231233800_merge_after_stored), derived: the restored hub's job coordinator.next_steps works it out again"
        " within seconds"
    ),
    "core_pull_wait": (
        "what the next step of an open pull request waits for and since when the guard sees it (migration"
        " 20261231071500_core_pull_order_limit), derived: the first pass of the restored hub's job openpulls.sweep"
        " dates the present wait again"
    ),
    "covered_pull_shown": (
        "core_pull_shown for the pull requests of the covered repositories (migration 20261230120622_covered_pulls),"
        " derived: the restored hub's job coordinator.next_steps works it out again within seconds"
    ),
    "covered_cursor": (
        "up to which stored delivery the job pulls.covered_repos took over the names of repositories (migration"
        " 20261230120622_covered_pulls): no export carries github_delivery_raw, so a restored hub begins at its first;"
        " the repositories outside the figures it also holds (migration 20261231013000_covered_follow_up) are derived,"
        " and the job's first pass stores them again within a minute"
    ),
    "core_pull_counted": (
        "which repositories of the overview setting have a current count (migration 20261229140500_pull_figures),"
        " derived: the restored hub's job coordinator.next_steps works it out again within seconds"
    ),
    "core_repo_worked": (
        "when a pass last worked out every open pull request of a core repository (migration"
        " 20270101172000_core_repo_worked), derived: the restored hub's job coordinator.next_steps writes it again"
        " within seconds"
    ),
    "core_pull_figure": (
        "the figures of the page Pull Requests (migration 20261229140500_pull_figures), derived: the restored hub's job"
        " coordinator.next_steps counts them again within seconds"
    ),
    "core_pull_person_figure": (
        "those figures per responsible person over the workgroups a member reads (migration"
        " 20261231092500_pull_person_figures), derived: the restored hub's job coordinator.next_steps counts them"
        " again within seconds"
    ),
    "pull_life": (
        "when each pull request of the counted repositories was open (migration 20261231104300_pull_course), derived"
        " from GitHub and the exported pull requests: the restored hub's jobs pulls.lives and pulls.course fill it"
        " again"
    ),
    "pull_life_repo": (
        "when GitHub was last asked for these times (migration 20261231104300_pull_course): a restored hub asks again"
    ),
    "pull_course": (
        "which repositories the chart of open pull requests counts (migration 20261231104300_pull_course), derived: the"
        " restored hub's job pulls.course counts it again"
    ),
    "pull_course_line": (
        "the lines of that chart (migration 20261231104300_pull_course), derived: the restored hub's job pulls.course"
        " counts them again"
    ),
    "core_pull_open_slot": (
        "the slots of the chart of open pull requests (migration 20261229140500_pull_figures), derived: the restored"
        " hub's job pulls.open_history settles them again from the restored snapshots"
    ),
    "core_pull_open_point": (
        "the points of that chart per workgroup and person (migration 20261229140500_pull_figures), derived: the"
        " restored hub's job pulls.open_history settles them again from the restored snapshots"
    ),
    "core_pull_open_window": (
        "what that chart says beside its line (migration 20261229140500_pull_figures), derived: the restored hub's job"
        " pulls.open_history works it out again from the restored snapshots"
    ),
    "core_pull_acts": (
        "what a person may do on each pull request as its page shows it (migration 20261228164000_person_offers),"
        " derived: the restored hub's job personacts.offers works it out again within seconds"
    ),
    "release_own": (
        "what a person may do with a release as its page shows it (migration 20261228164000_person_offers), derived:"
        " the restored hub's job personacts.offers works it out again within seconds"
    ),
    "fleet_answer": (
        "the newest answer of the platform overview the hub built (migration 20261226085904_fleet_answer), derived:"
        " the restored hub builds it again for its first reader"
    ),
    "core_default_answer": (
        "GitHub's answers of the default branches' ancestry per base (migration 20261230100000_core_default_ancestry),"
        " derived: the restored hub's reads ask GitHub again, and until then no merge owner's proof counts (fail"
        " closed)"
    ),
    "fleet_platform_step": (
        "the load and the work of the whole platform per step of the fleet's charts (migration"
        " 20261226213000_fleet_steps): no org's data, derived; the restored hub's pass computes it again from the"
        " device steps and the rollups"
    ),
    "fleet_step_cursor": (
        "the hub-wide cursor of the pass of the fleet's steps (migration 20261226213000_fleet_steps): no org's data;"
        " the migration seeds its row (`EXCLUDED_SEEDED`), so a restore target holds it at the start and the pass"
        " computes every step again"
    ),
    "fleet_work_mark": (
        "the longest steps of the fleet's charts whose work a rollup pass changed (migration"
        " 20261228004001_fleet_work_mark): no org's data, derived; a restore starts without a mark, and the restored"
        " hub's pass computes every step again from its seeded cursor"
    ),
    "subscription_usage_hour_fill": (
        "the hub-wide mark of the back-fill of subscription_usage_hour (migration"
        " 20261225031248_subscription_usage_hour): no org's data; the job's first pass writes its row (no row: the"
        " back-fill has not started), so a restore starts without one and the restored hub fills again"
    ),
    "token_usage_person_day": (
        "the sums of token_usage per organization, person and day (migration 20261226115432_usage_day), derived: the"
        " job subscriptions.sum_usage_days sums the restored rows again, and until then an answer that lacks use of it"
        " says so (usagedays.WHOLE)"
    ),
    "token_usage_access_day": (
        "the sums of token_usage per organization, access kind and day (migration 20261226115432_usage_day), derived as"
        " token_usage_person_day"
    ),
    "subscription_usage_org_day": (
        "the sums of subscription_usage per subscription, organization and day (migration 20261226115432_usage_day),"
        " derived as token_usage_person_day"
    ),
    "subscription_usage_person_day": (
        "the sums of subscription_usage per person, subscription, organization and day (migration"
        " 20261226115432_usage_day), derived as token_usage_person_day"
    ),
    "token_usage_late": (
        "the late rows of token_usage not in its day sums yet (migration 20261226115432_usage_day), derived: a restored"
        " hub has no summed hour, so it has no late row either"
    ),
    "subscription_usage_late": (
        "the late rows of subscription_usage not in its day sums yet (migration 20261226115432_usage_day), derived as"
        " token_usage_late"
    ),
    "usage_day_fill": (
        "the hub-wide marks of the hours in the day sums (migration 20261226115432_usage_day): no org's data; the job's"
        " first pass writes them (no row: no hour is summed), so a restored hub sums again"
    ),
    "github_delivery_count": (
        "hub-wide counters of received and refused GitHub deliveries per day, and of stored ones whose hand-off"
        " failed by event (handoff_failed): no org's data"
    ),
    "github_hook_delivered": (
        "the deliveries and the newest delivery of each platform GitHub hook, kept by the feed's write: no org's data;"
        " a restored hub gets new hooks, whose figures start with their first delivery"
    ),
    "github_delivery_raw": (
        "every GitHub delivery of every hooked owner in the clear (ADR-1937 section 4.4): no org's export carries"
        " another owner's texts and code, and who may read which body per organization is step 2 of E-94 (ADR-1937"
        " section 4.9); the hub's backup of its database holds them"
    ),
    "github_delivery_relay": (
        "the relay's position in github_delivery_raw (ADR-1937 section 4.5), which no export carries: a restored hub"
        " starts at 0 against an empty table"
    ),
    "gh_hook_health": (
        "how far the hub compared the list of deliveries of each GitHub webhook (ADR-2032 S1): no org's data; a"
        " restored hub's first walk of each hook starts at its newest stored delivery, or the pass, less 600 s"
    ),
    "gh_delivery_gap": (
        "the listed GitHub deliveries the hub did not hold, of every hooked owner (ADR-2032 S1): no org's data, like"
        " github_delivery_raw, which no export carries either"
    ),
    "gh_redelivery": (
        "the redeliveries the hub asked GitHub for (ADR-2032 S1c): no org's data, like gh_delivery_gap; a restored"
        " hub asks again what is due on its gaps"
    ),
    "gh_redelivery_budget": (
        "the redeliveries of the current and the last hour per GitHub identity (ADR-2032 S1c): no org's data; a"
        " restored hub counts from zero, within GitHub's own limits, which its bounds stay far below"
    ),
    "hub_start": (
        "the starts and orderly stops of the hub process (agent_hub.health.restarts), no org's data: a restored hub"
        " starts its own record anew; the hub's backup of its database holds them"
    ),
    "hub_wait": (
        "what the hub's own work waited for in the database (agent_hub.db.lockwatch), a ring of 2,000 rows, no org's"
        " data: a restored hub starts its own ring anew"
    ),
    # the mirror of ADR-2032 S3a (20261222201947_github_mirror): facts of every hooked owner, each row bound to a
    # GitHub owner, none to an organization (S3b, 20261223224127_github_mirror_owner; O-2 decided yes on
    # 2026-12-23), all of it rebuilt from github_delivery_raw
    "gh_repo": _MIRROR_EXCLUDED,
    "gh_pull": _MIRROR_EXCLUDED,
    "gh_pull_event": _MIRROR_EXCLUDED,
    "gh_label": _MIRROR_EXCLUDED,
    "gh_comment": _MIRROR_EXCLUDED,
    "gh_a38_review": _MIRROR_EXCLUDED,
    "gh_check_run": _MIRROR_EXCLUDED,
    "gh_status": _MIRROR_EXCLUDED,
    "gh_workflow_run": _MIRROR_EXCLUDED,
    "gh_review": _MIRROR_EXCLUDED,
    "gh_review_thread": _MIRROR_EXCLUDED,
    "gh_sync_reason": (
        "the projector's reasons for the mirror's objects (ADR-2032 S3a): no org's data; a restored hub's projector"
        " records them again"
    ),
    "gh_count": "hub-wide counts of the projector's deliveries and of the comparison's differences: no org's data",
    "gh_position": (
        "the positions of the projector and of the comparison (ADR-2032 S3a), which no export carries: a restored hub"
        " starts at 0 against an empty github_delivery_raw"
    ),
    "gh_compare": (
        "the comparison's result per row of core_pull and core_review (ADR-2032 S3a), recomputed by its next pass"
    ),
    "gh_total": (
        "the running totals of gh_count, gh_compare and the open reasons (ADR-2032 S3a): no org's data; like the rows"
        " they total no export carries them, so a restored hub starts at none against empty tables"
    ),
    "ops_item": (
        "the items of the operations page (ADR-4753, migration 20261231113500_ops_item): no org's data, derived from"
        " the devices, the hub's own environment and what other writers report; a restored hub's jobs store them again"
    ),
    "github_budget_word": (
        "the central executors' newest word on the platform's GitHub budgets (ADR-1051): no org's data; a restored hub"
        " has it again within ten seconds"
    ),
    "github_hub_word": "the hub's own newest word on the platform's GitHub budgets (ADR-1914): no org's data",
    "github_held_total": "the platform's held GitHub requests per hour and minute (ADR-1914): no org's data",
    "github_quota_identity": "the newest hour of each GitHub identity of the platform (ADR-1914): no org's data",
    "github_quota_order": "the kept orders of the platform's GitHub identities (ADR-1914): no org's data",
    "github_quota_page": "the platform's GitHub identities in their kept orders (ADR-1914): no org's data",
    "github_quota_phase": "until when the platform's GitHub quota figures hold (ADR-1914): no org's data",
    "github_quota_row": "the current share of each GitHub identity of the platform (ADR-1914): no org's data",
    "github_quota_scarcest": "the platform's free GitHub quota and its scarcest identity (ADR-1914): no org's data",
    "github_budget_count": "hub-wide counts of the platform's GitHub requests per minute and lane: no org's data",
    "github_budget_hour": "hub-wide counts of the platform's GitHub requests per hour and lane: no org's data",
    "github_call_hour": "the platform's GitHub requests per hour by caller, endpoint and outcome: no org's data",
    "core_pull_build_hour": "hub-wide counts of the builds of merge facts and their requests per hour: no org's data",
    "github_task_hour": "the platform's counted GitHub requests per hour and task ID: no org's content",
    "github_budget_report": "the executors' reports of the platform's GitHub budgets until their fold: no org's data",
    "github_limit_change": "each change of a GitHub limit of the platform's identities (ADR-1914): no org's data",
    "github_quota_wait": "hub-wide counts of the waits for the platform's GitHub quotas (ADR-1914): no org's data",
    "github_app_word": "the executors' newest word on the webhook events of the platform's GitHub Apps: no org's data",
    "github_owner_word": "the executors' newest count of open pull requests of the hooked GitHub owners: no org's data",
    "github_budget_window": (
        "the sessions that spent a read of their own of the platform's GitHub budget per window (neither background"
        " work nor writes count), for the fair share: no org's export, and a past window counts for nothing"
    ),
    "subscription_step_fill": (
        "the hub-wide cursor of the one-time backfill of the step tables (migration"
        " 20261224093006_subscription_step_fill): no org's data; the migration seeds its row (`EXCLUDED_SEEDED`), so a"
        " restore target holds it at the start and the hub fills again, which writes the step rows the restore holds"
        " already"
    ),
    "org_member_span_fill": (
        "the hub-wide cursor of the one-time fill of the membership spans (migration 20261215074814_org_member_span),"
        " with the IDs of other orgs it could not fill yet: no org's data; on a hub without an org the migration"
        " 20261227003000_org_member_span_fill_seed seeds its finished row (`EXCLUDED_SEEDED`), so a restore target"
        " holds it and the hub fills nothing: the restore checks the span rows it wrote against the log"
    ),
    "org_access_totals": (
        "the totals of an organization's accounts and access the job orgs.access_totals counts (migration"
        " 20261219165512_org_access_totals, ADR-1811), derived from the members, passkeys, agents and sessions: a"
        " restored hub counts again when an admin asks, and until then the first page says it counts"
    ),
    "pr_link_outcome_compare_cycle": (
        "the newest complete cycle of the outcome comparison (ADR-1316 P8, migration"
        " 20261223040233_pr_outcome_compare), a position of the hub's job: no org's data; a restored hub's next"
        " complete cycle writes it again"
    ),
    "audit_verify": (
        "the hub-wide stored verification of the audit chain (migration 20261215151724_audit_verify), derived from"
        " hub.audit: no org's data; the job's first step writes its row (no row: nothing verified yet), so a restored"
        " hub verifies its restored chain again from the start"
    ),
    **dict.fromkeys(
        (
            "report_task",
            "report_topic",
            "report_sprint_series",
            "report_sprint",
            "report_scope_wg",
            "report_worklog",
            "report_cursor",
        ),
        "the projections of the reports and their cursor (migration 20261219174310_reports, WM-12), derived from"
        " hub.audit: a restored hub has no row (the job has not projected), and its job projects the restored audit"
        " again from the first row",
    ),
    "topic_move_scan": (
        "the place of the round of the job workflows.moves over every topic (migration 20261223205700_topic_move), a"
        " position of the hub's job: no org's data; no row starts the round at the first topic, so a restored hub"
        " goes round every topic again"
    ),
    "step_wake_cursor": (
        "up to which transition the job notifications.wake_steps looked for the ends of subagents nobody told"
        " (migration 20270101012500_step_wake_ends), a position of the hub's job: no org's data; without a row the job"
        " looks back an hour, so a restored hub does"
    ),
    "device_ping_turn": (
        "which pings left out of a device's full page the device state shows it now (migration"
        " 20270101180000_device_ping_turn), a position of the hub per device: no org's data; without a row a round"
        " through all waiting pings begins, so a restored hub loses none"
    ),
    "access_pending": (
        "runtime state: the open model access decisions the hub makes right after the answers of the changes that left"
        " them (migration 20261218193348_access_pending); the decisions themselves are in session_access and the"
        " audit chain, a restored hub's next changes write such rows again, and the periodic review"
        " (models.access_review) decides again for the live sessions it covers"
    ),
    "access_candidate": (
        "the prepared candidate lists of the access decision (ADR-1963, migration 20261222133005_access_candidate),"
        " derived from the records, uses and logs, their verdicts under a MAC of the hub's own key: a restored hub's"
        " job access.candidate_rows builds them again, and until then the decision judges every candidate in the"
        " request"
    ),
    "access_candidate_list": (
        "the versions of the prepared candidate lists (ADR-1963, migration 20261222133005_access_candidate), derived"
        " like access_candidate and built again with it"
    ),
    "device_decision_carry": (
        "runtime state: the carries of a former operator root the devices asked for in their outbox pushes (migration"
        " 20261221211500_device_decision); the decision itself is in device_decision and the audit chain, and a"
        " restored hub's devices ask again at their next start"
    ),
    "task_count": (
        "the kept counts per workgroup and key, derived from hub.task and hub.task_attention (ADR-108 section "
        "1b, migration 20261223094944_task_counts_kept): the job tasks.counts counts a restored hub's "
        "workgroups again"
    ),
    "task_count_closed": (
        "the kept counts of the closed tasks per quarter hour, derived from hub.task and hub.task_attention "
        "(ADR-108 section 1b, migration 20261223094944_task_counts_kept): the job tasks.counts counts them "
        "again"
    ),
    "task_count_key": (
        "the key each task was last counted under, derived from hub.task and hub.task_attention (ADR-108 "
        "section 1b, migration 20261223094944_task_counts_kept): the job tasks.counts counts every task again"
    ),
    "task_count_wg": (
        "the state of each workgroup's kept counts, derived from hub.task and hub.task_attention (ADR-108 "
        "section 1b, migration 20261223094944_task_counts_kept): the job tasks.counts enters every restored "
        "workgroup again"
    ),
    "task_count_job": (
        "the one row of the job tasks.counts (ADR-108 section 1b, migration 20261223094944_task_counts_kept),"
        " which the job enters at its first pass: a restored hub's job starts it again"
    ),
    "task_count_by": (
        "the kept counts per workgroup, dimension (person, topic, owner, pair, responsible person), value and key,"
        " derived from hub.task and hub.task_attention (ADR-108 section 1b part 2, migration"
        " 20261223162335_task_counts_by): the job tasks.counts counts a restored hub's workgroups again"
    ),
    "task_count_by_closed": (
        "the kept counts of the closed tasks per dimension, value and quarter hour, derived from hub.task and"
        " hub.task_attention (ADR-108 section 1b part 2, migration 20261223162335_task_counts_by): the job"
        " tasks.counts counts them again"
    ),
    "milestone_pr_check": (
        "the marks of the rows of milestone_pr whose kept state can be wrong (migration"
        " 20261226105659_milestone_pr_state): a restore runs alone, so its triggers give every live row the right"
        " state and mark none"
    ),
    "session_open_count": (
        "the folded number of open sessions per workgroup and VM (migration 20261222182519_session_active_order),"
        " derived from hub.session: a restore's triggers count the sessions again, and its step counts folds them"
    ),
    "audit_count_open": (
        "the number of audit rows per workgroup, organization, ten minutes, day and seven days, action and result"
        " (migration 20261226113000_audit_counts), derived from hub.audit: the restore's step counts counts the"
        " restored audit"
    ),
    "audit_count_closed": (
        "the same numbers of the days and seven days that are over (migration 20261227073011_audit_count_closed),"
        " derived from hub.audit: the restore's step counts moves them there again"
    ),
    "audit_prefix_count": (
        "the number of audit rows per workgroup, organization, prefix of an action, ten minutes and day (migration"
        " 20261226113000_audit_counts), derived from hub.audit and counted again with audit_count_open"
    ),
    "audit_count_cursor": (
        "the hub-wide cursor of the audit's counts (migration 20261226113000_audit_counts): no org's data; the"
        " migration seeds its row (`EXCLUDED_SEEDED`), and the restore's step counts moves it to the last restored row"
    ),
    "session_figure": (
        "the usage, charges, runtime and operations of each session in one row (migration"
        " 20261226123000_session_figures), derived from hub.session, hub.usage_counter, hub.charge and hub.operation:"
        " a restore inserts their rows, the triggers sum them again, and its step counts folds the changes"
    ),
    "session_figure_delta": (
        "the changes of the sessions' figures not folded yet (migration 20261226123000_session_figures), derived from"
        " the same tables: a restore's triggers write them again, and its step counts folds and empties them"
    ),
    "model_name": (
        "the name of each model of the catalog (migration 20261229060700_model_name), derived from the configuration:"
        " the job models.names fills it before a restored hub serves"
    ),
    "org_model_list": (
        "the model list of an organization for each of its members (ADR-5092, migration"
        " 20270101113202_org_model_list), derived from the model catalog, the settings, the records of model access,"
        " their readings and limits: a restored hub holds none and its job models.lists computes them"
    ),
    "org_model_list_alive": (
        "the hub-wide mark by which the job models.lists says that it lives (ADR-5092 decision 14, migration"
        " 20270102023127_org_model_list_alive): no org's data, derived; a restored hub holds none and the first pass"
        " of its job begins it anew"
    ),
    "task_figure": (
        "the consumption figures of each task in one row (ADR-477, migration 20261229023000_task_figures), derived from"
        " its sessions, counters, measured totals and reservations: a restore's trigger gives every task its row, and"
        " the job consumption.task_figures computes them again"
    ),
    "pr_link_state": (
        "the state of each linked pull request (migration 20261229143000_pr_link_state), derived from the links, their"
        " watch rows and the pull requests the hub reads: a restore's trigger gives every link its row, and the job"
        " contexts.link_states_fill works them out before a restored hub serves"
    ),
    "pr_link_figure": (
        "the figures of a workgroup's links (migration 20261229143000_pr_link_state), derived from hub.pr_link_state:"
        " the job contexts.link_states_fill counts them with the rows"
    ),
    "pr_link_task_total": (
        "the number of links in the list of each task (migration 20261229143000_pr_link_state), derived from the links"
        " and hub.pr_link_state: the job contexts.link_states_fill counts them with the rows"
    ),
    "subscription_overview": (
        "the figures of a person's subscriptions a small view shows (ADR-4570, migration"
        " 20261230190000_subscription_overview), derived from the subscriptions, their readings and their use: a"
        " restored hub holds none and its job subscriptions.overview computes them"
    ),
    "alert_state": (
        "the states of the platform's alert rules (ADR-4754), derived from the hub's own figures and the devices'"
        " samples: a restored hub holds none and its job alerts.evaluate computes them within a minute; the periods in"
        " which a rule fired are the platform's alone and name its devices, so no organization's export carries them"
    ),
    "alert_input": (
        "the measured values the windows of the alert rules read (ADR-4754): a restored hub measures again, and a rule"
        " without its past values has no data until then"
    ),
    "list_total": (
        "the totals of the device lists and of a workgroup's outdated VMs (KONZEPT E-101, migration"
        " 20261229204500_list_totals), derived from the devices, their assignments and VMs: a restored hub holds none"
        " and its job workgroups.list_totals counts them"
    ),
    "wg_merge_constraints_state": (
        "what the kept merge constraints of a workgroup are worth now (KONZEPT E-101, migration"
        " 20261231214800_merge_constraints_state), derived from event and wg_merge_constraints: a restore's triggers"
        " fill it, and the admins of a workgroup that is not current are told once more"
    ),
    "community_reader": (
        "the community figures of each reader (KONZEPT E-101, migration 20270101140428_community_reader), derived from"
        " community_member and community_message: a restore's triggers fill it"
    ),
    "pr_task_part": (
        "the tasks that took part in a pull request with their newest time (KONZEPT E-101, migration"
        " 20270102011538_pr_task_part), derived from pr_involvement and pr_link: a restore's triggers fill it"
    ),
    "pr_part_total": "the number of these tasks per pull request (same migration): filled by the same triggers",
    "pr_same_tag": (
        "the tags devices named as one pull request (KONZEPT E-101, migration 20270102100010_pr_same_part): a device"
        " names them again with its next row, and until then the list has its tasks and no number"
    ),
    "pr_same_part": (
        "the tasks that took part in such a pull request with their newest time (same migration), derived from"
        " pr_same_tag and pr_task_part: its triggers fill it once the tags are named again"
    ),
    "pr_same_total": "the number of these tasks per such pull request (same migration): filled by the same triggers",
    "attention_org_total": (
        "the open tasks of each person per organization and situation (KONZEPT E-101, migration"
        " 20270102011540_attention_org_total), derived from the records, the memberships and the accesses: a restored"
        " hub holds none and its job attention.organizations counts them"
    ),
    "attention_org_due": (
        "the persons and organizations whose numbers wait for that job (same migration): a restore's triggers mark them"
    ),
    "attention_org_day": (
        "the starts of a day a person's browsers named (KONZEPT E-101, migration 20270102100020_attention_org_done): a"
        " browser names its start with its next request"
    ),
    "attention_org_done": (
        "the tasks closed since such a start per person and organization (same migration), derived from the records,"
        " the memberships and the accesses: the job attention.organizations counts them once the start is named again"
    ),
    "attention_org_done_due": (
        "the persons and workgroups whose numbers since such a start wait for that job (same migration): a restore's"
        " triggers mark them"
    ),
    "list_total_due": (
        "the scopes whose totals wait for that job (same migration): a restore's triggers mark every restored scope"
    ),
    "release_total": (
        "the totals of the reviews and of the grants of each release per person (KONZEPT E-101, migration"
        " 20270101203000_release_total), derived from the memberships, the core pull requests and the merge grants: a"
        " restored hub holds none and its job release.totals counts them"
    ),
    "release_total_due": (
        "the persons and organizations whose totals wait for that job (same migration): a restore's triggers mark them"
    ),
    "session_open_delta": (
        "the open sessions' changes not folded yet (migration 20261222182519_session_active_order), derived from"
        " hub.session: a restore's triggers write them again, and its step counts folds and empties them"
    ),
    "cost_day_delta": (
        "the differences of the computed costs not folded yet (ADR-1010 section 4a, migration"
        " 20261226115850_cost_day), derived from hub.cost_hour: a restore writes none and marks the organization"
        " building instead"
    ),
    "cost_day": (
        "the computed costs summed per UTC day and type (ADR-1010 section 4a), derived from hub.cost_hour: the job"
        " costs.days sums the restored hour rows, and until then a request reads them itself"
    ),
    "cost_day_task": "the computed costs summed per UTC day and task, derived as hub.cost_day",
    "cost_day_task_hours": "the running sums per hour beside hub.cost_day_task, derived as hub.cost_day",
    "cost_day_session": "the tokens and their value per UTC day and session, derived as hub.cost_day",
    "cost_day_model": "the tokens and their value per UTC day and model, derived as hub.cost_day",
    "cost_day_task_model": "the tokens and their value per UTC day, task and model, derived as hub.cost_day",
    "cost_day_org": (
        "the state of the kept sums of each organization (ADR-1010 section 4a): a restore of its hour rows enters it as"
        " building"
    ),
    "operation_count": (
        "the folded number of operations per workgroup, hour and day, type, state and error code (migration"
        " 20261226160742_operation_counts), derived from hub.operation: a restore's triggers count them again,"
        " and its step counts folds them"
    ),
    "operation_count_delta": (
        "the operations' changes not folded yet (migration 20261226160742_operation_counts), derived from"
        " hub.operation: a restore's triggers write them again, and its step counts folds and empties them"
    ),
    "prompt_route_start": (
        "the starts of the prompt routing (migration 20261215234412_prompt_route_start), derived from the sessions,"
        " transitions, audit rows and prompt events of the restored tasks: a restored hub stores them again (the job"
        " prompts.route_starts for the tasks with a live main session, the next main session of every other task), and"
        " until then the routing only reads more"
    ),
}

EXCLUDED_APPEND_ONLY: frozenset[str] = frozenset(
    {
        "github_delivery",
        "github_delivery_raw",
        "prompt_route_start",
        "hub_start",
        "gh_pull_event",
        "gh_redelivery",
        "core_pull_open_slot",
        "core_pull_open_point",
    }
)
"""The tables of `EXCLUDED` the writer may only append to (no UPDATE or DELETE grant, E-66): like an append-only rule's
table they cannot change, so `rebuild` neither locks nor digests them."""

EXCLUDED_SEEDED: frozenset[str] = frozenset(
    {
        "audit_count_cursor",
        "ci_controller",
        "github_delivery_relay",
        "gh_position",
        "org_member_span_fill",
        "subscription_step_fill",
        "fleet_step_cursor",
    }
)
"""The tables of `EXCLUDED` a migration seeds (`20261221213000_github_delivery_raw`: the relay's position at 0;
`20261222201947_github_mirror`: the positions of the mirror's projector and comparison;
`20261224093006_subscription_step_fill`: the backfill's cursor at its start; `20261226113000_audit_counts`: the cursor
of the audit's counts at 0; `20261226213000_fleet_steps`: the cursor of the fleet's steps before its first pass;
`20261227003000_org_member_span_fill_seed`: the finished cursor of the fill of the membership spans;
`20261230133000_hub_ci_controller`: when a device's CI controller last asked, the time of the migration): a restore
target holds that row from its migration, so the restore's emptiness check passes them over, and the row stays as seeded
but for the audit's cursor, which the restore's step `counts` moves to the last restored row - no export carries
`github_delivery_raw` either, so a restored hub's relay starts at 0 against an empty table, and a restored hub's
backfill of the step tables runs again."""

RULE_BY_TABLE: Mapping[str, TableRule] = {rule.table: rule for rule in RULES}

HUB_WIDE: frozenset[str] = frozenset(rule.table for rule in RULES if rule.where == ALL_ROWS)
"""The tables every export selects completely (`ALL_ROWS`: the audit chain with its checkpoints, the platform log, the
platform roles, keys and certificates, the community, the price lists, ...). A split backup writes them once into the
hub-wide file (`agent_hub.backup.export.write_split`) and leaves them out of its org files."""

_TIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z")
_DATE_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_CLOCK_RE = re.compile(r"[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{6})?")
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
UUID_TEXT = _UUID_RE
"""The form of a UUID in an export file (lower-case, with dashes); also the org IDs of a hub-wide file's header."""
_DECIMAL_RE = re.compile(r"-?[0-9]+(\.[0-9]+)?")
MAX_BIGINT = 2**63 - 1
MIN_INT4, MAX_INT4 = -(2**31), 2**31 - 1


class ValueUnwritable(ValueError):
    """A stored value or column type has no form in the export file; the message never holds the value."""


class ValueInvalid(ValueError):
    """A value of an export file breaks the form of its column; the message never holds the value."""


@dataclass(frozen=True)
class Column:
    """One column of a hub table: its name and `information_schema` data type, for an array its element type and `[]`
    (`text[]`, `uuid[]`; `array_type`)."""

    name: str
    data_type: str


@dataclass(frozen=True)
class Table:
    """A hub table with its columns in their order and its primary key."""

    name: str
    columns: tuple[Column, ...]
    key: tuple[str, ...]

    @property
    def names(self) -> tuple[str, ...]:
        return tuple(column.name for column in self.columns)

    def key_of(self, row: Mapping[str, Any]) -> tuple[Any, ...]:
        """The primary-key values of an encoded row (JSON values, hashable)."""
        return tuple(row[name] for name in self.key)


def array_type(data_type: str, udt_name: str) -> str:
    """The data type of a column as the export names it: an array (`ARRAY`, `udt_name` `_<element>`) by its element
    type, `<element>[]`; every other type as the catalog names it."""
    return f"{udt_name.removeprefix('_')}[]" if data_type == "ARRAY" else data_type


def schema_tables(connection: psycopg.Connection[Any]) -> dict[str, Table]:
    """Every table of the schema `hub` with its columns and primary key, from the catalog: the key's own columns, not
    the ones a covering key only carries (`INCLUDE`, `indnkeyatts`; migration 20261224091001_subscription_step). A view
    holds no rows of its own and is left out (`hub.audit_count`, migration 20261227073011_audit_count_closed)."""
    columns: dict[str, list[Column]] = {}
    for table, name, data_type, udt in connection.execute(
        "SELECT table_name, column_name, data_type, udt_name FROM information_schema.columns"
        " WHERE table_schema = %s AND table_name NOT IN (SELECT v.viewname FROM pg_catalog.pg_views v"
        " WHERE v.schemaname = %s) ORDER BY table_name, ordinal_position",
        (SCHEMA, SCHEMA),
    ):
        columns.setdefault(str(table), []).append(Column(str(name), array_type(str(data_type), str(udt))))
    keys: dict[str, tuple[str, ...]] = {}
    for table, key in connection.execute(
        "SELECT c.relname, array_agg(a.attname::text ORDER BY k.ordinality)"
        " FROM pg_catalog.pg_index i"
        " JOIN pg_catalog.pg_class c ON c.oid = i.indrelid"
        " JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace"
        " CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(attnum, ordinality)"
        " JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid AND a.attnum = k.attnum"
        " WHERE n.nspname = %s AND i.indisprimary AND k.ordinality <= i.indnkeyatts GROUP BY c.relname",
        (SCHEMA,),
    ):
        keys[str(table)] = tuple(key)
    return {name: Table(name, tuple(found), keys.get(name, ())) for name, found in columns.items()}


def export_tables(connection: psycopg.Connection[Any]) -> list[Table]:
    """The exported tables in the order of `RULES`; ValueUnwritable when the schema and the rules disagree."""
    tables = schema_tables(connection)
    if set(tables) != set(RULE_BY_TABLE) | set(EXCLUDED):
        raise ValueUnwritable("the hub schema and the export rules name different tables")
    return [tables[rule.table] for rule in RULES]


def format_timestamp(moment: datetime) -> str:
    """A `timestamptz` in UTC with microseconds."""
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _same(value: Any) -> object:
    return value


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_texts(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _is_uuids(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, UUID) for item in value)


def _is_ints(value: object) -> bool:
    return isinstance(value, list) and all(_is_int(item) for item in value)


def _is_moments(value: object) -> bool:
    return isinstance(value, list) and all(item is None or isinstance(item, datetime) for item in value)


def _is_flags(value: object) -> bool:
    return isinstance(value, list) and all(item is None or isinstance(item, bool) for item in value)


def _is_figures(value: object) -> bool:
    return isinstance(value, list) and all(
        item is None or (isinstance(item, float) and math.isfinite(item)) for item in value
    )


Encoder = tuple[Callable[[object], bool], Callable[[Any], object]]
_ENCODERS: Mapping[str, Encoder] = {
    "uuid": (lambda value: isinstance(value, UUID), str),
    "text": (lambda value: isinstance(value, str), _same),
    "integer": (_is_int, _same),
    "smallint": (_is_int, _same),
    "bigint": (_is_int, _same),
    "boolean": (lambda value: isinstance(value, bool), _same),
    "timestamp with time zone": (lambda value: isinstance(value, datetime), format_timestamp),
    "date": (
        lambda value: isinstance(value, date) and not isinstance(value, datetime),
        lambda value: value.isoformat(),
    ),
    # the local target time of a milestone, `time(0)` (ADR-1049 section 1): `HH:MM:SS`, fractions only where stored
    "time without time zone": (
        lambda value: isinstance(value, time) and value.tzinfo is None,
        lambda value: value.isoformat(),
    ),
    "bytea": (lambda value: isinstance(value, bytes | memoryview), lambda value: b64u_encode(bytes(value))),
    "jsonb": (lambda _value: True, _same),
    "real": (lambda value: isinstance(value, float) and math.isfinite(value), _same),
    # the folded CPU and memory integrals of `metric_total` (ADR-477)
    "double precision": (lambda value: isinstance(value, float) and math.isfinite(value), _same),
    # the exact sums of `metric_rollup_2h`: the digits as stored, never an exponent
    "numeric": (lambda value: isinstance(value, Decimal) and value.is_finite(), lambda value: format(value, "f")),
    "text[]": (_is_texts, _same),
    # the sessions of a vault item's VM use (ADR-904), the orgs a fill could not reach yet: the strings of their IDs
    "uuid[]": (_is_uuids, lambda value: [str(item) for item in value]),
    # GitHub's IDs of the labels of a pull request of the mirror (ADR-2032 S3a; no export carries the mirror's tables)
    "int8[]": (_is_ints, _same),
    # the exits, durations and time limits of the jobs of a local CI record (20261223200500_pull_record_local_ci), the
    # numbers of the pull requests a workflow run of the mirror names (20261223164829_github_mirror_checks)
    "int4[]": (_is_ints, _same),
    # the moments the devices of a central image build refused it, next to their IDs (20261223114500_vm_images); the
    # sample times of a packed row of steps, null where a step has none (20261226203500_subscription_course)
    "timestamptz[]": (
        _is_moments,
        lambda value: [None if item is None else format_timestamp(item) for item in value],
    ),
    # the figures of a newest sample per stretch, null where it gives none (20261224221700_subscription_newest)
    "float8[]": (_is_figures, _same),
    # whether the samples of a token file's packed row of steps read it, null where a step has none (the same)
    "bool[]": (_is_flags, _same),
}


def encode(column: Column, value: object) -> object:
    """The JSON value of a stored value (module docstring)."""
    if value is None:
        return None
    found = _ENCODERS.get(column.data_type)
    if found is None or not found[0](value):
        raise ValueUnwritable(f"a value of {column.name} has no form in the export file")
    return found[1](value)


class _Invalid(ValueError):
    """A value breaks the form of its column type (turned into ValueInvalid with the column name)."""


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise _Invalid()
    return value


def _matching(pattern: re.Pattern[str], value: object) -> str:
    text = _text(value)
    if pattern.fullmatch(text) is None:
        raise _Invalid()
    return text


def _uuid(value: object) -> UUID:
    return UUID(_matching(_UUID_RE, value))


def _timestamp(value: object) -> datetime:
    return datetime.strptime(_matching(_TIME_RE, value), "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)


def _date(value: object) -> date:
    return date.fromisoformat(_matching(_DATE_RE, value))


def _clock(value: object) -> time:
    return time.fromisoformat(_matching(_CLOCK_RE, value))


def _bytea(value: object) -> bytes:
    text = _text(value)
    if not is_b64u(text):
        raise _Invalid()
    return b64u_decode(text)


def _integer(value: object) -> int:
    if not _is_int(value) or abs(cast(int, value)) > MAX_BIGINT:
        raise _Invalid()
    return cast(int, value)


def _boolean(value: object) -> bool:
    if not isinstance(value, bool):
        raise _Invalid()
    return value


def _real(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise _Invalid()
    return float(value)


def _decimal(value: object) -> Decimal:
    return Decimal(_matching(_DECIMAL_RE, value))


def _texts(value: object) -> list[str]:
    if not _is_texts(value):
        raise _Invalid()
    return cast(list[str], value)


def _uuids(value: object) -> list[UUID]:
    if not isinstance(value, list):
        raise _Invalid()
    return [_uuid(item) for item in value]


def _integers(value: object) -> list[int]:
    if not isinstance(value, list):
        raise _Invalid()
    return [_integer(item) for item in value]


def _int4s(value: object) -> list[int]:
    """An `int4[]`: a JSON array of integers in the signed 32-bit range of its elements."""
    found = _integers(value)
    if any(not MIN_INT4 <= item <= MAX_INT4 for item in found):
        raise _Invalid()
    return found


def _timestamps(value: object) -> list[datetime | None]:
    if not isinstance(value, list):
        raise _Invalid()
    return [None if item is None else _timestamp(item) for item in value]


def _flags(value: object) -> list[bool | None]:
    if not isinstance(value, list):
        raise _Invalid()
    return [None if item is None else _boolean(item) for item in value]


def _figures(value: object) -> list[float | None]:
    if not isinstance(value, list):
        raise _Invalid()
    return [None if item is None else _real(item) for item in value]


_DECODERS: Mapping[str, Callable[[object], object]] = {
    "uuid": _uuid,
    "text": _text,
    "integer": _integer,
    "smallint": _integer,
    "bigint": _integer,
    "boolean": _boolean,
    "timestamp with time zone": _timestamp,
    "date": _date,
    "time without time zone": _clock,
    "bytea": _bytea,
    "jsonb": Jsonb,
    "real": _real,
    "double precision": _real,
    "numeric": _decimal,
    "text[]": _texts,
    "uuid[]": _uuids,
    "int8[]": _integers,
    "int4[]": _int4s,
    "timestamptz[]": _timestamps,
    "float8[]": _figures,
    "bool[]": _flags,
}


def decode(column: Column, value: object) -> object:
    """The database value of a JSON value of an export file; ValueInvalid outside the column's form."""
    if value is None:
        return None
    try:
        return _DECODERS[column.data_type](value)
    except (_Invalid, ValueError):
        raise ValueInvalid(f"a value of {column.name} breaks its form") from None


def encode_row(table: Table, record: Sequence[Any]) -> dict[str, object]:
    """A stored row as the `row` object of an export line (members in column order)."""
    return {column.name: encode(column, value) for column, value in zip(table.columns, record, strict=True)}


def decode_row(table: Table, row: Mapping[str, object]) -> tuple[object, ...]:
    """The insert values of a `row` object, in column order."""
    return tuple(decode(column, row[column.name]) for column in table.columns)
